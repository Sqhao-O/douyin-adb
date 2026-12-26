#!/usr/bin/env python3
"""Static architecture gate for douyin-adb (stdlib-only, Python 3.10+).

Enforces the hard invariants documented in AGENTS.md:
1. Core dependency minimalism in pyproject.toml (no OCR/ML/browser bloat).
2. Strict unidirectional module layering (both external & intra-package imports):
   - Deviceless modules (parser, selectors, runtime, audio) cannot import device/features/CLI.
   - Only device.py may import uiautomator2 / adbutils, and device.py cannot import features/CLI.
3. Clean stdout contract (no print(), sys.stdout.write, pprint, StreamHandler(sys.stdout)
   outside cli.py / mcp_server.py).
4. Zero shell-invoking subprocesses across src/, scripts/, tests/, contrib/.
5. Valid selector profiles & zero obfuscated short Douyin resource-ids in base.yaml.
6. Lightweight module count guard inside src/douyin_adb/.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG_DIR = ROOT / "src" / "douyin_adb"
PROFILES_DIR = PKG_DIR / "selector_profiles"
BASE_SELECTOR = PROFILES_DIR / "base.yaml"
PYPROJECT = ROOT / "pyproject.toml"

ALLOWED_CORE_DEPS = {"uiautomator2", "pyyaml"}
FORBIDDEN_IMPORTS = {
    "paddleocr",
    "rapidocr_onnxruntime",
    "easyocr",
    "pytesseract",
    "torch",
    "tensorflow",
    "cv2",
    "playwright",
    "selenium",
}
DEVICE_ONLY_IMPORTS = {"uiautomator2", "adbutils"}
DEVICELESS_MODULES = {"parser.py", "selectors.py", "runtime.py", "audio.py"}
HIGHER_MODULES = {"device", "pages", "dm", "feed", "explore", "doctor", "cli", "mcp_server"}
DEVICE_FORBIDDEN_INTERNAL = {"pages", "dm", "feed", "explore", "doctor", "cli", "mcp_server"}
PRINT_ALLOWED_MODULES = {"cli.py", "mcp_server.py"}
MAX_CORE_MODULES = 14

# Matches obfuscated 1..4-char resource-ids like `com.ss.android.ugc.aweme:id/vvx` or `id/mpb`.
OBFUSCATED_ID_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:com\.ss\.android\.ugc\.aweme:)?id/([A-Za-z0-9_-]{1,4})(?![A-Za-z0-9_-])"
)
UNOBFUSCATED_SHORT_IDS: set[str] = set()


def parse_pyproject_dependencies(text: str) -> list[str]:
    try:
        import tomllib  # Python 3.11+

        data = tomllib.loads(text)
        return list(data.get("project", {}).get("dependencies", []))
    except ModuleNotFoundError:
        pass

    # Python 3.10 fallback: isolate [project] section first, then parse balanced [...] array.
    in_project = False
    section_lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and not stripped.startswith("[["):
            if stripped == "[project]":
                in_project = True
                continue
            if in_project:
                break
        if in_project:
            section_lines.append(line)

    section_text = "\n".join(section_lines)
    m = re.search(r"(?m)^\s*dependencies\s*=\s*\[", section_text)
    if not m:
        return []
    pos = m.end()
    depth = 1
    in_str: str | None = None
    buf: list[str] = []
    while pos < len(section_text) and depth > 0:
        ch = section_text[pos]
        if in_str:
            if ch == "\\" and pos + 1 < len(section_text):
                buf.append(ch)
                buf.append(section_text[pos + 1])
                pos += 2
                continue
            if ch == in_str:
                in_str = None
        else:
            if ch in ('"', "'"):
                in_str = ch
            elif ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    break
        buf.append(ch)
        pos += 1
    items = re.findall(r'"([^"]+)"|\'([^\']+)\'', "".join(buf))
    return [a or b for a, b in items]


def check_pyproject(errors: list[str]) -> None:
    if not PYPROJECT.exists():
        errors.append("Missing pyproject.toml")
        return
    deps = parse_pyproject_dependencies(PYPROJECT.read_text(encoding="utf-8"))
    for raw in deps:
        pkg = re.split(r"[<>=!~;\s\[]", raw.strip(), maxsplit=1)[0].lower()
        if not pkg:
            continue
        if pkg not in ALLOWED_CORE_DEPS:
            errors.append(
                f"pyproject.toml: unexpected core dependency '{raw}' "
                f"(allowed core deps: {sorted(ALLOWED_CORE_DEPS)}; move extras to optional-dependencies)"
            )


def _extract_imports(tree: ast.AST) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """Return (external_roots, internal_douyin_adb_submodules)."""
    external: list[tuple[int, str]] = []
    internal: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                external.append((node.lineno, parts[0]))
                if parts[0] == "douyin_adb" and len(parts) > 1:
                    internal.append((node.lineno, parts[1]))
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                parts = node.module.split(".")
                external.append((node.lineno, parts[0]))
                if parts[0] == "douyin_adb":
                    if len(parts) > 1:
                        internal.append((node.lineno, parts[1]))
                    else:
                        for alias in node.names:
                            internal.append((node.lineno, alias.name.split(".")[0]))
            elif node.level > 0:
                if node.module:
                    internal.append((node.lineno, node.module.split(".")[0]))
                else:
                    for alias in node.names:
                        internal.append((node.lineno, alias.name.split(".")[0]))
    return external, internal


def _attr_chain(expr: ast.expr) -> str | None:
    parts: list[str] = []
    cur: ast.expr | None = expr
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return None


def _is_stdout_expr(expr: ast.expr) -> bool:
    return _attr_chain(expr) in {"sys.stdout", "stdout"}


def check_python_file(path: Path, is_pkg: bool, errors: list[str]) -> None:
    rel = path.relative_to(ROOT)
    src = path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(src, filename=str(rel))
    except SyntaxError as exc:
        errors.append(f"{rel}:{exc.lineno}: syntax error: {exc.msg}")
        return

    external, internal = _extract_imports(tree)
    for lineno, mod in external:
        if mod in FORBIDDEN_IMPORTS:
            errors.append(f"{rel}:{lineno}: forbidden heavy dependency import '{mod}'")
        if is_pkg and mod in DEVICE_ONLY_IMPORTS and path.name != "device.py":
            errors.append(
                f"{rel}:{lineno}: layering violation — '{mod}' may ONLY be imported in device.py"
            )

    if is_pkg:
        for lineno, sub in internal:
            if path.name in DEVICELESS_MODULES and sub in HIGHER_MODULES:
                errors.append(
                    f"{rel}:{lineno}: layering violation — deviceless module '{path.name}' "
                    f"cannot import '{sub}'"
                )
            elif path.name == "device.py" and sub in DEVICE_FORBIDDEN_INTERNAL:
                errors.append(
                    f"{rel}:{lineno}: layering violation — device.py cannot import '{sub}'"
                )

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        chain = _attr_chain(node.func)

        # Clean stdout contract inside library modules.
        if is_pkg and path.name not in PRINT_ALLOWED_MODULES:
            if chain in {"print", "builtins.print", "pprint", "pprint.pprint"}:
                errors.append(
                    f"{rel}:{node.lineno}: '{chain}()' forbidden in library module "
                    "(use logging to stderr; only cli.py writes stdout)"
                )
            elif chain in {"sys.stdout.write", "sys.stdout.writelines"}:
                errors.append(
                    f"{rel}:{node.lineno}: direct stdout write '{chain}()' forbidden in library module"
                )
            elif chain and chain.endswith("StreamHandler"):
                if any(_is_stdout_expr(a) for a in node.args) or any(
                    kw.arg == "stream" and _is_stdout_expr(kw.value) for kw in node.keywords
                ):
                    errors.append(
                        f"{rel}:{node.lineno}: StreamHandler(sys.stdout) forbidden in library module"
                    )

        # Ban shell execution everywhere (except string-only test assertions).
        if chain in {"os.system", "os.popen", "asyncio.create_subprocess_shell", "create_subprocess_shell"}:
            errors.append(f"{rel}:{node.lineno}: shell execution via '{chain}()' is forbidden")
        for kw in node.keywords:
            if kw.arg == "shell":
                if not (isinstance(kw.value, ast.Constant) and kw.value.value is False):
                    errors.append(
                        f"{rel}:{node.lineno}: subprocess shell= must be omitted or literal False"
                    )


def _walk_yaml_strings(obj: object, prefix: str = "") -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.extend(_walk_yaml_strings(v, f"{prefix}.{k}" if prefix else str(k)))
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            out.extend(_walk_yaml_strings(item, f"{prefix}[{i}]"))
    elif isinstance(obj, str):
        out.append((prefix, obj))
    return out


def check_selectors(errors: list[str]) -> None:
    if not BASE_SELECTOR.exists():
        errors.append("Missing src/douyin_adb/selector_profiles/base.yaml")
        return

    # Guard against module/package name collision (`selectors.py` vs `selectors/`).
    if (PKG_DIR / "selectors").is_dir():
        errors.append(
            "Directory src/douyin_adb/selectors/ collides with module selectors.py; "
            "keep YAML profiles in src/douyin_adb/selector_profiles/"
        )

    yaml_files = sorted(PROFILES_DIR.glob("*.yaml"))
    try:
        import yaml  # Optional in bare stdlib runs; installed in CI & dev venvs.
    except ModuleNotFoundError:
        yaml = None

    if yaml is not None:
        for yf in yaml_files:
            rel = yf.relative_to(ROOT)
            try:
                parsed = yaml.safe_load(yf.read_text(encoding="utf-8"))
            except Exception as exc:
                errors.append(f"{rel}: invalid YAML: {exc}")
                continue
            if yf == BASE_SELECTOR:
                for key_path, val in _walk_yaml_strings(parsed):
                    for m in OBFUSCATED_ID_RE.finditer(val):
                        short_id = m.group(1)
                        if short_id not in UNOBFUSCATED_SHORT_IDS:
                            errors.append(
                                f"{rel} ({key_path}): obfuscated short resource-id "
                                f"'id/{short_id}' is forbidden in base.yaml"
                            )
    else:
        for lineno, line in enumerate(BASE_SELECTOR.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = line.lstrip()
            if stripped.startswith("#"):
                continue
            for m in OBFUSCATED_ID_RE.finditer(line):
                short_id = m.group(1)
                if short_id not in UNOBFUSCATED_SHORT_IDS:
                    errors.append(
                        f"src/douyin_adb/selector_profiles/base.yaml:{lineno}: obfuscated short "
                        f"resource-id 'id/{short_id}' is forbidden in base.yaml"
                    )


def main() -> int:
    errors: list[str] = []
    check_pyproject(errors)
    check_selectors(errors)

    pkg_files = sorted(p for p in PKG_DIR.rglob("*.py") if "__pycache__" not in p.parts)
    non_init = [p for p in pkg_files if p.name != "__init__.py"]
    if len(non_init) > MAX_CORE_MODULES:
        errors.append(
            f"Lightweight module budget exceeded: {len(non_init)} modules in src/douyin_adb/ "
            f"(max {MAX_CORE_MODULES})"
        )

    for p in pkg_files:
        check_python_file(p, is_pkg=True, errors=errors)

    for extra_dir in (ROOT / "scripts", ROOT / "tests", ROOT / "contrib"):
        if extra_dir.exists():
            for p in sorted(extra_dir.rglob("*.py")):
                if "__pycache__" not in p.parts:
                    check_python_file(p, is_pkg=False, errors=errors)

    if errors:
        sys.stderr.write("arch_guard FAILED:\n")
        for err in errors:
            sys.stderr.write(f"  - {err}\n")
        return 1

    print(f"arch_guard OK ({len(pkg_files)} package files checked)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
