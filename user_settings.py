"""Persistent user-adjustable settings for the tray application."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import weakref
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

import config
from global_hotkey import normalize_hotkey
from app_lock import validate_password_record


class SettingsError(ValueError):
    """Raised when persisted or entered settings are invalid."""


_SETTINGS_LOCK_REGISTRY_GUARD = threading.Lock()
_SETTINGS_LOCKS: weakref.WeakValueDictionary[str, Any] = weakref.WeakValueDictionary()


def _settings_path_lock(path: Path):
    # Windows paths with different casing or relative components must share one
    # lock. A weak registry does not retain locks for discarded temporary stores.
    key = os.path.normcase(str(path.resolve()))
    with _SETTINGS_LOCK_REGISTRY_GUARD:
        lock = _SETTINGS_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _SETTINGS_LOCKS[key] = lock
        return lock


def _replace_settings_file(source: Path, destination: Path) -> None:
    """Publish atomically, tolerating brief Windows sharing/rename conflicts."""
    retry_delays = (0.01, 0.02, 0.04, 0.08)
    for attempt in range(len(retry_delays) + 1):
        try:
            os.replace(source, destination)
            return
        except OSError as exc:
            # Concurrent MoveFileEx replacements can report ACCESS_DENIED (5)
            # as well as SHARING_VIOLATION (32) or LOCK_VIOLATION (33). Retry
            # only these Win32 errors, for at most 150 ms; a persistent ACL
            # failure is still reported, and disk/path/encoding errors are not
            # retried. The complete temporary file and old target remain intact
            # until a replacement succeeds.
            if getattr(exc, "winerror", None) not in {5, 32, 33} or attempt == len(retry_delays):
                raise
            time.sleep(retry_delays[attempt])


@dataclass(frozen=True)
class AppSettings:
    """Settings that may be changed from the tray settings window."""

    camera_name: str
    detection_interval_seconds: float
    face_confidence_threshold: float
    inference_device: str
    presence_mode: str
    camera_monitoring_mode: str
    camera_activation_idle_seconds: float
    camera_presence_auto_standby_seconds: float
    camera_presence_recheck_interval_seconds: float
    privacy_blur_enabled: bool
    privacy_blur_hotkey: str
    sedentary_reminder_enabled: bool
    face_absence_timeout_seconds: float
    input_idle_timeout_seconds: float
    startup_grace_period_seconds: float
    frame_width: int
    frame_height: int
    lock_mode: str = "SYSTEM"
    app_lock_password_hash: str = field(default="", repr=False)
    app_lock_oled_protection: bool = True
    app_lock_hotkey: str = "Alt+N"
    app_lock_hotkey_enabled: bool = True

    @classmethod
    def defaults(cls) -> "AppSettings":
        return cls(
            camera_name=config.PREFERRED_CAMERA_NAME,
            detection_interval_seconds=(
                config.DETECTION_INTERVAL_SECONDS
            ),
            face_confidence_threshold=(
                config.FACE_CONFIDENCE_THRESHOLD
            ),
            inference_device=config.PREFERRED_INFERENCE_DEVICE,
            presence_mode=config.PRESENCE_MODE,
            camera_monitoring_mode=config.CAMERA_MONITORING_MODE,
            camera_activation_idle_seconds=(
                config.CAMERA_ACTIVATION_IDLE_SECONDS
            ),
            camera_presence_auto_standby_seconds=(
                config.CAMERA_PRESENCE_AUTO_STANDBY_SECONDS
            ),
            camera_presence_recheck_interval_seconds=(
                config.CAMERA_PRESENCE_RECHECK_INTERVAL_SECONDS
            ),
            privacy_blur_enabled=config.PRIVACY_BLUR_ENABLED,
            privacy_blur_hotkey=config.PRIVACY_BLUR_HOTKEY,
            app_lock_hotkey=config.APP_LOCK_HOTKEY,
            app_lock_hotkey_enabled=config.APP_LOCK_HOTKEY_ENABLED,
            sedentary_reminder_enabled=(
                config.SEDENTARY_REMINDER_ENABLED
            ),
            face_absence_timeout_seconds=(
                config.FACE_ABSENCE_TIMEOUT_SECONDS
            ),
            input_idle_timeout_seconds=(
                config.INPUT_IDLE_TIMEOUT_SECONDS
            ),
            startup_grace_period_seconds=(
                config.STARTUP_GRACE_PERIOD_SECONDS
            ),
            frame_width=config.FRAME_WIDTH,
            frame_height=config.FRAME_HEIGHT,
        )

    @classmethod
    def from_mapping(cls, values: dict[str, Any]) -> "AppSettings":
        defaults = asdict(cls.defaults())
        defaults.update(values)
        try:
            settings = cls(
                camera_name=str(defaults["camera_name"]).strip(),
                detection_interval_seconds=float(
                    defaults["detection_interval_seconds"]
                ),
                face_confidence_threshold=float(
                    defaults["face_confidence_threshold"]
                ),
                inference_device=str(
                    defaults["inference_device"]
                ).strip().upper(),
                presence_mode=str(
                    defaults["presence_mode"]
                ).strip().upper(),
                camera_monitoring_mode=str(
                    defaults["camera_monitoring_mode"]
                ).strip().upper(),
                camera_activation_idle_seconds=float(
                    defaults["camera_activation_idle_seconds"]
                ),
                camera_presence_auto_standby_seconds=float(
                    defaults["camera_presence_auto_standby_seconds"]
                ),
                camera_presence_recheck_interval_seconds=float(
                    defaults["camera_presence_recheck_interval_seconds"]
                ),
                privacy_blur_enabled=cls._parse_boolean(
                    defaults["privacy_blur_enabled"],
                    "多人脸隐私模糊开关",
                ),
                privacy_blur_hotkey=normalize_hotkey(
                    str(defaults["privacy_blur_hotkey"])
                ),
                sedentary_reminder_enabled=cls._parse_boolean(
                    defaults["sedentary_reminder_enabled"],
                    "久坐提醒开关",
                ),
                face_absence_timeout_seconds=float(
                    defaults["face_absence_timeout_seconds"]
                ),
                input_idle_timeout_seconds=float(
                    defaults["input_idle_timeout_seconds"]
                ),
                startup_grace_period_seconds=float(
                    defaults["startup_grace_period_seconds"]
                ),
                frame_width=int(defaults["frame_width"]),
                frame_height=int(defaults["frame_height"]),
                lock_mode=str(defaults["lock_mode"]).strip().upper(),
                app_lock_password_hash=str(defaults["app_lock_password_hash"]),
                app_lock_oled_protection=cls._parse_boolean(
                    defaults["app_lock_oled_protection"], "OLED 锁屏保护开关"),
                app_lock_hotkey=normalize_hotkey(str(defaults["app_lock_hotkey"])),
                app_lock_hotkey_enabled=cls._parse_boolean(
                    defaults["app_lock_hotkey_enabled"], "应用锁屏快捷键开关"),
            )
        except (KeyError, TypeError, ValueError, OverflowError):
            # Exception text from int/float conversion can contain the entire
            # input value. Keep malformed settings (including secrets) out of UI
            # messages and logs that display this error.
            raise SettingsError("设置值格式不正确，请检查数值和开关设置") from None
        if (
            settings.camera_monitoring_mode == "IDLE_TRIGGERED"
            and settings.privacy_blur_enabled
        ):
            settings = replace(settings, privacy_blur_enabled=False)
        # Older settings may already assign Alt+N to the privacy shortcut.
        # Preserve that binding and let the user opt in to a different lock key.
        if ("app_lock_hotkey" not in values and "app_lock_hotkey_enabled" not in values
                and settings.app_lock_hotkey == settings.privacy_blur_hotkey):
            settings = replace(settings, app_lock_hotkey_enabled=False)
        settings.validate()
        return settings

    @staticmethod
    def _parse_boolean(value: Any, field_name: str) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, int) and value in {0, 1}:
            return bool(value)
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"true", "1", "yes", "on"}:
                return True
            if normalized in {"false", "0", "no", "off"}:
                return False
        raise SettingsError(f"{field_name}必须为开启或关闭")

    def validate(self) -> None:
        if self.lock_mode not in {"SYSTEM", "APPLICATION"}:
            raise SettingsError("锁屏方式只能选择系统锁屏或应用锁屏")
        if self.app_lock_password_hash and not validate_password_record(self.app_lock_password_hash):
            raise SettingsError("应用锁屏密码记录无效，请重新设置密码")
        if self.lock_mode == "APPLICATION" and not self.app_lock_password_hash:
            raise SettingsError("启用应用锁屏前，请设置并确认独立密码")
        if not self.camera_name:
            raise SettingsError("必须选择摄像头")
        if not 0.1 <= self.detection_interval_seconds <= 10.0:
            raise SettingsError("检测间隔必须在 0.1 至 10 秒之间")
        if not 0.1 <= self.face_confidence_threshold <= 1.0:
            raise SettingsError("人脸置信度必须在 0.1 至 1.0 之间")
        if self.inference_device not in {"NPU", "CPU"}:
            raise SettingsError("推理设备只能选择 NPU 或 CPU")
        if self.presence_mode not in {"ANY_FACE", "REGISTERED_FACE"}:
            raise SettingsError("在场判断只能选择任意人脸或仅本人")
        if self.camera_monitoring_mode not in {
            "CONTINUOUS",
            "IDLE_TRIGGERED",
        }:
            raise SettingsError(
                "摄像头工作模式只能选择持续监测或键鼠空闲后监测"
            )
        if not 1.0 <= self.camera_activation_idle_seconds <= 3600.0:
            raise SettingsError("空闲开启摄像头时间必须在 1 至 3600 秒之间")
        if not (
            1.0 <= self.camera_presence_auto_standby_seconds <= 600.0
        ):
            raise SettingsError("连续在场关闭摄像头时间必须在 1 至 600 秒之间")
        if not (
            1.0
            <= self.camera_presence_recheck_interval_seconds
            <= 3600.0
        ):
            raise SettingsError("在场待机复查间隔必须在 1 至 3600 秒之间")
        if not isinstance(self.privacy_blur_enabled, bool):
            raise SettingsError("多人脸隐私模糊开关必须为布尔值")
        if not isinstance(self.sedentary_reminder_enabled, bool):
            raise SettingsError("久坐提醒开关必须为布尔值")
        try:
            normalized_hotkey = normalize_hotkey(self.privacy_blur_hotkey)
        except ValueError as exc:
            raise SettingsError(f"毛玻璃快捷键无效：{exc}") from exc
        if normalized_hotkey != self.privacy_blur_hotkey:
            raise SettingsError("毛玻璃快捷键格式未规范化")
        if not isinstance(self.app_lock_hotkey_enabled, bool):
            raise SettingsError("应用锁屏快捷键开关必须为布尔值")
        try:
            normalized_lock_hotkey = normalize_hotkey(self.app_lock_hotkey)
        except ValueError as exc:
            raise SettingsError(f"应用锁屏快捷键无效：{exc}") from exc
        if normalized_lock_hotkey != self.app_lock_hotkey:
            raise SettingsError("应用锁屏快捷键格式未规范化")
        if self.app_lock_hotkey_enabled and self.app_lock_hotkey == self.privacy_blur_hotkey:
            raise SettingsError("应用锁屏与手动毛玻璃不能使用相同的快捷键")
        if (
            self.camera_monitoring_mode == "IDLE_TRIGGERED"
            and self.privacy_blur_enabled
        ):
            raise SettingsError(
                "键鼠空闲后监测与多人脸隐私模糊不能同时开启"
            )
        if not 3.0 <= self.face_absence_timeout_seconds <= 3600.0:
            raise SettingsError("无人超时必须在 3 至 3600 秒之间")
        if not 3.0 <= self.input_idle_timeout_seconds <= 3600.0:
            raise SettingsError("键鼠空闲超时必须在 3 至 3600 秒之间")
        if not 0.0 <= self.startup_grace_period_seconds <= 3600.0:
            raise SettingsError("启动宽限期必须在 0 至 3600 秒之间")
        if not 160 <= self.frame_width <= 3840:
            raise SettingsError("画面宽度必须在 160 至 3840 之间")
        if not 120 <= self.frame_height <= 2160:
            raise SettingsError("画面高度必须在 120 至 2160 之间")

    def apply_to_runtime(self) -> None:
        """Apply settings before starting a fresh monitoring worker."""
        config.LOCK_MODE = self.lock_mode
        config.PREFERRED_CAMERA_NAME = self.camera_name
        config.DETECTION_INTERVAL_SECONDS = (
            self.detection_interval_seconds
        )
        config.FACE_CONFIDENCE_THRESHOLD = (
            self.face_confidence_threshold
        )
        config.PREFERRED_INFERENCE_DEVICE = self.inference_device
        config.PRESENCE_MODE = self.presence_mode
        config.CAMERA_MONITORING_MODE = self.camera_monitoring_mode
        config.CAMERA_ACTIVATION_IDLE_SECONDS = (
            self.camera_activation_idle_seconds
        )
        config.CAMERA_PRESENCE_AUTO_STANDBY_SECONDS = (
            self.camera_presence_auto_standby_seconds
        )
        config.CAMERA_PRESENCE_RECHECK_INTERVAL_SECONDS = (
            self.camera_presence_recheck_interval_seconds
        )
        config.PRIVACY_BLUR_ENABLED = self.privacy_blur_enabled
        config.PRIVACY_BLUR_HOTKEY = self.privacy_blur_hotkey
        config.APP_LOCK_HOTKEY = self.app_lock_hotkey
        config.APP_LOCK_HOTKEY_ENABLED = self.app_lock_hotkey_enabled
        config.SEDENTARY_REMINDER_ENABLED = (
            self.sedentary_reminder_enabled
        )
        config.FACE_ABSENCE_TIMEOUT_SECONDS = (
            self.face_absence_timeout_seconds
        )
        config.INPUT_IDLE_TIMEOUT_SECONDS = (
            self.input_idle_timeout_seconds
        )
        config.STARTUP_GRACE_PERIOD_SECONDS = (
            self.startup_grace_period_seconds
        )
        config.FRAME_WIDTH = self.frame_width
        config.FRAME_HEIGHT = self.frame_height


class SettingsStore:
    """Load and atomically save settings, including legacy migration."""

    def __init__(
        self,
        path: Path | None = None,
        legacy_path: Path | None = None,
        legacy_paths: tuple[Path, ...] | None = None,
    ) -> None:
        if legacy_path is not None and legacy_paths is not None:
            raise SettingsError(
                "legacy_path 和 legacy_paths 不能同时使用"
            )
        self.path = path or config.USER_SETTINGS_PATH
        self._io_lock = _settings_path_lock(self.path)
        self.legacy_paths = (
            legacy_paths
            if legacy_paths is not None
            else (
                (legacy_path,)
                if legacy_path is not None
                else (
                    config.LEGACY_USER_SETTINGS_PATHS
                    if path is None
                    else ()
                )
            )
        )

    def load(self) -> AppSettings:
        # Python's Windows file reader can temporarily deny a simultaneous
        # replacement. Serialize the read with publication, across store
        # instances. Reentrancy permits first-load migration/default saving.
        with self._io_lock:
            return self._load_locked()

    def _load_locked(self) -> AppSettings:
        if not self.path.is_file():
            migrated = self._load_legacy_settings()
            if migrated is not None:
                self.save(migrated)
                return migrated
            settings = AppSettings.defaults()
            self.save(settings)
            return settings

        try:
            values = json.loads(
                self.path.read_text(encoding="utf-8")
            )
        except (OSError, UnicodeError, json.JSONDecodeError):
            raise SettingsError(
                f"无法读取设置文件 {self.path}：请检查文件权限及 UTF-8 JSON 格式"
            ) from None
        if not isinstance(values, dict):
            raise SettingsError("设置文件的顶层内容必须是对象")
        return AppSettings.from_mapping(values)

    def _load_legacy_settings(self) -> AppSettings | None:
        """Read settings saved under a previous application name."""
        for legacy_path in self.legacy_paths:
            if not legacy_path.is_file():
                continue
            try:
                values = json.loads(
                    legacy_path.read_text(encoding="utf-8")
                )
            except (OSError, UnicodeError, json.JSONDecodeError):
                raise SettingsError(
                    f"无法迁移旧版设置文件 {legacy_path}：请检查文件权限及 UTF-8 JSON 格式"
                ) from None
            if not isinstance(values, dict):
                raise SettingsError("旧版设置文件的顶层内容必须是对象")
            return AppSettings.from_mapping(values)
        return None

    def save(self, settings: AppSettings) -> None:
        settings.validate()
        temporary_path: Path | None = None
        serialized = json.dumps(
            asdict(settings),
            ensure_ascii=False,
            indent=2,
        )
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # A unique file prevents concurrent writers from replacing another
            # writer's temporary contents. os.replace publishes one whole file.
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", newline="\n",
                prefix=f".{self.path.name}.", suffix=".tmp",
                dir=self.path.parent, delete=False,
            ) as temporary_file:
                temporary_path = Path(temporary_file.name)
                temporary_file.write(serialized + "\n")
                temporary_file.flush()
                os.fsync(temporary_file.fileno())
            with self._io_lock:
                _replace_settings_file(temporary_path, self.path)
        except (OSError, UnicodeError):
            raise SettingsError(
                f"无法保存设置文件 {self.path}：请检查文件权限及文本编码"
            ) from None
        finally:
            if temporary_path is not None:
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    pass
