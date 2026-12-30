#!/usr/bin/env bash
# Generic HTTP ASR bridge hook for `douyin-adb dm listen` / `feed capture --audio-sec`.
#
# Usage in config.yaml (prefer absolute paths so execution does not depend on CWD):
#   audio:
#     asr_cmd: ["/path/to/douyin-adb/contrib/asr_http_bridge.sh", "{file}"]
#
# Optional environment variables:
#   ASR_HTTP_URL         Target POST endpoint (default: http://127.0.0.1:9881/transcribe)
#   ASR_MODE             Request mode: "json" (default, POSTs {"file":"<abs-path>"} for local
#                        loopback gateways) or "raw" (POSTs raw audio bytes for remote endpoints)
#   ASR_ENSURE_CMD       Optional command invoked before POSTing to wake an on-demand server
#   ASR_CONNECT_TIMEOUT  curl connect timeout in seconds (default: 5)
#   ASR_MAX_TIME         curl total request timeout in seconds (default: 55)
#   ASR_API_TOKEN        Optional Bearer token sent via Authorization header
#
# Emits only the plain-text transcript on stdout; all diagnostic logs go to stderr.

set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "Usage: $0 <audio-file>" >&2
  exit 2
fi

AUDIO_FILE="$1"
if [[ -z "${AUDIO_FILE//[[:space:]]/}" ]]; then
  echo "Audio file path must not be empty" >&2
  exit 2
fi

if [[ ! -f "${AUDIO_FILE}" || ! -s "${AUDIO_FILE}" ]]; then
  echo "Audio file not found or empty: ${AUDIO_FILE}" >&2
  exit 2
fi

for bin in curl python3; do
  if ! command -v "${bin}" >/dev/null 2>&1; then
    echo "Required tool not found on PATH: ${bin}" >&2
    exit 127
  fi
done

ASR_HTTP_URL="${ASR_HTTP_URL:-http://127.0.0.1:9881/transcribe}"
ASR_MODE="${ASR_MODE:-json}"
ASR_CONNECT_TIMEOUT="${ASR_CONNECT_TIMEOUT:-5}"
ASR_MAX_TIME="${ASR_MAX_TIME:-55}"

if [[ ! "${ASR_HTTP_URL}" =~ ^https?:// ]]; then
  echo "Invalid ASR_HTTP_URL (must start with http:// or https://): ${ASR_HTTP_URL}" >&2
  exit 2
fi

if [[ "${ASR_MODE}" != "json" && "${ASR_MODE}" != "raw" ]]; then
  echo "Invalid ASR_MODE (expected 'json' or 'raw'): ${ASR_MODE}" >&2
  exit 2
fi

if [[ ! "${ASR_CONNECT_TIMEOUT}" =~ ^[0-9]+([.][0-9]+)?$ ]]; then
  echo "Invalid ASR_CONNECT_TIMEOUT: ${ASR_CONNECT_TIMEOUT}" >&2
  exit 2
fi

if [[ ! "${ASR_MAX_TIME}" =~ ^[0-9]+([.][0-9]+)?$ ]]; then
  echo "Invalid ASR_MAX_TIME: ${ASR_MAX_TIME}" >&2
  exit 2
fi

if [[ -n "${ASR_ENSURE_CMD:-}" ]]; then
  if [[ "${ASR_ENSURE_CMD}" == *$'\n'* || "${ASR_ENSURE_CMD}" == *$'\r'* ]]; then
    echo "Invalid ASR_ENSURE_CMD (must be single-line)" >&2
    exit 2
  fi
  if [[ -f "${ASR_ENSURE_CMD}" && -x "${ASR_ENSURE_CMD}" ]]; then
    "${ASR_ENSURE_CMD}" >&2
  else
    # Split whitespace-separated executable + args safely without eval or globbing.
    set -f
    IFS=$' \t\n' read -r -a _ensure_argv <<< "${ASR_ENSURE_CMD}"
    set +f
    if [[ ${#_ensure_argv[@]} -eq 0 ]]; then
      echo "Invalid ASR_ENSURE_CMD" >&2
      exit 2
    fi
    "${_ensure_argv[@]}" >&2
  fi
fi

ABS_AUDIO="$(python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "${AUDIO_FILE}")"
RESP_FILE="$(mktemp "${TMPDIR:-/tmp}/.asr_http.XXXXXX")"
CURL_CFG=""
cleanup() {
  if [[ -n "${RESP_FILE}" ]]; then
    rm -f -- "${RESP_FILE}"
  fi
  if [[ -n "${CURL_CFG}" ]]; then
    rm -f -- "${CURL_CFG}"
  fi
}
trap cleanup EXIT

CURL_ARGS=(
  -sS
  -g
  -H "Expect:"
  --connect-timeout "${ASR_CONNECT_TIMEOUT}"
  --max-time "${ASR_MAX_TIME}"
  -X POST
  -o "${RESP_FILE}"
  -w "%{http_code}"
)

if [[ "${ASR_MODE}" == "json" ]]; then
  PAYLOAD="$(python3 -c 'import json, sys; print(json.dumps({"file": sys.argv[1]}, ensure_ascii=False))' "${ABS_AUDIO}")"
  CURL_ARGS+=(-H "Content-Type: application/json" --data-binary "${PAYLOAD}")
else
  CURL_ARGS+=(-H "Content-Type: application/octet-stream" --data-binary "@${ABS_AUDIO}")
fi

if [[ -n "${ASR_API_TOKEN:-}" ]]; then
  CURL_CFG="$(mktemp "${TMPDIR:-/tmp}/.asr_auth.XXXXXX")"
  chmod 600 "${CURL_CFG}"
  python3 -c '
import json, os, sys
token = os.environ["ASR_API_TOKEN"].replace("\r", "").replace("\n", "")
with open(sys.argv[1], "w", encoding="utf-8") as fh:
    hdr = "Authorization: Bearer " + token
    fh.write("header = " + json.dumps(hdr, ensure_ascii=False) + "\n")
' "${CURL_CFG}"
  CURL_ARGS=(-K "${CURL_CFG}" "${CURL_ARGS[@]}")
fi

HTTP_CODE="$(curl "${CURL_ARGS[@]}" -- "${ASR_HTTP_URL}")"

if [[ "${HTTP_CODE}" != "200" ]]; then
  DETAIL="$(python3 -c '
import sys
try:
    with open(sys.argv[1], "rb") as fh:
        raw = fh.read(400).decode("utf-8", errors="replace")
except OSError:
    raw = ""
print(" ".join(raw.split()))
' "${RESP_FILE}")"
  if [[ -n "${DETAIL}" ]]; then
    echo "ASR HTTP request failed (HTTP ${HTTP_CODE}): ${DETAIL}" >&2
  else
    echo "ASR HTTP request failed (HTTP ${HTTP_CODE}) from ${ASR_HTTP_URL}" >&2
  fi
  exit 1
fi

python3 - "${RESP_FILE}" <<'PYEOF'
import json, sys
try:
    with open(sys.argv[1], "r", encoding="utf-8") as fh:
        data = json.loads(fh.read())
except Exception as exc:
    sys.stderr.write(f"ASR HTTP endpoint returned invalid JSON: {exc}\n")
    sys.exit(1)
if not isinstance(data, dict):
    sys.stderr.write("ASR HTTP endpoint JSON root must be an object\n")
    sys.exit(1)
if data.get("ok") is False:
    msg = data.get("error") or data.get("detail") or "unknown error"
    sys.stderr.write(f"ASR HTTP endpoint error: {msg}\n")
    sys.exit(1)
if "text" not in data or not isinstance(data["text"], str):
    sys.stderr.write("ASR HTTP response missing string 'text' field\n")
    sys.exit(1)
sys.stdout.write(data["text"].strip() + "\n")
PYEOF
