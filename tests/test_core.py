"""Hanime 插件核心（解析、客户端、验证持久化、yt-dlp 提取器）离线单元测试。"""
from __future__ import annotations

import json
import sys
import time
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
HOST_ROOT = PLUGIN_ROOT.parent / 'link-downloader'

# 优先加载插件自身的 src/ 和 vendor/（确保不依赖宿主安装 bs4）
for p in (str(PLUGIN_ROOT / 'src'), str(PLUGIN_ROOT / 'vendor')):
    if p not in sys.path:
        sys.path.insert(0, p)

from hanime_plugin import parse  # noqa: E402
from hanime_plugin.client import (  # noqa: E402
    HanimeClient,
    HanimeClientError,
    VerificationRequiredError,
    choose_impersonate,
    cookies_for_url,
    filter_site_cookies,
    normalize_proxy,
    sanitize_error,
)
from hanime_plugin.extractor import HanimeIE  # noqa: E402


# ---------------------------------------------------------------- 合成 HTML 夹具

HOME_HTML = """<!doctype html>
<html><head><title>Hanime1.me</title></head><body>
<div id="main-nav-home">
  <a href="/search?genre=%E8%A3%8F%E7%95%AA">裏番</a>
  <a href="/search?genre=3D">3D</a>
  <a href="/search?genre=%E6%9F%A5%E7%9C%8B%E6%9B%B4%E5%A4%9A">查看更多</a>
  <a href="/search?genre=%E8%A3%8F%E7%95%AA">裏番</a>
</div>
<div class="banner-outer">
  <img src="https://vdownload.hembed.com/thumbnail/406658h.jpg" />
  <div id="home-banner-wrapper">
    <h1>頭版精選測試動畫</h1>
    <h4 class="hidden-xs">測試作者 · 10K次觀看</h4>
    <div class="hidden-sm hidden-md">
      <span>純愛</span><span>1080p</span>
    </div>
    <a class="home-banner-play-btn">播放</a>
  </div>
</div>
<div id="home-rows-wrapper">
  <a class="horizontal-row-title" href="/search?genre=%E8%A3%8F%E7%95%AA">最新裏番查看更多arrow_forward_ios</a>
  <div>
    <div class="video-item-container" title="完整標題 A">
      <a class="video-link" href="/watch?v=1001"></a>
      <img class="main-thumb" src="https://vdownload.hembed.com/thumbnail/1001.jpg" />
      <div class="duration">18:30</div>
      <div class="stat-item"><i>thumb_up</i>95%</div>
      <div class="stat-item"><i>visibility</i>12萬</div>
      <div class="title">標題 A</div>
      <div class="subtitle"><a href="/search?query=AuthorA">作者A</a></div>
    </div>
    <div class="video-item-container" title="廣告">
      <a class="video-link" href="https://erolabs.example/ad"></a>
      <img class="main-thumb" src="https://ads.example/1.jpg" />
      <div class="title">廣告</div>
    </div>
  </div>
</div>
</body></html>
"""

SEARCH_OLD_HTML = """<!doctype html>
<html><body>
<div id="main-nav-home"><a href="/search?genre=3D">3D</a></div>
<div class="video-item-container" title="舊佈局卡片一">
  <a class="video-link" href="/watch?v=2001"></a>
  <img class="main-thumb" src="https://vdownload.hembed.com/thumbnail/2001.jpg" />
  <div class="duration">12:00</div>
  <div class="stat-item"><i>icon</i>98%</div>
  <div class="stat-item"><i>icon</i>5萬</div>
  <div class="title">舊佈局卡片一</div>
  <div class="subtitle"><a href="/search?query=S">社團S</a></div>
</div>
<div class="video-item-container" title="廣告項">
  <a class="video-link" href="https://erodalabs.com/play"></a>
</div>
<div class="pagination">
  <a href="/search?query=test&type=&page=2">2</a>
</div>
</body></html>
"""

SEARCH_NEW_HTML = """<!doctype html>
<html><body>
<div id="main-nav-home"><a href="/search?genre=3D">3D</a></div>
<div class="home-rows-videos-wrapper">
  <a href="/watch?v=3001">
    <div class="home-rows-videos-div search-videos hover-lighter">
      <div class="video-card-inner">
        <img src="https://vdownload.hembed.com/thumbnail/3001.jpg" />
        <div class="home-rows-videos-title">新佈局卡片一</div>
      </div>
    </div>
  </a>
  <a href="https://erolabs.com/promo">
    <div class="home-rows-videos-div search-videos">
      <div class="video-card-inner">
        <img src="https://ads.example/promo.jpg" />
        <div class="home-rows-videos-title">非視頻廣告</div>
      </div>
    </div>
  </a>
  <a href="/watch?v=3002">
    <div class="home-rows-videos-div search-videos">
      <div class="video-card-inner">
        <img data-src="https://vdownload.hembed.com/thumbnail/3002.jpg" />
        <div class="home-rows-videos-title">新佈局卡片二</div>
      </div>
    </div>
  </a>
</div>
<a href="/search?tags%5B%5D=tag1&page=1">1</a>
<a href="/search?tags%5B%5D=tag1&page=3">3</a>
</body></html>
"""

DETAIL_HTML = """<!doctype html>
<html>
<head>
  <title>測試詳情標題\xa0-\xa0H動漫\xa0-\xa0Hanime1.me</title>
  <meta property="og:title" content="測試詳情標題 - Hanime1.me" />
</head>
<body>
  <div id="main-nav-home">
    <a href="/search?genre=%E8%A3%8F%E7%95%AA">裏番</a>
  </div>
  <video id="player" poster="https://vdownload.hembed.com/poster/9999.jpg">
    <source size="720" src="https://vdownload.hembed.com/9999-720p.mp4?sig=abc" type="video/mp4" />
    <source size="480" src="https://vdownload.hembed.com/9999-480p.mp4?sig=def" type="video/mp4" />
    <source size="1080" src="https://vdownload.hembed.com/9999-1080p.mp4?sig=ghi" type="video/mp4" />
    <source size="bad" src="https://vdownload.hembed.com/9999-bad.mp4" type="video/mp4" />
  </video>
  <h3 class="video-details-wrapper" id="shareBtn-title">測試詳情標題</h3>
  <a id="video-artist-name" href="/search?query=StudioX">StudioX</a>
  <div class="video-tags-wrapper">
    <a href="/search?tags%5B%5D=%E7%B4%94%E6%84%9B">純愛(12)</a>
    <a href="/search?tags%5B%5D=%E6%A0%A1%E5%9C%92">校園(3)</a>
    <a href="/search?query=%E5%8E%9F%E5%89%B5">#原創</a>
  </div>
  <div class="related-videos">
    <a href="/search?query=unrelated">相關推薦不應當成標籤</a>
  </div>
</body>
</html>
"""

DETAIL_NO_H3_HTML = """<!doctype html>
<html>
<head>
  <meta property="og:title" content="回退標題測試 - H動漫" />
  <title>回退標題測試 - Hanime1.me</title>
</head>
<body>
  <video id="player">
    <source size="720p" src="https://vdownload.hembed.com/555-720.mp4" />
  </video>
</body>
</html>
"""

CHALLENGE_HTML = """<!doctype html>
<html><head><title>Just a moment...</title></head>
<body><div id="challenge-platform" class="cf-chl-widget">Checking...</div></body></html>
"""

EMPTY_SEARCH_HTML = """<!doctype html>
<html><body>
<div id="main-nav-home"><a href="/search?genre=3D">3D</a></div>
<form action="/search"><input name="query" /></form>
<div class="home-rows-videos-wrapper"></div>
</body></html>
"""


# ---------------------------------------------------------------- Fake Host 上下文

@dataclass
class FakeCapture:
    cookies: list[dict[str, Any]]
    user_agent: str
    browser: str = 'Chrome'
    profile: str = 'main'
    captured_at: float = field(default_factory=time.time)


class FakeStorage:
    def __init__(self) -> None:
        self.jsons: dict[str, Any] = {}
        self.secrets: dict[str, bytes] = {}

    def load_json(self, name: str, default: Any = None) -> Any:
        return self.jsons.get(name, default)

    def save_json(self, name: str, data: Any) -> None:
        self.jsons[name] = data

    def load_secret(self, name: str) -> bytes | None:
        return self.secrets.get(name)

    def save_secret(self, name: str, data: bytes) -> None:
        self.secrets[name] = bytes(data)


class FakeLog:
    def __init__(self) -> None:
        self.entries: list[tuple[str, str]] = []

    def info(self, msg: str) -> None:
        self.entries.append(('info', msg))

    def warning(self, msg: str) -> None:
        self.entries.append(('warning', msg))

    def error(self, msg: str) -> None:
        self.entries.append(('error', msg))


class FakeNetwork:
    def __init__(self, proxy: str = '') -> None:
        self.proxy = proxy


class FakeWeb:
    def __init__(self, capture: Any = None) -> None:
        self.capture = capture
        self.calls: list[dict[str, Any]] = []

    def capture_site(self, url: str, **kwargs: Any) -> Any:
        self.calls.append({'url': url, **kwargs})
        return self.capture


class FakeContext:
    def __init__(self, *, proxy: str = '', capture: Any = None) -> None:
        self.storage = FakeStorage()
        self.log = FakeLog()
        self.network = FakeNetwork(proxy)
        self.web = FakeWeb(capture)


class FakeResp:
    def __init__(self, status_code: int = 200, text: str = '', content: bytes | None = None,
                 headers: dict[str, str] | None = None) -> None:
        self.status_code = status_code
        self.text = text
        self.content = content if content is not None else text.encode('utf-8')
        self.headers = headers or {}


class FakeHttpSession:
    def __init__(self, routes: dict[str, FakeResp], calls: list[dict[str, Any]]) -> None:
        self.routes = routes
        self.calls = calls
        self.closed = False

    def get(self, url: str, *, headers=None, cookies=None, timeout=None) -> FakeResp:
        self.calls.append({'url': url, 'headers': dict(headers or {}), 'cookies': dict(cookies or {})})
        for key, resp in self.routes.items():
            if key == url or (key.endswith('*') and url.startswith(key[:-1])):
                return resp
        return FakeResp(404, 'not found')

    def close(self) -> None:
        self.closed = True


# ---------------------------------------------------------------- 测试用例

class ParseTests(unittest.TestCase):
    def test_parse_home(self):
        home = parse.parse_home(HOME_HTML)
        self.assertIsNotNone(home.banner)
        self.assertEqual(home.banner.title, '頭版精選測試動畫')
        self.assertEqual(home.banner.url, 'https://hanime1.me/watch?v=406658')
        self.assertEqual(home.banner_tags, ('純愛', '1080p'))
        self.assertEqual(len(home.categories), 1)
        self.assertEqual(home.categories[0].name, '最新裏番')
        self.assertEqual(len(home.categories[0].videos), 1)
        v = home.categories[0].videos[0]
        self.assertEqual((v.video_id, v.title, v.duration, v.likes, v.views, v.author),
                         ('1001', '標題 A', '18:30', '95%', '12萬', '作者A'))
        self.assertEqual([g.label for g in home.genres], ['裏番', '3D'])

    def test_parse_search_old_and_new_layouts(self):
        old_res = parse.parse_search(SEARCH_OLD_HTML, 'https://hanime1.me/search?query=test&type=')
        self.assertEqual(old_res.layout, 'old')
        self.assertEqual(len(old_res.videos), 1)
        self.assertEqual(old_res.videos[0].video_id, '2001')
        self.assertEqual(old_res.videos[0].author, '社團S')
        self.assertTrue(old_res.has_next)
        self.assertIn('page=2', old_res.next_url)

        new_res = parse.parse_search(SEARCH_NEW_HTML, 'https://hanime1.me/search?tags%5B%5D=tag1&page=2')
        self.assertEqual(new_res.layout, 'new')
        self.assertEqual([v.video_id for v in new_res.videos], ['3001', '3002'])
        self.assertEqual(new_res.videos[0].title, '新佈局卡片一')
        self.assertEqual(new_res.videos[1].thumbnail, 'https://vdownload.hembed.com/thumbnail/3002.jpg')
        self.assertEqual(new_res.page, 2)
        self.assertTrue(new_res.has_next)
        self.assertIn('page=3', new_res.next_url)
        self.assertIn('page=1', new_res.prev_url)

    def test_parse_search_empty_vs_broken_structure(self):
        empty = parse.parse_search(EMPTY_SEARCH_HTML)
        self.assertEqual(empty.layout, 'empty')
        self.assertEqual(empty.videos, ())
        with self.assertRaises(parse.StructureError):
            parse.parse_search('<html><body><h1>Completely unrelated site</h1></body></html>')

    def test_parse_detail_title_sources_sorting_and_tags_scope(self):
        detail = parse.parse_detail(DETAIL_HTML, 'https://hanime1.me/watch?v=9999')
        self.assertEqual(detail.video_id, '9999')
        self.assertEqual(detail.title, '測試詳情標題')
        self.assertEqual(detail.author, 'StudioX')
        self.assertEqual(detail.poster, 'https://vdownload.hembed.com/poster/9999.jpg')
        # 按整数高度降序排列，过滤非数字 bad
        self.assertEqual([s.height for s in detail.sources], [1080, 720, 480])
        # 只保留 .video-tags-wrapper 内标签，不包含导航 genre 和相关推荐 query
        self.assertEqual([(t.kind, t.label) for t in detail.tags],
                         [('tags[]', '純愛'), ('tags[]', '校園'), ('query', '#原創')])

    def test_parse_detail_fallback_title(self):
        detail = parse.parse_detail(DETAIL_NO_H3_HTML, 'https://hanime1.me/watch?v=555')
        self.assertEqual(detail.title, '回退標題測試')
        self.assertEqual([s.height for s in detail.sources], [720])

    def test_challenge_detection(self):
        with self.assertRaises(parse.ChallengeError):
            parse.parse_home(CHALLENGE_HTML)
        with self.assertRaises(parse.ChallengeError):
            parse.parse_search(CHALLENGE_HTML)
        with self.assertRaises(parse.ChallengeError):
            parse.parse_detail(CHALLENGE_HTML, 'https://hanime1.me/watch?v=1')

    def test_url_builders(self):
        self.assertIn('query=%E6%B8%AC%E8%A9%A6', parse.build_search_url('測試'))
        self.assertIn('page=2', parse.build_search_url('abc', page=2))
        self.assertIn('tags%5B%5D=tag1', parse.build_tag_url('tag1'))
        # 翻页 URL 构造：保留原参数并替换页码
        p5 = parse.build_page_url('https://hanime1.me/search?tags%5B%5D=tag1&page=2', 5)
        self.assertIn('tags%5B%5D=tag1', p5)
        self.assertIn('page=5', p5)
        self.assertNotIn('page=2', p5)
        p1 = parse.build_page_url(p5, 1)
        self.assertNotIn('page=', p1)
        self.assertIn('tags%5B%5D=tag1', p1)


class ClientAndExtractorTests(unittest.TestCase):
    def _sample_capture(self) -> FakeCapture:
        return FakeCapture(
            cookies=[
                {'name': 'cf_clearance', 'value': 'secret-cf-val', 'domain': '.hanime1.me', 'path': '/'},
                {'name': 'hanime1_session', 'value': 'secret-sess', 'domain': 'hanime1.me', 'path': '/'},
                {'name': 'other_site', 'value': 'ignore-me', 'domain': '.example.com', 'path': '/'},
            ],
            user_agent='Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36',
            browser='Chrome',
        )

    def test_helpers(self):
        self.assertEqual(choose_impersonate('Chrome/146.0.0.0', {'chrome136', 'chrome146'}), 'chrome146')
        self.assertEqual(choose_impersonate('Chrome/150.0.0.0', {'chrome136', 'chrome146'}), 'chrome146')
        self.assertEqual(choose_impersonate('Firefox/130.0', {'chrome146'}), 'chrome')
        self.assertEqual(normalize_proxy('socks://127.0.0.1:7897/'), 'socks5://127.0.0.1:7897/')
        self.assertEqual(normalize_proxy('127.0.0.1:7897'), 'http://127.0.0.1:7897')
        cleaned = sanitize_error(RuntimeError('fail https://vdownload.hembed.com/x.mp4?sig=123 cf_clearance=AAA'))
        self.assertNotIn('sig=123', cleaned)
        self.assertNotIn('AAA', cleaned)
        kept = filter_site_cookies(self._sample_capture().cookies)
        self.assertEqual({c['name'] for c in kept}, {'cf_clearance', 'hanime1_session'})
        picked = cookies_for_url(kept, 'https://hanime1.me/watch?v=1')
        self.assertEqual(picked['cf_clearance'], 'secret-cf-val')

        # 宿主代理为空时跟随环境/系统代理
        from unittest import mock
        ctx_empty = FakeContext(proxy='')
        c_empty = HanimeClient(ctx_empty, session_factory=lambda imp, p: FakeHttpSession({}, []))
        with mock.patch('hanime_plugin.client.getproxies', return_value={'all': 'socks://127.0.0.1:7897/'}):
            self.assertEqual(c_empty.proxy, 'socks5://127.0.0.1:7897/')

    def test_client_verify_persist_and_fetch(self):
        ctx = FakeContext(proxy='http://127.0.0.1:7897/', capture=self._sample_capture())
        http_calls: list[dict[str, Any]] = []
        created: list[tuple[str, str]] = []
        routes = {
            parse.HOME_URL: FakeResp(200, HOME_HTML),
            'https://hanime1.me/watch?v=9999': FakeResp(200, DETAIL_HTML),
            'https://vdownload.hembed.com/thumbnail/1001.jpg': FakeResp(200, content=b'\xff\xd8\xff\xe0img'),
        }

        def factory(impersonate: str, proxy: str):
            created.append((impersonate, proxy))
            return FakeHttpSession(routes, http_calls)

        client = HanimeClient(ctx, session_factory=factory)
        self.assertFalse(client.has_session)
        with self.assertRaises(VerificationRequiredError):
            client.home()

        # 触发验证并加密保存
        sd = client.verify_in_browser()
        self.assertIsNotNone(sd)
        self.assertTrue(client.has_session)
        self.assertIn('session.json', ctx.storage.secrets)
        # 日志不得泄露 Cookie 值
        for _, msg in ctx.log.entries:
            self.assertNotIn('secret-cf-val', msg)
            self.assertNotIn('secret-sess', msg)

        # 新实例自动从加密存储恢复
        client2 = HanimeClient(ctx, session_factory=factory)
        self.assertTrue(client2.has_session)
        home = client2.home()
        self.assertEqual(len(home.categories), 1)
        self.assertEqual(created[-1][1], 'http://127.0.0.1:7897/')
        self.assertEqual(http_calls[-1]['headers']['Sec-Ch-Ua-Platform'], '"Linux"')
        self.assertIn('cf_clearance', http_calls[-1]['cookies'])

        # 缓存命中：第二次 home() 不发请求
        before = len(http_calls)
        client2.home()
        self.assertEqual(len(http_calls), before)

        # 图片请求不发送页面 Cookie，且命中内存缓存
        img1 = client2.image('https://vdownload.hembed.com/thumbnail/1001.jpg')
        self.assertEqual(img1, b'\xff\xd8\xff\xe0img')
        self.assertEqual(http_calls[-1]['cookies'], {})
        before_img = len(http_calls)
        img2 = client2.image('https://vdownload.hembed.com/thumbnail/1001.jpg')
        self.assertEqual(img2, img1)
        self.assertEqual(len(http_calls), before_img)

    def test_client_cancel_verify_and_challenge_response(self):
        ctx = FakeContext(capture=None)
        client = HanimeClient(ctx, session_factory=lambda imp, p: FakeHttpSession({}, []))
        self.assertIsNone(client.verify_in_browser())
        self.assertFalse(client.has_session)

        # 403 / cf-mitigated 响应转为 VerificationRequiredError
        ctx.web.capture = self._sample_capture()
        client.verify_in_browser()
        client2 = HanimeClient(
            ctx,
            session_factory=lambda imp, p: FakeHttpSession(
                {parse.HOME_URL: FakeResp(403, CHALLENGE_HTML, headers={'cf-mitigated': 'challenge'})}, []
            ),
        )
        with self.assertRaises(VerificationRequiredError):
            client2.home(use_cache=False)

    def test_extractor_and_host_build_options(self):
        ctx = FakeContext(capture=self._sample_capture())
        routes = {'https://hanime1.me/watch?v=9999': FakeResp(200, DETAIL_HTML)}
        client = HanimeClient(ctx, session_factory=lambda imp, p: FakeHttpSession(routes, []))
        client.verify_in_browser()

        ie = HanimeIE(client)
        self.assertTrue(ie.suitable('https://hanime1.me/watch?v=9999'))
        self.assertTrue(ie.suitable('https://www.hanime1.me/watch?v=9999&foo=bar'))
        self.assertFalse(ie.suitable('https://example.com/watch?v=9999'))

        info = ie._real_extract('https://hanime1.me/watch?v=9999')
        self.assertEqual(info['id'], '9999')
        self.assertEqual(info['title'], '測試詳情標題')
        self.assertEqual(info['age_limit'], 18)
        self.assertEqual(info['vd_subfolder'], 'hanime')
        self.assertEqual([f['height'] for f in info['formats']], [1080, 720, 480])
        self.assertNotIn('width', info['formats'][0])

        # 自定义与关闭独立下载目录
        ctx.storage.save_json('prefs.json', {'separate_download_dir': True, 'download_subfolder': 'my-hanime'})
        self.assertEqual(ie._real_extract('https://hanime1.me/watch?v=9999')['vd_subfolder'], 'my-hanime')
        ctx.storage.save_json('prefs.json', {'separate_download_dir': False})
        self.assertNotIn('vd_subfolder', ie._real_extract('https://hanime1.me/watch?v=9999'))

        # 私密模式：外部目录使用点号隐藏目录（适配鸿蒙无法建 .nomedia）；开启 App 私有库时带 @app/ 前缀
        ctx.storage.save_json('prefs.json', {'private_save': True})
        self.assertEqual(ie._real_extract('https://hanime1.me/watch?v=9999')['vd_subfolder'], '.hanime')
        ctx.storage.save_json('prefs.json', {'separate_download_dir': True, 'download_subfolder': 'my-hanime',
                                              'private_save': True})
        self.assertEqual(ie._real_extract('https://hanime1.me/watch?v=9999')['vd_subfolder'], '.my-hanime')
        ctx.storage.save_json('prefs.json', {'separate_download_dir': True, 'download_subfolder': 'my-hanime',
                                              'use_app_private': True, 'private_save': True})
        self.assertEqual(ie._real_extract('https://hanime1.me/watch?v=9999')['vd_subfolder'], '@app/my-hanime')
        ctx.storage.save_json('prefs.json', {'separate_download_dir': True, 'download_subfolder': 'my-hanime',
                                              'private_save': False, 'use_app_private': False})
        self.assertEqual(ie._real_extract('https://hanime1.me/watch?v=9999')['vd_subfolder'], 'my-hanime')

        # 验证与宿主 core.build_options 兼容
        if HOST_ROOT.is_dir():
            if str(HOST_ROOT) not in sys.path:
                sys.path.append(str(HOST_ROOT))
            from app import core
            options = core.build_options(info)
            video_opts = [o for o in options if o.kind == 'video']
            self.assertEqual([o.res for o in video_opts], [1080, 720, 480])
            self.assertEqual([o.format for o in video_opts], ['1080p', '720p', '480p'])
            self.assertFalse(any('无音轨' in o.label for o in video_opts))

    def test_detail_js_source_hls_and_download_page_fallback(self):
        # 1. 空 <video id="player"> + 内联 JS `const source = '...m3u8?a=1&amp;b=2'`
        js_watch_html = """<!doctype html><html><head>
        <meta property="og:image" content="https://cdn.example.com/poster/410082.jpg" />
        <title>JS 源測試 - H動漫 - Hanime1.me</title></head><body>
        <h3 id="shareBtn-title">JS 源測試</h3>
        <video id="player"></video>
        <script>const source = 'https://cdn.example.com/410082-1080p.m3u8?sig=abc&amp;exp=999';</script>
        </body></html>"""
        d_js = parse.parse_detail(js_watch_html, 'https://hanime1.me/watch?v=410082')
        self.assertEqual(len(d_js.sources), 1)
        self.assertEqual(d_js.sources[0].height, 1080)
        self.assertEqual(d_js.sources[0].url, 'https://cdn.example.com/410082-1080p.m3u8?sig=abc&exp=999')
        self.assertEqual(d_js.poster, 'https://cdn.example.com/poster/410082.jpg')

        # 2. 空 <video id="player"> 且 watch 页无任何源时，客户端自动回退到 /download?v=410080
        empty_watch_html = """<!doctype html><html><head><title>空播放器 - Hanime1.me</title></head>
        <body><h3 id="shareBtn-title">空播放器</h3><video id="player"></video></body></html>"""
        dl_page_html = """<!doctype html><html><head>
        <meta property="og:image" content="https://cdn.example.com/poster/410080.jpg" />
        <title>下載 空播放器 - H動漫 - Hanime1.me</title></head><body>
        <a data-url="https://cdn.example.com/410080-1080p.mp4?k=1&amp;t=2">下載 1080p</a>
        <a data-url="https://cdn.example.com/410080-720p.mp4?k=1&amp;t=2">下載 720p</a>
        </body></html>"""

        ctx = FakeContext(capture=self._sample_capture())
        routes = {
            'https://hanime1.me/watch?v=410080': FakeResp(200, empty_watch_html),
            'https://hanime1.me/download?v=410080': FakeResp(200, dl_page_html),
            'https://hanime1.me/watch?v=410082': FakeResp(200, js_watch_html),
            'https://hanime1.me/download?v=410082': FakeResp(404, ''),
        }
        client = HanimeClient(ctx, session_factory=lambda imp, p: FakeHttpSession(routes, []))
        client.verify_in_browser()

        ie = HanimeIE(client)
        info_dl = ie._real_extract('https://hanime1.me/watch?v=410080')
        self.assertEqual([f['height'] for f in info_dl['formats']], [1080, 720])
        self.assertEqual(info_dl['formats'][0]['url'], 'https://cdn.example.com/410080-1080p.mp4?k=1&t=2')
        self.assertNotIn('protocol', info_dl['formats'][0])

        info_hls = ie._real_extract('https://hanime1.me/watch?v=410082')
        self.assertEqual(info_hls['formats'][0]['protocol'], 'm3u8_native')
        self.assertEqual(info_hls['formats'][0]['format_id'], '1080p-hls')


if __name__ == '__main__':
    unittest.main()
