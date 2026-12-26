"""Pure XML AST parser: foreground cropping, page classification, DM parsing, and allowlist sanitizer."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from .runtime import UiError
from .selectors import Bounds, SelectorProfile, UiNode, load_profile, parse_bounds

_TIMESTAMP_RE = re.compile(
    r"^(?:\d{1,2}:\d{2}|(?:刚刚|昨天|前天)(?:\s*\d{1,2}:\d{2})?|\d{1,2}\s*(?:分钟|小时|天)前"
    r"|星期[一二三四五六日天]|\d{1,2}-\d{1,2}(?:\s*\d{1,2}:\d{2})?"
    r"|\d{4}[-年]\d{1,2}[-月]\d{1,2}日?(?:\s*\d{1,2}:\d{2})?)$"
)
# Bare digits capped at 1..4 chars so 5-6 digit OTPs/PINs are never preserved verbatim.
_SAFE_SHORT_NUM_RE = re.compile(r"^(?:\d{1,4}\+?|\d{1,6}(?:\.\d+)?[万wW]\+?)$")
_VOICE_BUBBLE_RE = re.compile(r"^(\d+)\s*秒的语音消息(?:[,，]\s*按钮)?$")
_UNREAD_TEXT_RE = re.compile(r"^(?:未读(\d+)条消息|(\d+)条未读)$")
_UNREAD_SEARCH_RE = re.compile(r"未读(\d+)条消息|(\d+)条未读")
_AVATAR_RE = re.compile(r"^(.+)的头像$")
_COMMENTS_HEADER_RE = re.compile(r"^(?:\d{1,6}(?:\.\d+)?[万wW]?\s*条评论|评论\s*\d{1,6}(?:\.\d+)?[万wW]?)$")
_GROUP_TITLE_RE = re.compile(r"^(.+?)\s*[\(（](\d{1,4})[\)）]$")
_FEED_ACTION_DESC_RE = re.compile(
    r"^(?:(?:未选中|已选中|未|已)[,，]?)?(?:点赞|喜欢|评论|收藏|分享)(?:[,，]?(?:已选中|未选中|喜欢|点赞|评论|收藏|分享))*"
    r"\s*\d{0,6}(?:\.\d+)?[万wW]?(?:[,，]?\s*按钮)?$"
)
_HEADER_SUBTITLE_RE = re.compile(
    r"^(?:在线|离线|刚刚活跃|正在输入\.{0,3}|\d+\s*(?:分钟|小时|天)前活跃|语音通话|视频通话)$"
)
_SYSTEM_NOTICE_KEYWORDS = (
    "已经成为好友", "开始聊天", "撤回了一条消息", "拍了拍", "以上是打招呼",
    "对方已开启", "消息已发出", "邀请你加入群聊", "加入了群聊",
)
_QUICK_ACTION_LABELS = frozenset(
    {"晚上好", "早上好", "中午好", "比心", "赞", "打招呼", "打个招呼", "续火花", "发消息", "回赞", "拍一拍"}
)
_RECEIPT_LABELS = frozenset({"已读", "未读", "已送达", "全部已读"})
_READ_COUNT_RE = re.compile(r"^\d{1,3}人已读$")
_BACK_UNREAD_BADGE_RE = re.compile(r"^\d{1,3}\+?$")
_COMMENT_INPUT_HINTS = ("善语结善缘", "发条评论", "有爱评论", "留下你的精彩评论", "期待你的评论")
_EXTRA_UI_LITERALS = frozenset(
    {
        "首页", "朋友", "消息", "我", "推荐", "关注", "粉丝", "获赞", "编辑资料",
        "按住 说话", "按住说话", "发消息...", "发消息…", "发消息", "发送消息", "发送", "返回",
        "更多", "搜索", "关闭", "取消", "确定", "完成", "删除", "文本", "语音",
        "表情", "动画表情", "更多面板", "图片", "视频", "在线", "刚刚活跃",
        "发送失败", "重新发送", "互动消息", "未读", "已读", "已送达", "全部已读", "晚上好",
        "比心", "赞", "打招呼", "打个招呼", "续火花", "拍摄，按钮", "未成年人模式", "不再提醒",
    }
)
_SAFE_STRUCTURAL_ATTRS = frozenset(
    {
        "index", "text", "resource-id", "class", "package", "content-desc",
        "checkable", "checked", "clickable", "enabled", "focusable", "focused",
        "scrollable", "long-clickable", "password", "selected", "visible-to-user",
        "bounds", "drawing-order", "hint", "rotation",
    }
)


@dataclass
class ScreenState:
    page: str
    screen_size: tuple[int, int]
    fg_root: UiNode
    raw_root: UiNode
    risk_signals: list[str]
    benign_modal: str | None
    dismiss_node: UiNode | None
    bottom_nav: dict[str, Bounds]
    xml: str


@dataclass(frozen=True)
class ConversationItem:
    index: int
    name: str
    preview: str
    time_text: str
    unread_count: int
    has_unread: bool
    is_notify: bool
    row_bounds: Bounds
    safe_tap_bounds: Bounds
    safe_tap: tuple[int, int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "name": self.name,
            "preview": self.preview,
            "time_text": self.time_text,
            "unread_count": self.unread_count,
            "has_unread": self.has_unread,
            "is_notify": self.is_notify,
            "row_bounds": self.row_bounds.to_list(),
            "safe_tap": list(self.safe_tap),
        }


@dataclass(frozen=True)
class ChatMessage:
    index: int
    sender: str
    is_self: bool
    type: str
    content: str
    duration_sec: int | None
    timestamp: str | None
    bounds: Bounds
    has_error: bool = False
    local_transcript: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "index": self.index,
            "sender": self.sender,
            "is_self": self.is_self,
            "type": self.type,
            "content": self.content,
            "duration_sec": self.duration_sec,
            "timestamp": self.timestamp,
            "has_error": self.has_error,
        }
        if self.local_transcript is not None:
            out["local_transcript"] = self.local_transcript
        return out


def _as_bool(raw: str | None, *, default: bool = False) -> bool:
    return default if raw is None else raw.strip().lower() == "true"


def _build_node(elem: ET.Element, parent: UiNode | None = None) -> UiNode:
    try:
        idx = int(elem.attrib.get("index", "0"))
    except ValueError:
        idx = 0
    node = UiNode(
        tag=elem.tag,
        index=idx,
        text=elem.attrib.get("text", ""),
        resource_id=elem.attrib.get("resource-id", ""),
        class_name=elem.attrib.get("class", ""),
        package=elem.attrib.get("package", ""),
        content_desc=elem.attrib.get("content-desc", ""),
        clickable=_as_bool(elem.attrib.get("clickable")),
        enabled=_as_bool(elem.attrib.get("enabled"), default=True),
        checked=_as_bool(elem.attrib.get("checked")),
        selected=_as_bool(elem.attrib.get("selected")),
        visible_to_user=_as_bool(elem.attrib.get("visible-to-user"), default=True),
        bounds=parse_bounds(elem.attrib.get("bounds")),
        hint=elem.attrib.get("hint", ""),
        parent=parent,
    )
    for child_el in elem:
        node.children.append(_build_node(child_el, parent=node))
    return node


def parse_xml(xml_str: str) -> UiNode:
    """Parse a UIAutomator XML hierarchy string into a pure UiNode AST."""
    if not xml_str or not xml_str.strip():
        raise UiError("Empty XML hierarchy")
    try:
        root_el = ET.fromstring(xml_str)
    except ET.ParseError as exc:
        raise UiError(f"Malformed XML hierarchy: {exc}") from exc
    return _build_node(root_el, parent=None)


def iter_visible_nodes(root: UiNode) -> Iterator[UiNode]:
    """Yield non-empty visible `<node>` elements, skipping clipped `[0,0][0,0]` subtrees."""
    if root.tag == "hierarchy":
        for child in root.children:
            yield from iter_visible_nodes(child)
        return
    if root.bounds.is_empty or not root.visible_to_user:
        return
    yield root
    for child in root.children:
        yield from iter_visible_nodes(child)


def _has_meaningful_content(node: UiNode) -> bool:
    """True only when a subtree contains visible text, content-desc, clickable, or EditText widgets."""
    for item in iter_visible_nodes(node):
        if item.text or item.content_desc or item.clickable or item.class_name.endswith("EditText"):
            return True
    return False


def infer_screen_size(
    root: UiNode,
    *,
    package: str = "com.ss.android.ugc.aweme",
    fallback: tuple[int, int] = (1080, 1920),
) -> tuple[int, int]:
    """Infer `(width, height)` from top-level window/content frames (ignoring offscreen pager items)."""
    candidates: list[tuple[int, int]] = []
    top_nodes = root.children if root.tag == "hierarchy" else [root]
    for win in top_nodes:
        if package and win.package and win.package != package:
            continue
        if not win.bounds.is_empty and win.bounds.x1 == 0 and win.bounds.y1 == 0:
            candidates.append((win.bounds.x2, win.bounds.y2))
        for sub in win.iter_descendants():
            if sub.resource_id == "android:id/content" and not sub.bounds.is_empty:
                candidates.append((sub.bounds.x2, sub.bounds.y2))
                break
    if candidates:
        return max(candidates, key=lambda pair: pair[0] * pair[1])

    max_x = max_y = 0
    for node in iter_visible_nodes(root):
        max_x = max(max_x, node.bounds.x2)
        max_y = max(max_y, node.bounds.y2)
    return (max_x, max_y) if (max_x > 0 and max_y > 0) else fallback


def _contains_package(node: UiNode, package: str) -> bool:
    return any(item.package == package for item in node.iter_nodes())


def _is_fullscreen(bounds: Bounds, width: int, height: int) -> bool:
    return not bounds.is_empty and bounds.width >= 0.85 * width and bounds.height >= 0.70 * height


_PERMISSION_DIALOG_PKGS = frozenset(
    {
        "com.android.packageinstaller",
        "com.google.android.packageinstaller",
        "com.android.permissioncontroller",
        "com.google.android.permissioncontroller",
    }
)


def extract_foreground_root(
    root: UiNode,
    screen_size: tuple[int, int],
    *,
    package: str = "com.ss.android.ugc.aweme",
) -> UiNode:
    """Isolate the topmost Z-order non-empty full-screen subtree under `android:id/content`."""
    width, height = screen_size
    target = root
    window_overlays: list[UiNode] = []

    if root.tag == "hierarchy" and root.children:
        perm_windows = [
            ch for ch in root.children
            if (ch.package in _PERMISSION_DIALOG_PKGS or any(ch_n.package in _PERMISSION_DIALOG_PKGS for ch_n in ch.iter_nodes()))
            and _has_meaningful_content(ch)
        ]
        pkg_windows = [
            ch for ch in root.children
            if ch.package == package or (not ch.package and _contains_package(ch, package))
        ]
        pool = pkg_windows or root.children
        fs_win_idx: int | None = None
        for idx in range(len(pool) - 1, -1, -1):
            win = pool[idx]
            if _is_fullscreen(win.bounds, width, height) and _has_meaningful_content(win):
                fs_win_idx = idx
                break
        if fs_win_idx is not None:
            target = pool[fs_win_idx]
            window_overlays = [
                w for w in pool[fs_win_idx + 1 :] if not w.bounds.is_empty and _has_meaningful_content(w)
            ]
        else:
            non_empty = [
                (i, w) for i, w in enumerate(pool) if not w.bounds.is_empty and _has_meaningful_content(w)
            ]
            if non_empty:
                best_idx, target = max(
                    non_empty,
                    key=lambda pair: (pair[1].bounds.width * pair[1].bounds.height, pair[0]),
                )
                window_overlays = [
                    w for i, w in non_empty if i > best_idx
                ]
        for pw in perm_windows:
            if pw is not target and pw not in window_overlays:
                window_overlays.append(pw)

    content_node = next(
        (n for n in target.iter_nodes() if n.resource_id == "android:id/content" and not n.bounds.is_empty),
        None,
    )

    primary = target
    content_overlays: list[UiNode] = []
    if content_node is not None and content_node.children:
        full_idx: int | None = None
        for idx in range(len(content_node.children) - 1, -1, -1):
            ch = content_node.children[idx]
            if ch.visible_to_user and _is_fullscreen(ch.bounds, width, height) and _has_meaningful_content(ch):
                full_idx = idx
                break
        if full_idx is not None:
            primary = content_node.children[full_idx]
            content_overlays = [
                sib for sib in content_node.children[full_idx + 1 :]
                if not sib.bounds.is_empty and sib.visible_to_user and _has_meaningful_content(sib)
            ]
        else:
            primary = content_node

    all_overlays = [*content_overlays, *window_overlays]
    if not all_overlays:
        return primary

    return UiNode(
        tag="hierarchy",
        index=0,
        text="",
        resource_id="",
        class_name="",
        package=package,
        content_desc="",
        clickable=False,
        enabled=True,
        checked=False,
        selected=False,
        visible_to_user=True,
        bounds=Bounds(0, 0, width, height),
        children=[primary, *all_overlays],
    )


def detect_risk_signals(fg_root: UiNode, profile: SelectorProfile) -> list[str]:
    keywords = [str(k) for k in (profile.get("risk_signals.keywords") or []) if k]
    hits: list[str] = []
    seen: set[str] = set()
    for node in iter_visible_nodes(fg_root):
        haystack = f"{node.text} {node.content_desc}"
        if not haystack.strip():
            continue
        for kw in keywords:
            if kw in haystack and kw not in seen:
                seen.add(kw)
                hits.append(kw)
    return hits


def detect_benign_modal(
    fg_root: UiNode,
    screen_size: tuple[int, int],
    profile: SelectorProfile,
) -> tuple[str | None, UiNode | None]:
    modals = profile.get("benign_modals") or []
    visible = list(iter_visible_nodes(fg_root))
    all_text = [f"{n.text} {n.content_desc}" for n in visible if n.text or n.content_desc]
    for modal in modals:
        if not isinstance(modal, dict):
            continue
        triggers = [str(t) for t in (modal.get("match_any") or []) if t]
        if any(trig in chunk for trig in triggers for chunk in all_text):
            dismiss_rules = modal.get("dismiss") or []
            dismiss = profile.find_first(visible, dismiss_rules, screen_size) if dismiss_rules else None
            # Avoid false-positive hijacking of normal captions/messages when no dismiss button exists.
            if dismiss_rules and dismiss is None:
                continue
            return str(modal.get("name", "benign_modal")), dismiss
    return None, None


def classify_page(
    fg_root: UiNode,
    screen_size: tuple[int, int],
    profile: SelectorProfile,
) -> str:
    """Classify the foreground screen with overlay-first priority."""
    if detect_risk_signals(fg_root, profile):
        return "risk_gate"
    modal_name, _ = detect_benign_modal(fg_root, screen_size, profile)
    if modal_name is not None:
        return "benign_modal"

    visible = list(iter_visible_nodes(fg_root))
    width, height = screen_size

    if (
        profile.find_first(visible, "chat_room.text_input", screen_size) is not None
        or profile.find_first(visible, "chat_room.voice_hold_btn", screen_size) is not None
    ):
        return "chat_room"
    if profile.find_first(visible, "chat_room.back_btn", screen_size) is not None and any(
        profile.find_first(visible, key, screen_size) is not None
        for key in (
            "chat_room.switch_to_text_btn",
            "chat_room.switch_to_voice_btn",
            "chat_room.emoji_btn",
            "chat_room.more_panel_btn",
        )
    ):
        return "chat_room"

    # Check search before comments_drawer so search cards with "N条评论" don't hijack search pages.
    has_top_edit = any(
        n.class_name.endswith("EditText") and n.bounds.center[1] < 0.14 * height for n in visible
    )
    has_top_search = any(
        (n.text == "搜索" or n.content_desc == "搜索")
        and n.bounds.center[1] < 0.14 * height
        and n.bounds.center[0] > 0.70 * width
        for n in visible
    )
    if has_top_edit and has_top_search:
        return "search"

    # Comments drawer: exclude right-rail feed buttons and non-input captions.
    has_comment_header = any(
        n.bounds.center[0] < 0.80 * width
        and (
            _COMMENTS_HEADER_RE.match(n.text.strip())
            or _COMMENTS_HEADER_RE.match(n.content_desc.strip())
        )
        for n in visible
    )
    has_comment_input = any(
        (n.class_name.endswith("EditText") or (n.clickable and n.bounds.center[1] >= 0.70 * height))
        and any(hint in n.text or hint in n.content_desc for hint in _COMMENT_INPUT_HINTS)
        for n in visible
    )
    if has_comment_header or has_comment_input:
        return "comments_drawer"

    texts = {n.text.strip() for n in visible if n.text.strip()}
    if ("获赞" in texts and ("关注" in texts or "粉丝" in texts)) or "编辑资料" in texts:
        return "profile"

    if profile.find_first(visible, "messages_tab.title", screen_size) is not None:
        return "messages"

    feed_hits = sum(
        1
        for key in ("feed.like_btn", "feed.comment_btn", "feed.favorite_btn", "feed.share_btn")
        if profile.find_first(visible, key, screen_size) is not None
    )
    if feed_hits >= 2:
        return "feed"
    if profile.bottom_nav_slots(visible, screen_size):
        live_kws = profile.get("feed.live_keywords") or []
        if any(kw in n.text or kw in n.content_desc for n in visible for kw in live_kws):
            return "feed"

    return "unknown"


def analyze_screen(xml_str: str, profile: SelectorProfile) -> ScreenState:
    """Parse raw XML, isolate foreground layer, and return full ScreenState."""
    raw_root = parse_xml(xml_str)
    screen_size = infer_screen_size(raw_root, package=profile.package)
    fg_root = extract_foreground_root(raw_root, screen_size, package=profile.package)
    risks = detect_risk_signals(fg_root, profile)
    modal_name, dismiss_node = detect_benign_modal(fg_root, screen_size, profile)
    page = classify_page(fg_root, screen_size, profile)
    bottom_nav = profile.bottom_nav_slots(iter_visible_nodes(fg_root), screen_size)
    return ScreenState(
        page=page,
        screen_size=screen_size,
        fg_root=fg_root,
        raw_root=raw_root,
        risk_signals=risks,
        benign_modal=modal_name,
        dismiss_node=dismiss_node,
        bottom_nav=bottom_nav,
        xml=xml_str,
    )


def _find_vertical_recycler(
    fg_root: UiNode,
    screen_size: tuple[int, int],
    *,
    max_y: int | None = None,
) -> UiNode | None:
    width, _ = screen_size
    best: UiNode | None = None
    best_area = -1
    for node in iter_visible_nodes(fg_root):
        if "RecyclerView" not in node.class_name and "ListView" not in node.class_name:
            continue
        if max_y is not None and node.bounds.y1 >= max_y:
            continue
        wide_rows = [
            ch for ch in node.children
            if not ch.bounds.is_empty and ch.visible_to_user
            and ch.bounds.width >= 0.80 * width and ch.bounds.height >= 40
        ]
        if not wide_rows:
            continue
        area = node.bounds.width * node.bounds.height
        if area > best_area:
            best_area, best = area, node
    return best


def _has_clickable_ancestor_in_row(node: UiNode, row: UiNode) -> bool:
    cur = node.parent
    while cur is not None and cur is not row:
        if cur.clickable:
            return True
        cur = cur.parent
    return False


def _extract_unread_from_row(row: UiNode, width: int) -> tuple[int, bool]:
    unread_count = 0
    has_unread = False
    for node in iter_visible_nodes(row):
        for val in (node.content_desc, node.text):
            m = _UNREAD_SEARCH_RE.search(val)
            if m:
                unread_count = max(unread_count, int(m.group(1) or m.group(2)))
                has_unread = True
            elif "未读" in val or "红点" in val:
                has_unread = True

        txt = node.text.strip()
        if node.bounds.x1 >= 0.78 * width and node.bounds.height <= 90 and re.match(r"^\d{1,3}\+?$", txt):
            unread_count = max(unread_count, int(txt.rstrip("+")))
            has_unread = True

        rid_low = node.resource_id.lower()
        if node.bounds.x1 >= 0.78 * width:
            if any(tok in rid_low for tok in ("unread", "badge", "dot", "red")):
                has_unread = True
            elif (
                not txt
                and not node.content_desc
                and not node.clickable
                and not _has_clickable_ancestor_in_row(node, row)
                and node.bounds.x1 >= 0.88 * width
                and 6 <= node.bounds.width <= 36
                and 6 <= node.bounds.height <= 36
                and abs(node.bounds.width - node.bounds.height) <= 6
            ):
                has_unread = True
    return unread_count, has_unread


def parse_dm_list(
    fg_root: UiNode,
    screen_size: tuple[int, int],
    profile: SelectorProfile,
) -> list[ConversationItem]:
    """Parse visible conversation rows in Messages tab with safe middle tap coordinates."""
    width, _ = screen_size
    recycler = _find_vertical_recycler(fg_root, screen_size)
    if recycler is None:
        return []

    tap_band = profile.get("messages_tab.row_safe_tap_x", [0.30, 0.65])
    rx1, rx2 = float(tap_band[0]), float(tap_band[1])
    notify_label = str(profile.get("messages_tab.notify_row_text", "互动消息"))

    items: list[ConversationItem] = []
    for row in recycler.children:
        if row.bounds.is_empty or not row.visible_to_user or row.bounds.width < 0.80 * width:
            continue

        avatar_name = ""
        label_nodes: list[tuple[UiNode, str]] = []
        composite_descs: list[str] = []
        if row.content_desc.strip():
            composite_descs.append(row.content_desc.strip())

        for desc_node in iter_visible_nodes(row):
            if desc_node is row:
                continue
            cd = desc_node.content_desc.strip()
            m_av = _AVATAR_RE.match(cd)
            if m_av:
                if not avatar_name:
                    avatar_name = m_av.group(1)
                continue
            if cd and ("," in cd or "，" in cd) and desc_node.children:
                composite_descs.append(cd)
                continue
            if "ImageView" in desc_node.class_name:
                continue

            val = desc_node.text.strip() or cd
            if not val or _UNREAD_TEXT_RE.match(val) or val in {"图片", "照片", "头像"}:
                continue
            if desc_node.bounds.x1 >= 0.72 * width and (
                val in _QUICK_ACTION_LABELS or re.match(r"^\d{1,3}\+?$", val)
            ):
                continue
            if "," in val or "，" in val:
                composite_descs.append(val)
            else:
                label_nodes.append((desc_node, val))

        label_nodes.sort(key=lambda pair: (pair[0].bounds.y1, pair[0].bounds.x1))
        name, preview, time_text = avatar_name, "", ""

        for _, val in label_nodes:
            if _TIMESTAMP_RE.match(val):
                if not time_text:
                    time_text = val
            elif not name:
                name = val
            elif val != name and not preview:
                preview = val

        for comp in composite_descs:
            for part in (p.strip() for p in re.split(r"[,，]", comp) if p.strip()):
                if _UNREAD_SEARCH_RE.search(part) or _AVATAR_RE.match(part) or part in _QUICK_ACTION_LABELS:
                    continue
                if _TIMESTAMP_RE.match(part):
                    if not time_text:
                        time_text = part
                elif not name:
                    name = part
                elif part != name and not preview:
                    preview = part

        if not name:
            continue

        unread_count, has_unread = _extract_unread_from_row(row, width)
        safe_x1 = max(row.bounds.x1, int(width * rx1))
        safe_x2 = min(row.bounds.x2, int(width * rx2))
        if safe_x2 <= safe_x1:
            safe_x1, safe_x2 = row.bounds.x1, row.bounds.x2
        safe_bounds = Bounds(safe_x1, row.bounds.y1, safe_x2, row.bounds.y2)

        items.append(
            ConversationItem(
                index=len(items),
                name=name,
                preview=preview,
                time_text=time_text,
                unread_count=unread_count,
                has_unread=has_unread,
                is_notify=(name == notify_label),
                row_bounds=row.bounds,
                safe_tap_bounds=safe_bounds,
                safe_tap=safe_bounds.center,
            )
        )
    return items


def parse_chat_header(
    fg_root: UiNode,
    screen_size: tuple[int, int],
    profile: SelectorProfile,
) -> str | None:
    """Extract the foreground chat room title strictly within header_region (y < 0.12H)."""
    width, height = screen_size
    region = profile.get("chat_room.header_region", [0.0, 0.0, 1.0, 0.12])
    ry1, ry2 = float(region[1]), float(region[3])
    candidates: list[tuple[UiNode, str]] = []
    for node in iter_visible_nodes(fg_root):
        txt = node.text.strip()
        if not txt and "TextView" in node.class_name:
            txt = node.content_desc.strip()
        if not txt or txt in {"返回", "更多"} or _HEADER_SUBTITLE_RE.match(txt) or _AVATAR_RE.match(txt):
            continue
        cx, cy = node.bounds.center
        # Skip the unread-count pill rendered right next to the top-left '<' back button (e.g. "< 3").
        if (cx / width) < 0.18 and node.bounds.width < 0.12 * width and _BACK_UNREAD_BADGE_RE.match(txt):
            continue
        if ry1 <= (cy / height) <= ry2 and 0.10 <= (cx / width) <= 0.85:
            candidates.append((node, txt))
    if not candidates:
        return None
    candidates.sort(key=lambda pair: (pair[0].bounds.y1, pair[0].bounds.x1, -pair[0].bounds.height))
    return candidates[0][1]


def verify_chat_title(
    fg_root: UiNode,
    expected: str,
    screen_size: tuple[int, int],
    profile: SelectorProfile,
) -> tuple[bool, str | None]:
    """Verify foreground chat room header matches `expected` strictly."""
    actual = parse_chat_header(fg_root, screen_size, profile)
    return (actual == expected, actual)


def is_timestamp_text(value: str) -> bool:
    """Return True if `value` matches a Douyin chat/list timestamp string."""
    return bool(_TIMESTAMP_RE.match(value.strip()))


def _find_chat_input_top(fg_root: UiNode, screen_size: tuple[int, int], profile: SelectorProfile) -> int:
    _, height = screen_size
    visible = list(iter_visible_nodes(fg_root))
    # Prefer primary input controls (msg_et / microphone_btn_new); fall back to bottom-most bar controls
    # so a chat bubble with desc="表情" above the bar cannot truncate parse_chat_messages().
    for key in ("chat_room.text_input", "chat_room.voice_hold_btn"):
        hits = profile.find_all(visible, key, screen_size)
        if hits:
            return max(hits, key=lambda n: n.bounds.y1).bounds.y1
    bar_ys: list[int] = []
    for key in (
        "chat_room.emoji_btn",
        "chat_room.more_panel_btn",
        "chat_room.switch_to_text_btn",
        "chat_room.switch_to_voice_btn",
    ):
        hits = profile.find_all(visible, key, screen_size)
        if hits:
            bar_ys.append(max(hits, key=lambda n: n.bounds.y1).bounds.y1)
    return min(bar_ys) if bar_ys else int(0.88 * height)


def parse_chat_messages(
    fg_root: UiNode,
    screen_size: tuple[int, int],
    profile: SelectorProfile,
    *,
    chat_title: str | None = None,
) -> list[ChatMessage]:
    """Parse foreground chat bubbles with geometry + avatar attribution (single & group chat)."""
    width, _ = screen_size
    input_y1 = _find_chat_input_top(fg_root, screen_size, profile)
    recycler = _find_vertical_recycler(fg_root, screen_size, max_y=input_y1)
    if recycler is None:
        return []

    voice_re = re.compile(str(profile.get("chat_room.voice_bubble_desc_regex", r"^(\d+)\s*秒的语音消息")))
    avatar_re = re.compile(str(profile.get("chat_room.avatar_desc_regex", r"^(.+)的头像$")))

    rows = [
        ch for ch in recycler.children
        if not ch.bounds.is_empty and ch.visible_to_user and ch.bounds.center[1] < input_y1
    ]
    rows.sort(key=lambda r: r.bounds.y1)

    messages: list[ChatMessage] = []
    current_ts: str | None = None
    prev_is_self: bool | None = None
    prev_sender = ""

    for row in rows:
        vis = [n for n in iter_visible_nodes(row) if n is not row]
        if not vis:
            continue

        avatar_node: UiNode | None = None
        avatar_name = ""
        has_error = False
        voice_node: UiNode | None = None
        voice_dur: int | None = None
        video_node: UiNode | None = None
        sticker_node: UiNode | None = None
        image_node: UiNode | None = None
        text_items: list[tuple[UiNode, str]] = []

        for n in vis:
            desc = n.content_desc.strip()
            txt = n.text.strip()
            m_av = avatar_re.match(desc)
            if m_av:
                avatar_node, avatar_name = n, m_av.group(1)
                continue
            is_small_icon = n.bounds.width <= 120 or "ImageView" in n.class_name
            if any(k in desc for k in ("发送失败", "重新发送", "感叹号")) or (
                is_small_icon and any(k in txt for k in ("发送失败", "重新发送", "感叹号"))
            ):
                has_error = True
                continue
            m_voice = voice_re.match(desc)
            if m_voice:
                voice_node, voice_dur = n, int(m_voice.group(1))
                continue
            if desc in {"动画表情", "表情"}:
                sticker_node = n
                continue
            if desc == "视频":
                video_node = n
                continue
            if desc in {"图片", "照片"}:
                if image_node is None or (n.bounds.width * n.bounds.height) > (
                    image_node.bounds.width * image_node.bounds.height
                ):
                    image_node = n
                continue

            val = txt or (desc if "TextView" in n.class_name else "")
            if not val:
                continue
            # Douyin 41.x embeds timestamps as a centered TextView at the top of a message row.
            cx = n.bounds.center[0]
            if abs(cx - width / 2) < 0.10 * width and _TIMESTAMP_RE.match(val):
                current_ts = val
                continue
            text_items.append((n, val))

        # Remove sender-name header TextViews that duplicate the row avatar name
        if avatar_node is not None and avatar_name and len(text_items) > 1:
            non_sender = [
                (n, v)
                for n, v in text_items
                if not (v == avatar_name and n.bounds.y1 <= avatar_node.bounds.y1 + 40)
            ]
            if non_sender:
                text_items = non_sender

        # Filter standalone read-receipt labels ("已读"/"未读"/"1人已读") when another bubble exists
        has_media_or_voice = any(x is not None for x in (voice_node, video_node, sticker_node, image_node))
        if len(text_items) > 1 or has_media_or_voice:
            filtered = [
                (n, v)
                for n, v in text_items
                if v not in _RECEIPT_LABELS and not _READ_COUNT_RE.match(v)
            ]
            if filtered or has_media_or_voice:
                text_items = filtered

        # Skip centered system hints and multi-chip quick-reply strips
        if avatar_node is None and not has_media_or_voice and text_items:
            all_texts = [v for _, v in text_items]
            if len(text_items) >= 2 and all(t in _QUICK_ACTION_LABELS for t in all_texts):
                continue
            if len(text_items) == 1:
                only, val = text_items[0]
                cx = only.bounds.center[0]
                centered = abs(cx - width / 2) < 0.10 * width
                row_clickable = any(n.clickable for n in row.iter_nodes())
                symmetric_inset = only.bounds.x1 > 0.15 * width and (width - only.bounds.x2) > 0.15 * width
                if centered and (any(k in val for k in _SYSTEM_NOTICE_KEYWORDS) or (not row_clickable and symmetric_inset)):
                    continue

        sender_label = ""
        bubble_node: UiNode | None = None
        msg_type = "text"
        content = ""

        # Priority: voice > video > sticker > text (overrides decorative bubble background ImageView) > image
        if voice_node is not None:
            bubble_node, msg_type = voice_node, "voice"
        elif video_node is not None:
            bubble_node, msg_type = video_node, "video"
        elif sticker_node is not None:
            bubble_node, msg_type = sticker_node, "sticker"
        elif text_items:
            text_items.sort(key=lambda pair: (pair[0].bounds.y1, pair[0].bounds.x1))
            if (
                len(text_items) >= 2
                and text_items[0][0].bounds.x1 < 0.40 * width
                and text_items[0][0].bounds.y2 <= text_items[1][0].bounds.y1 + 20
                and not text_items[0][0].clickable
                and (
                    image_node is None
                    or text_items[0][0].bounds.y2 <= image_node.bounds.y1 + 12
                )
            ):
                sender_label = text_items[0][1]
                bubble_node, content = text_items[1]
            else:
                # If a decorative bubble background ImageView exists, prefer the largest TextView inside it.
                inside_bg = (
                    [
                        (n, v)
                        for n, v in text_items
                        if image_node is not None
                        and n.bounds.x1 >= image_node.bounds.x1 - 8
                        and n.bounds.x2 <= image_node.bounds.x2 + 8
                        and n.bounds.y1 >= image_node.bounds.y1 - 8
                        and n.bounds.y2 <= image_node.bounds.y2 + 8
                    ]
                    if image_node is not None
                    else []
                )
                pool = inside_bg or text_items
                bubble_node, content = max(pool, key=lambda pair: pair[0].bounds.width * pair[0].bounds.height)
        elif image_node is not None:
            bubble_node, msg_type = image_node, "image"
        else:
            continue

        if avatar_node is not None:
            is_self = avatar_node.bounds.center[0] > width * 0.5
        else:
            left_margin = bubble_node.bounds.x1
            right_margin = width - bubble_node.bounds.x2
            tol = int(0.02 * width)
            if right_margin + tol < left_margin:
                is_self = True
            elif left_margin + tol < right_margin:
                is_self = False
            else:
                is_self = bool(prev_is_self) if prev_is_self is not None else False

        if is_self:
            sender = avatar_name or "self"
        else:
            sender = avatar_name or sender_label or (prev_sender if prev_is_self is False else "") or (chat_title or "")

        messages.append(
            ChatMessage(
                index=len(messages),
                sender=sender,
                is_self=is_self,
                type=msg_type,
                content=content,
                duration_sec=voice_dur,
                timestamp=current_ts,
                bounds=bubble_node.bounds,
                has_error=has_error,
            )
        )
        prev_is_self, prev_sender = is_self, sender

    return messages


class _AllowlistSanitizer:
    def __init__(self, literals: frozenset[str], screen_height: int) -> None:
        self.literals = literals
        self.screen_height = max(1, screen_height)
        self.user_map: dict[str, str] = {}
        self.text_map: dict[str, str] = {}

    def _user_placeholder(self, raw_name: str) -> str:
        key = raw_name.strip()
        if key not in self.user_map:
            self.user_map[key] = f"<USER_{len(self.user_map) + 1}>"
        return self.user_map[key]

    def _text_placeholder(self, raw_text: str) -> str:
        if raw_text not in self.text_map:
            self.text_map[raw_text] = f"<TEXT_{len(self.text_map) + 1}>"
        return self.text_map[raw_text]

    def register_avatars(self, elem: ET.Element) -> None:
        for node in elem.iter():
            m = _AVATAR_RE.match(node.attrib.get("content-desc", "").strip())
            if m:
                raw_user = m.group(1).strip()
                if raw_user and raw_user not in self.literals:
                    self._user_placeholder(raw_user)

    def sanitize_value(self, value: str, *, in_header: bool = False) -> str:
        if not value:
            return value
        stripped = value.strip()
        if not stripped:
            return ""
        if stripped in self.literals:
            return stripped
        if (
            _SAFE_SHORT_NUM_RE.match(stripped)
            or _TIMESTAMP_RE.match(stripped)
            or _VOICE_BUBBLE_RE.match(stripped)
            or _UNREAD_TEXT_RE.match(stripped)
            or _COMMENTS_HEADER_RE.match(stripped)
            or _FEED_ACTION_DESC_RE.match(stripped)
            or _READ_COUNT_RE.match(stripped)
        ):
            return stripped

        m_av = _AVATAR_RE.match(stripped)
        if m_av:
            return f"{self._user_placeholder(m_av.group(1))}的头像"

        if stripped in self.user_map:
            return self.user_map[stripped]

        if in_header:
            m_grp = _GROUP_TITLE_RE.match(stripped)
            if m_grp:
                grp_name, grp_cnt = m_grp.group(1).strip(), int(m_grp.group(2))
                if grp_name not in self.literals and len(grp_name) <= 24 and 2 <= grp_cnt <= 500:
                    return f"{self._user_placeholder(grp_name)}({grp_cnt})"

        if ("," in stripped or "，" in stripped) and (
            _UNREAD_SEARCH_RE.search(stripped)
            or any(stripped.startswith(f"{u},") or stripped.startswith(f"{u}，") for u in self.user_map)
        ):
            parts = [p.strip() for p in re.split(r"[,，]", stripped) if p.strip()]
            return ", ".join(self.sanitize_value(p) for p in parts)

        return self._text_placeholder(stripped)


def _prune_non_package(elem: ET.Element, target_package: str) -> None:
    kept: list[ET.Element] = []
    for child in list(elem):
        pkg = child.attrib.get("package", "")
        if pkg and pkg != target_package:
            continue
        _prune_non_package(child, target_package)
        kept.append(child)
    elem[:] = kept


def sanitize_xml(xml_str: str, profile: SelectorProfile | None = None) -> str:
    """Allowlist AST sanitizer: strip non-Douyin windows and redact all non-allowlisted strings."""
    if not xml_str or not xml_str.strip():
        raise UiError("Empty XML hierarchy")
    try:
        root_el = ET.fromstring(xml_str)
    except ET.ParseError as exc:
        raise UiError(f"Malformed XML hierarchy: {exc}") from exc

    prof = profile if profile is not None else load_profile("v41")
    _prune_non_package(root_el, prof.package)

    screen_h = infer_screen_size(_build_node(root_el), package=prof.package)[1]
    sanitizer = _AllowlistSanitizer(frozenset(prof.ui_literals() | _EXTRA_UI_LITERALS), screen_h)
    sanitizer.register_avatars(root_el)

    for elem in root_el.iter():
        elem.text = None
        elem.tail = None
        for attr in list(elem.attrib.keys()):
            if attr not in _SAFE_STRUCTURAL_ATTRS:
                del elem.attrib[attr]
        b = parse_bounds(elem.attrib.get("bounds"))
        in_header = (not b.is_empty) and (b.center[1] / screen_h < 0.15)
        for text_attr in ("text", "content-desc", "hint"):
            if text_attr in elem.attrib and elem.attrib[text_attr]:
                elem.attrib[text_attr] = sanitizer.sanitize_value(
                    elem.attrib[text_attr],
                    in_header=in_header,
                )

    ET.indent(root_el, space="  ")
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(root_el, encoding="unicode") + "\n"
