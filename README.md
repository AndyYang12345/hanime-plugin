# Hanime 插件（link-downloader 插件包）

把 get-hanime 的 Hanime 浏览、解析与外部观看能力做成 link-downloader 的可选插件，下载和界面由宿主的原生能力完成。

状态（2026-12-15）：可行性验证已通过；宿主插件基础设施（运行时、GUI 接入、设置页、网站验证/Cookie 捕获）已在宿主仓库 `link-downloader` 的 `feat/plugin` 分支实现。本仓库的 Hanime 插件代码尚未开始。完整交接、宿主 API 和测试记录见 [HANDOFF.md](</home/harekasa/link-downloader/HANDOFF.md>)。

## 仓库关系

- 宿主：`link-downloader`（上游基线 `main`，Linux 移植基线 `linux-port`，插件宿主开发分支 `feat/plugin`）。
- 本仓库：只放插件包代码、插件清单、依赖和自身文档；**不进入宿主的 Linux 发布包**。
- 原 `get-hanime` 仓库保留为原 TUI/爬虫项目；移植到本插件时保留其解析逻辑和 MIT 署名。

## 当前内容

- [docs/design.md](docs/design.md)：插件包设计（宿主 API 依赖、解析规则、双线里程碑）
- [docs/feasibility-report.md](docs/feasibility-report.md)：第 0 阶段可行性测试结果
- [tools/hanime_feasibility.py](tools/hanime_feasibility.py)：人工过 Cloudflare、读 Cookie、直连验证链路的诊断脚本

## 后续内容

- `plugin.json`、`src/hanime_plugin/`（解析、客户端、yt-dlp 提取器、Qt 页面）
- `vendor/` 中随插件分发的第三方依赖（BeautifulSoup）
- `tests/`、独立插件 zip 构建脚本

## 许可

本插件采用 GPL-3.0，与宿主一致；从 get-hanime 移植的代码保留其 MIT 版权说明。所用第三方依赖（如 BeautifulSoup / bs4）保留各自许可证。
