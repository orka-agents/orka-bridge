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

    def test_deadline_retries_only_once_and_keeps_the_failed_stage(self):
        def stalled(started, progress, connected):
            progress('booting')
            progress('services')
            desktop.expired(None, None)

        with (patch.object(desktop, 'attempt', side_effect=stalled) as attempt,
              patch.object(desktop.select, 'select', return_value=([], [], [])),
              patch.object(desktop.signal, 'alarm', create=True) as alarm,
              patch.object(desktop, 'report') as report):
            with self.assertRaises(TimeoutError):
                desktop.run()
            self.assertEqual(attempt.call_count, 2)
            self.assertEqual(alarm.call_args_list, [call(75), call(0), call(75), call(0)])
            self.assertEqual([r.args[0] for r in report.call_args_list],
                             ['booting', 'services', 'retrying', 'booting', 'services', 'timeout'])

    def test_an_already_verified_guest_is_never_replaced(self):
        with (patch.object(desktop, 'attempt', side_effect=lambda start, stage, ready: ready(None, None)) as attempt,
              patch.object(desktop.signal, 'alarm', create=True),
              patch.object(desktop, 'hold', side_effect=RuntimeError)):
            with self.assertRaises(RuntimeError):
                desktop.run()
            self.assertEqual(attempt.call_count, 1)

    def test_window_closing_during_boot_cancels_another_attempt(self):
        with (patch.object(desktop, 'attempt', side_effect=EOFError) as attempt,
              patch.object(desktop.signal, 'alarm', create=True)):
            desktop.run()
            self.assertEqual(attempt.call_count, 1)
