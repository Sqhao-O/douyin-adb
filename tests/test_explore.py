"""Offline unit tests for douyin_adb.explore (M3-3)."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path

from douyin_adb.cli import run_cli
from douyin_adb.device import AndroidDevice
from douyin_adb.explore import parse_profile_info, parse_search_results, search_douyin, view_profile
from douyin_adb.parser import analyze_screen
from douyin_adb.runtime import AppConfig, AudioConfig, Config, DeviceConfig, InvalidArgsError, PathsConfig
from douyin_adb.selectors import load_profile
from test_pages import FakeU2Driver


def _make_config(td: Path) -> Config:
    return Config(
        device=DeviceConfig(serial="mock-01", lock_timeout=0, auto_sleep=False),
        app=AppConfig(package="com.ss.android.ugc.aweme", selector_profile="v41"),
        paths=PathsConfig(data_dir=td / "data", screenshot_dir=td / "shots"),
        audio=AudioConfig(hold_warmup_ms=1, hold_tail_ms=1, max_voice_sec=58),
    )


def _search_results_xml() -> str:
    return (
        '<hierarchy rotation="0">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
        '<node package="com.ss.android.ugc.aweme" resource-id="android:id/content" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.EditText" text="猫咪" bounds="[120,80][860,160]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="搜索" clickable="true" bounds="[900,80][1040,160]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="综合" clickable="true" bounds="[60,200][180,260]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="视频" clickable="true" bounds="[220,200][340,260]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="用户" clickable="true" bounds="[380,200][500,260]" />'
        '<node package="com.ss.android.ugc.aweme" class="androidx.recyclerview.widget.RecyclerView" bounds="[0,280][1080,1880]">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.LinearLayout" clickable="true" bounds="[0,290][1080,520]">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="可爱小橘猫日常" bounds="[40,310][900,380]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="@CatLover" bounds="[40,400][360,450]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="1.2万赞" bounds="[400,400][620,450]" />'
        '</node>'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.LinearLayout" clickable="true" bounds="[0,540][1080,770]">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="金毛与猫合集" bounds="[40,560][900,630]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="@PetDiary" bounds="[40,650][360,700]" />'
        '</node>'
        '</node></node></node></node></hierarchy>'
    )


def _profile_xml() -> str:
    return (
        '<hierarchy rotation="0">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
        '<node package="com.ss.android.ugc.aweme" resource-id="android:id/content" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" bounds="[0,0][1080,1920]">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="&lt;USER_1&gt;" bounds="[240,260][680,330]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="抖音号：dy_test_01" bounds="[240,340][640,390]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="记录日常与开源项目" bounds="[40,480][820,540]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="1.5万" bounds="[40,600][170,650]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="获赞" bounds="[175,605][260,645]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="128" bounds="[320,600][410,650]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="关注" bounds="[415,605][500,645]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="512" bounds="[560,600][650,650]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="粉丝" bounds="[655,605][740,645]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="编辑资料" bounds="[40,700][300,770]" />'
        '<node package="com.ss.android.ugc.aweme" class="androidx.recyclerview.widget.RecyclerView" bounds="[0,900][1080,1780]">'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" content-desc="作品1，赞88" clickable="true" bounds="[0,910][358,1360]" />'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.FrameLayout" content-desc="作品2，赞12" clickable="true" bounds="[361,910][719,1360]" />'
        '</node>'
        '<node package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="拍摄，按钮" clickable="true" bounds="[432,1790][648,1920]" />'
        '</node></node></node></hierarchy>'
    )


class ExploreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.profile = load_profile("v41")

    def test_parse_search_results_and_profile_info(self) -> None:
        sstate = analyze_screen(_search_results_xml(), self.profile)
        self.assertEqual(sstate.page, "search")
        results = parse_search_results(sstate.fg_root, sstate.screen_size, limit=10)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0]["title"], "可爱小橘猫日常")
        self.assertEqual(results[0]["author"], "@CatLover")

        pstate = analyze_screen(_profile_xml(), self.profile)
        self.assertEqual(pstate.page, "profile")
        pinfo = parse_profile_info(pstate.fg_root, pstate.screen_size, limit=10)
        self.assertEqual(pinfo["name"], "<USER_1>")
        self.assertEqual(pinfo["douyin_id"], "dy_test_01")
        self.assertEqual(pinfo["stats"]["likes"], "1.5万")
        self.assertEqual(pinfo["stats"]["following"], "128")
        self.assertEqual(pinfo["stats"]["followers"], "512")
        self.assertEqual(len(pinfo["works"]), 2)

    def test_search_douyin_and_view_profile_flows_and_cli(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_config(Path(td))
            drv = FakeU2Driver()
            drv.xml_queue = [
                _search_results_xml(),
                _search_results_xml(),
                _search_results_xml(),
                _search_results_xml(),
            ]
            dev = AndroidDevice("mock-01", driver=drv)

            res = search_douyin(dev, cfg, self.profile, "猫咪", tab="video", sleep_fn=lambda _: None)
            self.assertEqual(res["query"], "猫咪")
            self.assertEqual(res["tab"], "video")
            self.assertEqual(res["count"], 2)
            self.assertEqual(drv.sent_keys[-1], "猫咪")

            with self.assertRaises(InvalidArgsError):
                search_douyin(dev, cfg, self.profile, " ", sleep_fn=lambda _: None)

            drv.xml_queue = [_profile_xml()]
            pres = view_profile(dev, cfg, self.profile, "self", sleep_fn=lambda _: None)
            self.assertEqual(pres["name"], "<USER_1>")
            self.assertEqual(pres["stats"]["followers"], "512")

            # Offscreen horizontal ViewPager tab at negative X MUST be clipped out!
            offscreen_search = _search_results_xml().replace(
                '<node package="com.ss.android.ugc.aweme" class="androidx.recyclerview.widget.RecyclerView" bounds="[0,280][1080,1880]">',
                '<node package="com.ss.android.ugc.aweme" class="androidx.recyclerview.widget.RecyclerView" bounds="[-1080,280][0,1880]">'
                '<node package="com.ss.android.ugc.aweme" class="android.widget.LinearLayout" bounds="[-1080,290][0,520]">'
                '<node package="com.ss.android.ugc.aweme" class="android.widget.TextView" text="离屏旧Tab卡片" bounds="[-1040,310][-180,380]" />'
                '</node></node>'
                '<node package="com.ss.android.ugc.aweme" class="androidx.recyclerview.widget.RecyclerView" bounds="[0,280][1080,1880]">',
            )
            os_state = analyze_screen(offscreen_search, self.profile)
            os_results = parse_search_results(os_state.fg_root, os_state.screen_size)
            self.assertEqual(os_results[0]["title"], "可爱小橘猫日常")

            # view_profile("self") when currently on another user's profile (no bottom_nav) MUST navigate to "me"!
            other_profile = _profile_xml().replace(
                '<node package="com.ss.android.ugc.aweme" class="android.widget.ImageView" content-desc="拍摄，按钮" clickable="true" bounds="[432,1790][648,1920]" />',
                "",
            ).replace("<USER_1>", "<OTHER_USER>")
            drv_p = FakeU2Driver()
            drv_p.xml_queue = [other_profile, other_profile, _profile_xml(), _profile_xml()]
            dev_p = AndroidDevice("mock-01", driver=drv_p)
            self_res = view_profile(dev_p, cfg, self.profile, "self", sleep_fn=lambda _: None)
            self.assertEqual(self_res["name"], "<USER_1>")
            self.assertIn("back", drv_p.presses)

            # CLI smoke test
            drv.xml_queue = [_profile_xml()]
            out = io.StringIO()
            rc = run_cli(
                ["profile", "self", "--no-sleep"],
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
            self.assertEqual(payload["data"]["douyin_id"], "dy_test_01")


if __name__ == "__main__":
    unittest.main()
