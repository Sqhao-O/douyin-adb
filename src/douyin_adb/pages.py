"""Page recognition guardrails (benign modal dismissal, risk halt) and safe navigation."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .parser import ScreenState, analyze_screen
from .runtime import InvalidArgsError, RiskDetectedError, UiError
from .selectors import SelectorProfile

logger = logging.getLogger(__name__)

_TAB_TARGET_PAGE = {
    "home": "feed",
    "messages": "messages",
    "me": "profile",
}


def _save_diagnostic_screenshot(device: Any, screenshot_dir: Path | None, prefix: str) -> str | None:
    if screenshot_dir is None:
        return None
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    out = screenshot_dir / f"{prefix}_{ts}.png"
    try:
        device.screenshot(out_path=out)
        return str(out)
    except Exception as exc:
        logger.warning("Failed to capture diagnostic screenshot: %s", exc)
        return None


def guard_screen(
    device: Any,
    profile: SelectorProfile,
    *,
    max_dismiss: int = 3,
    screenshot_dir: Path | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> ScreenState:
    """Inspect current screen: halt immediately on risk signals, auto-dismiss benign modals."""
    for attempt in range(max_dismiss + 1):
        xml = device.dump_xml()
        state = analyze_screen(xml, profile)
        if state.risk_signals:
            shot = _save_diagnostic_screenshot(device, screenshot_dir, "risk")
            raise RiskDetectedError(
                f"Risk signal detected ({', '.join(state.risk_signals)}); manual intervention required",
                screenshot=shot,
                signals=state.risk_signals,
                page="risk_gate",
            )
        if state.page == "benign_modal" and state.dismiss_node is not None:
            if attempt >= max_dismiss:
                shot = _save_diagnostic_screenshot(device, screenshot_dir, "modal_stuck")
                raise UiError(
                    f"Benign modal '{state.benign_modal}' persisted after {max_dismiss} dismissal attempts",
                    screenshot=shot,
                    page=state.page,
                )
            logger.info("Auto-dismissing benign modal '%s'", state.benign_modal)
            device.tap_bounds(state.dismiss_node.bounds)
            sleep_fn(0.5)
            continue
        return state
    raise UiError("Exceeded max benign modal dismissal attempts")


def ensure_app_foreground(
    device: Any,
    profile: SelectorProfile,
    *,
    wait_s: float = 1.5,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> bool:
    """Ensure Douyin is the foreground package; return True if launched."""
    cur = device.current_app()
    if cur.get("package") == profile.package:
        return False
    device.launch_app(profile.package)
    if wait_s > 0:
        sleep_fn(wait_s)
    return True


def navigate_tab(
    device: Any,
    profile: SelectorProfile,
    tab: str,
    *,
    max_back: int = 4,
    screenshot_dir: Path | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> ScreenState:
    """Safely navigate to a bottom-nav tab (`home`, `friends`, `messages`, `me`)."""
    slot_map = profile.get("bottom_nav.slot_index", {})
    if tab not in slot_map or tab == "shoot":
        raise InvalidArgsError(f"Unsupported navigation tab: {tab!r}")

    state = guard_screen(device, profile, screenshot_dir=screenshot_dir, sleep_fn=sleep_fn)
    target_page = _TAB_TARGET_PAGE.get(tab)
    if target_page and state.page == target_page and state.bottom_nav:
        return state

    for _ in range(max_back):
        if tab in state.bottom_nav:
            break
        prev_page = state.page
        device.press_back()
        sleep_fn(0.5)
        state = guard_screen(device, profile, screenshot_dir=screenshot_dir, sleep_fn=sleep_fn)
        if state.page == prev_page and tab not in state.bottom_nav:
            back_btn = profile.find_first(state.fg_root, "chat_room.back_btn", state.screen_size)
            if back_btn is not None:
                device.tap_bounds(back_btn.bounds)
                sleep_fn(0.5)
                state = guard_screen(device, profile, screenshot_dir=screenshot_dir, sleep_fn=sleep_fn)
        if target_page and state.page == target_page and state.bottom_nav:
            return state

    if tab not in state.bottom_nav:
        shot = _save_diagnostic_screenshot(device, screenshot_dir, f"nav_{tab}")
        raise UiError(
            f"Bottom navigation bar not found after {max_back} back presses (page={state.page})",
            screenshot=shot,
        )

    device.tap_bounds(state.bottom_nav[tab])
    sleep_fn(0.6)
    return guard_screen(device, profile, screenshot_dir=screenshot_dir, sleep_fn=sleep_fn)


def go_home(
    device: Any,
    profile: SelectorProfile,
    *,
    screenshot_dir: Path | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> ScreenState:
    return navigate_tab(device, profile, "home", screenshot_dir=screenshot_dir, sleep_fn=sleep_fn)


def go_messages(
    device: Any,
    profile: SelectorProfile,
    *,
    screenshot_dir: Path | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> ScreenState:
    return navigate_tab(device, profile, "messages", screenshot_dir=screenshot_dir, sleep_fn=sleep_fn)


def go_back(
    device: Any,
    profile: SelectorProfile,
    *,
    screenshot_dir: Path | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> ScreenState:
    device.press_back()
    sleep_fn(0.4)
    return guard_screen(device, profile, screenshot_dir=screenshot_dir, sleep_fn=sleep_fn)
