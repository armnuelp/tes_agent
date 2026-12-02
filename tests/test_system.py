import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient
from app.main import create_app


class Clock:
    def __init__(self):
        self.wall = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.ticks = 1000.0

    def now(self):
        return self.wall

    def monotonic(self):
        return self.ticks

    def advance(self, seconds):
        self.wall += timedelta(seconds=seconds)
        self.ticks += seconds


class SystemTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(__file__).resolve().parents[1] / '.scratch'
        scratch.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / 'test.sqlite3'
        self.clock = Clock()
        self.app = create_app(self.db, clock=self.clock)
        self.client = self.enterContext(TestClient(self.app, base_url="http://localhost"))

    def payload(self, **changes):
        data = dict(device_id='VEH-001', timestamp=self.clock.now().isoformat(),
                    voltage=48.0, current=10.0, rpm=1200.0, temperature=35.0,
                    latitude=-6.2, longitude=106.8)
        data.update(changes)
        return data

    def post(self, **changes):
        return self.client.post('/api/telemetry', json=self.payload(**changes))

    def test_valid_ingestion_calculates_power_and_persists(self):
        response = self.post()
        self.assertEqual(response.status_code, 201, response.text)
        record = response.json()['telemetry']
        self.assertEqual(record['power'], 480)
        self.assertEqual(record['energy_wh'], 0)
        history = self.client.get('/api/devices/VEH-001/history').json()
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]['timestamp'], record['timestamp'])

    def test_validation_rejects_missing_invalid_and_extra_fields(self):
        missing = self.payload()
        del missing['voltage']
        self.assertEqual(self.client.post('/api/telemetry', json=missing).status_code, 422)
        for changes in ({'latitude': 92}, {'voltage': -1}, {'current': True},
                        {'rpm': '12'}, {'device_id': 'VEH-999'}, {'power': 8},
                        {'weather': 'sunny'}, {'timestamp': '2026-01-01T00:00:00'},
                        {'timestamp': 1767225600}, {'longitude': '106.8'}):
            with self.subTest(changes=changes):
                self.assertEqual(self.post(**changes).status_code, 422)
        self.assertEqual(self.client.get('/api/devices/VEH-001/history').json(), [])

    def test_rejects_nonfinite_and_malformed_json_without_echo(self):
        import json
        for text in (json.dumps(self.payload(voltage=float('nan'))), '{<script>'):
            result = self.client.post('/api/telemetry', content=text,
                                      headers={'Content-Type': 'application/json'})
            self.assertEqual(result.status_code, 422)
            self.assertNotIn(text, result.text)

    def test_rejects_oversized_and_non_json_bodies(self):
        for headers, code in [({'Content-Type': 'application/json'}, 413),
                              ({'Content-Type': 'text/plain'}, 415)]:
            response = self.client.post('/api/telemetry', content=b'X' * 5000, headers=headers)
            self.assertEqual(response.status_code, code)

    def test_rejects_skewed_sample_without_recording(self):
        for skew in (-31, 6):
            ts = (self.clock.now() + timedelta(seconds=skew)).isoformat()
            self.assertEqual(self.post(timestamp=ts).status_code, 422)
        self.assertEqual(self.client.get('/api/devices/VEH-001/history').json(), [])

    def test_duplicate_canonical_timestamp_does_not_change_history_or_energy(self):
        self.assertEqual(self.post().status_code, 201)
        equivalent = self.clock.now().astimezone(timezone(timedelta(hours=7))).isoformat()
        result = self.post(timestamp=equivalent, current=19)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json(), {'status': 'duplicate'})
        history = self.client.get('/api/devices/VEH-001/history').json()
        self.assertEqual([(x['current'], x['energy_wh']) for x in history], [(10, 0)])

    def test_rejects_out_of_order_without_modifying_history(self):
        self.assertEqual(self.post().status_code, 201)
        old = (self.clock.now() - timedelta(seconds=1)).isoformat()
        self.assertEqual(self.post(timestamp=old, current=90).status_code, 409)
        self.assertEqual(len(self.client.get('/api/devices/VEH-001/history').json()), 1)

    def test_energy_uses_actual_elapsed_seconds_and_trapezoidal_power(self):
        self.assertEqual(self.post(voltage=36, current=10).status_code, 201)
        self.clock.advance(2.5)
        result = self.post(voltage=72, current=10)
        self.assertEqual(result.status_code, 201)
        self.assertAlmostEqual(result.json()['telemetry']['energy_wh'], 0.375)

    def test_energy_and_timestamps_are_independent_per_device(self):
        self.assertEqual(self.post().status_code, 201)
        self.assertEqual(self.post(device_id='VEH-002').status_code, 201)
        self.clock.advance(3)
        self.assertGreater(self.post().json()['telemetry']['energy_wh'], 0)
        self.assertEqual(self.post(device_id='VEH-003').json()['telemetry']['energy_wh'], 0)

    def test_skips_offline_energy_gap_and_resumes_after_next_pair(self):
        self.assertEqual(self.post().status_code, 201)
        self.clock.advance(7)
        self.assertEqual(self.post().json()['telemetry']['energy_wh'], 0)
        self.clock.advance(3)
        self.assertAlmostEqual(self.post().json()['telemetry']['energy_wh'], 0.4)

    def devices(self):
        return {item['device_id']: item for item in self.client.get('/api/devices').json()}

    def test_device_goes_offline_at_five_seconds_then_recovers(self):
        self.assertFalse(self.devices()['VEH-001']['online'])
        self.assertEqual(self.post().status_code, 201)
        self.clock.advance(4.99)
        self.assertTrue(self.devices()['VEH-001']['online'])
        self.clock.advance(.01)
        self.assertFalse(self.devices()['VEH-001']['online'])
        self.assertEqual(self.post().status_code, 201)
        self.assertTrue(self.devices()['VEH-001']['online'])

    def test_rejected_or_duplicate_samples_do_not_refresh_online_status(self):
        first = self.payload()
        self.assertEqual(self.post().status_code, 201)
        self.clock.advance(4)
        self.assertEqual(self.client.post('/api/telemetry', json=first).status_code, 200)
        self.assertEqual(self.post(temperature=100000).status_code, 422)
        self.clock.advance(1)
        self.assertFalse(self.devices()['VEH-001']['online'])

    def test_alerts_record_threshold_crossings_without_spam(self):
        self.assertEqual(self.post(temperature=80, current=100).status_code, 201)
        for temp, amps in ((90, 120), (95, 130), (70, 90), (88, 110)):
            self.clock.advance(1)
            self.assertEqual(self.post(temperature=temp, current=amps).status_code, 201)
        alerts = self.client.get('/api/devices/VEH-001/alerts').json()
        self.assertCountEqual([x['kind'] for x in alerts],
                              ['overtemperature', 'overcurrent'] * 2)
        self.assertTrue(all(x['device_id'] == 'VEH-001' for x in alerts))

    def test_restart_preserves_energy_history_and_duplicate_guard(self):
        self.assertEqual(self.post().status_code, 201)
        self.clock.advance(3)
        latest = self.payload()
        self.assertAlmostEqual(self.post().json()['telemetry']['energy_wh'], 0.4)
        # Same persisted file, new app lifecycle, no heartbeat from the old process.
        with TestClient(create_app(self.db, clock=self.clock), base_url="http://localhost") as restarted:
            devices = restarted.get('/api/devices').json()
            self.assertFalse(devices[0]['online'])
            self.assertAlmostEqual(devices[0]['latest']['energy_wh'], 0.4)
            self.assertEqual(restarted.post('/api/telemetry', json=latest).status_code, 200)
            self.clock.advance(2)
            result = restarted.post('/api/telemetry', json=self.payload())
            self.assertAlmostEqual(result.json()['telemetry']['energy_wh'], 0.4)

    def test_history_limits_order_and_device_id_validation(self):
        for i in range(3):
            self.clock.advance(1)
            self.assertEqual(self.post(rpm=i).status_code, 201)
        response = self.client.get('/api/devices/VEH-001/history?limit=2')
        self.assertEqual([x['rpm'] for x in response.json()], [1, 2])
        self.assertEqual(self.client.get('/api/devices/VEH-001/history?limit=99999').status_code, 422)
        self.assertEqual(self.client.get('/api/devices/not-a-device/history').status_code, 404)

    def test_retention_bounds_history_without_resetting_total(self):
        with TestClient(create_app(self.db, clock=self.clock, retention=2), base_url="http://localhost") as small:
            for i in range(4):
                self.clock.advance(1.5)
                result = small.post('/api/telemetry', json=self.payload(rpm=i))
                self.assertEqual(result.status_code, 201)
            self.assertAlmostEqual(result.json()['telemetry']['energy_wh'], 0.6)
            rows = small.get('/api/devices/VEH-001/history').json()
            self.assertEqual([x['rpm'] for x in rows], [2, 3])
