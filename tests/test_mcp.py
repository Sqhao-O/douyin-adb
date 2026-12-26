"""Offline unit tests for douyin_adb.mcp_server async non-blocking locking, isolation & dispatch."""

from __future__ import annotations

import asyncio
import io
import sys
import tempfile
import time
import unittest
import warnings
from pathlib import Path
from unittest import mock

from douyin_adb.device import AndroidDevice
from douyin_adb.mcp_server import AsyncToolRunner, _configure_stderr_isolation, create_mcp_server, main
from douyin_adb.runtime import (
    EXIT_INVALID_ARGS,
    AppConfig,
    AudioConfig,
    Config,
    DeviceConfig,
    DeviceLock,
    PathsConfig,
    RiskDetectedError,
)
from test_pages import FakeU2Driver


def _make_config(td: Path, *, auto_sleep: bool = False) -> Config:
    return Config(
        device=DeviceConfig(serial="mock-mcp-01", lock_timeout=0, auto_sleep=auto_sleep),
        app=AppConfig(package="com.ss.android.ugc.aweme", selector_profile="v41"),
        paths=PathsConfig(data_dir=td / "data", screenshot_dir=td / "shots"),
        audio=AudioConfig(hold_warmup_ms=1, hold_tail_ms=1, max_voice_sec=58),
    )


class McpServerTests(unittest.TestCase):
    def test_async_runner_does_not_block_event_loop_serializes_same_serial_and_auto_sleeps(self) -> None:
        async def _scenario() -> None:
            with tempfile.TemporaryDirectory() as td:
                td_path = Path(td)
                cfg = _make_config(td_path, auto_sleep=True)
                drv = FakeU2Driver()
                runner = AsyncToolRunner(
                    config=cfg,
                    runtime_dir=td_path,
                    serial_resolver=lambda s: s or "mock-mcp-01",
                    device_factory=lambda s: AndroidDevice(s, driver=drv),
                )

                # 1. Slow blocking call MUST NOT starve concurrent asyncio tasks & auto-sleeps screen
                ticks = 0

                async def _heartbeat() -> None:
                    nonlocal ticks
                    for _ in range(5):
                        await asyncio.sleep(0.02)
                        ticks += 1

                def _slow_op(dev: AndroidDevice, c: Config, prof) -> dict:
                    time.sleep(0.12)
                    return {"serial": dev.serial, "ui": {"page": "messages"}}

                res, _ = await asyncio.gather(
                    runner.call("slow_test", _slow_op, page=lambda d: d["ui"]["page"]),
                    _heartbeat(),
                )
                self.assertTrue(res["ok"])
                self.assertEqual(res["code"], "OK")
                self.assertEqual(res["data"]["serial"], "mock-mcp-01")
                self.assertEqual(res["meta"]["page"], "messages")
                self.assertGreaterEqual(ticks, 3)
                self.assertEqual(drv.screen_off_called, 1)

                # 2. Two concurrent calls on the SAME serial MUST serialize cleanly via asyncio.Lock
                # (neither fails with DEVICE_BUSY even though lock_timeout=0!)
                order: list[str] = []

                def _op(tag: str):
                    def _fn(dev: AndroidDevice, c: Config, prof) -> dict:
                        order.append(f"start:{tag}")
                        time.sleep(0.06)
                        order.append(f"end:{tag}")
                        return {"tag": tag}

                    return _fn

                r1, r2 = await asyncio.gather(
                    runner.call("op1", _op("a"), auto_sleep=False),
                    runner.call("op2", _op("b"), auto_sleep=False),
                )
                self.assertTrue(r1["ok"] and r2["ok"])
                # Strictly non-interleaved execution: start/end of one before start/end of the other
                self.assertTrue(
                    order == ["start:a", "end:a", "start:b", "end:b"]
                    or order == ["start:b", "end:b", "start:a", "end:a"],
                    f"Concurrent ops interleaved: {order}",
                )

                # 3. RiskDetectedError maps cleanly to canonical RISK_DETECTED envelope
                def _risk_op(dev: AndroidDevice, c: Config, prof) -> dict:
                    raise RiskDetectedError("captcha", signals=["安全验证"])

                risk_res = await runner.call("risk_test", _risk_op, auto_sleep=False)
                self.assertFalse(risk_res["ok"])
                self.assertEqual(risk_res["code"], "RISK_DETECTED")
                self.assertEqual(risk_res["meta"]["page"], "risk_gate")

                # 4. External cross-process flock contention maps cleanly to DEVICE_BUSY
                with DeviceLock("mock-mcp-01", timeout=0, cmd="cli", runtime_dir=td_path):
                    busy_res = await runner.call("busy_test", lambda d, c, p: {"ok": 1}, auto_sleep=False)
                    self.assertFalse(busy_res["ok"])
                    self.assertEqual(busy_res["code"], "DEVICE_BUSY")

        asyncio.run(_scenario())

    def test_mcp_missing_optional_dependency_and_stderr_isolation(self) -> None:
        orig_showwarning = warnings.showwarning
        err = io.StringIO()
        try:
            _configure_stderr_isolation(err)
            warnings.warn("mcp-stdio-guard-warning", UserWarning)
            self.assertIn("mcp-stdio-guard-warning", err.getvalue())
        finally:
            warnings.showwarning = orig_showwarning

        # Simulate missing `mcp` extra cleanly
        err2 = io.StringIO()
        with mock.patch.dict(sys.modules, {"mcp": None, "mcp.server": None, "mcp.server.fastmcp": None}):
            with self.assertRaises(RuntimeError) as ctx:
                create_mcp_server()
            self.assertIn(".[mcp]", str(ctx.exception))

            orig_sw = warnings.showwarning
            try:
                rc = main(["--no-sleep", "--lock-timeout", "5"], stderr=err2)
            finally:
                warnings.showwarning = orig_sw
            self.assertEqual(rc, EXIT_INVALID_ARGS)
            self.assertIn("douyin-adb-mcp:", err2.getvalue())


if __name__ == "__main__":
    unittest.main()
