"""Offline state-machine replay tests for douyin_adb.dm (M2-2..M2-4)."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from typing import Any

from douyin_adb.cli import run_cli
from douyin_adb.device import AndroidDevice
from douyin_adb.dm import (
    dm_image,
    dm_list,
    dm_listen,
    dm_read,
    dm_sticker,
    dm_text,
    dm_voice,
    notify_list,
)
from douyin_adb.runtime import (
    AppConfig,
    AudioConfig,
    Config,
    DeviceConfig,
    DeviceError,
    InvalidArgsError,
    PathsConfig,
    RiskDetectedError,
    SentLog,
    TargetMismatchError,
    UiError,
)
from douyin_adb.selectors import load_profile
from test_pages import FakeU2Driver

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"


def _write_wav(path: Path, duration_s: float) -> None:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(b"\x00\x00" * int(8000 * duration_s))


def _make_config(td: Path, *, play_cmd: list[str] | None = None) -> Config:
    return Config(
        device=DeviceConfig(serial="mock-01", lock_timeout=0, auto_sleep=False),
        app=AppConfig(package="com.ss.android.ugc.aweme", selector_profile="v41"),
        paths=PathsConfig(data_dir=td / "data", screenshot_dir=td / "shots"),
        audio=AudioConfig(play_cmd=play_cmd, hold_warmup_ms=1, hold_tail_ms=1, max_voice_sec=58),
    )


class _DmFakeDriver(FakeU2Driver):
    """Extends FakeU2Driver with push/stat/media-scan support for M2 offline replay tests."""

    def __init__(self) -> None:
        super().__init__()
        self.pushed: dict[str, bytes] = {}
        self.removed: list[str] = []
        self.media_scanned: list[str] = []

    def push(self, src: str, dst: str) -> None:
        self.pushed[dst] = Path(src).read_bytes()

    def shell(self, cmd: list[str] | str):  # type: ignore[override]
        parts = cmd if isinstance(cmd, list) else cmd.split()
        joined = " ".join(parts)
        if parts[:2] == ["stat", "-c"] and len(parts) >= 4:
            dst = parts[3]
            size = len(self.pushed.get(dst, b""))
            return type("Resp", (), {"output": f"{size}\n", "exit_code": 0})()
        if parts and parts[0] == "mkdir":
            return type("Resp", (), {"output": "", "exit_code": 0})()
        if parts and parts[0] == "touch":
            return type("Resp", (), {"output": "", "exit_code": 0})()
        if parts[:2] == ["am", "broadcast"]:
            self.media_scanned.append(joined)
            return type("Resp", (), {"output": "Broadcast completed: result=0\n", "exit_code": 0})()
        if parts[:2] == ["content", "query"]:
            for dst in self.pushed:
                if dst in joined:
                    return type("Resp", (), {"output": f"Row: 0 _id=42, _data={dst}\n", "exit_code": 0})()
            return type("Resp", (), {"output": "No result found.\n", "exit_code": 0})()
        if parts[:2] == ["rm", "-f"] and len(parts) >= 3:
            self.pushed.pop(parts[2], None)
            self.removed.append(parts[2])
            return type("Resp", (), {"output": "", "exit_code": 0})()
        return super().shell(cmd)


def _chat_xml(
    title: str,
    *,
    voice_mode: bool = False,
    send_bounds: str = "[900,1100][1050,1190]",
    show_send_btn: bool = False,
    has_send_error: bool = False,
    extra_bubbles: str = "",
) -> str:
    if voice_mode:
        input_bar = (
            '<node class="android.widget.TextView" package="com.ss.android.ugc.aweme" '
            'resource-id="com.ss.android.ugc.aweme:id/microphone_btn_new" text="按住 说话" '
            'clickable="false" bounds="[140,1770][840,1880]" />'
            '<node class="android.widget.ImageView" package="com.ss.android.ugc.aweme" '
            'content-desc="文本" clickable="true" bounds="[880,1780][980,1870]" />'
        )
    else:
        send_xml = (
            f'<node class="android.widget.Button" package="com.ss.android.ugc.aweme" '
            f'content-desc="发送" text="发送" clickable="true" bounds="{send_bounds}" />'
            if show_send_btn
            else ""
        )
        input_bar = (
            '<node class="android.widget.ImageView" package="com.ss.android.ugc.aweme" '
            'content-desc="语音" clickable="true" bounds="[720,1780][810,1870]" />'
            '<node class="android.widget.EditText" package="com.ss.android.ugc.aweme" '
            'resource-id="com.ss.android.ugc.aweme:id/msg_et" text="发送消息" clickable="true" bounds="[130,1770][700,1880]" />'
            '<node class="android.widget.ImageView" package="com.ss.android.ugc.aweme" '
            'content-desc="表情" clickable="true" bounds="[820,1780][920,1870]" />'
            '<node class="android.widget.ImageView" package="com.ss.android.ugc.aweme" '
            'content-desc="更多面板" clickable="true" bounds="[940,1780][1040,1870]" />'
            f"{send_xml}"
        )

    err_node = (
        '<node class="android.widget.ImageView" package="com.ss.android.ugc.aweme" '
        'content-desc="发送失败" bounds="[560,1150][620,1210]" />'
        if has_send_error
        else ""
    )
    return (
        '<hierarchy rotation="0">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
        '<node package="com.ss.android.ugc.aweme" resource-id="android:id/content" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="返回" clickable="true" bounds="[20,80][120,180]" />'
        f'<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="{title}" bounds="[150,80][520,150]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="更多" clickable="true" bounds="[960,80][1060,180]" />'
        '<node package="com.ss.android.ugc.aweme" class="androidx.recyclerview.widget.RecyclerView" bounds="[0,200][1080,1650]">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.RelativeLayout" bounds="[0,900][1080,1040]">'
        '<node package="com.ss.android.ugc.aweme" class="android.view.View" content-desc="6 秒的语音消息,按钮" clickable="true" bounds="[520,910][924,1020]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.Button" content-desc="&lt;USER_SELF&gt;的头像" bounds="[944,910][1052,1018]" />'
        '</node>'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.RelativeLayout" bounds="[0,1100][1080,1240]">'
        f"{err_node}"
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="hi there" clickable="true" bounds="[640,1120][924,1220]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.Button" content-desc="&lt;USER_SELF&gt;的头像" bounds="[944,1120][1052,1228]" />'
        '</node>'
        f"{extra_bubbles}"
        '</node>'
        f"{input_bar}"
        '</node></node></node></hierarchy>'
    )


class DmFlowsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.profile = load_profile("v41")
        self.msg_list_xml = (FIXTURES / "messages_list.xml").read_text(encoding="utf-8")

    def test_dm_list_and_notify_list(self) -> None:
        notify_page_xml = (
            '<hierarchy rotation="0">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" resource-id="android:id/content" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="互动消息" bounds="[420,80][660,150]" />'
            '<node package="com.ss.android.ugc.aweme" class="androidx.recyclerview.widget.RecyclerView" bounds="[0,180][1080,1880]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.RelativeLayout" bounds="[0,200][1080,380]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="&lt;USER_1&gt;" bounds="[180,220][460,270]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="赞了你的作品" bounds="[180,280][620,330]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="10:15" bounds="[900,220][1030,270]" />'
            '</node></node></node></node></node></hierarchy>'
        )
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_config(Path(td))
            drv = _DmFakeDriver()
            drv.xml_queue = [self.msg_list_xml]
            dev = AndroidDevice("mock-01", driver=drv)

            res = dm_list(dev, cfg, self.profile, sleep_fn=lambda _: None)
            self.assertEqual(res["count"], 3)
            self.assertEqual(res["conversations"][1]["name"], "<USER_1>")

            drv.xml_queue = [self.msg_list_xml, notify_page_xml]
            nres = notify_list(dev, cfg, self.profile, sleep_fn=lambda _: None)
            self.assertEqual(nres["count"], 1)
            self.assertEqual(nres["notifications"][0]["summary"], "赞了你的作品")
            self.assertEqual(nres["notifications"][0]["time_text"], "10:15")

    def test_dm_read_verifies_exact_title_merges_transcript_and_rejects_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_config(Path(td))
            SentLog(cfg.paths.data_dir / "sent.jsonl").append(
                {"target": "<USER_1>", "kind": "voice", "duration_sec": 6, "local_transcript": "晚安呀"}
            )
            drv = _DmFakeDriver()
            drv.xml_queue = [self.msg_list_xml, _chat_xml("&lt;USER_1&gt;")]
            dev = AndroidDevice("mock-01", driver=drv)

            res = dm_read(dev, cfg, self.profile, "<USER_1>", sleep_fn=lambda _: None)
            self.assertEqual(res["target"], "<USER_1>")
            self.assertEqual(res["messages"][0]["local_transcript"], "晚安呀")
            # Safe middle click band x in [324, 702]
            self.assertTrue(324 <= drv.clicks[0][0] <= 702)

            # Wrong room opened -> MUST raise TargetMismatchError (exit 2)
            drv2 = _DmFakeDriver()
            drv2.xml_queue = [self.msg_list_xml, _chat_xml("&lt;USER_2&gt;")]
            dev2 = AndroidDevice("mock-01", driver=drv2)
            with self.assertRaises(TargetMismatchError) as ctx:
                dm_read(dev2, cfg, self.profile, "<USER_1>", sleep_fn=lambda _: None)
            self.assertEqual(ctx.exception.exit_code, 2)

    def test_dm_text_switches_from_voice_mode_requeries_send_bounds_and_halts_on_error_icon(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_config(Path(td))
            drv = _DmFakeDriver()
            # Voice mode -> switch to text mode -> focused input -> shifted send button -> verified readback
            drv.xml_queue = [
                _chat_xml("&lt;USER_1&gt;", voice_mode=True),
                _chat_xml("&lt;USER_1&gt;", voice_mode=False),
                _chat_xml("&lt;USER_1&gt;", voice_mode=False),  # read_back after clear
                _chat_xml("&lt;USER_1&gt;", voice_mode=False, show_send_btn=True, send_bounds="[910,1060][1050,1150]"),
                _chat_xml("&lt;USER_1&gt;", voice_mode=False),
            ]
            dev = AndroidDevice("mock-01", driver=drv)
            res = dm_text(dev, cfg, self.profile, "<USER_1>", "hi there", sleep_fn=lambda _: None)
            self.assertTrue(res["sent"])
            self.assertEqual(drv.sent_keys, ["hi there"])
            # Last tap MUST hit the re-queried shifted send button bounds [910,1060][1050,1150]!
            sx, sy = drv.clicks[-1]
            self.assertTrue(910 <= sx <= 1050 and 1060 <= sy <= 1150)
            # Original IME restored
            self.assertEqual(drv.ime, "com.sohu.inputmethod.sogou/.SogouIME")
            # Recorded in sent.jsonl
            logged = SentLog(cfg.paths.data_dir / "sent.jsonl").read_recent()
            self.assertEqual(logged[-1]["content"], "hi there")

            # Red exclamation mark after send MUST raise RiskDetectedError (exit 3)
            drv_err = _DmFakeDriver()
            drv_err.xml_queue = [
                _chat_xml("&lt;USER_1&gt;", voice_mode=False),
                _chat_xml("&lt;USER_1&gt;", voice_mode=False),
                _chat_xml("&lt;USER_1&gt;", voice_mode=False, show_send_btn=True),
                _chat_xml("&lt;USER_1&gt;", voice_mode=False, has_send_error=True),
            ]
            dev_err = AndroidDevice("mock-01", driver=drv_err)
            with self.assertRaises(RiskDetectedError) as ctx:
                dm_text(dev_err, cfg, self.profile, "<USER_1>", "hi there", sleep_fn=lambda _: None)
            self.assertEqual(ctx.exception.exit_code, 3)

    def test_dm_voice_dry_run_slides_up_and_real_send_plays_audio_and_logs_transcript(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            wav = td_path / "hi.wav"
            _write_wav(wav, 2.0)
            long_wav = td_path / "long.wav"
            _write_wav(long_wav, 60.0)

            cfg = _make_config(td_path, play_cmd=["paplay", "{file}"])
            drv = _DmFakeDriver()
            dev = AndroidDevice("mock-01", driver=drv)

            # Audio > 58s rejected BEFORE touching device
            with self.assertRaises(InvalidArgsError):
                dm_voice(dev, cfg, self.profile, "<USER_1>", long_wav, sleep_fn=lambda _: None)
            self.assertEqual(drv.clicks, [])

            # --dry-run switches to voice mode, holds mic button, slides UP to cancel
            drv.xml_queue = [
                _chat_xml("&lt;USER_1&gt;", voice_mode=False),
                _chat_xml("&lt;USER_1&gt;", voice_mode=True),
            ]
            played: list[list[str]] = []

            def _fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                played.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            dres = dm_voice(
                dev, cfg, self.profile, "<USER_1>", wav, dry_run=True, runner=_fake_run, sleep_fn=lambda _: None
            )
            self.assertTrue(dres["dry_run"])
            self.assertEqual(played, [])
            self.assertEqual(drv.touch_events[0][0], "down")
            self.assertTrue(any(ev[0] == "move" and ev[2] < 1700 for ev in drv.touch_events))

            # Real send executes play_cmd during hold and logs local_transcript
            drv.touch_events.clear()
            drv.xml_queue = [
                _chat_xml("&lt;USER_1&gt;", voice_mode=True),
                _chat_xml("&lt;USER_1&gt;", voice_mode=True),
            ]
            sres = dm_voice(
                dev,
                cfg,
                self.profile,
                "<USER_1>",
                wav,
                transcript="测试语音",
                runner=_fake_run,
                sleep_fn=lambda _: None,
            )
            self.assertTrue(sres["sent"])
            self.assertEqual(len(played), 1)
            self.assertEqual(drv.touch_events[-1][0], "up")
            self.assertGreater(drv.touch_events[-1][2], 1750)
            self.assertEqual(SentLog(cfg.paths.data_dir / "sent.jsonl").find_transcript("<USER_1>"), "测试语音")

    def test_dm_voice_with_text_synthesizes_plays_logs_transcript_and_cleans_up_temp_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            wav = td_path / "existing.wav"
            _write_wav(wav, 1.5)
            cfg = Config(
                device=DeviceConfig(serial="mock-01", lock_timeout=0, auto_sleep=False),
                app=AppConfig(package="com.ss.android.ugc.aweme", selector_profile="v41"),
                paths=PathsConfig(data_dir=td_path / "data", screenshot_dir=td_path / "shots"),
                audio=AudioConfig(
                    play_cmd=["paplay", "{file}"],
                    tts_cmd=["my-tts", "--text", "{text}", "--out", "{file}", "--voice", "{voice}"],
                    tts_timeout_s=60.0,
                    tts_ext=".wav",
                    hold_warmup_ms=1,
                    hold_tail_ms=1,
                ),
            )
            drv = _DmFakeDriver()
            dev = AndroidDevice("mock-01", driver=drv)

            # Must provide exactly one of audio_path or text (before touching device)
            with self.assertRaises(InvalidArgsError):
                dm_voice(dev, cfg, self.profile, "<USER_1>", sleep_fn=lambda _: None)
            with self.assertRaises(InvalidArgsError):
                dm_voice(dev, cfg, self.profile, "<USER_1>", wav, text="both", sleep_fn=lambda _: None)
            with self.assertRaises(InvalidArgsError):
                dm_voice(dev, cfg, self.profile, "<USER_1>", "", text="both", sleep_fn=lambda _: None)
            with self.assertRaises(InvalidArgsError):
                dm_voice(dev, cfg, self.profile, "<USER_1>", "", sleep_fn=lambda _: None)
            with self.assertRaises(InvalidArgsError):
                dm_voice(dev, cfg, self.profile, "<USER_1>", wav, voice="preset1", sleep_fn=lambda _: None)
            with self.assertRaises(InvalidArgsError):
                dm_voice(dev, cfg, self.profile, "<USER_1>", text="   ", sleep_fn=lambda _: None)
            # Direct SDK caller with unsafe tts_ext MUST be rejected upfront before creating temp dir
            bad_ext_cfg = Config(
                device=cfg.device,
                app=cfg.app,
                paths=cfg.paths,
                audio=AudioConfig(play_cmd=["paplay", "{file}"], tts_cmd=["my-tts", "{text}", "{file}"], tts_ext="/../../pwn.wav"),
            )
            with self.assertRaises(InvalidArgsError):
                dm_voice(dev, bad_ext_cfg, self.profile, "<USER_1>", text="hello", sleep_fn=lambda _: None)
            self.assertEqual(drv.clicks, [])

            # Missing tts_cmd or play_cmd fails upfront before touching device
            cfg_no_tts = _make_config(td_path, play_cmd=["paplay", "{file}"])
            with self.assertRaises(InvalidArgsError):
                dm_voice(dev, cfg_no_tts, self.profile, "<USER_1>", text="hello", sleep_fn=lambda _: None)
            cfg_no_play = Config(
                device=cfg.device,
                app=cfg.app,
                paths=cfg.paths,
                audio=AudioConfig(tts_cmd=["my-tts", "{text}", "{file}"], play_cmd=None),
            )
            with self.assertRaises(InvalidArgsError):
                dm_voice(dev, cfg_no_play, self.profile, "<USER_1>", text="hello", dry_run=False, sleep_fn=lambda _: None)

            created_paths: list[Path] = []
            seen_cmds: list[list[str]] = []

            def _runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                seen_cmds.append(list(cmd))
                if cmd[0] == "my-tts":
                    out_p = Path(cmd[cmd.index("--out") + 1])
                    _write_wav(out_p, 2.0)
                    created_paths.append(out_p)
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            # --dry-run synthesizes, validates duration, slides up to cancel, and removes temp file
            drv.xml_queue = [_chat_xml("&lt;USER_1&gt;", voice_mode=True)]
            dres = dm_voice(
                dev,
                cfg,
                self.profile,
                "<USER_1>",
                text="你好呀",
                voice="preset1",
                dry_run=True,
                runner=_runner,
                sleep_fn=lambda _: None,
            )
            self.assertTrue(dres["dry_run"])
            self.assertTrue(dres["synthesized"])
            self.assertEqual(dres["local_transcript"], "你好呀")
            self.assertEqual(len(seen_cmds), 1)
            self.assertEqual(seen_cmds[0][0], "my-tts")
            self.assertIn("preset1", seen_cmds[0])
            self.assertFalse(created_paths[-1].exists())

            # Real send synthesizes, plays temp file, logs text as local_transcript, and removes temp file
            seen_cmds.clear()
            drv.xml_queue = [
                _chat_xml("&lt;USER_1&gt;", voice_mode=True),
                _chat_xml("&lt;USER_1&gt;", voice_mode=True),
            ]
            sres = dm_voice(
                dev,
                cfg,
                self.profile,
                "<USER_1>",
                text="晚安啦",
                runner=_runner,
                sleep_fn=lambda _: None,
            )
            self.assertTrue(sres["sent"])
            self.assertTrue(sres["synthesized"])
            self.assertEqual(sres["local_transcript"], "晚安啦")
            self.assertEqual([c[0] for c in seen_cmds], ["my-tts", "paplay"])
            self.assertFalse(created_paths[-1].exists())
            self.assertEqual(SentLog(cfg.paths.data_dir / "sent.jsonl").find_transcript("<USER_1>"), "晚安啦")

            # Explicit transcript overrides synthesized text, and whitespace-only transcript normalizes to None
            drv.xml_queue = [
                _chat_xml("&lt;USER_1&gt;", voice_mode=True),
                _chat_xml("&lt;USER_1&gt;", voice_mode=True),
            ]
            sres2 = dm_voice(
                dev,
                cfg,
                self.profile,
                "<USER_1>",
                text="晚安啦",
                transcript="自定义备注",
                runner=_runner,
                sleep_fn=lambda _: None,
            )
            self.assertEqual(sres2["local_transcript"], "自定义备注")

            # Temp dir MUST be cleaned up even when synthesized audio exceeds max_voice_sec OR play_cmd fails
            def _too_long_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                out_p = Path(cmd[cmd.index("--out") + 1])
                _write_wav(out_p, 60.0)
                created_paths.append(out_p)
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with self.assertRaises(InvalidArgsError):
                dm_voice(dev, cfg, self.profile, "<USER_1>", text="太长", runner=_too_long_runner, sleep_fn=lambda _: None)
            self.assertFalse(created_paths[-1].exists())

            def _fail_play_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                if cmd[0] == "my-tts":
                    out_p = Path(cmd[cmd.index("--out") + 1])
                    _write_wav(out_p, 1.5)
                    created_paths.append(out_p)
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="sink offline")

            drv.xml_queue = [_chat_xml("&lt;USER_1&gt;", voice_mode=True)]
            with self.assertRaises(DeviceError):
                dm_voice(dev, cfg, self.profile, "<USER_1>", text="失败清理", runner=_fail_play_runner, sleep_fn=lambda _: None)
            self.assertFalse(created_paths[-1].exists())

            # CLI rejects --audio + --text together AND succeeds on happy-path --text --voice --dry-run
            drv_cli = _DmFakeDriver()
            drv_cli.xml_queue = [_chat_xml("&lt;USER_1&gt;", voice_mode=True)]
            out_s = io.StringIO()
            err_s = io.StringIO()
            rc_bad = run_cli(
                ["dm", "voice", "<USER_1>", "--audio", str(wav), "--text", "both", "--dry-run", "--no-sleep"],
                stdout=out_s,
                stderr=err_s,
                env={},
                runtime_dir=td_path,
                serial_resolver=lambda s: s or "mock-01",
                device_factory=lambda s: AndroidDevice(s, driver=drv_cli),
            )
            self.assertEqual(rc_bad, 2)

            # Happy-path CLI with a real executable python tts_cmd in config.yaml
            tts_py = td_path / "mini_tts.py"
            tts_py.write_text(
                "import sys, wave\n"
                "with wave.open(sys.argv[2], 'wb') as wf:\n"
                "    wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(8000)\n"
                "    wf.writeframes(b'\\x00\\x00' * 8000)\n",
                encoding="utf-8",
            )
            cfg_yaml = td_path / "tts_cfg.yaml"
            cfg_yaml.write_text(
                f"audio:\n  tts_cmd: ['{sys.executable}', '{tts_py}', '{{text}}', '{{file}}', '{{voice}}']\n",
                encoding="utf-8",
            )
            out_ok = io.StringIO()
            err_ok = io.StringIO()
            drv_cli2 = _DmFakeDriver()
            drv_cli2.xml_queue = [_chat_xml("&lt;USER_1&gt;", voice_mode=True)]
            rc_ok = run_cli(
                ["--config", str(cfg_yaml), "dm", "voice", "<USER_1>", "--text", "你好", "--voice", "v1", "--dry-run", "--no-sleep"],
                stdout=out_ok,
                stderr=err_ok,
                env={},
                runtime_dir=td_path,
                serial_resolver=lambda s: s or "mock-01",
                device_factory=lambda s: AndroidDevice(s, driver=drv_cli2),
            )
            self.assertEqual(rc_ok, 0)
            payload_ok = json.loads(out_ok.getvalue())
            self.assertTrue(payload_ok["ok"])
            self.assertEqual(payload_ok["code"], "DRY_RUN")
            self.assertTrue(payload_ok["data"]["synthesized"])
            self.assertEqual(payload_ok["data"]["local_transcript"], "你好")

    def test_dm_sticker_skips_add_tile_and_dm_image_scans_and_cleans_up_remote_file(self) -> None:
        sticker_panel_xml = (
            '<hierarchy rotation="0">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" resource-id="android:id/content" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="&lt;USER_1&gt;" bounds="[150,80][520,150]" />'
            '<node package="com.ss.android.ugc.aweme" resource-id="com.ss.android.ugc.aweme:id/msg_et" class="android.widget.EditText" text="发送消息" bounds="[130,1000][700,1100]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="收藏表情" clickable="true" bounds="[180,1120][280,1200]" />'
            '<node package="com.ss.android.ugc.aweme" class="androidx.recyclerview.widget.RecyclerView" bounds="[0,1210][1080,1900]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" content-desc="添加表情" clickable="true" bounds="[20,1220][240,1440]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" content-desc="动画表情" clickable="true" bounds="[270,1220][490,1440]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" content-desc="动画表情" clickable="true" bounds="[520,1220][740,1440]" />'
            '</node></node></node></node></hierarchy>'
        )
        more_panel_xml = (
            '<hierarchy rotation="0">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" resource-id="android:id/content" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="&lt;USER_1&gt;" bounds="[150,80][520,150]" />'
            '<node package="com.ss.android.ugc.aweme" resource-id="com.ss.android.ugc.aweme:id/msg_et" class="android.widget.EditText" text="发送消息" bounds="[130,1000][700,1100]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="相册" clickable="true" bounds="[80,1300][240,1460]" />'
            '</node></node></node></hierarchy>'
        )
        gallery_xml = (
            '<hierarchy rotation="0">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" resource-id="android:id/content" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="androidx.recyclerview.widget.RecyclerView" bounds="[0,200][1080,1750]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" clickable="true" bounds="[10,210][350,550]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" clickable="true" bounds="[365,210][705,550]" />'
            '</node>'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.Button" text="发送(1)" clickable="true" bounds="[820,1780][1050,1890]" />'
            '</node></node></node></hierarchy>'
        )

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            cfg = _make_config(td_path)
            drv = _DmFakeDriver()
            drv.xml_queue = [
                _chat_xml("&lt;USER_1&gt;"),
                sticker_panel_xml,
                sticker_panel_xml,
                _chat_xml("&lt;USER_1&gt;"),
            ]
            dev = AndroidDevice("mock-01", driver=drv)
            st_res = dm_sticker(dev, cfg, self.profile, "<USER_1>", index=0, sleep_fn=lambda _: None)
            self.assertTrue(st_res["sent"])
            # Must skip tile 0 ([20..240] 添加表情) and tap tile 1 ([270..490])!
            sx, sy = drv.clicks[-1]
            self.assertTrue(270 <= sx <= 490 and 1220 <= sy <= 1440)

            # dm_image push -> media scan -> gallery select -> send -> remote cleanup
            img = td_path / "photo.png"
            img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * 128)
            drv2 = _DmFakeDriver()
            drv2.xml_queue = [
                _chat_xml("&lt;USER_1&gt;"),
                more_panel_xml,
                gallery_xml,
                gallery_xml,
                _chat_xml("&lt;USER_1&gt;"),
            ]
            dev2 = AndroidDevice("mock-01", driver=drv2)
            im_res = dm_image(dev2, cfg, self.profile, "<USER_1>", img, sleep_fn=lambda _: None)
            self.assertTrue(im_res["sent"])
            self.assertTrue(any("MEDIA_SCANNER_SCAN_FILE" in s for s in drv2.media_scanned))
            self.assertEqual(len(drv2.removed), 1)
            self.assertEqual(drv2.pushed, {})

    def test_cli_dm_dry_run_returns_canonical_dry_run_code(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            drv = _DmFakeDriver()
            drv.xml_queue = [_chat_xml("&lt;USER_1&gt;")]
            out = io.StringIO()
            err = io.StringIO()
            rc = run_cli(
                ["dm", "text", "<USER_1>", "hello", "--dry-run", "--no-sleep"],
                stdout=out,
                stderr=err,
                env={},
                runtime_dir=Path(td),
                serial_resolver=lambda s: s or "mock-01",
                device_factory=lambda s: AndroidDevice(s, driver=drv),
            )
            self.assertEqual(rc, 0)
            payload = json.loads(out.getvalue())
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["code"], "DRY_RUN")
            self.assertTrue(payload["data"]["dry_run"])

    def test_m2_review_regressions_hint_clear_media_abort_search_sticker_and_1to1_transcripts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            cfg = _make_config(td_path)

            # 1. msg_et with non-hardcoded text == hint clears cleanly
            custom_hint_chat = _chat_xml("&lt;USER_1&gt;").replace(
                'text="发送消息"', 'text="随便聊点什么..." hint="随便聊点什么..."'
            )
            drv = _DmFakeDriver()
            drv.xml_queue = [
                custom_hint_chat,
                custom_hint_chat,
                _chat_xml("&lt;USER_1&gt;", show_send_btn=True),
                _chat_xml("&lt;USER_1&gt;"),
            ]
            dev = AndroidDevice("mock-01", driver=drv)
            res = dm_text(dev, cfg, self.profile, " <USER_1> ", "hi there", sleep_fn=lambda _: None)
            self.assertTrue(res["sent"])

            # 2. dm_image MUST abort with DeviceError if MediaStore fails to index (never send wrong photo!)
            img = td_path / "pic.png"
            img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * 128)
            drv_no_idx = _DmFakeDriver()
            drv_no_idx.xml_queue = [_chat_xml("&lt;USER_1&gt;")]
            dev_no_idx = AndroidDevice("mock-01", driver=drv_no_idx)
            dev_no_idx.scan_media_file = lambda *a, **kw: False  # type: ignore[method-assign]
            with self.assertRaises(DeviceError):
                dm_image(dev_no_idx, cfg, self.profile, "<USER_1>", img, sleep_fn=lambda _: None)
            self.assertEqual(len(drv_no_idx.removed), 1)

            # Invalid image header rejected upfront
            bad_img = td_path / "fake.png"
            bad_img.write_bytes(b"not a png file")
            with self.assertRaises(InvalidArgsError):
                dm_image(dev_no_idx, cfg, self.profile, "<USER_1>", bad_img, sleep_fn=lambda _: None)

            # 3. _open_via_search fallback when target not on first screen
            search_screen_xml = (
                '<hierarchy rotation="0">'
                '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
                '<node package="com.ss.android.ugc.aweme" resource-id="android:id/content" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
                '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
                '<node package="com.ss.android.ugc.aweme" class="android.widget.EditText" text="" bounds="[120,80][880,160]" />'
                '<node package="com.ss.android.ugc.aweme" class="androidx.recyclerview.widget.RecyclerView" bounds="[0,280][1080,1800]">'
                '<node package="com.ss.android.ugc.aweme" class="android.widget.RelativeLayout" bounds="[0,300][1080,460]">'
                '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="&lt;USER_FAR&gt;" bounds="[200,330][560,400]" />'
                '</node></node></node></node></node></hierarchy>'
            )
            drv_s = _DmFakeDriver()
            drv_s.xml_queue = [self.msg_list_xml, search_screen_xml, search_screen_xml, _chat_xml("&lt;USER_FAR&gt;")]
            dev_s = AndroidDevice("mock-01", driver=drv_s)
            r_s = dm_read(dev_s, cfg, self.profile, "<USER_FAR>", sleep_fn=lambda _: None)
            self.assertEqual(r_s["target"], "<USER_FAR>")

            # 4. dm_sticker fails cleanly when fav_tab missing (never sends from wrong tab)
            no_fav_xml = _chat_xml("&lt;USER_1&gt;")
            drv_st = _DmFakeDriver()
            drv_st.xml_queue = [_chat_xml("&lt;USER_1&gt;"), no_fav_xml]
            dev_st = AndroidDevice("mock-01", driver=drv_st)
            with self.assertRaises(UiError):
                dm_sticker(dev_st, cfg, self.profile, "<USER_1>", index=0, sleep_fn=lambda _: None)

            # 5. dm_read 1-to-1 matching on two consecutive self voice bubbles of same duration
            SentLog(cfg.paths.data_dir / "sent.jsonl").append(
                {"target": "<USER_1>", "kind": "voice", "duration_sec": 6, "local_transcript": "only-newest"}
            )
            two_voices = _chat_xml(
                "&lt;USER_1&gt;",
                extra_bubbles=(
                    '<node package="com.ss.android.ugc.aweme" class="android.widget.RelativeLayout" bounds="[0,1300][1080,1440]">'
                    '<node package="com.ss.android.ugc.aweme" class="android.view.View" content-desc="6 秒的语音消息,按钮" clickable="true" bounds="[520,1310][924,1420]" />'
                    '<node package="com.ss.android.ugc.aweme" class="android.widget.Button" content-desc="&lt;USER_SELF&gt;的头像" bounds="[944,1310][1052,1418]" />'
                    '</node>'
                ),
            )
            drv_v = _DmFakeDriver()
            drv_v.xml_queue = [two_voices]
            dev_v = AndroidDevice("mock-01", driver=drv_v)
            rv = dm_read(dev_v, cfg, self.profile, "<USER_1>", sleep_fn=lambda _: None)
            voice_transcripts = [m.get("local_transcript") for m in rv["messages"] if m["type"] == "voice"]
            self.assertEqual(voice_transcripts, [None, "only-newest"])

            # 6. CLI auto-sleeps after dm list when --no-sleep is NOT set
            drv_sl = _DmFakeDriver()
            drv_sl.xml_queue = [self.msg_list_xml]
            out = io.StringIO()
            rc = run_cli(
                ["dm", "list"],
                stdout=out,
                stderr=io.StringIO(),
                env={},
                runtime_dir=td_path,
                serial_resolver=lambda s: s or "mock-01",
                device_factory=lambda s: AndroidDevice(s, driver=drv_sl),
            )
            self.assertEqual(rc, 0)
            self.assertEqual(drv_sl.screen_off_called, 1)

    def test_dm_listen_records_voice_bubble_stops_playback_and_runs_optional_asr(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            out_wav = td_path / "heard.wav"
            cfg = Config(
                device=DeviceConfig(serial="mock-01", lock_timeout=0, auto_sleep=False),
                app=AppConfig(package="com.ss.android.ugc.aweme", selector_profile="v41"),
                paths=PathsConfig(data_dir=td_path / "data", screenshot_dir=td_path / "shots"),
                audio=AudioConfig(
                    record_cmd=["arecord", "-d", "{duration}", "{file}"],
                    asr_cmd=["my-asr", "{file}"],
                    hold_warmup_ms=1,
                    hold_tail_ms=1,
                ),
            )
            drv = _DmFakeDriver()
            drv.xml_queue = [_chat_xml("&lt;USER_1&gt;")]
            dev = AndroidDevice("mock-01", driver=drv)

            seen_cmds: list[list[str]] = []

            def _fake_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                seen_cmds.append(list(cmd))
                if cmd[0] == "arecord":
                    _write_wav(Path(cmd[-1]), 1.0)
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if cmd[0] == "my-asr":
                    return subprocess.CompletedProcess(cmd, 0, stdout="你好世界\n", stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            res = dm_listen(
                dev,
                cfg,
                self.profile,
                "<USER_1>",
                index=-1,
                out_path=out_wav,
                runner=_fake_runner,
                sleep_fn=lambda _: None,
            )
            self.assertEqual(res["duration_sec"], 6)
            self.assertEqual(res["voice_count"], 1)
            self.assertEqual(res["transcript"], "你好世界")
            self.assertEqual(Path(res["audio_file"]), out_wav.resolve())
            # Recorded duration = ceil(6 + 1.0) = 7s (tighter tail margin to curb auto-chain bleed)
            self.assertIn("7", seen_cmds[0])
            # Sent KEYCODE_MEDIA_PAUSE (127) in finally to prevent chaining into next unread voice!
            self.assertTrue(any(c[:3] == ["input", "keyevent", "127"] for c in drv.shell_cmds))

            # Blank or directory --out MUST fail upfront before touching device
            clicks_before = len(drv.clicks)
            with self.assertRaises(InvalidArgsError):
                dm_listen(dev, cfg, self.profile, "<USER_1>", out_path="   ", runner=_fake_runner, sleep_fn=lambda _: None)
            with self.assertRaises(InvalidArgsError):
                dm_listen(dev, cfg, self.profile, "<USER_1>", out_path=td_path, runner=_fake_runner, sleep_fn=lambda _: None)
            self.assertEqual(len(drv.clicks), clicks_before)

            # Muted STREAM_MUSIC on wired_headset MUST abort with DeviceError before tapping
            drv.audio_output = (
                "- STREAM_MUSIC:\n"
                "   Muted: true\n"
                "   Current: 4 (headset): 10\n"
                "   Devices: headset\n"
            )
            with self.assertRaises(DeviceError):
                dm_listen(dev, cfg, self.profile, "<USER_1>", runner=_fake_runner, sleep_fn=lambda _: None)
            self.assertEqual(len(drv.clicks), clicks_before)

            # Fails cleanly when wired_headset is NOT active (unless require_headset=False)
            drv.audio_output = "- STREAM_MUSIC:\n   Muted: false\n   Devices: speaker\n   Current: 2 (speaker): 8\n"
            drv.xml_queue = [_chat_xml("&lt;USER_1&gt;")]
            with self.assertRaises(DeviceError):
                dm_listen(dev, cfg, self.profile, "<USER_1>", runner=_fake_runner, sleep_fn=lambda _: None)

            # Fails cleanly when record_cmd is unconfigured (before touching device)
            cfg_no_rec = _make_config(td_path)
            with self.assertRaises(InvalidArgsError):
                dm_listen(dev, cfg_no_rec, self.profile, "<USER_1>", runner=_fake_runner, sleep_fn=lambda _: None)


if __name__ == "__main__":
    unittest.main()
