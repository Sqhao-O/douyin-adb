"""Direct messages & interaction notifications: list, read, text, voice, listen, sticker, image, notify."""

from __future__ import annotations

import logging
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .audio import (
    SubprocessRunner,
    play_audio,
    record_audio,
    synthesize_speech,
    transcribe_audio,
    validate_voice_audio,
)
from .pages import ensure_app_foreground, go_messages, guard_screen
from .parser import (
    ScreenState,
    is_timestamp_text,
    iter_visible_nodes,
    parse_chat_header,
    parse_chat_messages,
    parse_dm_list,
    verify_chat_title,
)
from .runtime import (
    Config,
    DeviceError,
    InvalidArgsError,
    RiskDetectedError,
    SentLog,
    TargetMismatchError,
    UiError,
    normalize_audio_ext,
)
from .selectors import Bounds, SelectorProfile, UiNode

logger = logging.getLogger(__name__)

_REMOTE_IMG_DIR = "/storage/emulated/0/Pictures/douyin-adb"
_ADD_STICKER_HINTS = ("添加", "管理", "+", "＋", "更多表情")
_CAMERA_TILE_HINTS = ("拍摄", "拍照", "相机", "录像")
_SUPPORTED_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif"})


def _shot(device: Any, config: Config, prefix: str) -> str | None:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    out = config.paths.screenshot_dir / f"{prefix}_{ts}.png"
    try:
        device.screenshot(out_path=out)
        return str(out)
    except Exception:
        return None


def _ensure_ready(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> ScreenState:
    device.ensure_unlocked()
    ensure_app_foreground(device, profile, sleep_fn=sleep_fn)
    return guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)


def _require_messages_tab(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    state: ScreenState,
    *,
    sleep_fn: Callable[[float], None],
) -> ScreenState:
    if state.page != "messages":
        state = go_messages(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
    if state.page != "messages":
        shot = _shot(device, config, "dm_not_messages")
        raise UiError(f"Expected messages tab, got page={state.page}", screenshot=shot, page=state.page)
    return state


def _find_bottom_control(
    fg_root: UiNode,
    key: str,
    screen_size: tuple[int, int],
    profile: SelectorProfile,
    *,
    min_y: int | None = None,
) -> UiNode | None:
    """Pick the bottom-most matching control (optionally strictly below `min_y`) to avoid bubble collisions."""
    hits = profile.find_all(iter_visible_nodes(fg_root), key, screen_size)
    if min_y is not None:
        hits = [n for n in hits if n.bounds.y1 >= min_y]
    return max(hits, key=lambda n: n.bounds.y1) if hits else None


def _input_bar_bottom(fg_root: UiNode, screen_size: tuple[int, int], profile: SelectorProfile) -> int | None:
    for key in ("chat_room.text_input", "chat_room.voice_hold_btn"):
        node = _find_bottom_control(fg_root, key, screen_size, profile)
        if node is not None:
            return node.bounds.y2
    return None


def dm_list(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    *,
    limit: int = 20,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """List conversations on the Messages tab with unread status and safe tap points."""
    if limit <= 0:
        raise InvalidArgsError(f"limit must be > 0, got {limit}")
    state = _ensure_ready(device, config, profile, sleep_fn=sleep_fn)
    state = _require_messages_tab(device, config, profile, state, sleep_fn=sleep_fn)
    rows = parse_dm_list(state.fg_root, state.screen_size, profile)
    selected = rows[:limit]
    return {
        "conversations": [r.to_dict() for r in selected],
        "count": len(selected),
        "total_visible": len(rows),
    }


def _enclosing_list_row(node: UiNode, width: int) -> UiNode | None:
    cur: UiNode | None = node
    candidate: UiNode | None = None
    while cur is not None:
        parent = cur.parent
        if parent is not None and ("RecyclerView" in parent.class_name or "ListView" in parent.class_name):
            if cur.bounds.width >= 0.75 * width:
                return cur
        if cur.bounds.width >= 0.80 * width and cur.bounds.height <= 300:
            candidate = cur
        cur = parent
    return candidate


def _open_via_search(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    state: ScreenState,
    target: str,
    *,
    sleep_fn: Callable[[float], None],
) -> ScreenState:
    search_btn = profile.find_first(state.fg_root, "messages_tab.search_btn", state.screen_size)
    if search_btn is None:
        shot = _shot(device, config, "dm_no_search")
        raise UiError(f"Conversation {target!r} not visible and search button not found", screenshot=shot)
    device.tap_bounds(search_btn.bounds)
    sleep_fn(0.7)
    sstate = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)

    edit = next((n for n in iter_visible_nodes(sstate.fg_root) if n.class_name.endswith("EditText")), None)
    if edit is None:
        shot = _shot(device, config, "dm_search_edit")
        raise UiError("Search input EditText not found on messages search screen", screenshot=shot)

    device.tap_bounds(edit.bounds)
    sleep_fn(0.3)
    device.input_text_safe(target, verify_empty=False)
    sleep_fn(0.9)
    rstate = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)

    width, height = rstate.screen_size
    hit_row: UiNode | None = None
    for node in iter_visible_nodes(rstate.fg_root):
        if node.class_name.endswith("EditText") or node.bounds.y1 < int(0.14 * height):
            continue
        val = node.text.strip() or (node.content_desc.strip() if "TextView" in node.class_name else "")
        if val != target:
            continue
        row = _enclosing_list_row(node, width)
        if row is not None:
            hit_row = row
            break
    if hit_row is None:
        shot = _shot(device, config, "dm_search_miss")
        raise TargetMismatchError(f"Conversation {target!r} not found via search", screenshot=shot)

    tap_band = profile.get("messages_tab.row_safe_tap_x", [0.30, 0.65])
    safe_x1 = max(hit_row.bounds.x1, int(width * float(tap_band[0])))
    safe_x2 = min(hit_row.bounds.x2, int(width * float(tap_band[1])))
    if safe_x2 <= safe_x1:
        safe_x1, safe_x2 = int(width * 0.30), int(width * 0.65)
    device.tap_bounds(Bounds(safe_x1, hit_row.bounds.y1, safe_x2, hit_row.bounds.y2))
    sleep_fn(0.8)
    return guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)


def open_chat(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    target: str,
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> ScreenState:
    """Open a specific conversation by exact name and strictly verify foreground chat header."""
    cleaned = target.strip()
    if not cleaned:
        raise InvalidArgsError("target conversation name must not be empty")

    state = _ensure_ready(device, config, profile, sleep_fn=sleep_fn)
    if state.page == "chat_room":
        ok, _ = verify_chat_title(state.fg_root, cleaned, state.screen_size, profile)
        if ok:
            return state

    state = _require_messages_tab(device, config, profile, state, sleep_fn=sleep_fn)
    rows = parse_dm_list(state.fg_root, state.screen_size, profile)
    match_row = next((r for r in rows if r.name == cleaned), None)
    if match_row is not None:
        device.tap_bounds(match_row.safe_tap_bounds)
        sleep_fn(0.8)
        state = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
    else:
        state = _open_via_search(device, config, profile, state, cleaned, sleep_fn=sleep_fn)

    ok, actual = verify_chat_title(state.fg_root, cleaned, state.screen_size, profile)
    if state.page != "chat_room" or not ok:
        shot = _shot(device, config, "dm_title_mismatch")
        raise TargetMismatchError(
            f"Foreground chat header mismatch: expected {cleaned!r}, got {actual!r} (page={state.page})",
            screenshot=shot,
            page=state.page,
        )
    return state


def _ensure_text_mode(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    state: ScreenState,
    *,
    sleep_fn: Callable[[float], None],
) -> ScreenState:
    if _find_bottom_control(state.fg_root, "chat_room.text_input", state.screen_size, profile) is not None:
        return state
    sw = _find_bottom_control(state.fg_root, "chat_room.switch_to_text_btn", state.screen_size, profile)
    if sw is None:
        shot = _shot(device, config, "dm_no_text_mode")
        raise UiError("Neither chat text input nor switch-to-text button found", screenshot=shot, page=state.page)
    device.tap_bounds(sw.bounds)
    sleep_fn(0.5)
    new_state = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
    if _find_bottom_control(new_state.fg_root, "chat_room.text_input", new_state.screen_size, profile) is None:
        shot = _shot(device, config, "dm_text_mode_failed")
        raise UiError("Failed to switch chat room to text input mode", screenshot=shot, page=new_state.page)
    return new_state


def _ensure_voice_mode(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    state: ScreenState,
    *,
    sleep_fn: Callable[[float], None],
) -> ScreenState:
    if _find_bottom_control(state.fg_root, "chat_room.voice_hold_btn", state.screen_size, profile) is not None:
        return state
    sw = _find_bottom_control(state.fg_root, "chat_room.switch_to_voice_btn", state.screen_size, profile)
    if sw is None:
        shot = _shot(device, config, "dm_no_voice_mode")
        raise UiError("Neither voice hold button nor switch-to-voice button found", screenshot=shot, page=state.page)
    device.tap_bounds(sw.bounds)
    sleep_fn(0.5)
    new_state = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
    if _find_bottom_control(new_state.fg_root, "chat_room.voice_hold_btn", new_state.screen_size, profile) is None:
        shot = _shot(device, config, "dm_voice_mode_failed")
        raise UiError("Failed to switch chat room to voice hold mode", screenshot=shot, page=new_state.page)
    return new_state


def _assert_title_and_no_send_error(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    state: ScreenState,
    target: str,
) -> list[dict[str, Any]]:
    ok, actual = verify_chat_title(state.fg_root, target, state.screen_size, profile)
    if state.page != "chat_room" or not ok:
        shot = _shot(device, config, "dm_title_drift")
        raise TargetMismatchError(
            f"Chat title drifted during operation: expected {target!r}, got {actual!r} (page={state.page})",
            screenshot=shot,
            page=state.page,
        )
    msgs = parse_chat_messages(state.fg_root, state.screen_size, profile, chat_title=target)
    recent_self = [m for m in msgs[-3:] if m.is_self]
    if recent_self and recent_self[-1].has_error:
        shot = _shot(device, config, "dm_send_error")
        raise RiskDetectedError(
            "Send failure indicator (red exclamation) detected on latest self bubble",
            screenshot=shot,
            signals=["发送失败"],
            page="chat_room",
        )
    return [m.to_dict() for m in msgs]


def dm_read(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    target: str,
    *,
    limit: int = 20,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Read recent messages from an exact target conversation, merging 1-to-1 voice transcripts."""
    cleaned = target.strip()
    if limit <= 0:
        raise InvalidArgsError(f"limit must be > 0, got {limit}")
    state = open_chat(device, config, profile, cleaned, sleep_fn=sleep_fn)
    title = parse_chat_header(state.fg_root, state.screen_size, profile) or cleaned
    msgs = parse_chat_messages(state.fg_root, state.screen_size, profile, chat_title=title)[-limit:]

    # Match sent voice transcripts newest-to-oldest, consuming each sent.jsonl entry at most once.
    sent_voices = [
        e
        for e in SentLog(config.paths.data_dir / "sent.jsonl").read_recent(
            limit=200, target=cleaned, kind="voice"
        )
        if e.get("local_transcript")
    ]
    used_indices: set[int] = set()
    matched_transcripts: dict[int, str] = {}
    for idx in range(len(msgs) - 1, -1, -1):
        msg = msgs[idx]
        if not (msg.is_self and msg.type == "voice"):
            continue
        for s_idx in range(len(sent_voices) - 1, -1, -1):
            if s_idx in used_indices:
                continue
            item = sent_voices[s_idx]
            if msg.duration_sec is not None and item.get("duration_sec") is not None:
                if abs(int(item["duration_sec"]) - int(msg.duration_sec)) > 2:
                    continue
            used_indices.add(s_idx)
            matched_transcripts[idx] = str(item["local_transcript"])
            break

    out_msgs: list[dict[str, Any]] = []
    for idx, msg in enumerate(msgs):
        row = msg.to_dict()
        if idx in matched_transcripts:
            row["local_transcript"] = matched_transcripts[idx]
        out_msgs.append(row)

    return {"target": title, "messages": out_msgs, "count": len(out_msgs)}


def notify_list(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    *,
    limit: int = 20,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Open 互动消息 from the Messages tab and parse recent likes/comments/@/follow notices."""
    if limit <= 0:
        raise InvalidArgsError(f"limit must be > 0, got {limit}")
    state = _ensure_ready(device, config, profile, sleep_fn=sleep_fn)
    state = _require_messages_tab(device, config, profile, state, sleep_fn=sleep_fn)
    rows = parse_dm_list(state.fg_root, state.screen_size, profile)
    notify_row = next((r for r in rows if r.is_notify), None)
    if notify_row is None:
        shot = _shot(device, config, "notify_missing")
        raise UiError("互动消息 row not found on Messages tab", screenshot=shot, page=state.page)

    device.tap_bounds(notify_row.safe_tap_bounds)
    sleep_fn(0.9)
    nstate = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
    if nstate.page == "messages":
        shot = _shot(device, config, "notify_not_opened")
        raise UiError("Failed to open 互动消息 page from Messages tab", screenshot=shot, page=nstate.page)

    width, _ = nstate.screen_size
    recyclers = [
        n
        for n in iter_visible_nodes(nstate.fg_root)
        if ("RecyclerView" in n.class_name or "ListView" in n.class_name)
        and n.bounds.width >= 0.80 * width
        and any(
            not ch.bounds.is_empty and ch.visible_to_user and ch.bounds.width >= 0.80 * width and ch.bounds.height >= 40
            for ch in n.children
        )
    ]
    recycler = max(recyclers, key=lambda n: n.bounds.width * n.bounds.height) if recyclers else None

    items: list[dict[str, Any]] = []
    if recycler is not None:
        for row in recycler.children:
            if row.bounds.is_empty or not row.visible_to_user or row.bounds.width < 0.80 * width:
                continue
            texts: list[str] = []
            for ch in iter_visible_nodes(row):
                if ch is row or "ImageView" in ch.class_name:
                    continue
                val = ch.text.strip() or (ch.content_desc.strip() if "TextView" in ch.class_name else "")
                if val and val not in texts:
                    texts.append(val)
            if not texts:
                continue
            time_text = next((t for t in texts if is_timestamp_text(t)), "")
            non_time = [t for t in texts if t != time_text]
            actor = non_time[0] if non_time else ""
            summary = " ".join(non_time[1:]) if len(non_time) > 1 else actor
            items.append({"index": len(items), "actor": actor, "summary": summary, "time_text": time_text})
            if len(items) >= limit:
                break

    return {"notifications": items, "count": len(items)}


def dm_text(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    target: str,
    text: str,
    *,
    dry_run: bool = False,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Send a text DM with exact header check, draft clear, IME restore, and re-queried send bounds."""
    cleaned = target.strip()
    if not text or not text.strip():
        raise InvalidArgsError("DM text must not be empty")
    state = open_chat(device, config, profile, cleaned, sleep_fn=sleep_fn)
    state = _ensure_text_mode(device, config, profile, state, sleep_fn=sleep_fn)
    msg_et = _find_bottom_control(state.fg_root, "chat_room.text_input", state.screen_size, profile)
    if msg_et is None:
        shot = _shot(device, config, "dm_no_msg_et")
        raise UiError("Chat input EditText (msg_et) not found", screenshot=shot, page=state.page)

    if dry_run:
        return {"dry_run": True, "sent": False, "target": cleaned, "text": text, "verified_title": cleaned}

    device.tap_bounds(msg_et.bounds)
    sleep_fn(0.3)

    def _read_draft() -> str:
        cur_state = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
        et = _find_bottom_control(cur_state.fg_root, "chat_room.text_input", cur_state.screen_size, profile)
        if et is None:
            raise UiError("Chat input EditText disappeared during draft clear verification")
        if et.hint.strip() and et.text.strip() == et.hint.strip():
            return ""
        return et.text

    device.input_text_safe(text, read_back_fn=_read_draft, verify_empty=True)
    sleep_fn(0.4)

    post_type = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
    ok, actual = verify_chat_title(post_type.fg_root, cleaned, post_type.screen_size, profile)
    if post_type.page != "chat_room" or not ok:
        shot = _shot(device, config, "dm_title_before_send")
        raise TargetMismatchError(
            f"Chat title mismatch before send: expected {cleaned!r}, got {actual!r}",
            screenshot=shot,
            page=post_type.page,
        )
    send_btn = _find_bottom_control(post_type.fg_root, "chat_room.send_btn", post_type.screen_size, profile)
    if send_btn is None:
        shot = _shot(device, config, "dm_no_send_btn")
        raise UiError("Send button not found after typing text", screenshot=shot, page=post_type.page)

    device.tap_bounds(send_btn.bounds)
    sleep_fn(0.8)
    after = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
    bubbles = _assert_title_and_no_send_error(device, config, profile, after, cleaned)

    SentLog(config.paths.data_dir / "sent.jsonl").append(
        {"target": cleaned, "kind": "text", "content": text}
    )
    expected_text = text.strip()
    verified_readback = any(
        b["is_self"] and b["type"] == "text" and b["content"] == expected_text for b in bubbles[-3:]
    )
    return {
        "sent": True,
        "dry_run": False,
        "target": cleaned,
        "text": text,
        "verified_readback": verified_readback,
    }


def dm_voice(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    target: str,
    audio_path: str | Path | None = None,
    *,
    text: str | None = None,
    voice: str | None = None,
    transcript: str | None = None,
    dry_run: bool = False,
    runner: SubprocessRunner = subprocess.run,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Send a native voice bubble via hold-to-talk + `play_cmd` (from `--audio` or `tts_cmd` `--text`)."""
    cleaned = target.strip()
    if not cleaned:
        raise InvalidArgsError("target must not be empty")

    has_audio = audio_path is not None
    has_text = text is not None
    if has_audio == has_text:
        raise InvalidArgsError("Provide exactly one of audio_path (--audio) or text (--text)")
    if has_audio and not str(audio_path).strip():
        raise InvalidArgsError("audio_path (--audio) must not be empty")
    if not has_text and voice is not None and voice.strip():
        raise InvalidArgsError("--voice can only be used with --text")

    cleaned_text = text.strip() if text is not None else ""
    if has_text and not cleaned_text:
        raise InvalidArgsError("TTS text (--text) must not be empty")
    if has_text and not config.audio.tts_cmd:
        raise InvalidArgsError("audio.tts_cmd must be configured before using dm voice --text")
    tts_ext = normalize_audio_ext(config.audio.tts_ext, "audio.tts_ext") if has_text else ".wav"
    if not dry_run and not config.audio.play_cmd:
        raise InvalidArgsError("audio.play_cmd must be configured before sending voice messages")

    effective_transcript = (
        (transcript.strip() or None)
        if transcript is not None
        else (cleaned_text if has_text else None)
    )

    tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
    try:
        if has_text:
            tmp_ctx = tempfile.TemporaryDirectory(prefix="douyin-adb-tts-")
            resolved_audio: Path = synthesize_speech(
                cleaned_text,
                Path(tmp_ctx.name) / f"voice{tts_ext}",
                config.audio,
                voice=voice,
                runner=runner,
            )
        else:
            assert audio_path is not None
            resolved_audio = Path(audio_path).expanduser().resolve()

        duration = validate_voice_audio(resolved_audio, max_sec=config.audio.max_voice_sec, runner=runner)

        state = open_chat(device, config, profile, cleaned, sleep_fn=sleep_fn)
        state = _ensure_voice_mode(device, config, profile, state, sleep_fn=sleep_fn)
        voice_btn = _find_bottom_control(state.fg_root, "chat_room.voice_hold_btn", state.screen_size, profile)
        if voice_btn is None:
            shot = _shot(device, config, "dm_no_voice_btn")
            raise UiError("Voice hold button (microphone_btn_new) not found", screenshot=shot, page=state.page)

        ok, actual = verify_chat_title(state.fg_root, cleaned, state.screen_size, profile)
        if not ok:
            shot = _shot(device, config, "dm_voice_title_mismatch")
            raise TargetMismatchError(
                f"Chat title mismatch before voice hold: expected {cleaned!r}, got {actual!r}",
                screenshot=shot,
                page=state.page,
            )

        cx, cy = voice_btn.bounds.center
        hold_fn = (
            None
            if dry_run
            else (lambda: play_audio(resolved_audio, config.audio, duration_sec=duration, runner=runner))
        )
        device.hold_gesture(
            cx,
            cy,
            hold_fn=hold_fn,
            warmup_ms=config.audio.hold_warmup_ms,
            tail_ms=config.audio.hold_tail_ms,
            cancel_slide_up=dry_run,
            cancel_on_error=True,
        )

        if dry_run:
            return {
                "dry_run": True,
                "sent": False,
                "cancelled_by_slide_up": True,
                "target": cleaned,
                "duration_sec": round(duration, 2),
                "synthesized": has_text,
                "local_transcript": effective_transcript,
            }

        sleep_fn(0.8)
        after = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
        _assert_title_and_no_send_error(device, config, profile, after, cleaned)

        SentLog(config.paths.data_dir / "sent.jsonl").append(
            {
                "target": cleaned,
                "kind": "voice",
                "duration_sec": round(duration),
                "local_transcript": effective_transcript,
            }
        )
        return {
            "sent": True,
            "dry_run": False,
            "target": cleaned,
            "duration_sec": round(duration, 2),
            "synthesized": has_text,
            "local_transcript": effective_transcript,
        }
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def dm_listen(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    target: str,
    *,
    index: int = -1,
    out_path: str | Path | None = None,
    require_headset: bool = True,
    runner: SubprocessRunner = subprocess.run,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Play a voice bubble in target chat, record via `record_cmd`, stop chaining, and optionally run ASR."""
    cleaned = target.strip()
    if not cleaned:
        raise InvalidArgsError("target must not be empty")
    if not config.audio.record_cmd:
        raise InvalidArgsError("audio.record_cmd must be configured before using dm listen")

    dest: Path
    if out_path is not None:
        raw_out = str(out_path).strip()
        if not raw_out:
            raise InvalidArgsError("--out must be a non-empty file path")
        dest = Path(raw_out).expanduser().resolve()
        if dest.is_dir():
            raise InvalidArgsError(f"--out path is a directory, expected a file path: {dest}")
    else:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
        dest = (config.paths.data_dir / "recordings" / f"voice_{ts}.wav").resolve()

    audio_info = device.audio_route_info()
    if require_headset and not audio_info.get("wired_headset"):
        raise DeviceError(
            "wired_headset route not active in dumpsys audio "
            "(check 3.5mm CTIA TRRS attenuator cable, or pass --no-headset-check to override)"
        )
    if (require_headset or audio_info.get("wired_headset")) and audio_info.get("music_muted"):
        raise DeviceError("STREAM_MUSIC is muted; unmute media volume before dm listen")
    if audio_info.get("wired_headset") and audio_info.get("headset_music_volume") == 0:
        raise DeviceError("wired_headset media volume is 0; raise media volume before dm listen")

    state = open_chat(device, config, profile, cleaned, sleep_fn=sleep_fn)

    title = parse_chat_header(state.fg_root, state.screen_size, profile) or cleaned
    msgs = parse_chat_messages(state.fg_root, state.screen_size, profile, chat_title=title)
    voices = [m for m in msgs if m.type == "voice"]
    if not voices:
        shot = _shot(device, config, "dm_listen_no_voice")
        raise UiError(f"No voice bubbles found in chat {cleaned!r}", screenshot=shot, page="chat_room")
    try:
        chosen = voices[index]
    except IndexError as exc:
        raise InvalidArgsError(
            f"Voice bubble index {index} out of range (found {len(voices)} voice bubbles)"
        ) from exc

    duration = int(chosen.duration_sec) if chosen.duration_sec and chosen.duration_sec > 0 else 5

    device.tap_bounds(chosen.bounds)
    try:
        recorded = record_audio(dest, duration + 1.0, config.audio, runner=runner)
    finally:
        # Pause media playback to prevent Douyin from auto-playing the next unread voice bubble.
        try:
            device.shell(["input", "keyevent", "127"])
        except Exception as exc:
            logger.warning("dm_listen: failed to send MEDIA_PAUSE: %s", exc)

    transcript = transcribe_audio(recorded, config.audio, runner=runner)
    return {
        "target": title,
        "sender": chosen.sender,
        "is_self": chosen.is_self,
        "voice_count": len(voices),
        "duration_sec": duration,
        "audio_file": str(recorded),
        "bytes": recorded.stat().st_size,
        "transcript": transcript,
    }


def _find_grid_tiles(fg_root: UiNode, screen_size: tuple[int, int], *, min_y_ratio: float) -> list[UiNode]:
    """Locate the main multi-row sticker/photo grid RecyclerView (rejecting single-row tab strips)."""
    width, height = screen_size
    min_y = int(height * min_y_ratio)
    recyclers = [
        n
        for n in iter_visible_nodes(fg_root)
        if ("RecyclerView" in n.class_name or "GridView" in n.class_name)
        and n.bounds.y1 >= min_y - 30
        and n.bounds.width >= 0.80 * width
        and n.bounds.height >= 0.15 * height
    ]
    recyclers.sort(key=lambda n: n.bounds.width * n.bounds.height, reverse=True)
    for rec in recyclers:
        tiles = [
            ch
            for ch in rec.children
            if not ch.bounds.is_empty
            and ch.visible_to_user
            and ch.bounds.width < 0.60 * width
            and ch.bounds.height >= 60
        ]
        if tiles:
            tiles.sort(key=lambda n: (n.bounds.y1 // 40, n.bounds.x1))
            return tiles
    return []


def _tile_has_any_hint(tile: UiNode, hints: tuple[str, ...]) -> bool:
    for node in iter_visible_nodes(tile):
        for val in (node.text.strip(), node.content_desc.strip()):
            if any(hint in val for hint in hints):
                return True
    return False


def dm_sticker(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    target: str,
    *,
    index: int = 0,
    dry_run: bool = False,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Send a favorite sticker by index (automatically skipping the leading `+` manage/add tile)."""
    cleaned = target.strip()
    if index < 0:
        raise InvalidArgsError(f"sticker index must be >= 0, got {index}")
    state = open_chat(device, config, profile, cleaned, sleep_fn=sleep_fn)
    state = _ensure_text_mode(device, config, profile, state, sleep_fn=sleep_fn)

    emoji_btn = _find_bottom_control(state.fg_root, "chat_room.emoji_btn", state.screen_size, profile)
    if emoji_btn is None:
        shot = _shot(device, config, "dm_no_emoji_btn")
        raise UiError("Emoji button not found in chat room", screenshot=shot, page=state.page)

    device.tap_bounds(emoji_btn.bounds)
    sleep_fn(0.7)
    pstate = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)

    panel_min_y = (_input_bar_bottom(pstate.fg_root, pstate.screen_size, profile) or int(pstate.screen_size[1] * 0.40)) - 10
    fav_tab = _find_bottom_control(
        pstate.fg_root, "chat_room.sticker_fav_tab", pstate.screen_size, profile, min_y=panel_min_y
    )
    if fav_tab is None:
        shot = _shot(device, config, "dm_no_fav_tab")
        device.press_back()
        raise UiError("Favorite stickers tab (收藏) not found in emoji panel", screenshot=shot, page=pstate.page)

    device.tap_bounds(fav_tab.bounds)
    sleep_fn(0.6)
    pstate = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)

    ok, actual = verify_chat_title(pstate.fg_root, cleaned, pstate.screen_size, profile)
    if not ok:
        shot = _shot(device, config, "dm_sticker_title_mismatch")
        device.press_back()
        raise TargetMismatchError(
            f"Chat title mismatch before sending sticker: expected {cleaned!r}, got {actual!r}",
            screenshot=shot,
            page=pstate.page,
        )

    tiles = _find_grid_tiles(pstate.fg_root, pstate.screen_size, min_y_ratio=0.45)
    usable = [t for i, t in enumerate(tiles) if not (i == 0 and _tile_has_any_hint(t, _ADD_STICKER_HINTS))]
    if len(usable) == len(tiles) and tiles:
        # In Favorites, slot 0 is always the '+' add/manage tile even when unlabeled.
        usable = tiles[1:]
    if index >= len(usable):
        shot = _shot(device, config, "dm_sticker_oob")
        device.press_back()
        raise UiError(f"Sticker index {index} out of range (found {len(usable)} stickers)", screenshot=shot)

    chosen = usable[index]
    if dry_run:
        device.press_back()
        return {
            "dry_run": True,
            "sent": False,
            "target": cleaned,
            "index": index,
            "available_stickers": len(usable),
            "tile_bounds": chosen.bounds.to_list(),
        }

    device.tap_bounds(chosen.bounds)
    sleep_fn(0.8)
    after = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
    _assert_title_and_no_send_error(device, config, profile, after, cleaned)
    SentLog(config.paths.data_dir / "sent.jsonl").append(
        {"target": cleaned, "kind": "sticker", "index": index}
    )
    return {"sent": True, "dry_run": False, "target": cleaned, "index": index}


def _validate_image_file(local: Path) -> str:
    if not local.is_file() or local.stat().st_size == 0:
        raise InvalidArgsError(f"Image file not found or empty: {local}")
    ext = local.suffix.lower()
    if ext not in _SUPPORTED_IMAGE_EXTS:
        raise InvalidArgsError(
            f"Unsupported image extension {ext!r}; supported: {sorted(_SUPPORTED_IMAGE_EXTS)}"
        )
    header = local.read_bytes()[:12]
    is_valid = (
        header.startswith(b"\x89PNG\r\n\x1a\n")
        or header.startswith(b"\xff\xd8\xff")
        or header.startswith((b"GIF87a", b"GIF89a"))
        or (header.startswith(b"RIFF") and header[8:12] == b"WEBP")
    )
    if not is_valid:
        raise InvalidArgsError(f"File does not have a valid PNG/JPEG/GIF/WEBP header: {local}")
    return ext


def dm_image(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    target: str,
    image_path: str | Path,
    *,
    dry_run: bool = False,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Push image + touch mtime + MediaStore scan, pick first gallery photo, send, and clean up."""
    cleaned = target.strip()
    local = Path(image_path).expanduser().resolve()
    ext = _validate_image_file(local)

    state = open_chat(device, config, profile, cleaned, sleep_fn=sleep_fn)
    state = _ensure_text_mode(device, config, profile, state, sleep_fn=sleep_fn)

    remote_path = f"{_REMOTE_IMG_DIR}/dy_{uuid.uuid4().hex[:10]}{ext}"
    pushed = False
    try:
        pushed = True
        pushed_bytes = device.push_file(local, remote_path)
        indexed = device.scan_media_file(remote_path, timeout_s=6.0)
        if not indexed:
            raise DeviceError(
                f"MediaStore did not index {remote_path} within timeout; aborting to avoid sending a wrong photo"
            )

        bar_y2 = _input_bar_bottom(state.fg_root, state.screen_size, profile)
        panel_min_y = (bar_y2 - 10) if bar_y2 is not None else int(state.screen_size[1] * 0.45)
        gallery_btn = _find_bottom_control(
            state.fg_root, "chat_room.gallery_btn", state.screen_size, profile, min_y=panel_min_y
        )
        if gallery_btn is None:
            more_btn = _find_bottom_control(state.fg_root, "chat_room.more_panel_btn", state.screen_size, profile)
            if more_btn is None:
                shot = _shot(device, config, "dm_no_more_panel")
                raise UiError("More panel button (更多面板) not found in chat room", screenshot=shot)
            device.tap_bounds(more_btn.bounds)
            sleep_fn(0.7)
            mstate = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
            m_bar_y2 = _input_bar_bottom(mstate.fg_root, mstate.screen_size, profile)
            m_min_y = (m_bar_y2 - 10) if m_bar_y2 is not None else int(mstate.screen_size[1] * 0.45)
            gallery_btn = _find_bottom_control(
                mstate.fg_root, "chat_room.gallery_btn", mstate.screen_size, profile, min_y=m_min_y
            )
            if gallery_btn is None:
                shot = _shot(device, config, "dm_no_gallery_btn")
                raise UiError("Gallery button (相册) not found in more panel", screenshot=shot)

        device.tap_bounds(gallery_btn.bounds)
        sleep_fn(0.9)
        gstate = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)

        tiles = _find_grid_tiles(gstate.fg_root, gstate.screen_size, min_y_ratio=0.08)
        photo_tiles = [t for i, t in enumerate(tiles) if not (i == 0 and _tile_has_any_hint(t, _CAMERA_TILE_HINTS))]
        if not photo_tiles:
            shot = _shot(device, config, "dm_gallery_empty")
            raise UiError("No photo tiles found in gallery picker", screenshot=shot)

        first_tile = photo_tiles[0]
        if dry_run:
            device.press_back()
            sleep_fn(0.4)
            return {
                "dry_run": True,
                "sent": False,
                "target": cleaned,
                "image": str(local),
                "pushed_bytes": pushed_bytes,
                "media_indexed": indexed,
                "first_tile_bounds": first_tile.bounds.to_list(),
            }

        device.tap_bounds(first_tile.bounds)
        sleep_fn(0.7)
        sstate = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
        send_btn = _find_bottom_control(sstate.fg_root, "chat_room.gallery_send_btn", sstate.screen_size, profile)
        if send_btn is None:
            send_btn = _find_bottom_control(sstate.fg_root, "chat_room.send_btn", sstate.screen_size, profile)
        if send_btn is None:
            shot = _shot(device, config, "dm_gallery_no_send")
            raise UiError("Gallery send button not found after selecting photo", screenshot=shot)

        device.tap_bounds(send_btn.bounds)
        sleep_fn(1.2)
        after = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
        _assert_title_and_no_send_error(device, config, profile, after, cleaned)

        SentLog(config.paths.data_dir / "sent.jsonl").append(
            {"target": cleaned, "kind": "image", "file": str(local)}
        )
        return {
            "sent": True,
            "dry_run": False,
            "target": cleaned,
            "image": str(local),
            "pushed_bytes": pushed_bytes,
            "media_indexed": indexed,
        }
    finally:
        if pushed:
            device.remove_remote_file(remote_path)
