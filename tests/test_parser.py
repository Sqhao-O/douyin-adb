"""Offline unit tests for douyin_adb.parser (M1-3)."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from douyin_adb.parser import (
    analyze_screen,
    parse_chat_header,
    parse_chat_messages,
    parse_dm_list,
    parse_xml,
    sanitize_xml,
    verify_chat_title,
)
from douyin_adb.selectors import load_profile

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
sys.path.insert(0, str(ROOT / "scripts"))
import pii_check  # noqa: E402


class ForegroundAndOverlayTests(unittest.TestCase):
    def setUp(self) -> None:
        self.profile = load_profile("v41")

    def test_chat_over_messages_prevents_cross_layer_misjudgment(self) -> None:
        xml = (FIXTURES / "chat_over_messages.xml").read_text(encoding="utf-8")
        state = analyze_screen(xml, self.profile)

        # Must classify as chat_room, NOT messages (even though occluded child[0] has visible-to-user="true")
        self.assertEqual(state.page, "chat_room")
        self.assertEqual(state.screen_size, (1080, 1920))

        # Foreground header title is <USER_2>; <USER_1> from occluded messages list MUST NOT match
        title = parse_chat_header(state.fg_root, state.screen_size, self.profile)
        self.assertEqual(title, "<USER_2>")
        ok_wrong, actual = verify_chat_title(state.fg_root, "<USER_1>", state.screen_size, self.profile)
        self.assertFalse(ok_wrong)
        self.assertEqual(actual, "<USER_2>")
        ok_exact, _ = verify_chat_title(state.fg_root, "<USER_2>", state.screen_size, self.profile)
        self.assertTrue(ok_exact)
        # Substring must NOT pass exact match
        ok_sub, _ = verify_chat_title(state.fg_root, "USER_2", state.screen_size, self.profile)
        self.assertFalse(ok_sub)

        # Messages parsed strictly from foreground chat room, excluding [0,0][0,0], timestamps, system hints & quick-reply bar
        msgs = parse_chat_messages(state.fg_root, state.screen_size, self.profile, chat_title=title)
        self.assertEqual(len(msgs), 6)

        # 0: opponent long text (>50% width)
        self.assertFalse(msgs[0].is_self)
        self.assertEqual(msgs[0].sender, "<USER_2>")
        self.assertEqual(msgs[0].type, "text")
        self.assertEqual(msgs[0].content, "<TEXT_2>")
        self.assertEqual(msgs[0].timestamp, "21:30")

        # 1: opponent consecutive WITHOUT avatar
        self.assertFalse(msgs[1].is_self)
        self.assertEqual(msgs[1].sender, "<USER_2>")
        self.assertEqual(msgs[1].content, "<TEXT_3>")

        # 2: self long text (>50% width)
        self.assertTrue(msgs[2].is_self)
        self.assertEqual(msgs[2].content, "<TEXT_4>")

        # 3: self consecutive WITHOUT avatar
        self.assertTrue(msgs[3].is_self)
        self.assertEqual(msgs[3].content, "<TEXT_5>")

        # 4: opponent voice bubble
        self.assertFalse(msgs[4].is_self)
        self.assertEqual(msgs[4].type, "voice")
        self.assertEqual(msgs[4].duration_sec, 7)

        # 5: self failed text bubble with red exclamation
        self.assertTrue(msgs[5].is_self)
        self.assertEqual(msgs[5].content, "<TEXT_6>")
        self.assertTrue(msgs[5].has_error)

    def test_group_chat_attribution_and_voice_input_mode_detection(self) -> None:
        xml = (FIXTURES / "group_chat.xml").read_text(encoding="utf-8")
        state = analyze_screen(xml, self.profile)
        self.assertEqual(state.page, "chat_room")
        title = parse_chat_header(state.fg_root, state.screen_size, self.profile)
        self.assertEqual(title, "<USER_10>(5)")

        # Top-left unread counter pill next to back arrow ("< 3") MUST NOT shadow real chat title
        unread_header_xml = (
            '<hierarchy rotation="0">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" resource-id="android:id/content" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.Button" content-desc="返回" bounds="[0,63][90,179]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="3" bounds="[86,95][138,145]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="&lt;USER_1&gt;" bounds="[262,97][428,144]" />'
            '<node package="com.ss.android.ugc.aweme" resource-id="com.ss.android.ugc.aweme:id/msg_et" class="android.widget.EditText" text="发消息" bounds="[120,1750][800,1880]" />'
            '</node></node></node></hierarchy>'
        )
        uh_state = analyze_screen(unread_header_xml, self.profile)
        self.assertEqual(parse_chat_header(uh_state.fg_root, uh_state.screen_size, self.profile), "<USER_1>")

        msgs = parse_chat_messages(state.fg_root, state.screen_size, self.profile, chat_title=title)
        self.assertEqual(len(msgs), 4)
        self.assertEqual((msgs[0].sender, msgs[0].is_self, msgs[0].content), ("<USER_1>", False, "<TEXT_1>"))
        self.assertEqual((msgs[1].sender, msgs[1].is_self, msgs[1].content), ("<USER_1>", False, "<TEXT_2>"))
        self.assertEqual((msgs[2].sender, msgs[2].is_self, msgs[2].content), ("<USER_2>", False, "<TEXT_3>"))
        self.assertTrue(msgs[3].is_self)
        self.assertEqual(msgs[3].type, "sticker")

    def test_overlay_priority_risk_and_benign_modal_and_other_pages(self) -> None:
        # Risk dialog layered on top of chat room MUST classify as risk_gate
        risk_xml = (
            '<hierarchy rotation="0">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" resource-id="android:id/content" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" resource-id="com.ss.android.ugc.aweme:id/msg_et" class="android.widget.EditText" text="发消息..." bounds="[120,1750][800,1880]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="请完成下列验证" bounds="[200,600][880,700]" />'
            '</node></node></node></hierarchy>'
        )
        state = analyze_screen(risk_xml, self.profile)
        self.assertEqual(state.page, "risk_gate")
        self.assertIn("请完成下列验证", state.risk_signals)

        # Benign modal layered over feed MUST classify as benign_modal with dismiss_node
        benign_xml = (
            '<hierarchy rotation="0">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" resource-id="android:id/content" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="拍摄，按钮" bounds="[432,1790][648,1920]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="青少年模式" bounds="[300,700][780,780]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="我知道了" clickable="true" bounds="[300,1100][780,1200]" />'
            '</node></node></node></hierarchy>'
        )
        state = analyze_screen(benign_xml, self.profile)
        self.assertEqual(state.page, "benign_modal")
        self.assertEqual(state.benign_modal, "teen_mode")
        self.assertIsNotNone(state.dismiss_node)
        self.assertEqual(state.dismiss_node.text, "我知道了")

        # Comments drawer over feed
        comments_xml = (
            '<hierarchy rotation="0">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" resource-id="android:id/content" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="128 条评论" bounds="[400,560][680,620]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="关闭" bounds="[960,550][1050,630]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.EditText" text="善语结善缘，恶言伤人心" bounds="[60,1780][880,1870]" />'
            '</node></node></node></hierarchy>'
        )
        self.assertEqual(analyze_screen(comments_xml, self.profile).page, "comments_drawer")

        # Feed page
        feed_xml = (
            '<hierarchy rotation="0">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" resource-id="android:id/content" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="未点赞，喜欢120，按钮" bounds="[920,900][1040,1020]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="评论35，按钮" bounds="[920,1080][1040,1200]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="收藏12，按钮" bounds="[920,1260][1040,1380]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="拍摄，按钮" bounds="[432,1790][648,1920]" />'
            '</node></node></node></hierarchy>'
        )
        self.assertEqual(analyze_screen(feed_xml, self.profile).page, "feed")


class DmListParsingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.profile = load_profile("v41")

    def test_parse_dm_list_extracts_rows_unread_badges_and_safe_tap_band(self) -> None:
        xml = (FIXTURES / "messages_list.xml").read_text(encoding="utf-8")
        state = analyze_screen(xml, self.profile)
        self.assertEqual(state.page, "messages")

        rows = parse_dm_list(state.fg_root, state.screen_size, self.profile)
        self.assertEqual(len(rows), 3)

        # Row 0: 互动消息
        self.assertEqual(rows[0].name, "互动消息")
        self.assertTrue(rows[0].is_notify)
        self.assertTrue(rows[0].has_unread)
        self.assertEqual(rows[0].unread_count, 5)

        # Row 1: composite desc with 未读3条消息
        self.assertEqual(rows[1].name, "<USER_1>")
        self.assertEqual(rows[1].preview, "<TEXT_2>")
        self.assertEqual(rows[1].time_text, "09:30")
        self.assertEqual(rows[1].unread_count, 3)
        self.assertTrue(rows[1].has_unread)

        # Row 2: red-dot unread badge without 未读N条消息 text
        self.assertEqual(rows[2].name, "<USER_2>")
        self.assertEqual(rows[2].preview, "<TEXT_3>")
        self.assertEqual(rows[2].time_text, "昨天")
        self.assertTrue(rows[2].has_unread)
        self.assertEqual(rows[2].unread_count, 0)

        # Every row's safe tap x MUST fall inside [0.30*W, 0.65*W] = [324, 702]
        for row in rows:
            self.assertGreaterEqual(row.safe_tap[0], int(1080 * 0.30))
            self.assertLessEqual(row.safe_tap[0], int(1080 * 0.65))


class SanitizerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.profile = load_profile("v41")

    def test_allowlist_sanitizer_strips_systemui_and_pii_while_remaining_parseable(self) -> None:
        # Build synthetic PII dynamically so this test file itself stays pii_check-clean.
        fake_phone = "13" + "800138000"
        fake_ip = "192." + "168.1.99"
        fake_home = "/ho" + "me/secretuser/notes.txt"
        raw_xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<hierarchy rotation="0">'
            '<node index="0" package="com.android.systemui" class="android.widget.FrameLayout" '
            f'text="SMS OTP 654321 {fake_phone}" content-desc="Notification {fake_home}" bounds="[0,0][1080,80]" />'
            '<node index="1" package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node index="0" package="com.ss.android.ugc.aweme" resource-id="android:id/content" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node index="0" package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node index="0" package="com.ss.android.ugc.aweme" class="android.widget.RelativeLayout" bounds="[0,60][1080,200]">'
            '<node index="0" package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="返回" bounds="[20,80][120,180]" />'
            '<node index="1" package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="Alice" bounds="[150,80][500,150]" />'
            '<node index="2" package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="更多" bounds="[960,80][1060,180]" />'
            '</node>'
            '<node index="1" package="com.ss.android.ugc.aweme" class="androidx.recyclerview.widget.RecyclerView" bounds="[0,200][1080,1740]">'
            '<node index="0" package="com.ss.android.ugc.aweme" class="android.widget.RelativeLayout" bounds="[0,240][1080,380]">'
            '<node index="0" package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="Alice的头像" bounds="[28,250][136,358]" />'
            f'<node index="1" package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="Call me {fake_phone} at {fake_ip}" bounds="[156,250][820,360]" />'
            '</node>'
            '<node index="1" package="com.ss.android.ugc.aweme" class="android.widget.RelativeLayout" bounds="[0,400][1080,520]">'
            '<node index="0" package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="Alice的头像" bounds="[28,410][136,518]" />'
            '<node index="1" package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" content-desc="12 秒的语音消息,按钮" bounds="[156,415][460,505]" />'
            '</node>'
            '<node index="2" package="com.ss.android.ugc.aweme" class="android.widget.RelativeLayout" bounds="[0,540][1080,660]">'
            '<node index="0" package="com.ss.android.ugc.aweme" class="android.widget.TextView" content-desc="未读3条消息" text="Alice, Secret preview, 09:30, 未读3条消息" bounds="[600,550][924,640]" />'
            '<node index="1" package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="Bob的头像" bounds="[944,550][1052,658]" />'
            '</node>'
            '</node>'
            '<node index="2" package="com.ss.android.ugc.aweme" class="android.widget.LinearLayout" bounds="[0,1750][1080,1900]">'
            '<node index="0" package="com.ss.android.ugc.aweme" resource-id="com.ss.android.ugc.aweme:id/msg_et" class="android.widget.EditText" text="发消息..." bounds="[130,1770][800,1880]" />'
            '<node index="1" package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="发送" bounds="[920,1780][1040,1870]" />'
            '</node>'
            '</node></node></node></hierarchy>'
        )

        sanitized = sanitize_xml(raw_xml, self.profile)

        # Must strip systemui and every piece of raw PII
        for forbidden in ("com.android.systemui", "654321", fake_phone, fake_ip, fake_home, "Alice", "Bob", "Secret preview"):
            self.assertNotIn(forbidden, sanitized)

        # Must preserve fixed UI literals & structured templates (XML-escaped in attribute text)
        for preserved in ("返回", "更多", "发消息...", "发送", "12 秒的语音消息,按钮", "未读3条消息", "&lt;USER_1&gt;的头像", "&lt;USER_2&gt;的头像", "09:30"):
            self.assertIn(preserved, sanitized)

        # Decoded AST attributes preserve exact `<USER_N>的头像` template
        parsed_descs = {n.content_desc for n in parse_xml(sanitized).iter_nodes() if n.content_desc}
        self.assertIn("<USER_1>的头像", parsed_descs)
        self.assertIn("<USER_2>的头像", parsed_descs)

        # Must still parse cleanly as a chat_room with matching header & messages!
        state = analyze_screen(sanitized, self.profile)
        self.assertEqual(state.page, "chat_room")
        header = parse_chat_header(state.fg_root, state.screen_size, self.profile)
        self.assertEqual(header, "<USER_1>")
        msgs = parse_chat_messages(state.fg_root, state.screen_size, self.profile, chat_title=header)
        self.assertEqual(len(msgs), 3)
        self.assertEqual(msgs[0].sender, "<USER_1>")
        self.assertFalse(msgs[0].is_self)
        self.assertEqual(msgs[1].type, "voice")
        self.assertEqual(msgs[1].duration_sec, 12)
        self.assertTrue(msgs[2].is_self)

        # Must pass pii_check text & xml scanners with zero errors
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "sanitized.xml"
            out.write_text(sanitized, encoding="utf-8")
            errors: list[str] = []
            pii_check.scan_text(out, "tests/fixtures/sanitized.xml", errors)
            pii_check.scan_xml_fixture(out, "tests/fixtures/sanitized.xml", errors)
            self.assertEqual(errors, [])

    def test_parse_xml_invalid_raises_ui_error(self) -> None:
        from douyin_adb.runtime import UiError

        with self.assertRaises(UiError):
            parse_xml("<hierarchy><broken>")

    def test_review_regressions_overlay_content_desc_bubbles_and_otp_sanitization(self) -> None:
        # 1. Trailing full-screen empty resource-id container MUST NOT wipe out foreground chat/risk
        overlay_xml = (
            '<hierarchy rotation="0">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" resource-id="android:id/content" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="安全验证" bounds="[200,600][880,700]" />'
            '</node>'
            '<node package="com.ss.android.ugc.aweme" resource-id="com.ss.android.ugc.aweme:id/edge_host" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]" />'
            '</node></node>'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" clickable="true" bounds="[960,100][1060,200]" />'
            '</hierarchy>'
        )
        self.assertEqual(analyze_screen(overlay_xml, self.profile).page, "risk_gate")

        # 2. Caption mentioning 青少年模式 without dismiss button MUST stay "feed", not "benign_modal"
        caption_feed_xml = (
            '<hierarchy rotation="0">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" resource-id="android:id/content" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="如何关闭青少年模式教程" bounds="[40,1400][760,1500]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="未点赞，喜欢12，按钮" bounds="[920,900][1040,1020]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="评论3，按钮" bounds="[920,1080][1040,1200]" />'
            '</node></node></node></hierarchy>'
        )
        self.assertEqual(analyze_screen(caption_feed_xml, self.profile).page, "feed")

        # 3. content-desc-only DM rows + quick-action inner icon must not false-positive unread
        cd_dm_xml = (
            '<hierarchy rotation="0">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" resource-id="android:id/content" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" resource-id="com.ss.android.ugc.aweme:id/tv_title" text="消息" bounds="[480,75][600,150]" />'
            '<node package="com.ss.android.ugc.aweme" class="androidx.recyclerview.widget.RecyclerView" bounds="[0,300][1080,1780]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.RelativeLayout" bounds="[0,300][1080,480]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" content-desc="&lt;USER_1&gt;" bounds="[200,330][500,385]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" content-desc="&lt;TEXT_1&gt;" bounds="[200,395][680,450]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" content-desc="10:20" bounds="[900,330][1040,385]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.LinearLayout" clickable="true" bounds="[920,400][1040,460]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.ImageView" clickable="false" bounds="[970,415][995,440]" />'
            '</node></node></node></node></node></node></hierarchy>'
        )
        dm_state = analyze_screen(cd_dm_xml, self.profile)
        dm_rows = parse_dm_list(dm_state.fg_root, dm_state.screen_size, self.profile)
        self.assertEqual(len(dm_rows), 1)
        self.assertEqual((dm_rows[0].name, dm_rows[0].preview, dm_rows[0].time_text), ("<USER_1>", "<TEXT_1>", "10:20"))
        self.assertFalse(dm_rows[0].has_unread)

        # 4. Chat bubble edge cases: clickable wrapper + non-clickable centered TextView,
        # single "晚上好" bubble, text mentioning "发送失败", "已读" receipt, overlapping bottom row
        edge_chat_xml = (
            '<hierarchy rotation="0">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" resource-id="android:id/content" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" content-desc="&lt;USER_2&gt;" bounds="[150,80][500,150]" />'
            '<node package="com.ss.android.ugc.aweme" class="androidx.recyclerview.widget.RecyclerView" bounds="[0,200][1080,1760]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.RelativeLayout" bounds="[0,220][1080,360]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.LinearLayout" clickable="true" bounds="[156,230][924,350]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" clickable="false" text="&lt;TEXT_LONG&gt;" bounds="[156,230][924,350]" />'
            '</node></node>'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.RelativeLayout" bounds="[0,380][1080,480]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" clickable="true" text="晚上好" bounds="[700,390][924,465]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" clickable="false" text="已读" bounds="[860,468][924,495]" />'
            '</node>'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.RelativeLayout" bounds="[0,1650][1080,1780]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" clickable="true" text="为什么刚刚提示发送失败了" bounds="[156,1660][820,1745]" />'
            '</node>'
            '</node>'
            '<node package="com.ss.android.ugc.aweme" resource-id="com.ss.android.ugc.aweme:id/msg_et" class="android.widget.EditText" text="发消息…" bounds="[130,1750][800,1880]" />'
            '</node></node></node></hierarchy>'
        )
        cstate = analyze_screen(edge_chat_xml, self.profile)
        self.assertEqual(parse_chat_header(cstate.fg_root, cstate.screen_size, self.profile), "<USER_2>")
        cmsgs = parse_chat_messages(cstate.fg_root, cstate.screen_size, self.profile, chat_title="<USER_2>")
        self.assertEqual(len(cmsgs), 3)
        self.assertEqual(cmsgs[0].content, "<TEXT_LONG>")
        self.assertEqual((cmsgs[1].content, cmsgs[1].is_self), ("晚上好", True))
        self.assertEqual((cmsgs[2].content, cmsgs[2].has_error), ("为什么刚刚提示发送失败了", False))

        # 5. Sanitizer MUST redact 6-digit OTPs and body "密码(8888)" while keeping header group count
        otp_xml = (
            '<hierarchy rotation="0">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="同学群(12)" bounds="[150,80][500,150]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="482910" bounds="[160,500][400,580]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="密码(8888)" bounds="[160,600][500,680]" />'
            '</node></hierarchy>'
        )
        san = sanitize_xml(otp_xml, self.profile)
        self.assertNotIn("482910", san)
        self.assertNotIn("8888", san)
        self.assertNotIn("同学群", san)
        self.assertIn("&lt;USER_1&gt;(12)", san)

    def test_real_v41_sanitized_fixtures_parse_cleanly(self) -> None:
        # Real Douyin 41.7.0 single chat over Messages tab + trailing empty action_bar_root
        s_chat = analyze_screen((FIXTURES / "v41_real_chat.xml").read_text(encoding="utf-8"), self.profile)
        self.assertEqual(s_chat.page, "chat_room")
        h_chat = parse_chat_header(s_chat.fg_root, s_chat.screen_size, self.profile)
        self.assertEqual(h_chat, "<TEXT_5>")
        m_chat = parse_chat_messages(s_chat.fg_root, s_chat.screen_size, self.profile, chat_title=h_chat)
        self.assertEqual(len(m_chat), 7)
        self.assertEqual([m.type for m in m_chat], ["image", "voice", "voice", "voice", "voice", "voice", "voice"])
        self.assertEqual([m.duration_sec for m in m_chat[1:]], [8, 2, 10, 9, 8, 8])
        self.assertEqual(m_chat[2].timestamp, "21:43")
        self.assertEqual(m_chat[3].timestamp, "刚刚")

        # Real Douyin 41.7.0 Messages tab
        s_msg = analyze_screen((FIXTURES / "v41_real_messages.xml").read_text(encoding="utf-8"), self.profile)
        self.assertEqual(s_msg.page, "messages")
        rows = parse_dm_list(s_msg.fg_root, s_msg.screen_size, self.profile)
        self.assertEqual(len(rows), 7)
        self.assertTrue(rows[0].is_notify)
        self.assertEqual(rows[0].name, "互动消息")
        self.assertNotEqual(rows[2].name, "图片")
        self.assertTrue(rows[2].has_unread)

        # Real Douyin 41.7.0 Group chat (video card + text bubbles over background ImageView)
        s_grp = analyze_screen((FIXTURES / "v41_real_group_chat.xml").read_text(encoding="utf-8"), self.profile)
        self.assertEqual(s_grp.page, "chat_room")
        h_grp = parse_chat_header(s_grp.fg_root, s_grp.screen_size, self.profile)
        self.assertEqual(h_grp, "<TEXT_18>")
        m_grp = parse_chat_messages(s_grp.fg_root, s_grp.screen_size, self.profile, chat_title=h_grp)
        self.assertEqual(len(m_grp), 3)
        self.assertEqual((m_grp[0].type, m_grp[0].is_self, m_grp[0].sender), ("video", False, "<USER_1>"))
        self.assertEqual((m_grp[1].type, m_grp[1].is_self, m_grp[1].content), ("text", False, "<TEXT_34>"))
        self.assertEqual((m_grp[2].type, m_grp[2].is_self, m_grp[2].content), ("text", True, "<TEXT_20>"))

        # Real Douyin 41.7.0 Home Feed
        s_feed = analyze_screen((FIXTURES / "v41_real_feed.xml").read_text(encoding="utf-8"), self.profile)
        self.assertEqual(s_feed.page, "feed")
        self.assertEqual(set(s_feed.bottom_nav.keys()), {"home", "friends", "shoot", "messages", "me"})

    def test_m3_review_regressions_perm_overlay_fav_sanitizer_and_comments_scoping(self) -> None:
        # 1. Android permission dialog window layered over Douyin is detected as benign_modal
        perm_xml = (
            '<hierarchy rotation="0">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="拍摄，按钮" bounds="[432,1790][648,1920]" />'
            '</node>'
            '<node package="com.android.packageinstaller" class="android.widget.FrameLayout" bounds="[120,600][960,1200]">'
            '<node package="com.android.packageinstaller" class="android.widget.TextView" text="允许抖音获取此设备的位置信息吗？" bounds="[180,700][900,820]" />'
            '<node package="com.android.packageinstaller" class="android.widget.Button" text="拒绝" clickable="true" bounds="[500,1000][700,1120]" />'
            '</node></hierarchy>'
        )
        pstate = analyze_screen(perm_xml, self.profile)
        self.assertEqual(pstate.page, "benign_modal")
        self.assertEqual(pstate.benign_modal, "permission_prompt")
        self.assertIsNotNone(pstate.dismiss_node)
        self.assertEqual(pstate.dismiss_node.text, "拒绝")
        # Sanitizer still strips com.android.packageinstaller completely!
        self.assertNotIn("com.android.packageinstaller", sanitize_xml(perm_xml, self.profile))

        # 2. Sanitizer preserves real v41 favorite content-desc "未选中，收藏2.9万，按钮"
        fav_xml = (
            '<hierarchy rotation="0">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.LinearLayout" '
            'content-desc="未选中，收藏2.9万，按钮" bounds="[920,1291][1080,1463]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.LinearLayout" '
            'content-desc="已选中，收藏34，按钮" bounds="[920,1291][1080,1463]" />'
            '</hierarchy>'
        )
        san_fav = sanitize_xml(fav_xml, self.profile)
        self.assertIn("未选中，收藏2.9万，按钮", san_fav)
        self.assertIn("已选中，收藏34，按钮", san_fav)

        # 3. Feed caption mentioning "期待你的评论" or search card "12条评论" MUST NOT hijack to comments_drawer
        feed_cap_xml = (
            '<hierarchy rotation="0">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="欢迎留言，期待你的评论！" bounds="[32,1400][780,1500]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.LinearLayout" content-desc="未点赞，喜欢120，按钮" bounds="[920,940][1080,1100]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.LinearLayout" content-desc="评论 957" bounds="[920,1120][1080,1280]" />'
            '</node></hierarchy>'
        )
        self.assertEqual(analyze_screen(feed_cap_xml, self.profile).page, "feed")

        search_card_xml = (
            '<hierarchy rotation="0">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.EditText" text="猫" bounds="[120,80][860,160]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="搜索" bounds="[900,80][1040,160]" />'
            '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="12条评论" bounds="[40,600][300,660]" />'
            '</node></hierarchy>'
        )
        self.assertEqual(analyze_screen(search_card_xml, self.profile).page, "search")


if __name__ == "__main__":
    unittest.main()
