"""Optional thin MCP server wrapper (`pip install -e '.[mcp]'`).

Serializes per-device calls with an in-process `asyncio.Lock` AND acquires the cross-process
`DeviceLock` inside `asyncio.to_thread()`, ensuring the asyncio event loop is never blocked.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import time
import warnings
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, TextIO

from .device import AndroidDevice, resolve_serial
from .dm import dm_image, dm_list, dm_listen, dm_read, dm_sticker, dm_text, dm_voice, notify_list
from .doctor import run_doctor
from .explore import search_douyin, view_profile
from .feed import comments_post, comments_read, engage, feed_capture, feed_info, feed_next, feed_tab
from .runtime import EXIT_INVALID_ARGS, Config, DeviceLock, DouyinAdbError, load_config
from .selectors import SelectorProfile, load_profile

logger = logging.getLogger(__name__)

PageSpec = str | Callable[[dict[str, Any]], str | None] | None


def _configure_stderr_isolation(err_stream: TextIO) -> None:
    """Pin warnings and package/library loggers to stderr so MCP stdio JSON-RPC stays pure."""

    def _stderr_showwarning(
        message: Warning | str,
        category: type[Warning],
        filename: str,
        lineno: int,
        file: TextIO | None = None,
        line: str | None = None,
    ) -> None:
        err_stream.write(warnings.formatwarning(message, category, filename, lineno, line))
        err_stream.flush()

    warnings.showwarning = _stderr_showwarning
    logging.basicConfig(stream=err_stream, level=logging.INFO, force=True)
    err_handler = logging.StreamHandler(err_stream)
    err_handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    for log_name in ("douyin_adb", "uiautomator2", "adbutils"):
        lg = logging.getLogger(log_name)
        lg.handlers = [err_handler]
        lg.propagate = False


class AsyncToolRunner:
    """Non-blocking executor that bridges async MCP tools to synchronous douyin-adb primitives."""

    def __init__(
        self,
        *,
        config: Config | None = None,
        runtime_dir: Path | None = None,
        serial_resolver: Callable[[str | None], str] = resolve_serial,
        device_factory: Callable[[str], Any] = AndroidDevice.connect,
    ) -> None:
        self.config = config if config is not None else load_config()
        self.runtime_dir = runtime_dir
        self.serial_resolver = serial_resolver
        self.device_factory = device_factory
        self._locks: dict[str, asyncio.Lock] = {}

    def _get_async_lock(self, serial: str) -> asyncio.Lock:
        lock = self._locks.get(serial)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[serial] = lock
        return lock

    async def call(
        self,
        cmd_name: str,
        fn: Callable[[Any, Config, SelectorProfile], dict[str, Any]],
        *,
        page: PageSpec = None,
        auto_sleep: bool = True,
    ) -> dict[str, Any]:
        """Run a douyin-adb function off the event loop under both asyncio.Lock and flock."""
        t0 = time.monotonic()
        serial: str | None = None
        static_page = page if isinstance(page, str) else None
        try:
            serial = await asyncio.to_thread(self.serial_resolver, self.config.device.serial)
            async_lock = self._get_async_lock(serial)
            async with async_lock:
                data = await asyncio.to_thread(
                    self._run_locked,
                    serial,
                    cmd_name,
                    fn,
                    auto_sleep,
                )
            resolved_page = page(data) if callable(page) and isinstance(data, dict) else static_page
            code = "DRY_RUN" if isinstance(data, dict) and data.get("dry_run") else "OK"
            return {
                "ok": True,
                "code": code,
                "data": data,
                "error": None,
                "meta": {
                    "device": serial,
                    "page": resolved_page,
                    "ms": round((time.monotonic() - t0) * 1000),
                    "screenshot": None,
                },
            }
        except DouyinAdbError as exc:
            return {
                "ok": False,
                "code": exc.code,
                "data": None,
                "error": exc.message,
                "meta": {
                    "device": serial,
                    "page": exc.page or static_page,
                    "ms": round((time.monotonic() - t0) * 1000),
                    "screenshot": exc.screenshot,
                },
            }
        except Exception as exc:
            logger.exception("Unhandled error in MCP tool %s", cmd_name)
            return {
                "ok": False,
                "code": "UI_ERROR",
                "data": None,
                "error": f"{type(exc).__name__}: {exc}",
                "meta": {
                    "device": serial,
                    "page": static_page,
                    "ms": round((time.monotonic() - t0) * 1000),
                    "screenshot": None,
                },
            }

    def _run_locked(
        self,
        serial: str,
        cmd_name: str,
        fn: Callable[[Any, Config, SelectorProfile], dict[str, Any]],
        auto_sleep: bool,
    ) -> dict[str, Any]:
        profile = load_profile(self.config.app.selector_profile)
        with DeviceLock(
            serial,
            timeout=self.config.device.lock_timeout,
            cmd=f"mcp:{cmd_name}",
            runtime_dir=self.runtime_dir,
        ):
            device = self.device_factory(serial)
            try:
                return fn(device, self.config, profile)
            finally:
                if auto_sleep and self.config.device.auto_sleep:
                    try:
                        device.sleep_screen()
                    except Exception as exc:
                        logger.warning("mcp: failed to sleep screen after %s: %s", cmd_name, exc)


def create_mcp_server(
    config_path: str | Path | None = None,
    *,
    serial: str | None = None,
    lock_timeout: float | None = None,
    no_sleep: bool = False,
) -> Any:
    """Create a FastMCP server exposing douyin-adb tools (requires optional `[mcp]` extra)."""
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:
        raise RuntimeError(
            "The optional `mcp` package is not installed or incompatible; install with `pip install -e '.[mcp]'`"
        ) from exc

    cfg = load_config(
        config_path=config_path,
        serial=serial,
        lock_timeout=lock_timeout,
        no_sleep=no_sleep,
    )
    runner = AsyncToolRunner(config=cfg)
    mcp = FastMCP("douyin-adb")

    @mcp.tool()
    async def doctor(test_ime: bool = True) -> dict[str, Any]:
        return await runner.call(
            "doctor",
            lambda d, c, p: run_doctor(d, c, p, test_ime=test_ime),
            page=lambda res: res.get("ui", {}).get("page") if isinstance(res.get("ui"), dict) else None,
            auto_sleep=False,
        )

    @mcp.tool()
    async def list_dms(limit: int = 20) -> dict[str, Any]:
        return await runner.call("dm list", lambda d, c, p: dm_list(d, c, p, limit=limit), page="messages")

    @mcp.tool()
    async def read_dm(target: str, limit: int = 20) -> dict[str, Any]:
        return await runner.call("dm read", lambda d, c, p: dm_read(d, c, p, target, limit=limit), page="chat_room")

    @mcp.tool()
    async def send_dm_text(target: str, text: str, dry_run: bool = False) -> dict[str, Any]:
        return await runner.call(
            "dm text", lambda d, c, p: dm_text(d, c, p, target, text, dry_run=dry_run), page="chat_room"
        )

    @mcp.tool()
    async def send_dm_voice(
        target: str,
        audio: str | None = None,
        text: str | None = None,
        voice: str | None = None,
        transcript: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Send a voice DM from either a local `audio` file or `text` synthesized via `audio.tts_cmd` (mutually exclusive; optional `voice` preset for `text`)."""
        return await runner.call(
            "dm voice",
            lambda d, c, p: dm_voice(
                d, c, p, target, audio, text=text, voice=voice, transcript=transcript, dry_run=dry_run
            ),
            page="chat_room",
        )

    @mcp.tool()
    async def listen_dm_voice(
        target: str,
        index: int = -1,
        out_path: str | None = None,
        require_headset: bool = True,
    ) -> dict[str, Any]:
        return await runner.call(
            "dm listen",
            lambda d, c, p: dm_listen(
                d, c, p, target, index=index, out_path=out_path, require_headset=require_headset
            ),
            page="chat_room",
        )

    @mcp.tool()
    async def send_dm_sticker(target: str, index: int = 0, dry_run: bool = False) -> dict[str, Any]:
        return await runner.call(
            "dm sticker", lambda d, c, p: dm_sticker(d, c, p, target, index=index, dry_run=dry_run), page="chat_room"
        )

    @mcp.tool()
    async def send_dm_image(target: str, file: str, dry_run: bool = False) -> dict[str, Any]:
        return await runner.call(
            "dm image", lambda d, c, p: dm_image(d, c, p, target, file, dry_run=dry_run), page="chat_room"
        )

    @mcp.tool()
    async def list_notifications(limit: int = 20) -> dict[str, Any]:
        return await runner.call("notify list", lambda d, c, p: notify_list(d, c, p, limit=limit), page="notifications")

    @mcp.tool()
    async def switch_feed_tab(tab: str) -> dict[str, Any]:
        return await runner.call(
            "feed tab",
            lambda d, c, p: feed_tab(d, c, p, tab),
            page=lambda res: str(res.get("page") or "feed"),
        )

    @mcp.tool()
    async def get_feed_info() -> dict[str, Any]:
        return await runner.call("feed info", lambda d, c, p: feed_info(d, c, p), page="feed")

    @mcp.tool()
    async def next_feed_video(skip_live: bool = True, skip_ad: bool = True) -> dict[str, Any]:
        return await runner.call(
            "feed next", lambda d, c, p: feed_next(d, c, p, skip_live=skip_live, skip_ad=skip_ad), page="feed"
        )

    @mcp.tool()
    async def capture_feed(
        frames: int = 4,
        interval_s: float = 1.0,
        audio_sec: float = 0.0,
        out_path: str | None = None,
    ) -> dict[str, Any]:
        return await runner.call(
            "feed capture",
            lambda d, c, p: feed_capture(
                d, c, p, frames=frames, interval_s=interval_s, audio_sec=audio_sec, out_path=out_path
            ),
            page="feed",
        )

    @mcp.tool()
    async def read_comments(limit: int = 15) -> dict[str, Any]:
        return await runner.call(
            "comments read", lambda d, c, p: comments_read(d, c, p, limit=limit), page="comments_drawer"
        )

    @mcp.tool()
    async def post_comment(text: str, reply_index: int | None = None, dry_run: bool = False) -> dict[str, Any]:
        return await runner.call(
            "comments post",
            lambda d, c, p: comments_post(d, c, p, text, reply_index=reply_index, dry_run=dry_run),
            page="comments_drawer",
        )

    @mcp.tool()
    async def engage_video(
        like: bool = False,
        favorite: bool = False,
        follow: bool = False,
        share_to: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        return await runner.call(
            "engage",
            lambda d, c, p: engage(
                d, c, p, like=like, favorite=favorite, follow=follow, share_to=share_to, dry_run=dry_run
            ),
            page="feed",
        )

    @mcp.tool()
    async def search(
        query: str, tab: str = "all", limit: int = 10, open_index: int | None = None
    ) -> dict[str, Any]:
        return await runner.call(
            "search",
            lambda d, c, p: search_douyin(d, c, p, query, tab=tab, limit=limit, open_index=open_index),
            page=lambda res: str(res.get("opened_page") or "search"),
        )

    @mcp.tool()
    async def get_profile(target: str = "self", limit: int = 10) -> dict[str, Any]:
        return await runner.call("profile", lambda d, c, p: view_profile(d, c, p, target, limit=limit), page="profile")

    return mcp


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="douyin-adb-mcp",
        description="Run the optional douyin-adb stdio MCP server.",
    )
    parser.add_argument("--config", default=None, help="Path to config.yaml")
    parser.add_argument("-s", "--serial", default=None, help="Target ADB device serial")
    parser.add_argument("--lock-timeout", type=float, default=None, help="Device lock wait timeout in seconds")
    parser.add_argument("--no-sleep", action="store_true", help="Disable auto-sleep after tool calls")
    return parser


def main(argv: Sequence[str] | None = None, *, stderr: TextIO | None = None) -> int:
    err_stream = sys.stderr if stderr is None else stderr
    _configure_stderr_isolation(err_stream)
    parser = _build_arg_parser()
    try:
        ns = parser.parse_args(list(argv) if argv is not None else None)
        server = create_mcp_server(
            config_path=ns.config,
            serial=ns.serial,
            lock_timeout=ns.lock_timeout,
            no_sleep=bool(ns.no_sleep),
        )
    except DouyinAdbError as exc:
        err_stream.write(f"douyin-adb-mcp: {exc.message}\n")
        err_stream.flush()
        return exc.exit_code
    except RuntimeError as exc:
        err_stream.write(f"douyin-adb-mcp: {exc}\n")
        err_stream.flush()
        return EXIT_INVALID_ARGS
    server.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
