"""Pluggable shell-free audio playback, recording, duration probing, TTS, and ASR hooks."""

from __future__ import annotations

import math
import re
import subprocess
import wave
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from .runtime import AudioConfig, DeviceError, InvalidArgsError

SubprocessRunner = Callable[..., subprocess.CompletedProcess[str]]
_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z0-9_]+)\}")


def render_cmd(template: Sequence[str], **variables: str) -> list[str]:
    """Single-pass substitution of `{file}` / `{duration}` / `{text}` / `{stem}` / `{voice}` (never shell=True)."""
    if isinstance(template, (str, bytes)) or not template:
        raise InvalidArgsError("Audio command template must be a non-empty list of strings")

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        return variables[key] if key in variables else match.group(0)

    return [_PLACEHOLDER_RE.sub(_replace, str(part)) for part in template]


def _probe_wav(path: Path) -> float | None:
    try:
        with wave.open(str(path), "rb") as wf:
            rate = wf.getframerate()
            frames = wf.getnframes()
            if rate > 0:
                return frames / float(rate)
    except (wave.Error, EOFError, OSError):
        return None
    return None


def probe_audio_duration(
    audio_path: str | Path,
    *,
    runner: SubprocessRunner = subprocess.run,
) -> float:
    """Return local audio duration in seconds (stdlib wave first, ffprobe fallback for MP3/etc)."""
    path = Path(audio_path).expanduser().resolve()
    if not path.is_file():
        raise InvalidArgsError(f"Audio file not found: {path}")
    if path.stat().st_size == 0:
        raise InvalidArgsError(f"Audio file is empty: {path}")

    wav_dur = _probe_wav(path)
    if wav_dur is not None:
        if wav_dur <= 0:
            raise InvalidArgsError(f"Audio duration must be > 0s: {path}")
        return wav_dur

    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(path),
    ]
    try:
        proc = runner(cmd, capture_output=True, text=True, check=False, timeout=15)
    except FileNotFoundError as exc:
        raise InvalidArgsError(
            f"ffprobe not found to probe non-WAV audio {path.name}; convert to WAV or install ffmpeg"
        ) from exc
    except Exception as exc:
        raise DeviceError(f"ffprobe failed on {path}: {exc}") from exc

    if proc.returncode != 0:
        raise InvalidArgsError(f"Unsupported or corrupt audio file {path}: {proc.stderr.strip()}")
    try:
        dur = float(proc.stdout.strip().splitlines()[0])
    except (ValueError, IndexError) as exc:
        raise InvalidArgsError(f"Could not parse audio duration for {path}: {proc.stdout!r}") from exc
    if not math.isfinite(dur) or dur <= 0:
        raise InvalidArgsError(f"Audio duration must be a finite number > 0s: {path} ({dur!r})")
    return dur


def validate_voice_audio(
    audio_path: str | Path,
    *,
    max_sec: int = 58,
    runner: SubprocessRunner = subprocess.run,
) -> float:
    """Validate audio file exists, is readable, and fits within Douyin's voice duration limit."""
    dur = probe_audio_duration(audio_path, runner=runner)
    if dur > max_sec:
        raise InvalidArgsError(
            f"Audio duration {dur:.2f}s exceeds max_voice_sec limit ({max_sec}s)"
        )
    return dur


def play_audio(
    audio_path: str | Path,
    config: AudioConfig,
    *,
    duration_sec: float | None = None,
    runner: SubprocessRunner = subprocess.run,
) -> dict[str, Any]:
    """Validate duration (unless pre-validated) and execute `audio.play_cmd` without a shell."""
    if not config.play_cmd:
        raise InvalidArgsError("audio.play_cmd is not configured in config.yaml")
    path = Path(audio_path).expanduser().resolve()
    if duration_sec is not None:
        if not math.isfinite(duration_sec) or duration_sec <= 0 or duration_sec > config.max_voice_sec:
            raise InvalidArgsError(f"Invalid pre-validated audio duration: {duration_sec}")
        duration = float(duration_sec)
    else:
        duration = validate_voice_audio(path, max_sec=config.max_voice_sec, runner=runner)
    cmd = render_cmd(config.play_cmd, file=str(path), duration=str(math.ceil(duration)))
    try:
        proc = runner(cmd, capture_output=True, text=True, check=False, timeout=max(15, int(duration) + 15))
    except FileNotFoundError as exc:
        raise DeviceError(f"play_cmd executable not found: {cmd[0]}") from exc
    except Exception as exc:
        raise DeviceError(f"play_cmd failed: {exc}") from exc
    if proc.returncode != 0:
        raise DeviceError(f"play_cmd exited {proc.returncode}: {proc.stderr.strip()}")
    return {"file": str(path), "duration_sec": round(duration, 2), "cmd": cmd}


def record_audio(
    out_path: str | Path,
    duration_sec: float,
    config: AudioConfig,
    *,
    runner: SubprocessRunner = subprocess.run,
) -> Path:
    """Execute configured `audio.record_cmd` to capture audio into `out_path`."""
    if not config.record_cmd:
        raise InvalidArgsError("audio.record_cmd is not configured in config.yaml")
    if not math.isfinite(duration_sec) or duration_sec <= 0:
        raise InvalidArgsError(f"Recording duration must be a finite number > 0, got {duration_sec}")
    dest = Path(out_path).expanduser().resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dur_int = max(1, math.ceil(duration_sec))
    cmd = render_cmd(config.record_cmd, file=str(dest), duration=str(dur_int))
    try:
        proc = runner(cmd, capture_output=True, text=True, check=False, timeout=dur_int + 20)
    except FileNotFoundError as exc:
        raise DeviceError(f"record_cmd executable not found: {cmd[0]}") from exc
    except Exception as exc:
        raise DeviceError(f"record_cmd failed: {exc}") from exc
    if proc.returncode != 0:
        raise DeviceError(f"record_cmd exited {proc.returncode}: {proc.stderr.strip()}")
    if not dest.is_file() or dest.stat().st_size == 0:
        raise DeviceError(f"record_cmd produced no audio output at {dest}")
    return dest


def transcribe_audio(
    audio_path: str | Path,
    config: AudioConfig,
    *,
    runner: SubprocessRunner = subprocess.run,
) -> str | None:
    """Optionally transcribe audio via `audio.asr_cmd` (returns None when unconfigured)."""
    if not config.asr_cmd:
        return None
    path = Path(audio_path).expanduser().resolve()
    if not path.is_file():
        raise InvalidArgsError(f"Audio file not found for ASR: {path}")
    cmd = render_cmd(config.asr_cmd, file=str(path))
    try:
        proc = runner(cmd, capture_output=True, text=True, check=False, timeout=60)
    except FileNotFoundError as exc:
        raise DeviceError(f"asr_cmd executable not found: {cmd[0]}") from exc
    except Exception as exc:
        raise DeviceError(f"asr_cmd failed: {exc}") from exc
    if proc.returncode != 0:
        raise DeviceError(f"asr_cmd exited {proc.returncode}: {proc.stderr.strip()}")
    return proc.stdout.strip()


def synthesize_speech(
    text: str,
    out_path: str | Path,
    config: AudioConfig,
    *,
    voice: str | None = None,
    runner: SubprocessRunner = subprocess.run,
) -> Path:
    """Synthesize speech into `out_path` via configured `audio.tts_cmd` (shell=False)."""
    cleaned = text.strip()
    if not cleaned:
        raise InvalidArgsError("TTS text must not be empty")
    if not config.tts_cmd:
        raise InvalidArgsError("audio.tts_cmd must be configured before synthesizing speech from --text")
    timeout_s = config.tts_timeout_s
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or not math.isfinite(timeout_s) or timeout_s <= 0:
        raise InvalidArgsError(f"audio.tts_timeout_s must be a finite number > 0, got {timeout_s!r}")

    raw_out = str(out_path).strip()
    if not raw_out:
        raise InvalidArgsError("TTS output path must not be empty")
    dest = Path(raw_out).expanduser().resolve()
    if dest.is_dir():
        raise InvalidArgsError(f"TTS output path is a directory, expected a file path: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    stem = str(dest.with_suffix(""))
    cmd = render_cmd(
        config.tts_cmd,
        text=cleaned,
        file=str(dest),
        stem=stem,
        voice=(voice or "").strip(),
    )
    try:
        proc = runner(cmd, capture_output=True, text=True, check=False, timeout=float(timeout_s))
    except FileNotFoundError as exc:
        raise DeviceError(f"tts_cmd executable not found: {cmd[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise DeviceError(f"tts_cmd ({cmd[0]}) timed out after {float(timeout_s):g}s") from exc
    except Exception as exc:
        raise DeviceError(f"tts_cmd failed: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip() or (proc.stdout or "").strip()
        if len(detail) > 500:
            detail = "..." + detail[-500:]
        suffix = f": {detail}" if detail else ""
        raise DeviceError(f"tts_cmd exited {proc.returncode}{suffix}")
    if not dest.is_file() or dest.stat().st_size == 0:
        raise DeviceError(f"tts_cmd produced no audio output at {dest}")
    return dest
