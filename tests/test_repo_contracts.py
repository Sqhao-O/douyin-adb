"""Offline contract tests for repository layout, gates, and selector baselines."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import arch_guard  # noqa: E402
import pii_check  # noqa: E402


class RepoContractTests(unittest.TestCase):
    def test_arch_guard_passes_on_repo(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "arch_guard.py")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_pii_check_passes_on_repo(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "pii_check.py")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_arch_guard_blocks_layering_stdout_and_shell_bypasses(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "parser.py"
            bad.write_text(
                "import builtins\n"
                "import os\n"
                "import subprocess\n"
                "import sys\n"
                "import uiautomator2\n"
                "from . import device\n"
                "def f(flag):\n"
                "    print('a')\n"
                "    builtins.print('b')\n"
                "    sys.stdout.write('c')\n"
                "    subprocess.run(['ls'], shell=1)\n"
                "    subprocess.run(['ls'], shell=flag)\n"
                "    os.system('true')\n",
                encoding="utf-8",
            )
            errors: list[str] = []
            orig_root = arch_guard.ROOT
            try:
                arch_guard.ROOT = Path(td)
                arch_guard.check_python_file(bad, is_pkg=True, errors=errors)
            finally:
                arch_guard.ROOT = orig_root
            joined = "\n".join(errors)
            self.assertIn("may ONLY be imported in device.py", joined)
            self.assertIn("deviceless module 'parser.py' cannot import 'device'", joined)
            self.assertIn("'print()' forbidden", joined)
            self.assertIn("'builtins.print()' forbidden", joined)
            self.assertIn("direct stdout write", joined)
            self.assertIn("shell= must be omitted or literal False", joined)
            self.assertIn("'os.system()'", joined)

    def test_arch_guard_blocks_obfuscated_short_ids_but_allows_msg_et(self) -> None:
        self.assertIsNone(arch_guard.OBFUSCATED_ID_RE.search("com.ss.android.ugc.aweme:id/msg_et"))
        self.assertIsNone(
            arch_guard.OBFUSCATED_ID_RE.search("com.ss.android.ugc.aweme:id/microphone_btn_new")
        )
        self.assertIsNotNone(arch_guard.OBFUSCATED_ID_RE.search("com.ss.android.ugc.aweme:id/vvx"))
        self.assertIsNotNone(arch_guard.OBFUSCATED_ID_RE.search("id/mpb"))
        self.assertIsNotNone(arch_guard.OBFUSCATED_ID_RE.search("id/d3_"))

    def test_pii_check_blocks_systemui_avatar_home_ip_and_serial(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            xml_file = Path(td) / "bad.xml"
            xml_file.write_text(
                '<hierarchy>'
                '<node package="com.android.systemui" content-desc="OTP 123456" />'
                '<node package="com.ss.android.ugc.aweme" content-desc="Alice的头像" />'
                '</hierarchy>',
                encoding="utf-8",
            )
            # Construct synthetic PII dynamically so this test file itself stays clean.
            fake_home = "/ho" + "me/alice/secret.txt"
            fake_ip = "192." + "168.1.5"
            fake_ts = "100." + "64.12.3"
            txt_file = Path(td) / "note.yaml"
            txt_file.write_text(
                f"serial: deadbeef01\n# {fake_home} {fake_ip} {fake_ts}\n",
                encoding="utf-8",
            )

            xml_errors: list[str] = []
            pii_check.scan_xml_fixture(xml_file, "tests/fixtures/bad.xml", xml_errors)
            xml_joined = "\n".join(xml_errors)
            self.assertIn("com.android.systemui", xml_joined)
            self.assertIn("un-redacted avatar nickname", xml_joined)

            txt_errors: list[str] = []
            pii_check.scan_text(txt_file, "note.yaml", txt_errors)
            txt_joined = "\n".join(txt_errors)
            self.assertIn("unix home path", txt_joined)
            self.assertIn("private LAN IPv4", txt_joined)
            self.assertIn("Tailscale CGNAT IPv4", txt_joined)
            self.assertIn("hardcoded device serial", txt_joined)

    def test_required_docs_and_selectors_exist(self) -> None:
        for rel in (
            "AGENTS.md",
            "DESIGN.md",
            "ROADMAP.md",
            "README.md",
            "CONTRIBUTING.md",
            "LICENSE",
            "pyproject.toml",
            "config.example.yaml",
            "src/douyin_adb/selector_profiles/base.yaml",
            "src/douyin_adb/selector_profiles/v41.yaml",
        ):
            self.assertTrue((ROOT / rel).exists(), f"Missing required file: {rel}")


if __name__ == "__main__":
    unittest.main()
