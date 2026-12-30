"""Offline unit tests for douyin_adb.doctor and douyin_adb.cli (M1-5)."""

from __future__ import annotations

import io
import json
import stat
import tempfile
import unittest
import warnings
from pathlib import Path

from douyin_adb.cli import run_cli
from douyin_adb.device import AndroidDevice
from douyin_adb.runtime import DeviceLock
from test_pages import FakeU2Driver

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"


class CliAndDoctorTests(unittest.TestCase):
    def _invoke(
        self,
        argv: list[str],
        drv: FakeU2Driver,
        *,
        runtime_dir: Path,
        env: dict[str, str] | None = None,
    ) -> tuple[int, dict, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        merged_env = dict(env) if env is not None else {}
        if "--config" not in argv and "DOUYIN_ADB_CONFIG" not in merged_env:
            empty_cfg = runtime_dir / "_test_empty_config.yaml"
            if not empty_cfg.exists():
                empty_cfg.write_text("{}\n", encoding="utf-8")
            merged_env["DOUYIN_ADB_CONFIG"] = str(empty_cfg)
        code = run_cli(
            argv,
            stdout=stdout,
            stderr=stderr,
            env=merged_env,
            runtime_dir=runtime_dir,
            serial_resolver=lambda s: s or "mock-serial-01",
            device_factory=lambda s: AndroidDevice(serial=s, driver=drv),
        )
        raw_out = stdout.getvalue()
        # stdout MUST ALWAYS be a single valid JSON object
        parsed = json.loads(raw_out)
        return code, parsed, stderr.getvalue()

    def test_doctor_success_and_battery_temp_warning_and_ime_restore(self) -> None:
        drv = FakeU2Driver()
        drv.xml_queue = [(FIXTURES / "messages_list.xml").read_text(encoding="utf-8")]
        drv.battery_output = "  level: 65\n  temperature: 405\n  status: 2\n  USB powered: true\n"

        with tempfile.TemporaryDirectory() as td:
            code, env_out, _ = self._invoke(["--pretty", "doctor"], drv, runtime_dir=Path(td))
            self.assertEqual(code, 0)
            self.assertTrue(env_out["ok"])
            self.assertEqual(env_out["code"], "OK")
            self.assertIsNone(env_out["error"])
            self.assertEqual(env_out["meta"]["device"], "mock-serial-01")
            self.assertEqual(env_out["meta"]["page"], "messages")
            self.assertIsInstance(env_out["meta"]["ms"], int)

            data = env_out["data"]
            self.assertTrue(data["adb"]["ok"])
            self.assertTrue(data["ime"]["ok"])
            self.assertEqual(drv.ime, "com.sohu.inputmethod.sogou/.SogouIME")
            self.assertEqual(data["app"]["version"], "41.7.0")
            self.assertTrue(data["app"]["version_match"])
            self.assertTrue(data["audio"]["wired_headset"])
            self.assertAlmostEqual(data["battery"]["temperature_c"], 40.5)
            # High temperature (>39.0C) should emit a warning
            self.assertTrue(any("temperature" in w.lower() or "40.5" in w for w in data["warnings"]))

    def test_doctor_halts_with_exit_3_on_risk_screen(self) -> None:
        drv = FakeU2Driver()
        drv.xml_queue = [
            '<hierarchy rotation="0">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" resource-id="android:id/content" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="人脸识别" bounds="[200,600][880,700]" />'
            '</node></node></node></hierarchy>'
        ]
        with tempfile.TemporaryDirectory() as td:
            shot_dir = Path(td) / "shots"
            code, payload, _ = self._invoke(
                ["doctor", "--no-ime-test"],
                drv,
                runtime_dir=Path(td),
                env={"DOUYIN_ADB_SCREENSHOT_DIR": str(shot_dir)},
            )
            self.assertEqual(code, 3)
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["code"], "RISK_DETECTED")
            self.assertEqual(payload["meta"]["page"], "risk_gate")
            self.assertIsNotNone(payload["meta"]["screenshot"])
            self.assertTrue(Path(payload["meta"]["screenshot"]).is_file())

    def test_ui_dump_returns_xml_inside_json_envelope_and_supports_sanitize_and_out(self) -> None:
        drv = FakeU2Driver()
        raw_xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<hierarchy rotation="0">'
            '<node package="com.android.systemui" text="OTP 999999" bounds="[0,0][1080,80]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" resource-id="android:id/content" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" resource-id="com.ss.android.ugc.aweme:id/tv_title" text="消息" bounds="[480,75][600,150]" />'
            '<node package="com.ss.android.ugc.aweme" content-desc="Alice的头像" bounds="[30,380][170,500]" />'
            '</node></node></node></hierarchy>'
        )
        drv.xml_queue = [raw_xml]

        with tempfile.TemporaryDirectory() as td:
            # Without --out: XML lives in data.xml inside JSON envelope (never raw XML on stdout)
            code, payload, _ = self._invoke(["ui", "dump", "--sanitize"], drv, runtime_dir=Path(td))
            self.assertEqual(code, 0)
            self.assertTrue(payload["ok"])
            self.assertTrue(payload["data"]["sanitized"])
            xml_out = payload["data"]["xml"]
            self.assertNotIn("com.android.systemui", xml_out)
            self.assertNotIn("Alice", xml_out)
            self.assertIn("消息", xml_out)

            # With --out: writes file and omits huge xml blob from JSON
            out_file = Path(td) / "fixture.xml"
            code2, payload2, _ = self._invoke(
                ["ui", "dump", "--sanitize", "--out", str(out_file)],
                drv,
                runtime_dir=Path(td),
            )
            self.assertEqual(code2, 0)
            self.assertTrue(out_file.is_file())
            self.assertNotIn("xml", payload2["data"])
            self.assertEqual(payload2["data"]["out"], str(out_file.resolve()))

    def test_ui_screenshot_and_device_commands(self) -> None:
        drv = FakeU2Driver()
        with tempfile.TemporaryDirectory() as td:
            shot_file = Path(td) / "cap.png"
            code, payload, _ = self._invoke(
                ["ui", "screenshot", "--out", str(shot_file)],
                drv,
                runtime_dir=Path(td),
            )
            self.assertEqual(code, 0)
            self.assertTrue(shot_file.is_file())
            self.assertEqual(payload["data"]["out"], str(shot_file.resolve()))

            code_s, payload_s, _ = self._invoke(["device", "status"], drv, runtime_dir=Path(td))
            self.assertEqual(code_s, 0)
            self.assertTrue(payload_s["data"]["screen"]["screen_on"])
            self.assertEqual(payload_s["data"]["battery"]["level"], 72)

            code_w, payload_w, _ = self._invoke(["device", "wake"], drv, runtime_dir=Path(td))
            self.assertEqual(code_w, 0)
            self.assertFalse(payload_w["data"]["screen"]["locked"])
            self.assertEqual(drv.screen_off_called, 0)

            code_sl, payload_sl, _ = self._invoke(["device", "sleep"], drv, runtime_dir=Path(td))
            self.assertEqual(code_sl, 0)
            self.assertEqual(drv.screen_off_called, 1)
            self.assertFalse(payload_sl["data"]["screen_on"])

    def test_exit_codes_for_invalid_args_busy_lock_and_warnings_to_stderr(self) -> None:
        drv = FakeU2Driver()
        with tempfile.TemporaryDirectory() as td:
            rdir = Path(td)
            # Invalid args -> exit 2 + JSON envelope on stdout
            code, payload, _ = self._invoke(["nonexistent-cmd"], drv, runtime_dir=rdir)
            self.assertEqual(code, 2)
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["code"], "INVALID_ARGS")

            # Busy lock -> exit 75 + JSON envelope on stdout
            with DeviceLock("mock-serial-01", timeout=0, cmd="other", runtime_dir=rdir):
                code_b, payload_b, _ = self._invoke(["device", "status"], drv, runtime_dir=rdir)
                self.assertEqual(code_b, 75)
                self.assertFalse(payload_b["ok"])
                self.assertEqual(payload_b["code"], "DEVICE_BUSY")

            # Python warnings emitted inside device call MUST go to stderr, NOT corrupt stdout JSON
            orig_app_ver = drv.shell

            def _warn_shell(cmd: list[str] | str):
                warnings.warn("u2 deprecation notice", UserWarning, stacklevel=2)
                return orig_app_ver(cmd)

            drv.shell = _warn_shell  # type: ignore[method-assign]
            code_w, payload_w, err_out = self._invoke(["device", "status"], drv, runtime_dir=rdir)
            self.assertEqual(code_w, 0)
            self.assertTrue(payload_w["ok"])
            self.assertIn("u2 deprecation notice", err_out)

    def test_doctor_resleeps_locked_screen_handles_adbkeyboard_start_and_post_flags(self) -> None:
        drv = FakeU2Driver()
        drv.xml_queue = [(FIXTURES / "messages_list.xml").read_text(encoding="utf-8")]
        # Start with screen OFF and locked after wake: doctor must re-sleep it in finally!
        drv.window_policy_output = "mAwake=false\nmShowingLockscreen=true\nscreenState=SCREEN_STATE_OFF\n"

        def _wake_to_locked() -> None:
            drv.screen_on_called += 1
            drv.window_policy_output = "mAwake=true\nmShowingLockscreen=true\nscreenState=SCREEN_STATE_ON\n"

        drv.screen_on = _wake_to_locked  # type: ignore[method-assign]
        with tempfile.TemporaryDirectory() as td:
            code, payload, _ = self._invoke(
                ["doctor", "--serial", "post-flag-01", "--no-ime-test"],
                drv,
                runtime_dir=Path(td),
            )
            self.assertEqual(code, 0)
            self.assertEqual(payload["meta"]["device"], "post-flag-01")
            self.assertFalse(payload["data"]["healthy"])
            self.assertEqual(drv.screen_off_called, 1)

        # Starting on AdbKeyboard must still report ime.ok=True once restored to system IME
        drv2 = FakeU2Driver()
        drv2.ime = "com.github.uiautomator2/.AdbKeyboard"
        drv2.xml_queue = [(FIXTURES / "messages_list.xml").read_text(encoding="utf-8")]
        with tempfile.TemporaryDirectory() as td:
            code2, payload2, _ = self._invoke(["doctor"], drv2, runtime_dir=Path(td))
            self.assertEqual(code2, 0)
            self.assertTrue(payload2["data"]["ime"]["ok"])

        # Bad flag on nested subcommand -> exit 2 JSON envelope
        with tempfile.TemporaryDirectory() as td:
            code3, payload3, _ = self._invoke(["ui", "dump", "--bad-flag"], drv2, runtime_dir=Path(td))
            self.assertEqual(code3, 2)
            self.assertEqual(payload3["code"], "INVALID_ARGS")


    def test_doctor_reports_tts_cmd_executable_status_without_executing(self) -> None:
        drv = FakeU2Driver()
        xml = (FIXTURES / "messages_list.xml").read_text(encoding="utf-8")

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)

            # 1. Default config (tts_cmd=null): configured=False, executable=None, no warning
            drv.xml_queue = [xml]
            code0, payload0, _ = self._invoke(
                ["doctor", "--no-ime-test"],
                drv,
                runtime_dir=td_path,
            )
            self.assertEqual(code0, 0)
            audio0 = payload0["data"]["audio"]
            self.assertFalse(audio0["tts_cmd_configured"])
            self.assertIsNone(audio0["tts_cmd_executable"])
            self.assertIsNone(audio0["tts_cmd_path"])
            self.assertFalse(any("tts_cmd" in w for w in payload0["data"]["warnings"]))

            # 2. Valid executable script: executable=True, MUST NOT be executed by doctor
            marker = td_path / "should_not_exist.txt"
            ok_script = td_path / "my_tts.sh"
            ok_script.write_text(
                f"#!/usr/bin/env bash\ntouch \"{marker}\"\n",
                encoding="utf-8",
            )
            ok_script.chmod(ok_script.stat().st_mode | stat.S_IXUSR)
            cfg_ok = td_path / "ok.yaml"
            cfg_ok.write_text(
                f'audio:\n  tts_cmd: ["{ok_script}", "{{text}}", "{{file}}", "{{voice}}"]\n',
                encoding="utf-8",
            )
            drv.xml_queue = [xml]
            code1, payload1, _ = self._invoke(
                ["--config", str(cfg_ok), "doctor", "--no-ime-test"],
                drv,
                runtime_dir=td_path,
            )
            self.assertEqual(code1, 0)
            audio1 = payload1["data"]["audio"]
            self.assertTrue(audio1["tts_cmd_configured"])
            self.assertTrue(audio1["tts_cmd_executable"])
            self.assertEqual(audio1["tts_cmd_path"], str(ok_script.resolve()))
            self.assertFalse(marker.exists())
            self.assertFalse(any("tts_cmd" in w for w in payload1["data"]["warnings"]))

            # 3. Non-executable or missing script: executable=False + warning emitted
            non_exec = td_path / "not_exec.sh"
            non_exec.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
            non_exec.chmod(0o644)
            cfg_bad = td_path / "bad.yaml"
            cfg_bad.write_text(
                f'audio:\n  tts_cmd: ["{non_exec}", "{{text}}", "{{file}}"]\n',
                encoding="utf-8",
            )
            drv.xml_queue = [xml]
            code2, payload2, _ = self._invoke(
                ["--config", str(cfg_bad), "doctor", "--no-ime-test"],
                drv,
                runtime_dir=td_path,
            )
            self.assertEqual(code2, 0)
            audio2 = payload2["data"]["audio"]
            self.assertTrue(audio2["tts_cmd_configured"])
            self.assertFalse(audio2["tts_cmd_executable"])
            self.assertTrue(any("tts_cmd" in w for w in payload2["data"]["warnings"]))

    def test_doctor_reports_record_asr_cmd_checks_and_high_voltage_battery_warning(self) -> None:
        drv = FakeU2Driver()
        xml = (FIXTURES / "messages_list.xml").read_text(encoding="utf-8")

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            marker = td_path / "hook_must_not_run.txt"
            rec_ok = td_path / "rec.sh"
            rec_ok.write_text(f"#!/usr/bin/env bash\ntouch \"{marker}\"\n", encoding="utf-8")
            rec_ok.chmod(rec_ok.stat().st_mode | stat.S_IXUSR)
            asr_bad = td_path / "asr_nonexec.sh"
            asr_bad.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
            asr_bad.chmod(0o644)

            cfg = td_path / "hooks.yaml"
            cfg.write_text(
                f'audio:\n'
                f'  play_cmd: ["{rec_ok}", "{{file}}"]\n'
                f'  record_cmd: ["{rec_ok}", "{{duration}}", "{{file}}"]\n'
                f'  asr_cmd: ["{asr_bad}", "{{file}}"]\n',
                encoding="utf-8",
            )

            # High voltage while near full and plugged -> non-blocking warning (healthy stays True)
            drv.xml_queue = [xml]
            drv.battery_output = (
                "Current Battery Service state:\n"
                "  Max charging voltage: 5000000\n"
                "  USB powered: true\n"
                "  level: 100\n"
                "  voltage: 4353\n"
                "  temperature: 310\n"
                "  status: 5\n"
            )
            code, payload, _ = self._invoke(
                ["--config", str(cfg), "doctor", "--no-ime-test"],
                drv,
                runtime_dir=td_path,
            )
            self.assertEqual(code, 0)
            data = payload["data"]
            self.assertTrue(data["healthy"])
            self.assertFalse(marker.exists())
            self.assertEqual(data["battery"]["voltage_mv"], 4353)
            self.assertTrue(any("4353 mV" in w for w in data["warnings"]))
            self.assertTrue(data["audio"]["play_cmd_configured"])
            self.assertTrue(data["audio"]["play_cmd_executable"])
            self.assertTrue(data["audio"]["record_cmd_configured"])
            self.assertTrue(data["audio"]["record_cmd_executable"])
            self.assertTrue(data["audio"]["asr_cmd_configured"])
            self.assertFalse(data["audio"]["asr_cmd_executable"])
            self.assertTrue(any("asr_cmd" in w for w in data["warnings"]))
            self.assertFalse(any("play_cmd" in w for w in data["warnings"]))
            self.assertFalse(any("record_cmd" in w for w in data["warnings"]))

            # Independent guard clauses: unplugged, level < 95, or voltage < 4300 MUST NOT warn
            empty_cfg = td_path / "empty.yaml"
            empty_cfg.write_text("{}\n", encoding="utf-8")
            for batt_case in (
                "  USB powered: false\n  level: 100\n  voltage: 4353\n  temperature: 310\n",
                "  USB powered: true\n  level: 90\n  voltage: 4353\n  temperature: 310\n",
                "  USB powered: true\n  level: 100\n  voltage: 4250\n  temperature: 310\n",
            ):
                drv.xml_queue = [xml]
                drv.battery_output = batt_case
                code2, payload2, _ = self._invoke(
                    ["--config", str(empty_cfg), "doctor", "--no-ime-test"],
                    drv,
                    runtime_dir=td_path,
                )
                self.assertEqual(code2, 0)
                self.assertFalse(any("high voltage" in w.lower() for w in payload2["data"]["warnings"]))

if __name__ == "__main__":
    unittest.main()
