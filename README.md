# Hanime 插件（link-downloader 插件包）

把 get-hanime 的 Hanime 浏览、解析与外部观看能力做成 link-downloader 的可选插件，下载和界面由宿主的原生能力完成。

状态（2026-12-15）：**v0.1.0 已实现并打包**。纯解析、HTTP 客户端与加密会话、yt-dlp 提取器、PySide6 浏览界面（首页/搜索/详情/站点验证引导）、zip 打包脚本以及与 `link-downloader` 宿主（`main` 分支）的完整安装/启用/解析/禁用集成测试均已通过。

## 仓库关系

- 宿主：`link-downloader`（`main` = 插件版开发主线，`linux-port` = 无插件 Linux 功能复刻分支，`upstream-main` = 原作者上游主线支线）。
- 本仓库：只放插件包代码、插件清单、vendored 依赖、打包脚本和自身文档；**不进入宿主的 Linux 发布包**。
- 原 `get-hanime` 仓库保留为原 TUI/爬虫项目；移植到本插件的解析逻辑保留 MIT 署名。

## 目录结构

```text
hanime-plugin/
├── plugin.json                # Host API v1 清单（id=hanime, adult=true）
├── build.py                   # 构建 dist/hanime-<version>.zip
├── src/hanime_plugin/
│   ├── __init__.py            # register(context) 入口
│   ├── parse.py               # 纯 HTML 解析（首页/新旧双搜索布局/详情/标签/挑战检测）
│   ├── client.py              # curl_cffi 客户端、加密 Cookie/UA 持久化、内存缓存
│   ├── extractor.py           # yt-dlp InfoExtractor（HanimeIE）
│   └── ui.py                  # PySide6 浏览页（首页/搜索/详情/外部观看/原生下载/主题同步）
├── vendor/                    # 随包附带的纯 Python 依赖（bs4 / soupsieve / typing_extensions 及许可证）
├── tests/                     # 离线单测（核心/UI/宿主 zip 集成）
├── tools/hanime_feasibility.py # 第 0 阶段诊断脚本
├── docs/                      # 设计文档与可行性报告
├── LICENSE                    # GPL-3.0
└── NOTICE.md                  # 第三方与 get-hanime 署名说明
```

## 构建与安装

1. 构建独立插件 zip（使用宿主 `.venv` 或任意 Python 3.12）：

```bash
python3 build.py
# 生成 dist/hanime-0.1.0.zip
```

2. 在 `link-downloader` 中打开「设置 → 插件 → 从文件安装…」，选择 `dist/hanime-0.1.0.zip`。
3. 在插件列表中启用 **Hanime**，然后**重启软件**生效。
4. 首次打开左侧「插件 → Hanime」页面时，确认 18+ 提示并点击「打开浏览器完成验证」：在独立 Chrome 窗口中等待 `hanime1.me` 通过 Cloudflare 验证并正常显示后，关闭该浏览器窗口即可自动读取并加密保存会话。
5. 之后可直接浏览首页、按关键词/标签/类型搜索、外部观看、点击清晰度加入原生下载，或在宿主首页直接粘贴 `https://hanime1.me/watch?v=...` 解析下载。

## 运行测试

在宿主仓库的虚拟环境下运行全部离线与集成测试（无需外网）：

```bash
/home/harekasa/link-downloader/.venv/bin/python tests/test_core.py -v
/home/harekasa/link-downloader/.venv/bin/python tests/test_ui.py -v
/home/harekasa/link-downloader/.venv/bin/python tests/test_host_integration.py -v
```

## 许可

本插件采用 GPL-3.0，与宿主一致；从 get-hanime 移植的代码保留其 MIT 版权说明。随包附带的第三方依赖（BeautifulSoup / soupsieve / typing_extensions）许可证位于 `vendor/LICENSES/`，详见 [NOTICE.md](NOTICE.md)。
