# douyin-adb

轻量、功能全面、面向长期维护的开源 Android 真机抖音自动化 CLI / Python SDK / AI Agent 工具箱。

> **状态**：**M1–M4 全部里程碑已完成并通过真机（抖音 Android `41.7.0`）与离线夹具门禁验收**（详见 [`ROADMAP.md`](ROADMAP.md)）。
>
> **合规红线**：本项目仅面向**个人单设备无障碍辅助与个人 AI Agent 伴随交互**。遇验证码/人脸验证/风控限制立即中止交人工处理（退出码 `3`），永久不提供验证码绕过、协议逆向、Root Hook/注入或群控刷量能力（详见 [`CONTRIBUTING.md`](CONTRIBUTING.md)）。

---

## 核心特性

- **真轻量、零重依赖**：核心仅依赖 Python 3.10+、`uiautomator2>=3.2,<4` 与 `PyYAML`，无常驻重型守护进程、不绑 OCR 或任何 ML 模型；`Pillow` (`[vision]`) 与 `mcp` (`[mcp]`) 均为可选增强。
- **全功能移动端覆盖（抖音 41.7.0 真机实测验证）**：
  - **私信与通知**：会话列表与红点未读识别、安全中段点击/搜人直达、前景顶栏精确标题核验、读记录（单聊/群聊气泡归属 + 行内时间戳 + `sent.jsonl` 自发语音转写合并）、发文字（自动切文本态 + 清空草稿 + `try/finally` 恢复原 IME + 重查发送键 + 回读验证）、发原生语音气泡（`--dry-run` 上滑取消）、听对方语音气泡 + 可选 ASR、发收藏表情（自动跳过 `+` 格）、发图片（校验字节数 + `touch` + MediaStore 入库轮询 + 清理临时图）、互动通知。
  - **刷流与多模态看视频**：推荐/关注/朋友流切换、视口裁剪元数据提取、安全中段弧线滑动（默认跳过直播与广告）、`<150KB` 多帧拼图与可选原声录制、评论区读写与回复、幂等赞/藏/关/转（防误取消）。
  - **搜索与主页**：综合/视频/用户搜索、本人与他人主页简介/统计/作品列表。
- **为 AI Agent 而生**：`stdout` 恒为单条合法 JSON 信封，日志与 `warnings` 全部走 `stderr`；统一退出码 `0/2/3/4/75`；全写命令支持 `--dry-run`；附带即插即用的 [`skills/douyin-adb/SKILL.md`](skills/douyin-adb/SKILL.md) 与非阻塞可选 MCP Server。
- **长期可维护**：禁用抖音短混淆 ID，包内分层语义选择器（`src/douyin_adb/selector_profiles/{base,v41}.yaml`）+ 前景层 XML AST 裁剪 + 白名单隐私脱敏夹具（`ui dump --sanitize`），抖音改版后 5 分钟内可离线复现与修复。

---

## 快速安装

```bash
git clone https://github.com/Sqhao-O/douyin-adb.git
cd douyin-adb

# 核心安装（CLI + Python SDK）
python3 -m venv .venv
source .venv/bin/activate
pip install -e .

# 可选：支持多帧拼图压缩 (<150KB) 或薄 MCP Server
pip install -e ".[vision,mcp]"

# 复制并编辑本地配置（config.yaml 已 gitignore）
cp config.example.yaml config.yaml
```

首次连接真机运行一键体检：

```bash
douyin-adb --pretty doctor
```

---

## CLI 命令一览

所有命令均支持全局参数：`--config <path>`、`-s/--serial <id>`、`--lock-timeout <sec>`、`--no-sleep`、`--pretty`。

| 分类 | 命令 | 说明 |
| --- | --- | --- |
| **体检与设备** | `douyin-adb doctor [--no-ime-test]` | 体检 ADB、锁屏、抖音版本、锚点、AdbKeyboard 恢复、音频路由、电池温控 |
| | `douyin-adb device status\|wake\|sleep` | 查询设备状态 / 唤醒并解锁滑动锁屏 / 熄屏 |
| | `douyin-adb ui dump [--sanitize] [--out f.xml]` | 导出 UI XML（`--sanitize` 白名单脱敏，不传 `--out` 嵌入 `data.xml`） |
| | `douyin-adb ui screenshot [--out shot.png]` | 截屏并校验非空、非黑屏 |
| **私信与通知** | `douyin-adb dm list [--limit 20]` | 列出消息页会话、预览、未读红点与安全点击区 |
| | `douyin-adb dm read "<name>" [--limit 20]` | 读指定好友/群聊记录（合并 `sent.jsonl` 语音转写） |
| | `douyin-adb dm text "<name>" "<text>" [--dry-run]` | 安全发文字私信（顶栏精确核验 + 原 IME 恢复 + 回读验证） |
| | `douyin-adb dm voice "<name>" (--audio a.wav \| --text "...") [--voice p] [--transcript "..."] [--dry-run]` | 长按发原生语音气泡（支持现成音频或 `tts_cmd` 合成，`--dry-run` 上滑取消） |
| | `douyin-adb dm listen "<name>" [--index -1] [--out voice.wav] [--no-headset-check]` | 点播语音气泡并调用 `record_cmd` 回录 + 可选 `asr_cmd` 转写 |
| | `douyin-adb dm sticker "<name>" [--index 0] [--dry-run]` | 发收藏表情（自动跳过首格 `+`） |
| | `douyin-adb dm image "<name>" pic.png [--dry-run]` | 推送入库 MediaStore、选首图发送并清理远端临时图 |
| | `douyin-adb notify list [--limit 20]` | 读取「互动消息」赞/评/@/关注通知 |
| **刷流与互动** | `douyin-adb feed tab recommend\|follow\|friends` | 切换推荐/关注/朋友流 |
| | `douyin-adb feed info` | 视口裁剪提取当前视频作者、文案、数据与已赞/已藏状态 |
| | `douyin-adb feed next [--no-skip-live] [--no-skip-ad]` | 划到下一条（默认跳过直播与广告） |
| | `douyin-adb feed capture [--frames 4] [--interval 1.0] [--audio-sec 0] [--out grid.jpg]` | 抓取 `<150KB` 关键帧网格图（及可选原声录制与 ASR） |
| | `douyin-adb comments read [--limit 15]` | 打开、解析并自动收起评论抽屉 |
| | `douyin-adb comments post "<text>" [--reply 0] [--dry-run]` | 发表评论或回复指定序号评论 |
| | `douyin-adb engage [--like] [--favorite] [--follow] [--share "<name>"] [--dry-run]` | 幂等互动（已赞/已藏自动跳过不重复取消） |
| **搜索与主页** | `douyin-adb search "<query>" [--tab all\|video\|user] [--limit 10] [--open 0]` | 站内搜索并可选打开指定结果 |
| | `douyin-adb profile [self\|"<name>"] [--limit 10]` | 查看本人或他人主页简介、获赞/关注/粉丝与作品 |

### 统一 JSON 信封与退出码

```json
{
  "ok": true,
  "code": "OK",
  "data": {},
  "error": null,
  "meta": {"device": "<device-serial>", "page": "chat_room", "ms": 840, "screenshot": null}
}
```

- `0`：`OK` / `DRY_RUN`
- `2`：`INVALID_ARGS` / `TARGET_MISMATCH`（参数错误或前景房间标题不匹配）
- `3`：`RISK_DETECTED`（验证码 / 人脸 / 登录失效 / 发送红叹号 —— **必须立即停止交人工**）
- `4`：`UI_ERROR` / `DEVICE_ERROR`（附带 `meta.screenshot` 诊断截图）
- `75`：`DEVICE_BUSY`（设备 `flock` 锁被其他进程占用）

---

## OEM 真机权限配置清单（无需 Root）

1. **通用必需设置**：
   - 开启「开发者选项」→「USB 调试」；
   - 关闭应用商店的抖音自动更新，锁死已验证版本（基线 `41.7.0`）；
   - 关闭锁屏密码（或使用无密码滑动锁屏，让 `ensure_unlocked()` 可通过 `input swipe` 解锁）；
   - 电源管理中将抖音与 `com.github.uiautomator2.test` 设为「不优化电池」。
2. **各品牌额外开关**：
   - **OnePlus / OxygenOS / HydrogenOS**：开启「USB 调试」与「停用权限监控」（若出现 `INJECT_EVENTS` 拒绝）。
   - **Xiaomi / MIUI / HyperOS**：同时开启「USB 调试（安全设置）」与「USB 安装」。
   - **OPPO / ColorOS / Realme**：在开发者选项底部开启「禁止权限监控」。
   - **Huawei / Honor**：开启「仅充电模式下允许 ADB 调试」。

---

## 3.5mm 双向有线音频接线指南（零噪声发/听语音）

若需使用 `dm voice`（原生语音气泡注入）与 `dm listen` / `feed capture --audio-sec`（回录语音/视频原声），推荐硬件对录方案（不占手机 USB-C 调试口）：

```text
主机 USB 免驱声卡
  ├── 耳机输出 (Line Out) ──▶ [3.5mm 共地隔离器] ──▶ [30–40dB 衰减 + ~2.2kΩ 麦识别阻抗] ──▶ 手机 TRRS 麦输入 (Mic)
  └── 麦克风输入 (Mic In) ◀── [3.5mm 共地隔离器] ◀──────────────────────────────────────── 手机 TRRS 耳机输出 (HP)
```

- **为什么必须带 ~2.2kΩ 阻抗与 30–40dB 衰减？**
  - 无 ~2.2kΩ 麦端阻抗时，Android 会将线缆识别为纯耳机（`wired_headphone`）而继续使用手机机身麦；
  - 主机 Line-Out 电平远高于手机 Mic-In，无衰减会严重爆音。
- **接线核验**：插入后执行 `douyin-adb doctor`，确认 `audio.wired_headset == true` 且 `audio.headset_music_volume > 0`；然后在 `config.yaml` 中配置 `audio.play_cmd` / `tts_cmd` / `record_cmd` / `asr_cmd`（参考 [`contrib/`](contrib/README.md) 示例）。

---

## AI Agent 与可选 MCP 接入

- **Skill 接入（推荐）**：直接加载 [`skills/douyin-adb/SKILL.md`](skills/douyin-adb/SKILL.md)，让 Agent 按 `Read-Then-Act` 与 `exit 3` 急停纪律调用 JSON CLI。
- **可选薄 MCP Server**：安装 `pip install -e ".[mcp]"` 后启动（支持 `--config`、`-s/--serial`、`--lock-timeout`、`--no-sleep`，且所有日志与 `warnings` 强制定向到 `stderr` 保护 stdio JSON-RPC）：
  ```bash
  python3 -m douyin_adb.mcp_server --config /abs/path/to/config.yaml
  ```
  内部使用按设备序列号隔离的 `asyncio.Lock` + `asyncio.to_thread()` + 跨进程 `flock`，绝不阻塞异步事件循环。

---

## 常见排障

| 现象 | 原因与排查 |
| --- | --- |
| `exit 75 (DEVICE_BUSY)` | 另一命令正在占用同设备锁；等待完成或传 `--lock-timeout 15`。锁文件路径见 `$XDG_RUNTIME_DIR/douyin-adb-<serial>.lock`。 |
| `doctor` 提示 `wired_headphone` | 对录线缺少麦端 ~2.2kΩ 识别阻抗，Android 未切换到外置麦；更换标准 CTIA TRRS 对录衰减线。 |
| `Device is locked` | 设备设置了 PIN/图案/密码锁屏；请先人工解锁或改用无密码滑动锁屏。 |
| 抖音改版后某按钮找不到 | 跑 `douyin-adb ui dump --sanitize --out tests/fixtures/vXX_page.xml`，按 [`CONTRIBUTING.md`](CONTRIBUTING.md) 5 分钟夹具流程更新 `selector_profiles/`。 |

---

## 本地质量门禁

```bash
python3 scripts/arch_guard.py
python3 scripts/pii_check.py
python3 -m compileall -q -f src scripts tests
PYTHONPATH=src python3 -W error::ResourceWarning -m unittest discover -s tests -v
```

## 文档导航

- 架构设计与真机避坑细节：[`DESIGN.md`](DESIGN.md)
- AI Agent 端到端开发规范与红线：[`AGENTS.md`](AGENTS.md)
- 分期开发清单（M1–M4）：[`ROADMAP.md`](ROADMAP.md)
- 贡献指南、改版修复流与合规声明：[`CONTRIBUTING.md`](CONTRIBUTING.md)

## 许可证

基于 [Apache-2.0](LICENSE) 协议开源。
