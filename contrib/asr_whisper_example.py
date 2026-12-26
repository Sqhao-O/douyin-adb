#!/usr/bin/env python3
"""Example `asr_cmd` hook for douyin-adb (`stdout` must emit only the transcript text).

Configure in config.yaml (prefer absolute paths so execution does not depend on CWD):
  audio:
    asr_cmd: ["python3", "/path/to/douyin-adb/contrib/asr_whisper_example.py", "{file}", "/path/to/ggml-base.bin"]

Optional environment variables:
  WHISPER_BIN   Path to whisper.cpp CLI binary (default: `whisper-cli` or `whisper-cpp` on PATH)
  WHISPER_MODEL Default model file path if the 2nd CLI arg is omitted
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        sys.stderr.write("Usage: asr_whisper_example.py <audio-file> [model-file]\n")
        return 2

    audio_path = Path(argv[1]).expanduser().resolve()
    if not audio_path.is_file():
        sys.stderr.write(f"Audio file not found: {audio_path}\n")
        return 2

    whisper_bin = (
        os.environ.get("WHISPER_BIN")
        or shutil.which("whisper-cli")
        or shutil.which("whisper-cpp")
    )
    if not whisper_bin:
        sys.stderr.write(
            "No local whisper.cpp binary (`whisper-cli` / `whisper-cpp` / $WHISPER_BIN) found; "
            "customize contrib/asr_whisper_example.py for your ASR backend.\n"
        )
        return 1

    model_arg = argv[2] if len(argv) > 2 else os.environ.get("WHISPER_MODEL", "")
    if not model_arg:
        sys.stderr.write(
            "No whisper model specified; pass [model-file] as arg 2 or set WHISPER_MODEL.\n"
        )
        return 2
    model_path = Path(model_arg).expanduser().resolve()
    if not model_path.is_file():
        sys.stderr.write(f"Whisper model file not found: {model_path}\n")
        return 2

    proc = subprocess.run(
        [whisper_bin, "-m", str(model_path), "-f", str(audio_path), "--no-timestamps"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr)
        return proc.returncode

    transcript = " ".join(line.strip() for line in proc.stdout.splitlines() if line.strip())
    sys.stdout.write(transcript + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
