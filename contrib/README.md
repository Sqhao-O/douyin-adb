# External Audio Hook Examples (`contrib/`)

`douyin-adb` intentionally keeps host audio routing, TTS, and ASR decoupled from the core package via four shell-free command hooks in `config.yaml`:

- `audio.play_cmd`: plays a local WAV/MP3 into the phone's 3.5mm mic input (via USB soundcard + ground-loop isolator + CTIA TRRS attenuator cable) while `dm voice` holds the mic button.
- `audio.tts_cmd`: optional script invoked by `dm voice --text "..." [--voice <preset>]` that receives `{text}`, `{file}`, `{stem}`, `{voice}` and writes playable audio to `{file}`.
- `audio.record_cmd`: records from the phone's 3.5mm headphone output while `dm listen` or `feed capture --audio-sec` runs.
- `audio.asr_cmd`: optional script that receives `{file}` and prints the plain-text transcript to `stdout`.

## Included Examples

| File | Purpose | Example `config.yaml` entry (use absolute paths) |
| --- | --- | --- |
| `play_pulseaudio.sh` | Play audio to a specific PulseAudio / PipeWire sink (`USB_SINK` env var) | `play_cmd: ["/path/to/douyin-adb/contrib/play_pulseaudio.sh", "{file}"]` |
| `tts_cli_example.sh` | Generic `tts_cmd` wrapper for `dm voice --text` (replace backend with your local TTS) | `tts_cmd: ["/path/to/douyin-adb/contrib/tts_cli_example.sh", "{text}", "{file}", "{voice}"]` |
| `tts_http_bridge.sh` | Generic HTTP POST JSON `tts_cmd` bridge (`TTS_HTTP_URL`, optional `TTS_ENSURE_CMD`, `TTS_DEFAULT_VOICE`, `TTS_API_TOKEN`) | `tts_cmd: ["/path/to/douyin-adb/contrib/tts_http_bridge.sh", "{text}", "{file}", "{voice}"]` |
| `record_alsa.sh` | Record 16 kHz mono WAV via `arecord` (`ALSA_CAPTURE_DEV` env var) | `record_cmd: ["/path/to/douyin-adb/contrib/record_alsa.sh", "{duration}", "{file}"]` |
| `asr_whisper_example.py` | Minimal `asr_cmd` wrapper printing clean transcript to `stdout` (`WHISPER_BIN` / `WHISPER_MODEL`) | `asr_cmd: ["python3", "/path/to/douyin-adb/contrib/asr_whisper_example.py", "{file}", "/path/to/ggml-base.bin"]` |
| `asr_http_bridge.sh` | Generic HTTP POST `asr_cmd` bridge (`ASR_HTTP_URL`, `ASR_MODE=json\|raw`, optional `ASR_ENSURE_CMD`, `ASR_API_TOKEN`) | `asr_cmd: ["/path/to/douyin-adb/contrib/asr_http_bridge.sh", "{file}"]` |

> **Notes**:
> - **Path resolution**: `audio.*_cmd` entries are executed relative to the caller's current working directory (not `config.yaml`'s directory), so prefer absolute paths—especially when launched from an MCP client.
> - **Format support**: `paplay` on older `libsndfile < 1.1` only plays WAV/FLAC/OGG (not MP3); pass WAV files or swap `paplay` for `pw-play` / `ffplay -nodisp -autoexit` if using MP3.
> - **Security**: `douyin-adb` always executes hook commands with `shell=False` using argument lists (`list[str]`), never a shell string.
