"""Thin Android device wrapper — sole module permitted to import uiautomator2 / adbutils."""

from __future__ import annotations

import io
import logging
import random
import re
import struct
import time
import urllib.parse
import zlib
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any

from .runtime import DeviceError, UiError
from .selectors import Bounds

logger = logging.getLogger(__name__)

ADB_KEYBOARD_IME = "com.github.uiautomator2/.AdbKeyboard"
_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_PLACEHOLDER_DRAFTS = frozenset({"", "发消息", "发消息...", "发消息…", "发送消息", "发送消息...", "发送消息…"})


def _is_black_png(data: bytes) -> bool:
    """Return True if a PNG frame has all RGB/grayscale pixels at zero (screen off / FLAG_SECURE)."""
    if len(data) < 33 or not data.startswith(_PNG_SIG):
        return True
    try:
        from PIL import Image  # Fast path; always installed alongside uiautomator2>=3.2.

        with Image.open(io.BytesIO(data)) as img:
            return all(hi == 0 for _, hi in img.convert("RGB").getextrema())
    except Exception:
        pass

    # Lightweight stdlib fallback (no Pillow): parse IHDR/IDAT for filter-0 / Up-zero black frames.
    pos, width, height, bit_depth, color_type = 8, 0, 0, 0, 0
    idat_parts: list[bytes] = []
    while pos + 8 <= len(data):
        length, ctype = struct.unpack(">I4s", data[pos : pos + 8])
        end = pos + 8 + length
        if end + 4 > len(data):
            break
        chunk = data[pos + 8 : end]
        if ctype == b"IHDR" and length >= 13:
            width, height, bit_depth, color_type = struct.unpack(">IIBB", chunk[:10])
        elif ctype == b"IDAT":
            idat_parts.append(chunk)
        elif ctype == b"IEND":
            break
        pos = end + 4

    if width <= 0 or height <= 0 or bit_depth != 8 or color_type not in (0, 2, 4, 6) or not idat_parts:
        return False
    bpp = {0: 1, 2: 3, 4: 2, 6: 4}[color_type]
    rgb_ch = 1 if color_type in (0, 4) else 3
    stride = 1 + width * bpp
    try:
        raw = memoryview(zlib.decompress(b"".join(idat_parts)))
    except zlib.error:
        return True
    if len(raw) < height * stride:
        return True

    for row in range(height):
        start = row * stride
        flt = raw[start]
        line = raw[start + 1 : start + stride]
        if flt == 0:
            if rgb_ch == bpp:
                if any(line):
                    return False
            elif any(any(line[ch::bpp]) for ch in range(rgb_ch)):
                return False
        elif flt == 2 and not any(line):
            continue
        else:
            return False
    return True


def list_online_serials() -> list[str]:
    """List online ADB device serials using lazy-imported adbutils."""
    try:
        import adbutils
    except ModuleNotFoundError as exc:
        raise DeviceError(
            "adbutils/uiautomator2 is not installed; install dependencies with `pip install -e .`"
        ) from exc
    try:
        devices = adbutils.adb.device_list()
    except Exception as exc:
        raise DeviceError(f"Failed to query ADB devices: {exc}") from exc
    return [d.serial for d in devices if getattr(d, "serial", None)]


def resolve_serial(serial: str | None = None) -> str:
    """Resolve an explicit serial or auto-select the sole online ADB device."""
    if serial and serial.strip():
        return serial.strip()
    online = list_online_serials()
    if not online:
        raise DeviceError("No online ADB devices found; check USB/Wi-Fi debugging and `adb devices`")
    if len(online) > 1:
        raise DeviceError(
            f"Multiple ADB devices connected ({', '.join(online)}); pass --serial or set device.serial"
        )
    return online[0]


class AndroidDevice:
    """Minimal uiautomator2 wrapper with human-like gestures, safe IME recovery, and unlock checks."""

    def __init__(self, serial: str, *, driver: Any) -> None:
        self.serial = serial
        self._u2 = driver

    @classmethod
    def connect(cls, serial: str | None = None) -> AndroidDevice:
        """Connect to the target Android device (lazy-importing uiautomator2)."""
        resolved = resolve_serial(serial)
        try:
            import uiautomator2 as u2
        except ModuleNotFoundError as exc:
            raise DeviceError(
                "uiautomator2 is not installed; install dependencies with `pip install -e .`"
            ) from exc
        try:
            driver = u2.connect(resolved)
        except Exception as exc:
            raise DeviceError(f"Failed to connect to Android device {resolved}: {exc}") from exc
        return cls(serial=resolved, driver=driver)

    def shell(self, cmd: list[str] | str) -> str:
        try:
            res = self._u2.shell(cmd)
        except Exception as exc:
            raise DeviceError(f"ADB shell failed ({cmd!r}): {exc}") from exc
        if hasattr(res, "output"):
            return str(res.output)
        if isinstance(res, tuple) and res:
            return str(res[0])
        return str(res)

    def window_size(self) -> tuple[int, int]:
        try:
            w, h = self._u2.window_size()
            return int(w), int(h)
        except Exception as exc:
            raise DeviceError(f"Failed to query window_size: {exc}") from exc

    def dump_xml(self, *, compressed: bool = False) -> str:
        try:
            xml = self._u2.dump_hierarchy(compressed=compressed)
        except Exception as exc:
            raise DeviceError(f"Failed to dump UI hierarchy: {exc}") from exc
        if not xml or not str(xml).strip():
            raise DeviceError("UI hierarchy dump returned empty output")
        return str(xml)

    def screenshot(self, out_path: str | Path | None = None) -> bytes:
        try:
            raw = self._u2.screenshot()
        except Exception as exc:
            raise DeviceError(f"Failed to capture screenshot: {exc}") from exc

        try:
            if hasattr(raw, "save"):
                buf = io.BytesIO()
                raw.save(buf, format="PNG")
                data = buf.getvalue()
            elif isinstance(raw, (bytes, bytearray)):
                data = bytes(raw)
            else:
                raise DeviceError(f"Unexpected screenshot payload type: {type(raw).__name__}")
        finally:
            if hasattr(raw, "close"):
                try:
                    raw.close()
                except Exception:
                    pass

        if len(data) < 64 or not data.startswith(_PNG_SIG):
            raise DeviceError("Captured screenshot is empty or not a valid PNG")
        if _is_black_png(data):
            raise DeviceError("Captured screenshot is completely black (screen off or FLAG_SECURE)")

        if out_path is not None:
            dest = Path(out_path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        return data

    def tap_point(self, x: int, y: int) -> tuple[int, int]:
        try:
            self._u2.click(int(x), int(y))
        except Exception as exc:
            raise DeviceError(f"Failed to tap ({x}, {y}): {exc}") from exc
        return (int(x), int(y))

    def tap_bounds(self, bounds: Bounds, *, jitter_ratio: float = 0.25) -> tuple[int, int]:
        if bounds.is_empty:
            raise UiError("Cannot tap empty bounds")
        cx, cy = bounds.center
        max_dx = max(0, int((bounds.width * jitter_ratio) / 2))
        max_dy = max(0, int((bounds.height * jitter_ratio) / 2))
        x = cx + random.randint(-max_dx, max_dx) if max_dx > 0 else cx
        y = cy + random.randint(-max_dy, max_dy) if max_dy > 0 else cy
        return self.tap_point(max(bounds.x1, min(bounds.x2, x)), max(bounds.y1, min(bounds.y2, y)))

    def swipe_human(
        self,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        *,
        duration_s: float = 0.35,
        steps: int = 8,
    ) -> None:
        steps = max(2, int(steps))
        ctrl_x = (x1 + x2) / 2 + random.randint(-18, 18)
        ctrl_y = (y1 + y2) / 2 + random.randint(-12, 12)
        points: list[tuple[int, int]] = []
        for i in range(steps + 1):
            t = i / steps
            u = 3 * t * t - 2 * t * t * t
            px = (1 - u) ** 2 * x1 + 2 * (1 - u) * u * ctrl_x + (u**2) * x2
            py = (1 - u) ** 2 * y1 + 2 * (1 - u) * u * ctrl_y + (u**2) * y2
            points.append((round(px), round(py)))
        step_dur = max(0.015, float(duration_s) / steps)
        try:
            if hasattr(self._u2, "swipe_points"):
                self._u2.swipe_points(points, duration=step_dur)
            else:
                self._u2.swipe(x1, y1, x2, y2, duration=duration_s)
        except Exception as exc:
            raise DeviceError(f"Swipe failed: {exc}") from exc

    def press_back(self) -> None:
        try:
            self._u2.press("back")
        except Exception as exc:
            raise DeviceError(f"Failed to press back: {exc}") from exc

    def get_current_ime(self) -> str:
        out = self.shell(["settings", "get", "secure", "default_input_method"]).strip()
        return "" if out.lower() == "null" else out

    def set_ime(self, ime: str) -> None:
        self.shell(["ime", "set", ime])

    def enable_adb_keyboard(self, enable: bool) -> None:
        if hasattr(self._u2, "set_input_ime"):
            self._u2.set_input_ime(enable)
        elif enable:
            self.shell(["ime", "enable", ADB_KEYBOARD_IME])
            self.set_ime(ADB_KEYBOARD_IME)

    def input_text_safe(
        self,
        text: str,
        *,
        clear_fn: Callable[[], None] | None = None,
        read_back_fn: Callable[[], str] | None = None,
        verify_empty: bool = True,
        placeholders: Collection[str] | None = None,
    ) -> None:
        """Switch to AdbKeyboard, clear & verify empty draft, type text, and always restore IME."""
        orig_ime = self.get_current_ime()
        allowed_empty = _PLACEHOLDER_DRAFTS if placeholders is None else (set(placeholders) | {""})
        try:
            try:
                self.enable_adb_keyboard(True)
            except Exception as exc:
                raise DeviceError(f"Failed to enable AdbKeyboard: {exc}") from exc

            try:
                if clear_fn is not None:
                    clear_fn()
                else:
                    self._u2.clear_text()
            except Exception as exc:
                raise DeviceError(f"Failed to clear input field: {exc}") from exc

            if verify_empty and read_back_fn is not None:
                remaining = (read_back_fn() or "").strip()
                if remaining not in allowed_empty:
                    raise UiError(f"Input field not empty after clear: {remaining!r}")

            try:
                self._u2.send_keys(text, clear=False)
            except Exception as exc:
                raise DeviceError(f"Failed to send text via AdbKeyboard: {exc}") from exc
        finally:
            try:
                self.enable_adb_keyboard(False)
            except Exception as exc:
                logger.warning("Failed to disable AdbKeyboard: %s", exc)
            if orig_ime and orig_ime != ADB_KEYBOARD_IME:
                try:
                    self.set_ime(orig_ime)
                except Exception as exc:
                    logger.warning("Failed to restore original IME %s: %s", orig_ime, exc)

    def _slide_up(self, cur_x: int, cur_y: int, distance_px: int) -> int:
        start_y = cur_y
        target_y = max(20, start_y - abs(int(distance_px)))
        for step in range(1, 5):
            ny = round(start_y + (target_y - start_y) * (step / 4))
            self._u2.touch.move(cur_x, ny)
            cur_y = ny
            time.sleep(0.03)
        time.sleep(0.15)
        return cur_y

    def hold_gesture(
        self,
        x: int,
        y: int,
        *,
        hold_fn: Callable[[], Any] | None = None,
        warmup_ms: int = 500,
        tail_ms: int = 400,
        cancel_slide_up: bool = False,
        cancel_on_error: bool = True,
        slide_distance_px: int | None = None,
    ) -> None:
        """Press-and-hold gesture: slides up to cancel on error/dry-run and always runs touch.up."""
        cur_x, cur_y = int(x), int(y)
        if slide_distance_px is None:
            try:
                _, h = self.window_size()
                dist = max(360, int(h * 0.25))
            except Exception:
                dist = 360
        else:
            dist = abs(int(slide_distance_px))
        try:
            self._u2.touch.down(cur_x, cur_y)
        except Exception as exc:
            raise DeviceError(f"Failed to start hold gesture at ({cur_x}, {cur_y}): {exc}") from exc

        try:
            if warmup_ms > 0:
                time.sleep(warmup_ms / 1000.0)
            if hold_fn is not None:
                hold_fn()
            if tail_ms > 0:
                time.sleep(tail_ms / 1000.0)
            if cancel_slide_up:
                cur_y = self._slide_up(cur_x, cur_y, dist)
        except BaseException:
            if cancel_on_error:
                try:
                    cur_y = self._slide_up(cur_x, cur_y, dist)
                except Exception as exc:
                    logger.warning("Failed to slide-up cancel hold gesture: %s", exc)
            raise
        finally:
            try:
                self._u2.touch.up(cur_x, cur_y)
            except Exception as exc:
                logger.warning("Failed to release touch at (%d, %d): %s", cur_x, cur_y, exc)

    def screen_status(self) -> dict[str, bool]:
        out = self.shell(["dumpsys", "window", "policy"])
        # During Android's screen-off transition, mScreenOnEarly/mScreenOnFully flip false first
        # (at 0ms while mAwake=true lingers) and mAwake flips false ~100ms later; treat any off
        # signal as screen_on=False so back-to-back wake calls never race with goToSleep.
        if any(
            off in out
            for off in (
                "mAwake=false",
                "mInteractive=false",
                "mScreenOnEarly=false",
                "mScreenOnFully=false",
                "screenState=SCREEN_STATE_OFF",
            )
        ):
            screen_on = False
        else:
            screen_on = (
                "screenState=SCREEN_STATE_ON" in out
                or "mAwake=true" in out
                or "mScreenOnFully=true" in out
            )
        locked = (
            "mShowingLockscreen=true" in out
            or "isStatusBarKeyguard=true" in out
            or "mDreamingLockscreen=true" in out
            or "mIsShowing=true" in out
        )
        return {"screen_on": screen_on, "locked": locked}

    def is_screen_on(self) -> bool:
        return self.screen_status()["screen_on"]

    def is_locked(self) -> bool:
        return self.screen_status()["locked"]

    def ensure_unlocked(self) -> dict[str, bool]:
        """Wake screen if off and verify unlocked via dumpsys window policy (never stayon usb)."""
        st = self.screen_status()
        if not st["screen_on"]:
            try:
                self._u2.screen_on()
            except Exception as exc:
                raise DeviceError(f"Failed to wake screen: {exc}") from exc
            # Poll briefly: waking from Doze can take 450-900ms before mScreenOnFully flips true.
            for _ in range(10):
                time.sleep(0.2)
                st = self.screen_status()
                if st["screen_on"]:
                    break
            if not st["screen_on"]:
                raise DeviceError("Screen remained off after wake attempt")

        if st["locked"]:
            w, h = self.window_size()
            # Use `input swipe` for swipe-only lockscreens (u2.swipe_points can be dropped on Keyguard).
            self.shell(["input", "swipe", str(w // 2), str(int(h * 0.83)), str(w // 2), str(int(h * 0.16)), "200"])
            time.sleep(0.6)
            st = self.screen_status()
            if st["locked"]:
                raise DeviceError("Device is locked (mShowingLockscreen=true); unlock manually first")
        return st

    def sleep_screen(self) -> None:
        try:
            self._u2.screen_off()
        except Exception as exc:
            raise DeviceError(f"Failed to sleep screen: {exc}") from exc
        # Wait briefly for PowerManager to commit mAwake=false so immediate back-to-back calls
        # (e.g. MCP tools) do not race with an in-flight goToSleep transition.
        for _ in range(5):
            try:
                out = self.shell(["dumpsys", "window", "policy"])
            except Exception:
                break
            if "mAwake=true" not in out and (
                "mAwake=false" in out
                or "mInteractive=false" in out
                or "screenState=SCREEN_STATE_OFF" in out
            ):
                break
            time.sleep(0.1)

    def app_version(self, package: str = "com.ss.android.ugc.aweme") -> str | None:
        out = self.shell(["dumpsys", "package", package])
        m = re.search(r"versionName=([^\s]+)", out)
        return m.group(1) if m else None

    def current_app(self) -> dict[str, str]:
        try:
            info = self._u2.app_current()
            return {
                "package": str(info.get("package", "")),
                "activity": str(info.get("activity", "")),
            }
        except Exception as exc:
            raise DeviceError(f"Failed to query foreground app: {exc}") from exc

    def launch_app(self, package: str = "com.ss.android.ugc.aweme") -> None:
        try:
            self._u2.app_start(package)
        except Exception as exc:
            raise DeviceError(f"Failed to launch {package}: {exc}") from exc

    @staticmethod
    def _canonical_remote_path(remote_path: str) -> str:
        return (
            "/storage/emulated/0/" + remote_path[len("/sdcard/") :]
            if remote_path.startswith("/sdcard/")
            else remote_path
        )

    def push_file(self, local_path: str | Path, remote_path: str) -> int:
        """Push a local file to device and verify remote byte size matches."""
        src = Path(local_path).expanduser().resolve()
        if not src.is_file():
            raise DeviceError(f"Local file not found: {src}")
        canonical = self._canonical_remote_path(remote_path)
        expected_size = src.stat().st_size
        remote_dir = canonical.rsplit("/", 1)[0] if "/" in canonical else ""
        if remote_dir:
            self.shell(["mkdir", "-p", remote_dir])
        try:
            self._u2.push(str(src), canonical)
        except Exception as exc:
            self.remove_remote_file(canonical)
            raise DeviceError(f"ADB push failed ({src} -> {canonical}): {exc}") from exc
        stat_out = self.shell(["stat", "-c", "%s", canonical]).strip()
        try:
            actual_size = int(stat_out.splitlines()[0].strip())
        except (ValueError, IndexError):
            actual_size = -1
        if actual_size != expected_size:
            self.remove_remote_file(canonical)
            raise DeviceError(
                f"Remote file size mismatch after push ({actual_size} != {expected_size}) for {canonical}"
            )
        return expected_size

    def scan_media_file(self, remote_path: str, *, timeout_s: float = 6.0) -> bool:
        """Refresh mtime, trigger MediaScanner broadcast, and poll MediaStore until indexed."""
        canonical = self._canonical_remote_path(remote_path)
        file_uri = "file://" + urllib.parse.quote(canonical, safe="/")
        self.shell(["touch", canonical])
        self.shell(
            [
                "am",
                "broadcast",
                "-a",
                "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
                "-d",
                file_uri,
            ]
        )
        escaped = canonical.replace("'", "''")
        deadline = time.monotonic() + max(0.5, float(timeout_s))
        while True:
            out = self.shell(
                [
                    "content",
                    "query",
                    "--uri",
                    "content://media/external/images/media",
                    "--projection",
                    "_id:_data",
                    "--where",
                    f"_data='{escaped}'",
                ]
            )
            if canonical in out and "Row:" in out:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.35)

    def remove_remote_file(self, remote_path: str) -> None:
        """Delete a temporary remote file and notify MediaScanner so stale thumbnails disappear."""
        canonical = self._canonical_remote_path(remote_path)
        file_uri = "file://" + urllib.parse.quote(canonical, safe="/")
        try:
            self.shell(["rm", "-f", canonical])
            self.shell(
                [
                    "am",
                    "broadcast",
                    "-a",
                    "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
                    "-d",
                    file_uri,
                ]
            )
        except Exception as exc:
            logger.warning("Failed to remove remote temp file %s: %s", canonical, exc)

    def battery_info(self) -> dict[str, Any]:
        out = self.shell(["dumpsys", "battery"])
        level_m = re.search(r"^\s*level:\s*(\d+)", out, re.MULTILINE)
        temp_m = re.search(r"^\s*temperature:\s*(-?\d+)", out, re.MULTILINE)
        status_m = re.search(r"^\s*status:\s*(\d+)", out, re.MULTILINE)
        volt_m = re.search(r"^\s*voltage:\s*(\d+)(?:\s|$)", out, re.MULTILINE)
        voltage_mv: int | None = None
        if volt_m:
            raw_v = int(volt_m.group(1))
            if raw_v > 0:
                voltage_mv = round(raw_v / 1000) if raw_v >= 100_000 else raw_v
        plugged = any(
            re.search(rf"^\s*{src} powered:\s*true", out, re.MULTILINE | re.IGNORECASE)
            for src in ("AC", "USB", "Wireless")
        )
        return {
            "level": int(level_m.group(1)) if level_m else None,
            "temperature_c": round(int(temp_m.group(1)) / 10.0, 1) if temp_m else None,
            "voltage_mv": voltage_mv,
            "status": int(status_m.group(1)) if status_m else None,
            "plugged": plugged,
        }

    def audio_route_info(self) -> dict[str, Any]:
        """Inspect active STREAM_MUSIC routing and volume from dumpsys audio (ignoring history logs)."""
        out = self.shell(["dumpsys", "audio"])
        wired_headset = False
        wired_headphone = False
        music_muted = False
        headset_vol: int | None = None
        speaker_vol: int | None = None
        active_devices = ""

        music_sec = re.search(r"-\s*STREAM_MUSIC:(.*?)(?:\n-\s*STREAM_|\Z)", out, re.DOTALL)
        if music_sec:
            block = music_sec.group(1)
            mute_m = re.search(r"^\s*Muted:\s*(true|false)\b", block, re.MULTILINE | re.IGNORECASE)
            if mute_m:
                music_muted = mute_m.group(1).lower() == "true"
            dev_m = re.search(r"^\s*Devices:\s*(.+)$", block, re.MULTILINE | re.IGNORECASE)
            if dev_m:
                active_devices = dev_m.group(1).strip().lower()
                tokens = [t.strip() for t in re.split(r"[,;\s]+", active_devices) if t.strip()]
                wired_headset = any(tok in {"headset", "wired_headset", "device_out_wired_headset"} for tok in tokens)
                wired_headphone = (
                    any(tok in {"headphone", "wired_headphone", "device_out_wired_headphone"} for tok in tokens)
                    and not wired_headset
                )
            m_hs = re.search(r"\((?:wired_)?headset\):\s*(\d+)", block, re.IGNORECASE)
            m_sp = re.search(r"\(speaker\):\s*(\d+)", block, re.IGNORECASE)
            if m_hs:
                headset_vol = int(m_hs.group(1))
            if m_sp:
                speaker_vol = int(m_sp.group(1))
        return {
            "wired_headset": wired_headset,
            "wired_headphone": wired_headphone,
            "music_muted": music_muted,
            "active_devices": active_devices,
            "headset_music_volume": headset_vol,
            "speaker_music_volume": speaker_vol,
        }
