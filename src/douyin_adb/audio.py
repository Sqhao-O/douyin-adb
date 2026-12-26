"""Pluggable shell-free audio playback, recording, duration probing, and ASR hooks."""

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
    """Single-pass substitution of `{file}` / `{duration}` in an argv list (never shell=True)."""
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
