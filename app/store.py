"""Single-process SQLite persistence with bounded history and atomic ingestion."""
import sqlite3
from datetime import datetime


class Store:
    def __init__(self, path, clock=None, retention=20000):
        if retention < 1:
            raise ValueError("retention must be positive")
        self.retention = retention
        self.db = sqlite3.connect(str(path), timeout=2, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=2000")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS telemetry (
              device_id TEXT NOT NULL, seq INTEGER NOT NULL, timestamp TEXT NOT NULL,
              voltage REAL NOT NULL, current REAL NOT NULL, rpm REAL NOT NULL,
              temperature REAL NOT NULL, latitude REAL NOT NULL, longitude REAL NOT NULL,
              power REAL NOT NULL, energy_wh REAL NOT NULL,
              PRIMARY KEY(device_id, seq), UNIQUE(device_id, timestamp));
            CREATE TABLE IF NOT EXISTS alerts (
              id INTEGER PRIMARY KEY, device_id TEXT NOT NULL, timestamp TEXT NOT NULL,
              kind TEXT NOT NULL, value REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS alerts_device_id ON alerts(device_id, id);
        """)

    def latest(self, device):
        row = self.db.execute("SELECT * FROM telemetry WHERE device_id=? ORDER BY seq DESC LIMIT 1",
                              (device,)).fetchone()
        return dict(row) if row else None

    def ingest(self, record, *, continuous):
        device, stamp = record['device_id'], record['timestamp']
        with self.db:
            # Detect any retained duplicate before comparing with the high-water mark.
            if self.db.execute("SELECT 1 FROM telemetry WHERE device_id=? AND timestamp=?",
                               (device, stamp)).fetchone():
                return {'status': 'duplicate'}
            prev = self.latest(device)
            if prev and stamp <= prev['timestamp']:
                return {'status': 'out_of_order'}
            power = record['voltage'] * record['current']
            seq = prev['seq'] + 1 if prev else 1
            energy = prev['energy_wh'] if prev else 0.0
            if prev and continuous:
                dt = (datetime.fromisoformat(stamp) - datetime.fromisoformat(prev['timestamp'])).total_seconds()
                if 0 < dt <= 5:
                    energy += .5 * (prev['power'] + power) * dt / 3600
            row = dict(record, power=power, energy_wh=energy, seq=seq)
            self.db.execute("""INSERT INTO telemetry (device_id,seq,timestamp,voltage,current,rpm,
              temperature,latitude,longitude,power,energy_wh) VALUES (:device_id,:seq,:timestamp,
              :voltage,:current,:rpm,:temperature,:latitude,:longitude,:power,:energy_wh)""", row)
            if seq > self.retention:
                self.db.execute("DELETE FROM telemetry WHERE device_id=? AND seq<=?",
                                (device, seq-self.retention))
            alerts = []
            for field, threshold, kind in (("temperature", 85, "overtemperature"),
                                            ("current", 100, "overcurrent")):
                if row[field] > threshold and (not prev or not continuous or prev[field] <= threshold):
                    cur = self.db.execute("INSERT INTO alerts(device_id,timestamp,kind,value) VALUES(?,?,?,?)",
                                          (device, stamp, kind, row[field]))
                    alerts.append(dict(id=cur.lastrowid, device_id=device, timestamp=stamp,
                                       kind=kind, value=row[field]))
            if alerts:
                self.db.execute("DELETE FROM alerts WHERE device_id=? AND id <= (SELECT id FROM alerts "
                                "WHERE device_id=? ORDER BY id DESC LIMIT 1 OFFSET 100)", (device, device))
        return {'status': 'accepted', 'telemetry': row, 'alerts': alerts}

    def history(self, device, limit=120):
        rows = self.db.execute("SELECT * FROM telemetry WHERE device_id=? ORDER BY seq DESC LIMIT ?",
                               (device, limit)).fetchall()
        return [dict(row) for row in reversed(rows)]

    def alerts(self, device, limit=100):
        return [dict(row) for row in self.db.execute("SELECT * FROM alerts WHERE device_id=? "
                "ORDER BY id DESC LIMIT ?", (device, limit))]

    def close(self):
        self.db.close()
