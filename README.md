# Hanime 插件（link-downloader）

[![release](https://img.shields.io/github/v/release/AndyYang12345/hanime-plugin?label=release)](https://github.com/AndyYang12345/hanime-plugin/releases)
[![license](https://img.shields.io/badge/license-GPL--3.0-blue.svg)](LICENSE)

> **🔞 18+ 警告**：本项目涉及成人内容，未满 18 岁请勿下载、安装或使用。请遵守所在地区法律法规和目标网站规则。本项目仅供个人技术研究、学习交流，与 `hanime1.me` 及其关联方没有任何隶属、合作或授权关系。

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

## 免责声明与使用限制

本插件是个人开发的技术参考实现，仅用于技术研究、学习和交流，不提供任何内容服务或商业化服务，也不是 link-downloader 原作者的官方发行版。本项目不建议在公开平台宣传、搬运或引流。

### 数据来源

- 仅通过用户本机发起的常规网络请求，访问目标网站公开显示的页面和媒体地址；
- 不访问原站后端数据库，不调用未公开接口，不进行注入攻击、绕过授权或访问控制，也不获取非公开的用户隐私数据；
- Cloudflare 等人机验证由用户在普通浏览器窗口中手动完成；本插件不包含自动绕过或破解机制；
- 会话 Cookie 仅保存在用户本机，由用户自行管理和清除。

### 使用限制

- 本项目涉及成人内容（R18）；使用者应确认已满 18 岁，并自行遵守所在地区法律法规、监管要求和目标网站规则；
- 仅用于技术研究、学习和个人使用，不提供商业化服务，不得用于任何非法用途；
- 不得利用本项目传播违法信息、侵犯他人著作权、隐私权或其他合法权益，也不得规避网站访问控制、付费机制或版权保护；
- 本项目只作为技术参考，不构成对原站服务的替代，也不代表原站的观点或政策。

### 版权归属与原站内容边界

- 原站的视频、图片、文字、页面内容及其相关知识产权归 `https://hanime1.me/` 或原始制作、发行方所有；本插件不提供、不拥有、不主张任何内容权利；
- 本仓库只包含插件源码、打包脚本、离线测试（使用合成 HTML）、项目文档、CI 配置和第三方依赖，不包含原站视频、图片、文字页面、账号凭据或私有接口数据；
- 本插件没有独立的内容服务器、镜像站或内容分发网络；页面和缩略图请求由用户本机发起，用户通过宿主主动下载的文件只保存在用户自己的设备上，本插件不负责其后续传播；
- 界面和文档中的站点名称、链接只用于说明技术对象和操作步骤，不代表授权、合作、认可或站方背书。

### 责任豁免

- 本插件按“现状”提供，不保证可用性、完整性、准确性和实时性；站点改版、接口变化或验证机制更新可能导致不可用；
- 使用或无法使用本插件产生的一切后果由使用者自行承担，本插件及其维护者不承担任何直接或间接责任；
- 建议通过原站官方渠道支持内容创作者和网站运营者。

如原站、权利人或其他相关方认为本项目行为不当，请通过 [GitHub Issues](https://github.com/AndyYang12345/hanime-plugin/issues) 联系维护者；核实后将调整、限制或移除相关功能。

（免责声明的结构与措辞参考了 [Han1meViewer](https://github.com/AndyYang12345/Han1meViewer) 项目的声明。）

## 兼容性与依赖

| 项目 | 要求 |
|---|---|
| link-downloader 上游基线 | 原作者 `MoyerZhang-Claude/link-downloader` **v2.8.1** |
| 兼容宿主 | 个人 fork `AndyYang12345/link-downloader` 的 **`main`（插件版）分支** |
| 宿主插件 API | `api_version = 1` |
| 插件清单最低宿主版本 | `min_host_version = 2.8.1` |
| 开发和测试时的宿主代码基线 | `v2.9.0-plugin.2`（Linux 桌面版 + Android 插件版，含 `tasks.add_urls`、`subfolder`、`web.fetch`、跨端媒体源协议与点开头隐藏目录支持） |
| 插件包版本 | `0.5.0`（桌面与 Android 通用包） |

宿主需要具备插件宿主功能：设置里的「插件」页、侧栏插件页面、插件提取器注册和 `tasks.add_url` / `web.capture_site` API。原作者上游版和无插件版 `linux-port` 没有这些功能，不能使用本插件。

插件运行依赖由宿主提供（PySide6、yt-dlp、curl_cffi 等）；插件自身在 `vendor/` 中附带 BeautifulSoup、soupsieve、typing_extensions，无需向宿主的 `.venv` 另外安装 pip 包。浏览器验证当前主要在 Chrome 上验证过；其他 Chromium 浏览器（Edge 等）未逐一验证。

## 功能

- **首页 / 分类**：读取首页推荐行、分类和类型入口，带缩略图与影片信息。
- **搜索**：关键词搜索（旧卡片布局）以及标签 / 类型搜索（新卡片布局）；过滤明显的广告卡片。
- **详情页与内置播放器**：标题、封面、作者、标签、清晰度列表（按高度排序：1080p / 720p / 480p 等）；内置基于系统 `libmpv` 的播放器，支持进度拖动、无缝切换清晰度、倍速、音量、双击/按 `F` 全屏、方向键快进退与空格暂停（缺少 `libmpv` 时自动降级为外部播放）。
- **观看列表与自定义多收藏夹**：支持新建、重命名、删除自定义收藏夹，支持跨收藏夹移动、导出/导入 JSON 备份；观看列表与任意收藏夹均支持 **「▶ 顺序播放」** 与 **「🔀 随机播放」**，并在详情页实时切换顺序/随机及播完自动下一项。
- **独立下载目录与管理页**：内置「管理」面板，默认将 Hanime 下载独立存放在 `<宿主下载目录>/hanime/`（支持自定义子目录名，也可开启按收藏夹名再分一层子目录如 `hanime/精选`），支持一键打开下载目录、清理缓存与维护会话。
- **私密保存与按收藏夹自定义目录**：设置里打开「私密保存」后目录名前自动加 `.`（默认 `hanime` → `.hanime`，Linux/macOS 上为隐藏目录），关闭即恢复普通目录；每个收藏夹可单独覆盖私密策略（跟随全局 / 私密 / 普通），也可以填写自己的目录名（私密时在该目录名前加 `.`，如 `.精选` / `精选`）。Android 在「管理 → 独立下载目录」和「收藏夹 → 目录设置」里设置；桌面版在「管理」页和收藏夹工具栏里设置。需要宿主 `v2.9.0-plugin.2` 及以上（旧宿主会去掉开头的 `.`）。
- **观看历史与断点续播**：自动记录观看时间与播放进度，下次打开详情页自动从上次进度继续播放，支持单条/批量删除或清空。
- **鼠标拖拽框选与批量操作**：在首页、搜索、观看列表和历史记录页面按住鼠标左键拖拽即可拉出半透明选框批量选中多个视频（也支持 `Ctrl` 多选、`Shift` 范围选、卡片左上角勾选框与右键菜单），选好后可一键指定清晰度**批量下载**、**批量加入解析**或**批量加入观看列表**。
- **外部观看**：详情页点击「外部观看」用系统默认播放器或浏览器打开视频源地址。
- **原生下载**：点击「下载 1080p」等按钮、「加入解析」或使用批量下载，把视频页交给宿主原生解析卡片和下载队列；下载、暂停、续传、下载历史都在宿主界面里完成。
- **粘贴链接**：注册了 yt-dlp 提取器，启用插件后可以直接在宿主首页粘贴 `https://hanime1.me/watch?v=...` 解析。
- **站点验证**：通过宿主的普通浏览器窗口完成 Cloudflare 验证，宿主自动读取 Cookie/User-Agent，插件加密保存会话；可重新验证。
- **18+ 提示**：首次打开插件页需要确认。

不在当前版本范围：账号登录/收藏/评论、全自动绕过 Cloudflare、Kitty/Textual 终端界面。

## 快速使用

1. **准备宿主**：使用本 fork 的 link-downloader 插件版 **`v2.9.0-plugin.2`** 及以上（Linux 桌面版或 Android 插件版 APK `com.videodl.plugin`）。
2. **下载插件包**：到 [v0.5.0 发布页](https://github.com/AndyYang12345/hanime-plugin/releases/tag/v0.5.0) 下载 `hanime-0.5.0.zip`（桌面与手机共用同一个 zip）。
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
# 生成 dist/hanime-0.5.0.zip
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
│   ├── anim.py                 # 缩略图飞入目标小动画与按钮脉冲反馈
│   ├── library.py              # 观看列表、自定义多收藏夹、历史进度与顺序/随机播放队列
│   ├── download_paths.py       # 下载子目录策略：全局私密保存 + 收藏夹自定义目录 / 私密覆盖
│   ├── player.py               # 内置 libmpv 播放器（QOpenGLWidget Render API、全屏、快捷键）
│   ├── selection.py            # 流式布局、可选卡片与鼠标拖拽框选
│   └── ui.py                   # PySide6 插件页：首页 / 搜索 / 详情播放 / 列表 / 收藏夹 / 历史 / 管理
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
../link-downloader/.venv/bin/python tests/test_library.py
../link-downloader/.venv/bin/python tests/test_ui.py
../link-downloader/.venv/bin/python tests/test_host_integration.py
```

`test_host_integration.py` 会构建 zip、安装到临时宿主、启用并重启宿主，检查页面、提取器、原生解析卡片和禁用流程；它需要宿主仓库位于 `../link-downloader`，且是带插件系统的 `main` 分支。

## 已知限制

- **个人版本 / 兼容范围有限**：只适配我的 link-downloader 插件版 `main` 分支；每次宿主或插件升级后可能需要重新验证兼容性。
- **需要人工过 Cloudflare**：没有自动绕过；Cloudflare 升级验证流程后需要更新插件。
- **浏览器验证**：验证窗口用普通 Chromium 窗口完成验证；目前主要验证 Chrome，Edge 等其他浏览器可能可用但未系统验证。验证后必须正常关闭窗口，强制结束进程可能丢失尚未写盘的 Cookie。
- **网络与代理**：宿主设置里的代理会同时用于验证窗口和插件请求；代理格式、地区/网络环境变化可能影响站点访问。
- **内置播放器依赖系统 `libmpv`**：内置播放通过 `ctypes` 调用系统 `libmpv.so.2` 结合 `QOpenGLWidget` Render API 渲染（Ubuntu/Debian 可通过 `sudo apt install libmpv2` 安装）；若环境缺少 `libmpv`，可点「外部播放」使用系统播放器，且视频直链有有效期，失效后需重新解析。
- **非官方项目**：这不是原作者发布或背书的插件，使用中遇到的问题与风险由使用者和本插件维护者承担。

## 许可与署名

本插件采用 [GPL-3.0](LICENSE)。解析与浏览逻辑基于我的 **hanime1.me Scraper** 项目（[hanime-cli](https://github.com/AndyYang12345/hanime-cli)，MIT License，Copyright (c) 2026）；宿主接口、验证窗口与下载流程使用 **link-downloader** 插件宿主 API。随包的 beautifulsoup4、soupsieve、typing_extensions 保留各自许可证，详见 [NOTICE.md](NOTICE.md) 和 `vendor/LICENSES/`。

本项目的原版应用版权归原作者 **MoyerZhang-Claude** 所有；本仓库仅包含独立插件代码、打包脚本、离线测试、文档和第三方依赖，不包含原站内容或登录凭据。

## 相关链接

- 本仓库：[AndyYang12345/hanime-plugin](https://github.com/AndyYang12345/hanime-plugin)
- 适配宿主：[AndyYang12345/link-downloader](https://github.com/AndyYang12345/link-downloader)（`main` 插件版）
- 原版项目：[MoyerZhang-Claude/link-downloader](https://github.com/MoyerZhang-Claude/link-downloader)
- 原项目（hanime1.me Scraper）：[AndyYang12345/hanime-cli](https://github.com/AndyYang12345/hanime-cli)
