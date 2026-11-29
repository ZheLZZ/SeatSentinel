"""Exercise the keep-awake tray actions, expiry and monitoring handoff."""

import queue
import threading
import unittest
from dataclasses import replace
from unittest.mock import Mock, call, patch

import config
from app import TrayApplication
from app_lock import AppLockSignal
from monitoring_service import MonitoringService
from user_settings import AppSettings


class KeepAwakeTrayTests(unittest.TestCase):
    def setUp(self):
        app = self.app = TrayApplication.__new__(TrayApplication)
        app._shutdown_started = threading.Event()
        app._manual_app_lock = False
        app._manual_lock_preparing = False
        app._manual_privacy_blur_active = True
        app._service = Mock(spec=MonitoringService)
        app._service.app_lock_signal = AppLockSignal()
        app._service.is_running.return_value = False
        app._settings_store = Mock()
        app._settings_store.load.return_value = AppSettings.from_mapping({
            "privacy_blur_hotkey": "Alt+B",
            "app_lock_hotkey": "Alt+N",
            "app_lock_hotkey_enabled": True,
        })
        app._root = Mock()
        app._root.after.side_effect = self.dispatch_tray_action
        app._awake_request = Mock()
        app._awake_error = ""
        app._app_lock_window = Mock()
        app._privacy_hotkey = Mock(hotkey="Alt+B")
        app._app_lock_hotkey = Mock(hotkey="Alt+N")
        app._hotkey_events = queue.SimpleQueue()
        app._new_hotkey = Mock(side_effect=lambda chord: Mock(hotkey=chord))
        app._hide_privacy_blur = Mock()
        app._hide_sedentary_reminder = Mock()
        app._lock_warning_window = Mock()
        app._tray_icon = Mock()
        app._tray_title_text = None
        app._tray_visual_state = False
        self.clock = self.enterContext(patch("app.time.monotonic", return_value=100.0))
        self.enterContext(patch.object(config, "LOCK_MODE", "SYSTEM"))

    @staticmethod
    def dispatch_tray_action(delay, callback, *args):
        if delay == 0:
            callback(*args)

    def test_menu_durations_reset_deadline_without_restarting_monitoring(self):
        menu = self.app._keep_awake_menu()
        items = {item.text: item for item in menu}
        self.assertTrue(items["关闭"].checked)
        for label, hours in (("1 小时", 1), ("2 小时", 2), ("5 小时", 5), ("无限期", 0)):
            with self.subTest(label=label):
                self.clock.return_value += 20
                items[label](self.app._tray_icon)
                self.assertEqual([item.text for item in menu if item.checked], [label])
                expected = self.clock.return_value + hours * 3600 if hours else None
                self.assertEqual(self.app._keep_awake_mode.deadline, expected)
        self.app._service.set_awake_mode.assert_called_once_with(True)
        self.app._awake_request.update.assert_called_once_with(True)
        self.assertIn("无限期", self.app._tray_icon.title)
        self.clock.return_value += 100_000
        self.app._poll_app_lock()
        self.assertTrue(items["无限期"].checked)

    def test_late_lock_is_cancelled_and_expiry_releases_power_request(self):
        self.app._set_keep_awake(1)
        self.assertIn("剩余 1 小时", self.app._tray_icon.title)
        self.clock.return_value = 3699
        self.app._service.app_lock_signal.request()
        self.app._poll_app_lock()
        self.assertEqual(self.app._service.app_lock_signal.state, "cancelled")
        self.assertIsNotNone(self.app._keep_awake_mode)
        self.clock.return_value = 3700
        self.app._poll_app_lock()
        self.app._app_lock_window.show.assert_not_called()
        self.assertIsNone(self.app._keep_awake_mode)
        self.assertEqual(self.app._service.set_awake_mode.call_args_list, [call(True), call(False)])
        self.app._awake_request.update.assert_called_with(False)
        self.assertEqual(self.app._privacy_hotkey.hotkey, "Alt+B")
        self.assertEqual(self.app._app_lock_hotkey.hotkey, "Alt+N")

    def test_mode_hides_overlays_and_disables_lock_shortcuts(self):
        privacy_hotkey, lock_hotkey = self.app._privacy_hotkey, self.app._app_lock_hotkey
        self.app._set_keep_awake(2)
        self.assertFalse(self.app._manual_privacy_blur_active)
        self.app._hide_privacy_blur.assert_called_once()
        self.app._hide_sedentary_reminder.assert_called_once()
        self.app._lock_warning_window.withdraw.assert_called_once()
        self.app._app_lock_window.close.assert_called_once()
        privacy_hotkey.stop.assert_called_once()
        lock_hotkey.stop.assert_called_once()
        self.app._request_manual_app_lock()
        self.app._preview_app_lock()
        self.app._toggle_manual_privacy_blur()
        self.app._app_lock_window.show.assert_not_called()
        self.app._settings_store.load.assert_not_called()
        self.assertFalse(self.app._manual_privacy_blur_active)

    def test_manual_close_keeps_power_request_if_application_monitoring_needs_it(self):
        self.app._set_keep_awake(5)
        items = {item.text: item for item in self.app._keep_awake_menu()}
        items["关闭"](self.app._tray_icon)
        self.assertTrue(items["关闭"].checked)
        self.app._service.is_running.return_value = True
        with patch.object(config, "LOCK_MODE", "APPLICATION"):
            self.app._poll_app_lock()
        self.app._awake_request.update.assert_called_with(True)

    def test_rejected_power_request_leaves_monitoring_unchanged(self):
        self.app._awake_request.update.side_effect = RuntimeError("Windows error")
        with patch("app.messagebox.showerror") as show_error:
            self.app._set_keep_awake(1)
        show_error.assert_called_once()
        self.assertIsNone(self.app._keep_awake_mode)
        self.app._service.set_awake_mode.assert_not_called()

    def test_saved_shortcuts_are_only_restored_when_awake_mode_ends(self):
        self.app._set_keep_awake(1)
        settings = replace(self.app._settings_store.load(), app_lock_hotkey="Ctrl+Shift+N")
        self.app._settings_store.save.side_effect = (
            lambda saved: setattr(self.app._settings_store.load, "return_value", saved)
        )
        candidate = Mock(hotkey="Ctrl+Shift+N")
        self.app._new_hotkey.side_effect = [Mock(hotkey="Alt+B"), candidate]
        self.app._save_hotkey_settings(settings)
        candidate.stop.assert_called_once()
        self.assertIsNone(self.app._app_lock_hotkey)
        self.app._new_hotkey.side_effect = lambda chord: Mock(hotkey=chord)
        self.app._set_keep_awake(None)
        self.assertEqual(self.app._app_lock_hotkey.hotkey, "Ctrl+Shift+N")

    def test_a_displayed_application_lock_cannot_be_dismissed_by_awake_mode(self):
        self.app._service.app_lock_signal.complete("locked")
        self.app._set_keep_awake(1)
        self.assertIsNone(self.app._keep_awake_mode)
        self.app._awake_request.update.assert_not_called()
        self.app._app_lock_window.close.assert_not_called()


class KeepAwakeMonitoringTests(unittest.TestCase):
    def test_restores_prior_intent_and_applies_settings_without_starting_while_awake(self):
        for was_running in (False, True):
            with self.subTest(was_running=was_running):
                store = Mock()
                service = MonitoringService(store)
                scheduled = []

                def defer_transition(*, target, args, **kwargs):
                    scheduled.append(lambda: target(*args))
                    return Mock()

                with patch("monitoring_service.threading.Thread", side_effect=defer_transition):
                    if was_running:
                        service.start_async()
                    service.set_awake_mode(True)
                    if was_running:
                        self.assertFalse(scheduled.pop(0)())
                    self.assertTrue(scheduled.pop(0)())
                    self.assertFalse(service.should_resume_monitoring())
                    service.start_async()
                    self.assertEqual(len(scheduled), 0)
                    service.restart_async()
                    self.assertTrue(scheduled.pop(0)())
                    self.assertEqual(service.status_snapshot()[0], "paused")
                    store.load.return_value.apply_to_runtime.assert_called_once()
                    service.set_awake_mode(False)
                    self.assertEqual(service.should_resume_monitoring(), was_running)
                    self.assertEqual(len(scheduled), int(was_running))


if __name__ == "__main__":
    unittest.main()
