# Hanime 插件包设计（get-hanime → link-downloader 插件宿主）

状态：v0.1.0 已按本设计实现并通过离线与宿主集成测试。宿主基线已同步到上游 v2.8.1（H0 完成），插件宿主 API v1 已在 `link-downloader` 的 `main` 分支落地（`linux-port` 为无插件 Linux 功能复刻分支，`upstream-main` 为上游支线）。
前置依赖是 [插件宿主设计](</home/harekasa/link-downloader/docs/plugin-system-design.md>)。  
日期：2026-12-15  
目标：独立仓库中的 Hanime 插件包；**不内置于 link-downloader，不随 Linux 版本发布**。

## 1. 目标与范围

把 get-hanime 的站内能力做成一个可安装、可关闭的插件包，通过宿主插件 API 接入原生解析、下载和界面：

- 首页：头版推荐、分类行、类型（genre）入口；
- 搜索：关键词搜索、tags[] / genre 搜索、结果缩略图与标题；
- 详情：海报、标题、1080p/720p/480p 源、标签；
- 观看：首版在插件页面点击清晰度/按钮，用系统默认播放器或浏览器打开源地址（与 get-hanime 的 `xdg-open` 行为一致）；
- 下载：插件页面点清晰度后，通过宿主 API 创建普通解析卡片，并在原生下载队列下载；
- 地址解析：安装并启用插件后，粘贴 `hanime1.me/watch?v=…` 由宿主插件提取器解析；
- 插件可被用户关闭；关闭后宿主恢复基础功能，不加载 Hanime 页面和提取器。

不在首版范围：

- Kitty/Textual 终端界面和终端图形协议；
- 内嵌视频播放器（后续独立增强）；
- 账号登录、收藏、评论、弹幕；
- 全自动、无人工介入的 Cloudflare 绕过；
- 把插件代码、依赖或站点专用选择器放进宿主仓库/发行包。

## 2. 现状与实测依据

### get-hanime

- `kitty_scraper.py`：首页、搜索、详情解析和缩略图下载；模型为 `VideoResult` / `VideoDetail` / `Category` / `HomePageData`。
- `hanime_kitty.py`：Home / Search / VideoDetail 三屏，点击清晰度打开源地址，点标签进搜索；没有下载队列。
- 原 Cloudflare 方案是 `cloudscraper`，当前已不可用。

### link-downloader 与插件宿主

- 宿主当前没有插件系统；需要先按插件宿主设计完成 H0～H3，再接入本插件。
- 宿主的原生能力有解析器注册、下载队列、结果卡片、历史记录、内部浏览器/Cookie 机制，插件将通过 API 复用它们，不复制这些基础功能。

### 第 0 阶段可行性结论（2026-12-15）

详细结果见 [可行性报告](feasibility-report.md)，对插件实现直接相关的事实：

- 无 Cookie 时 `cloudscraper`、`curl_cffi` 都被 Cloudflare 挑战；人工在独立 Chrome 窗口验证后，带 Cookie、匹配 UA 和代理的 `curl_cffi` 可直连首页/关键词搜索/详情（200）。
- 无界面 Chrome 在人工验证后也能读页面；但首版插件 API 不提供页面 DOM 服务，页面读取直接走 HTTP。
- 详情页没有 `<h1>`，主标题在 `h3.video-details-wrapper#shareBtn-title`；`<title>` / `og:title` 清理后可作回退。
- 关键词搜索仍用旧卡片 `.video-item-container`；tags[] / genre 搜索改用新卡片 `.home-rows-videos-wrapper > a[href*="/watch"]` 包住 `.home-rows-videos-title` 和缩略图；没有时长/作者字段。
- 详情 `<source>` 的 `size` 为 720/480/1080（顺序不固定），源和缩略图在 `vdownload.hembed.com`；源与缩略图不要求 Cookie/Referer，支持 Range（1080p 返回 206）。
- 详情标签在 `.video-tags-wrapper` 内，当前为 11 个 `tags[]` 链接；导航里的 genre 和相关推荐里的 query 不能当成本页标签。
- Chrome 的 `--proxy-server` 结尾带斜杠会报 `ERR_NO_SUPPORTED_PROXIES`；代理需规范化为 `scheme://host:port`。
- 验证窗口与直连必须用同一 UA、同一代理；`cf_clearance` 约 1 年有效，会话 Cookie 约 8 小时。

## 3. 设计决策

| 编号 | 决策 | 原因 |
|---|---|---|
| D1 | 插件自己实现 HTTP/解析（curl_cffi），Cloudflare 验证通过宿主 `context.web.capture_site` 人工完成 | 复用宿主的浏览器机制和配置隔离；站点逻辑留在插件 |
| D2 | 视频页做成插件注册的自定义 yt-dlp 提取器 | 粘贴链接、质量列表、下载、过期后的 host `Parser._reparse` 全部自动复用 |
| D3 | 解析函数与网络/浏览器代码分离，解析函数接受 HTML | 用合成 HTML 离线测试；站点改版只改插件解析模块 |
| D4 | 插件页通过 `context.ui.add_page` 注册；内部用 PySide6 自绘，使用宿主主题令牌 | 提供浏览界面但不把宿主内部控件固化为 API |
| D5 | 验证得到的 Cookie/UA 存在插件自己的加密 storage，不写入宿主站点登录 Cookie 目录 | 插件数据自洽；媒体下载本来就不需要页面 Cookie |
| D6 | 插件独立仓库、独立发布、独立版本 | 双线开发；宿主不捆绑，不增加站点专用依赖 |
| D7 | 不移植 cloudscraper，不引入自动绕过服务 | 当前实测无效 |
| D8 | 验证浏览器优先 Chrome/Chromium；验证窗口和直连固定同一 UA，按浏览器主版本选择接近的 `curl_cffi` 指纹 | `cf_clearance` 与 UA/IP 绑定；Edge 手动可过但自动化链路的 UA/指纹匹配未验证 |
| D9 | 首版“观看”用宿主 `ui.open_external` 打开源地址，内嵌播放后续做 | 与原 get-hanime 行为一致，不动宿主媒体能力 |
| D10 | 下载时调用宿主 `tasks.add_url(..., prefer_height=…, auto_download=…)`，走原生解析/下载 | 不复制宿主的结果卡片、队列、续传和历史 |

## 4. 总体架构与数据流

```text
独立插件仓库 hanime-plugin
  register(context)
    ├─ context.extractors.register(HanimeIE, platform_name="Hanime")
    ├─ context.ui.add_page("hanime", "Hanime", HanimePage)
    ├─ context.web.capture_site(...)       → 人工验证，拿 Cookie/UA
    ├─ context.storage / context.network  → 插件加密存储 / 代理
    └─ context.tasks.add_url(...)          → 宿主原任务
                 │
                 ▼
宿主 link-downloader
  Parser（含插件提取器）→ 结果卡片 → DownloadManager → 文件
  插件页面 / 主题 / 通知 / 外部打开
```

详情页点击 1080p 下载：

1. 插件页面调自己的 `HanimeClient.detail(url)`，HTTP 直连取页面；需要验证时调宿主 `context.web.capture_site`。
2. 用户点清晰度后，插件调 `context.tasks.add_url(url, prefer_height=1080, auto_download=True)`。
3. 宿主在解析结果页创建普通卡片，启动 `Parser`，其中使用插件注册的 `HanimeIE`。
4. `HanimeIE` 通过同一个插件客户端取详情（详情缓存通常命中），返回 yt-dlp formats。
5. 宿主解析完成，按高度选中清晰度并交给 `DownloadManager`；用户之后可以暂停/续传/查看历史。

插件页面点击“外部观看”只调用 `context.ui.open_external(source_url)`，不创建下载任务。

## 5. 插件模块设计

以下模块都在独立插件仓库，不在宿主的 `app/` 下。名字可在实现时微调，边界不变。

### 5.1 `parse.py`：纯解析

- 模型：`HanimeVideo`、`HanimeSource(height, url)`、`HanimeTag(kind, label, value, url)`、`HanimeDetail`、`HanimeHome` / `HanimeCategory`。
- 函数：`parse_home(html)`, `parse_search(html)`, `parse_detail(html, page_url)`；URL 构造：
  - 搜索：`urlencode({'query': q, 'type': ''})`（修复原项目直接拼字符串的问题）；
  - 标签：`query`、`tags[]`、`genre` 三种统一成可再次搜索的 URL。
- 同时支持两套搜索结果布局：
  - 旧布局（首页、关键词搜索）：`.video-item-container` 及 `a.video-link`、`img.main-thumb`、`div.title`、`div.duration`、`div.subtitle a`；
  - 新布局（tags[] / genre 搜索）：`.home-rows-videos-wrapper > a[href*="/watch"]`，标题 `.home-rows-videos-title`，缩略图 `.video-card-inner img`；字段允许为空；过滤非 watch 链接和 erolabs 广告。
- 首页/banner 沿用旧选择器（实测 144 个卡片、12 个分类行、18 个 banner 标签、21 个 genre 入口）。
- 详情标题：`h3.video-details-wrapper#shareBtn-title`；回退 `meta[property="og:title"]` / `<title>` 并清理站点后缀。
- 详情标签限定 `.video-tags-wrapper` 内；保留 hashtag/query 旧类型的解析支持。
- `<source size>` 转整数排序（DOM 实测顺序 720/480/1080）；无法解析的源明确报错而不是崩溃。
- 页面判定：识别 Cloudflare 挑战、“无结果”、“站点结构变了”，抛不同类型错误；选择器集中为常量。
- 解析依赖 BeautifulSoup（HTML 解析），随插件包附带；用 `html.parser`，不引入 lxml。

### 5.2 `client.py`：站点客户端与验证

- `HanimeClient`：`home()`、`search(query)`、`search_tag(tag)`、`detail(url)`、`image(url)`；使用 curl_cffi + 代理 + Cookie + UA 请求页面。
- 验证流程：
  1. 发现挑战或没有有效 Cookie 时，调用 `context.web.capture_site(..., profile='main', ...)`；
  2. 宿主打开普通 Chrome 窗口，用户完成验证后关闭，返回 Cookie 列表和 UA；
  3. 插件用 `context.storage.save_secret('session', ...)` 加密保存 Cookie/UA/metadata；
  4. 直连首页验证成功才视为通过；失败显示“需要重新验证”，不在后台线程弹窗、不循环无效请求。
- UA/指纹：记录验证窗口返回的 UA；按其中 Chrome 主版本选择最接近的 `curl_cffi` `chromeN`，显式设置 `Sec-Ch-Ua-Platform: "Linux"`；验证窗口与直连代理都必须使用 `context.network.proxy`，避免 IP/UA 绑定失效。
- 代理/网络异常、403/429、挑战页、解析失败映射成插件页可显示的中文错误；不把 Cookie/源 URL 写日志。
- 短 TTL 内存缓存（首页/搜索 3～5 分钟，详情 10 分钟），不写磁盘正文；供 `HanimeIE` 复用。
- 媒体/缩略图请求可不带页面 Cookie（实测如此），但仍使用相同的 UA/代理；媒体下载由宿主完成。
- 首版不使用宿主的 headless DOM 服务；如果直连失败，提示重新验证或报错。

### 5.3 `extractor.py`：yt-dlp 提取器

- `HanimeIE`，匹配 `https?://(?:www\.)?hanime1\.me/watch\?v=\d+` 等视频页 URL。
- 插件在 `register(context)` 时注册：`context.extractors.register(lambda: HanimeIE(client), platform_name='Hanime')`。
- 返回 `id`、`title`、`webpage_url`、`thumbnail`、`age_limit=18`、`formats`；每个源：
  - `format_id` 可用 `'1080p'` 等；
  - `height` 是整数（来自 `<source size>`），只设 `height`，不伪造宽高比；
  - 可带 UA/Referer，但媒体不依赖 Cookie；
  - 现有 `build_options` 负责生成“1080p / 720p / 480p”选项。
- 不依赖 duration/author 等新布局中缺失的字段。
- 插件禁用后不注册该提取器，宿主按基础解析能力处理 URL。

### 5.4 `ui.py`：插件页面

- 调用 `context.ui.add_page('hanime', 'Hanime', factory, icon=...)`；页面由插件用 PySide6 实现，使用宿主 `context.ui.theme` 颜色/字体，并在主题切换时刷新。
- 内部三个视图：
  - Home：搜索框、banner、分类横向/分块列表、genre 入口；
  - Search：关键词输入、结果列表（旧布局显示时长/作者，新布局只显示标题/图）；标签、类型搜索结果复用同一屏；
  - Detail：海报、标题、清晰度按钮、标签；点击标签回到搜索；每档清晰度提供“外部观看”和“下载”。
- 所有网络/图片加载放插件线程，结果经 `context.ui.run_on_ui` 或 Qt 信号回界面线程；用代次丢弃切屏后的旧结果。
- 下载按钮调用 `context.tasks.add_url(...)`，由宿主切到解析结果页；下载进度、暂停、续传在原生卡片中。
- 外部观看调用 `context.ui.open_external(...)`，仅首版；内嵌播放留待后续。
- 图片默认只做内存缓存，不写入宿主公共封面缓存；缩略图 URL 不需要验证 Cookie。
- 页面首次进入可显示 18+ 提示（manifest `adult: true`），是否显示具体确认步骤可按宿主插件风险策略调整。

### 5.5 对宿主 API 的最低要求

插件依赖下列宿主服务（接口签名见 [插件宿主设计](</home/harekasa/link-downloader/docs/plugin-system-design.md>)）：

| 宿主服务 | 插件用途 |
|---|---|
| `context.ui.add_page / theme / run_on_ui` | 浏览页面、主题一致、线程安全刷新 |
| `context.ui.notify / alert / confirm` | 错误、验证状态和确认 |
| `context.ui.open_external` | 首版外部观看 |
| `context.tasks.add_url(prefer_height, auto_download)` | 原生解析卡片和下载 |
| `context.extractors.register` | yt-dlp 提取器注册 |
| `context.web.capture_site` | 人工 Cloudflare 验证并取 Cookie/UA |
| `context.storage`（含 secret） | 插件配置、加密 Cookie/UA |
| `context.network.proxy` | 与验证浏览器一致的直连出口 |
| `context.log` | 插件日志（带插件 id） |

宿主自身的依赖变更不属于本插件；不把 BeautifulSoup 加入宿主 requirements。宿主的浏览器/Cookie 基础设施在 H0 后按插件宿主设计扩展，不为 Hanime 写站点专用分支。

## 6. 独立仓库与打包

建议目录（名称待定）：

```text
hanime-plugin/
├── plugin.json
├── src/hanime_plugin/
│   ├── __init__.py        # register(context)
│   ├── parse.py
│   ├── client.py
│   ├── extractor.py
│   └── ui.py
├── vendor/                # 附带 BeautifulSoup 及其许可证
├── tests/
├── docs/
├── LICENSE                # GPL-3.0，保留 get-hanime 的 MIT 署名
└── build.py               # 生成 hanime-<版本>.zip
```

- 宿主不包含 `src/hanime_plugin`、不把它加入 `syncPythonCore`、不改 `requirements-linux.txt`；
- 插件包发布为独立 zip；宿主设置里“从文件安装…”安装；
- 插件版本与宿主 API 版本独立；manifest 声明 `api_version`；
- 原 get-hanime 的解析逻辑/代码在移植时保留来源和 MIT 版权说明；插件整体采用与宿主兼容的 GPL-3.0 许可；
- 不在仓库中提交 Hanime 页面正文、Cookie、验证凭据或用户数据。

## 7. 双线里程碑

### 宿主线（前置）

- H0：同步上游 v2.8.1 并完成 Linux 回归；
- H1～H4：按插件宿主设计实现插件运行时、管理界面、API、SDK 和测试；
- API v1 的签名在 H1 开始前冻结，插件线按此契约开发。

### Hanime 插件线（P）

- P0：独立仓库、manifest、fake host 测试夹具、vendored BeautifulSoup、纯解析模块；
- P1：HTTP 客户端、验证流程调用、插件加密存储、`HanimeIE` 注册；
- P2：Home/Search/Detail 页面、标签跳转、外部观看、主题与线程安全；
- P3：原生下载接入、打包、安装/启用/禁用集成测试、发布说明。

验收节点：

- **M1（能解析能下载）**：H0～H3 就绪后，安装插件→启用→粘贴 Hanime 链接→原生卡片显示 1080/720/480→下载与续传。
- **M2（能浏览）**：插件页完成 Home/Search/Detail，标签/类型跳转，外部观看；关闭插件并重启后宿主不加载插件页面/提取器。
- **M3（可发布）**：独立 zip 安装到干净宿主；Linux 发布包不含插件；宿主基础功能回归通过。

## 8. 测试

- **纯解析**：合成 HTML 覆盖新旧搜索布局、无 `<h1>` 的标题回退、`tags[]` 范围、异常 `size`、DOM 乱序源、广告过滤、无结果、挑战页、改版错误。
- **客户端/验证**：fake host 模拟 `web.capture_site` 返回 Cookie/UA，模拟挑战/403/网络失败；确认 UA/代理/存储调用正确，日志不含敏感信息。
- **提取器**：用 fake 客户端校验 formats/info；确认宿主 `build_options` 得到正确清晰度。
- **UI**：fake host 启动插件页，检查页面不阻塞、切换视图后旧请求丢弃、主题刷新生效。
- **集成**：真实宿主安装 zip、启用、验证、浏览器、解析、下载、暂停/续传、禁用重启；安装损坏包/API 不兼容包时宿主不受影响。
- **发布检查**：宿主源码包/构建产物不包含插件文件；插件包自带许可证和依赖声明。

## 9. 风险

| 风险 | 应对 |
|---|---|
| 宿主 v2.8.1 同步或插件 API 迭代导致插件不兼容 | 先完成 H0；API v1 冻结后开发插件；manifest 版本检查；宿主用 fake 插件回归 |
| 插件页面与宿主 UI 风格不一致 | 使用宿主主题令牌；页面工厂/侧栏由宿主统一挂载；不复制宿主私有控件 |
| 验证窗口/直连 UA、代理不一致再次被挑战 | 宿主服务统一返回 UA；插件用同一代理；Chrome 优先；失败时明确重新验证 |
| 站点改版 | 解析器集中、两种布局、结构检测和明确错误；测试夹具固化已知结构 |
| 插件依赖污染宿主环境 | 依赖随插件包附带；宿主只提供通用运行库 |
| 用户误装不可信插件 | 默认关闭、明确信任提示、手动 zip 安装、无自动升级；后续再评估隔离/签名 |
| 内嵌播放需求 | 首版明确只支持外部打开；后续作为独立能力评估 |

## 10. 待确认

1. 独立插件仓库的名字/路径/远端（建议 `hanime-plugin`；宿主 API 文档留在宿主仓库）。
2. 是否接受插件专用第三方依赖随 zip 附带（Hanime 将内置 BeautifulSoup），而不改宿主 requirements。
3. 是否确认基于宿主插件系统的侧栏“插件”分组页面作为延展界面；若希望做成单独窗口/独立进程，需要调整 API 设计。
4. 你的 Edge 反馈已知悉；完整链路目前用 Chrome 验证。若希望验证窗口必须使用 Edge，需要追加一次 Edge UA/指纹匹配验证。
