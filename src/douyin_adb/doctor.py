"""One-command health diagnostics for Android device, Douyin anchors, IME, audio, and battery."""

from __future__ import annotations

import logging
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .device import ADB_KEYBOARD_IME
from .parser import analyze_screen, iter_visible_nodes
from .runtime import Config, DeviceError, RiskDetectedError
from .selectors import SelectorProfile

logger = logging.getLogger(__name__)


def _check_anchors(fg_root: Any, screen_size: tuple[int, int], profile: SelectorProfile) -> dict[str, bool]:
    visible = list(iter_visible_nodes(fg_root))
    return {
        "bottom_nav": bool(profile.bottom_nav_slots(visible, screen_size)),
        "messages_title": profile.find_first(visible, "messages_tab.title", screen_size) is not None,
        "messages_search": profile.find_first(visible, "messages_tab.search_btn", screen_size) is not None,
        "chat_text_input": profile.find_first(visible, "chat_room.text_input", screen_size) is not None,
        "chat_voice_hold": profile.find_first(visible, "chat_room.voice_hold_btn", screen_size) is not None,
        "feed_like": profile.find_first(visible, "feed.like_btn", screen_size) is not None,
        "feed_comment": profile.find_first(visible, "feed.comment_btn", screen_size) is not None,
    }


def _check_ime(device: Any) -> dict[str, Any]:
    original = device.get_current_ime()
    after_enable = ""
    restored = ""
    enable_err: str | None = None
    try:
        try:
            device.enable_adb_keyboard(True)
            after_enable = device.get_current_ime()
        except Exception as exc:
            enable_err = str(exc)
    finally:
        try:
            device.enable_adb_keyboard(False)
        except Exception as exc:
            logger.warning("doctor: failed to disable AdbKeyboard: %s", exc)
        if original and original != ADB_KEYBOARD_IME:
            try:
                device.set_ime(original)
            except Exception as exc:
                logger.warning("doctor: failed to restore IME %s: %s", original, exc)
        try:
            restored = device.get_current_ime()
        except Exception:
            restored = ""

    switched = after_enable == ADB_KEYBOARD_IME
    if original == ADB_KEYBOARD_IME:
        restored_ok = bool(restored) and restored != ADB_KEYBOARD_IME
    else:
        restored_ok = (not original) or (restored == original)
    return {
        "ok": switched and restored_ok and enable_err is None,
        "tested": True,
        "original": original,
        "adb_keyboard_active_during_test": switched,
        "restored": restored,
        "error": enable_err,
    }


def _check_hook_cmd(prefix: str, cmd: list[str] | None) -> dict[str, Any]:
    """Read-only check of a configured audio.*_cmd executable (no subprocess or network I/O)."""
    if not cmd:
        return {
            f"{prefix}_configured": False,
            f"{prefix}_executable": None,
            f"{prefix}_path": None,
        }
    exe = str(cmd[0]).strip()
    if not exe:
        return {
            f"{prefix}_configured": True,
            f"{prefix}_executable": False,
            f"{prefix}_path": None,
        }
    has_sep = os.sep in exe or (os.altsep is not None and os.altsep in exe)
    if has_sep:
        path = Path(exe)
        is_exec = path.is_file() and os.access(path, os.X_OK)
        resolved = str(path.resolve()) if is_exec else str(path)
        return {
            f"{prefix}_configured": True,
            f"{prefix}_executable": is_exec,
            f"{prefix}_path": resolved,
        }
    found = shutil.which(exe)
    return {
        f"{prefix}_configured": True,
        f"{prefix}_executable": found is not None,
        f"{prefix}_path": found,
    }


def _save_risk_shot(device: Any, screenshot_dir: Path | None) -> str | None:
    if screenshot_dir is None:
        return None
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    out = screenshot_dir / f"doctor_risk_{ts}.png"
    try:
        device.screenshot(out_path=out)
        return str(out)
    except Exception as exc:
        logger.warning("Failed to capture risk screenshot during doctor: %s", exc)
        return None


def run_doctor(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    *,
    test_ime: bool = True,
) -> dict[str, Any]:
    """Run read-only / non-destructive diagnostics on device, Douyin app, IME, audio, and battery."""
    warnings_list: list[str] = []
    initial_screen = device.screen_status()
    screen = dict(initial_screen)
    woke_screen = not initial_screen["screen_on"]

    lock_warned = False
    if woke_screen:
        try:
            screen = device.ensure_unlocked()
        except DeviceError as exc:
            screen = device.screen_status()
            warnings_list.append(str(exc))
            lock_warned = "locked" in str(exc).lower()

    try:
        screen_ok = bool(screen["screen_on"] and not screen["locked"])
        if screen["locked"] and not lock_warned:
            warnings_list.append("Device screen is locked (mShowingLockscreen=true)")

        pkg = config.app.package
        installed_version = device.app_version(pkg)
        expected_version = profile.app_version
        cur_app = device.current_app()
        in_fg = cur_app.get("package") == pkg
        version_match = (expected_version is None) or (installed_version == expected_version)
        if installed_version is None:
            warnings_list.append(f"Package {pkg} not found on device")
        elif expected_version and not version_match:
            warnings_list.append(
                f"Douyin version mismatch: installed={installed_version}, profile={expected_version}"
            )
        if not in_fg:
            warnings_list.append(
                f"Douyin is not in foreground (current={cur_app.get('package') or 'unknown'})"
            )

        ui_report: dict[str, Any] = {
            "ok": False,
            "page": None,
            "screen_size": None,
            "anchors": {},
        }
        if screen_ok:
            xml = device.dump_xml()
            state = analyze_screen(xml, profile)
            if state.risk_signals:
                shot = _save_risk_shot(device, config.paths.screenshot_dir)
                raise RiskDetectedError(
                    f"Risk signal detected during doctor ({', '.join(state.risk_signals)})",
                    screenshot=shot,
                    signals=state.risk_signals,
                    page="risk_gate",
                )
            anchors = _check_anchors(state.fg_root, state.screen_size, profile)
            ui_report = {
                "ok": (not in_fg) or any(anchors.values()) or state.page != "unknown",
                "page": state.page,
                "screen_size": list(state.screen_size),
                "anchors": anchors,
            }
            if in_fg and state.page == "unknown":
                warnings_list.append("Douyin is in foreground but page classification returned 'unknown'")

        ime_report = (
            _check_ime(device)
            if test_ime
            else {"ok": True, "tested": False, "original": device.get_current_ime()}
        )
        if not ime_report["ok"]:
            warnings_list.append("AdbKeyboard switch/restore check failed")

        audio = {
            **device.audio_route_info(),
            **_check_hook_cmd("play_cmd", config.audio.play_cmd),
            **_check_hook_cmd("tts_cmd", config.audio.tts_cmd),
            **_check_hook_cmd("record_cmd", config.audio.record_cmd),
            **_check_hook_cmd("asr_cmd", config.audio.asr_cmd),
        }
        for hook_name, hook_cmd in (
            ("play_cmd", config.audio.play_cmd),
            ("tts_cmd", config.audio.tts_cmd),
            ("record_cmd", config.audio.record_cmd),
            ("asr_cmd", config.audio.asr_cmd),
        ):
            if audio[f"{hook_name}_configured"] and not audio[f"{hook_name}_executable"]:
                warnings_list.append(
                    f"audio.{hook_name} executable not found or not executable: {hook_cmd[0] if hook_cmd else ''}"
                )
        if audio.get("wired_headphone"):
            warnings_list.append(
                "Detected wired_headphone without mic; use a CTIA TRRS mic-impedance attenuator cable for wired_headset"
            )
        if audio.get("wired_headset") and audio.get("headset_music_volume") == 0:
            warnings_list.append("wired_headset media volume is 0")
        if audio.get("wired_headset") and audio.get("music_muted"):
            warnings_list.append("STREAM_MUSIC is muted while wired_headset is active")

        battery = device.battery_info()
        temp_c = battery.get("temperature_c")
        if temp_c is not None and temp_c > config.device.max_battery_temp_c:
            warnings_list.append(
                f"Battery temperature {temp_c}°C exceeds threshold {config.device.max_battery_temp_c}°C"
            )
        level = battery.get("level")
        voltage_mv = battery.get("voltage_mv")
        if (
            battery.get("plugged")
            and level is not None
            and level >= 95
            and voltage_mv is not None
            and voltage_mv >= 4300
        ):
            warnings_list.append(
                f"Battery is near full at high voltage ({level}%, {voltage_mv} mV while plugged); "
                "consider capping charge to 50-80% (smart plug or charge controller) for 24/7 use"
            )

        healthy = (
            screen_ok
            and installed_version is not None
            and ui_report["ok"]
            and ime_report["ok"]
            and (temp_c is None or temp_c <= config.device.max_battery_temp_c)
        )
        return {
            "healthy": healthy,
            "warnings": warnings_list,
            "adb": {"ok": True, "serial": device.serial},
            "screen": {"ok": screen_ok, **screen},
            "app": {
                "package": pkg,
                "version": installed_version,
                "expected_version": expected_version,
                "version_match": version_match,
                "foreground_package": cur_app.get("package", ""),
                "in_foreground": in_fg,
            },
            "ui": ui_report,
            "ime": ime_report,
            "audio": audio,
            "battery": battery,
        }
    finally:
        if woke_screen and config.device.auto_sleep:
            try:
                if device.is_screen_on():
                    device.sleep_screen()
            except Exception as exc:
                logger.warning("doctor: failed to re-sleep screen: %s", exc)
