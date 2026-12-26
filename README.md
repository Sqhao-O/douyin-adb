# douyin-adb

轻量、功能全面、面向长期维护的 Android 真机抖音自动化 CLI / Python SDK / AI Agent 工具箱。

> **状态**：架构设计与工程门禁已就绪（M0 完成），正按 [`ROADMAP.md`](ROADMAP.md) 推进 M1–M4 开发。
>
> **合规红线**：本项目仅面向**个人单设备无障碍辅助与个人 AI Agent 伴随交互**。遇验证码/人脸验证立即中止交人工处理（退出码 `3`），永久不提供验证码绕过、协议逆向、Root Hook/注入或群控刷量能力（详见 [`CONTRIBUTING.md`](CONTRIBUTING.md)）。

---

## 核心特性

- **真轻量、零重依赖**：核心仅需 Python 3.10+、`uiautomator2>=3.2` 与 `PyYAML`，无常驻重型守护进程、不绑 OCR 或任何 ML 模型。
- **全功能移动端覆盖**：
  - **私信与通知**：会话列表与未读识别、搜人/进房标题强核验、读记录（单聊/群聊气泡归属）、发文字、发原生语音气泡、收听对方语音气泡、发收藏表情、发图片、互动通知。
  - **刷流与多模态看视频**：推荐/关注/朋友流元数据提取、自动跳过直播与广告、多帧拼图与原声采集、评论区读写与回复、赞/藏/关/转。
  - **搜索与主页**：站内综合/视频/用户搜索、个人与他人主页浏览。
- **为 AI Agent（如 Muse / Claude / Codex）而生**：统一 `stdout` 纯 JSON 信封、明确退出码契约（`0/2/3/4/75`）、全写命令 `--dry-run`、开箱即用的 `SKILL.md` 与可选薄 MCP Server。
- **长期可维护**：禁用抖音短混淆 ID，包内分层语义选择器（`src/douyin_adb/selector_profiles/{base,v41}.yaml`）+ 前景层 XML AST 解析 + 白名单隐私脱敏夹具，抖音改版后 5 分钟内可离线复现与修复。
- **音频通道插件化**：通过 `play_cmd` / `record_cmd` / `asr_cmd` 通用 Shell Hook 对接 **3.5mm 双向有线声卡对录**（零外放噪声、零闹钟绕路、支持双向「发语音 + 听语音/视频」）或任意外部 TTS/ASR 脚本。

---

## 推荐环境准备

1. **主机端**：Linux / macOS / WSL2，Python 3.10+，`adb`（Android platform-tools）。
2. **手机端（无需 Root）**：
   - 开启「开发者选项」→「USB 调试」；若为 OnePlus / MIUI / ColorOS 等系统，同时开启允许 ADB 安装与切换输入法相关安全开关；
   - 关闭应用商店的抖音自动更新，锁死已验证版本（当前目标基线 `41.7.0`）；
   - 建议关闭锁屏密码（或确保运行前已解锁）。
3. **可选双向 3.5mm 音频硬件（零噪声发/听语音）**：
   - 免驱 USB 声卡 + 3.5mm 共地隔离器 + CTIA TRRS 双向一分二与带衰减/麦识别阻抗（~2.2kΩ + 30–40dB 衰减）的对录线，直插手机 3.5mm 耳机麦口（不占 USB-C ADB 调试口）。

---

## 文档导航

- 架构设计与真机避坑细节：[`DESIGN.md`](DESIGN.md)
- AI Agent 端到端开发规范与红线：[`AGENTS.md`](AGENTS.md)
- 分期开发清单（M1–M4）：[`ROADMAP.md`](ROADMAP.md)
- 贡献指南、改版修复流与合规声明：[`CONTRIBUTING.md`](CONTRIBUTING.md)

---

## 本地质量门禁

```bash
python3 scripts/arch_guard.py
python3 scripts/pii_check.py
python3 -m compileall -q -f src scripts tests
PYTHONPATH=src python3 -W error::ResourceWarning -m unittest discover -s tests -v
```

## 许可证

基于 [Apache-2.0](LICENSE) 协议开源。
