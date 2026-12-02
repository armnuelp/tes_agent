"""Focused regression coverage for resource bounds and hostile inputs."""
import asyncio
import sqlite3
import unittest

from contextlib import closing

from tests import test_system
from app.main import Hub


class ReliabilityTests(unittest.TestCase):
    setUp = test_system.SystemTests.setUp
    payload = test_system.SystemTests.payload
    post = test_system.SystemTests.post

    def test_chunked_body_cannot_bypass_limit(self):
        def chunks():
            for _ in range(20):
                yield b'x' * 400
        result = self.client.post('/api/telemetry', content=chunks(),
                                  headers={'Content-Type': 'application/json'})
        self.assertEqual(result.status_code, 413)

    def test_sql_and_script_payloads_do_not_mutate_data(self):
        for device in ("VEH-001'; DROP TABLE telemetry;--", '<script>alert(1)</script>'):
            result = self.post(device_id=device)
            self.assertEqual(result.status_code, 422)
            self.assertNotIn(device, result.text)
        self.assertEqual(self.post().status_code, 201)
        self.assertEqual(len(self.client.get('/api/devices/VEH-001/history').json()), 1)

    def test_failed_transaction_rolls_back_sample_energy_and_alerts(self):
        self.assertEqual(self.post().status_code, 201)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("CREATE TRIGGER reject_alert BEFORE INSERT ON alerts "
                       "BEGIN SELECT RAISE(ABORT, 'test rollback'); END")
            db.commit()
        self.clock.advance(1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.post(temperature=90)
        rows = self.client.get('/api/devices/VEH-001/history').json()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['energy_wh'], 0)
        self.assertEqual(self.client.get('/api/devices/VEH-001/alerts').json(), [])
        with closing(sqlite3.connect(self.db)) as db:
            db.execute('DROP TRIGGER reject_alert')
            db.commit()
        self.assertEqual(self.post().status_code, 201)

    def test_alert_history_is_bounded(self):
        for i in range(205):
            self.clock.advance(.1)
            self.assertEqual(self.post(temperature=90 if i % 2 else 40).status_code, 201)
        rows = self.client.get('/api/devices/VEH-001/alerts?limit=100').json()
        self.assertEqual(len(rows), 100)
        self.assertGreater(rows[0]['id'], rows[-1]['id'])
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM alerts').fetchone()[0], 100)

    def test_server_busy_returns_retryable_error_without_sql_details(self):
        with closing(sqlite3.connect(self.db, timeout=1)) as db:
            db.execute('BEGIN IMMEDIATE')
            response = self.post()
            self.assertEqual(response.status_code, 503)
            self.assertNotIn('locked', response.text)
            self.assertEqual(response.headers['retry-after'], '1')
            db.rollback()
        self.assertEqual(self.post().status_code, 201)


class HubTests(unittest.IsolatedAsyncioTestCase):
    async def test_slow_client_buffer_stays_bounded_and_requests_resync(self):
        hub = Hub()
        queue = asyncio.Queue(maxsize=1)
        hub.queues.add(queue)
        for i in range(1000):
            hub.publish({'value': i})
        self.assertEqual(queue.qsize(), 1)
        self.assertIsNone(queue.get_nowait())
        hub.disconnect(queue)
        self.assertEqual(len(hub.queues), 0)

    async def test_simultaneous_connection_capacity_is_enforced(self):
        class Socket:
            async def accept(self):
                await asyncio.sleep(.001)
            async def close(self, **kwargs):
                pass
        hub = Hub(max_clients=2)
        result = await asyncio.gather(*(hub.connect(Socket()) for _ in range(8)))
        self.assertEqual(sum(queue is not None for queue in result), 2)
        self.assertEqual(len(hub.queues), 2)
