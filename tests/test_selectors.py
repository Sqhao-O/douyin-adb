"""Offline unit tests for douyin_adb.selectors (M1-2)."""

from __future__ import annotations

import unittest

from douyin_adb.runtime import InvalidArgsError
from douyin_adb.selectors import (
    Bounds,
    SelectorProfile,
    UiNode,
    deep_merge,
    load_profile,
    match_node,
    parse_bounds,
)


def _node(
    *,
    text: str = "",
    desc: str = "",
    resource_id: str = "",
    class_name: str = "android.view.View",
    bounds: str = "[0,0][100,100]",
    clickable: bool = False,
    checked: bool = False,
    selected: bool = False,
    visible: bool = True,
    children: list[UiNode] | None = None,
) -> UiNode:
    node = UiNode(
        tag="node",
        index=0,
        text=text,
        resource_id=resource_id,
        class_name=class_name,
        package="com.ss.android.ugc.aweme",
        content_desc=desc,
        clickable=clickable,
        enabled=True,
        checked=checked,
        selected=selected,
        visible_to_user=visible,
        bounds=parse_bounds(bounds),
        children=list(children or []),
    )
    for child in node.children:
        child.parent = node
    return node


class MergeAndLoadTests(unittest.TestCase):
    def test_deep_merge_recursively_merges_dicts_and_replaces_lists(self) -> None:
        base = {
            "chat_room": {
                "header_region": [0.0, 0.0, 1.0, 0.12],
                "send_btn": [{"by": "desc", "value": "发送"}, {"by": "text", "value": "发送"}],
                "nested": {"a": 1, "b": 2},
            },
            "keep": True,
        }
        override = {
            "chat_room": {
                "send_btn": [{"by": "desc", "value": "立即发送"}],
                "nested": {"b": 20, "c": 30},
            },
            "app_version": "41.7.0",
        }
        merged = deep_merge(base, override)
        # List replaced, not appended
        self.assertEqual(merged["chat_room"]["send_btn"], [{"by": "desc", "value": "立即发送"}])
        # Dict recursively merged
        self.assertEqual(merged["chat_room"]["nested"], {"a": 1, "b": 20, "c": 30})
        self.assertEqual(merged["chat_room"]["header_region"], [0.0, 0.0, 1.0, 0.12])
        self.assertTrue(merged["keep"])
        self.assertEqual(merged["app_version"], "41.7.0")
        # Original base not mutated
        self.assertEqual(len(base["chat_room"]["send_btn"]), 2)

    def test_load_v41_extends_base_via_package_resources(self) -> None:
        profile = load_profile("v41")
        self.assertEqual(profile.package, "com.ss.android.ugc.aweme")
        self.assertEqual(profile.app_version, "41.7.0")
        self.assertIsInstance(profile.rules("chat_room.text_input"), list)
        self.assertGreaterEqual(len(profile.rules("chat_room.text_input")), 2)
        self.assertIn("安全验证", profile.get("risk_signals.keywords"))

    def test_load_profile_rejects_path_traversal_and_missing(self) -> None:
        with self.assertRaises(InvalidArgsError):
            load_profile("../base.yaml")
        with self.assertRaises(InvalidArgsError):
            load_profile("nonexistent_v99")


class SelectorMatchingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.profile = load_profile("v41")
        self.screen = (1080, 1920)

    def test_bounds_parsing_handles_standard_empty_and_negative(self) -> None:
        self.assertEqual(parse_bounds("[10,20][110,220]"), Bounds(10, 20, 110, 220))
        self.assertEqual(parse_bounds("[10,20][110,220]").center, (60, 120))
        self.assertTrue(parse_bounds("[0,0][0,0]").is_empty)
        self.assertEqual(parse_bounds("[-1080,0][0,1920]"), Bounds(-1080, 0, 0, 1920))
        self.assertTrue(parse_bounds("invalid").is_empty)

    def test_by_predicates_and_compound_predicates(self) -> None:
        title_wrong_text = _node(
            resource_id="com.ss.android.ugc.aweme:id/tv_title",
            text="首页",
            bounds="[400,60][680,140]",
        )
        title_msg = _node(
            resource_id="com.ss.android.ugc.aweme:id/tv_title",
            text="消息",
            bounds="[400,60][680,140]",
        )
        edit_wrong_cls = _node(
            text="发消息...",
            class_name="android.widget.TextView",
            bounds="[100,1750][800,1850]",
        )
        edit_ok = _node(
            text="发消息...",
            class_name="android.widget.EditText",
            bounds="[100,1750][800,1850]",
        )
        voice_btn = _node(
            resource_id="com.ss.android.ugc.aweme:id/microphone_btn_new",
            text="按住 说话",
            clickable=False,
            bounds="[180,1750][900,1880]",
        )
        root = _node(
            bounds="[0,0][1080,1920]",
            children=[title_wrong_text, title_msg, edit_wrong_cls, edit_ok, voice_btn],
        )

        # Compound id + text predicate
        found_title = self.profile.find_first(root, "messages_tab.title", self.screen)
        self.assertIs(found_title, title_msg)

        # Fallback text_contains + class compound predicate (when msg_et id absent)
        found_input = self.profile.find_first(root, "chat_room.text_input", self.screen)
        self.assertIs(found_input, edit_ok)

        # clickable=False voice hold button MUST still match
        found_voice = self.profile.find_first(root, "chat_room.voice_hold_btn", self.screen)
        self.assertIs(found_voice, voice_btn)

    def test_region_uses_normalized_center_point(self) -> None:
        # Back button rule in base.yaml: region [0.0, 0.0, 0.2, 0.12]
        # Screen 1080x1920 -> x in [0, 216], y in [0, 230.4]
        in_region = _node(desc="返回", bounds="[10,60][110,160]")  # center (60, 110) -> (0.056, 0.057)
        out_region_x = _node(desc="返回", bounds="[500,60][600,160]")  # center x=550/1080=0.51
        out_region_y = _node(desc="返回", bounds="[10,1700][110,1800]")  # center y=1750/1920=0.91
        empty_node = _node(desc="返回", bounds="[0,0][0,0]")

        rule = self.profile.rules("chat_room.back_btn")[0]
        self.assertTrue(match_node(in_region, rule, self.screen))
        self.assertFalse(match_node(out_region_x, rule, self.screen))
        self.assertFalse(match_node(out_region_y, rule, self.screen))
        self.assertFalse(match_node(empty_node, rule, self.screen))

    def test_fallback_chain_respects_rule_priority(self) -> None:
        # Rule 0: id=msg_et, Rule 1: text_contains="发消息" + EditText
        fallback_node = _node(
            text="发消息...",
            class_name="android.widget.EditText",
            bounds="[100,1750][800,1850]",
        )
        primary_node = _node(
            resource_id="com.ss.android.ugc.aweme:id/msg_et",
            text="",
            class_name="android.widget.EditText",
            bounds="[100,1750][800,1850]",
        )
        # Even though fallback_node appears earlier in tree, primary rule wins
        root = _node(bounds="[0,0][1080,1920]", children=[fallback_node, primary_node])
        self.assertIs(self.profile.find_first(root, "chat_room.text_input", self.screen), primary_node)

    def test_desc_regex_and_text_regex_and_unknown_by(self) -> None:
        voice_fallback = _node(text="按住  说话", bounds="[200,1750][880,1880]")
        self.assertTrue(
            match_node(
                voice_fallback,
                {"by": "text_regex", "value": r"^按住\s*说话$"},
                self.screen,
            )
        )
        voice_msg = _node(desc="7 秒的语音消息,按钮", bounds="[200,500][500,600]")
        self.assertTrue(
            match_node(
                voice_msg,
                {"by": "desc_regex", "value": r"^\d+\s*秒的语音消息"},
                self.screen,
            )
        )
        with self.assertRaises(InvalidArgsError):
            match_node(voice_msg, {"by": "xpath", "value": "//node"}, self.screen)

    def test_find_first_skips_invisible_subtrees_and_scopes_send_btn(self) -> None:
        hidden_container = _node(
            visible=False,
            bounds="[0,0][1080,1920]",
            children=[
                _node(
                    resource_id="com.ss.android.ugc.aweme:id/msg_et",
                    text="发消息...",
                    bounds="[100,1750][800,1850]",
                )
            ],
        )
        bubble_saying_send = _node(text="发送", bounds="[160,500][300,580]")
        real_send_btn = _node(desc="发送", bounds="[900,1780][1040,1870]")
        root = _node(
            bounds="[0,0][1080,1920]",
            children=[hidden_container, bubble_saying_send, real_send_btn],
        )
        self.assertIsNone(self.profile.find_first(root, "chat_room.text_input", self.screen))
        self.assertIs(self.profile.find_first(root, "chat_room.send_btn", self.screen), real_send_btn)


class BottomNavDerivationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.profile = load_profile("v41")

    def test_five_equal_slots_on_1080x1920_and_1080x2400(self) -> None:
        for width, height, y1, y2 in (
            (1080, 1920, 1785, 1920),
            (1080, 2400, 2240, 2400),
        ):
            shoot = _node(desc="拍摄，按钮", bounds=f"[432,{y1}][648,{y2}]")
            root = _node(bounds=f"[0,0][{width},{height}]", children=[shoot])
            slots = self.profile.bottom_nav_slots(root, (width, height))
            self.assertEqual(set(slots.keys()), {"home", "friends", "shoot", "messages", "me"})
            self.assertEqual(slots["home"], Bounds(0, y1, 216, y2))
            self.assertEqual(slots["friends"], Bounds(216, y1, 432, y2))
            self.assertEqual(slots["shoot"], Bounds(432, y1, 648, y2))
            self.assertEqual(slots["messages"], Bounds(648, y1, 864, y2))
            self.assertEqual(slots["me"], Bounds(864, y1, 1080, y2))

    def test_bottom_nav_returns_empty_when_anchor_missing(self) -> None:
        root = _node(bounds="[0,0][1080,1920]", children=[_node(text="其他", bounds="[10,10][100,100]")])
        self.assertEqual(self.profile.bottom_nav_slots(root, (1080, 1920)), {})

    def test_profile_all_ui_literals_extracts_base_strings(self) -> None:
        profile = SelectorProfile(name="v41", data=self.profile.data)
        literals = profile.ui_literals()
        for expected in ("拍摄，按钮", "返回", "更多", "发送", "文本", "语音", "表情", "消息", "互动消息", "安全验证"):
            self.assertIn(expected, literals)


if __name__ == "__main__":
    unittest.main()
