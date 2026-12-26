# douyin-adb 设计方案

> 轻量、功能全面、面向长期维护的开源 Android 真机抖音自动化 CLI / Python SDK / AI Agent 工具箱（原生适配 Muse 及任意大模型 Agent）。

---

## 1. 背景与设计原则

### 为什么从网页版切到 `douyin-adb`？
- **网页版天花板明显**：抖音网页版受限于 PC 端协议（如原生语音 `type=17` 触发 `10502` 影子过滤、收藏表情与互动能力残缺）、聊天抽屉易假死、浏览器环境更易触发风控。
- **纯视觉 GUI Agent 不可靠**：让大模型每步看图猜坐标点击，慢、费 token、易误点（如抖音消息列表右侧点偏会误发「晚上好/续火花」），且难以保障基础防误发。
- **核心思路**：通过 USB/Wi-Fi ADB 驱动一台已手动登录的 Android 真机，把抖音核心能力封装成**轻量、结构化、高内聚的原语层**，让 Muse 或任意 AI Agent 专注决策「看什么、聊什么、何时互动」。

### 五条设计原则
1. **真轻量**：核心仅依赖 Python 3.10+、`uiautomator2>=3.2,<4`（自带 `adbutils` 与内置 `AdbKeyboard`，`3.x` 已彻底移除老旧的 `atx-agent`）、`PyYAML`；`Pillow`、`mcp`、`ffmpeg` 全部为可选增强，**不引入 OCR 或任何重型 ML 依赖**。
2. **不做过度防御**：拒绝 12 步状态机、复杂 SQLite 账本引擎、多桶写熔断器、账号指纹锁等臃肿设计。只保留**4 条真正防事故的极简底线**（共 ~120 行代码）。
3. **功能全面**：覆盖私信（列会话/未读/搜人/读记录/发文字/发语音/听语音/发表情/发图）、刷流与多模态看视频、评论读写与回复、赞/藏/关/转、互动通知、搜索、主页及设备体检。
4. **长期可维护**：拒绝在业务代码里写死坐标或抖音混淆 ID（`id/vvx` 等会随版本漂移）。定位规则统一收敛到包内分层 YAML（语义/结构优先），配合 `doctor` 体检与**白名单 AST 脱敏夹具**，改版后 5 分钟内可定位并离线回归修复。
5. **开源与合规底线**：仅面向个人单设备真机辅助与个人 AI Agent 伴随交互。**永久不提供**验证码/人脸绕过、私有协议逆向、Root Hook/注入、多机群控刷量。

---

## 2. 总体架构

```text
┌────────────────────────────────────────────────────────────────┐
│  AI Agent (Muse) / 用户终端                                     │
│  通过统一 JSON CLI (`douyin-adb`) 或 Python SDK 调用             │
│  （M4 可选薄 MCP extra 包装同一套 API，无常驻重型守护进程）       │
└──────────────────────────────┬─────────────────────────────────┘
                               │ 声明式原子原语
                               ▼
┌────────────────────────────────────────────────────────────────┐
│  douyin-adb (Python, ~10 个精简模块，即用即退)                    │
│                                                                │
│  ┌──────────────────┐   ┌───────────────────────────────────┐  │
│  │  Features & Flow │   │  Deviceless Core (纯离线可测)       │  │
│  │  • pages.py      │──▶│  • parser.py (顶层前景帧裁剪/解析)  │  │
│  │  • dm.py         │   │  • selectors.py (语义+结构定位器)   │  │
│  │  • feed.py       │   │  • runtime.py (锁/配置/sent.jsonl) │  │
│  │  • explore/doctor│   │  • audio.py (play/record/asr hook) │  │
│  └────────┬─────────┘   └───────────────────────────────────┘  │
│  ┌────────▼──────────────────┐   ┌──────────────────────────┐  │
│  │  device.py (~150 LOC)     │   │  audio.py (shell hooks)  │  │
│  │  uiautomator2 + adbutils  │   │  • play_cmd (3.5mm 直注)  │  │
│  │  IME 自动保存/恢复         │   │  • record_cmd (3.5mm 回录)│  │
│  │  轻微抖动点击/滑动 · 解锁检查│   │  • 可选 asr_cmd           │  │
│  └──────────────┬────────────┘   └────────────┬─────────────┘  │
└─────────────────┼─────────────────────────────┼────────────────┘
                  │ ADB / u2.apk (无 atx-agent) │ 3.5mm 双向声卡(可选)
                  ▼                             ▼
┌────────────────────────────────────────────────────────────────┐
│  Android 真机 (无需 Root，如 OnePlus 3T / Android 9+)           │
│  官方抖音 App (建议关闭商店自动更新锁版本，当前实测 41.7.0)       │
└────────────────────────────────────────────────────────────────┘
```

---

## 3. 精简目录结构（约 10 个核心模块，开源标准包）

```text
douyin-adb/
├── README.md                    # 快速上手、OEM 权限配置清单、3.5mm 接线规范、合规声明
├── DESIGN.md                    # 本文档
├── LICENSE                      # Apache-2.0
├── pyproject.toml               # PEP 621 标准包，入口命令 `douyin-adb`
├── config.example.yaml          # 设备序列号、play_cmd / record_cmd / asr_cmd 示例
├── src/
│   └── douyin_adb/
│       ├── __init__.py
│       ├── cli.py               # 统一 CLI（stdout 纯 JSON 信封，日志/警告全部走 stderr）
│       ├── runtime.py           # 配置加载 + 按设备序列号命名的 flock 锁 + sent.jsonl
│       ├── device.py            # uiautomator2 + adbutils 薄封装（点击抖动/滑动/IME/解锁校验）
│       ├── selectors.py         # 加载包内 YAML（importlib.resources），语义/结构定位链
│       ├── parser.py            # 纯 XML AST 解析（前景层裁剪、会话解析、气泡归属、白名单脱敏）
│       ├── pages.py             # 页面识别、导航、良性弹窗关闭、风险急停检测
│       ├── audio.py             # 语音注入/回录插件（play_cmd / record_cmd / asr_cmd）
│       ├── dm.py                # 私信全功能 + 互动通知（消息页内）
│       ├── feed.py              # 推荐/关注/朋友流 + 关键帧/原声采集 + 评论区 + 赞/藏/关/转
│       ├── explore.py           # 站内搜索 + 个人/他人主页
│       ├── doctor.py            # 一键自检（ADB/版本/IME/锚点/声卡路由/电池温控）+ 夹具导出
│       ├── mcp_server.py        # [M4 可选 extra] 薄 MCP 封装，不阻塞 asyncio 事件循环
│       └── selector_profiles/   # 放进包内（与 selectors.py 不重名），importlib.resources 加载
│           ├── base.yaml        # 版本无关的语义/结构规则（desc/text/region/非混淆 id）
│           └── v41.yaml         # 抖音 41.x 最小覆写项
├── contrib/                     # 可选机型特定外部 audio hook 示例（不进核心包）
├── skills/
│   └── douyin-adb/SKILL.md      # 开箱即用的 Agent Skill（含 Read-Then-Act 规范）
└── tests/
    ├── fixtures/                # 经白名单 AST 脱敏的真机 XML 夹具
    ├── test_parser.py           # 离线测：前景层隔离、跨层防误判、气泡归属、脱敏防泄漏
    ├── test_selectors.py        # 离线测：底部槽位推导、多级回退、禁止混淆 ID 检查
    └── test_flows.py            # Mock Device 离线状态机回放测试（dm text/voice/feed）
```

---

## 4. 统一 CLI 契约与功能清单

### 4.1 输出信封与退出码
- **纯净流分离**：`stdout` 永远只输出单条合法 JSON，所有日志与 `uiautomator2` 的 `warnings` 强制重定向至 `stderr`。
- **统一 JSON 信封**：
  ```json
  {
    "ok": true,
    "code": "OK",
    "data": {},
    "error": null,
    "meta": {"device": "<device-serial>", "page": "chat_room", "ms": 840, "screenshot": null}
  }
  ```
- **全局参数**：`--config <path>`、`-s/--serial <id>`、`--lock-timeout <sec>`、`--no-sleep`、`--pretty`。
- **统一退出码与规范 `code`**：
  - `0`：`OK` / `DRY_RUN`
  - `2`：`INVALID_ARGS` / `TARGET_MISMATCH`
  - `3`：`RISK_DETECTED`（验证码 / 人脸 / 登录失效 / 账号异常，**必须立即中止交人工**）
  - `4`：`UI_ERROR` / `DEVICE_ERROR`（`meta.screenshot` 附带诊断截图）
  - `75`：`DEVICE_BUSY`（设备锁被占用且等待超时）

### 4.2 私信与通知 (`dm` / `notify`)
| 命令 | 功能 | 落地关键点（基于抖音 41.7.0 真机 XML 实测） |
| --- | --- | --- |
| `douyin-adb dm list` | 列出消息页会话、预览、未读红点与时间 | 抖音 41.7.0 会话列表节点**全部在 XML 的 `content-desc` 中**（非空且无需 OCR）：解析会话 `RecyclerView` 的子 `TextView` 节点拿干净昵称/时间/预览/群人数，并检查行右侧未读徽标节点（覆盖无 `未读N条消息` 文字的红点） |
| `douyin-adb dm read <name> [--limit 20]` | 读指定好友或群聊最近消息 | 优先在当前列表点击**安全中间文字区（`x ∈ [0.30W, 0.65W]`）**——避开左侧头像/顶栏故事条（点中会跳主页）和右侧按钮（点中会误发「晚上好/续火花」）；不在首屏则走顶部搜索框直达。进房后强制在**前景层顶栏区域（`y < 0.12H`）精确核验标题**。输出结构化数组 `{index, sender, is_self, type, content, duration_sec, timestamp, local_transcript?}` |
| `douyin-adb dm text <name> "<text>" [--dry-run]` | 发文字私信 | 若当前在语音输入态先切文本态（点 `desc="文本"`）；切 `com.github.uiautomator2/.AdbKeyboard` → `clear_text()` 并核验 `msg_et` 已空 → 输入文本 → **重新查询 `发送` 按钮坐标**（防输入法收起导致位移）→ 点击发送 → `try/finally` 恢复系统原输入法；回读气泡并检查左邻是否出现红叹号 |
| `douyin-adb dm voice <name> --audio <file> [--dry-run]` | 发原生语音气泡 | 切回「按住 说话」态（注意 `microphone_btn_new` 的 `clickable="false"`，走 `OnTouchListener`，选择器不过滤 `clickable`）；先用 `ffprobe`/`wave` 校验时长 `< 58s`；`touch.down` 预热 400–600ms → 调配置好的 `play_cmd` 播放 → 尾留 400ms → `touch.up`（`--dry-run` 上滑取消）；记录转写文本（若通过 `--transcript` 传入）到 `sent.jsonl` |
| `douyin-adb dm listen <name> [--index -1]` | 听对方发来的语音气泡 | 从 XML `desc="7 秒的语音消息,按钮"` 解析精确时长；确保 `wired_headset` 媒体音量 > 0；点击气泡播放并调用 `record_cmd` 录 `duration + 2.0s`（结束后及时停止防连播下一条未读语音），可选过 `asr_cmd` 转文字返回 |
| `douyin-adb dm sticker <name> [--index 0] [--dry-run]` | 发收藏表情 | 确保处于文本态（语音态下表情按钮不渲染）→ 打开 `desc="表情"` → 收藏页 → 自动跳过首格 `+`（添加/管理表情按钮）再按索引点选 |
| `douyin-adb dm image <name> <file> [--dry-run]` | 发图片 | `adb push` 到专用相册子目录 + 校验字节数 + `touch` 刷新 mtime 为当前时间（避免老 EXIF 照片沉底选错图！）+ 广播 `MEDIA_SCANNER_SCAN_FILE` 并轮询 `content query` 确认已入库 → 切文本态打开相册 → 选中首图发送 → 清理临时图 |
| `douyin-adb notify list [--limit 20]` | 读互动消息 | 从消息页进入「互动消息」，读取最新赞、评论、@、关注通知 |

### 4.3 刷流、看视频、评论与互动 (`feed` / `comments` / `engage`)
> **原子化原则**：不默认提供长耗时占锁的批处理循环（避免锁死手机几分钟导致无法响应突发私信或中途点赞），由 Muse 按需组合原子命令决定每条看多久、要不要互动。

| 命令 | 功能 | 落地关键点 |
| --- | --- | --- |
| `douyin-adb feed tab recommend\|follow\|friends` | 切换信息流 Tab | 在首页切到推荐/关注/朋友流 |
| `douyin-adb feed info` | 读取当前视频信息 | 抖音 `VerticalViewPager` 会同时挂载上/当前/下三条视频节点，**必须严格按当前可见视口（`0 <= y1 < y2 <= H`）裁剪**再提取作者、文案、赞/评/藏/转数与已赞/已藏状态，并标记 `is_live` / `is_ad` / `is_note` |
| `douyin-adb feed next [--no-skip-live] [--no-skip-ad]` | 划到下一条 | 在安全中心带（`x ∈ [0.35W, 0.65W]`、`y: 0.78H → 0.22H`）做带轻微随机偏移与变速的 `swipe_points` 滑动，默认自动跳过直播间与广告 |
| `douyin-adb feed capture [--frames 4] [--audio-sec 0]` | 深度感知当前视频 | 间隔用 `u2.screenshot()` 抓 3–4 帧（校验非空/非黑屏）拼成 `<150KB` 网格图给多模态模型看；若传入 `--audio-sec` 且配了 `record_cmd`，顺便录一段原声跑 ASR |
| `douyin-adb comments read [--limit 15]` | 读当前视频评论区 | 点评论图标打开抽屉，解析前景评论列表与点赞数，读完自动收起 |
| `douyin-adb comments post "<text>" [--reply <idx>] [--dry-run]` | 发评或回复指定评论 | 复用安全 IME 输入/清空/恢复流程与 `--dry-run` |
| `douyin-adb engage [--like] [--favorite] [--follow] [--share <name>] [--dry-run]` | 当前视频互动 | 操作前检查选中状态，避免重复点击变成取消赞/取消收藏 |

### 4.4 搜索、主页与运维体检 (`search` / `profile` / `doctor` / `ui` / `device`)
- `douyin-adb search "<query>" [--tab all|video|user] [--limit 10]`：站内搜索并支持按索引进入作品或主页。
- `douyin-adb profile [self|<name>]`：读主页简介、粉丝/获赞与近期作品列表。
- `douyin-adb doctor`：一键自检——ADB 在线、解锁状态、抖音版本号、核心锚点存活、`AdbKeyboard` 切换+恢复测试、`dumpsys audio` 检查 `wired_headset` 是否识别成功、电池电量与温度（`>39°C` 告警）。
- `douyin-adb ui dump --sanitize --out <file>`：导出**白名单 AST 脱敏**后的 XML 夹具。
- `douyin-adb ui screenshot --out <file>`：截屏（走 `u2.screenshot()` 并校验非空）。
- `douyin-adb device wake|sleep|status`：唤醒/解锁校验（读 `dumpsys window policy` 确认 `mShowingLockscreen=false`，不强改常亮避免 AMOLED 烧屏）、任务完立刻熄屏。

---

## 5. 真机踩坑硬核对策（写进架构，避免重复踩雷）

### 5.1 前景层裁剪（解决抖音 `android:id/content` 叠层误判）
真机实测抖音 41.7.0 在进入聊天室、评论抽屉或搜索页时，`android:id/content` 下会同时存在**被遮挡的底页（`child[0]`，消息列表与底栏）**和**当前前景页（`child[1]`，聊天室）**，而且两者节点全部标 `visible-to-user="true"`。若不裁剪直接搜全局 XML：
- 房间标题校验会读到被遮挡列表里的名字，**即使进错房间也会误判通过**；
- `dm read` 会把消息列表预览混进聊天记录；
- 页面识别会把聊天室误判成消息页。

**硬规则**：`parser.py` 必须先定位 `android:id/content` 下**Z 序最顶层的非空全屏子树**作为前景作用域，一切页面识别、标题核验和消息抓取只在该前景子树内进行；页型判断必须「前景覆盖层（验证码/聊天室/评论抽屉/搜索）优先于底层主 Tab」。

### 5.2 气泡归属识别（单聊 + 群聊）与 `sent.jsonl` 的正确职责
单靠中心 X 坐标会误判跨半屏的长消息；单靠 `sent.jsonl` 子串匹配会误标对方的 `"好的"/"嗯"` 且无法识别语音/图片。
- **主判定（几何边距 + 头像 `content-desc`）**：限定在前景消息 `RecyclerView` 内（`y < 输入栏.y1`），过滤 `[0,0][0,0]` 裁剪节点、居中时间戳、系统提示与底部快捷回复条（`晚上好/比心/赞`）；按左右边距（`x1` vs `W - x2`）与头像节点（`desc="<昵称>的头像"`）联合判归属——**特别兼容同一发送者连发时省略后续头像的场景**；群聊从左侧头像 `desc` 或气泡上方昵称节点提取 `sender`。
- **`sent.jsonl` 精简职责**：仅做两件事——(1) 外发审计留底与防短时间重复发；(2) 保存自己发出的语音条转写文本，让 `dm read` 回显自己发过的语音内容（`local_transcript`）。

### 5.3 白名单 AST 脱敏（防开源夹具泄漏隐私）
真机 XML dump 默认包含 `com.android.systemui` 状态栏通知（可能含有短信验证码、微信消息）以及被遮挡层里的全部好友昵称（大量位于 `content-desc`）。正则黑名单必然漏网。
`ui dump --sanitize` 采用**白名单 AST 策略**：
1. 丢弃一切 `package != "com.ss.android.ugc.aweme"` 的窗口；
2. 保留结构属性（`class`, `resource-id`, `bounds`, `clickable`, `checked`, `selected`, `visible-to-user`）及明确白名单内的固定 UI 字面量/格式（如 `首页`、`消息`、`发送`、`按住 说话`、`\d+ 秒的语音消息`、时间戳与纯数字）；
3. 其余**所有** `text` 和 `content-desc` 确定性替换为 `<USER_1>`、`<TEXT_1>` 等占位符，保证提交到 GitHub 零隐私风险。

### 5.4 版本化选择器分层（禁用混淆 ID 当主定位）
抖音 41.7.0 中只有极少数 ID 未混淆（如 `msg_et`、`microphone_btn_new`、`tv_title`），其余如 `id/vvx`、`id/v5d`、`id/mpb`（甚至被左右两个不同按钮共用！）都会随版本变动。
- `src/douyin_adb/selector_profiles/base.yaml`：只写**语义属性（`desc`/`text`/`text_regex`）、复合谓词（`class`/`text`）、屏幕区域（`region`，按节点中心点归一化判定）、锚点相对槽位（如底部 `拍摄，按钮` 推 5 槽）与未混淆 ID**；
- `src/douyin_adb/selector_profiles/v41.yaml`：只放该版本特有的最小覆写（合并语义：dict 深合并、list 直接替换）。

### 5.5 极简 4 条安全底线与锁并发
1. **按设备序列号加 `flock`**：锁文件放 `$XDG_RUNTIME_DIR/douyin-adb-<serial>.lock`（写入 `{pid, cmd, started_at}` 便于排障），支持 `--lock-timeout`（默认 `0` 立即返 `75`）。M4 若启异步 MCP Server，同时套一层进程内 `asyncio.Lock` 并在线程/非阻塞轮询中获取 `flock`，绝不卡死事件循环。
2. **发前双核验**：私信前景顶栏标题精确匹配目标 + 清空草稿并二次确认。
3. **风险即停 (`exit 3`)**：遇验证码/人脸/掉登录/发送红叹号立刻退出留截图，不绕过、不自动重试。
4. **`--dry-run` + `sent.jsonl`**：所有写命令均支持 `--dry-run`，发送记录原子追加留底。

---

## 6. 音频通道与外部工具解耦设计

核心包**不内置**任何特定手机的闹钟点击逻辑，也**不内置** TTS/ASR 模型或人设语音包缓存（这些由 Muse 或外部脚本管理），仅通过 3 个可配置 Shell Hook 解耦：

```yaml
# config.yaml 示例（双向 3.5mm 硬件线路模式）
audio:
  play_cmd: ["paplay", "--device", "usb_soundcard_out", "{file}"]
  record_cmd: ["arecord", "-D", "plughw:CARD=Device,DEV=0", "-f", "S16_LE", "-r", "16000", "-c", "1", "-d", "{duration}", "{file}"]
  asr_cmd: null   # 可选，如 ["my-asr-cli", "{file}"]，stdout 输出转写文本
```

- **推荐硬件方案（3.5mm 双向对录）**：免驱 USB 声卡 + 3.5mm **共地隔离器**（消除 USB 供电与电脑音频口共地嗡声）+ **CTIA TRRS 一分二 + 带 ~2.2kΩ 麦识别阻抗与 30–40dB 衰减的对录线**（无足够阻抗/衰减会导致 Android 9 误判为纯耳机 `wired_headphone` 而继续走机身麦，或直接爆音）。`doctor` 会读 `dumpsys audio` 核验 `wired_headset` 激活状态。
- **无硬件临时过渡**：可将特定机型的外部播音脚本放在 `contrib/` 作为自定义 `play_cmd` 挂接（不进核心包），硬件到货后移除即可。
- **TTS 与静态语音包**：放在 Muse / 上层脚本侧（命中静态高频短句直接传 `--audio /path/to/voice_pack/goodnight.wav`，定制句先调外部 TTS 脚本再传 `--audio`）。

---

## 7. 给 Muse 的集成与运行建议

- **接入方式**：M1–M3 直接通过 `skills/douyin-adb/SKILL.md` + JSON CLI 接入（零常驻进程、改字段无需同步维护两套 Schema）；M4 稳定后再加可选的 `[mcp]` extra。
- **Muse 交互纪律**：在 `SKILL.md` 中约定 `Read-Then-Act`（先 `dm list` / `dm read <exact_name>` 再决策回复；收到退出码 `3` 立刻停手通知人工；状态不明不盲目重发）。
- **单设备单会话**：全量切手机端后建议停用旧网页自动化端，避免同号双端在线冲突。
- **真机长期运维**：关闭抖音自动更新锁死版本；每次任务结束执行 `device sleep` 熄屏（不常驻 `stayon usb`）；老旧真机（如 2016 年一加 3T）建议配合智能插座 + Wi-Fi ADB（或可控 VBUS 供电 Hub）维持 **30%–80% 充放电循环**，并由 `doctor` 监控电池温度。

---

## 8. 分期交付路线

| 里程碑 | 目标 | 交付内容 |
| --- | --- | --- |
| **M1 骨架、解析器与体检** | 打牢前景层解析、设备控制与离线回归能力 | `device.py` + `runtime.py` + `parser.py`（前景层裁剪 + 白名单 AST 脱敏）+ `selector_profiles/{base,v41}.yaml` + `pages.py` + `doctor.py` + 离线 `unittest` 夹具测试 |
| **M2 私信全闭环** | 完整覆盖私信与通知 | `dm.py`（`list` / `read` / `text` / `voice` / `sticker` / `image` / `notify`）+ `audio.py`（`play_cmd` hook）+ 离线回放测试 |
| **M3 刷流、看视频与互动** | 让 Muse 刷抖音、看懂内容、自然互动 | `feed.py`（视口裁剪 `info` / `next` / `capture` 拼图 / `comments` / `engage`）+ `explore.py`（`search` / `profile`） |
| **M4 听觉闭环与开源发布** | 双向语音理解 + Agent 开箱体验 | `dm listen`（`record_cmd` + `asr_cmd`）+ `skills/douyin-adb/SKILL.md` + 可选 `mcp_server.py` + 完整开源 `README.md` 与 OEM 排障文档 |

---

## 9. 架构审查修订记录（v1 → v2）

经独立子 Agent 对照真机抖音 41.7.0 XML 样本、音频日志及 `uiautomator2 3.15.4` 源码审查，本版已完成以下关键瘦身与加固：
1. **砍掉冗余抽象**：移除 `AdbDriver` 双驱动层（`u2 3.x` 已无 `atx-agent`，纯 ADB 无法支持长按/上滑取消与动态流 dump）、移除 `rapidocr-onnxruntime` OCR 依赖（实测 41.7.0 会话列表已在 `content-desc` 暴露）、将一加闹钟绕路移出核心包至 `contrib/`、将 TTS/静态语音包编排交还上层 Muse、模块从 18 个精简至 ~10 个、`mcp_server.py` 后置到 M4 可选 extra。
2. **补齐真机实测关键防坑**：新增 `android:id/content` 前景顶层裁剪防跨层误判、会话列表安全点击区（防左误进主页/右误发「晚上好」）、单聊/群聊气泡边距+头像归属（兼容连发省略头像）、`u2 3.x` 内置 `AdbKeyboard` 恢复原输入法、`dm image` 刷新 mtime+轮询 MediaStore、`dm sticker` 跳过 `+` 格、`feed` `VerticalViewPager` 视口裁剪、解锁状态校验防烧屏。
3. **隐私与打包加固**：`ui dump --sanitize` 升级为白名单 AST 脱敏（彻底剔除 `com.android.systemui` 通知与遮挡层 PII）；选择器目录定为 `src/douyin_adb/selector_profiles/`（避免与 `selectors.py` 同名冲突并保证 wheel 打包可用）；明确 `stdout` 纯 JSON、`stderr` 放日志警告与异步安全的 `flock`。
