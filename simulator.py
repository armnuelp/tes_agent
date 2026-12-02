"""Three independent local vehicle producers; no external services needed."""
import argparse
import json
import random
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

# Every fault appears in the first 16 ticks, then periodic randomized faults.
FAULT_CYCLE = ('valid', 'valid', 'invalid', 'valid', 'missing', 'valid',
               'duplicate', 'valid', 'out_of_order', 'valid', 'disconnect',
               'valid', 'overtemperature', 'valid', 'overcurrent', 'valid')


class Vehicle:
    def __init__(self, device_id, rng):
        self.device_id, self.rng = device_id, rng
        self.latitude = -6.20 + int(device_id[-1]) * .02
        self.longitude = 106.80 + int(device_id[-1]) * .02

    def sample(self, now):
        self.latitude += self.rng.uniform(-.0001, .0001)
        self.longitude += self.rng.uniform(-.0001, .0001)
        return dict(device_id=self.device_id, timestamp=now.isoformat(),
                    voltage=round(self.rng.uniform(44, 52), 2),
                    current=round(self.rng.uniform(8, 24), 2),
                    rpm=round(self.rng.uniform(650, 3300)),
                    temperature=round(self.rng.uniform(34, 74), 2),
                    latitude=round(self.latitude, 6), longitude=round(self.longitude, 6))

    def fault(self, kind, sample, previous):
        if kind == 'disconnect':
            return None
        data = sample.copy()
        if kind == 'duplicate':
            return previous.copy() if previous is not None else data
        if kind == 'out_of_order':
            data['timestamp'] = (datetime.fromisoformat(data['timestamp']) -
                                 timedelta(seconds=2)).isoformat()
        elif kind == 'missing':
            del data['rpm']
        elif kind == 'invalid':
            data['voltage'] = -1
        elif kind == 'overtemperature':
            data['temperature'] = 93
        elif kind == 'overcurrent':
            data['current'] = 125
        return data


def run(url='http://127.0.0.1:8000', seconds=None, seed=1, fault_rate=.06):
    vehicles = [Vehicle(f'VEH-00{i}', random.Random(seed + i)) for i in (1, 2, 3)]
    picker = random.Random(seed)
    previous = {v.device_id: None for v in vehicles}
    started, tick = time.monotonic(), 0

    def transmit(vehicle, now, kind):
        sample = vehicle.sample(now)
        outgoing = vehicle.fault(kind, sample, previous[vehicle.device_id])
        if outgoing is None:
            print(f'{vehicle.device_id} disconnected (simulated)', flush=True)
            return
        request = Request(url.rstrip('/') + '/api/telemetry',
                          data=json.dumps(outgoing).encode('utf-8'),
                          headers={'Content-Type': 'application/json'}, method='POST')
        try:
            with urlopen(request, timeout=.8) as response:
                if response.status == 201:
                    previous[vehicle.device_id] = outgoing
                print(f'{vehicle.device_id} {kind}: {response.status}', flush=True)
        except HTTPError as exc:
            print(f'{vehicle.device_id} {kind}: rejected {exc.code}', flush=True)
        except (URLError, TimeoutError, OSError) as exc:
            print(f'{vehicle.device_id} connection failure: {exc}', flush=True)

    # Independent RNG and sender per vehicle, scheduled at one-second ticks.
    with ThreadPoolExecutor(max_workers=3) as pool:
        while seconds is None or time.monotonic() - started < seconds:
            now = datetime.now(timezone.utc)
            futures = []
            for i, vehicle in enumerate(vehicles):
                if fault_rate == 0:
                    kind = 'valid'
                elif tick < len(FAULT_CYCLE):
                    kind = FAULT_CYCLE[(tick + i*5) % len(FAULT_CYCLE)]
                else:
                    kind = picker.choice(FAULT_CYCLE[2:]) if picker.random() < fault_rate else 'valid'
                futures.append(pool.submit(transmit, vehicle, now, kind))
            for future in futures:
                future.result()
            tick += 1
            time.sleep(max(0, started + tick - time.monotonic()))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Simulate 3 vehicles at one-second intervals')
    parser.add_argument('--url', default='http://127.0.0.1:8000')
    parser.add_argument('--seconds', type=float, default=None)
    parser.add_argument('--seed', type=int, default=1)
    parser.add_argument('--fault-rate', type=float, default=.06)
    args = parser.parse_args()
    if not 0 <= args.fault_rate <= 1:
        parser.error('--fault-rate must be in [0, 1]')
    run(args.url, args.seconds, args.seed, args.fault_rate)
