# Hanime 插件（link-downloader）

[![release](https://img.shields.io/github/v/release/AndyYang12345/hanime-plugin?label=release)](https://github.com/AndyYang12345/hanime-plugin/releases)
[![license](https://img.shields.io/badge/license-GPL--3.0-blue.svg)](LICENSE)

把 Hanime1（[hanime1.me](https://hanime1.me)）的浏览、搜索、解析、外部观看和下载接入 [link-downloader](https://github.com/AndyYang12345/link-downloader) 的**个人插件版**。插件自带解析和浏览器验证逻辑，下载、结果卡片、下载队列、断点续传和历史记录由宿主原生能力完成。

本插件的站点解析和浏览逻辑基于我个人的 [hanime1.me Scraper 项目](https://github.com/AndyYang12345/hanime-cli)（仓库 `hanime-cli`，MIT License）。

> **个人编译版本说明**
>
> 本仓库是我个人维护、编译和发布的第三方插件，**不是** link-downloader 原作者或 Hanime1 官方发布的版本。
>
> **目前只适配我个人维护的 link-downloader 插件版**（本 fork 的 `main` 分支，Host Plugin API v1，上游基线 v2.8.1）。不保证适配原作者上游版本，也不适配无插件的 `linux-port` 分支。请勿把它装到其他版本上并期待兼容。

## 原项目来源

本插件的站点解析、浏览数据结构和部分页面行为来自我个人的 **hanime1.me Scraper** 项目：

- 仓库：[AndyYang12345/hanime-cli](https://github.com/AndyYang12345/hanime-cli)（本地参考目录名 `get-hanime`）
- 许可：MIT License，Copyright (c) 2026

原项目是一个独立的 Python 爬虫 / CLI / Textual / Kitty TUI 工具。本插件在其解析与浏览逻辑的基础上重写为 link-downloader 的插件包，并接入宿主的验证窗口、原生下载、侧栏页面和打包流程；两个项目相互独立。

## 兼容性与依赖

| 项目 | 要求 |
|---|---|
| link-downloader 上游基线 | 原作者 `MoyerZhang-Claude/link-downloader` **v2.8.1** |
| 兼容宿主 | 个人 fork `AndyYang12345/link-downloader` 的 **`main`（插件版）分支** |
| 宿主插件 API | `api_version = 1` |
| 插件清单最低宿主版本 | `min_host_version = 2.8.1` |
| 开发和测试时的宿主代码基线 | `a4f881f`；`main` 之后只有分支与文档调整（`26a40e0`） |
| 插件包版本 | `0.1.0`（发布标签 `v0.1.0`） |

宿主需要具备插件宿主功能：设置里的「插件」页、侧栏插件页面、插件提取器注册和 `tasks.add_url` / `web.capture_site` API。原作者上游版和无插件版 `linux-port` 没有这些功能，不能使用本插件。

插件运行依赖由宿主提供（PySide6、yt-dlp、curl_cffi 等）；插件自身在 `vendor/` 中附带 BeautifulSoup、soupsieve、typing_extensions，无需向宿主的 `.venv` 另外安装 pip 包。浏览器验证当前主要在 Chrome 上验证过；其他 Chromium 浏览器（Edge 等）未逐一验证。

## 功能

- **首页 / 分类**：读取首页推荐行、分类和类型入口，带缩略图与影片信息。
- **搜索**：关键词搜索（旧卡片布局）以及标签 / 类型搜索（新卡片布局）；过滤明显的广告卡片。
- **详情页**：标题、封面、作者、标签、清晰度列表（按高度排序：1080p / 720p / 480p 等）。
- **外部观看**：详情页点击「外部观看」用系统默认播放器或浏览器打开视频源地址。
- **原生下载**：点击「下载 1080p」等按钮或「加入解析」，把视频页交给宿主原生解析卡片和下载队列；下载、暂停、续传、历史记录都在宿主界面里完成。
- **粘贴链接**：注册了 yt-dlp 提取器，启用插件后可以直接在宿主首页粘贴 `https://hanime1.me/watch?v=...` 解析。
- **站点验证**：通过宿主的普通浏览器窗口完成 Cloudflare 验证，宿主自动读取 Cookie/User-Agent，插件加密保存会话；可重新验证。
- **18+ 提示**：首次打开插件页需要确认。

不在当前版本范围：内嵌播放器、账号登录/收藏/评论、全自动绕过 Cloudflare、Kitty/Textual 终端界面。

## 快速使用

1. **准备宿主**：使用本 fork 的 link-downloader 插件版 `main` 分支。按[宿主 README](https://github.com/AndyYang12345/link-downloader/blob/main/README.md)安装依赖并启动（`./安装依赖.sh`、`./启动.sh`）。
2. **下载插件包**：到 [v0.1.0 发布页](https://github.com/AndyYang12345/hanime-plugin/releases/tag/v0.1.0) 下载 `hanime-0.1.0.zip`。
3. **安装**：在 link-downloader 中打开「设置 → 插件 → 安装插件…」，选择 zip。
4. **启用并重启**：在插件列表中启用 **Hanime**，重启宿主（启停都在重启后生效）。
5. **完成验证**：打开侧栏「插件 → Hanime」，确认 18+ 提示；点击「打开浏览器完成验证」，在打开的 Chrome 窗口里通过 `hanime1.me` 的 Cloudflare 验证。**正常关闭这个浏览器窗口**后，宿主会自动读取并保存会话。
6. **使用**：回到插件页浏览首页、搜索、打开详情；点击「外部观看」或「下载」；也可以回宿主首页直接粘贴 `https://hanime1.me/watch?v=...`。

首次验证需要能打开 `hanime1.me` 的网络环境。会话过一段时间会失效；再次打开插件页并点「重新验证」即可。

## 从源码构建

需要 Python 3.10+（打包脚本只用标准库；推荐使用宿主的 `.venv`）：

```bash
git clone https://github.com/AndyYang12345/hanime-plugin.git
cd hanime-plugin
python3 build.py
# 生成 dist/hanime-0.1.0.zip
```

把生成的 zip 按「快速使用」里的步骤安装即可。GitHub Releases 上的包是**我个人维护并由本仓库发布的版本**，不是官方发行版。

发布流程：推送 `v*` 标签时，`.github/workflows/release.yml` 会从该标签构建 `dist/hanime-<version>.zip` 并创建 GitHub Release。

## 开发与测试

仓库结构：

```text
hanime-plugin/
├── plugin.json                 # Host API v1 清单（id=hanime, adult=true）
├── build.py                    # 打包 dist/hanime-<version>.zip
├── src/hanime_plugin/
│   ├── __init__.py             # register(context)
│   ├── parse.py                # 纯 HTML 解析：首页 / 新旧搜索布局 / 详情 / 标签 / 挑战检测
│   ├── client.py               # curl_cffi 客户端、加密会话、UA/代理处理
│   ├── extractor.py            # yt-dlp InfoExtractor（HanimeIE）
│   └── ui.py                   # PySide6 插件页：首页 / 搜索 / 详情 / 下载 / 验证
├── vendor/                     # bs4、soupsieve、typing_extensions 及其许可证
├── tests/                      # 离线单元测试、UI 测试、宿主集成测试
├── docs/                       # 设计与可行性记录
├── LICENSE                     # GPL-3.0
└── NOTICE.md                   # 第三方与原项目署名
```

测试不需要外网，使用合成 HTML 和假的 HTTP/浏览器。把 `hanime-plugin` 和 `link-downloader` 放在同一级目录，然后用宿主的虚拟环境运行：

```bash
cd hanime-plugin
../link-downloader/.venv/bin/python tests/test_core.py
../link-downloader/.venv/bin/python tests/test_ui.py
../link-downloader/.venv/bin/python tests/test_host_integration.py
```

`test_host_integration.py` 会构建 zip、安装到临时宿主、启用并重启宿主，检查页面、提取器、原生解析卡片和禁用流程；它需要宿主仓库位于 `../link-downloader`，且是带插件系统的 `main` 分支。

## 已知限制

- **个人版本 / 兼容范围有限**：只适配我的 link-downloader 插件版 `main` 分支；每次宿主或插件升级后可能需要重新验证兼容性。
- **需要人工过 Cloudflare**：没有自动绕过；Cloudflare 升级验证流程后需要更新插件。
- **浏览器验证**：验证窗口用普通 Chromium 窗口完成验证；目前主要验证 Chrome，Edge 等其他浏览器可能可用但未系统验证。验证后必须正常关闭窗口，强制结束进程可能丢失尚未写盘的 Cookie。
- **网络与代理**：宿主设置里的代理会同时用于验证窗口和插件请求；代理格式、地区/网络环境变化可能影响站点访问。
- **只做外部观看**：当前不带内嵌播放器；外部打开的视频地址有有效期，失效后需重新解析。
- **非官方项目**：这不是原作者发布或背书的插件，使用中遇到的问题与风险由使用者和本插件维护者承担。

## 许可与署名

本插件采用 [GPL-3.0](LICENSE)。解析与浏览逻辑基于我的 **hanime1.me Scraper** 项目（[hanime-cli](https://github.com/AndyYang12345/hanime-cli)，MIT License，Copyright (c) 2026）；宿主接口、验证窗口与下载流程使用 **link-downloader** 插件宿主 API。随包的 beautifulsoup4、soupsieve、typing_extensions 保留各自许可证，详见 [NOTICE.md](NOTICE.md) 和 `vendor/LICENSES/`。

本项目的原版应用版权归原作者 **MoyerZhang-Claude** 所有；本仓库仅包含独立插件代码、打包脚本和文档。

## 相关链接

- 本仓库：[AndyYang12345/hanime-plugin](https://github.com/AndyYang12345/hanime-plugin)
- 适配宿主：[AndyYang12345/link-downloader](https://github.com/AndyYang12345/link-downloader)（`main` 插件版）
- 原版项目：[MoyerZhang-Claude/link-downloader](https://github.com/MoyerZhang-Claude/link-downloader)
- 原项目（hanime1.me Scraper）：[AndyYang12345/hanime-cli](https://github.com/AndyYang12345/hanime-cli)
