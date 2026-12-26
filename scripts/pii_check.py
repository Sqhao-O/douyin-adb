#!/usr/bin/env python3
"""Privacy & PII leak gate for douyin-adb (stdlib-only, Python 3.10+).

Scans tracked & non-ignored files (via `git ls-files` when in a git repo) to prevent commits of:
- Unix/Windows personal home paths (/home/<user>, /Users/<user>, C:\\Users\\<user>)
- Private LAN IPv4 & Tailscale CGNAT (100.64.0.0/10) addresses
- Mainland China mobile phone numbers
- Non-null / non-placeholder `serial:` entries in YAML config files
- Non-Douyin Android system windows or un-redacted avatar nicknames inside XML fixtures
"""

from __future__ import annotations

import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SKIP_DIRS = {
    ".git",
    "__pycache__",
    ".venv",
    "venv",
    "dist",
    "build",
    ".pytest_cache",
    ".ruff_cache",
    "data",
    "logs",
    "screenshots",
    "tmp",
}
SKIP_FILES = {"scripts/pii_check.py", "config.yaml"}
TEXT_EXTS = {".py", ".md", ".yaml", ".yml", ".toml", ".json", ".txt", ".xml", ".sh"}

PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("unix home path", re.compile(r"/(?:home|Users)/[A-Za-z0-9._-]+(?:/|\b)")),
    ("windows home path", re.compile(r"[A-Za-z]:\\Users\\[A-Za-z0-9._-]+(?:\\|\b)")),
    (
        "private LAN IPv4",
        re.compile(r"\b(?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b"),
    ),
    (
        "Tailscale CGNAT IPv4",
        re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b"),
    ),
    ("CN mobile number", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
]

SERIAL_YAML_RE = re.compile(r'^\s*serial\s*:\s*["\']?([^#\s"\']+)["\']?')
ALLOWED_SERIAL_PLACEHOLDERS = {"null", "~", "none", "<device-serial>", "<serial>"}
ALLOWED_FIXTURE_PACKAGES = {"com.ss.android.ugc.aweme", ""}
AVATAR_DESC_RE = re.compile(r"^(.+)的头像$")
REDACTED_USER_RE = re.compile(r"^<USER_\d+>$")


def _iter_repo_files() -> list[Path]:
    if (ROOT / ".git").exists():
        proc = subprocess.run(
            ["git", "-C", str(ROOT), "ls-files", "-co", "--exclude-standard", "-z"],
            capture_output=True,
            check=False,
        )
        if proc.returncode == 0:
            paths = []
            for raw in proc.stdout.decode("utf-8", errors="replace").split("\0"):
                if not raw:
                    continue
                p = ROOT / raw
                if p.is_file():
                    paths.append(p)
            return sorted(paths)

    out: list[Path] = []
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.name.endswith("_raw.xml"):
            continue
        out.append(path)
    return out


def scan_text(path: Path, rel: str, errors: list[str]) -> None:
    try:
        content = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return
    is_yaml = path.suffix.lower() in {".yaml", ".yml"}
    for lineno, line in enumerate(content.splitlines(), start=1):
        for label, pat in PATTERNS:
            m = pat.search(line)
            if m:
                errors.append(f"{rel}:{lineno}: potential {label} leak: '{m.group(0)}'")
        if is_yaml and not line.lstrip().startswith("#"):
            sm = SERIAL_YAML_RE.match(line)
            if sm and sm.group(1).lower() not in ALLOWED_SERIAL_PLACEHOLDERS:
                errors.append(
                    f"{rel}:{lineno}: hardcoded device serial '{sm.group(1)}' in YAML "
                    "(use null or <device-serial>)"
                )


def scan_xml_fixture(path: Path, rel: str, errors: list[str]) -> None:
    try:
        tree = ET.parse(path)
    except ET.ParseError as exc:
        errors.append(f"{rel}: invalid XML fixture: {exc}")
        return
    bad_pkgs: set[str] = set()
    bad_avatars: set[str] = set()
    for elem in tree.getroot().iter():
        pkg = elem.attrib.get("package", "")
        if pkg and pkg not in ALLOWED_FIXTURE_PACKAGES:
            bad_pkgs.add(pkg)
        desc = elem.attrib.get("content-desc", "")
        m = AVATAR_DESC_RE.match(desc)
        if m and not REDACTED_USER_RE.match(m.group(1)):
            bad_avatars.add(desc)
    for pkg in sorted(bad_pkgs):
        errors.append(
            f"{rel}: unsanitized non-Douyin package '{pkg}' in XML "
            "(strip non-Douyin windows before committing)"
        )
    for av in sorted(bad_avatars):
        errors.append(
            f"{rel}: un-redacted avatar nickname '{av}' in XML "
            "(run `douyin-adb ui dump --sanitize` so nicknames become <USER_N>的头像)"
        )


def main() -> int:
    errors: list[str] = []
    checked = 0
    for path in _iter_repo_files():
        rel = path.relative_to(ROOT).as_posix()
        if rel in SKIP_FILES or path.name.endswith("_raw.xml"):
            continue
        if path.suffix.lower() not in TEXT_EXTS:
            continue
        checked += 1
        scan_text(path, rel, errors)
        if path.suffix.lower() == ".xml":
            scan_xml_fixture(path, rel, errors)

    if errors:
        sys.stderr.write("pii_check FAILED:\n")
        for err in errors:
            sys.stderr.write(f"  - {err}\n")
        return 1

    print(f"pii_check OK ({checked} files scanned)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
