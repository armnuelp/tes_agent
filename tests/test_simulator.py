import random
import unittest
from datetime import datetime, timezone

from simulator import Vehicle


class SimulatorTests(unittest.TestCase):
    def test_three_seeds_generate_independent_signals(self):
        now = datetime.now(timezone.utc)
        vehicles = [Vehicle(f'VEH-00{i}', random.Random(i)) for i in (1, 2, 3)]
        data = [vehicle.sample(now) for vehicle in vehicles]
        self.assertEqual(len({item['device_id'] for item in data}), 3)
        self.assertEqual(len({item['rpm'] for item in data}), 3)
        for item in data:
            self.assertEqual(set(item), {'device_id', 'timestamp', 'voltage', 'current',
                                         'rpm', 'temperature', 'latitude', 'longitude'})

    def test_cycle_includes_every_fault_and_recovery(self):
        from simulator import FAULT_CYCLE
        self.assertEqual(set(FAULT_CYCLE), {'valid', 'invalid', 'missing', 'duplicate',
                         'out_of_order', 'disconnect', 'overtemperature', 'overcurrent'})
        self.assertGreaterEqual(FAULT_CYCLE.count('valid'), 2)

    def test_faults_are_repeatable_and_do_not_mutate_previous_sample(self):
        vehicle = Vehicle('VEH-001', random.Random(1))
        valid = vehicle.sample(datetime.now(timezone.utc))
        self.assertEqual(vehicle.fault('duplicate', valid, valid), valid)
        self.assertLess(vehicle.fault('out_of_order', valid, valid)['timestamp'], valid['timestamp'])
        self.assertNotIn('rpm', vehicle.fault('missing', valid, valid))
        self.assertIn('rpm', valid)
        self.assertLess(vehicle.fault('invalid', valid, valid)['voltage'], 0)
        self.assertIsNone(vehicle.fault('disconnect', valid, valid))
