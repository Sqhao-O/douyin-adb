#!/usr/bin/env bash
# Example record_cmd hook: record 16 kHz 16-bit mono WAV from a USB soundcard capture device.
# Usage in config.yaml (prefer absolute paths so execution does not depend on CWD):
#   audio:
#     record_cmd: ["/path/to/douyin-adb/contrib/record_alsa.sh", "{duration}", "{file}"]
# Optional env:
#   ALSA_CAPTURE_DEV="plughw:CARD=Device,DEV=0"  (discover via `arecord -l`)

set -euo pipefail

if [[ $# -lt 2 ]]; then
  echo "Usage: $0 <duration-seconds> <output-wav>" >&2
  exit 2
fi

DURATION="$1"
OUT_FILE="$2"
if [[ ! "${DURATION}" =~ ^[1-9][0-9]*$ ]]; then
  echo "Invalid duration (expected positive integer seconds): ${DURATION}" >&2
  exit 2
fi

mkdir -p -- "$(dirname -- "${OUT_FILE}")"
DEV="${ALSA_CAPTURE_DEV:-default}"

exec arecord -q -D "${DEV}" -f S16_LE -r 16000 -c 1 -d "${DURATION}" -- "${OUT_FILE}"
