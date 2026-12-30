"""Offline unit tests for douyin_adb.audio (M2-1)."""

from __future__ import annotations

import io
import json
import os
import shutil
import stat
import subprocess
import tempfile
import threading
import unittest
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from douyin_adb.audio import (
    play_audio,
    probe_audio_duration,
    record_audio,
    render_cmd,
    synthesize_speech,
    transcribe_audio,
    validate_voice_audio,
)
from douyin_adb.runtime import AudioConfig, DeviceError, InvalidArgsError


def _write_wav(path: Path, duration_s: float, sample_rate: int = 8000) -> None:
    frames = int(duration_s * sample_rate)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * frames)


class AudioDurationAndTemplateTests(unittest.TestCase):
    def test_probe_wav_duration_and_validate_limit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            short_wav = Path(td) / "short.wav"
            _write_wav(short_wav, 2.5)
            dur = probe_audio_duration(short_wav)
            self.assertAlmostEqual(dur, 2.5, places=1)
            self.assertAlmostEqual(validate_voice_audio(short_wav, max_sec=58), 2.5, places=1)

            with self.assertRaises(InvalidArgsError):
                validate_voice_audio(short_wav, max_sec=2)

            with self.assertRaises(InvalidArgsError):
                probe_audio_duration(Path(td) / "missing.wav")

            empty = Path(td) / "empty.wav"
            empty.write_bytes(b"")
            with self.assertRaises(InvalidArgsError):
                probe_audio_duration(empty)

    def test_probe_mp3_uses_ffprobe_without_shell(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mp3 = Path(td) / "clip.mp3"
            mp3.write_bytes(b"ID3fake")
            calls: list[tuple[list[str], dict[str, Any]]] = []

            def _fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                calls.append((list(cmd), dict(kwargs)))
                return subprocess.CompletedProcess(cmd, 0, stdout="12.34\n", stderr="")

            dur = probe_audio_duration(mp3, runner=_fake_run)
            self.assertAlmostEqual(dur, 12.34, places=2)
            self.assertEqual(calls[0][0][0], "ffprobe")
            self.assertFalse(calls[0][1].get("shell", False))

    def test_render_cmd_preserves_spaces_and_braces_safely(self) -> None:
        out = render_cmd(
            ["paplay", "--device", "usb_out", "{file}", "--dur={duration}"],
            file="/tmp/my {duration} file.wav",
            duration="5",
        )
        # Single-pass substitution MUST NOT double-replace {duration} inside {file}!
        self.assertEqual(out, ["paplay", "--device", "usb_out", "/tmp/my {duration} file.wav", "--dur=5"])
        with self.assertRaises(InvalidArgsError):
            render_cmd("paplay {file}", file="/tmp/a.wav")  # type: ignore[arg-type]

    def test_probe_rejects_nan_and_inf_durations(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mp3 = Path(td) / "nan.mp3"
            mp3.write_bytes(b"ID3fake")
            for bad in ("nan\n", "inf\n", "0\n"):
                with self.assertRaises(InvalidArgsError):
                    probe_audio_duration(
                        mp3,
                        runner=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=bad, stderr=""),
                    )


class AudioHookExecutionTests(unittest.TestCase):
    def test_play_audio_invokes_play_cmd_and_rejects_missing_config(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wav = Path(td) / "voice.wav"
            _write_wav(wav, 1.5)

            with self.assertRaises(InvalidArgsError):
                play_audio(wav, AudioConfig(play_cmd=None))

            seen: list[list[str]] = []

            def _ok_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                seen.append(list(cmd))
                self.assertFalse(kwargs.get("shell", False))
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            res = play_audio(wav, AudioConfig(play_cmd=["paplay", "{file}"]), runner=_ok_run)
            self.assertEqual(seen, [["paplay", str(wav.resolve())]])
            self.assertAlmostEqual(res["duration_sec"], 1.5, places=1)

            def _fail_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="sink not found")

            with self.assertRaises(DeviceError):
                play_audio(wav, AudioConfig(play_cmd=["paplay", "{file}"]), runner=_fail_run)

    def test_record_and_transcribe_hooks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_wav = Path(td) / "rec.wav"

            def _rec_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                self.assertIn("4", cmd)
                _write_wav(out_wav, 1.0)
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            cfg = AudioConfig(
                record_cmd=["arecord", "-d", "{duration}", "{file}"],
                asr_cmd=["my-asr", "{file}"],
            )
            recorded = record_audio(out_wav, 3.2, cfg, runner=_rec_run)
            self.assertEqual(recorded, out_wav.resolve())

            def _asr_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                return subprocess.CompletedProcess(cmd, 0, stdout="  hello there \n", stderr="")

            self.assertEqual(transcribe_audio(out_wav, cfg, runner=_asr_run), "hello there")
            self.assertIsNone(transcribe_audio(out_wav, AudioConfig(asr_cmd=None), runner=_asr_run))

    def test_synthesize_speech_hook_renders_placeholders_and_validates_output(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_wav = Path(td) / "clip.wav"
            seen: list[tuple[list[str], dict[str, Any]]] = []

            def _tts_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                seen.append((list(cmd), dict(kwargs)))
                self.assertFalse(kwargs.get("shell", False))
                _write_wav(out_wav, 1.5)
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            cfg = AudioConfig(
                tts_cmd=["my-tts", "--text", "{text}", "--out", "{file}", "--stem", "{stem}", "--voice", "{voice}"],
                tts_timeout_s=95.0,
            )
            # `{file}` inside text MUST NOT be double-substituted!
            res = synthesize_speech("hello {file}", out_wav, cfg, voice="v1", runner=_tts_run)
            self.assertEqual(res, out_wav.resolve())
            self.assertEqual(
                seen[0][0],
                [
                    "my-tts",
                    "--text",
                    "hello {file}",
                    "--out",
                    str(out_wav.resolve()),
                    "--stem",
                    str(out_wav.resolve().with_suffix("")),
                    "--voice",
                    "v1",
                ],
            )
            self.assertEqual(seen[0][1].get("timeout"), 95.0)

            with self.assertRaises(InvalidArgsError):
                synthesize_speech("   ", out_wav, cfg, runner=_tts_run)
            with self.assertRaises(InvalidArgsError):
                synthesize_speech("hi", out_wav, AudioConfig(tts_cmd=None), runner=_tts_run)
            with self.assertRaises(DeviceError):
                synthesize_speech(
                    "hi",
                    Path(td) / "missing.wav",
                    cfg,
                    runner=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""),
                )
            with self.assertRaises(DeviceError):
                synthesize_speech(
                    "hi",
                    out_wav,
                    cfg,
                    runner=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="tts crash"),
                )

            # Whitespace-only stderr MUST fall back to stdout error message
            with self.assertRaises(DeviceError) as ctx_out:
                synthesize_speech(
                    "hi",
                    out_wav,
                    cfg,
                    runner=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="real stdout error\n", stderr="  \n"),
                )
            self.assertIn("real stdout error", str(ctx_out.exception))

            # TimeoutExpired MUST NOT echo private DM text in the error message
            secret_msg = "private-secret-dm-utterance"

            def _timeout_run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=95.0)

            with self.assertRaises(DeviceError) as ctx_to:
                synthesize_speech(secret_msg, out_wav, cfg, runner=_timeout_run)
            self.assertNotIn(secret_msg, str(ctx_to.exception))
            self.assertIn("timed out", str(ctx_to.exception))

            # FileNotFoundError maps cleanly to DeviceError
            def _missing_bin(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
                raise FileNotFoundError(cmd[0])

            with self.assertRaises(DeviceError):
                synthesize_speech("hi", out_wav, cfg, runner=_missing_bin)

            # 0-byte output file rejected
            empty_wav = Path(td) / "empty_out.wav"

            def _empty_run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
                empty_wav.write_bytes(b"")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with self.assertRaises(DeviceError):
                synthesize_speech("hi", empty_wav, cfg, runner=_empty_run)

            # Invalid tts_timeout_s (bool/NaN/<=0) and blank/dir out_path rejected upfront
            for bad_timeout in (True, 0, -1.0, float("nan")):
                with self.assertRaises(InvalidArgsError):
                    synthesize_speech("hi", out_wav, AudioConfig(tts_cmd=["tts", "{text}", "{file}"], tts_timeout_s=bad_timeout), runner=_tts_run)  # type: ignore[arg-type]
            with self.assertRaises(InvalidArgsError):
                synthesize_speech("hi", "   ", cfg, runner=_tts_run)
            with self.assertRaises(InvalidArgsError):
                synthesize_speech("hi", Path(td), cfg, runner=_tts_run)

            # Leading-dash text is preserved verbatim in argv list
            seen.clear()
            synthesize_speech("-5度好冷", out_wav, cfg, runner=_tts_run)
            self.assertIn("-5度好冷", seen[0][0])



def _make_wav_bytes(duration_s: float = 0.5, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    frames = int(duration_s * sample_rate)
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * frames)
    return buf.getvalue()


class TtsHttpBridgeTests(unittest.TestCase):
    BRIDGE_SCRIPT = Path(__file__).resolve().parents[1] / "contrib" / "tts_http_bridge.sh"

    def _run_with_mock_server(self, handler_cls: type[BaseHTTPRequestHandler]):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server, thread

    def test_http_bridge_success_auth_ensure_and_special_text(self) -> None:
        if not shutil.which("bash") or not shutil.which("curl"):
            self.skipTest("bash and curl required for contrib/tts_http_bridge.sh test")

        captured: list[dict[str, Any]] = []
        wav_payload = _make_wav_bytes(0.6)

        class _Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                captured.append(
                    {
                        "path": self.path,
                        "auth": self.headers.get("Authorization"),
                        "body": json.loads(raw.decode("utf-8")),
                    }
                )
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Content-Length", str(len(wav_payload)))
                self.end_headers()
                self.wfile.write(wav_payload)

            def log_message(self, format: str, *args: Any) -> None:
                return

        server, thread = self._run_with_mock_server(_Handler)
        try:
            url = f"http://127.0.0.1:{server.server_port}/synthesize"
            with tempfile.TemporaryDirectory() as td:
                td_path = Path(td)
                marker = td_path / "ensure.marker"
                ensure_script = td_path / "ensure.sh"
                ensure_script.write_text(
                    f"#!/usr/bin/env bash\necho \"woke $1\"\necho \"$1\" > \"{marker}\"\n",
                    encoding="utf-8",
                )
                ensure_script.chmod(ensure_script.stat().st_mode | stat.S_IXUSR)

                out_wav = td_path / "nested" / "reply.wav"
                env = dict(os.environ)
                env.update(
                    {
                        "TTS_HTTP_URL": url,
                        "TTS_ENSURE_CMD": f"{ensure_script} wake",
                        "TTS_API_TOKEN": "secret-test-token",
                    }
                )
                tricky_text = '-5度好冷\n"你好" {file}'
                proc = subprocess.run(
                    [str(self.BRIDGE_SCRIPT), tricky_text, str(out_wav), "preset_a:zh"],
                    capture_output=True,
                    text=True,
                    check=False,
                    env=env,
                    timeout=15,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stdout, "")
                self.assertEqual(marker.read_text(encoding="utf-8").strip(), "wake")
                self.assertTrue(out_wav.is_file())
                self.assertAlmostEqual(validate_voice_audio(out_wav), 0.6, places=1)
                self.assertEqual(len(captured), 1)
                self.assertEqual(captured[0]["path"], "/synthesize")
                self.assertEqual(captured[0]["auth"], "Bearer secret-test-token")
                self.assertEqual(
                    captured[0]["body"],
                    {"text": tricky_text, "voice": "preset_a:zh"},
                )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_http_bridge_rejects_http_error_and_empty_body_without_clobbering(self) -> None:
        if not shutil.which("bash") or not shutil.which("curl"):
            self.skipTest("bash and curl required for contrib/tts_http_bridge.sh test")

        class _ErrorHandler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                if self.path == "/empty":
                    self.send_response(200)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = json.dumps({"detail": "text exceeds limit"}).encode("utf-8")
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:
                return

        server, thread = self._run_with_mock_server(_ErrorHandler)
        try:
            with tempfile.TemporaryDirectory() as td:
                td_path = Path(td)
                existing = td_path / "existing.wav"
                existing.write_bytes(b"keep-me")
                env = dict(os.environ)
                env["TTS_HTTP_URL"] = f"http://127.0.0.1:{server.server_port}/synthesize"
                proc = subprocess.run(
                    [str(self.BRIDGE_SCRIPT), "hello", str(existing)],
                    capture_output=True,
                    text=True,
                    check=False,
                    env=env,
                    timeout=15,
                )
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn("HTTP 400", proc.stderr)
                self.assertIn("text exceeds limit", proc.stderr)
                self.assertEqual(existing.read_bytes(), b"keep-me")

                missing = td_path / "empty_out.wav"
                env["TTS_HTTP_URL"] = f"http://127.0.0.1:{server.server_port}/empty"
                proc_empty = subprocess.run(
                    [str(self.BRIDGE_SCRIPT), "hello", str(missing)],
                    capture_output=True,
                    text=True,
                    check=False,
                    env=env,
                    timeout=15,
                )
                self.assertNotEqual(proc_empty.returncode, 0)
                self.assertIn("empty", proc_empty.stderr.lower())
                self.assertFalse(missing.exists())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

if __name__ == "__main__":
    unittest.main()
