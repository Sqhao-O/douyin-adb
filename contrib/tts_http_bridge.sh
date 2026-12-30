#!/usr/bin/env bash
# Generic HTTP TTS bridge hook for `douyin-adb dm voice --text "..." [--voice <preset>]`.
#
# Usage in config.yaml (prefer absolute paths so execution does not depend on CWD):
#   audio:
#     tts_cmd: ["/path/to/douyin-adb/contrib/tts_http_bridge.sh", "{text}", "{file}", "{voice}"]
#     tts_timeout_s: 120
#     tts_ext: ".wav"
#
# Optional environment variables:
#   TTS_HTTP_URL         Target POST endpoint (default: http://127.0.0.1:9880/synthesize)
#   TTS_ENSURE_CMD       Optional command invoked before POSTing to wake an on-demand server
#   TTS_DEFAULT_VOICE    Fallback voice preset when the CLI does not pass --voice
#   TTS_CONNECT_TIMEOUT  curl connect timeout in seconds (default: 5)
#   TTS_MAX_TIME         curl total request timeout in seconds (default: 110)
#   TTS_API_TOKEN        Optional Bearer token sent via Authorization header
#
# All diagnostic logs are written to stderr; stdout is kept clean.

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

for bin in curl python3; do
  if ! command -v "${bin}" >/dev/null 2>&1; then
    echo "Required tool not found on PATH: ${bin}" >&2
    exit 127
  fi
done

TTS_HTTP_URL="${TTS_HTTP_URL:-http://127.0.0.1:9880/synthesize}"
TTS_CONNECT_TIMEOUT="${TTS_CONNECT_TIMEOUT:-5}"
TTS_MAX_TIME="${TTS_MAX_TIME:-110}"

if [[ ! "${TTS_CONNECT_TIMEOUT}" =~ ^[0-9]+([.][0-9]+)?$ ]]; then
  echo "Invalid TTS_CONNECT_TIMEOUT: ${TTS_CONNECT_TIMEOUT}" >&2
  exit 2
fi

if [[ ! "${TTS_MAX_TIME}" =~ ^[0-9]+([.][0-9]+)?$ ]]; then
  echo "Invalid TTS_MAX_TIME: ${TTS_MAX_TIME}" >&2
  exit 2
fi

if [[ -n "${TTS_ENSURE_CMD:-}" ]]; then
  if [[ -x "${TTS_ENSURE_CMD}" ]]; then
    "${TTS_ENSURE_CMD}" >&2
  else
    # Split whitespace-separated executable + args safely without eval or globbing.
    set -f
    read -r -a _ensure_argv <<< "${TTS_ENSURE_CMD}"
    set +f
    if [[ ${#_ensure_argv[@]} -eq 0 ]]; then
      echo "Invalid TTS_ENSURE_CMD" >&2
      exit 2
    fi
    "${_ensure_argv[@]}" >&2
  fi
fi

OUT_DIR="$(dirname -- "${OUT_FILE}")"
mkdir -p -- "${OUT_DIR}"

TMP_FILE="$(mktemp "${OUT_DIR}/.tts_http.XXXXXX")"
CURL_CFG=""
cleanup() {
  rm -f -- "${TMP_FILE}" "${CURL_CFG}"
}
trap cleanup EXIT

PAYLOAD="$(python3 -c '
import json, sys
body = {"text": sys.argv[1]}
if len(sys.argv) > 2 and sys.argv[2]:
    body["voice"] = sys.argv[2]
print(json.dumps(body, ensure_ascii=False))
' "${TEXT}" "${VOICE}")"

CURL_ARGS=(
  -sS
  --connect-timeout "${TTS_CONNECT_TIMEOUT}"
  --max-time "${TTS_MAX_TIME}"
  -X POST
  -H "Content-Type: application/json"
  --data-binary "${PAYLOAD}"
  -o "${TMP_FILE}"
  -w "%{http_code}"
)

if [[ -n "${TTS_API_TOKEN:-}" ]]; then
  CURL_CFG="$(mktemp "${OUT_DIR}/.tts_auth.XXXXXX")"
  chmod 600 "${CURL_CFG}"
  python3 -c '
import json, os, sys
token = os.environ["TTS_API_TOKEN"].replace("\r", "").replace("\n", "")
with open(sys.argv[1], "w", encoding="utf-8") as fh:
    hdr = "Authorization: Bearer " + token
    fh.write("header = " + json.dumps(hdr) + "\n")
' "${CURL_CFG}"
  CURL_ARGS=(-K "${CURL_CFG}" "${CURL_ARGS[@]}")
fi

HTTP_CODE="$(curl "${CURL_ARGS[@]}" "${TTS_HTTP_URL}")"

if [[ "${HTTP_CODE}" != "200" ]]; then
  DETAIL="$(python3 -c '
import sys
try:
    raw = open(sys.argv[1], "rb").read(400).decode("utf-8", errors="replace")
except OSError:
    raw = ""
print(" ".join(raw.split()))
' "${TMP_FILE}")"
  if [[ -n "${DETAIL}" ]]; then
    echo "TTS HTTP request failed (HTTP ${HTTP_CODE}): ${DETAIL}" >&2
  else
    echo "TTS HTTP request failed (HTTP ${HTTP_CODE}) from ${TTS_HTTP_URL}" >&2
  fi
  exit 1
fi

if [[ ! -s "${TMP_FILE}" ]]; then
  echo "TTS HTTP endpoint returned an empty response body" >&2
  exit 1
fi

mv -f -- "${TMP_FILE}" "${OUT_FILE}"
