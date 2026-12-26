# douyin-adb 开发路线图（AI Agent 执行清单）

> 每个任务都附带明确的交付物、验收标准与离线/真机验证方式。新会话按序认领 `[ ]` 项，完成后更新为 `[x]` 并按 [`AGENTS.md`](AGENTS.md) 跑通全套门禁。

---

## M0：规范、门禁与开源骨架（已完成基线）

- [x] **M0-1** 架构方案定稿与子 Agent 审查（[`DESIGN.md`](DESIGN.md)）
- [x] **M0-2** 端到端 AI Agent 工程规范、贡献指南与开源文档（[`AGENTS.md`](AGENTS.md)、[`README.md`](README.md)、[`CONTRIBUTING.md`](CONTRIBUTING.md)、[`LICENSE`](LICENSE)）
- [x] **M0-3** 机械化架构门禁与隐私门禁（[`scripts/arch_guard.py`](scripts/arch_guard.py)、[`scripts/pii_check.py`](scripts/pii_check.py)、GitHub Actions CI）
- [x] **M0-4** 标准 PEP 621 打包骨架与初始语义选择器基线（[`pyproject.toml`](pyproject.toml)、`src/douyin_adb/selector_profiles/{base,v41}.yaml`）

---

## M1：核心骨架、前景解析器与设备体检（已完成）

### [x] M1-1 `runtime.py`：异常体系、配置发现、序列号锁与 `sent.jsonl`
- **目标文件**：`src/douyin_adb/runtime.py`、`tests/test_runtime.py`
- **交付要求**：
  - 定义统一异常基类 `DouyinAdbError(code, exit_code, message, screenshot=None)` 及子类：`InvalidArgsError`/`TargetMismatchError` (`2`)、`RiskDetectedError` (`3`)、`UiError`/`DeviceError` (`4`)、`DeviceBusyError` (`75`)。
  - 配置发现顺序：`--config` > `DOUYIN_ADB_CONFIG` > `./config.yaml` > `~/.config/douyin-adb/config.yaml`；环境变量覆写：`DOUYIN_ADB_SERIAL` / `ANDROID_SERIAL`、`DOUYIN_ADB_LOCK_TIMEOUT`、`DOUYIN_ADB_DATA_DIR`、`DOUYIN_ADB_SCREENSHOT_DIR`。
  - `paths.data_dir`/`screenshot_dir` 为 `null` 时默认落到 `$XDG_DATA_HOME/douyin-adb`（回退 `~/.local/share/douyin-adb`）；若写相对路径则相对 `config.yaml` 所在目录解析（防换工作目录丢失 `sent.jsonl`）。
  - 按清洗后的设备序列号（将 Wi-Fi ADB 中的 `:`/`/` 替换为 `_`）建 `flock` 锁文件（`$XDG_RUNTIME_DIR/douyin-adb-<serial>.lock`，回退 `/tmp/`），写入 `{pid, cmd, started_at}`；支持 `--lock-timeout`（默认 `0` 非阻塞，忙时抛 `DeviceBusyError`）。
  - 轻量 `SentLog`（原子追加 `sent.jsonl`，超过上限裁剪最近 200 条），用于审计留底与保存自发语音条的 `local_transcript`。
- **验收**：离线 `unittest` 覆盖锁竞争超时、Wi-Fi 序列号文件名清洗、配置优先级、相对路径解析与 `SentLog` 原子写入/裁剪，零 `ResourceWarning`。

### [x] M1-2 `selectors.py`：包内分层选择器加载与多级解析
- **目标文件**：`src/douyin_adb/selectors.py`、`src/douyin_adb/selector_profiles/{base,v41}.yaml`、`tests/test_selectors.py`
- **交付要求**：
  - 通过 `importlib.resources.files("douyin_adb").joinpath("selector_profiles", ...)` 加载 `base.yaml`，并按 `extends` 合并 `v41.yaml` 覆写（合并语义：**dict 递归深合并，list 直接替换**）。
  - 定位规则与 `base.yaml` 字段严格一致：支持 `by`（`id`/`desc`/`desc_contains`/`desc_regex`/`text`/`text_contains`/`text_regex`）、`value`、可选复合谓词 `class`/`text`、可选归一化 `region: [x1,y1,x2,y2]`（**以节点中心点 `(cx/W, cy/H)` 落在区域内判定**），以及 `bottom_nav` 由中心锚点推导 5 个等宽槽位。
  - 只消费纯 XML AST 节点模型（零 `uiautomator2` 依赖）。
- **验收**：离线 `unittest` 覆盖回退链、复合谓词、合并语义与底部 5 槽在 1080×1920 / 1080×2400 下的坐标推导。

### [x] M1-3 `parser.py`：前景层裁剪、页面解析与白名单 AST 脱敏
- **目标文件**：`src/douyin_adb/parser.py`、`tests/test_parser.py`、`tests/fixtures/*.xml`
- **交付要求**：
  - **前景层裁剪**：在 `android:id/content` 下定位 Z 序最顶层非空全屏子树作为前景作用域，过滤 `[0,0][0,0]` 裁剪节点。
  - **页面分类**：前景覆盖层优先（风险弹窗 > 良性弹窗 > 聊天室 > 评论抽屉 > 搜索页 > 主页 > 消息页 > 首页推荐流 > `unknown`）。
  - **私信列表与聊天室解析**：解析 `dm list` 行（昵称、预览、时间、未读红点、安全点击区 `x ∈ [0.30W, 0.65W]`）；解析前景聊天室顶栏标题（`y < 0.12H`）与气泡归属（左右边距 + 头像 `content-desc`，支持连发无头像及群聊发言人，排除快捷回复条与系统提示）。
  - **白名单 AST 脱敏**：`sanitize_xml(xml)` 丢弃非 `com.ss.android.ugc.aweme` 窗口；**保留 `base.yaml` 中所有固定 UI 字面量及结构化模板**（如将 `Alice的头像` 替换为 `<USER_1>的头像`、保留 `\d+ 秒的语音消息(?:,按钮)?` 与 `未读\d+条消息`），其余 `text`/`content-desc` 一律确定性替换为 `<TEXT_N>`，确保脱敏夹具可被 `parser.py` 无损解析且 `pii_check.py` 全绿。
- **验收**：离线 `unittest` 包含**叠层防误判测试**、单聊/群聊气泡归属矩阵、脱敏防泄漏及脱敏后可解析性测试。

### [x] M1-4 `device.py` & `pages.py`：真机薄封装、安全 IME 与风险看门狗
- **目标文件**：`src/douyin_adb/device.py`、`src/douyin_adb/pages.py`、`tests/test_pages.py`
- **交付要求**：
  - `device.py`（~150–220 行）：唯一 import `uiautomator2`/`adbutils` 的模块，且**在 `connect()` 内延迟导入**（不破坏离线 CI）；未指定序列号时自动选用唯一在线 ADB 设备（0 台或多台报错 `DeviceError`）；提供 `dump_xml()`、`screenshot()`（校验非空非黑屏）、`tap_bounds()`（bounds 内轻微随机偏移）、`swipe_human()`（`swipe_points` 轻微弧度/变速）、`input_text_safe()`（保存/切 `com.github.uiautomator2/.AdbKeyboard`/清空校验/输入/`try-finally` 恢复原 IME）、`hold_gesture()`（`touch.down/move/up` 支持上滑取消）、`ensure_unlocked()`（查 `dumpsys window policy`，不开启常亮）、`sleep_screen()`、`battery_info()`、`audio_route_info()`。
  - `pages.py`：`guard_screen()` 自动关闭白名单良性弹窗，命中风险关键词立即抛 `RiskDetectedError`（退出码 `3` + 留截图）；提供安全导航（切首页/消息页/返回）。
- **验收**：Mock Device 离线测 `guard_screen`（良性关闭 vs 风险急停）、IME `try/finally` 异常恢复。

### [x] M1-5 `cli.py` & `doctor.py`：JSON CLI 入口与一键体检
- **目标文件**：`src/douyin_adb/cli.py`、`src/douyin_adb/doctor.py`、`tests/test_cli.py`
- **交付要求**：
  - 支持全局参数：`--config`、`-s/--serial`、`--lock-timeout`、`--no-sleep`、`--pretty`；所有读写子命令统一获取设备 `flock` 锁。
  - 实现统一 JSON 信封 `{"ok", "code", "data", "error", "meta"}`（`stdout` 纯净、`stderr` 放日志和 warnings）与完整退出码映射（`0/2/3/4/75`）；`ui dump` 不传 `--out` 时将 XML 放入 `data.xml`（绝不向 `stdout` 吐原始 XML）。
  - 实现 `douyin-adb doctor`、`ui dump [--sanitize]`、`ui screenshot`、`device status|wake|sleep`。
  - Python SDK 边界：直接以类型化的 `device` / `dm` / `feed` / `explore` 函数与 dataclass 导出，不叠额外重型封装类。
- **验收**：离线跑全套门禁 + 真机实测 `doctor`、`ui dump --sanitize` 导出首份脱敏夹具 + **独立子 Agent 审查 M1**。

---

## M2：私信全闭环与通知（已完成）

### [x] M2-1 `audio.py`：可插拔音频播放/录制 Hook
- **目标文件**：`src/douyin_adb/audio.py`、`tests/test_audio.py`
- **交付要求**：校验本地音频时长（`< 58s`，支持 WAV/MP3），按配置执行 `play_cmd` / `record_cmd` / `asr_cmd`（`shell=False` 模板参数替换）。

### [x] M2-2 `dm.py` 只读与导航：`dm list`、`dm read`、`notify list`
- **目标文件**：`src/douyin_adb/dm.py`、`tests/test_dm.py`
- **交付要求**：支持列表安全区点击或顶部搜索直达目标会话、进房顶栏精确核验、返回结构化消息列表（自动合并 `sent.jsonl` 中的 `local_transcript`）、支持 `notify list` 读互动消息。

### [x] M2-3 `dm.py` 文字与语音发送：`dm text`、`dm voice`
- **交付要求**：
  - `dm text`：语音态自动切文本态 → 清空 `msg_et` → 安全 IME 输入 → 输入后重查 `发送` bounds → 点击 → 回读验证与红叹号检测 → 记入 `sent.jsonl`；支持 `--dry-run`。
  - `dm voice`：切「按住 说话」态 → `touch.down` 预热 500ms → `audio.play()` → 尾留 400ms → `touch.up`（`--dry-run` 上滑取消）；支持 `--transcript` 记录。

### [x] M2-4 `dm.py` 表情与图片发送：`dm sticker`、`dm image`
- **交付要求**：
  - `dm sticker [--dry-run]`：切文本态 → 表情收藏 Tab → 自动跳过 `+` 管理格 → 点选发送。
  - `dm image [--dry-run]`：`adb push` 校验字节数 → `touch` 刷新 mtime → 广播扫描并轮询 `content query` 入库 → 相册选首图发送 → 清理远端临时文件。

### [x] M2-5 M2 集成验收与子 Agent 审查
- **验收**：Mock Device 全流程状态机离线测试 + 真机只读/`--dry-run` 验收 + **独立子 Agent 审查 M2**。

---

## M3：刷流、多模态看视频、评论、搜索与主页（已完成）

### [x] M3-1 `feed.py` 核心刷流与采集：`feed tab`、`feed info`、`feed next`、`feed capture`
- **目标文件**：`src/douyin_adb/feed.py`、`tests/test_feed.py`
- **交付要求**：支持 `feed tab recommend|follow|friends` 切换推荐/关注/朋友流；`VerticalViewPager` 视口裁剪解析作者/文案/计数/已赞已藏/直播/广告/图文标记；`feed next` 默认自动跳过直播与广告（支持 `--no-skip-live`/`--no-skip-ad`）；`feed capture` 间隔截 3–4 帧拼 `<150KB` 网格图（可选 Pillow）及可选原声录制。

### [x] M3-2 `feed.py` 评论与互动：`comments read/post`、`engage`
- **交付要求**：打开/读取/收起评论抽屉；支持发评与回复指定序号评论；支持 `--like`/`--favorite`/`--follow`/`--share`（先读状态防重复取消，全部支持 `--dry-run`）。

### [x] M3-3 `explore.py`：站内搜索与主页（`search`、`profile`）
- **目标文件**：`src/douyin_adb/explore.py`、`tests/test_explore.py`
- **交付要求**：综合/视频/用户搜索与结果结构化提取；查看本人或他人主页简介、数据与近期作品列表。

### [x] M3-4 M3 集成验收与子 Agent 审查
- **验收**：离线夹具单测全绿 + 真机只读/`--dry-run` 验收 + **独立子 Agent 审查 M3**。

---

## M4：听觉闭环、Agent 开箱体验与开源发布（已完成）

### [x] M4-1 `dm listen`：收听对方语音气泡 + 可选 ASR
- **交付要求**：从 XML `desc` 提取语音时长、核验 `wired_headset` 媒体音量 > 0、点播气泡并调 `record_cmd` 录制、结束后及时停播防连播下一条、可选过 `asr_cmd` 转文字。

### [x] M4-2 Agent Skill 与可选薄 MCP 包装
- **目标文件**：`skills/douyin-adb/SKILL.md`、`src/douyin_adb/mcp_server.py`（`[mcp]` optional extra）
- **交付要求**：`SKILL.md` 固化 `Read-Then-Act` 与 `exit 3` 急停规范；`mcp_server.py` 用 `asyncio.Lock` + 非阻塞/线程 `flock` 绝不卡死事件循环。

### [x] M4-3 开源发布打磨与终审
- **交付要求**：完善 `README.md`（含 OEM 权限清单、3.5mm 双向对录线阻抗/衰减接线图、故障排查）、补齐 `contrib/` 示例、确认 `arch_guard.py` / `pii_check.py` / CI 全绿 + **独立子 Agent 发布前终审**。
