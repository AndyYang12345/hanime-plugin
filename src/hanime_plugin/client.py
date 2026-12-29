"""Hanime1 HTTP 客户端、Cookie/UA 加密持久化与验证管理。"""
from __future__ import annotations

import json
import re
import sys
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse
from urllib.request import getproxies

from . import parse

SESSION_SECRET_KEY = 'session.json'
DEFAULT_CHROME_UA = (
    'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36'
)

HOME_CACHE_TTL = 240.0       # 4 分钟
SEARCH_CACHE_TTL = 240.0     # 4 分钟
DETAIL_CACHE_TTL = 600.0     # 10 分钟
IMAGE_CACHE_MAX_ITEMS = 80
IMAGE_CACHE_MAX_BYTES = 24 * 1024 * 1024

_CHROME_MAJOR_RE = re.compile(r'Chrome/(\d+)\.', re.I)


class HanimeClientError(RuntimeError):
    """请求失败或网络错误。"""


class VerificationRequiredError(HanimeClientError):
    """没有有效验证会话或遭遇 Cloudflare 挑战，需用户人工验证。"""


@dataclass(frozen=True)
class SessionData:
    cookies: tuple[dict[str, Any], ...]
    user_agent: str
    browser: str = ''
    captured_at: float = 0.0

    @property
    def has_clearance(self) -> bool:
        now = time.time()
        for c in self.cookies:
            if c.get('name') != 'cf_clearance' or not c.get('value'):
                continue
            exp = c.get('expires')
            if isinstance(exp, (int, float)) and 0 < exp < now:
                continue
            return True
        return False


def sanitize_error(exc: BaseException) -> str:
    """脱敏异常文字：隐藏 URL（可能带签名参数）和 Cookie 值。"""
    text = re.sub(r'https?://\S+', '<url>', str(exc) or '')
    text = re.sub(r'(cf_clearance|hanime1_session|XSRF-TOKEN)=[^;\s]+', r'\1=<redacted>', text)
    return f'{type(exc).__name__}: {text[:240]}' if text else type(exc).__name__


def normalize_proxy(proxy: str) -> str:
    value = (proxy or '').strip()
    if not value:
        return ''
    if '://' not in value:
        value = 'http://' + value
    if value.startswith('socks://'):
        value = 'socks5://' + value[len('socks://'):]
    return value


def extract_chrome_major(user_agent: str) -> int:
    m = _CHROME_MAJOR_RE.search(user_agent or '')
    return int(m.group(1)) if m else 0


def choose_impersonate(user_agent: str, supported: set[str] | None = None) -> str:
    """按 UA 里的 Chrome 主版本选择 curl_cffi 最接近的指纹。"""
    major = extract_chrome_major(user_agent)
    if supported is None:
        try:
            from typing import get_args
            from curl_cffi.requests.impersonate import BrowserTypeLiteral
            supported = set(get_args(BrowserTypeLiteral))
        except Exception:  # noqa: BLE001
            supported = set()
    if major > 0 and supported:
        for n in range(major, 98, -1):
            name = f'chrome{n}'
            if name in supported:
                return name
    return 'chrome'


def sec_ch_ua_platform() -> str:
    if sys.platform.startswith('win'):
        return '"Windows"'
    if sys.platform == 'darwin':
        return '"macOS"'
    return '"Linux"'


def domain_matches(cookie_domain: str, host: str) -> bool:
    d = (cookie_domain or '').lower().lstrip('.')
    host = (host or '').lower()
    return bool(d) and (host == d or host.endswith('.' + d))


def filter_site_cookies(cookies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """只保留与 hanime1.me 相关的 Cookie，不把浏览器的其它站点 Cookie 存进插件数据。"""
    kept: list[dict[str, Any]] = []
    for c in cookies or []:
        if not isinstance(c, dict):
            continue
        domain = (c.get('domain') or '').lower()
        name = (c.get('name') or '').strip()
        value = c.get('value')
        if not name or not value:
            continue
        if domain_matches(domain, 'hanime1.me') or 'hanime1.me' in domain:
            kept.append({
                'name': name,
                'value': str(value),
                'domain': c.get('domain') or '.hanime1.me',
                'path': c.get('path') or '/',
                'expires': c.get('expires'),
                'secure': bool(c.get('secure', False)),
                'httpOnly': bool(c.get('httpOnly', False)),
                'session': bool(c.get('session', False)),
            })
    return kept


def cookies_for_url(cookies: tuple[dict[str, Any], ...] | list[dict[str, Any]], url: str) -> dict[str, str]:
    parsed = urlparse(url)
    host = (parsed.hostname or '').lower()
    path = parsed.path or '/'
    now = time.time()
    picked: dict[str, str] = {}
    for c in sorted(cookies, key=lambda x: len(x.get('path') or '/')):
        name = c.get('name') or ''
        value = c.get('value') or ''
        if not name or not value:
            continue
        if not domain_matches(c.get('domain') or '', host):
            continue
        cp = c.get('path') or '/'
        if not path.startswith(cp):
            continue
        exp = c.get('expires')
        if isinstance(exp, (int, float)) and 0 < exp < now:
            continue
        picked[name] = value
    return picked


def _default_session_factory(impersonate: str, proxy: str) -> Any:
    from curl_cffi import requests as cr
    sess = cr.Session(impersonate=impersonate)
    if proxy:
        sess.proxies = {'http': proxy, 'https': proxy}
    return sess


class HanimeClient:
    """负责 Hanime1 的页面抓取、验证会话保存与内存缓存。"""

    def __init__(self, context: Any, *, session_factory: Any = None):
        self.context = context
        self._session_factory = session_factory or _default_session_factory
        self._lock = threading.RLock()
        self._session_data: SessionData | None = None
        self._http: Any = None
        self._http_key: tuple[str, str] = ('', '')
        self._cache: dict[str, tuple[float, Any]] = {}
        self._image_cache: OrderedDict[str, bytes] = OrderedDict()
        self._image_bytes = 0
        self._load_saved_session()

    # ------------------------------------------------------------ 会话管理

    def _load_saved_session(self) -> None:
        try:
            raw = self.context.storage.load_secret(SESSION_SECRET_KEY)
        except Exception as e:  # noqa: BLE001
            self.context.log.warning(f'读取已保存的验证会话失败：{sanitize_error(e)}')
            return
        if not raw:
            return
        try:
            data = json.loads(raw.decode('utf-8'))
            cookies = filter_site_cookies(data.get('cookies') or [])
            ua = str(data.get('user_agent') or '').strip()
            if cookies and ua:
                self._session_data = SessionData(
                    cookies=tuple(cookies),
                    user_agent=ua,
                    browser=str(data.get('browser') or ''),
                    captured_at=float(data.get('captured_at') or 0.0),
                )
        except Exception as e:  # noqa: BLE001
            self.context.log.warning(f'解析已保存的验证会话失败：{sanitize_error(e)}')

    def save_capture(self, capture: Any) -> SessionData:
        """把 context.web.capture_site() 的结果过滤并加密保存。"""
        cookies = filter_site_cookies(getattr(capture, 'cookies', None) or [])
        ua = str(getattr(capture, 'user_agent', '') or '').strip()
        browser = str(getattr(capture, 'browser', '') or '').strip()
        captured_at = float(getattr(capture, 'captured_at', time.time()) or time.time())
        if not ua:
            raise HanimeClientError('验证结果缺少浏览器标识（User-Agent）')
        if not cookies:
            raise VerificationRequiredError('没有读到 Hanime1 的验证 Cookie，请确认页面完成加载后再关闭验证窗口。')
        payload = {
            'cookies': cookies,
            'user_agent': ua,
            'browser': browser,
            'captured_at': captured_at,
        }
        self.context.storage.save_secret(
            SESSION_SECRET_KEY,
            json.dumps(payload, ensure_ascii=False).encode('utf-8'),
        )
        sd = SessionData(cookies=tuple(cookies), user_agent=ua, browser=browser, captured_at=captured_at)
        with self._lock:
            self._session_data = sd
            self._reset_http_locked()
            self._cache.clear()
        self.context.log.info(
            f'已保存 Hanime 验证会话（browser={browser or "unknown"}, cookies={len(cookies)}, '
            f'cf_clearance={sd.has_clearance}）'
        )
        return sd

    def verify_in_browser(self, *, browser: str = 'Chrome') -> SessionData | None:
        """打开宿主验证窗口让用户人工通过 Cloudflare。用户取消返回 None。"""
        platform = str(getattr(self.context, 'platform', 'desktop') or 'desktop')
        if platform != 'desktop':
            msg = '请在打开的页面中等待 Hanime1 完成 Cloudflare 验证并正常显示首页，然后点击右上角「完成」。'
            target_browser = 'WebView'
        else:
            msg = '请在打开的浏览器窗口中等待 Hanime1 完成 Cloudflare 验证并正常显示首页，然后关闭该浏览器窗口。'
            target_browser = browser
        capture = self.context.web.capture_site(
            parse.HOME_URL,
            profile='main',
            title='Hanime 站点验证',
            message=msg,
            browser=target_browser,
        )
        if capture is None:
            return None
        return self.save_capture(capture)

    def clear_session(self) -> None:
        with self._lock:
            self._session_data = None
            self._reset_http_locked()
            self._cache.clear()
        try:
            self.context.storage.save_secret(SESSION_SECRET_KEY, b'{}')
        except Exception:  # noqa: BLE001
            pass

    @property
    def session_data(self) -> SessionData | None:
        with self._lock:
            return self._session_data

    @property
    def has_session(self) -> bool:
        with self._lock:
            return self._session_data is not None and bool(self._session_data.cookies)

    @property
    def user_agent(self) -> str:
        with self._lock:
            if self._session_data and self._session_data.user_agent:
                return self._session_data.user_agent
            return DEFAULT_CHROME_UA

    @property
    def proxy(self) -> str:
        explicit = normalize_proxy(self.context.network.proxy)
        if explicit:
            return explicit
        # 宿主代理为空表示「跟随系统代理」：按 https -> http -> all 读取并规范化 socks://
        env_proxies = getproxies()
        for key in ('https', 'http', 'all'):
            val = normalize_proxy(env_proxies.get(key) or '')
            if val:
                return val
        return ''

    # ------------------------------------------------------------ HTTP 与缓存

    def _reset_http_locked(self) -> None:
        if self._http is not None:
            try:
                self._http.close()
            except Exception:  # noqa: BLE001
                pass
            self._http = None
            self._http_key = ('', '')

    def _get_http(self, ua: str, proxy: str) -> Any:
        impersonate = choose_impersonate(ua)
        key = (impersonate, proxy)
        with self._lock:
            if self._http is None or self._http_key != key:
                self._reset_http_locked()
                self._http = self._session_factory(impersonate, proxy)
                self._http_key = key
            return self._http

    def _base_headers(self, ua: str, referer: str = '') -> dict[str, str]:
        headers = {
            'User-Agent': ua,
            'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
            'Sec-Ch-Ua-Platform': sec_ch_ua_platform(),
        }
        if referer:
            headers['Referer'] = referer
        return headers

    def _cache_get(self, key: str) -> tuple[bool, Any]:
        with self._lock:
            entry = self._cache.get(key)
            if entry is None:
                return False, None
            expires_at, value = entry
            if time.monotonic() > expires_at:
                self._cache.pop(key, None)
                return False, None
            return True, value

    def _cache_set(self, key: str, value: Any, ttl: float) -> None:
        with self._lock:
            self._cache[key] = (time.monotonic() + ttl, value)

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()

    def _use_host_web_fetch(self) -> bool:
        """移动端（Android / 鸿蒙）优先使用宿主 WebView 发起请求，无需 curl_cffi 扩展。"""
        web = getattr(self.context, 'web', None)
        return bool(web is not None and getattr(web, 'supports_fetch', False))

    def _fetch_html(self, url: str, *, referer: str = parse.HOME_URL, timeout: float = 25.0) -> str:
        sd = self.session_data
        if sd is None or not sd.cookies:
            raise VerificationRequiredError('尚未完成 Hanime 站点验证，请点击「站点验证」完成 Cloudflare 验证。')

        if self._use_host_web_fetch():
            headers = {'Referer': referer} if referer else {}
            try:
                resp = self.context.web.fetch(url, headers=headers, timeout=timeout, binary=False)
            except Exception as e:  # noqa: BLE001
                self.context.log.warning(f'WebView 请求页面失败：{sanitize_error(e)}')
                raise HanimeClientError(f'无法连接 Hanime1，请检查网络或代理设置（{sanitize_error(e)}）') from None
            status = int(getattr(resp, 'status', 0) or 0)
            html = str(getattr(resp, 'text', '') or '')
            if parse.is_challenge_html(html):
                raise VerificationRequiredError('Cloudflare 验证已失效或被拦截，请重新点击「站点验证」。')
            if status in (403, 429, 503):
                raise VerificationRequiredError(f'站点拒绝访问（HTTP {status}），请重新完成站点验证。')
            if status >= 400 or (status == 0 and not html):
                raise HanimeClientError(f'页面加载失败（HTTP {status}）')
            return html

        proxy = self.proxy
        http = self._get_http(sd.user_agent, proxy)
        headers = self._base_headers(sd.user_agent, referer=referer)
        cookies = cookies_for_url(sd.cookies, url)
        if not cookies:
            raise VerificationRequiredError('已保存的验证 Cookie 已过期，请重新完成站点验证。')

        try:
            resp = http.get(url, headers=headers, cookies=cookies, timeout=timeout)
        except Exception as e:  # noqa: BLE001
            self.context.log.warning(f'请求页面失败：{sanitize_error(e)}')
            raise HanimeClientError(f'无法连接 Hanime1，请检查网络或代理设置（{sanitize_error(e)}）') from None

        status = int(getattr(resp, 'status_code', 0) or 0)
        resp_headers = getattr(resp, 'headers', None) or {}
        cf_mitigated = str(resp_headers.get('cf-mitigated') or '').lower()
        html = getattr(resp, 'text', '') or ''

        if cf_mitigated == 'challenge' or parse.is_challenge_html(html):
            raise VerificationRequiredError('Cloudflare 验证已失效或被拦截，请重新点击「站点验证」。')
        if status in (403, 429, 503):
            raise VerificationRequiredError(f'站点拒绝访问（HTTP {status}），请重新完成站点验证或检查代理出口。')
        if status >= 400 or status == 0:
            raise HanimeClientError(f'页面加载失败（HTTP {status}）')
        return html

    # ------------------------------------------------------------ 公开业务接口

    def home(self, *, use_cache: bool = True) -> parse.HanimeHome:
        key = 'home'
        if use_cache:
            hit, val = self._cache_get(key)
            if hit:
                return val
        html = self._fetch_html(parse.HOME_URL, referer='')
        try:
            data = parse.parse_home(html)
        except parse.ChallengeError as e:
            raise VerificationRequiredError(str(e)) from None
        self._cache_set(key, data, HOME_CACHE_TTL)
        return data

    def search_url(self, url: str, *, use_cache: bool = True) -> parse.HanimeSearchPage:
        key = f'search:{url}'
        if use_cache:
            hit, val = self._cache_get(key)
            if hit:
                return val
        html = self._fetch_html(url, referer=parse.HOME_URL)
        try:
            data = parse.parse_search(html, page_url=url)
        except parse.ChallengeError as e:
            raise VerificationRequiredError(str(e)) from None
        self._cache_set(key, data, SEARCH_CACHE_TTL)
        return data

    def search(self, query: str, *, page: int = 1, use_cache: bool = True) -> parse.HanimeSearchPage:
        return self.search_url(parse.build_search_url(query, page=page), use_cache=use_cache)

    def search_tag(self, tag: parse.HanimeTag, *, use_cache: bool = True) -> parse.HanimeSearchPage:
        return self.search_url(tag.url, use_cache=use_cache)

    def detail(self, url: str, *, use_cache: bool = True) -> parse.HanimeDetail:
        vid = parse.extract_video_id(url)
        canonical = parse.build_watch_url(vid) if vid else url
        key = f'detail:{canonical}'
        if use_cache:
            hit, val = self._cache_get(key)
            if hit:
                return val
        html = self._fetch_html(canonical, referer=parse.HOME_URL)
        data: parse.HanimeDetail | None = None
        watch_err: Exception | None = None
        try:
            data = parse.parse_detail(html, page_url=canonical)
        except parse.ChallengeError as e:
            raise VerificationRequiredError(str(e)) from None
        except parse.StructureError as e:
            watch_err = e

        # 若 watch 页没提取到源（站点改用 JS 注入/外链）或仅有 HLS 流，补充抓取 /download?v=<id> 获取直链 MP4
        need_dl_fallback = (
            data is None
            or not data.sources
            or all(parse.is_hls_url(s.url) for s in data.sources)
        )
        if need_dl_fallback and vid:
            dl_url = parse.build_download_url(vid)
            try:
                dl_html = self._fetch_html(dl_url, referer=canonical)
                dl_detail = parse.parse_download_page(dl_html, page_url=dl_url)
                if dl_detail is not None and dl_detail.sources:
                    if data is None:
                        data = dl_detail
                    else:
                        merged = parse.merge_sources(dl_detail.sources, data.sources)
                        data = parse.HanimeDetail(
                            video_id=data.video_id,
                            title=data.title or dl_detail.title,
                            page_url=data.page_url,
                            poster=data.poster or dl_detail.poster,
                            sources=merged,
                            tags=data.tags,
                            duration=data.duration,
                            views=data.views,
                            likes=data.likes,
                            author=data.author,
                        )
            except VerificationRequiredError:
                if data is None:
                    raise
            except Exception as e:  # noqa: BLE001
                self.context.log.warning(f'补充读取下载页失败（已忽略）：{sanitize_error(e)}')

        if data is None:
            if watch_err is not None:
                raise watch_err
            raise parse.StructureError('详情页未找到可用的视频源地址')

        self._cache_set(key, data, DETAIL_CACHE_TTL)
        return data

    def image(self, url: str, *, timeout: float = 15.0) -> bytes | None:
        """下载缩略图/海报（只放内存缓存，不发页面 Cookie，不写宿主磁盘）。"""
        if not url:
            return None
        with self._lock:
            cached = self._image_cache.get(url)
            if cached is not None:
                self._image_cache.move_to_end(url)
                return cached
        try:
            if self._use_host_web_fetch():
                resp = self.context.web.fetch(
                    url,
                    headers={'Referer': parse.HOME_URL, 'User-Agent': self.user_agent},
                    timeout=timeout,
                    binary=True,
                )
                if int(getattr(resp, 'status', 0) or 0) != 200:
                    return None
                data = bytes(getattr(resp, 'content', b'') or b'')
            else:
                http = self._get_http(self.user_agent, self.proxy)
                headers = self._base_headers(self.user_agent, referer=parse.HOME_URL)
                resp = http.get(url, headers=headers, timeout=timeout)
                if int(getattr(resp, 'status_code', 0) or 0) != 200:
                    return None
                data = bytes(getattr(resp, 'content', b'') or b'')
            if not data:
                return None
        except Exception:  # noqa: BLE001
            return None

        with self._lock:
            if len(data) <= 4 * 1024 * 1024:
                self._image_cache[url] = data
                self._image_cache.move_to_end(url)
                self._image_bytes += len(data)
                while (len(self._image_cache) > IMAGE_CACHE_MAX_ITEMS
                       or self._image_bytes > IMAGE_CACHE_MAX_BYTES) and self._image_cache:
                    _, old = self._image_cache.popitem(last=False)
                    self._image_bytes -= len(old)
        return data
