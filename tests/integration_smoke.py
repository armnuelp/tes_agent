"""Real TCP/WS smoke + lightweight CPU/RSS measurement on loopback only."""
import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import urlopen

import websockets

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT / '.scratch'
SCRATCH.mkdir(exist_ok=True)


def proc_metrics(pid):
    status = Path(f'/proc/{pid}/status').read_text()
    rss = int(next(line.split()[1] for line in status.splitlines() if line.startswith('VmRSS:')))
    stat = Path(f'/proc/{pid}/stat').read_text().split()
    return rss, int(stat[13]) + int(stat[14])


async def exercise(port, server):
    url = f'http://127.0.0.1:{port}'
    async with websockets.connect(f'ws://127.0.0.1:{port}/ws', origin=url) as ws:
        assert json.loads(await asyncio.wait_for(ws.recv(), 3))['type'] == 'snapshot'
        simulator = subprocess.Popen([sys.executable, 'simulator.py', '--url', url, '--seconds', '17',
                                      '--fault-rate', '0.06'], cwd=ROOT, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True)
        rss = []
        start = time.monotonic()
        _, ticks_start = proc_metrics(server.pid)
        try:
            received = set()
            while len(received) < 3:
                event = json.loads(await asyncio.wait_for(ws.recv(), 5))
                if event['type'] == 'telemetry':
                    received.add(event['telemetry']['device_id'])
                for device in event.get('devices', []):
                    if device['online']:
                        received.add(device['device_id'])
            while simulator.poll() is None:
                rss.append(proc_metrics(server.pid)[0])
                await asyncio.sleep(.5)
            output, _ = simulator.communicate(timeout=2)
            assert simulator.returncode == 0, output
            for marker in ('valid: 201', 'invalid: rejected 422', 'missing: rejected 422',
                           'out_of_order: rejected 409', 'duplicate: 200', 'disconnected (simulated)',
                           'overtemperature: 201', 'overcurrent: 201'):
                assert marker in output, output
            print('All injected fault and threshold cases observed.')
            devices = json.load(urlopen(url + '/api/devices', timeout=3))
            assert len(devices) == 3 and all(d['online'] for d in devices), devices
            assert all(d['latest']['energy_wh'] > 0 for d in devices), devices
            with urlopen(url + '/') as response:
                assert response.status == 200 and b'Vehicle Telemetry' in response.read()
            elapsed = time.monotonic() - start
            _, ticks_end = proc_metrics(server.pid)
            cpu = (ticks_end-ticks_start)/os.sysconf('SC_CLK_TCK')/elapsed*100
            print('Live vehicle IDs:', ', '.join(sorted(received)))
            print('Simulator accepted messages:', output.count('201'))
            print('Server RSS sampled peak: %.1f MiB' % (max(rss)/1024))
            print('Server CPU average during simulation: %.2f%% of one core over %.1f s' % (cpu, elapsed))
            deadline = time.monotonic() + 7
            while True:
                event = json.loads(await asyncio.wait_for(ws.recv(), max(.1, deadline-time.monotonic())))
                if event['type'] == 'status' and all(not d['online'] for d in event['devices']):
                    break
            print('WebSocket offline transition: all three vehicles offline')
        finally:
            if simulator.poll() is None:
                simulator.terminate()
                simulator.wait(timeout=3)


def main():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    # Use a benchmark-local, dedicated database for this server process.
    database = SCRATCH / f'integration-{os.getpid()}.sqlite3'
    server = subprocess.Popen([sys.executable, '-m', 'app.main', '--port', str(port), '--db', str(database)], cwd=ROOT,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        for _ in range(100):
            if server.poll() is not None:
                raise RuntimeError(server.stdout.read())
            try:
                with urlopen(f'http://127.0.0.1:{port}/api/devices', timeout=.2):
                    break
            except OSError:
                time.sleep(.1)
        else:
            raise RuntimeError('server did not start')
        asyncio.run(exercise(port, server))
        print('Integration smoke: PASS')
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
        print('Test server stopped (return code):', server.returncode)


if __name__ == '__main__':
    main()
