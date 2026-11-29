"""Regression tests for the battery pause prompt's trigger and actions."""

import threading
import unittest
from unittest.mock import Mock, patch

from app import TrayApplication
from battery_pause import BatteryPausePrompt, PROMPT_DELAY_SECONDS, PROMPT_SECONDS


class BatteryPauseTests(unittest.TestCase):
    def setUp(self):
        self.root = Mock()
        self.can_pause = Mock(return_value=True)
        self.pause = Mock()
        with patch("battery_pause.tk.StringVar"):
            self.prompt = BatteryPausePrompt(self.root, self.can_pause, self.pause, Mock())

        self.now = 100.0
        self.ac = True
        self.enterContext(patch("battery_pause.time.monotonic", side_effect=lambda: self.now))
        self.enterContext(patch("battery_pause._read_ac_power", side_effect=lambda: self.ac))
        self.show = self.enterContext(patch.object(self.prompt, "_show", side_effect=self.show_window))

    def show_window(self):
        self.prompt._window = Mock()
        self.prompt._deadline = self.now + PROMPT_SECONDS

    def switch_to_battery(self):
        self.prompt._poll()
        self.ac = False
        self.prompt._poll()

    def advance(self, seconds):
        self.now += seconds
        self.prompt._poll()

    def show_prompt(self):
        self.switch_to_battery()
        self.advance(PROMPT_DELAY_SECONDS)

    def test_already_on_battery_at_start_only_prompts_after_later_transition(self):
        self.ac = False
        self.prompt.start()
        self.advance(PROMPT_DELAY_SECONDS)
        self.show.assert_not_called()

        self.ac = True
        self.show_prompt()
        self.prompt._poll()
        self.show.assert_called_once_with()

    def test_waits_three_seconds_before_showing(self):
        self.switch_to_battery()
        self.show.assert_not_called()
        self.advance(2.75)
        self.show.assert_not_called()
        self.advance(0.25)
        self.show.assert_called_once_with()

    def test_paused_switch_is_consumed_before_monitoring_resumes(self):
        self.can_pause.return_value = False
        self.switch_to_battery()
        self.can_pause.return_value = True
        self.advance(PROMPT_DELAY_SECONDS)
        self.show.assert_not_called()

    def test_pausing_during_delay_cancels_even_if_monitoring_resumes(self):
        self.switch_to_battery()
        self.can_pause.return_value = False
        self.advance(1)
        self.can_pause.return_value = True
        self.advance(PROMPT_DELAY_SECONDS)
        self.show.assert_not_called()

    def test_reconnecting_during_delay_restarts_wait_on_next_switch(self):
        self.switch_to_battery()
        self.ac = True
        self.advance(1)
        self.switch_to_battery()
        self.advance(PROMPT_DELAY_SECONDS - 1)
        self.show.assert_not_called()
        self.advance(1)
        self.show.assert_called_once_with()

    def test_unknown_power_status_cannot_create_a_transition(self):
        self.prompt._poll()
        self.ac = None
        self.prompt._poll()
        self.ac = False
        self.prompt._poll()
        self.advance(PROMPT_DELAY_SECONDS)
        self.show.assert_not_called()

    def test_timeout_dismisses_and_keeps_monitoring(self):
        self.show_prompt()
        window = self.prompt._window
        self.advance(1)
        self.prompt._countdown.set.assert_called_with(f"{PROMPT_SECONDS - 1} 秒后关闭")

        self.advance(PROMPT_SECONDS - 1)
        self.prompt._poll()
        window.destroy.assert_called_once_with()
        self.show.assert_called_once_with()
        self.pause.assert_not_called()

    def test_reconnecting_or_stopping_dismisses_the_prompt(self):
        for stop_monitoring in (False, True):
            with self.subTest(stop_monitoring=stop_monitoring):
                self.ac = True
                self.show_prompt()
                window = self.prompt._window
                if stop_monitoring:
                    self.can_pause.return_value = False
                else:
                    self.ac = True
                self.prompt._poll()
                window.destroy.assert_called_once_with()
                self.assertIsNone(self.prompt._window)
        self.pause.assert_not_called()

    def test_accepting_pause_calls_existing_pause_path_once(self):
        self.show_prompt()
        self.prompt._accept_pause()
        self.prompt._accept_pause()
        self.pause.assert_called_once_with()

    def test_expired_or_stale_click_cannot_pause(self):
        for case in ("expired", "plugged in", "stopped"):
            with self.subTest(case=case):
                self.ac = True
                self.can_pause.return_value = True
                self.show_prompt()
                if case == "expired":
                    self.now += PROMPT_SECONDS
                elif case == "plugged in":
                    self.ac = True
                else:
                    self.can_pause.return_value = False
                self.prompt._accept_pause()
                self.assertIsNone(self.prompt._window)
                self.pause.assert_not_called()


class BatteryPauseEligibilityTests(unittest.TestCase):
    def test_only_active_unlocked_monitoring_can_prompt(self):
        app = TrayApplication.__new__(TrayApplication)
        app._service = Mock()
        app._service.app_lock_signal.busy = False
        app._manual_privacy_blur_active = False
        app._shutdown_started = threading.Event()
        app._service.is_running.return_value = True

        for state in ("monitoring", "standby", "lock_warning", "paused", "starting", "locked", "privacy_blur"):
            with self.subTest(state=state):
                app._service.status_snapshot.return_value = (state, "")
                self.assertEqual(
                    app._can_offer_battery_pause(),
                    state in ("monitoring", "standby", "lock_warning"),
                )

        app._service.status_snapshot.return_value = ("monitoring", "")
        app._service.is_running.return_value = False
        self.assertFalse(app._can_offer_battery_pause())

        app._service.is_running.return_value = True
        app._service.app_lock_signal.busy = True
        self.assertFalse(app._can_offer_battery_pause())

        app._service.app_lock_signal.busy = False
        app._registration_cancel_event = threading.Event()
        self.assertFalse(app._can_offer_battery_pause())
