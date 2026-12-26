"""In-app search and self/other profile inspection (M3-3)."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from .pages import ensure_app_foreground, go_home, guard_screen, navigate_tab
from .parser import ScreenState, iter_visible_nodes
from .runtime import Config, InvalidArgsError, TargetMismatchError, UiError
from .selectors import Bounds, SelectorProfile, UiNode

_TAB_LABEL = {"all": "综合", "video": "视频", "user": "用户"}
_DOUYIN_ID_RE = re.compile(r"抖音号[:：]\s*([A-Za-z0-9._-]+)")
_STAT_COUNT_RE = re.compile(r"^\d+(?:\.\d+)?[万wWkK]?\+?$")


def _shot(device: Any, config: Config, prefix: str) -> str | None:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    out = config.paths.screenshot_dir / f"{prefix}_{ts}.png"
    try:
        device.screenshot(out_path=out)
        return str(out)
    except Exception:
        return None


def _in_viewport(bounds: Bounds, width: int, height: int) -> bool:
    return (
        not bounds.is_empty
        and 0 <= bounds.x1 < bounds.x2 <= width
        and 0 <= bounds.y1 < bounds.y2 <= height
    )


def _visible_x_overlap(bounds: Bounds, width: int) -> int:
    return max(0, min(bounds.x2, width) - max(bounds.x1, 0))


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


def parse_search_results(
    fg_root: UiNode,
    screen_size: tuple[int, int],
    *,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Extract visible viewport-clipped search result items (ignoring offscreen ViewPager tabs)."""
    width, height = screen_size
    min_y = int(height * 0.14)
    recyclers = [
        n
        for n in iter_visible_nodes(fg_root)
        if ("RecyclerView" in n.class_name or "ListView" in n.class_name)
        and _visible_x_overlap(n.bounds, width) >= int(0.80 * width)
        and n.bounds.y1 >= min_y - 20
        and n.bounds.y2 <= height + 20
        and n.bounds.height >= 0.25 * height
    ]
    if not recyclers:
        return []
    recycler = max(recyclers, key=lambda n: _visible_x_overlap(n.bounds, width) * n.bounds.height)

    results: list[dict[str, Any]] = []
    for card in recycler.children:
        if card.bounds.is_empty or not card.visible_to_user or card.bounds.height < 60:
            continue
        if not _in_viewport(card.bounds, width, height):
            continue
        texts: list[str] = []
        if card.content_desc.strip():
            texts.append(card.content_desc.strip())
        for ch in iter_visible_nodes(card):
            if ch is card or "ImageView" in ch.class_name or not _in_viewport(ch.bounds, width, height):
                continue
            val = ch.text.strip() or ch.content_desc.strip()
            if val and val not in texts:
                texts.append(val)
        if not texts:
            continue
        author = next((t for t in texts if t.startswith("@")), "")
        non_dur = [t for t in texts if not re.match(r"^\d{1,2}:\d{2}$", t)]
        title = non_dur[0] if non_dur else texts[0]
        meta = [t for t in texts if t != title and t != author]
        results.append(
            {
                "index": len(results),
                "title": title,
                "author": author,
                "meta": meta,
                "bounds": card.bounds.to_list(),
            }
        )
        if len(results) >= limit:
            break
    return results


def parse_profile_info(
    fg_root: UiNode,
    screen_size: tuple[int, int],
    *,
    limit: int = 10,
) -> dict[str, Any]:
    """Parse viewport-clipped profile header (name, Douyin ID, bio, stats) and active works tab."""
    width, height = screen_size
    visible = [n for n in iter_visible_nodes(fg_root) if _in_viewport(n.bounds, width, height)]
    text_nodes = [
        (n, n.text.strip() or n.content_desc.strip())
        for n in visible
        if "TextView" in n.class_name and (n.text.strip() or n.content_desc.strip())
    ]

    douyin_id = ""
    for _, val in text_nodes:
        m = _DOUYIN_ID_RE.search(val)
        if m:
            douyin_id = m.group(1)
            break

    # Anchor stats Y-row via 获赞 / 粉丝 so an other-user "关注" Follow button doesn't collide with 关注 count.
    anchor_ys = [n.bounds.center[1] for n, v in text_nodes if v in {"获赞", "粉丝"}]
    stat_y = sum(anchor_ys) // len(anchor_ys) if anchor_ys else None

    stats: dict[str, str] = {"likes": "", "following": "", "followers": ""}
    label_map = {"获赞": "likes", "关注": "following", "粉丝": "followers"}
    for lbl_node, lbl_text in text_nodes:
        if lbl_text not in label_map:
            continue
        key = label_map[lbl_text]
        if stats[key]:
            continue
        lx, ly = lbl_node.bounds.center
        if key == "following" and stat_y is not None and abs(ly - stat_y) > 80:
            continue
        best_val = ""
        best_dist = 10**9
        for cand_node, cand_text in text_nodes:
            if cand_node is lbl_node or not _STAT_COUNT_RE.match(cand_text):
                continue
            cx, cy = cand_node.bounds.center
            if abs(cy - ly) <= 80 and abs(cx - lx) <= 220:
                dist = abs(cx - lx) + abs(cy - ly)
                if dist < best_dist:
                    best_dist, best_val = dist, cand_text
        stats[key] = best_val

    skip_words = {
        "获赞", "关注", "粉丝", "编辑资料", "添加朋友", "私信",
        "回关", "已关注", "互相关注", "作品", "喜欢", "收藏", "推荐",
    }
    header_texts = [
        (n, v)
        for n, v in text_nodes
        if 0.08 * height <= n.bounds.center[1] <= 0.48 * height
        and v not in skip_words
        and not _DOUYIN_ID_RE.search(v)
        and not _STAT_COUNT_RE.match(v)
    ]
    header_texts.sort(key=lambda pair: (pair[0].bounds.y1, pair[0].bounds.x1))
    name = header_texts[0][1] if header_texts else ""
    bio = " ".join(v for _, v in header_texts[1:3]).strip()

    works: list[dict[str, Any]] = []
    recyclers = [
        n
        for n in iter_visible_nodes(fg_root)
        if ("RecyclerView" in n.class_name or "GridView" in n.class_name)
        and _visible_x_overlap(n.bounds, width) >= int(0.80 * width)
        and n.bounds.y1 >= int(0.35 * height)
    ]
    if recyclers:
        rec = max(recyclers, key=lambda n: _visible_x_overlap(n.bounds, width) * n.bounds.height)
        for tile in rec.children:
            if tile.bounds.is_empty or not tile.visible_to_user or tile.bounds.height < 80:
                continue
            if not _in_viewport(tile.bounds, width, height):
                continue
            desc = tile.content_desc.strip()
            if not desc:
                desc = " ".join(
                    ch.text.strip() or ch.content_desc.strip()
                    for ch in iter_visible_nodes(tile)
                    if ch is not tile and _in_viewport(ch.bounds, width, height)
                    and (ch.text.strip() or ch.content_desc.strip())
                ).strip()
            works.append({"index": len(works), "desc": desc, "bounds": tile.bounds.to_list()})
            if len(works) >= limit:
                break

    return {
        "name": name,
        "douyin_id": douyin_id,
        "bio": bio,
        "stats": stats,
        "works": works,
        "works_count": len(works),
    }


def _find_search_tab(state: ScreenState, tab_text: str) -> UiNode | None:
    width, height = state.screen_size
    return next(
        (
            n
            for n in iter_visible_nodes(state.fg_root)
            if _in_viewport(n.bounds, width, height)
            and (n.text.strip() == tab_text or n.content_desc.strip() == tab_text)
            and 0.08 * height <= n.bounds.center[1] <= 0.25 * height
        ),
        None,
    )


def search_douyin(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    query: str,
    *,
    tab: str = "all",
    limit: int = 10,
    open_index: int | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Run in-app Douyin search (`all` | `video` | `user`), optionally opening result at `open_index`."""
    cleaned = query.strip()
    if not cleaned:
        raise InvalidArgsError("Search query must not be empty")
    norm_tab = tab.strip().lower()
    if norm_tab not in _TAB_LABEL:
        raise InvalidArgsError(f"Unsupported search tab {tab!r}; choose all, video, or user")
    if limit <= 0:
        raise InvalidArgsError(f"limit must be > 0, got {limit}")
    if open_index is not None and open_index < 0:
        raise InvalidArgsError(f"open_index must be >= 0, got {open_index}")

    state = _ensure_ready(device, config, profile, sleep_fn=sleep_fn)
    if state.page != "search":
        if state.page != "feed":
            state = go_home(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
        s_btn = profile.find_first(state.fg_root, "feed.search_btn", state.screen_size)
        if s_btn is None and "home" in state.bottom_nav:
            # Handle being on the Friends tab (which also classifies as "feed" without global search btn).
            device.tap_bounds(state.bottom_nav["home"])
            sleep_fn(0.7)
            state = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
            s_btn = profile.find_first(state.fg_root, "feed.search_btn", state.screen_size)
        if s_btn is None:
            shot = _shot(device, config, "search_no_btn")
            raise UiError("Top-right search button not found on home feed", screenshot=shot, page=state.page)
        device.tap_bounds(s_btn.bounds)
        sleep_fn(0.8)
        state = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)

    edit = next((n for n in iter_visible_nodes(state.fg_root) if n.class_name.endswith("EditText")), None)
    if edit is None:
        shot = _shot(device, config, "search_no_edit")
        raise UiError("Search EditText not found on search page", screenshot=shot, page=state.page)
    device.tap_bounds(edit.bounds)
    sleep_fn(0.3)
    device.input_text_safe(cleaned, verify_empty=False)
    sleep_fn(0.4)

    # Re-query submit button AFTER typing, scoped strictly to top-right (x > 0.70W, y < 0.16H).
    post_input = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
    width, height = post_input.screen_size
    submit_btn = next(
        (
            n
            for n in iter_visible_nodes(post_input.fg_root)
            if _in_viewport(n.bounds, width, height)
            and (n.text.strip() == "搜索" or n.content_desc.strip() == "搜索")
            and n.bounds.center[0] > 0.70 * width
            and n.bounds.center[1] < 0.16 * height
        ),
        None,
    )
    if submit_btn is not None:
        device.tap_bounds(submit_btn.bounds)
    else:
        device.shell(["input", "keyevent", "66"])
    sleep_fn(1.1)
    rstate = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)

    if norm_tab != "all":
        tab_text = _TAB_LABEL[norm_tab]
        tab_node = _find_search_tab(rstate, tab_text)
        if tab_node is None:
            sleep_fn(0.8)
            rstate = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
            tab_node = _find_search_tab(rstate, tab_text)
        if tab_node is None:
            shot = _shot(device, config, f"search_tab_{norm_tab}")
            raise UiError(f"Search result tab '{tab_text}' not found", screenshot=shot, page=rstate.page)
        device.tap_bounds(tab_node.bounds)
        sleep_fn(1.4)
        rstate = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)

    results = parse_search_results(rstate.fg_root, rstate.screen_size, limit=limit)
    if not results:
        sleep_fn(1.2)
        rstate = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
        results = parse_search_results(rstate.fg_root, rstate.screen_size, limit=limit)

    opened_page: str | None = None
    if open_index is not None:
        if open_index >= len(results):
            shot = _shot(device, config, "search_open_oob")
            raise UiError(f"open_index {open_index} out of range (found {len(results)})", screenshot=shot)
        device.tap_bounds(Bounds(*results[open_index]["bounds"]))
        sleep_fn(1.0)
        opened_page = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn).page

    return {
        "query": cleaned,
        "tab": norm_tab,
        "results": results,
        "count": len(results),
        "opened_page": opened_page,
    }


def view_profile(
    device: Any,
    config: Config,
    profile: SelectorProfile,
    target: str = "self",
    *,
    limit: int = 10,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Inspect own profile (`self`) or another user's profile via search -> user tab."""
    cleaned = target.strip() or "self"
    if limit <= 0:
        raise InvalidArgsError(f"limit must be > 0, got {limit}")

    if cleaned.lower() == "self":
        state = _ensure_ready(device, config, profile, sleep_fn=sleep_fn)
        # Only own profile has bottom_nav present; another user's profile does not.
        if state.page != "profile" or not state.bottom_nav:
            state = navigate_tab(device, profile, "me", screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
        if state.page != "profile":
            shot = _shot(device, config, "profile_self_not_open")
            raise UiError(f"Expected self profile page, got page={state.page}", screenshot=shot, page=state.page)
        return parse_profile_info(state.fg_root, state.screen_size, limit=limit)

    sres = search_douyin(device, config, profile, cleaned, tab="user", limit=10, sleep_fn=sleep_fn)
    results = sres["results"]
    if not results:
        raise TargetMismatchError(f"No user search results found for {cleaned!r}")
    match = next(
        (
            r
            for r in results
            if r["title"] == cleaned
            or cleaned in r["title"]
            or any(cleaned in m for m in r.get("meta", []))
        ),
        None,
    )
    if match is None:
        raise TargetMismatchError(f"User {cleaned!r} not found among search results")

    b = Bounds(*match["bounds"])
    w = max(b.x2, 1080)
    safe_x1 = max(b.x1, int(w * 0.25))
    safe_x2 = min(b.x2, int(w * 0.68))
    tap_b = Bounds(safe_x1, b.y1, safe_x2, b.y2) if safe_x2 > safe_x1 else b
    device.tap_bounds(tap_b)
    sleep_fn(1.0)
    pstate = guard_screen(device, profile, screenshot_dir=config.paths.screenshot_dir, sleep_fn=sleep_fn)
    if pstate.page != "profile":
        shot = _shot(device, config, "profile_target_not_open")
        raise UiError(
            f"Expected profile page after opening {cleaned!r}, got page={pstate.page}",
            screenshot=shot,
            page=pstate.page,
        )
    return parse_profile_info(pstate.fg_root, pstate.screen_size, limit=limit)
