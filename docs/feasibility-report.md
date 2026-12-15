# Hanime 移植第 0 阶段可行性报告

日期：2026-12-15  
结论：**可行性通过**。首次通过人工浏览器完成 Cloudflare 验证后，已验证“保存 Cookie/UA → curl_cffi 直连页面/搜索/详情/媒体”和“同配置目录无界面浏览器读取页面”两条路径；同时发现站点结构有变化，解析规则需要按实测调整。

测试工具：[hanime_feasibility.py](../tools/hanime_feasibility.py)（阶段 0 诊断脚本）。

## 1. 测试环境

- 项目：`link-downloader` 的 Linux fork，分支 `linux-port`；
- 浏览器：Google Chrome 146.0.7680.177（Linux，X11）；
- 直连指纹：`curl_cffi 0.16.3`，`impersonate='chrome146'`，UA 统一为
  `Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36`；
- 代理：沿用环境变量 `HTTPS_PROXY=http://127.0.0.1:7897/`，浏览器和直连请求使用同一出口；
- 页面解析：BeautifulSoup 4.15.0 + `html.parser`。

人工验证使用独立临时配置目录 `/tmp/hanime-feas-profile`，以普通窗口（不带远程调试端口）打开 `hanime1.me`，验证通过后由用户关闭窗口。随后用同一配置目录启动无界面 Chrome，通过 CDP 读出 Cookie 和 UA，再关闭无界面浏览器做直连测试。全程没有保存或输出页面正文、标题、Cookie 值、视频地址。

## 2. Cloudflare / 传输结果

### 2.1 验证前

- 直接请求首页：`403`、`cf-mitigated: challenge`；
- `cloudscraper 1.2.71`：`403` 挑战页；
- `curl_cffi` 无 Cookie：`403` 挑战页；
- 现有 `browser.Browser(headless=True)` 用无 Cookie 配置打开：长时间停在“请稍候…”挑战页。

### 2.2 人工验证后

浏览器里得到 6～7 个 Cookie，包含：

- `cf_clearance`（`.hanime1.me`，`Secure`、`HttpOnly`，到期时间约 1 年后，即 2027-12-15）；
- `hanime1_session`、`XSRF-TOKEN`（会话，约 8 小时后到期）；
- `_ga`、`_ga_2JNTSFQYRQ`（统计）。

结果：

- **同配置目录的无界面 Chrome** 能打开首页和详情页，页面正常渲染；
- **curl_cffi 直连**（Cookie + 同一 UA + 同一代理）首页、搜索、详情均返回 `200`，没有 `cf-mitigated`；
- 直连首页约 233 KB，页面内容完整；不需要额外登录账号；
- 无界面浏览器的 `document.readyState` 可能是 `interactive` 而不是 `complete`，但 DOM 已经完整。实现时不能等 `complete`，应该轮询内容选择器。

### 2.3 代理参数踩坑

- 环境里的 `HTTPS_PROXY` 结尾带 `/`。把原样的 `http://127.0.0.1:7897/` 传给 Chrome 的 `--proxy-server` 会得到 `ERR_NO_SUPPORTED_PROXIES`，页面显示“无法访问此网站”；
- 改成不带结尾斜杠的 `http://127.0.0.1:7897` 后正常；
- Chrome 的 `--proxy-server` 应统一规范化为 `scheme://host:port`（不带路径和结尾斜杠）。直连客户端可以继续使用原始代理 URL。

### 2.4 UA / 指纹

- `cf_clearance` 与发起验证时的浏览器 UA、出口 IP 绑定。验证窗口和直连请求使用相同的 UA、代理和 Cookie 后通过；
- 使用和 Chrome 主版本一致的 `curl_cffi` 指纹（这里 `chrome146`），并设置 `Sec-Ch-Ua-Platform: "Linux"`；不指定时 `curl_cffi` 默认会声称 macOS，最好显式对齐；
- 用户反馈 Edge 可以正常通过 Cloudflare；本轮自动化链路只用 Chrome 验证，**Edge 作为验证浏览器时的 UA/指纹匹配尚未验证**。

## 3. 站点结构结果

### 3.1 首页

- `.video-item-container` 144 个；
- `#home-banner-wrapper`、`#home-rows-wrapper` 均存在；
- `a.horizontal-row-title` 12 个；banner 标签 18 个；genre 入口 21 个；main nav 链接 15 个；
- 144 个旧卡片都包含 `a.video-link`、`img.main-thumb`、`div.title`、`div.duration`、`div.subtitle a`、`div.stat-item`，get-hanime 的旧卡片字段目前仍可用。

### 3.2 搜索：存在两套卡片布局

- **关键词搜索**（`/search?query=test&type=`）：`200`，27 个 `.video-item-container`，仍是旧布局；
- **tags[] / genre 搜索**：`200`，没有 `.video-item-container`，改用新布局：

```text
div.home-rows-videos-wrapper
  a[href="/watch?v=..."]              # 无 class，包住整张卡片
    div.home-rows-videos-div.search-videos.hover-lighter
      div.video-card-inner
        img
        div.home-rows-videos-title    # 标题
```

- 新布局一个页面约有 42 个 `home-rows-videos-div`，其中 41 个是 watch 卡片，1 个是非视频广告；需要按 `href` 和 `erolabs` 过滤；
- 新卡片只有标题、缩略图和链接，没有 duration/author/stats；不能要求这些字段一定存在；
- 搜索页存在 `a[href*="page="]` 翻页链接，但 get-hanime 原来也只有首屏；本期按首屏移植还是顺带做翻页，可以在实现时定。

### 3.3 详情页

- 旧解析依赖的 `<h1>` **已经不存在**；
- 标题主选择器是 `h3.video-details-wrapper#shareBtn-title`；
  - `<title>` 与 `meta[property="og:title"]` 用原来的分隔符规则清理后，和该 `h3` 文本一致；可作为回退；
  - `<title>` 长度为 44，`og:title` 为 31，清理后标题长度为 18（长度仅用于确认两边一致，未输出文本）；
- `<video#player>` 存在，包含 3 个 `<source>`，`size` 属性为 `720`、`480`、`1080`（DOM 顺序不是从高到低，必须按数字排序）；
- 源地址域名：`vdownload.hembed.com`；poster 存在；
- 标签：`.video-tags-wrapper` 内有 11 个 `tags[]` 链接；没有 hashtag 类型的内容标签；`genre` 链接（36 个）主要在导航栏，不是页面标签；
- 详情页其余的 `query` / `genre` 搜索链接主要来自相关推荐和导航，不能当成页面标签。

### 3.4 媒体与缩略图

- 详情页 1080p 源：`206`、`video/mp4`、`Content-Range: bytes 0-4095/110498985`，支持 Range，因此多连接分段下载可用；
- 媒体测试的四种组合都成功：带/不带 Cookie、带/不带 Referer 均为 `206`；
- 首页缩略图：`200 image/jpeg`，同样不要求 Cookie 和 Referer，域名也在 `vdownload.hembed.com`；
- 所以下载的直接媒体请求不需要 Cloudflare 验证；页面 HTML 才需要。实现时为了稳健可以继续带 UA 和 Referer，但不应依赖页面 Cookie 才去下载。
- 未验证直接媒体 URL 的有效期和失效表现；按现有 `Parser._reparse` 机制设计过期重解析。

### 3.5 直连/无界面结果对比

首页、详情页在直连与无界面浏览器里解析出的结构计数一致（144 个旧卡片、banner、12 个分类行；详情页 3 个源、11 个标签）。因此：

- 正常页面读取以 curl_cffi 直连为主；
- 无界面浏览器读 DOM 作为直连失败时的备选；需要验证窗口的 Cookie 与 UA 支持。

## 4. 对设计稿的影响

1. **数据解析（5.1）**：新增“新旧两套搜索结果布局”的解析；详情标题改用 `h3.video-details-wrapper#shareBtn-title`，回退清理 `<title>`/`og:title`；标签优先限定在 `.video-tags-wrapper`；源高度按数字排序。
2. **传输（5.2）**：直连路径已实测通过；无界面浏览器路径也已实测通过；验证流程确定为一次性人工完成。HTTP 指纹应根据浏览器主版本选择最接近的 `chromeN`。
3. **提取器（5.3）**：媒体直连不依赖 Cookie/Referer；`formats` 的 `height` 来自 `size`；不要求每个卡片都有 duration/author。
4. **宿主浏览器 API**：必须规范化 Chrome 的 `--proxy-server`（去掉结尾斜杠）；验证窗口与直连使用同一 UA 和代理；主路径优先 Chrome/Chromium，Edge 需再确认 UA 绑定后再决定是否纳入。
5. **界面**：新布局的结果卡片只有图/标题，不显示时长和作者；旧布局搜索结果仍显示这些字段。标签/类型搜索进入新布局。
6. **第 0 阶段状态**：通过，可进入解析核心实现。后续已确定改为独立插件包形态，宿主接口见 [plugin-system-design.md](</home/harekasa/link-downloader/docs/plugin-system-design.md>)，本文结果继续适用于插件内部。

## 5. 仍未验证 / 后续阶段要确认

- Edge 作为验证浏览器时的 Cookie、UA 和 curl_cffi 指纹匹配；
- 用完整 yt-dlp 提取器下载（`Parser` / `DownloadManager` / 续传 / 失败重解析）的端到端流程；
- `cf_clearance` 约一年有效期在实际使用中是否会因 IP/UA 变化提前失效，以及失效后的提示和重新验证；
- tags[]/genre 搜索的翻页参数与新布局的分页行为；
- 媒体直链的有效期、下载过程中失效的处理；
- 站点可能继续 A/B 测试或改版，需要保留结构检测和明确的错误提示。

## 6. 临时数据

- 诊断 profile 暂存在 `/tmp/hanime-feas-profile`（内有验证 Cookie 和浏览器缓存，权限 0700）；正式功能实现完成后应删除。
- 测试产生的结构化探针脚本在 `/tmp/hanime_structure_probe*.py`，不包含 Cookie/页面内容。
- 没有运行真实视频下载，只通过了 Range 请求读取前 4 KB。
