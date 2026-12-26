---
name: douyin-adb
description: Drive a single logged-in Android device running Douyin via structured JSON CLI primitives (`douyin-adb`). Use for reading/replying to DMs, browsing/understanding feed videos, reading/posting comments, liking/favoriting/sharing, searching, and running device health checks.
---

# `douyin-adb` AI Agent Skill

`douyin-adb` provides atomic, structured JSON commands over USB/Wi-Fi ADB so you can decide **what to read, watch, reply, or engage with** without brittle screen-coordinate guessing.

---

## Non-Negotiable Operating Discipline

1. **Read-Then-Act**:
   - Before sending any DM (`dm text`, `dm voice`, `dm sticker`, `dm image`), **always** run `douyin-adb dm list` and `douyin-adb dm read "<exact_name>"` first so you have the exact foreground title and recent context.
   - Before engaging with a video (`engage`, `comments post`), run `douyin-adb feed info` (and `feed capture` if visual context matters).
2. **Exit Code `3` (`RISK_DETECTED`) = Immediate Full Stop**:
   - If ANY command returns exit code `3` (or `"code": "RISK_DETECTED"`), **STOP ALL AUTOMATION IMMEDIATELY**.
   - Report the `error` and `meta.screenshot` path to the human operator.
   - **NEVER** retry, dismiss, or attempt to solve captchas, sliders, face verification, or account-restriction prompts.
3. **Never Guess Target Names or Retry Ambiguous Sends Blindly**:
   - Exit code `2` (`TARGET_MISMATCH` / `INVALID_ARGS`): check the exact conversation title returned by `dm list` before retrying.
   - Exit code `4` (`UI_ERROR` / `DEVICE_ERROR`): run `douyin-adb dm read "<exact_name>"` to verify whether a send already landed before deciding whether to retry.
   - Exit code `75` (`DEVICE_BUSY`): another command holds the device lock; wait briefly or pass `--lock-timeout 15`.
4. **Use `--dry-run` When Verifying a New Flow or Target**:
   - Every mutating command supports `--dry-run` (returns `"code": "DRY_RUN"`, exit `0`).
5. **Respect Screen Health**:
   - `douyin-adb` auto-sleeps the device screen after commands by default (`auto_sleep: true`). Only pass `--no-sleep` when chaining several back-to-back commands, and finish with `douyin-adb device sleep`.

---

## JSON Output Contract

Every CLI command writes **exactly one valid JSON object** to `stdout` (logs and warnings go to `stderr`):

```json
{
  "ok": true,
  "code": "OK",
  "data": {},
  "error": null,
  "meta": {"device": "<device-serial>", "page": "chat_room", "ms": 840, "screenshot": null}
}
```

| Exit Code | Canonical `code` | Meaning & Agent Action |
| --- | --- | --- |
| `0` | `OK` / `DRY_RUN` | Success; inspect `data`. |
| `2` | `INVALID_ARGS` / `TARGET_MISMATCH` | Bad argument or wrong chat room title; fix inputs before retrying. |
| `3` | `RISK_DETECTED` | Captcha / face check / login expired / send failure; **STOP & notify human**. |
| `4` | `UI_ERROR` / `DEVICE_ERROR` | UI or ADB failure; inspect `meta.screenshot` and run `doctor`. |
| `75` | `DEVICE_BUSY` | Device `flock` held by another process; retry or use `--lock-timeout`. |

---

## Command Reference

Global flags accepted by every command: `--config <path>`, `-s/--serial <id>`, `--lock-timeout <sec>`, `--no-sleep`, `--pretty`.

### Diagnostics & Device Control
```bash
douyin-adb doctor [--no-ime-test]                     # Full health check (ADB, version, anchors, IME, audio, battery)
douyin-adb device status                              # Screen lock, app, battery, audio route
douyin-adb device wake                                # Wake & unlock swipe keyguard
douyin-adb device sleep                               # Turn off screen
douyin-adb ui dump --sanitize --out fixture.xml       # Privacy-safe XML dump (strips non-Douyin & PII)
douyin-adb ui screenshot --out screen.png             # Validated PNG screenshot
```

### Direct Messages & Notifications
```bash
douyin-adb dm list --limit 20                         # List conversations with unread badges & safe tap bands
douyin-adb dm read "<exact_name>" --limit 20          # Read bubbles (merges sent.jsonl voice local_transcript)
douyin-adb dm text "<exact_name>" "<msg>" [--dry-run] # Safe IME text DM with exact foreground header check
douyin-adb dm voice "<exact_name>" (--audio clip.wav | --text "<msg>") [--voice <preset>] [--transcript "<text>"] [--dry-run]
douyin-adb dm listen "<exact_name>" [--index -1] [--out voice.wav] [--no-headset-check] # Record voice bubble (+ optional ASR)
douyin-adb dm sticker "<exact_name>" [--index 0] [--dry-run]
douyin-adb dm image "<exact_name>" photo.png [--dry-run]
douyin-adb notify list --limit 20                     # Read 互动消息 likes/comments/@/follow notices
```

### Feed, Multimodal Understanding, Comments, Search & Profile
```bash
douyin-adb feed tab recommend|follow|friends          # Switch feed tab
douyin-adb feed info                                  # Viewport-clipped video author, caption, counts, liked/favorited
douyin-adb feed next [--no-skip-live] [--no-skip-ad]  # Swipe next (auto-skips live streams & ads by default)
douyin-adb feed capture [--frames 4] [--interval 1.0] [--audio-sec 6] [--out grid.jpg] # Compact <150KB JPEG keyframe grid (+ optional audio/ASR)
douyin-adb comments read --limit 15                   # Open, parse, and auto-close comments drawer
douyin-adb comments post "<text>" [--reply 0] [--dry-run]
douyin-adb engage [--like] [--favorite] [--follow] [--share "<exact_name>"] [--dry-run]
douyin-adb search "<query>" --tab all|video|user --limit 10 [--open 0]
douyin-adb profile [self|"<username>"] --limit 10
```
