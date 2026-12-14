import io
import unittest
from unittest.mock import call, patch

import desktop


class DesktopTests(unittest.TestCase):
    def test_guest_is_held_until_input_closes_and_every_wake_is_rechecked(self):
        with (patch.object(desktop.sys, 'stdin', io.StringIO('check\nwake\nwake\n')),
              patch.object(desktop.time, 'sleep'),
              patch.object(desktop, 'report') as report,
              patch.object(desktop.macos, 'supervisor_call') as control,
              patch.object(desktop.snapshot, 'check_live') as check):
            self.assertEqual(desktop.hold('vm', 'health', 0), 5)
            self.assertEqual(control.call_args_list, [
                call('vm', b'P', 1), call('vm', b'R', 2), call('vm', b'P', 3), call('vm', b'R', 4)])
            self.assertEqual(check.call_args_list, [call('health')] * 3)
            self.assertEqual([v.args[0] for v in report.call_args_list], ['ready', 'checked', 'woke', 'woke'])

    def test_failed_challenge_never_reports_a_successful_wake(self):
        with (patch.object(desktop.sys, 'stdin', io.StringIO('wake\n')),
              patch.object(desktop.time, 'sleep'),
              patch.object(desktop, 'report') as report,
              patch.object(desktop.macos, 'supervisor_call'),
              patch.object(desktop.snapshot, 'check_live', side_effect=RuntimeError)):
            with self.assertRaises(RuntimeError):
                desktop.hold('vm', 'health', 0)
            self.assertEqual(report.call_count, 1)
