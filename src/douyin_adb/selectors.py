"""Package-bundled versioned selector loading and pure XML AST matching."""

from __future__ import annotations

import copy
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from importlib import resources
from typing import Any

import yaml

from .runtime import InvalidArgsError

_BOUNDS_RE = re.compile(r"^\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]$")
_SAFE_PROFILE_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_SUPPORTED_BY = frozenset(
    {"id", "desc", "desc_contains", "desc_regex", "text", "text_contains", "text_regex"}
)
_EXTRA_PREDICATES = frozenset(
    {
        "id",
        "class",
        "desc",
        "desc_contains",
        "desc_regex",
        "text",
        "text_contains",
        "text_regex",
        "clickable",
        "checked",
        "selected",
    }
)


@dataclass(frozen=True)
class Bounds:
    x1: int
    y1: int
    x2: int
    y2: int

    @property
    def width(self) -> int:
        return max(0, self.x2 - self.x1)

    @property
    def height(self) -> int:
        return max(0, self.y2 - self.y1)

    @property
    def center(self) -> tuple[int, int]:
        return ((self.x1 + self.x2) // 2, (self.y1 + self.y2) // 2)

    @property
    def is_empty(self) -> bool:
        return self.x2 <= self.x1 or self.y2 <= self.y1

    def to_list(self) -> list[int]:
        return [self.x1, self.y1, self.x2, self.y2]


def parse_bounds(raw: str | None) -> Bounds:
    """Parse Android UIAutomator bounds string `[x1,y1][x2,y2]`."""
    if not raw:
        return Bounds(0, 0, 0, 0)
    m = _BOUNDS_RE.match(raw.strip())
    if not m:
        return Bounds(0, 0, 0, 0)
    return Bounds(int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)))


@dataclass
class UiNode:
    tag: str
    index: int
    text: str
    resource_id: str
    class_name: str
    package: str
    content_desc: str
    clickable: bool
    enabled: bool
    checked: bool
    selected: bool
    visible_to_user: bool
    bounds: Bounds
    hint: str = ""
    children: list[UiNode] = field(default_factory=list)
    parent: UiNode | None = field(default=None, repr=False, compare=False)

    def iter_nodes(self) -> Iterator[UiNode]:
        """Pre-order traversal starting at self."""
        yield self
        for child in self.children:
            yield from child.iter_nodes()

    def iter_descendants(self) -> Iterator[UiNode]:
        """Pre-order traversal of strict descendants."""
        for child in self.children:
            yield from child.iter_nodes()


def deep_merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    """Recursively merge dicts; lists and scalars in override replace base directly."""
    merged: dict[str, Any] = copy.deepcopy(dict(base))
    for key, val in override.items():
        if key in merged and isinstance(merged[key], dict) and isinstance(val, Mapping):
            merged[key] = deep_merge(merged[key], val)
        else:
            merged[key] = copy.deepcopy(val)
    return merged


def _normalize_profile_filename(name: str) -> str:
    cleaned = name.strip()
    if not cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise InvalidArgsError(f"Invalid selector profile name: {name!r}")
    if not cleaned.endswith(".yaml"):
        cleaned = f"{cleaned}.yaml"
    if not _SAFE_PROFILE_RE.match(cleaned):
        raise InvalidArgsError(f"Invalid selector profile name: {name!r}")
    return cleaned


def _read_profile_yaml(filename: str) -> dict[str, Any]:
    ref = resources.files("douyin_adb").joinpath("selector_profiles", filename)
    if not ref.is_file():
        raise InvalidArgsError(f"Selector profile not found: {filename}")
    try:
        parsed = yaml.safe_load(ref.read_text(encoding="utf-8"))
    except Exception as exc:
        raise InvalidArgsError(f"Invalid YAML in selector profile {filename}: {exc}") from exc
    if not isinstance(parsed, dict):
        raise InvalidArgsError(f"Selector profile {filename} must be a YAML mapping")
    return parsed


def _load_merged_yaml(filename: str, seen: set[str]) -> dict[str, Any]:
    if filename in seen:
        raise InvalidArgsError(f"Cyclic extends detected in selector profile: {filename}")
    seen.add(filename)
    data = _read_profile_yaml(filename)
    parent_ref = data.get("extends")
    if parent_ref:
        parent_file = _normalize_profile_filename(str(parent_ref))
        parent_data = _load_merged_yaml(parent_file, seen)
        return deep_merge(parent_data, data)
    return data


def _match_predicate(node: UiNode, key: str, value: Any) -> bool:
    if key == "id":
        return node.resource_id == str(value)
    if key == "class":
        return node.class_name == str(value)
    if key == "desc":
        return node.content_desc == str(value)
    if key == "desc_contains":
        return str(value) in node.content_desc
    if key == "desc_regex":
        return re.search(str(value), node.content_desc) is not None
    if key == "text":
        return node.text == str(value)
    if key == "text_contains":
        return str(value) in node.text
    if key == "text_regex":
        return re.search(str(value), node.text) is not None
    if key == "clickable":
        return node.clickable is bool(value)
    if key == "checked":
        return node.checked is bool(value)
    if key == "selected":
        return node.selected is bool(value)
    raise InvalidArgsError(f"Unsupported selector predicate: {key!r}")


def _in_region(bounds: Bounds, region: Sequence[float], screen_size: tuple[int, int]) -> bool:
    width, height = screen_size
    if width <= 0 or height <= 0 or bounds.is_empty:
        return False
    if len(region) != 4:
        raise InvalidArgsError(f"Selector region must have 4 floats, got {region!r}")
    rx1, ry1, rx2, ry2 = (float(v) for v in region)
    cx, cy = bounds.center
    nx = cx / width
    ny = cy / height
    return rx1 <= nx <= rx2 and ry1 <= ny <= ry2


def match_node(
    node: UiNode,
    rule: Mapping[str, Any],
    screen_size: tuple[int, int],
    *,
    include_empty: bool = False,
) -> bool:
    """Return True if a pure UiNode matches a selector rule dict."""
    if not include_empty and node.bounds.is_empty:
        return False

    by = rule.get("by")
    if by is not None:
        by_str = str(by)
        if by_str not in _SUPPORTED_BY:
            raise InvalidArgsError(f"Unsupported selector 'by' type: {by_str!r}")
        if "value" not in rule:
            raise InvalidArgsError(f"Selector rule with by={by_str!r} missing 'value'")
        if not _match_predicate(node, by_str, rule["value"]):
            return False

    for key, val in rule.items():
        if key in {"by", "value", "region"}:
            continue
        if key not in _EXTRA_PREDICATES:
            raise InvalidArgsError(f"Unsupported selector rule key: {key!r}")
        if not _match_predicate(node, key, val):
            return False

    region = rule.get("region")
    if region is not None and not _in_region(node.bounds, region, screen_size):
        return False

    return True


def _iter_visible_tree(node: UiNode, *, include_empty: bool) -> Iterator[UiNode]:
    if node.tag == "hierarchy":
        for child in node.children:
            yield from _iter_visible_tree(child, include_empty=include_empty)
        return
    if not include_empty and (not node.visible_to_user or node.bounds.is_empty):
        return
    yield node
    for child in node.children:
        yield from _iter_visible_tree(child, include_empty=include_empty)


def _iter_candidates(nodes: UiNode | Iterable[UiNode], *, include_empty: bool = False) -> list[UiNode]:
    if isinstance(nodes, UiNode):
        return list(_iter_visible_tree(nodes, include_empty=include_empty))
    if include_empty:
        return list(nodes)
    return [n for n in nodes if n.visible_to_user and not n.bounds.is_empty]


def find_all(
    nodes: UiNode | Iterable[UiNode],
    rules: Sequence[Mapping[str, Any]],
    screen_size: tuple[int, int],
    *,
    include_empty: bool = False,
) -> list[UiNode]:
    """Evaluate a prioritized rule chain and return all matches for the first matching rule."""
    pool = _iter_candidates(nodes, include_empty=include_empty)
    for rule in rules:
        hits = [
            node
            for node in pool
            if node.tag != "hierarchy" and match_node(node, rule, screen_size, include_empty=include_empty)
        ]
        if hits:
            return hits
    return []


def find_first(
    nodes: UiNode | Iterable[UiNode],
    rules: Sequence[Mapping[str, Any]],
    screen_size: tuple[int, int],
    *,
    include_empty: bool = False,
) -> UiNode | None:
    """Return the first matching node from the highest-priority matching rule."""
    pool = _iter_candidates(nodes, include_empty=include_empty)
    for rule in rules:
        for node in pool:
            if node.tag != "hierarchy" and match_node(
                node, rule, screen_size, include_empty=include_empty
            ):
                return node
    return None


def _collect_rule_literals(obj: Any, out: set[str]) -> None:
    if isinstance(obj, Mapping):
        by = obj.get("by")
        if by in {"desc", "desc_contains", "text", "text_contains"}:
            val = obj.get("value")
            if isinstance(val, str) and val:
                out.add(val)
        for pred in ("text", "text_contains", "desc", "desc_contains"):
            val = obj.get(pred)
            if isinstance(val, str) and val:
                out.add(val)
        for key, val in obj.items():
            if key in {"package", "app_version", "extends", "name", "by", "value", "class", "id"}:
                continue
            if str(key).endswith("_regex"):
                continue
            if key in {"match_any", "keywords", "live_keywords", "ad_keywords"} and isinstance(val, list):
                for item in val:
                    if isinstance(item, str) and item:
                        out.add(item)
            elif key == "notify_row_text" and isinstance(val, str) and val:
                out.add(val)
            else:
                _collect_rule_literals(val, out)
    elif isinstance(obj, list):
        for item in obj:
            _collect_rule_literals(item, out)


@dataclass(frozen=True)
class SelectorProfile:
    """Loaded and merged selector profile for a Douyin version."""

    name: str
    data: dict[str, Any]

    @property
    def package(self) -> str:
        return str(self.data.get("package", "com.ss.android.ugc.aweme"))

    @property
    def app_version(self) -> str | None:
        ver = self.data.get("app_version")
        return str(ver) if ver is not None else None

    def get(self, path: str, default: Any = None) -> Any:
        cur: Any = self.data
        for part in path.split("."):
            if not isinstance(cur, Mapping) or part not in cur:
                return default
            cur = cur[part]
        return cur

    def rules(self, path: str) -> list[dict[str, Any]]:
        raw = self.get(path)
        if not isinstance(raw, list):
            raise InvalidArgsError(f"Selector rule list not found at {path!r}")
        return list(raw)

    def find_all(
        self,
        nodes: UiNode | Iterable[UiNode],
        path_or_rules: str | Sequence[Mapping[str, Any]],
        screen_size: tuple[int, int],
        *,
        include_empty: bool = False,
    ) -> list[UiNode]:
        rule_list = self.rules(path_or_rules) if isinstance(path_or_rules, str) else path_or_rules
        return find_all(nodes, rule_list, screen_size, include_empty=include_empty)

    def find_first(
        self,
        nodes: UiNode | Iterable[UiNode],
        path_or_rules: str | Sequence[Mapping[str, Any]],
        screen_size: tuple[int, int],
        *,
        include_empty: bool = False,
    ) -> UiNode | None:
        rule_list = self.rules(path_or_rules) if isinstance(path_or_rules, str) else path_or_rules
        return find_first(nodes, rule_list, screen_size, include_empty=include_empty)

    def bottom_nav_slots(
        self,
        nodes: UiNode | Iterable[UiNode],
        screen_size: tuple[int, int],
    ) -> dict[str, Bounds]:
        """Derive equal-width bottom tab slot bounds from the center shoot anchor."""
        anchor = self.find_first(nodes, "bottom_nav.anchor", screen_size)
        if anchor is None:
            return {}
        width, height = screen_size
        if width <= 0 or height <= 0:
            return {}
        slots_count = int(self.get("bottom_nav.slots", 5))
        slot_index = self.get("bottom_nav.slot_index", {})
        if slots_count <= 0 or not isinstance(slot_index, Mapping):
            return {}

        y1 = max(0, min(anchor.bounds.y1, height))
        y2 = max(y1, min(anchor.bounds.y2, height))
        if y2 <= y1:
            return {}
        slot_w = width / slots_count
        out: dict[str, Bounds] = {}
        for tab_name, idx in slot_index.items():
            i = int(idx)
            x1 = round(i * slot_w)
            x2 = round((i + 1) * slot_w)
            out[str(tab_name)] = Bounds(x1, y1, x2, y2)
        return out

    def ui_literals(self) -> frozenset[str]:
        """Extract all fixed UI literals defined in this selector profile."""
        out: set[str] = set()
        _collect_rule_literals(self.data, out)
        return frozenset(out)


def load_profile(name: str = "v41") -> SelectorProfile:
    """Load a packaged selector profile (resolving `extends` chains)."""
    filename = _normalize_profile_filename(name)
    merged = _load_merged_yaml(filename, seen=set())
    stem = filename[:-5] if filename.endswith(".yaml") else filename
    return SelectorProfile(name=stem, data=merged)
