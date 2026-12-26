#!/usr/bin/env bash
# Example play_cmd hook: play a local WAV/audio file to a dedicated USB soundcard sink.
# Usage in config.yaml (prefer absolute paths so execution does not depend on CWD):
#   audio:
#     play_cmd: ["/path/to/douyin-adb/contrib/play_pulseaudio.sh", "{file}"]
# Optional env:
#   USB_SINK="alsa_output.usb-..."  (discover via `pactl list short sinks`)

set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "Usage: $0 <audio-file>" >&2
  exit 2
fi

AUDIO_FILE="$1"
if [[ ! -f "${AUDIO_FILE}" ]]; then
  echo "Audio file not found: ${AUDIO_FILE}" >&2
  exit 2
fi

if [[ -n "${USB_SINK:-}" ]]; then
  exec paplay --device="${USB_SINK}" -- "${AUDIO_FILE}"
else
  exec paplay -- "${AUDIO_FILE}"
fi
