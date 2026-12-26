"""Runtime primitives: exceptions, config discovery, per-device flock lock, and sent.jsonl."""

from __future__ import annotations

import fcntl
import json
import logging
import math
import os
import re
import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

logger = logging.getLogger(__name__)

EXIT_OK = 0
EXIT_INVALID_ARGS = 2
EXIT_RISK_DETECTED = 3
EXIT_ERROR = 4
EXIT_DEVICE_BUSY = 75

_SAFE_SERIAL_RE = re.compile(r"[^A-Za-z0-9._-]+")


class DouyinAdbError(Exception):
    """Base error carrying canonical machine-readable code and CLI exit status."""

    def __init__(
        self,
        code: str,
        exit_code: int,
        message: str,
        screenshot: str | None = None,
        page: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.exit_code = exit_code
        self.message = message
        self.screenshot = screenshot
        self.page = page


class InvalidArgsError(DouyinAdbError):
    def __init__(self, message: str, screenshot: str | None = None, page: str | None = None) -> None:
        super().__init__("INVALID_ARGS", EXIT_INVALID_ARGS, message, screenshot=screenshot, page=page)


class TargetMismatchError(DouyinAdbError):
    def __init__(self, message: str, screenshot: str | None = None, page: str | None = None) -> None:
        super().__init__("TARGET_MISMATCH", EXIT_INVALID_ARGS, message, screenshot=screenshot, page=page)


class RiskDetectedError(DouyinAdbError):
    def __init__(
        self,
        message: str,
        screenshot: str | None = None,
        signals: list[str] | None = None,
        page: str | None = "risk_gate",
    ) -> None:
        super().__init__("RISK_DETECTED", EXIT_RISK_DETECTED, message, screenshot=screenshot, page=page)
        self.signals = list(signals or [])


class UiError(DouyinAdbError):
    def __init__(self, message: str, screenshot: str | None = None, page: str | None = None) -> None:
        super().__init__("UI_ERROR", EXIT_ERROR, message, screenshot=screenshot, page=page)


class DeviceError(DouyinAdbError):
    def __init__(self, message: str, screenshot: str | None = None, page: str | None = None) -> None:
        super().__init__("DEVICE_ERROR", EXIT_ERROR, message, screenshot=screenshot, page=page)


class DeviceBusyError(DouyinAdbError):
    def __init__(
        self,
        message: str,
        screenshot: str | None = None,
        lock_info: dict[str, Any] | None = None,
        page: str | None = None,
    ) -> None:
        super().__init__("DEVICE_BUSY", EXIT_DEVICE_BUSY, message, screenshot=screenshot, page=page)
        self.lock_info = dict(lock_info) if lock_info else None


@dataclass(frozen=True)
class DeviceConfig:
    serial: str | None = None
    lock_timeout: float = 0.0
    auto_sleep: bool = True
    max_battery_temp_c: float = 39.0


@dataclass(frozen=True)
class AppConfig:
    package: str = "com.ss.android.ugc.aweme"
    selector_profile: str = "v41"


@dataclass(frozen=True)
class PathsConfig:
    data_dir: Path
    screenshot_dir: Path


@dataclass(frozen=True)
class AudioConfig:
    play_cmd: list[str] | None = None
    record_cmd: list[str] | None = None
    asr_cmd: list[str] | None = None
    tts_cmd: list[str] | None = None
    tts_timeout_s: float = 120.0
    tts_ext: str = ".wav"
    hold_warmup_ms: int = 500
    hold_tail_ms: int = 400
    max_voice_sec: int = 58


@dataclass(frozen=True)
class Config:
    device: DeviceConfig
    app: AppConfig
    paths: PathsConfig
    audio: AudioConfig
    config_path: Path | None = None


def _parse_non_negative_float(raw: Any, label: str) -> float:
    if isinstance(raw, bool):
        raise InvalidArgsError(f"Invalid {label}: {raw!r}")
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        raise InvalidArgsError(f"Invalid {label}: {raw!r}") from exc
    if not math.isfinite(val) or val < 0:
        raise InvalidArgsError(f"{label} must be a finite number >= 0, got {val}")
    return val


def _parse_positive_float(raw: Any, label: str) -> float:
    val = _parse_non_negative_float(raw, label)
    if val <= 0:
        raise InvalidArgsError(f"{label} must be > 0, got {val}")
    return val


_ALLOWED_AUDIO_EXTS = frozenset({".wav", ".mp3", ".ogg", ".flac", ".m4a"})


def normalize_audio_ext(raw: Any, label: str = "audio.tts_ext") -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise InvalidArgsError(f"Invalid {label}: {raw!r}")
    ext = raw.strip().lower()
    if not ext.startswith("."):
        ext = "." + ext
    if ext not in _ALLOWED_AUDIO_EXTS:
        raise InvalidArgsError(f"{label} must be one of {sorted(_ALLOWED_AUDIO_EXTS)}, got {raw!r}")
    return ext


def _parse_non_negative_int(raw: Any, label: str) -> int:
    if isinstance(raw, bool):
        raise InvalidArgsError(f"Invalid {label}: {raw!r}")
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise InvalidArgsError(f"Invalid {label}: {raw!r}") from exc
    if val < 0:
        raise InvalidArgsError(f"{label} must be >= 0, got {val}")
    return val


def _parse_cmd_list(raw: Any, label: str) -> list[str] | None:
    if raw is None:
        return None
    if not isinstance(raw, list) or not raw or not all(isinstance(x, str) and x for x in raw):
        raise InvalidArgsError(
            f"{label} must be a non-empty list of strings (never a shell string)"
        )
    return list(raw)


def _expand_path(raw: str | Path, *, base_dir: Path, home: Path) -> Path:
    text = str(raw)
    if text == "~":
        p = home
    elif text.startswith("~/"):
        p = home / text[2:]
    else:
        p = Path(text)
    if not p.is_absolute():
        p = base_dir / p
    return p.resolve()


def _discover_config_file(
    config_path: str | Path | None,
    env: Mapping[str, str],
    cwd: Path,
    home: Path,
) -> Path | None:
    if config_path is not None:
        p = _expand_path(config_path, base_dir=cwd, home=home)
        if not p.is_file():
            raise InvalidArgsError(f"Config file not found: {p}")
        return p

    env_cfg = env.get("DOUYIN_ADB_CONFIG", "").strip()
    if env_cfg:
        p = _expand_path(env_cfg, base_dir=cwd, home=home)
        if not p.is_file():
            raise InvalidArgsError(f"DOUYIN_ADB_CONFIG file not found: {p}")
        return p

    cwd_cfg = cwd / "config.yaml"
    if cwd_cfg.is_file():
        return cwd_cfg.resolve()

    home_cfg = home / ".config" / "douyin-adb" / "config.yaml"
    if home_cfg.is_file():
        return home_cfg.resolve()

    return None


def load_config(
    config_path: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    home: Path | None = None,
    serial: str | None = None,
    lock_timeout: float | None = None,
    no_sleep: bool = False,
) -> Config:
    """Discover and load configuration with env and CLI overrides."""
    env_map = os.environ if env is None else env
    cwd_dir = (Path.cwd() if cwd is None else Path(cwd)).resolve()
    home_dir = (Path.home() if home is None else Path(home)).resolve()

    found_path = _discover_config_file(config_path, env_map, cwd_dir, home_dir)
    raw_data: dict[str, Any] = {}
    if found_path is not None:
        try:
            loaded = yaml.safe_load(found_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise InvalidArgsError(f"Failed to parse config YAML {found_path}: {exc}") from exc
        if loaded is not None:
            if not isinstance(loaded, dict):
                raise InvalidArgsError(f"Config YAML root must be a mapping: {found_path}")
            raw_data = loaded

    dev_raw = raw_data.get("device") or {}
    app_raw = raw_data.get("app") or {}
    paths_raw = raw_data.get("paths") or {}
    audio_raw = raw_data.get("audio") or {}
    if not all(isinstance(sec, dict) for sec in (dev_raw, app_raw, paths_raw, audio_raw)):
        raise InvalidArgsError("Config sections (device/app/paths/audio) must be mappings")

    # Device section with priority: CLI > env > config.yaml > default
    resolved_serial = dev_raw.get("serial")
    if resolved_serial is not None:
        resolved_serial = str(resolved_serial).strip() or None
    env_android_serial = env_map.get("ANDROID_SERIAL", "").strip()
    env_douyin_serial = env_map.get("DOUYIN_ADB_SERIAL", "").strip()
    if env_android_serial:
        resolved_serial = env_android_serial
    if env_douyin_serial:
        resolved_serial = env_douyin_serial
    if serial is not None and serial.strip():
        resolved_serial = serial.strip()

    resolved_timeout = _parse_non_negative_float(dev_raw.get("lock_timeout", 0.0), "lock_timeout")
    if "DOUYIN_ADB_LOCK_TIMEOUT" in env_map and env_map["DOUYIN_ADB_LOCK_TIMEOUT"].strip():
        resolved_timeout = _parse_non_negative_float(
            env_map["DOUYIN_ADB_LOCK_TIMEOUT"].strip(),
            "DOUYIN_ADB_LOCK_TIMEOUT",
        )
    if lock_timeout is not None:
        resolved_timeout = _parse_non_negative_float(lock_timeout, "--lock-timeout")

    auto_sleep = bool(dev_raw.get("auto_sleep", True))
    if no_sleep:
        auto_sleep = False
    max_temp = _parse_non_negative_float(
        dev_raw.get("max_battery_temp_c", 39.0),
        "max_battery_temp_c",
    )

    device_cfg = DeviceConfig(
        serial=resolved_serial,
        lock_timeout=resolved_timeout,
        auto_sleep=auto_sleep,
        max_battery_temp_c=max_temp,
    )

    app_cfg = AppConfig(
        package=str(app_raw.get("package", "com.ss.android.ugc.aweme")),
        selector_profile=str(app_raw.get("selector_profile", "v41")),
    )

    # Paths section: relative paths in config.yaml resolve against config_path.parent
    xdg_data = env_map.get("XDG_DATA_HOME", "").strip()
    if xdg_data:
        default_data_dir = _expand_path(xdg_data, base_dir=cwd_dir, home=home_dir) / "douyin-adb"
    else:
        default_data_dir = (home_dir / ".local" / "share" / "douyin-adb").resolve()

    cfg_base = found_path.parent if found_path is not None else cwd_dir

    raw_data_dir = str(paths_raw.get("data_dir") or "").strip()
    env_data_dir = env_map.get("DOUYIN_ADB_DATA_DIR", "").strip()
    if env_data_dir:
        data_dir = _expand_path(env_data_dir, base_dir=cwd_dir, home=home_dir)
    elif raw_data_dir:
        data_dir = _expand_path(raw_data_dir, base_dir=cfg_base, home=home_dir)
    else:
        data_dir = default_data_dir

    raw_shot_dir = str(paths_raw.get("screenshot_dir") or "").strip()
    env_shot_dir = env_map.get("DOUYIN_ADB_SCREENSHOT_DIR", "").strip()
    if env_shot_dir:
        screenshot_dir = _expand_path(env_shot_dir, base_dir=cwd_dir, home=home_dir)
    elif raw_shot_dir:
        screenshot_dir = _expand_path(raw_shot_dir, base_dir=cfg_base, home=home_dir)
    else:
        screenshot_dir = (data_dir / "screenshots").resolve()

    paths_cfg = PathsConfig(data_dir=data_dir, screenshot_dir=screenshot_dir)

    audio_cfg = AudioConfig(
        play_cmd=_parse_cmd_list(audio_raw.get("play_cmd"), "audio.play_cmd"),
        record_cmd=_parse_cmd_list(audio_raw.get("record_cmd"), "audio.record_cmd"),
        asr_cmd=_parse_cmd_list(audio_raw.get("asr_cmd"), "audio.asr_cmd"),
        tts_cmd=_parse_cmd_list(audio_raw.get("tts_cmd"), "audio.tts_cmd"),
        tts_timeout_s=_parse_positive_float(audio_raw.get("tts_timeout_s", 120.0), "audio.tts_timeout_s"),
        tts_ext=normalize_audio_ext(audio_raw.get("tts_ext", ".wav"), "audio.tts_ext"),
        hold_warmup_ms=_parse_non_negative_int(audio_raw.get("hold_warmup_ms", 500), "audio.hold_warmup_ms"),
        hold_tail_ms=_parse_non_negative_int(audio_raw.get("hold_tail_ms", 400), "audio.hold_tail_ms"),
        max_voice_sec=_parse_non_negative_int(audio_raw.get("max_voice_sec", 58), "audio.max_voice_sec"),
    )

    return Config(
        device=device_cfg,
        app=app_cfg,
        paths=paths_cfg,
        audio=audio_cfg,
        config_path=found_path,
    )


def sanitize_serial_for_filename(serial: str) -> str:
    """Sanitize a USB or Wi-Fi ADB serial into a safe single filename component."""
    cleaned = serial.strip()
    if not cleaned:
        raise InvalidArgsError("Device serial must not be empty")
    safe = _SAFE_SERIAL_RE.sub("_", cleaned).strip("._")
    if not safe:
        raise InvalidArgsError(f"Device serial contains no usable filename chars: {serial!r}")
    return safe


def _resolve_runtime_dir(
    runtime_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    if runtime_dir is not None:
        return Path(runtime_dir)
    env_map = os.environ if env is None else env
    xdg = env_map.get("XDG_RUNTIME_DIR", "").strip()
    if xdg:
        p = Path(xdg)
        if p.is_dir() and os.access(p, os.W_OK | os.X_OK):
            return p
    return Path(tempfile.gettempdir())


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DeviceLock:
    """Exclusive per-device advisory flock lock with timeout and holder diagnostics."""

    def __init__(
        self,
        serial: str,
        *,
        timeout: float = 0.0,
        cmd: str = "",
        runtime_dir: Path | None = None,
        poll_interval: float = 0.05,
    ) -> None:
        self.serial = serial
        self.timeout = _parse_non_negative_float(timeout, "lock_timeout")
        self.cmd = cmd
        self.poll_interval = max(0.01, float(poll_interval))
        lock_dir = _resolve_runtime_dir(runtime_dir)
        self.path = lock_dir / f"douyin-adb-{sanitize_serial_for_filename(serial)}.lock"
        self._fp: Any = None

    def _read_holder_info(self) -> dict[str, Any] | None:
        try:
            raw = self.path.read_text(encoding="utf-8").strip()
            if not raw:
                return None
            data = json.loads(raw)
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def acquire(self) -> DeviceLock:
        if self._fp is not None:
            return self
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        fp = os.fdopen(fd, "r+", encoding="utf-8")
        deadline = time.monotonic() + self.timeout
        try:
            while True:
                try:
                    fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        holder = self._read_holder_info()
                        detail = f" (held by {holder})" if holder else ""
                        raise DeviceBusyError(
                            f"Device {self.serial} is busy{detail}",
                            lock_info=holder,
                        )
                    time.sleep(min(self.poll_interval, max(0.01, deadline - time.monotonic())))

            payload = {
                "pid": os.getpid(),
                "cmd": self.cmd,
                "serial": self.serial,
                "started_at": _utc_now_iso(),
            }
            fp.seek(0)
            fp.truncate(0)
            fp.write(json.dumps(payload, ensure_ascii=False) + "\n")
            fp.flush()
            self._fp = fp
            return self
        except Exception:
            fp.close()
            raise

    def release(self) -> None:
        fp = self._fp
        if fp is None:
            return
        self._fp = None
        try:
            try:
                fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
            except OSError as exc:
                logger.warning("Failed to unlock %s: %s", self.path, exc)
        finally:
            fp.close()

    def __enter__(self) -> DeviceLock:
        return self.acquire()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()


class SentLog:
    """Atomic bounded JSONL audit log for outgoing messages and local voice transcripts."""

    def __init__(self, path: str | Path, *, max_entries: int = 200) -> None:
        self.path = Path(path)
        self.max_entries = max(1, int(max_entries))

    def _read_all(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        entries: list[dict[str, Any]] = []
        with self.path.open("r", encoding="utf-8") as fh:
            for lineno, line in enumerate(fh, start=1):
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    obj = json.loads(stripped)
                except json.JSONDecodeError as exc:
                    logger.warning("Skipping corrupt sent.jsonl line %d: %s", lineno, exc)
                    continue
                if isinstance(obj, dict):
                    entries.append(obj)
        return entries

    def append(self, entry: Mapping[str, Any]) -> dict[str, Any]:
        record = dict(entry)
        record.setdefault("ts", _utc_now_iso())
        entries = self._read_all()
        entries.append(record)
        trimmed = entries[-self.max_entries :]

        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.path.parent,
                prefix=".sent-",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp_path = Path(tmp.name)
                for item in trimmed:
                    tmp.write(json.dumps(item, ensure_ascii=False) + "\n")
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp_path, self.path)
            tmp_path = None
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
        return record

    def read_recent(
        self,
        *,
        limit: int = 50,
        target: str | None = None,
        kind: str | None = None,
    ) -> list[dict[str, Any]]:
        entries = self._read_all()
        if target is not None:
            entries = [e for e in entries if e.get("target") == target]
        if kind is not None:
            entries = [e for e in entries if e.get("kind") == kind]
        return entries[-limit:] if limit > 0 else []

    def find_transcript(self, target: str, *, duration_sec: int | None = None) -> str | None:
        """Find the most recent local_transcript recorded for a sent voice bubble."""
        candidates = self.read_recent(limit=self.max_entries, target=target, kind="voice")
        for item in reversed(candidates):
            transcript = item.get("local_transcript")
            if not transcript:
                continue
            if duration_sec is not None and item.get("duration_sec") is not None:
                if abs(int(item["duration_sec"]) - int(duration_sec)) > 2:
                    continue
            return str(transcript)
        return None
