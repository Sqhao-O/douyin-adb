"""Offline unit tests for douyin_adb.audio (M2-1)."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from typing import Any

from douyin_adb.audio import (
    play_audio,
    probe_audio_duration,
    record_audio,
    render_cmd,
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


if __name__ == "__main__":
    unittest.main()
