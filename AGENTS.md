# AI Coding Agent Engineering Guide (`AGENTS.md`)

本文件是所有在本仓库开展**端到端 AI Agent 驱动开发**的最高权威规范（适用于 Antigravity、Claude Code、Codex、Cursor、Gemini CLI 等）。新会话启动后，在修改任何代码前**必须**先通读本文件与 [`DESIGN.md`](DESIGN.md)、[`ROADMAP.md`](ROADMAP.md)。

---

## 1. 项目定位与风格定调

`douyin-adb` 是**轻量、功能全、易长期维护**的开源 Android 真机抖音自动化 CLI / Python SDK / AI Agent 工具箱。

- **克制优于堆砌**：不要照搬重型反检测系统或过度防御（禁止引入 12 步状态机、复杂 SQLite 多态账本、多桶熔断器、账号指纹锁、常驻重型守护进程）。
- **结构干净优于补丁堆叠**：靠清晰的模块边界、包内版本化语义选择器、前景层 AST 解析与离线 XML 夹具测试保证长期稳定。

---

## 2. 不可违背的 8 条架构硬红线（`scripts/arch_guard.py` 机械强制）

1. **极简核心依赖**：`pyproject.toml` 核心 `dependencies` 仅允许 `uiautomator2>=3.2,<4` 与 `PyYAML>=6.0`（及 Python 3.10+ 标准库）。严禁在核心依赖引入 OCR（PaddleOCR/RapidOCR）、PyTorch、Playwright、Selenium、OpenCV 或任何重型 ML 框架；`Pillow`、`mcp` 只能作为 `optional-dependencies`。
2. **严格分层单向依赖**：
   - **纯无设备层**（`parser.py`、`selectors.py`、`runtime.py`、`audio.py`）：严禁 import `uiautomator2`、`adbutils` 或任何上层模块（`device`/`pages`/`dm`/`feed`/`explore`/`doctor`/`cli`/`mcp_server`），必须 100% 支持无真机离线单测。
   - **唯一设备封装层**（`device.py`）：唯一允许 import `uiautomator2` / `adbutils` 的模块，且**必须在 `connect()` 内延迟导入**（确保离线 CI 在仅装 `PyYAML` + `--no-deps -e .` 时可导入测试全包）；`device.py` 严禁反向导入业务或 CLI 模块；不得引入冗余的第二套 `AdbDriver` 抽象。
   - **业务特性层**（`pages.py`、`dm.py`、`feed.py`、`explore.py`、`doctor.py`）：严禁直接 import `uiautomator2` 或 `adbutils`，所有设备操作必须经 `device.py` 封装。
3. **纯净输出流与统一异常/信封契约（`stdout` = 纯 JSON）**：
   - 除 `cli.py`（及 `mcp_server.py`）外，`src/douyin_adb/` 内**严禁调用 `print()`、`builtins.print()`、`pprint`、`sys.stdout.write()` 或 `StreamHandler(sys.stdout)`**；所有日志与警告必须输出到 `stderr`。
   - `cli.py` 入口需将 `warnings` 重定向到 `stderr`，保证 `stdout` 恒为单条合法 JSON 信封：
     `{"ok": bool, "code": str, "data": ..., "error": str | null, "meta": {"device", "page", "ms", "screenshot"}}`。
   - 规范 `code` 与退出码映射（由 `runtime.py` 异常基类 `DouyinAdbError` 统一承载）：
     - `0`: `OK` / `DRY_RUN`
     - `2`: `INVALID_ARGS` / `TARGET_MISMATCH`（`InvalidArgsError` / `TargetMismatchError`）
     - `3`: `RISK_DETECTED`（`RiskDetectedError`）
     - `4`: `UI_ERROR` / `DEVICE_ERROR`（`UiError` / `DeviceError`）
     - `75`: `DEVICE_BUSY`（`DeviceBusyError`）
4. **全仓库零 shell 执行**：全仓库（`src/`、`scripts/`、`tests/`、`contrib/`）严禁 `subprocess(..., shell=True/非字面量False)`、`os.system`、`os.popen`、`asyncio.create_subprocess_shell`，全部传参数列表。
5. **前景层隔离与防跨层误判**：
   - 抖音 41.x 进入聊天室/评论抽屉/搜索页时，`android:id/content` 下被遮挡的底页仍标 `visible-to-user="true"`。
   - `parser.py` 必须先裁剪 `android:id/content` Z 序最顶层的非空全屏子树再解析；房间标题校验必须限定在前景顶栏（`y < 0.12H`）且默认**精确匹配**；`feed info` 必须按可见视口（`0 <= y1 < y2 <= H`）裁剪 `VerticalViewPager`。
6. **版本化选择器打包与禁用混淆 ID**：
   - 选择器 YAML 必须位于包内 `src/douyin_adb/selector_profiles/`（避免与模块 `selectors.py` 同名冲突，通过 `importlib.resources.files("douyin_adb").joinpath("selector_profiles", ...)` 加载）。
   - `base.yaml` 严禁出现抖音短混淆 ID（如 `com.ss.android.ugc.aweme:id/vvx`、`id/mpb`）；仅允许语义属性（`desc`/`text`/`text_regex`）、屏幕区域（按节点中心点归一化判定）、锚点相对槽位与未混淆 ID（如 `msg_et`、`microphone_btn_new`、`tv_title`）。
7. **白名单 AST 隐私脱敏**：
   - `ui dump --sanitize` 必须采用白名单 AST 策略：丢弃 `package != "com.ss.android.ugc.aweme"` 窗口（防 `com.android.systemui` 通知栏泄漏验证码/消息），保留 `base.yaml` 固定 UI 字面量及结构化模板（如 `<USER_N>的头像`、`\d+ 秒的语音消息`、`未读\d+条消息`）以确保脱敏后夹具仍可被 `parser.py` 完整解析，其余 `text`/`content-desc` 一律确定性占位替换。
   - 任何提交到仓库的夹具、文档、测试、示例配置严禁包含真实设备序列号、本机用户名路径、内网/Tailscale IP、真实好友昵称或手机号（由 `scripts/pii_check.py` 阻断）。
8. **四条极简安全底线不可删减**：
   - 按设备序列号加 `flock` 锁（支持 `--lock-timeout`，异步 MCP 场景不得阻塞事件循环）；
   - 私信发送前必须精确校验前景顶栏标题 + 清空 `msg_et` 残稿 + 用完 `try/finally` 恢复原系统输入法；
   - 检测到验证码/人脸/掉登录/账号异常立即中止并返回退出码 `3`，绝不绕过；
   - 所有写命令支持 `--dry-run`，音频注入保持 `play_cmd`/`record_cmd`/`asr_cmd` 通用 Hook（不把特定机型闹钟逻辑塞进核心包）。

---

## 3. 合规与反滥用禁区（“四不接”红线）

严禁编写或合入：
1. 任何验证码识别、滑块/旋转/点选或人脸验证绕过逻辑；
2. 任何抖音私有协议/签名逆向或 Root / LSPosed / Frida 注入代码；
3. 任何多机群控、批量养号刷量或删除风险急停逻辑的改造；
4. 任何绕过权限的批量无水印采集爬虫。

---

## 4. 端到端 AI Agent 标准开发闭环（新会话执行规范）

新会话接手开发时，按以下 6 步严格推进，**禁止跨里程碑一次性堆砌未经验证的大坨代码**：

1. **定向读上下文**：读 `AGENTS.md` → `ROADMAP.md` → `DESIGN.md`（仅读当前里程碑相关章节），确认下一个未完成任务（`[ ]`）。
2. **先立契约与离线夹具测试**：
   - 涉及 XML 解析、选择器或流程状态机的改动，先在 `tests/` 中补离线 `unittest` 用例（用脱敏 XML 夹具或 Mock Device），明确输入输出 JSON 契约。
3. **最小清晰实现**：
   - 保持模块精简（单文件建议 `< 400` 行，核心包总模块数控制在 `~12` 个以内）。
   - 明确记录所有退出码：`0` 成功、`2` 参数/目标不匹配、`3` 风险急停、`4` UI/动作失败、`75` 设备锁忙。
4. **运行强制门禁（全绿才算完成，统一使用 stdlib `unittest`，不写 `pytest` 专属语法）**：
   ```bash
   python3 scripts/arch_guard.py
   python3 scripts/pii_check.py
   python3 -m compileall -q -f src scripts tests
   PYTHONPATH=src python3 -W error::ResourceWarning -m unittest discover -s tests -v
   ```
5. **独立子 Agent 审查（关键里程碑必做）**：
   - 每完成一个里程碑（M1 / M2 / M3 / M4）或核心模块（`parser.py`、`device.py`、`dm.py`、`feed.py`）的大改，**必须**拉起一个独立只读子 Agent 对 `git diff` 做批判性审查（核查：分层红线、真机边界坑、输入法/锁/熄屏清理、PII 泄漏、过度设计），逐项消化有效意见后重跑门禁。
   - 若任务包含多个相互独立的离线子模块（例如同时编写 `parser.py` 单元测试与 `selectors.py` 实现），可拆分并行子 Agent 加速，但最终必须由主会话统一集成并跑通全套门禁。
6. **真机只读/演练验收与干净提交**：
   - 若本机连接了真机（`adb devices` 在线），在合并里程碑前跑只读 `doctor` / `dm list` / `feed info` 与写命令 `--dry-run` 核验（默认不向真实好友发送未授权消息）；
   - 更新 `ROADMAP.md` 对应任务状态为 `[x]`；
   - 使用 **Conventional Commits**（如 `feat(parser): add foreground-layer XML scoping and allowlist sanitizer`），每个任务或里程碑做粒度清晰的提交。

---

## 5. 高频反模式速查（不要再踩这些坑）

- ❌ 在完整 XML 里直接 `target in xml` 校验聊天室（会命中被遮挡的底页消息列表）→ ✅ 只在前景子树 `y < 0.12H` 顶栏做精确匹配。
- ❌ 点击消息列表行左端头像或右端快捷按钮（左进主页、右误发「晚上好/续火花」）→ ✅ 只点行中间文字区 `x ∈ [0.30W, 0.65W]`。
- ❌ 用 `u2.send_keys()` 后不恢复默认输入法、或不重查 `发送` 按钮坐标 → ✅ `try/finally` 恢复原 IME，输入后重查发送键 bounds。
- ❌ 在语音输入态直接找 `msg_et` / 表情 / 相册按钮 → ✅ 写操作前统一检测并切回文本态（点 `desc="文本"`）。
- ❌ `dm image` 裸 `adb push` 后立即开相册 → ✅ `touch` 刷新 mtime + 广播扫描 + 轮询 `content query` 确认入库。
- ❌ 用 `sent.jsonl` 子串匹配来区分对方/我方气泡 → ✅ 几何边距 + 头像 `content-desc` 判归属，`sent.jsonl` 仅用于审计去重与语音转写注释。
- ❌ `svc power stayon usb` 长期常亮 → ✅ 用 `dumpsys window policy` 核验解锁，任务结束 `finally` 及时熄屏。
- ❌ 在 `dm list` 里引入 OCR 引擎 → ✅ 抖音 41.x 会话列表直接解析 `RecyclerView` 子节点 `content-desc`。
