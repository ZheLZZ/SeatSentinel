"""Application-lock shortcut settings, dispatch and atomic reconfiguration."""

from dataclasses import asdict, replace
from pathlib import Path
import queue
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import config
from app import TrayApplication
from global_hotkey import GlobalHotkeyError
from user_settings import AppSettings, SettingsError, SettingsStore


class ApplicationHotkeyTests(unittest.TestCase):
    def setUp(self):
        self.runtime = patch.multiple(config, APP_LOCK_HOTKEY="Alt+N",
                                      APP_LOCK_HOTKEY_ENABLED=True,
                                      PRIVACY_BLUR_HOTKEY="Alt+B")
        self.runtime.start()
        self.addCleanup(self.runtime.stop)

    def application(self):
        application = TrayApplication.__new__(TrayApplication)
        application._privacy_hotkey = Mock(hotkey="Alt+B")
        application._app_lock_hotkey = Mock(hotkey="Alt+N")
        application._hotkey_events = queue.SimpleQueue()
        application._hotkey_capture_callback = None
        application._shutdown_started = threading.Event()
        application._root = Mock()
        application._settings_store = Mock()
        application._request_manual_app_lock = Mock()
        application._toggle_manual_privacy_blur = Mock()
        application._new_hotkey = Mock(side_effect=lambda chord: Mock(hotkey=chord))
        return application

    def test_legacy_settings_load_with_default_and_round_trip_custom_shortcut(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text('{"privacy_blur_hotkey": "Alt+B"}', encoding="utf-8")
            store = SettingsStore(path=path)
            settings = store.load()
            self.assertEqual(settings.app_lock_hotkey, "Alt+N")
            self.assertTrue(settings.app_lock_hotkey_enabled)
            custom = AppSettings.from_mapping({**asdict(settings),
                "app_lock_hotkey": " shift + ctrl + f8 ", "app_lock_hotkey_enabled": False})
            store.save(custom)
            self.assertEqual(store.load(), custom)
            self.assertEqual(custom.app_lock_hotkey, "Ctrl+Shift+F8")

    def test_legacy_privacy_alt_n_does_not_break_upgrade(self):
        settings = AppSettings.from_mapping({"privacy_blur_hotkey": " alt + n "})
        self.assertEqual(settings.privacy_blur_hotkey, "Alt+N")
        self.assertFalse(settings.app_lock_hotkey_enabled)

    def test_enabled_shortcuts_must_be_distinct_but_disabled_may_match(self):
        with self.assertRaisesRegex(SettingsError, "相同"):
            AppSettings.from_mapping({"app_lock_hotkey": "alt+b"})
        settings = AppSettings.from_mapping({"app_lock_hotkey": "Alt+B", "app_lock_hotkey_enabled": False})
        self.assertFalse(settings.app_lock_hotkey_enabled)

    def test_invalid_shortcuts_and_switch_values_are_rejected(self):
        for values in ({"app_lock_hotkey": "N"}, {"app_lock_hotkey": "Alt+N+B"},
                       {"app_lock_hotkey_enabled": "maybe"}):
            with self.subTest(values=values), self.assertRaises(SettingsError):
                AppSettings.from_mapping(values)

    def test_native_callback_only_queues_for_main_thread(self):
        application = self.application()
        del application._new_hotkey
        with patch("app.WindowsGlobalHotkey") as factory:
            binding = application._new_hotkey("Alt+N")
            factory.call_args.args[0]()
        binding.start.assert_called_once_with("Alt+N")
        self.assertIs(application._hotkey_events.get_nowait(), binding)
        application._request_manual_app_lock.assert_not_called()

    def test_each_shortcut_dispatches_its_action_once_per_batch(self):
        application = self.application()
        for binding in (application._privacy_hotkey, application._app_lock_hotkey,
                        application._app_lock_hotkey):
            application._hotkey_events.put(binding)
        application._poll_hotkeys()
        application._toggle_manual_privacy_blur.assert_called_once()
        application._request_manual_app_lock.assert_called_once()
        application._root.after.assert_called_once()

    def test_recorder_consumes_both_registered_shortcuts_without_actions(self):
        application = self.application()
        application._hotkey_capture_callback = Mock()
        application._hotkey_events.put(application._app_lock_hotkey)
        application._hotkey_events.put(application._privacy_hotkey)
        application._poll_hotkeys()
        self.assertEqual([call.args[0] for call in application._hotkey_capture_callback.call_args_list],
                         ["Alt+N", "Alt+B"])
        application._request_manual_app_lock.assert_not_called()
        application._toggle_manual_privacy_blur.assert_not_called()

    def test_success_replaces_only_changed_binding_after_persisting(self):
        application = self.application()
        privacy, old_lock = application._privacy_hotkey, application._app_lock_hotkey
        application._settings_store.save.side_effect = lambda _: old_lock.stop.assert_not_called()
        settings = replace(AppSettings.defaults(), app_lock_hotkey="Ctrl+Shift+N")
        application._save_hotkey_settings(settings)
        application._settings_store.save.assert_called_once_with(settings)
        self.assertIs(application._privacy_hotkey, privacy)
        self.assertEqual(application._app_lock_hotkey.hotkey, "Ctrl+Shift+N")
        old_lock.stop.assert_called_once()
        privacy.stop.assert_not_called()

    def test_registration_failure_preserves_both_old_bindings_and_file(self):
        application = self.application()
        previous = application._privacy_hotkey, application._app_lock_hotkey
        candidate = Mock(hotkey="Alt+C")
        application._new_hotkey.side_effect = [candidate, GlobalHotkeyError("occupied")]
        with self.assertRaises(GlobalHotkeyError):
            application._save_hotkey_settings(replace(AppSettings.defaults(),
                privacy_blur_hotkey="Alt+C", app_lock_hotkey="Alt+M"))
        self.assertEqual((application._privacy_hotkey, application._app_lock_hotkey), previous)
        for binding in previous:
            binding.stop.assert_not_called()
        candidate.stop.assert_called_once()
        application._settings_store.save.assert_not_called()

    def test_disk_failure_releases_candidates_and_preserves_old_bindings(self):
        application = self.application()
        previous = application._privacy_hotkey, application._app_lock_hotkey
        candidates = [Mock(hotkey="Alt+C"), Mock(hotkey="Alt+M")]
        application._new_hotkey.side_effect = candidates
        application._settings_store.save.side_effect = SettingsError("disk failure")
        with self.assertRaises(SettingsError):
            application._save_hotkey_settings(replace(AppSettings.defaults(),
                privacy_blur_hotkey="Alt+C", app_lock_hotkey="Alt+M"))
        self.assertEqual((application._privacy_hotkey, application._app_lock_hotkey), previous)
        for binding in previous:
            binding.stop.assert_not_called()
        for binding in candidates:
            binding.stop.assert_called_once()
            application._hotkey_events.put(binding)
        application._poll_hotkeys()
        application._request_manual_app_lock.assert_not_called()

    def test_swapping_chords_reuses_registrations_and_routes_to_new_action(self):
        application = self.application()
        privacy, lock = application._privacy_hotkey, application._app_lock_hotkey
        application._save_hotkey_settings(replace(AppSettings.defaults(),
            privacy_blur_hotkey="Alt+N", app_lock_hotkey="Alt+B"))
        application._new_hotkey.assert_not_called()
        privacy.stop.assert_not_called()
        lock.stop.assert_not_called()
        application._hotkey_events.put(privacy)
        application._poll_hotkeys()
        application._request_manual_app_lock.assert_called_once()
        application._toggle_manual_privacy_blur.assert_not_called()

    def test_disable_discards_queued_callbacks_and_leaves_privacy_working(self):
        application = self.application()
        retired = application._app_lock_hotkey
        application._save_hotkey_settings(replace(AppSettings.defaults(), app_lock_hotkey_enabled=False))
        self.assertIsNone(application._app_lock_hotkey)
        retired.stop.assert_called_once()
        application._hotkey_events.put(retired)
        application._hotkey_events.put(application._privacy_hotkey)
        application._poll_hotkeys()
        application._request_manual_app_lock.assert_not_called()
        application._toggle_manual_privacy_blur.assert_called_once()

    def test_startup_conflict_does_not_prevent_other_shortcut(self):
        application = self.application()
        application._privacy_hotkey = application._app_lock_hotkey = None
        application._new_hotkey.side_effect = [GlobalHotkeyError("occupied"), Mock(hotkey="Alt+N")]
        with self.assertLogs("seat_sentinel.tray", level="WARNING"):
            warnings = application._start_hotkeys(AppSettings.defaults())
        self.assertEqual(len(warnings), 1)
        self.assertIsNone(application._privacy_hotkey)
        self.assertEqual(application._app_lock_hotkey.hotkey, "Alt+N")

    def test_shutdown_releases_both_and_stops_dispatch(self):
        application = self.application()
        previous = application._privacy_hotkey, application._app_lock_hotkey
        application._shutdown_started.set()
        application._hotkey_events.put(application._app_lock_hotkey)
        application._poll_hotkeys()
        application._request_manual_app_lock.assert_not_called()
        application._root.after.assert_not_called()
        application._stop_hotkeys()
        application._stop_hotkeys()
        for binding in previous:
            binding.stop.assert_called_once()

    def test_setting_shortcut_does_not_restart_monitoring(self):
        from test_app_lock import SettingsUiTests
        helper = SettingsUiTests()
        application = helper.application()
        settings = AppSettings.defaults()
        values = helper.variables(settings, mode="SYSTEM", new="")
        values["app_lock_hotkey"].get.return_value = "Ctrl+Shift+N"
        values["app_lock_hotkey_enabled"].get.return_value = False
        application._save_settings(values, Mock(), settings)
        saved = application._settings_store.save.call_args.args[0]
        self.assertEqual(saved.app_lock_hotkey, "Ctrl+Shift+N")
        self.assertFalse(saved.app_lock_hotkey_enabled)
        application._service.restart_async.assert_not_called()

    def test_hotkey_uses_manual_lock_while_paused_and_never_toggles_unlock(self):
        from test_app_lock import ManualLockTests
        application = ManualLockTests().application(False)
        application._app_lock_hotkey = Mock(hotkey="Alt+N")
        application._hotkey_events.put(application._app_lock_hotkey)
        with patch("app.threading.Thread", side_effect=lambda **kwargs: Mock(start=kwargs["target"])), \
                patch("main.lock_workstation") as system_lock:
            application._poll_hotkeys()
            application._poll_app_lock()
            self.assertEqual(application._service.app_lock_signal.state, "locked")
            application._hotkey_events.put(application._app_lock_hotkey)
            application._poll_hotkeys()
            application._service.acquire_camera.assert_called_once()
            self.assertEqual(application._service.app_lock_signal.state, "locked")
            application._app_lock_unlocked()
            application._service.start_async.assert_not_called()
            system_lock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
