"""Feed browsing, multimodal capture, comments read/post, and idempotent engagement (M3)."""

from __future__ import annotations

import io
import logging
import math
import random
import re
import subprocess
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .audio import SubprocessRunner, record_audio, transcribe_audio
from .pages import ensure_app_foreground, go_home, guard_screen, navigate_tab
from .parser import ScreenState, analyze_screen, is_timestamp_text, iter_visible_nodes
from .runtime import (
    Config,
    InvalidArgsError,
    RiskDetectedError,
    SentLog,
    TargetMismatchError,
    UiError,
)
from .selectors import Bounds, SelectorProfile, UiNode

logger = logging.getLogger(__name__)

_COUNT_RE = re.compile(r"(\d+(?:\.\d+)?[万wWkK]?)")
_NOTE_RATIO_RE = re.compile(r"^\d+/\d+$")
_COMMENT_TIME_RE = re.compile(
    r"^(?:\d+\s*(?:分钟|小时|天|周|月|年)前|刚刚|昨天|前天|\d{1,2}-\d{1,2})(?:\s*[·•]\s*.*)?$"
)
_REPLY_HINT_RE = re.compile(r"^回复.+[:：]$")
_SHARE_SEND_RE = re.compile(r"^发送(?:\(\d+\))?$")
_COMMENT_PLACEHOLDERS = frozenset(
    {"", "善语结善缘，恶言伤人心", "有爱评论，说点好听的~", "发条评论", "留下你的精彩评论", "期待你的评论"}
)
_COMMENT_INPUT_HINTS = ("善语结善缘", "发条评论", "有爱评论", "留下你的精彩评论", "期待你的评论")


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


def _in_viewport(bounds: Bounds, width: int, height: int) -> bool:
    return (
        not bounds.is_empty
        and 0 <= bounds.x1 < bounds.x2 <= width
        and 0 <= bounds.y1 < bounds.y2 <= height
    )


def _require_feed(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    state: ScreenState,
    *,
    sleep_fn: Callable[[float], None],
) -> ScreenState:
    if state.page != "feed":
        state = go_home(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
    if state.page != "feed":
        shot = _shot(device, config, "feed_not_active")
        raise UiError(f"Expected feed page, got page={state.page}", screenshot=shot, page=state.page)
    return state


def _extract_action_count(btn: UiNode | None) -> str:
    if btn is None:
        return ""
    for ch in iter_visible_nodes(btn):
        if ch is not btn and ch.text.strip():
            m = _COUNT_RE.search(ch.text.strip())
            if m:
                return m.group(1)
    m_desc = _COUNT_RE.search(btn.content_desc)
    return m_desc.group(1) if m_desc else ""


def _is_action_active(btn: UiNode | None, active_tokens: tuple[str, ...], inactive_tokens: tuple[str, ...]) -> bool:
    if btn is None:
        return False
    desc = btn.content_desc
    if any(tok in desc for tok in inactive_tokens):
        return False
    if any(tok in desc for tok in active_tokens):
        return True
    return bool(btn.selected or btn.checked)


def _find_favorite_btn(
    visible: list[UiNode],
    screen_size: tuple[int, int],
    profile: SelectorProfile,
    comment_btn: UiNode | None,
    share_btn: UiNode | None,
) -> UiNode | None:
    fav_btn = profile.find_first(visible, "feed.favorite_btn", screen_size)
    if fav_btn is not None or comment_btn is None or share_btn is None:
        return fav_btn
    width, _ = screen_size
    cy2, sy1 = comment_btn.bounds.y2, share_btn.bounds.y1
    for node in visible:
        if (
            node is not comment_btn
            and node is not share_btn
            and node.bounds.x1 >= int(0.80 * width)
            and node.bounds.x2 <= width
            and node.bounds.y1 >= cy2 - 20
            and node.bounds.y2 <= sy1 + 20
            and node.bounds.height >= 60
        ):
            return node
    return None


def parse_feed_info(
    fg_root: UiNode,
    screen_size: tuple[int, int],
    profile: SelectorProfile,
) -> dict[str, Any]:
    """Parse current video metadata strictly clipped to the visible viewport (0 <= y1 < y2 <= H)."""
    width, height = screen_size
    visible = [n for n in iter_visible_nodes(fg_root) if _in_viewport(n.bounds, width, height)]

    like_btn = profile.find_first(visible, "feed.like_btn", screen_size)
    comment_btn = profile.find_first(visible, "feed.comment_btn", screen_size)
    share_btn = profile.find_first(visible, "feed.share_btn", screen_size)
    fav_btn = _find_favorite_btn(visible, screen_size, profile, comment_btn, share_btn)
    follow_btn = profile.find_first(visible, "feed.follow_btn", screen_size)

    # Prefer known un-obfuscated Douyin feed metadata IDs (`title` / `desc`) in lower-left viewport.
    title_node = next(
        (
            n
            for n in visible
            if n.resource_id == "com.ss.android.ugc.aweme:id/title"
            and n.text.strip()
            and n.bounds.center[1] >= 0.50 * height
        ),
        None,
    )
    desc_node = next(
        (
            n
            for n in visible
            if n.resource_id == "com.ss.android.ugc.aweme:id/desc"
            and n.text.strip()
            and n.bounds.center[1] >= 0.50 * height
        ),
        None,
    )

    author = ""
    caption = ""
    if title_node is not None:
        author = title_node.text.strip()
    if desc_node is not None:
        caption = desc_node.text.strip()

    if not author or not caption:
        meta_texts: list[tuple[UiNode, str]] = []
        for node in visible:
            if "TextView" not in node.class_name:
                continue
            txt = node.text.strip()
            if not txt:
                continue
            cx, cy = node.bounds.center
            if cx < 0.80 * width and 0.55 * height <= cy <= 0.93 * height and node.bounds.x1 < 0.25 * width:
                meta_texts.append((node, txt))
        meta_texts.sort(key=lambda pair: (pair[0].bounds.y1, pair[0].bounds.x1))

        at_idx = next((i for i, (_, txt) in enumerate(meta_texts) if txt.startswith("@")), None)
        if not author:
            if at_idx is not None:
                author_node, author = meta_texts[at_idx]
            elif meta_texts:
                author_node, author = meta_texts[0]
            else:
                author_node = None
        else:
            author_node = title_node

        if not caption and author_node is not None:
            # Only collect description lines strictly at/below author (skip anchor pills above author).
            cap_lines = [
                txt
                for node, txt in meta_texts
                if node is not author_node and node.bounds.y1 >= author_node.bounds.y2 - 12
            ]
            caption = " ".join(cap_lines).strip()

    live_kws = [str(k) for k in (profile.get("feed.live_keywords") or []) if k]
    ad_kws = [str(k) for k in (profile.get("feed.ad_keywords") or []) if k]
    all_viewport_text = " ".join(f"{n.text} {n.content_desc}" for n in visible)
    is_live = any(kw in all_viewport_text for kw in live_kws)
    # Match ad/note badges on short standalone labels so normal captions mentioning "广告"/"图文" aren't skipped.
    short_labels = [
        val
        for n in visible
        for val in (n.text.strip(), n.content_desc.strip())
        if val and len(val) <= 10
    ]
    is_ad = any(kw in lbl for kw in ad_kws for lbl in short_labels)
    is_note = any(lbl == "图文" or _NOTE_RATIO_RE.match(lbl) for lbl in short_labels)

    has_action_rail = like_btn is not None or share_btn is not None
    return {
        "author": author,
        "caption": caption,
        "likes": _extract_action_count(like_btn),
        "comments": _extract_action_count(comment_btn),
        "favorites": _extract_action_count(fav_btn),
        "shares": _extract_action_count(share_btn),
        "liked": _is_action_active(like_btn, ("已点赞", "已喜欢", "已选中"), ("未点赞", "未喜欢", "未选中")),
        "favorited": _is_action_active(fav_btn, ("已收藏", "已选中"), ("未收藏", "未选中")),
        "followed": has_action_rail and (follow_btn is None),
        "is_live": is_live,
        "is_ad": is_ad,
        "is_note": is_note,
    }


def parse_comments_list(
    fg_root: UiNode,
    screen_size: tuple[int, int],
    *,
    limit: int = 15,
) -> list[dict[str, Any]]:
    """Parse visible comment rows inside the foreground comments drawer."""
    width, _ = screen_size
    recyclers = [
        n
        for n in iter_visible_nodes(fg_root)
        if ("RecyclerView" in n.class_name or "ListView" in n.class_name)
        and n.bounds.width >= 0.80 * width
        and any(not ch.bounds.is_empty and ch.bounds.width >= 0.75 * width for ch in n.children)
    ]
    if not recyclers:
        return []
    recycler = max(recyclers, key=lambda n: n.bounds.width * n.bounds.height)

    out: list[dict[str, Any]] = []
    for row in recycler.children:
        if row.bounds.is_empty or not row.visible_to_user or row.bounds.width < 0.75 * width:
            continue
        texts: list[tuple[UiNode, str]] = []
        for ch in iter_visible_nodes(row):
            if ch is row or "ImageView" in ch.class_name:
                continue
            val = ch.text.strip() or (ch.content_desc.strip() if "TextView" in ch.class_name else "")
            if val:
                texts.append((ch, val))
        if not texts:
            continue

        likes = ""
        time_text = ""
        body_items: list[tuple[UiNode, str]] = []
        for n, val in texts:
            if n.bounds.x1 >= 0.80 * width and re.match(r"^\d+(?:\.\d+)?[万wW]?$", val):
                likes = val
                continue
            if is_timestamp_text(val) or _COMMENT_TIME_RE.match(val):
                if not time_text:
                    time_text = val
                continue
            if val in {"回复", "展开更多回复", "赞", "暂时没有更多了", "暂无评论", "作者回复过"} or re.match(
                r"^展开\d+条回复$", val
            ):
                continue
            body_items.append((n, val))

        if not body_items:
            continue
        body_items.sort(key=lambda pair: (pair[0].bounds.y1, pair[0].bounds.x1))
        author = body_items[0][1]
        text = " ".join(v for _, v in body_items[1:]) if len(body_items) > 1 else body_items[0][1]
        tap_node = body_items[1][0] if len(body_items) > 1 else body_items[0][0]
        out.append(
            {
                "index": len(out),
                "author": author,
                "text": text,
                "likes": likes,
                "time_text": time_text,
                "bounds": tap_node.bounds.to_list(),
            }
        )
        if len(out) >= limit:
            break
    return out


def _find_top_feed_tab(state: ScreenState, label: str) -> UiNode | None:
    width, height = state.screen_size
    return next(
        (
            n
            for n in iter_visible_nodes(state.fg_root)
            if _in_viewport(n.bounds, width, height)
            and (n.text.strip() == label or n.content_desc.strip() == label)
            and n.bounds.center[1] < 0.14 * height
        ),
        None,
    )


def feed_tab(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    tab: str,
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Switch feed tab (`recommend` | `follow` | `friends`)."""
    norm = tab.strip().lower()
    if norm not in {"recommend", "follow", "friends"}:
        raise InvalidArgsError(f"Unsupported feed tab {tab!r}; choose recommend, follow, or friends")
    _ensure_ready(device, config, profile, sleep_fn=sleep_fn)

    if norm == "friends":
        state = navigate_tab(device, profile, "friends", screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
        return {"tab": "friends", "page": state.page, "video": parse_feed_info(state.fg_root, state.screen_size, profile)}

    state = go_home(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
    label = "推荐" if norm == "recommend" else "关注"
    tab_node = _find_top_feed_tab(state, label)
    if tab_node is None and "home" in state.bottom_nav:
        # Handle being on the Friends tab (which also classifies as "feed" with bottom_nav).
        device.tap_bounds(state.bottom_nav["home"])
        sleep_fn(0.7)
        state = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
        tab_node = _find_top_feed_tab(state, label)
    if tab_node is None:
        shot = _shot(device, config, f"feed_tab_{norm}")
        raise UiError(f"Top feed tab '{label}' not found", screenshot=shot, page=state.page)

    device.tap_bounds(tab_node.bounds)
    sleep_fn(0.8)
    after = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
    return {"tab": norm, "page": after.page, "video": parse_feed_info(after.fg_root, after.screen_size, profile)}


def feed_info(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Read metadata of the currently displayed feed video."""
    state = _ensure_ready(device, config, profile, sleep_fn=sleep_fn)
    state = _require_feed(device, config, profile, state, sleep_fn=sleep_fn)
    return parse_feed_info(state.fg_root, state.screen_size, profile)


def feed_next(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    *,
    skip_live: bool = True,
    skip_ad: bool = True,
    max_skips: int = 5,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Swipe to the next feed video in the safe center band, optionally skipping live rooms and ads."""
    state = _ensure_ready(device, config, profile, sleep_fn=sleep_fn)
    state = _require_feed(device, config, profile, state, sleep_fn=sleep_fn)

    width, height = state.screen_size
    skipped = 0
    for attempt in range(max(0, max_skips) + 1):
        sx = random.randint(int(width * 0.38), int(width * 0.62))
        ex = max(int(width * 0.35), min(int(width * 0.65), sx + random.randint(-30, 30)))
        device.swipe_human(sx, int(height * 0.78), ex, int(height * 0.22), duration_s=random.uniform(0.28, 0.42))
        sleep_fn(0.9)
        state = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
        info = parse_feed_info(state.fg_root, state.screen_size, profile)
        if (skip_live and info["is_live"]) or (skip_ad and info["is_ad"]):
            if attempt < max_skips:
                skipped += 1
                continue
        return {"video": info, "skipped": skipped}
    return {"video": parse_feed_info(state.fg_root, state.screen_size, profile), "skipped": skipped}


def _has_pillow() -> bool:
    try:
        import PIL.Image  # noqa: F401

        return True
    except ModuleNotFoundError:
        return False


def _composite_grid_jpeg(png_frames: list[bytes], dest: Path, *, max_bytes: int = 150_000) -> bool:
    """Composite captured frames into a `<150KB` JPEG grid (preserving aspect ratio, closing handles)."""
    try:
        from PIL import Image
    except ModuleNotFoundError:
        dest.write_bytes(png_frames[0])
        return False

    imgs: list[Any] = []
    try:
        for raw in png_frames:
            with Image.open(io.BytesIO(raw)) as src:
                imgs.append(src.convert("RGB"))
        cols = 2 if len(imgs) > 1 else 1
        rows = math.ceil(len(imgs) / cols)
        src_w, src_h = imgs[0].size
        aspect = (src_h / src_w) if src_w > 0 else (16 / 9)

        best_bytes: bytes | None = None
        for tile_w in (360, 280, 220, 180):
            tile_h = max(64, round(tile_w * aspect))
            with Image.new("RGB", (cols * tile_w, rows * tile_h), (0, 0, 0)) as grid:
                for idx, im in enumerate(imgs):
                    r, c = divmod(idx, cols)
                    with im.resize((tile_w, tile_h)) as resized:
                        grid.paste(resized, (c * tile_w, r * tile_h))
                for quality in (76, 60, 46, 36):
                    buf = io.BytesIO()
                    grid.save(buf, format="JPEG", quality=quality, optimize=True)
                    data = buf.getvalue()
                    best_bytes = data
                    if len(data) <= max_bytes:
                        dest.write_bytes(data)
                        return True
        if best_bytes is not None:
            dest.write_bytes(best_bytes)
        return True
    finally:
        for im in imgs:
            try:
                im.close()
            except Exception:
                pass


def feed_capture(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    *,
    frames: int = 4,
    interval_s: float = 1.0,
    audio_sec: float = 0.0,
    out_path: str | Path | None = None,
    runner: SubprocessRunner = subprocess.run,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Capture N keyframes as a compact multimodal grid image and optionally record + ASR audio."""
    if not 1 <= frames <= 6:
        raise InvalidArgsError(f"frames must be between 1 and 6, got {frames}")
    if not math.isfinite(interval_s) or interval_s < 0:
        raise InvalidArgsError(f"interval_s must be a finite number >= 0, got {interval_s}")
    if not math.isfinite(audio_sec) or audio_sec < 0:
        raise InvalidArgsError(f"audio_sec must be a finite number >= 0, got {audio_sec}")
    if audio_sec > 0 and not config.audio.record_cmd:
        raise InvalidArgsError("audio.record_cmd must be configured when --audio-sec > 0")

    _ensure_ready(device, config, profile, sleep_fn=sleep_fn)
    raw_frames: list[bytes] = []
    for idx in range(frames):
        raw_frames.append(device.screenshot())
        if idx + 1 < frames and interval_s > 0:
            sleep_fn(interval_s)

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    default_ext = ".jpg" if _has_pillow() else ".png"
    dest = (
        Path(out_path).expanduser().resolve()
        if out_path
        else (config.paths.screenshot_dir / f"feed_grid_{ts}{default_ext}").resolve()
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    composited = _composite_grid_jpeg(raw_frames, dest)

    audio_file: str | None = None
    transcript: str | None = None
    if audio_sec > 0:
        wav_dest = config.paths.screenshot_dir / f"feed_audio_{ts}.wav"
        recorded = record_audio(wav_dest, audio_sec, config.audio, runner=runner)
        audio_file = str(recorded)
        transcript = transcribe_audio(recorded, config.audio, runner=runner)

    return {
        "out": str(dest),
        "bytes": dest.stat().st_size,
        "format": "jpeg" if composited else "png",
        "frames": len(raw_frames),
        "grid_composited": composited,
        "audio_file": audio_file,
        "transcript": transcript,
    }


def _close_comments_drawer_safely(device: Any, profile: SelectorProfile, sleep_fn: Callable[[float], None]) -> None:
    for _ in range(2):
        try:
            device.press_back()
            sleep_fn(0.35)
            cur = analyze_screen(device.dump_xml(), profile)
            if cur.page != "comments_drawer":
                return
        except Exception as exc:
            logger.warning("Failed while closing comments drawer: %s", exc)
            return


def _open_comments_drawer(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    *,
    sleep_fn: Callable[[float], None],
) -> tuple[ScreenState, bool]:
    state = _ensure_ready(device, config, profile, sleep_fn=sleep_fn)
    if state.page == "comments_drawer":
        return state, False
    width, height = state.screen_size
    visible = [n for n in iter_visible_nodes(state.fg_root) if _in_viewport(n.bounds, width, height)]
    btn = profile.find_first(visible, "feed.comment_btn", state.screen_size)
    if btn is None:
        shot = _shot(device, config, "comments_no_btn")
        raise UiError("Comment icon not found on current feed screen", screenshot=shot, page=state.page)
    device.tap_bounds(btn.bounds)
    sleep_fn(0.9)
    cstate = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
    if cstate.page != "comments_drawer":
        shot = _shot(device, config, "comments_not_open")
        raise UiError(f"Expected comments_drawer after tapping comment icon, got {cstate.page}", screenshot=shot)
    return cstate, True


def comments_read(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    *,
    limit: int = 15,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Open current video's comment drawer, read visible comments, and auto-close drawer."""
    if limit <= 0:
        raise InvalidArgsError(f"limit must be > 0, got {limit}")
    cstate, opened = _open_comments_drawer(device, config, profile, sleep_fn=sleep_fn)
    risk_halted = False
    try:
        items = parse_comments_list(cstate.fg_root, cstate.screen_size, limit=limit)
        return {"comments": items, "count": len(items)}
    except RiskDetectedError:
        risk_halted = True
        raise
    finally:
        if opened and not risk_halted:
            _close_comments_drawer_safely(device, profile, sleep_fn)


def _find_comment_input(fg_root: UiNode, screen_size: tuple[int, int], typed_text: str = "") -> UiNode | None:
    _, height = screen_size
    visible = list(iter_visible_nodes(fg_root))
    edits = [n for n in visible if n.class_name.endswith("EditText") and n.bounds.center[1] >= 0.30 * height]
    if edits:
        return max(edits, key=lambda n: n.bounds.y1)
    bottom_hits = [
        n
        for n in visible
        if n.bounds.center[1] >= 0.50 * height
        and (
            any(h in n.text or h in n.content_desc for h in _COMMENT_INPUT_HINTS)
            or (typed_text and typed_text in n.text)
        )
    ]
    return max(bottom_hits, key=lambda n: n.bounds.y1) if bottom_hits else None


def comments_post(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    text: str,
    *,
    reply_index: int | None = None,
    dry_run: bool = False,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Post a top-level comment or reply to comment at `reply_index` using safe IME recovery."""
    if not text or not text.strip():
        raise InvalidArgsError("Comment text must not be empty")
    if reply_index is not None and reply_index < 0:
        raise InvalidArgsError(f"reply_index must be >= 0, got {reply_index}")

    cstate, opened = _open_comments_drawer(device, config, profile, sleep_fn=sleep_fn)
    risk_halted = False
    try:
        if reply_index is not None:
            items = parse_comments_list(cstate.fg_root, cstate.screen_size, limit=reply_index + 1)
            if reply_index >= len(items):
                shot = _shot(device, config, "comments_reply_oob")
                raise UiError(f"reply_index {reply_index} out of range (found {len(items)})", screenshot=shot)
            b = Bounds(*items[reply_index]["bounds"])
            if not dry_run:
                device.tap_bounds(b)
                sleep_fn(0.6)
                cstate = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)

        edit = _find_comment_input(cstate.fg_root, cstate.screen_size)
        if edit is None:
            shot = _shot(device, config, "comments_no_input")
            raise UiError("Comment input field not found in comments drawer", screenshot=shot)

        if dry_run:
            return {"dry_run": True, "posted": False, "text": text, "reply_index": reply_index}

        device.tap_bounds(edit.bounds)
        sleep_fn(0.5)

        def _read_comment_draft() -> str:
            st = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
            et = _find_comment_input(st.fg_root, st.screen_size)
            if et is None:
                return ""
            val = et.text.strip()
            if (et.hint.strip() and val == et.hint.strip()) or _REPLY_HINT_RE.match(val):
                return ""
            return val

        device.input_text_safe(
            text,
            read_back_fn=_read_comment_draft,
            verify_empty=True,
            placeholders=_COMMENT_PLACEHOLDERS,
        )
        sleep_fn(0.5)

        post_state = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
        send_hits = profile.find_all(iter_visible_nodes(post_state.fg_root), "chat_room.send_btn", post_state.screen_size)
        send_btn = max(send_hits, key=lambda n: n.bounds.y1) if send_hits else None
        if send_btn is None:
            refocus = _find_comment_input(post_state.fg_root, post_state.screen_size, typed_text=text.strip())
            if refocus is not None:
                device.tap_bounds(refocus.bounds)
                sleep_fn(0.6)
                post_state = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
                send_hits = profile.find_all(
                    iter_visible_nodes(post_state.fg_root), "chat_room.send_btn", post_state.screen_size
                )
                send_btn = max(send_hits, key=lambda n: n.bounds.y1) if send_hits else None
        if send_btn is None:
            shot = _shot(device, config, "comments_no_send")
            raise UiError("Comment send button (发送) not found after typing", screenshot=shot)

        device.tap_bounds(send_btn.bounds)
        sleep_fn(0.8)
        guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
        SentLog(config.paths.data_dir / "sent.jsonl").append(
            {"target": "feed_comment", "kind": "comment", "content": text, "reply_index": reply_index}
        )
        return {"posted": True, "dry_run": False, "text": text, "reply_index": reply_index}
    except RiskDetectedError:
        risk_halted = True
        raise
    finally:
        if opened and not risk_halted:
            _close_comments_drawer_safely(device, profile, sleep_fn)


def engage(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    *,
    like: bool = False,
    favorite: bool = False,
    follow: bool = False,
    share_to: str | None = None,
    dry_run: bool = False,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Perform idempotent video engagement (validates args up front, never double-toggles)."""
    share_target: str | None = None
    if share_to is not None:
        share_target = share_to.strip()
        if not share_target:
            raise InvalidArgsError("--share target must not be empty")
    if not any((like, favorite, follow, share_target)):
        raise InvalidArgsError("Specify at least one engagement flag: --like, --favorite, --follow, or --share")

    state = _ensure_ready(device, config, profile, sleep_fn=sleep_fn)
    state = _require_feed(device, config, profile, state, sleep_fn=sleep_fn)

    width, height = state.screen_size
    visible = [n for n in iter_visible_nodes(state.fg_root) if _in_viewport(n.bounds, width, height)]
    info = parse_feed_info(state.fg_root, state.screen_size, profile)
    actions: dict[str, str] = {}

    if like:
        if info["liked"]:
            actions["like"] = "already_liked"
        else:
            btn = profile.find_first(visible, "feed.like_btn", state.screen_size)
            if btn is None:
                raise UiError("Like button not found on feed screen", screenshot=_shot(device, config, "engage_like"))
            if dry_run:
                actions["like"] = "would_like"
            else:
                device.tap_bounds(btn.bounds)
                sleep_fn(0.4)
                actions["like"] = "liked"

    if favorite:
        if info["favorited"]:
            actions["favorite"] = "already_favorited"
        else:
            c_btn = profile.find_first(visible, "feed.comment_btn", state.screen_size)
            s_btn = profile.find_first(visible, "feed.share_btn", state.screen_size)
            btn = _find_favorite_btn(visible, state.screen_size, profile, c_btn, s_btn)
            if btn is None:
                raise UiError("Favorite button not found on feed screen", screenshot=_shot(device, config, "engage_fav"))
            if dry_run:
                actions["favorite"] = "would_favorite"
            else:
                device.tap_bounds(btn.bounds)
                sleep_fn(0.4)
                actions["favorite"] = "favorited"

    if follow:
        if info["followed"]:
            actions["follow"] = "already_followed"
        else:
            btn = profile.find_first(visible, "feed.follow_btn", state.screen_size)
            if btn is None:
                actions["follow"] = "already_followed"
            elif dry_run:
                actions["follow"] = "would_follow"
            else:
                device.tap_bounds(btn.bounds)
                sleep_fn(0.4)
                actions["follow"] = "followed"

    if share_target is not None:
        s_btn = profile.find_first(visible, "feed.share_btn", state.screen_size)
        if s_btn is None:
            raise UiError("Share button not found on feed screen", screenshot=_shot(device, config, "engage_share"))
        device.tap_bounds(s_btn.bounds)
        sleep_fn(0.8)
        sh_state = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
        sheet_min_y = int(sh_state.screen_size[1] * 0.35)
        risk_halted = False
        sheet_closed = False
        try:
            target_re = re.compile(rf"^{re.escape(share_target)}(?:[\(（]\d+[\)）])?$")
            hit = next(
                (
                    n
                    for n in iter_visible_nodes(sh_state.fg_root)
                    if n.bounds.y1 >= sheet_min_y
                    and (target_re.match(n.text.strip()) or target_re.match(n.content_desc.strip()))
                ),
                None,
            )
            if hit is None:
                shot = _shot(device, config, "engage_share_target")
                raise TargetMismatchError(
                    f"Share recipient {share_target!r} not visible in share sheet", screenshot=shot
                )
            if dry_run:
                actions["share"] = f"would_share:{share_target}"
            else:
                device.tap_bounds(hit.bounds)
                sleep_fn(0.6)
                conf_state = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
                send_hits = [
                    n
                    for n in iter_visible_nodes(conf_state.fg_root)
                    if n.bounds.y1 >= sheet_min_y
                    and (_SHARE_SEND_RE.match(n.text.strip()) or _SHARE_SEND_RE.match(n.content_desc.strip()))
                ]
                send_btn = max(send_hits, key=lambda n: n.bounds.y1) if send_hits else None
                if send_btn is not None:
                    device.tap_bounds(send_btn.bounds)
                    sleep_fn(0.6)
                    sheet_closed = True
                else:
                    # Verify tap itself sent and dismissed the share sheet (no longer showing "分享给").
                    still_open = any(
                        n.text.strip() == "分享给" or n.content_desc.strip() == "分享给"
                        for n in iter_visible_nodes(conf_state.fg_root)
                    )
                    if still_open:
                        shot = _shot(device, config, "engage_share_no_confirm")
                        raise UiError(
                            f"Share confirm button (发送) not found for {share_target!r}",
                            screenshot=shot,
                        )
                    sheet_closed = True
                actions["share"] = f"shared:{share_target}"
                SentLog(config.paths.data_dir / "sent.jsonl").append(
                    {"target": share_target, "kind": "share", "author": info["author"]}
                )
        except RiskDetectedError:
            risk_halted = True
            raise
        finally:
            if not sheet_closed and not risk_halted:
                try:
                    device.press_back()
                except Exception:
                    pass

    return {"dry_run": dry_run, "actions": actions, "video": info}
