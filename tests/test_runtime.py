"""Offline unit tests for douyin_adb.runtime (M1-1)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from douyin_adb.runtime import (
    Config,
    DeviceBusyError,
    DeviceError,
    DeviceLock,
    DouyinAdbError,
    InvalidArgsError,
    RiskDetectedError,
    SentLog,
    TargetMismatchError,
    UiError,
    load_config,
    sanitize_serial_for_filename,
)


class ExceptionHierarchyTests(unittest.TestCase):
    def test_base_and_subclasses_carry_canonical_codes_and_exit_codes(self) -> None:
        base = DouyinAdbError("CUSTOM", 4, "boom", screenshot="shot.png")
        self.assertEqual(base.code, "CUSTOM")
        self.assertEqual(base.exit_code, 4)
        self.assertEqual(base.message, "boom")
        self.assertEqual(base.screenshot, "shot.png")

        cases = [
            (InvalidArgsError("bad arg"), "INVALID_ARGS", 2),
            (TargetMismatchError("wrong room"), "TARGET_MISMATCH", 2),
            (RiskDetectedError("captcha", screenshot="r.png", signals=["安全验证"]), "RISK_DETECTED", 3),
            (UiError("missing btn"), "UI_ERROR", 4),
            (DeviceError("offline"), "DEVICE_ERROR", 4),
            (DeviceBusyError("locked"), "DEVICE_BUSY", 75),
        ]
        for exc, code, exit_code in cases:
            self.assertIsInstance(exc, DouyinAdbError)
            self.assertEqual(exc.code, code)
            self.assertEqual(exc.exit_code, exit_code)

        risk = RiskDetectedError("risk", signals=["人脸识别"])
        self.assertEqual(risk.signals, ["人脸识别"])


class ConfigDiscoveryTests(unittest.TestCase):
    def test_discovery_order_cli_then_env_then_cwd_then_home_then_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_home = root / "userhome"
            cwd = root / "workdir"
            other = root / "other"
            fake_home.mkdir()
            cwd.mkdir()
            other.mkdir()

            home_cfg = fake_home / ".config" / "douyin-adb" / "config.yaml"
            home_cfg.parent.mkdir(parents=True)
            home_cfg.write_text("device:\n  serial: home-dev\n", encoding="utf-8")

            cwd_cfg = cwd / "config.yaml"
            cwd_cfg.write_text("device:\n  serial: cwd-dev\n", encoding="utf-8")

            env_cfg = other / "env.yaml"
            env_cfg.write_text("device:\n  serial: env-dev\n", encoding="utf-8")

            cli_cfg = other / "cli.yaml"
            cli_cfg.write_text("device:\n  serial: cli-dev\n", encoding="utf-8")

            # 1. Explicit --config wins over everything
            cfg = load_config(
                config_path=cli_cfg,
                env={"DOUYIN_ADB_CONFIG": str(env_cfg)},
                cwd=cwd,
                home=fake_home,
            )
            self.assertIsInstance(cfg, Config)
            self.assertEqual(cfg.device.serial, "cli-dev")
            self.assertEqual(cfg.config_path, cli_cfg.resolve())

            # 2. DOUYIN_ADB_CONFIG beats ./config.yaml
            cfg = load_config(
                env={"DOUYIN_ADB_CONFIG": str(env_cfg)},
                cwd=cwd,
                home=fake_home,
            )
            self.assertEqual(cfg.device.serial, "env-dev")

            # 3. ./config.yaml beats ~/.config/douyin-adb/config.yaml
            cfg = load_config(env={}, cwd=cwd, home=fake_home)
            self.assertEqual(cfg.device.serial, "cwd-dev")

            # 4. ~/.config/douyin-adb/config.yaml when ./config.yaml absent
            cfg = load_config(env={}, cwd=other, home=fake_home)
            self.assertEqual(cfg.device.serial, "home-dev")

            # 5. Built-in defaults when no config file exists
            empty_home = root / "emptyhome"
            empty_home.mkdir()
            cfg = load_config(env={}, cwd=other, home=empty_home)
            self.assertIsNone(cfg.device.serial)
            self.assertIsNone(cfg.config_path)
            self.assertEqual(cfg.app.package, "com.ss.android.ugc.aweme")
            self.assertEqual(cfg.app.selector_profile, "v41")

    def test_missing_explicit_or_env_config_raises_invalid_args(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "nope.yaml"
            with self.assertRaises(InvalidArgsError):
                load_config(config_path=missing, env={})
            with self.assertRaises(InvalidArgsError):
                load_config(env={"DOUYIN_ADB_CONFIG": str(missing)})

    def test_env_and_cli_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_file = root / "config.yaml"
            cfg_file.write_text(
                "device:\n"
                "  serial: yaml-dev\n"
                "  lock_timeout: 2\n"
                "  auto_sleep: true\n",
                encoding="utf-8",
            )
            env = {
                "ANDROID_SERIAL": "android-dev",
                "DOUYIN_ADB_LOCK_TIMEOUT": "5.5",
                "DOUYIN_ADB_DATA_DIR": str(root / "env_data"),
                "DOUYIN_ADB_SCREENSHOT_DIR": str(root / "env_shots"),
            }
            cfg = load_config(config_path=cfg_file, env=env, cwd=root, home=root)
            self.assertEqual(cfg.device.serial, "android-dev")
            self.assertAlmostEqual(cfg.device.lock_timeout, 5.5)
            self.assertEqual(cfg.paths.data_dir, (root / "env_data").resolve())
            self.assertEqual(cfg.paths.screenshot_dir, (root / "env_shots").resolve())

            # DOUYIN_ADB_SERIAL beats ANDROID_SERIAL
            env["DOUYIN_ADB_SERIAL"] = "douyin-env-dev"
            cfg = load_config(config_path=cfg_file, env=env, cwd=root, home=root)
            self.assertEqual(cfg.device.serial, "douyin-env-dev")

            # Explicit CLI overrides beat env vars
            cfg = load_config(
                config_path=cfg_file,
                env=env,
                cwd=root,
                home=root,
                serial="cli-override",
                lock_timeout=1.5,
                no_sleep=True,
            )
            self.assertEqual(cfg.device.serial, "cli-override")
            self.assertAlmostEqual(cfg.device.lock_timeout, 1.5)
            self.assertFalse(cfg.device.auto_sleep)

    def test_invalid_lock_timeout_or_yaml_raises_invalid_args(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bad_yaml = root / "bad.yaml"
            bad_yaml.write_text("- not-a-mapping\n", encoding="utf-8")
            with self.assertRaises(InvalidArgsError):
                load_config(config_path=bad_yaml, env={})

            with self.assertRaises(InvalidArgsError):
                load_config(env={"DOUYIN_ADB_LOCK_TIMEOUT": "abc"}, cwd=root, home=root)

            with self.assertRaises(InvalidArgsError):
                load_config(env={"DOUYIN_ADB_LOCK_TIMEOUT": "-1"}, cwd=root, home=root)

            bad_audio = root / "bad_audio.yaml"
            bad_audio.write_text("audio:\n  hold_warmup_ms: not-an-int\n", encoding="utf-8")
            with self.assertRaises(InvalidArgsError):
                load_config(config_path=bad_audio, env={}, cwd=root, home=root)

            empty_paths = root / "empty_paths.yaml"
            empty_paths.write_text('paths:\n  data_dir: ""\n  screenshot_dir: ""\n', encoding="utf-8")
            cfg_empty = load_config(config_path=empty_paths, env={}, cwd=root, home=root)
            self.assertEqual(cfg_empty.paths.data_dir, (root / ".local" / "share" / "douyin-adb").resolve())

    def test_audio_tts_config_parsing_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ok_cfg = root / "ok.yaml"
            ok_cfg.write_text(
                "audio:\n"
                "  tts_cmd: ['my-tts', '{text}', '{file}']\n"
                "  tts_timeout_s: 90\n"
                "  tts_ext: mp3\n",
                encoding="utf-8",
            )
            cfg = load_config(config_path=ok_cfg, env={}, cwd=root, home=root)
            self.assertEqual(cfg.audio.tts_cmd, ["my-tts", "{text}", "{file}"])
            self.assertAlmostEqual(cfg.audio.tts_timeout_s, 90.0)
            self.assertEqual(cfg.audio.tts_ext, ".mp3")

            bad_ext = root / "bad_ext.yaml"
            bad_ext.write_text("audio:\n  tts_ext: '../evil'\n", encoding="utf-8")
            with self.assertRaises(InvalidArgsError):
                load_config(config_path=bad_ext, env={}, cwd=root, home=root)

            bad_timeout = root / "bad_timeout.yaml"
            bad_timeout.write_text("audio:\n  tts_timeout_s: 0\n", encoding="utf-8")
            with self.assertRaises(InvalidArgsError):
                load_config(config_path=bad_timeout, env={}, cwd=root, home=root)

    def test_relative_paths_resolve_against_config_dir_and_null_uses_xdg(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_dir = root / "cfgdir"
            other_cwd = root / "elsewhere"
            fake_home = root / "homebase"
            xdg_data = root / "xdgdata"
            cfg_dir.mkdir()
            other_cwd.mkdir()
            fake_home.mkdir()

            # Relative paths in config.yaml resolve relative to cfg_dir, NOT other_cwd
            rel_cfg = cfg_dir / "config.yaml"
            rel_cfg.write_text(
                "paths:\n"
                "  data_dir: ./state\n"
                "  screenshot_dir: shots\n",
                encoding="utf-8",
            )
            cfg = load_config(config_path=rel_cfg, env={}, cwd=other_cwd, home=fake_home)
            self.assertEqual(cfg.paths.data_dir, (cfg_dir / "state").resolve())
            self.assertEqual(cfg.paths.screenshot_dir, (cfg_dir / "shots").resolve())

            # Null paths use XDG_DATA_HOME when set
            null_cfg = cfg_dir / "null.yaml"
            null_cfg.write_text("paths:\n  data_dir: null\n  screenshot_dir: null\n", encoding="utf-8")
            cfg = load_config(
                config_path=null_cfg,
                env={"XDG_DATA_HOME": str(xdg_data)},
                cwd=other_cwd,
                home=fake_home,
            )
            self.assertEqual(cfg.paths.data_dir, (xdg_data / "douyin-adb").resolve())
            self.assertEqual(cfg.paths.screenshot_dir, (xdg_data / "douyin-adb" / "screenshots").resolve())

            # Null paths fall back to home/.local/share/douyin-adb when XDG_DATA_HOME unset
            cfg = load_config(config_path=null_cfg, env={}, cwd=other_cwd, home=fake_home)
            self.assertEqual(cfg.paths.data_dir, (fake_home / ".local" / "share" / "douyin-adb").resolve())
            self.assertEqual(
                cfg.paths.screenshot_dir,
                (fake_home / ".local" / "share" / "douyin-adb" / "screenshots").resolve(),
            )


class DeviceLockTests(unittest.TestCase):
    def test_sanitize_serial_for_filename(self) -> None:
        self.assertEqual(sanitize_serial_for_filename("203.0.113.10:5555"), "203.0.113.10_5555")
        self.assertEqual(sanitize_serial_for_filename("usb/bus:01"), "usb_bus_01")
        self.assertEqual(sanitize_serial_for_filename("emulator-5554"), "emulator-5554")
        with self.assertRaises(InvalidArgsError):
            sanitize_serial_for_filename("   ")

    def test_lock_writes_metadata_and_blocks_contender_fast(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            runtime_dir = Path(td)
            serial = "203.0.113.10:5555"
            with DeviceLock(serial, timeout=0, cmd="doctor", runtime_dir=runtime_dir) as lock:
                self.assertEqual(lock.path, runtime_dir / "douyin-adb-203.0.113.10_5555.lock")
                meta = json.loads(lock.path.read_text(encoding="utf-8"))
                self.assertEqual(meta["pid"], os.getpid())
                self.assertEqual(meta["cmd"], "doctor")
                self.assertIn("started_at", meta)

                # Non-blocking contender raises DeviceBusyError (exit 75)
                with self.assertRaises(DeviceBusyError) as ctx:
                    with DeviceLock(serial, timeout=0, cmd="ui dump", runtime_dir=runtime_dir):
                        pass
                self.assertEqual(ctx.exception.exit_code, 75)
                self.assertIn("doctor", ctx.exception.message)

                # Short timeout contender waits and still fails with DeviceBusyError
                t0 = time.monotonic()
                with self.assertRaises(DeviceBusyError):
                    with DeviceLock(serial, timeout=0.12, cmd="ui dump", runtime_dir=runtime_dir):
                        pass
                self.assertGreaterEqual(time.monotonic() - t0, 0.10)

            # After release, another lock succeeds immediately
            with DeviceLock(serial, timeout=0, cmd="next", runtime_dir=runtime_dir) as lock2:
                meta2 = json.loads(lock2.path.read_text(encoding="utf-8"))
                self.assertEqual(meta2["cmd"], "next")

    def test_lock_waits_and_acquires_when_released_before_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            runtime_dir = Path(td)
            serial = "dev-wait-01"
            holder = DeviceLock(serial, timeout=0, cmd="holder", runtime_dir=runtime_dir)
            holder.acquire()

            def _release_soon() -> None:
                time.sleep(0.08)
                holder.release()

            t = threading.Thread(target=_release_soon)
            t.start()
            try:
                with DeviceLock(serial, timeout=1.0, cmd="waiter", runtime_dir=runtime_dir) as lock:
                    meta = json.loads(lock.path.read_text(encoding="utf-8"))
                    self.assertEqual(meta["cmd"], "waiter")
            finally:
                t.join()

    def test_lock_enforces_cross_process_exclusion(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            runtime_dir = Path(td)
            serial = "cross-proc-01"
            src_dir = str(Path(__file__).resolve().parents[1] / "src")
            env = dict(os.environ)
            env["PYTHONPATH"] = src_dir
            with DeviceLock(serial, timeout=0, cmd="parent", runtime_dir=runtime_dir):
                proc = subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        (
                            "from pathlib import Path\n"
                            "from douyin_adb.runtime import DeviceBusyError, DeviceLock\n"
                            f"lock = DeviceLock({serial!r}, timeout=0, cmd='child', runtime_dir=Path({str(runtime_dir)!r}))\n"
                            "try:\n"
                            "    lock.acquire()\n"
                            "except DeviceBusyError as e:\n"
                            "    raise SystemExit(e.exit_code)\n"
                            "lock.release()\n"
                        ),
                    ],
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 75, proc.stderr)


class SentLogTests(unittest.TestCase):
    def test_atomic_append_trim_and_query(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log_path = Path(td) / "nested" / "sent.jsonl"
            log = SentLog(log_path, max_entries=5)

            for i in range(8):
                rec = log.append(
                    {
                        "target": "Alice" if i % 2 == 0 else "Bob",
                        "kind": "voice" if i == 6 else "text",
                        "content": f"msg-{i}",
                        "local_transcript": "voice-note-6" if i == 6 else None,
                    }
                )
                self.assertIn("ts", rec)

            lines = log_path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 5)
            recent = log.read_recent(limit=10)
            self.assertEqual([r["content"] for r in recent], ["msg-3", "msg-4", "msg-5", "msg-6", "msg-7"])

            alice_msgs = log.read_recent(limit=10, target="Alice")
            self.assertEqual([r["content"] for r in alice_msgs], ["msg-4", "msg-6"])
            self.assertEqual(log.find_transcript("Alice"), "voice-note-6")
            self.assertIsNone(log.find_transcript("Bob"))

    def test_survives_corrupt_line_gracefully(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log_path = Path(td) / "sent.jsonl"
            log_path.write_text('{"target":"A","kind":"text","content":"ok"}\nnot-json\n', encoding="utf-8")
            log = SentLog(log_path)
            entries = log.read_recent()
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["content"], "ok")


if __name__ == "__main__":
    unittest.main()
