import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from teststation.safe_hold import Controller, Limit, MemoryHardware


class Inbox:
    def __init__(self):
        self.messages = []
    def notify(self, details):
        self.messages.append(details)


class SafeHoldTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.hw, self.inbox = MemoryHardware(), Inbox()
        self.pins = {'enable': False, 'brake': True}
        self.authorize = lambda operator, token, incident: operator == 'engineer' and token == 'approved'
        self.station = self.make()
        self.station.sample('temperature', 25)

    def make(self):
        return Controller(self.hw, self.inbox, self.root,
            {'temperature': Limit(0, 80)}, self.pins, self.authorize)

    def trip(self):
        self.station.set_output(True)
        self.station.sample('temperature', 95)

    def test_over_limit_stops_sets_pins_snapshots_and_notifies(self):
        self.trip()
        self.assertFalse(self.hw.outputs_enabled)
        self.assertEqual(self.hw.pins, self.pins)
        self.assertEqual(self.station.status()['state'], 'SAFE_HOLD')
        alert = self.inbox.messages[-1]
        self.assertEqual(alert['value'], 95)
        self.assertEqual(alert['sensor'], 'temperature')
        self.assertEqual(alert['limits'], {'minimum': 0, 'maximum': 80})
        snapshot = json.loads(Path(alert['snapshot']).read_text())
        self.assertEqual(snapshot['events'][-1]['event'], 'breach')
        self.assertTrue(any(e['event'] == 'output' for e in snapshot['events']))

    def test_normal_readings_do_not_release(self):
        self.trip()
        self.station.sample('temperature', 25)
        with self.assertRaises(RuntimeError):
            self.station.set_output(True)
        self.assertEqual(self.station.status()['state'], 'SAFE_HOLD')

    def test_bad_authorization_denied(self):
        self.trip()
        self.station.sample('temperature', 25)
        with self.assertRaises(PermissionError):
            self.station.release('robot', 'invalid')
        self.assertEqual(self.station.status()['state'], 'SAFE_HOLD')

    def test_default_authorization_denies(self):
        station = Controller(self.hw, self.inbox, self.root / 'default',
            {'temperature': Limit(0, 80)}, self.pins)
        station.sample('temperature', 95)
        station.sample('temperature', 25)
        with self.assertRaises(PermissionError):
            station.release('human', 'anything')

    def test_human_release_never_restarts_outputs(self):
        self.trip()
        incident = self.station.status()['incident']['id']
        self.station.sample('temperature', 25)
        self.station.release('engineer', 'approved')
        self.assertEqual(self.station.status()['state'], 'READY')
        self.assertFalse(self.hw.outputs_enabled)
        self.assertEqual(self.hw.pins, self.pins)
        self.assertFalse((self.root / 'hold-latch.json').exists())
        self.assertTrue((self.root / f'release-{incident}.json').exists())
        self.station.set_output(True)
        self.assertTrue(self.hw.outputs_enabled)

    def test_still_over_limit_cannot_release(self):
        self.trip()
        with self.assertRaises(RuntimeError):
            self.station.release('engineer', 'approved')

    def test_lower_limit_and_nonfinite_trip(self):
        for value in (-1, float('nan'), float('inf'), -float('inf')):
            with self.subTest(value=value):
                self.station.sample('temperature', value)
                self.assertEqual(self.station.status()['state'], 'SAFE_HOLD')

    def test_boundary_values_valid(self):
        for value in (0, 80):
            self.station.sample('temperature', value)
            self.assertEqual(self.station.status()['state'], 'READY')

    def test_repeated_breach_keeps_incident_and_new_snapshots(self):
        self.trip()
        incident = self.station.status()['incident']['id']
        self.station.sample('temperature', 96)
        self.assertEqual(incident, self.station.status()['incident']['id'])
        self.assertEqual(len(list(self.root.glob('snapshot-*.json'))), 2)

    def test_restart_cannot_clear_hold(self):
        self.trip()
        incident = self.station.status()['incident']['id']
        restarted = self.make()
        self.assertEqual(restarted.status()['state'], 'SAFE_HOLD')
        self.assertEqual(restarted.status()['incident']['id'], incident)
        with self.assertRaises(RuntimeError):
            restarted.set_output(True)

    def test_corrupt_latch_fails_closed(self):
        (self.root / 'hold-latch.json').write_text('broken')
        self.assertEqual(self.make().status()['state'], 'SAFE_HOLD')

    def test_stop_failure_attempts_pins_and_blocks_release(self):
        with patch.object(self.hw, 'stop_outputs', side_effect=OSError('broken stop')):
            self.station.sample('temperature', 95)
        self.assertEqual(self.hw.pins, self.pins)
        self.assertTrue(self.station.status()['safety_errors'])
        self.station.sample('temperature', 25)
        with self.assertRaises(RuntimeError):
            self.station.release('engineer', 'approved')
        self.station.retry_safety()
        self.station.release('engineer', 'approved')

    def test_pin_failure_still_stops_outputs(self):
        self.station.set_output(True)
        with patch.object(self.hw, 'set_safe_pins', side_effect=OSError('broken pins')):
            self.station.sample('temperature', 95)
        self.assertFalse(self.hw.outputs_enabled)
        self.assertTrue(self.station.status()['safety_errors'])

    def test_disk_and_notification_errors_keep_hold(self):
        with patch.object(self.station, '_write_json', side_effect=OSError('disk full')):
            with patch.object(self.inbox, 'notify', side_effect=OSError('offline')):
                self.trip()
        self.assertEqual(self.station.status()['state'], 'SAFE_HOLD')
        self.assertEqual(len(self.station.status()['delivery_errors']), 3)
        self.assertFalse(self.hw.outputs_enabled)

    def test_missing_sensor_blocks_enable_and_release(self):
        station = Controller(self.hw, self.inbox, self.root / 'multi',
            {'temperature': Limit(0, 80), 'pressure': Limit(0, 10)}, self.pins, self.authorize)
        station.sample('temperature', 25)
        with self.assertRaises(RuntimeError):
            station.set_output(True)
        station.sample('temperature', 95)
        station.sample('temperature', 25)
        with self.assertRaises(RuntimeError):
            station.release('engineer', 'approved')
        station.sample('pressure', 5)
        station.release('engineer', 'approved')

    def test_release_audit_failure_keeps_hold(self):
        self.trip()
        self.station.sample('temperature', 25)
        with patch.object(self.station, '_write_json', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.station.release('engineer', 'approved')
        self.assertEqual(self.station.status()['state'], 'SAFE_HOLD')
        self.assertTrue((self.root / 'hold-latch.json').exists())

    def test_interactive_demo_full_human_release(self):
        from teststation.safe_hold.demo import main
        output = io.StringIO()
        commands = iter(['on', 'trip', 'on', 'read 25', 'release', 'status', 'quit'])
        def human_input(prompt):
            if prompt == 'Human operator name: ':
                return 'engineer'
            if prompt == 'Approval: ':
                return output.getvalue().split('To approve, type: ')[-1].splitlines()[0]
            return next(commands)
        with contextlib.redirect_stdout(output), patch('builtins.input', human_input):
            with patch('sys.argv', ['demo', '--data-dir', str(self.root / 'demo')]):
                main()
        transcript = output.getvalue()
        self.assertIn('Outputs are locked during Safe-Hold', transcript)
        self.assertIn('HUMAN ACTION REQUIRED', transcript)
        self.assertIn('Demo ended with outputs off and pins safe.', transcript)
        self.assertFalse((self.root / 'demo' / 'hold-latch.json').exists())
        self.assertEqual(len(list((self.root / 'demo').glob('release-*.json'))), 1)


if __name__ == '__main__':
    unittest.main()
