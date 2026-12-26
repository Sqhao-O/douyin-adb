#!/usr/bin/env bash
# Generic `tts_cmd` hook template for `douyin-adb dm voice --text "..." [--voice <preset>]`.
# Usage in config.yaml (prefer absolute paths so execution does not depend on CWD):
#   audio:
#     tts_cmd: ["/path/to/douyin-adb/contrib/tts_cli_example.sh", "{text}", "{file}", "{voice}"]
#     tts_timeout_s: 120
#     tts_ext: ".wav"
#
# Customize the synthesis command below to invoke your local TTS engine (e.g. GPT-SoVITS,
# Fish Speech, CosyVoice, Piper, edge-tts, or an HTTP TTS service) and write playable audio
# to OUT_FILE. All diagnostic logs must go to stderr.

set -euo pipefail

if [[ $# -lt 2 ]]; then
  echo "Usage: $0 <text> <output-audio-file> [voice-preset]" >&2
  exit 2
fi

TEXT="$1"
OUT_FILE="$2"
VOICE="${3:-${TTS_DEFAULT_VOICE:-}}"

if [[ -z "${TEXT//[[:space:]]/}" ]]; then
  echo "TTS text must not be empty" >&2
  exit 2
fi

if [[ -z "${OUT_FILE//[[:space:]]/}" ]]; then
  echo "Output audio path must not be empty" >&2
  exit 2
fi

if [[ "${VOICE}" == -* ]]; then
  echo "Invalid voice preset (must not start with '-'): ${VOICE}" >&2
  exit 2
fi

mkdir -p -- "$(dirname -- "${OUT_FILE}")"

# NOTE: When adapting to another CLI backend (e.g. Python argparse), guard against TEXT
# starting with '-' (e.g. "-5C") by passing `-- "${TEXT}"`, `--text="${TEXT}"`, or via stdin.
# Default fallback demonstration using `espeak-ng` if installed on PATH.
if command -v espeak-ng >/dev/null 2>&1; then
  if [[ -n "${VOICE}" ]]; then
    exec espeak-ng -v "${VOICE}" -w "${OUT_FILE}" -- "${TEXT}"
  else
    exec espeak-ng -w "${OUT_FILE}" -- "${TEXT}"
  fi
fi

echo "No TTS backend configured; edit contrib/tts_cli_example.sh (or point audio.tts_cmd to your local TTS script)." >&2
exit 1
