"""douyin-adb: lightweight Android ADB automation CLI & AI Agent toolkit for Douyin."""

from .device import AndroidDevice, resolve_serial
from .doctor import run_doctor
from .pages import ensure_app_foreground, go_back, go_home, go_messages, guard_screen, navigate_tab
from .parser import (
    ChatMessage,
    ConversationItem,
    ScreenState,
    analyze_screen,
    classify_page,
    extract_foreground_root,
    parse_chat_header,
    parse_chat_messages,
    parse_dm_list,
    parse_xml,
    sanitize_xml,
    verify_chat_title,
)
from .runtime import (
    Config,
    DeviceBusyError,
    DeviceError,
    DeviceLock,
    DouyinAdbError,
    InvalidArgsError,
    RiskDetectedError,
    SentLog,
    TargetMismatchError,
    UiError,
    load_config,
)
from .selectors import Bounds, SelectorProfile, UiNode, load_profile

__version__ = "0.1.0"
__all__ = [
    "__version__",
    "AndroidDevice",
    "Bounds",
    "ChatMessage",
    "Config",
    "ConversationItem",
    "DeviceBusyError",
    "DeviceError",
    "DeviceLock",
    "DouyinAdbError",
    "InvalidArgsError",
    "RiskDetectedError",
    "ScreenState",
    "SelectorProfile",
    "SentLog",
    "TargetMismatchError",
    "UiError",
    "UiNode",
    "analyze_screen",
    "classify_page",
    "ensure_app_foreground",
    "extract_foreground_root",
    "go_back",
    "go_home",
    "go_messages",
    "guard_screen",
    "load_config",
    "load_profile",
    "navigate_tab",
    "parse_chat_header",
    "parse_chat_messages",
    "parse_dm_list",
    "parse_xml",
    "resolve_serial",
    "run_doctor",
    "sanitize_xml",
    "verify_chat_title",
]
