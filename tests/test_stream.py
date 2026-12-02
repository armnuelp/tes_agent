import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from starlette.websockets import WebSocketDisconnect
from tests import test_system


class StreamTests(unittest.TestCase):
    setUp = test_system.SystemTests.setUp
    payload = test_system.SystemTests.payload
    post = test_system.SystemTests.post

    def test_dashboard_serves_local_assets_with_csp(self):
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        self.assertIn('Vehicle Telemetry', response.text)
        self.assertIn("script-src 'self'", response.headers['content-security-policy'])
        for name in ('dashboard.css', 'dashboard.js'):
            self.assertEqual(self.client.get('/static/' + name).status_code, 200)

    def test_socket_streams_telemetry_and_reconnect_backfills(self):
        with self.client.websocket_connect('/ws', headers={'Host': 'localhost'}) as ws:
            self.assertEqual(ws.receive_json()['type'], 'snapshot')
            self.assertEqual(self.post(temperature=90).status_code, 201)
            frame = ws.receive_json()
            self.assertEqual(frame['type'], 'telemetry')
            self.assertEqual(frame['telemetry']['temperature'], 90)
            self.assertEqual(frame['alerts'][0]['kind'], 'overtemperature')
        self.clock.advance(1)
        self.assertEqual(self.post().status_code, 201)
        with self.client.websocket_connect('/ws', headers={'Host': 'localhost'}) as ws:
            frame = ws.receive_json()
            self.assertEqual(len(frame['history']['VEH-001']), 2)
            self.assertEqual(len(frame['alerts']['VEH-001']), 1)

    def test_reject_cross_origin_http_and_websocket(self):
        headers = {'Origin': 'https://untrusted.example'}
        self.assertEqual(self.client.post('/api/telemetry', json=self.payload(), headers=headers).status_code, 403)
        self.assertEqual(self.client.get('/api/devices', headers={'Host': 'untrusted.example'}).status_code, 400)
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect('/ws', headers={**headers, 'Host': 'localhost'}):
                pass

    def test_older_retained_duplicate_is_still_idempotent(self):
        previous = self.payload()
        self.assertEqual(self.post().status_code, 201)
        self.clock.advance(1)
        self.assertEqual(self.post().status_code, 201)
        self.assertEqual(self.client.post('/api/telemetry', json=previous).json(), {'status': 'duplicate'})

    def test_parallel_posts_only_accept_one_sample(self):
        data = self.payload()
        with ThreadPoolExecutor(max_workers=4) as pool:
            codes = list(pool.map(lambda _: self.client.post('/api/telemetry', json=data).status_code, range(8)))
        self.assertCountEqual(codes, [201] + [200] * 7)

    def test_socket_announces_offline_without_new_telemetry(self):
        with self.client.websocket_connect('/ws', headers={'Host': 'localhost'}) as ws:
            self.assertEqual(ws.receive_json()['type'], 'snapshot')
            self.assertEqual(self.post().status_code, 201)
            self.assertEqual(ws.receive_json()['type'], 'telemetry')
            self.clock.advance(5)
            # The watcher runs on the test event loop; allow its 250ms tick.
            import time; time.sleep(.35)
            event = ws.receive_json()
            self.assertEqual(event['type'], 'status')
            self.assertFalse(event['devices'][0]['online'])

    def test_timezone_conversion_overflow_is_validation_error(self):
        for timestamp in ('0001-01-01T00:00:00+01:00', '9999-12-31T23:59:59-01:00'):
            self.assertEqual(self.post(timestamp=timestamp).status_code, 422)

    def test_sample_cannot_bridge_large_device_clock_gap(self):
        old = (self.clock.now() - timedelta(seconds=15)).isoformat()
        self.assertEqual(self.post(timestamp=old).status_code, 201)
        self.assertEqual(self.post().json()['telemetry']['energy_wh'], 0)
