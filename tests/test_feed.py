"""Offline unit tests for douyin_adb.feed (M3-1 & M3-2)."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path

from douyin_adb.cli import run_cli
from douyin_adb.device import AndroidDevice
from douyin_adb.feed import (
    comments_post,
    comments_read,
    engage,
    feed_capture,
    feed_info,
    feed_next,
    feed_tab,
    parse_comments_list,
    parse_feed_info,
)
from douyin_adb.parser import analyze_screen
from douyin_adb.runtime import AppConfig, AudioConfig, Config, DeviceConfig, InvalidArgsError, PathsConfig
from douyin_adb.selectors import load_profile
from test_pages import FakeU2Driver

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"


def _make_config(td: Path) -> Config:
    return Config(
        device=DeviceConfig(serial="mock-01", lock_timeout=0, auto_sleep=False),
        app=AppConfig(package="com.ss.android.ugc.aweme", selector_profile="v41"),
        paths=PathsConfig(data_dir=td / "data", screenshot_dir=td / "shots"),
        audio=AudioConfig(hold_warmup_ms=1, hold_tail_ms=1, max_voice_sec=58),
    )


def _feed_xml(
    *,
    author: str = "@CreatorA",
    caption: str = "Fun video caption",
    liked: bool = False,
    favorited: bool = False,
    followed: bool = False,
    is_live: bool = False,
    is_ad: bool = False,
    offscreen_author: str = "@OffscreenPrev",
) -> str:
    like_desc = "已点赞，喜欢120，按钮" if liked else "未点赞，喜欢120，按钮"
    fav_desc = "已选中，收藏34，按钮" if favorited else "未选中，收藏34，按钮"
    follow_node = (
        ""
        if followed
        else '<node package="com.ss.android.ugc.aweme" class="android.widget.Button" content-desc="关注" clickable="true" bounds="[920,860][1080,936]" />'
    )
    extra = ""
    if is_live:
        extra += '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="点击进入直播间" bounds="[300,900][780,1000]" />'
    if is_ad:
        extra += '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="广告" bounds="[40,1480][160,1540]" />'

    return (
        '<hierarchy rotation="0">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
        '<node package="com.ss.android.ugc.aweme" resource-id="android:id/content" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
        # Top tabs
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="关注" clickable="true" bounds="[590,80][690,150]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="推荐" clickable="true" bounds="[820,80][920,150]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.Button" content-desc="搜索" clickable="true" bounds="[950,80][1050,160]" />'
        # Offscreen VerticalViewPager video (MUST be clipped out by viewport bounds check!)
        f'<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="{offscreen_author}" bounds="[30,-300][400,-220]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="点击进入直播间" bounds="[200,2000][700,2100]" />'
        # Visible current video
        f"{follow_node}"
        f'<node package="com.ss.android.ugc.aweme" class="android.widget.LinearLayout" content-desc="{like_desc}" clickable="true" bounds="[920,940][1080,1110]">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="120" bounds="[950,1050][1040,1105]" />'
        '</node>'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.LinearLayout" content-desc="评论45，按钮" clickable="true" bounds="[920,1120][1080,1290]">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="45" bounds="[960,1230][1030,1275]" />'
        '</node>'
        f'<node package="com.ss.android.ugc.aweme" class="android.widget.LinearLayout" content-desc="{fav_desc}" clickable="true" bounds="[920,1300][1080,1460]">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="34" bounds="[960,1400][1030,1450]" />'
        '</node>'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.LinearLayout" content-desc="分享18，按钮" clickable="true" bounds="[920,1470][1080,1640]">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="18" bounds="[960,1580][1030,1630]" />'
        '</node>'
        f'<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="{author}" bounds="[32,1550][360,1620]" />'
        f'<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="{caption}" bounds="[32,1630][820,1750]" />'
        f"{extra}"
        '<node package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="拍摄，按钮" clickable="true" bounds="[432,1790][648,1920]" />'
        '</node></node></node></hierarchy>'
    )


def _comments_xml(*, show_send: bool = False) -> str:
    send_node = (
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="发送" clickable="true" bounds="[900,1120][1040,1200]" />'
        if show_send
        else ""
    )
    return (
        '<hierarchy rotation="0">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
        '<node package="com.ss.android.ugc.aweme" resource-id="android:id/content" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="45 条评论" bounds="[400,560][680,620]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="关闭" clickable="true" bounds="[960,550][1050,630]" />'
        '<node package="com.ss.android.ugc.aweme" class="androidx.recyclerview.widget.RecyclerView" bounds="[0,640][1080,1740]">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.RelativeLayout" bounds="[0,650][1080,860]">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="&lt;USER_1&gt;" bounds="[150,665][420,710]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="太好看了" clickable="true" bounds="[150,720][860,790]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="2小时前" bounds="[150,800][340,840]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="23" bounds="[940,730][1020,775]" />'
        '</node>'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.RelativeLayout" bounds="[0,870][1080,1080]">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="&lt;USER_2&gt;" bounds="[150,885][420,930]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="同感" clickable="true" bounds="[150,940][600,1010]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="1小时前" bounds="[150,1020][340,1060]" />'
        '</node>'
        '</node>'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.EditText" text="善语结善缘，恶言伤人心" hint="善语结善缘，恶言伤人心" clickable="true" bounds="[40,1770][860,1870]" />'
        f"{send_node}"
        '</node></node></node></hierarchy>'
    )


class FeedParserAndFlowsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.profile = load_profile("v41")

    def test_parse_feed_info_clips_offscreen_pager_nodes_and_parses_real_v41_fixture(self) -> None:
        # Synthetic with offscreen prev/next nodes: MUST ignore offscreen author and offscreen live marker!
        state = analyze_screen(_feed_xml(), self.profile)
        info = parse_feed_info(state.fg_root, state.screen_size, self.profile)
        self.assertEqual(info["author"], "@CreatorA")
        self.assertEqual(info["caption"], "Fun video caption")
        self.assertEqual(info["likes"], "120")
        self.assertEqual(info["comments"], "45")
        self.assertEqual(info["favorites"], "34")
        self.assertEqual(info["shares"], "18")
        self.assertFalse(info["liked"])
        self.assertFalse(info["favorited"])
        self.assertFalse(info["followed"])
        self.assertFalse(info["is_live"])
        self.assertFalse(info["is_ad"])

        # Real Douyin 41.7.0 sanitized feed fixture
        real_state = analyze_screen((FIXTURES / "v41_real_feed.xml").read_text(encoding="utf-8"), self.profile)
        real_info = parse_feed_info(real_state.fg_root, real_state.screen_size, self.profile)
        self.assertEqual(real_info["likes"], "33.4万")
        self.assertEqual(real_info["comments"], "957")
        self.assertEqual(real_info["shares"], "4.3万")
        self.assertFalse(real_info["liked"])
        self.assertFalse(real_info["followed"])

    def test_feed_tab_next_skips_live_and_ad_and_capture(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_config(Path(td))
            drv = FakeU2Driver()
            drv.xml_queue = [_feed_xml(), _feed_xml()]
            dev = AndroidDevice("mock-01", driver=drv)

            tres = feed_tab(dev, cfg, self.profile, "follow", sleep_fn=lambda _: None)
            self.assertEqual(tres["tab"], "follow")
            self.assertTrue(590 <= drv.clicks[-1][0] <= 690)

            with self.assertRaises(InvalidArgsError):
                feed_tab(dev, cfg, self.profile, "invalid_tab", sleep_fn=lambda _: None)

            # feed_next skips 1 live and 1 ad, landing on normal video
            drv.swipes.clear()
            drv.xml_queue = [
                _feed_xml(author="@Before"),
                _feed_xml(author="@LiveHost", is_live=True),
                _feed_xml(author="@AdBrand", is_ad=True),
                _feed_xml(author="@GoodCreator"),
            ]
            nres = feed_next(dev, cfg, self.profile, sleep_fn=lambda _: None)
            self.assertEqual(nres["video"]["author"], "@GoodCreator")
            self.assertEqual(nres["skipped"], 2)
            self.assertEqual(len(drv.swipes), 3)

            # feed_capture captures frames and outputs an image file
            drv.xml_queue = [_feed_xml()]
            cres = feed_capture(dev, cfg, self.profile, frames=2, interval_s=0.0, sleep_fn=lambda _: None)
            self.assertEqual(cres["frames"], 2)
            self.assertTrue(Path(cres["out"]).is_file())

    def test_comments_read_post_and_idempotent_engage(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_config(Path(td))
            drv = FakeU2Driver()
            drv.xml_queue = [_feed_xml(), _comments_xml(), _feed_xml()]
            dev = AndroidDevice("mock-01", driver=drv)

            rres = comments_read(dev, cfg, self.profile, limit=10, sleep_fn=lambda _: None)
            self.assertEqual(rres["count"], 2)
            self.assertEqual(rres["comments"][0]["text"], "太好看了")
            self.assertEqual(rres["comments"][0]["likes"], "23")
            # Auto-closed comments drawer on exit
            self.assertEqual(drv.presses[-1], "back")

            # comments_post dry-run and real post
            drv.xml_queue = [_feed_xml(), _comments_xml(), _feed_xml()]
            dpost = comments_post(dev, cfg, self.profile, "很棒", dry_run=True, sleep_fn=lambda _: None)
            self.assertTrue(dpost["dry_run"])

            drv.xml_queue = [
                _feed_xml(),
                _comments_xml(),
                _comments_xml(),
                _comments_xml(),  # draft readback
                _comments_xml(show_send=True),
                _comments_xml(),
                _feed_xml(),  # close drawer check
            ]
            post = comments_post(dev, cfg, self.profile, "很棒", reply_index=0, sleep_fn=lambda _: None)
            self.assertTrue(post["posted"])
            self.assertEqual(post["reply_index"], 0)
            self.assertEqual(drv.sent_keys[-1], "很棒")

            # engage skips already-liked/already-favorited to prevent accidental toggle-off!
            drv.clicks.clear()
            drv.xml_queue = [_feed_xml(liked=True, favorited=True, followed=False)]
            eres = engage(dev, cfg, self.profile, like=True, favorite=True, follow=True, sleep_fn=lambda _: None)
            self.assertEqual(eres["actions"]["like"], "already_liked")
            self.assertEqual(eres["actions"]["favorite"], "already_favorited")
            self.assertEqual(eres["actions"]["follow"], "followed")
            self.assertEqual(len(drv.clicks), 1)

            # engage with no action raises InvalidArgsError
            with self.assertRaises(InvalidArgsError):
                engage(dev, cfg, self.profile, sleep_fn=lambda _: None)

    def test_cli_feed_info_envelope(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            drv = FakeU2Driver()
            drv.xml_queue = [_feed_xml()]
            out = io.StringIO()
            rc = run_cli(
                ["feed", "info", "--no-sleep"],
                stdout=out,
                stderr=io.StringIO(),
                env={},
                runtime_dir=Path(td),
                serial_resolver=lambda s: s or "mock-01",
                device_factory=lambda s: AndroidDevice(s, driver=drv),
            )
            self.assertEqual(rc, 0)
            payload = json.loads(out.getvalue())
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["data"]["author"], "@CreatorA")

    def test_m3_review_regressions_comments_ip_ts_risk_no_back_and_engage_validation(self) -> None:
        from douyin_adb.runtime import RiskDetectedError, TargetMismatchError

        # 1. IP-location timestamp "2小时前 · 广东" parsed cleanly out of comment text
        ip_ts_xml = _comments_xml().replace('text="2小时前"', 'text="2小时前 · 广东"')
        cstate = analyze_screen(ip_ts_xml, self.profile)
        parsed = parse_comments_list(cstate.fg_root, cstate.screen_size)
        self.assertEqual(parsed[0]["time_text"], "2小时前 · 广东")
        self.assertEqual(parsed[0]["text"], "太好看了")

        # 2. engage(like=True, share_to="  ") validates args BEFORE tapping like!
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_config(Path(td))
            drv = FakeU2Driver()
            drv.xml_queue = [_feed_xml()]
            dev = AndroidDevice("mock-01", driver=drv)
            with self.assertRaises(InvalidArgsError):
                engage(dev, cfg, self.profile, like=True, share_to="   ", sleep_fn=lambda _: None)
            self.assertEqual(drv.clicks, [])

            # 3. comments_post hitting RiskDetectedError MUST NOT press back in finally!
            risk_xml = (
                '<hierarchy rotation="0">'
                '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
                '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="安全验证" bounds="[200,600][880,700]" />'
                '</node></hierarchy>'
            )
            drv.presses.clear()
            drv.xml_queue = [_feed_xml(), _comments_xml(), risk_xml]
            with self.assertRaises(RiskDetectedError):
                comments_post(dev, cfg, self.profile, "测试", sleep_fn=lambda _: None)
            self.assertEqual(drv.presses, [])

            # 4. engage share_to closes share sheet on TargetMismatchError
            share_sheet_xml = (
                '<hierarchy rotation="0">'
                '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
                '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="分享给" bounds="[40,1150][200,1210]" />'
                '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="其他好友" bounds="[40,1260][220,1320]" />'
                '</node></hierarchy>'
            )
            drv.presses.clear()
            drv.xml_queue = [_feed_xml(), share_sheet_xml]
            with self.assertRaises(TargetMismatchError):
                engage(dev, cfg, self.profile, share_to="不存在的人", sleep_fn=lambda _: None)
            self.assertEqual(drv.presses, ["back"])

            # 5. feed_capture fails fast if audio_sec > 0 without record_cmd (before taking screenshots)
            with self.assertRaises(InvalidArgsError):
                feed_capture(dev, cfg, self.profile, frames=2, audio_sec=3.0, sleep_fn=lambda _: None)


if __name__ == "__main__":
    unittest.main()
