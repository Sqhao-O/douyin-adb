# 贡献指南（Contributing Guide）

欢迎参与 `douyin-adb` 共建！本项目坚持**轻量、克制、夹具驱动离线可测**的开源工程风格——即便本地没有连接真机，也可以基于脱敏 XML 夹具完成核心解析器、选择器与流程逻辑的开发和回归测试。

---

## 1. 合规与反滥用红线（“四不接”原则）

本项目仅定位为**个人单设备真机无障碍辅助与个人 AI Agent 伴随工具**。任何涉及以下内容的 Issue 或 PR 将直接关闭拒收：

1. **拒收验证码/人脸绕过**：不接受任何滑块、点选、旋转验证码识别或人脸验证破解代码（命中风险信号必须返回退出码 `3` 交人工接管）。
2. **拒收协议逆向与注入**：不接受任何抖音私有接口/签名逆向或 Root / Xposed / Frida Hook 代码。
3. **拒收多机群控与刷量**：不接受多设备并发号池调度、批量刷赞/刷评/私信群发或削弱风险急停的改造。
4. **拒收批量爬虫采集**：不接受绕过权限的无水印批量下载器或全网规模化抓取脚本。

---

## 2. 抖音改版后的“5 分钟夹具驱动修复”流程

当抖音 App 改版导致某个控件定位或页面解析失效时：

1. 在真机上运行 `douyin-adb doctor` 定位具体失效的选择器 key。
2. 导出**白名单 AST 脱敏夹具**（自动剔除非抖音窗口并占位替换所有私密文本）：
   ```bash
   douyin-adb ui dump --sanitize --out tests/fixtures/<version>_<page>.xml
   ```
3. 在 `tests/` 中新增离线复现断言，确认失败。
4. 只修改 `src/douyin_adb/selector_profiles/base.yaml` 或对应版本覆写文件（如 `v42.yaml`）——**不要引入抖音短混淆 ID**。
5. 跑通下方全部本地门禁并提交 PR。

---

## 3. 提交前必须通过的检查

```bash
python3 scripts/arch_guard.py
python3 scripts/pii_check.py
python3 -m compileall -q -f src scripts tests
PYTHONPATH=src python3 -W error::ResourceWarning -m unittest discover -s tests -v
```

---

## 4. Commit 与代码规范

- 请先通读 [`AGENTS.md`](AGENTS.md) 了解分层边界、纯净 `stdout` 契约与隐私红线。
- Commit Message 采用 Conventional Commits（例如 `feat(dm): support sticker picker skipping add tile`、`fix(parser): scope title check to foreground header`）。
- 提交 PR 即表示你同意按 [`LICENSE`](LICENSE)（Apache-2.0）授权你的贡献。
