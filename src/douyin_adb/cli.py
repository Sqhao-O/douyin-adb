"""Unified JSON CLI entrypoint for douyin-adb (pure JSON on stdout, logs/warnings on stderr)."""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
import warnings
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TextIO

from . import __version__
from .device import AndroidDevice, resolve_serial
from .dm import dm_image, dm_list, dm_listen, dm_read, dm_sticker, dm_text, dm_voice, notify_list
from .doctor import run_doctor
from .explore import search_douyin, view_profile
from .feed import comments_post, comments_read, engage, feed_capture, feed_info, feed_next, feed_tab
from .parser import analyze_screen, sanitize_xml
from .runtime import (
    EXIT_ERROR,
    EXIT_OK,
    Config,
    DeviceLock,
    DouyinAdbError,
    InvalidArgsError,
    load_config,
)
from .selectors import load_profile


class _JsonArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that raises InvalidArgsError instead of printing raw usage and exiting."""

    def error(self, message: str) -> Any:
        raise InvalidArgsError(message)


def _add_global_flags(parser: argparse.ArgumentParser, *, is_subparser: bool) -> None:
    default_val = argparse.SUPPRESS if is_subparser else None
    bool_default = argparse.SUPPRESS if is_subparser else False
    parser.add_argument("--config", dest="config", default=default_val, help="Path to config.yaml")
    parser.add_argument("-s", "--serial", dest="serial", default=default_val, help="ADB device serial")
    parser.add_argument(
        "--lock-timeout",
        dest="lock_timeout",
        type=float,
        default=default_val,
        help="Device lock wait timeout in seconds (0 = fail fast with exit 75)",
    )
    parser.add_argument(
        "--no-sleep",
        dest="no_sleep",
        action="store_true",
        default=bool_default,
        help="Do not auto-sleep screen after command completion",
    )
    parser.add_argument(
        "--pretty",
        dest="pretty",
        action="store_true",
        default=bool_default,
        help="Pretty-print JSON output on stdout",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = _JsonArgumentParser(
        prog="douyin-adb",
        description="Lightweight Android ADB automation CLI for Douyin (JSON stdout contract).",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    _add_global_flags(parser, is_subparser=False)

    sub = parser.add_subparsers(dest="command", required=True)

    # doctor
    p_doc = sub.add_parser("doctor", help="Run device, app, anchor, IME, audio, and battery checks")
    _add_global_flags(p_doc, is_subparser=True)
    p_doc.add_argument(
        "--no-ime-test",
        action="store_true",
        help="Skip AdbKeyboard switch/restore test",
    )

    # ui
    p_ui = sub.add_parser("ui", help="UI hierarchy dump and screenshot utilities")
    _add_global_flags(p_ui, is_subparser=True)
    ui_sub = p_ui.add_subparsers(dest="ui_command", required=True)

    p_dump = ui_sub.add_parser("dump", help="Dump UI XML hierarchy (optionally allowlist-sanitized)")
    _add_global_flags(p_dump, is_subparser=True)
    p_dump.add_argument("--sanitize", action="store_true", help="Strip non-Douyin windows and redact PII")
    p_dump.add_argument("--out", help="Write XML to path instead of embedding in JSON data.xml")

    p_shot = ui_sub.add_parser("screenshot", help="Capture and validate a PNG screenshot")
    _add_global_flags(p_shot, is_subparser=True)
    p_shot.add_argument("--out", help="Destination PNG file path")

    # dm
    p_dm = sub.add_parser("dm", help="Direct messages: list, read, text, voice, listen, sticker, image")
    _add_global_flags(p_dm, is_subparser=True)
    dm_sub = p_dm.add_subparsers(dest="dm_command", required=True)

    p_dm_list = dm_sub.add_parser("list", help="List conversations on Messages tab")
    _add_global_flags(p_dm_list, is_subparser=True)
    p_dm_list.add_argument("--limit", type=int, default=20, help="Max conversations to return")

    p_dm_read = dm_sub.add_parser("read", help="Read recent messages from an exact conversation")
    _add_global_flags(p_dm_read, is_subparser=True)
    p_dm_read.add_argument("target", help="Exact friend or group chat name")
    p_dm_read.add_argument("--limit", type=int, default=20, help="Max messages to return")

    p_dm_text = dm_sub.add_parser("text", help="Send a text DM")
    _add_global_flags(p_dm_text, is_subparser=True)
    p_dm_text.add_argument("target", help="Exact friend or group chat name")
    p_dm_text.add_argument("text", help="Message text to send")
    p_dm_text.add_argument("--dry-run", action="store_true", help="Verify room/input without sending")

    p_dm_voice = dm_sub.add_parser("voice", help="Send a native voice bubble via play_cmd (from --audio or --text)")
    _add_global_flags(p_dm_voice, is_subparser=True)
    p_dm_voice.add_argument("target", help="Exact friend or group chat name")
    voice_src = p_dm_voice.add_mutually_exclusive_group(required=True)
    voice_src.add_argument("--audio", default=None, help="Local WAV/MP3 audio file (<58s)")
    voice_src.add_argument("--text", default=None, help="Synthesize speech via configured audio.tts_cmd")
    p_dm_voice.add_argument("--voice", default=None, help="Optional preset/voice passed as {voice} to tts_cmd")
    p_dm_voice.add_argument("--transcript", default=None, help="Optional transcript saved to sent.jsonl")
    p_dm_voice.add_argument("--dry-run", action="store_true", help="Hold mic and slide up to cancel")

    p_dm_listen = dm_sub.add_parser("listen", help="Record a voice bubble via record_cmd (+ optional ASR)")
    _add_global_flags(p_dm_listen, is_subparser=True)
    p_dm_listen.add_argument("target", help="Exact friend or group chat name")
    p_dm_listen.add_argument(
        "--index",
        type=int,
        default=-1,
        help="Index among visible voice bubbles (0-based or negative, default -1 latest)",
    )
    p_dm_listen.add_argument("--out", default=None, help="Output WAV file path")
    p_dm_listen.add_argument(
        "--no-headset-check",
        action="store_true",
        help="Allow recording even if dumpsys audio does not report wired_headset",
    )

    p_dm_sticker = dm_sub.add_parser("sticker", help="Send a favorite sticker")
    _add_global_flags(p_dm_sticker, is_subparser=True)
    p_dm_sticker.add_argument("target", help="Exact friend or group chat name")
    p_dm_sticker.add_argument("--index", type=int, default=0, help="Sticker index (after skipping '+' tile)")
    p_dm_sticker.add_argument("--dry-run", action="store_true", help="Locate sticker without sending")

    p_dm_image = dm_sub.add_parser("image", help="Send a local image via gallery picker")
    _add_global_flags(p_dm_image, is_subparser=True)
    p_dm_image.add_argument("target", help="Exact friend or group chat name")
    p_dm_image.add_argument("file", help="Local image file path")
    p_dm_image.add_argument("--dry-run", action="store_true", help="Push/scan and locate tile without sending")

    # notify
    p_notify = sub.add_parser("notify", help="Interaction notifications inside Messages tab")
    _add_global_flags(p_notify, is_subparser=True)
    notify_sub = p_notify.add_subparsers(dest="notify_command", required=True)
    p_notify_list = notify_sub.add_parser("list", help="List recent interaction notifications")
    _add_global_flags(p_notify_list, is_subparser=True)
    p_notify_list.add_argument("--limit", type=int, default=20, help="Max notifications to return")

    # feed
    p_feed = sub.add_parser("feed", help="Feed navigation, video metadata, and multimodal capture")
    _add_global_flags(p_feed, is_subparser=True)
    feed_sub = p_feed.add_subparsers(dest="feed_command", required=True)

    p_ftab = feed_sub.add_parser("tab", help="Switch feed tab (recommend|follow|friends)")
    _add_global_flags(p_ftab, is_subparser=True)
    p_ftab.add_argument("tab", choices=("recommend", "follow", "friends"), help="Target feed tab")

    p_finfo = feed_sub.add_parser("info", help="Read current visible video metadata")
    _add_global_flags(p_finfo, is_subparser=True)

    p_fnext = feed_sub.add_parser("next", help="Swipe to next feed video")
    _add_global_flags(p_fnext, is_subparser=True)
    p_fnext.add_argument("--no-skip-live", action="store_true", help="Do not auto-skip live streams")
    p_fnext.add_argument("--no-skip-ad", action="store_true", help="Do not auto-skip ads")

    p_fcap = feed_sub.add_parser("capture", help="Capture keyframe grid (and optional audio/ASR)")
    _add_global_flags(p_fcap, is_subparser=True)
    p_fcap.add_argument("--frames", type=int, default=4, help="Number of frames (1-6)")
    p_fcap.add_argument("--interval", type=float, default=1.0, help="Seconds between frames")
    p_fcap.add_argument("--audio-sec", type=float, default=0.0, help="Optional audio recording seconds")
    p_fcap.add_argument("--out", default=None, help="Output image path")

    # comments
    p_comm = sub.add_parser("comments", help="Read or post comments on current video")
    _add_global_flags(p_comm, is_subparser=True)
    comm_sub = p_comm.add_subparsers(dest="comments_command", required=True)

    p_cread = comm_sub.add_parser("read", help="Read comments drawer and auto-close")
    _add_global_flags(p_cread, is_subparser=True)
    p_cread.add_argument("--limit", type=int, default=15, help="Max comments to return")

    p_cpost = comm_sub.add_parser("post", help="Post a comment or reply")
    _add_global_flags(p_cpost, is_subparser=True)
    p_cpost.add_argument("text", help="Comment text")
    p_cpost.add_argument("--reply", type=int, default=None, help="Optional comment index to reply to")
    p_cpost.add_argument("--dry-run", action="store_true", help="Locate input without posting")

    # engage
    p_eng = sub.add_parser("engage", help="Idempotent like/favorite/follow/share on current video")
    _add_global_flags(p_eng, is_subparser=True)
    p_eng.add_argument("--like", action="store_true", help="Like current video if not already liked")
    p_eng.add_argument("--favorite", action="store_true", help="Favorite current video if not already favorited")
    p_eng.add_argument("--follow", action="store_true", help="Follow creator if not already followed")
    p_eng.add_argument("--share", default=None, help="Share current video to an exact friend/group name")
    p_eng.add_argument("--dry-run", action="store_true", help="Inspect current state without clicking")

    # search
    p_search = sub.add_parser("search", help="In-app Douyin search")
    _add_global_flags(p_search, is_subparser=True)
    p_search.add_argument("query", help="Search query text")
    p_search.add_argument("--tab", choices=("all", "video", "user"), default="all", help="Result tab")
    p_search.add_argument("--limit", type=int, default=10, help="Max results")
    p_search.add_argument("--open", dest="open_index", type=int, default=None, help="Open result at index")

    # profile
    p_prof = sub.add_parser("profile", help="Inspect own or another user's profile")
    _add_global_flags(p_prof, is_subparser=True)
    p_prof.add_argument("target", nargs="?", default="self", help="'self' or target username")
    p_prof.add_argument("--limit", type=int, default=10, help="Max recent works to list")

    # device
    p_dev = sub.add_parser("device", help="Device screen and status controls")
    _add_global_flags(p_dev, is_subparser=True)
    dev_sub = p_dev.add_subparsers(dest="device_command", required=True)

    for name, help_text in (
        ("status", "Show screen lock, app, battery, and audio route status"),
        ("wake", "Wake and verify unlocked screen (does not auto-sleep)"),
        ("sleep", "Turn off device screen"),
    ):
        p_d = dev_sub.add_parser(name, help=help_text)
        _add_global_flags(p_d, is_subparser=True)

    return parser


def _write_envelope(
    stream: TextIO,
    *,
    ok: bool,
    code: str,
    data: Any,
    error: str | None,
    device: str | None,
    page: str | None,
    ms: int,
    screenshot: str | None,
    pretty: bool,
) -> None:
    envelope = {
        "ok": ok,
        "code": code,
        "data": data,
        "error": error,
        "meta": {
            "device": device,
            "page": page,
            "ms": ms,
            "screenshot": screenshot,
        },
    }
    text = json.dumps(envelope, ensure_ascii=False, indent=2 if pretty else None)
    stream.write(text + "\n")
    stream.flush()


def _cmd_label(ns: argparse.Namespace) -> str:
    parts = [str(ns.command)]
    for attr in ("ui_command", "device_command", "dm_command", "notify_command", "feed_command", "comments_command"):
        if getattr(ns, attr, None):
            parts.append(str(getattr(ns, attr)))
    return " ".join(parts)


def _should_auto_sleep_cmd(ns: argparse.Namespace) -> bool:
    return ns.command in {"dm", "notify", "feed", "comments", "engage", "search", "profile"}


def _dispatch(
    ns: argparse.Namespace,
    config: Config,
    device: Any,
) -> tuple[dict[str, Any], str | None]:
    profile = load_profile(config.app.selector_profile)

    if ns.command == "doctor":
        report = run_doctor(device, config, profile, test_ime=not ns.no_ime_test)
        page = report.get("ui", {}).get("page")
        return report, page

    if ns.command == "ui":
        if ns.ui_command == "dump":
            raw_xml = device.dump_xml()
            state = analyze_screen(raw_xml, profile)
            xml_text = sanitize_xml(raw_xml, profile) if ns.sanitize else raw_xml
            encoded = xml_text.encode("utf-8")
            if ns.out:
                out_path = Path(ns.out).expanduser().resolve()
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(xml_text, encoding="utf-8")
                return (
                    {
                        "out": str(out_path),
                        "sanitized": bool(ns.sanitize),
                        "bytes": len(encoded),
                        "page": state.page,
                    },
                    state.page,
                )
            return (
                {
                    "xml": xml_text,
                    "sanitized": bool(ns.sanitize),
                    "bytes": len(encoded),
                    "page": state.page,
                },
                state.page,
            )

        if ns.ui_command == "screenshot":
            if ns.out:
                out_path = Path(ns.out).expanduser().resolve()
            else:
                ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
                out_path = (config.paths.screenshot_dir / f"screenshot_{ts}.png").resolve()
            png_bytes = device.screenshot(out_path=out_path)
            return ({"out": str(out_path), "bytes": len(png_bytes)}, None)

    if ns.command == "dm":
        if ns.dm_command == "list":
            return dm_list(device, config, profile, limit=ns.limit), "messages"
        if ns.dm_command == "read":
            return dm_read(device, config, profile, ns.target, limit=ns.limit), "chat_room"
        if ns.dm_command == "text":
            return dm_text(device, config, profile, ns.target, ns.text, dry_run=ns.dry_run), "chat_room"
        if ns.dm_command == "voice":
            return (
                dm_voice(
                    device,
                    config,
                    profile,
                    ns.target,
                    ns.audio,
                    text=ns.text,
                    voice=ns.voice,
                    transcript=ns.transcript,
                    dry_run=ns.dry_run,
                ),
                "chat_room",
            )
        if ns.dm_command == "listen":
            return (
                dm_listen(
                    device,
                    config,
                    profile,
                    ns.target,
                    index=ns.index,
                    out_path=ns.out,
                    require_headset=not ns.no_headset_check,
                ),
                "chat_room",
            )
        if ns.dm_command == "sticker":
            return dm_sticker(device, config, profile, ns.target, index=ns.index, dry_run=ns.dry_run), "chat_room"
        if ns.dm_command == "image":
            return dm_image(device, config, profile, ns.target, ns.file, dry_run=ns.dry_run), "chat_room"

    if ns.command == "notify" and ns.notify_command == "list":
        return notify_list(device, config, profile, limit=ns.limit), "notifications"

    if ns.command == "feed":
        if ns.feed_command == "tab":
            res = feed_tab(device, config, profile, ns.tab)
            return res, res.get("page", "feed")
        if ns.feed_command == "info":
            return feed_info(device, config, profile), "feed"
        if ns.feed_command == "next":
            return (
                feed_next(
                    device,
                    config,
                    profile,
                    skip_live=not ns.no_skip_live,
                    skip_ad=not ns.no_skip_ad,
                ),
                "feed",
            )
        if ns.feed_command == "capture":
            return (
                feed_capture(
                    device,
                    config,
                    profile,
                    frames=ns.frames,
                    interval_s=ns.interval,
                    audio_sec=ns.audio_sec,
                    out_path=ns.out,
                ),
                "feed",
            )

    if ns.command == "comments":
        if ns.comments_command == "read":
            return comments_read(device, config, profile, limit=ns.limit), "comments_drawer"
        if ns.comments_command == "post":
            return (
                comments_post(device, config, profile, ns.text, reply_index=ns.reply, dry_run=ns.dry_run),
                "comments_drawer",
            )

    if ns.command == "engage":
        return (
            engage(
                device,
                config,
                profile,
                like=ns.like,
                favorite=ns.favorite,
                follow=ns.follow,
                share_to=ns.share,
                dry_run=ns.dry_run,
            ),
            "feed",
        )

    if ns.command == "search":
        res = search_douyin(device, config, profile, ns.query, tab=ns.tab, limit=ns.limit, open_index=ns.open_index)
        return res, res.get("opened_page") or "search"

    if ns.command == "profile":
        return view_profile(device, config, profile, ns.target, limit=ns.limit), "profile"

    if ns.command == "device":
        if ns.device_command == "status":
            pkg = config.app.package
            return (
                {
                    "serial": device.serial,
                    "screen": device.screen_status(),
                    "app": {
                        "package": pkg,
                        "version": device.app_version(pkg),
                        "foreground": device.current_app(),
                    },
                    "battery": device.battery_info(),
                    "audio": device.audio_route_info(),
                },
                None,
            )
        if ns.device_command == "wake":
            st = device.ensure_unlocked()
            return ({"serial": device.serial, "screen": st}, None)
        if ns.device_command == "sleep":
            device.sleep_screen()
            return ({"serial": device.serial, "screen_on": False}, None)

    raise InvalidArgsError(f"Unsupported command: {_cmd_label(ns)}")


def run_cli(
    argv: Sequence[str] | None = None,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    home: Path | None = None,
    runtime_dir: Path | None = None,
    serial_resolver: Callable[[str | None], str] = resolve_serial,
    device_factory: Callable[[str], Any] = AndroidDevice.connect,
) -> int:
    """Execute CLI command, writing a single JSON envelope to stdout and returning exit code."""
    out_stream = sys.stdout if stdout is None else stdout
    err_stream = sys.stderr if stderr is None else stderr

    # Redirect Python warnings and package logging strictly to stderr so stdout stays pure JSON.
    orig_showwarning = warnings.showwarning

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
    err_handler = logging.StreamHandler(err_stream)
    err_handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    managed_loggers: list[tuple[logging.Logger, bool]] = []
    for log_name in ("douyin_adb", "uiautomator2", "adbutils"):
        lg = logging.getLogger(log_name)
        managed_loggers.append((lg, lg.propagate))
        lg.addHandler(err_handler)
        lg.propagate = False
    pkg_logger = logging.getLogger("douyin_adb")

    t0 = time.monotonic()
    pretty = False
    serial: str | None = None
    page: str | None = None

    try:
        raw_argv = list(sys.argv[1:] if argv is None else argv)
        pretty = "--pretty" in raw_argv
        parser = build_parser()
        try:
            ns = parser.parse_args(raw_argv)
        except SystemExit as exc:
            return int(exc.code) if isinstance(exc.code, int) else EXIT_OK

        pretty = bool(getattr(ns, "pretty", False))
        config = load_config(
            config_path=getattr(ns, "config", None),
            env=env,
            cwd=cwd,
            home=home,
            serial=getattr(ns, "serial", None),
            lock_timeout=getattr(ns, "lock_timeout", None),
            no_sleep=bool(getattr(ns, "no_sleep", False)),
        )

        serial = serial_resolver(config.device.serial)
        with DeviceLock(
            serial,
            timeout=config.device.lock_timeout,
            cmd=_cmd_label(ns),
            runtime_dir=runtime_dir,
        ):
            device = device_factory(serial)
            should_sleep = config.device.auto_sleep and _should_auto_sleep_cmd(ns)
            try:
                data, page = _dispatch(ns, config, device)
            finally:
                if should_sleep:
                    try:
                        device.sleep_screen()
                    except Exception as exc:
                        pkg_logger.warning("Failed to auto-sleep screen: %s", exc)

        elapsed_ms = round((time.monotonic() - t0) * 1000)
        code_str = "DRY_RUN" if isinstance(data, dict) and data.get("dry_run") else "OK"
        _write_envelope(
            out_stream,
            ok=True,
            code=code_str,
            data=data,
            error=None,
            device=serial,
            page=page,
            ms=elapsed_ms,
            screenshot=None,
            pretty=pretty,
        )
        return EXIT_OK

    except DouyinAdbError as exc:
        elapsed_ms = round((time.monotonic() - t0) * 1000)
        _write_envelope(
            out_stream,
            ok=False,
            code=exc.code,
            data=None,
            error=exc.message,
            device=serial,
            page=exc.page or page,
            ms=elapsed_ms,
            screenshot=exc.screenshot,
            pretty=pretty,
        )
        return exc.exit_code

    except Exception as exc:
        elapsed_ms = round((time.monotonic() - t0) * 1000)
        pkg_logger.exception("Unhandled error in CLI")
        _write_envelope(
            out_stream,
            ok=False,
            code="UI_ERROR",
            data=None,
            error=f"{type(exc).__name__}: {exc}",
            device=serial,
            page=page,
            ms=elapsed_ms,
            screenshot=None,
            pretty=pretty,
        )
        return EXIT_ERROR

    finally:
        warnings.showwarning = orig_showwarning
        for lg, prev_propagate in managed_loggers:
            lg.removeHandler(err_handler)
            lg.propagate = prev_propagate
        err_handler.close()


def main(argv: Sequence[str] | None = None) -> int:
    return run_cli(argv)


if __name__ == "__main__":
    sys.exit(main())
