"""Offline unit tests for douyin_adb.device and douyin_adb.pages (M1-4)."""

from __future__ import annotations

import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from typing import Any

from douyin_adb.device import ADB_KEYBOARD_IME, AndroidDevice
from douyin_adb.pages import go_back, go_messages, guard_screen
from douyin_adb.runtime import DeviceError, RiskDetectedError, UiError
from douyin_adb.selectors import Bounds, load_profile

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"


def _make_png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    """Build a valid minimal 8-bit RGB PNG using stdlib zlib only."""
    sig = b"\x89PNG\r\n\x1a\n"

    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    row = b"\x00" + bytes(rgb) * width
    idat = zlib.compress(row * height)
    return sig + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


class _FakeShellResp:
    def __init__(self, output: str, exit_code: int = 0) -> None:
        self.output = output
        self.exit_code = exit_code


class _FakeTouch:
    def __init__(self, events: list[tuple[str, int, int]]) -> None:
        self.events = events

    def down(self, x: int, y: int) -> None:
        self.events.append(("down", x, y))

    def move(self, x: int, y: int) -> None:
        self.events.append(("move", x, y))

    def up(self, x: int, y: int) -> None:
        self.events.append(("up", x, y))


class _FakePilImage:
    def __init__(self, png_bytes: bytes) -> None:
        self._png_bytes = png_bytes
        self.closed = False

    def save(self, buf: Any, format: str = "PNG") -> None:
        buf.write(self._png_bytes)

    def close(self) -> None:
        self.closed = True


class FakeU2Driver:
    """In-memory mock of uiautomator2.Device for offline testing."""

    def __init__(self) -> None:
        self.ime = "com.sohu.inputmethod.sogou/.SogouIME"
        self.ime_history: list[str] = []
        self.set_input_ime_calls: list[bool] = []
        self.cleared = False
        self.sent_keys: list[str] = []
        self.raise_on_send_keys: Exception | None = None
        self.clicks: list[tuple[int, int]] = []
        self.swipes: list[list[tuple[int, int]]] = []
        self.presses: list[str] = []
        self.touch_events: list[tuple[str, int, int]] = []
        self.touch = _FakeTouch(self.touch_events)
        self.screen_on_called = 0
        self.screen_off_called = 0
        self.last_pil_image: _FakePilImage | None = None
        self.png_bytes = _make_png(16, 16, (40, 120, 200))
        self.xml_queue: list[str] = []
        self.window_policy_output = "mAwake=true\nmShowingLockscreen=false\nscreenState=SCREEN_STATE_ON\n"
        self.wake_sets_screen_on = True
        self.swipe_unlocks = False
        self.shell_cmds: list[list[str]] = []
        self.battery_output = (
            "Current Battery Service state:\n"
            "  Max charging voltage: 5000000\n"
            "  level: 72\n"
            "  voltage: 3980\n"
            "  temperature: 345\n"
            "  status: 2\n"
            "  USB powered: true\n"
        )
        self.audio_output = (
            "- STREAM_MUSIC:\n"
            "   Muted: false\n"
            "   Min: 0\n"
            "   Max: 15\n"
            "   Current: 2 (speaker): 8, 4 (headset): 10, 40000000 (default): 8\n"
            "   Devices: headset\n"
            "AUDIO_DEVICE_OUT_WIRED_HEADSET\n"
        )
        self.pkg_output = "  versionCode=410701 minSdk=23\n  versionName=41.7.0\n"
        self.current_app_info = {"package": "com.ss.android.ugc.aweme", "activity": ".main.MainActivity"}

    def shell(self, cmd: list[str] | str) -> _FakeShellResp:
        parts = cmd if isinstance(cmd, list) else cmd.split()
        self.shell_cmds.append(list(parts))
        joined = " ".join(parts)
        if parts[:2] == ["input", "swipe"] and self.swipe_unlocks:
            self.window_policy_output = "mAwake=true\nmShowingLockscreen=false\nisStatusBarKeyguard=false\nmIsShowing=false\nscreenState=SCREEN_STATE_ON\n"
            return _FakeShellResp("")
        if joined.startswith("settings get secure default_input_method"):
            return _FakeShellResp(self.ime + "\n")
        if parts[:2] == ["ime", "set"] and len(parts) >= 3:
            self.ime = parts[2]
            self.ime_history.append(self.ime)
            return _FakeShellResp(f"Input method {self.ime} selected\n")
        if parts[:2] == ["ime", "enable"]:
            return _FakeShellResp("enabled\n")
        if joined.startswith("dumpsys window policy"):
            return _FakeShellResp(self.window_policy_output)
        if joined.startswith("dumpsys battery"):
            return _FakeShellResp(self.battery_output)
        if joined.startswith("dumpsys audio"):
            return _FakeShellResp(self.audio_output)
        if joined.startswith("dumpsys package"):
            return _FakeShellResp(self.pkg_output)
        return _FakeShellResp("")

    def set_input_ime(self, enable: bool = True) -> None:
        self.set_input_ime_calls.append(enable)
        if enable:
            self.ime = ADB_KEYBOARD_IME
            self.ime_history.append(self.ime)
        elif self.ime == ADB_KEYBOARD_IME:
            self.ime = "com.android.inputmethod.latin/.LatinIME"

    def clear_text(self) -> None:
        self.cleared = True

    def send_keys(self, text: str, clear: bool = False) -> None:
        if self.raise_on_send_keys is not None:
            raise self.raise_on_send_keys
        self.sent_keys.append(text)

    def window_size(self) -> tuple[int, int]:
        return (1080, 1920)

    def dump_hierarchy(self, compressed: bool = False) -> str:
        if len(self.xml_queue) > 1:
            return self.xml_queue.pop(0)
        return self.xml_queue[0] if self.xml_queue else "<hierarchy/>"

    def screenshot(self, filename: str | None = None, format: str = "pillow") -> _FakePilImage:
        # Mirrors real uiautomator2>=3.2 behavior: format="raw" raises ValueError!
        if format not in ("pillow", "opencv"):
            raise ValueError(f"Unsupported format: {format}")
        img = _FakePilImage(self.png_bytes)
        self.last_pil_image = img
        return img

    def click(self, x: int, y: int) -> None:
        self.clicks.append((x, y))

    def swipe_points(self, points: list[tuple[int, int]], duration: float = 0.05) -> None:
        self.swipes.append(list(points))

    def press(self, key: str) -> None:
        self.presses.append(key)

    def screen_on(self) -> None:
        self.screen_on_called += 1
        if self.wake_sets_screen_on:
            self.window_policy_output = "mAwake=true\nmShowingLockscreen=false\nscreenState=SCREEN_STATE_ON\n"

    def screen_off(self) -> None:
        self.screen_off_called += 1
        self.window_policy_output = "mAwake=false\nmShowingLockscreen=false\nscreenState=SCREEN_STATE_OFF\n"

    def app_current(self) -> dict[str, str]:
        return dict(self.current_app_info)

    def app_start(self, package: str) -> None:
        self.current_app_info = {"package": package, "activity": ".main.MainActivity"}


class DeviceWrapperTests(unittest.TestCase):
    def test_input_text_safe_restores_original_ime_on_success_and_on_error(self) -> None:
        drv = FakeU2Driver()
        dev = AndroidDevice(serial="mock-01", driver=drv)

        dev.input_text_safe("hello world", read_back_fn=lambda: "发消息…")
        self.assertTrue(drv.cleared)
        self.assertEqual(drv.sent_keys, ["hello world"])
        self.assertEqual(drv.ime, "com.sohu.inputmethod.sogou/.SogouIME")
        self.assertEqual(drv.set_input_ime_calls, [True, False])

        # Custom placeholder support (e.g. comments input)
        dev.input_text_safe("nice!", read_back_fn=lambda: "善语结善缘", placeholders={"善语结善缘"})
        self.assertEqual(drv.sent_keys[-1], "nice!")

        # Even if send_keys fails mid-flight, original IME MUST be restored!
        drv.raise_on_send_keys = RuntimeError("adb glitch")
        with self.assertRaises(DeviceError):
            dev.input_text_safe("should fail", read_back_fn=lambda: "")
        self.assertEqual(drv.ime, "com.sohu.inputmethod.sogou/.SogouIME")

        # Residual non-empty draft MUST abort before typing and STILL restore IME!
        drv.raise_on_send_keys = None
        with self.assertRaises(UiError):
            dev.input_text_safe("nope", read_back_fn=lambda: "residual draft")
        self.assertEqual(drv.ime, "com.sohu.inputmethod.sogou/.SogouIME")

    def test_screenshot_rejects_empty_and_all_black_png(self) -> None:
        drv = FakeU2Driver()
        dev = AndroidDevice(serial="mock-01", driver=drv)

        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "ok.png"
            raw = dev.screenshot(out_path=out)
            self.assertTrue(raw.startswith(b"\x89PNG"))
            self.assertTrue(out.is_file())
            self.assertIsNotNone(drv.last_pil_image)
            self.assertTrue(drv.last_pil_image.closed)

        # Pure black PNG must be rejected
        drv.png_bytes = _make_png(16, 16, (0, 0, 0))
        with self.assertRaises(DeviceError):
            dev.screenshot()

        # Empty bytes must be rejected
        drv.png_bytes = b""
        with self.assertRaises(DeviceError):
            dev.screenshot()

    def test_hold_gesture_supports_cancel_slide_up_and_always_releases_touch(self) -> None:
        drv = FakeU2Driver()
        dev = AndroidDevice(serial="mock-01", driver=drv)

        dev.hold_gesture(540, 1820, warmup_ms=1, tail_ms=1, cancel_slide_up=True)
        self.assertEqual(drv.touch_events[0], ("down", 540, 1820))
        self.assertTrue(any(ev[0] == "move" and ev[2] < 1700 for ev in drv.touch_events))
        self.assertEqual(drv.touch_events[-1][0], "up")
        self.assertLess(drv.touch_events[-1][2], 1700)

        # Exception inside hold_fn MUST slide UP to cancel (not commit at mic) and release touch!
        drv.touch_events.clear()
        with self.assertRaises(RuntimeError):
            dev.hold_gesture(
                540,
                1820,
                hold_fn=lambda: (_ for _ in ()).throw(RuntimeError("audio failed")),
                warmup_ms=1,
                tail_ms=1,
            )
        self.assertTrue(any(ev[0] == "move" and ev[2] < 1700 for ev in drv.touch_events))
        self.assertEqual(drv.touch_events[-1][0], "up")
        self.assertLess(drv.touch_events[-1][2], 1700)

    def test_dumpsys_parsers_battery_audio_version_and_unlock(self) -> None:
        drv = FakeU2Driver()
        dev = AndroidDevice(serial="mock-01", driver=drv)

        bat = dev.battery_info()
        self.assertEqual(bat["level"], 72)
        self.assertAlmostEqual(bat["temperature_c"], 34.5)
        self.assertEqual(bat["voltage_mv"], 3980)
        self.assertTrue(bat["plugged"])

        # Microvolt reporting (>= 100000) rounds to mV; 0/negative/missing/Max-only returns None
        drv.battery_output = "  level: 80\n  voltage: 4120900\n  temperature: 300\n"
        self.assertEqual(dev.battery_info()["voltage_mv"], 4121)
        for no_volt in (
            "  level: 80\n  temperature: 300\n",
            "  Max charging voltage: 5000000\n  level: 80\n  temperature: 300\n",
            "  level: 80\n  voltage: 0\n  temperature: 300\n",
            "  level: 80\n  voltage: -1\n  temperature: 300\n",
        ):
            drv.battery_output = no_volt
            self.assertIsNone(dev.battery_info()["voltage_mv"])

        audio = dev.audio_route_info()
        self.assertTrue(audio["wired_headset"])
        self.assertFalse(audio["wired_headphone"])
        self.assertFalse(audio["music_muted"])
        self.assertEqual(audio["headset_music_volume"], 10)

        # Muted STREAM_MUSIC MUST be surfaced as music_muted=True
        drv.audio_output = "- STREAM_MUSIC:\n   Muted: true\n   Devices: headset\n   Current: 4 (headset): 10\n"
        self.assertTrue(dev.audio_route_info()["music_muted"])

        # Speaker-only with historical WIRED_HEADSET in Audio event log MUST NOT false-positive!
        drv.audio_output = (
            "- STREAM_MUSIC:\n"
            "   Current: 2 (speaker): 8\n"
            "   Devices: speaker\n"
            "Audio event log:\n"
            "  01-01 00:00:00 setWiredDeviceConnectionState AUDIO_DEVICE_OUT_WIRED_HEADSET state:0\n"
        )
        audio_sp = dev.audio_route_info()
        self.assertFalse(audio_sp["wired_headset"])
        self.assertFalse(audio_sp["wired_headphone"])

        # Mic-less wired_headphone must report wired_headphone=True, wired_headset=False
        drv.audio_output = "- STREAM_MUSIC:\n   Devices: headphone\n   Current: 8 (headphone): 6\n"
        audio_hp = dev.audio_route_info()
        self.assertFalse(audio_hp["wired_headset"])
        self.assertTrue(audio_hp["wired_headphone"])

        self.assertEqual(dev.app_version("com.ss.android.ugc.aweme"), "41.7.0")
        self.assertEqual(dev.ensure_unlocked(), {"screen_on": True, "locked": False})

        # Mid-sleep transition states MUST be treated as off (both 0ms mScreenOnEarly=false and 100ms mAwake=false)
        drv.window_policy_output = "mAwake=truemScreenOnEarly=false mScreenOnFully=false\n"
        self.assertFalse(dev.screen_status()["screen_on"])
        drv.window_policy_output = "mAwake=falsemScreenOnEarly=true mScreenOnFully=true\nscreenState=SCREEN_STATE_ON\n"
        self.assertFalse(dev.screen_status()["screen_on"])
        drv.wake_sets_screen_on = True
        self.assertEqual(dev.ensure_unlocked(), {"screen_on": True, "locked": False})

        # Screen staying OFF after wake attempt MUST raise DeviceError
        drv.window_policy_output = "mAwake=false\nmShowingLockscreen=false\nscreenState=SCREEN_STATE_OFF\n"
        drv.wake_sets_screen_on = False
        with self.assertRaises(DeviceError):
            dev.ensure_unlocked()
        drv.wake_sets_screen_on = True

        # Swipe-only lockscreen unlocks cleanly via `input swipe`
        drv.window_policy_output = "mAwake=true\nisStatusBarKeyguard=true\nmIsShowing=true\nscreenState=SCREEN_STATE_ON\n"
        drv.swipe_unlocks = True
        self.assertEqual(dev.ensure_unlocked(), {"screen_on": True, "locked": False})
        self.assertTrue(any(cmd[:2] == ["input", "swipe"] for cmd in drv.shell_cmds))
        drv.swipe_unlocks = False

        # Locked device that stays locked after wake + swipe MUST raise DeviceError
        drv.window_policy_output = "mAwake=true\nmShowingLockscreen=true\nscreenState=SCREEN_STATE_ON\n"
        with self.assertRaises(DeviceError):
            dev.ensure_unlocked()

    def test_tap_bounds_stays_inside_bounds(self) -> None:
        drv = FakeU2Driver()
        dev = AndroidDevice(serial="mock-01", driver=drv)
        b = Bounds(324, 540, 702, 720)
        for _ in range(20):
            x, y = dev.tap_bounds(b)
            self.assertGreaterEqual(x, b.x1)
            self.assertLessEqual(x, b.x2)
            self.assertGreaterEqual(y, b.y1)
            self.assertLessEqual(y, b.y2)


class PagesGuardAndNavTests(unittest.TestCase):
    def setUp(self) -> None:
        self.profile = load_profile("v41")

    def test_guard_screen_auto_dismisses_benign_modal(self) -> None:
        benign_xml = (
            '<hierarchy rotation="0">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" resource-id="android:id/content" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="青少年模式" bounds="[300,700][780,780]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="我知道了" clickable="true" bounds="[300,1100][780,1200]" />'
            '</node></node></node></hierarchy>'
        )
        msg_xml = (FIXTURES / "messages_list.xml").read_text(encoding="utf-8")

        drv = FakeU2Driver()
        drv.xml_queue = [benign_xml, msg_xml]
        dev = AndroidDevice(serial="mock-01", driver=drv)

        state = guard_screen(dev, self.profile, sleep_fn=lambda _: None)
        self.assertEqual(state.page, "messages")
        self.assertEqual(len(drv.clicks), 1)
        x, y = drv.clicks[0]
        self.assertTrue(300 <= x <= 780 and 1100 <= y <= 1200)

        # Stuck benign modal exceeding max_dismiss MUST raise UiError with diagnostic screenshot
        drv.xml_queue = [benign_xml]
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(UiError) as ctx:
                guard_screen(dev, self.profile, max_dismiss=2, screenshot_dir=Path(td), sleep_fn=lambda _: None)
            self.assertIsNotNone(ctx.exception.screenshot)
            self.assertTrue(Path(ctx.exception.screenshot).is_file())

    def test_guard_screen_halts_immediately_on_risk_and_saves_screenshot(self) -> None:
        risk_xml = (
            '<hierarchy rotation="0">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" resource-id="android:id/content" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="安全验证" bounds="[300,600][780,700]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="拖动滑块" bounds="[300,740][780,840]" />'
            '</node></node></node></hierarchy>'
        )
        drv = FakeU2Driver()
        drv.xml_queue = [risk_xml]
        dev = AndroidDevice(serial="mock-01", driver=drv)

        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(RiskDetectedError) as ctx:
                guard_screen(dev, self.profile, screenshot_dir=Path(td), sleep_fn=lambda _: None)
            self.assertEqual(ctx.exception.exit_code, 3)
            self.assertIn("安全验证", ctx.exception.signals)
            self.assertIsNotNone(ctx.exception.screenshot)
            self.assertTrue(Path(ctx.exception.screenshot).is_file())
            # Must NOT click anything when risk detected
            self.assertEqual(drv.clicks, [])

    def test_go_messages_backs_out_of_chat_room_and_taps_messages_slot(self) -> None:
        chat_xml = (FIXTURES / "chat_over_messages.xml").read_text(encoding="utf-8")
        feed_xml = (
            '<hierarchy rotation="0">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" resource-id="android:id/content" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="未点赞，喜欢120，按钮" bounds="[920,900][1040,1020]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="评论35，按钮" bounds="[920,1080][1040,1200]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="拍摄，按钮" bounds="[432,1790][648,1920]" />'
            '</node></node></node></hierarchy>'
        )
        msg_xml = (FIXTURES / "messages_list.xml").read_text(encoding="utf-8")

        drv = FakeU2Driver()
        drv.xml_queue = [chat_xml, feed_xml, msg_xml]
        dev = AndroidDevice(serial="mock-01", driver=drv)

        state = go_messages(dev, self.profile, sleep_fn=lambda _: None)
        self.assertEqual(state.page, "messages")
        self.assertEqual(drv.presses, ["back"])
        self.assertEqual(len(drv.clicks), 1)
        # Messages slot on 1080x1920 is x in [648, 864], y in [1790, 1920]
        x, y = drv.clicks[0]
        self.assertTrue(648 <= x <= 864 and 1790 <= y <= 1920)

        # go_back helper
        drv.xml_queue = [feed_xml]
        back_state = go_back(dev, self.profile, sleep_fn=lambda _: None)
        self.assertEqual(back_state.page, "feed")

    def test_navigate_tab_falls_back_to_back_btn_when_press_back_is_ignored(self) -> None:
        search_xml = (
            '<hierarchy rotation="0">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="返回" clickable="true" bounds="[20,80][110,160]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.EditText" text="q" bounds="[120,80][860,160]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="搜索" bounds="[900,80][1040,160]" />'
            '</node></hierarchy>'
        )
        msg_xml = (FIXTURES / "messages_list.xml").read_text(encoding="utf-8")
        drv = FakeU2Driver()
        # press_back stays on search -> back_btn tap lands on messages
        drv.xml_queue = [search_xml, search_xml, msg_xml]
        dev = AndroidDevice("mock-01", driver=drv)
        state = go_messages(dev, self.profile, sleep_fn=lambda _: None)
        self.assertEqual(state.page, "messages")
        self.assertTrue(any(20 <= x <= 110 and 80 <= y <= 160 for x, y in drv.clicks))


if __name__ == "__main__":
    unittest.main()
