#!/usr/bin/env python3
"""Hanime 移植第 0 阶段可行性测试（不是正式功能，不写入仓库内容）。

流程：
  1. 用独立 Chrome 配置目录打开 hanime1.me（普通窗口、不带调试端口），用户人工完成 Cloudflare 验证后关闭；
  2. 用同一配置目录无界面启动 Chrome，通过 CDP 读取 Cookie/UA，并测试无界面浏览器能否读到页面；
  3. 用读到的 Cookie/UA/代理，以 curl_cffi 直连首页、搜索、详情、缩略图和视频源，检查选择器与请求头要求。

只打印状态、数量、域名和结构统计，不打印页面正文、标题、Cookie 值、视频地址或下载内容。
所有临时数据都在 --profile 指定的目录里，运行结束后保留或按 --cleanup 删除。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urljoin, urlparse

HOST_ROOT = Path(os.environ.get('LINK_DOWNLOADER_ROOT') or (Path(__file__).resolve().parents[2] / 'link-downloader'))
if str(HOST_ROOT) not in sys.path:
    sys.path.insert(0, str(HOST_ROOT))

HOME_URL = 'https://hanime1.me/'
SEARCH_URL = 'https://hanime1.me/search'
CHALLENGE_TITLE_RE = re.compile(r'Just a moment|请稍候|Attention Required|Verify you are human', re.I)
CHALLENGE_HTML_RE = re.compile(r'cf-chl|challenge-platform|turnstile|Just a moment|请稍候', re.I)


def log(msg: str = '') -> None:
    print(f'[{time.strftime("%H:%M:%S")}] {msg}', flush=True)


# ---------------------------------------------------------------- 浏览器 / 进程

def find_chrome() -> str:
    for name in ('google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser'):
        path = shutil.which(name)
        if path:
            return path
    raise RuntimeError('没有找到 Chrome / Chromium')


def chrome_major(exe: str) -> int:
    out = subprocess.run([exe, '--version'], capture_output=True, text=True, timeout=10).stdout.strip()
    m = re.search(r'(\d+)\.', out)
    if not m:
        raise RuntimeError(f'无法识别 Chrome 版本：{out!r}')
    return int(m.group(1))


def make_ua(major: int) -> str:
    return ('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) '
            f'Chrome/{major}.0.0.0 Safari/537.36')


def choose_impersonate(major: int) -> str:
    """选 curl_cffi 里与 Chrome 主版本最接近的指纹。"""
    try:
        from typing import get_args

        from curl_cffi.requests.impersonate import BrowserTypeLiteral
        supported = set(get_args(BrowserTypeLiteral))
    except Exception:  # noqa: BLE001
        return 'chrome'
    for n in range(major, 98, -1):
        name = f'chrome{n}'
        if name in supported:
            return name
    return 'chrome'


def select_proxy() -> tuple[str, str]:
    """返回 (来源环境变量, proxy URL)。只打印来源和 host:port，不打印完整值。"""
    for key in ('HTTPS_PROXY', 'https_proxy', 'ALL_PROXY', 'all_proxy', 'HTTP_PROXY', 'http_proxy'):
        value = (os.environ.get(key) or '').strip()
        if value:
            if '://' not in value:
                value = 'http://' + value
            if value.startswith('socks://'):
                value = 'socks5://' + value[len('socks://'):]
            return key, value
    return '', ''


def proxy_public(proxy: str) -> str:
    if not proxy:
        return '(未设置)'
    u = urlparse(proxy)
    return f'{u.scheme}://{u.hostname}:{u.port}'


def chrome_proxy(proxy: str) -> str:
    """Chrome 的 --proxy-server 不接受结尾斜杠（会 ERR_NO_SUPPORTED_PROXIES），这里只保留 scheme://host:port。"""
    if not proxy:
        return ''
    u = urlparse(proxy)
    if not u.hostname:
        return proxy.rstrip('/')
    scheme = 'socks5' if u.scheme == 'socks' else u.scheme
    port = f':{u.port}' if u.port else ''
    return f'{scheme}://{u.hostname}{port}'


def chrome_args(exe: str, profile: Path, proxy: str, ua: str) -> list[str]:
    args = [
        exe,
        f'--user-data-dir={profile}',
        '--no-first-run',
        '--no-default-browser-check',
        '--disable-background-mode',
        '--password-store=basic',          # 不弹系统 keyring
        '--window-size=1100,850',
        f'--user-agent={ua}',
        '--disable-features=Translate',
    ]
    if proxy:
        args.append(f'--proxy-server={chrome_proxy(proxy)}')
    return args


def _has_profile_arg(args: str, profile: Path) -> bool:
    return re.search(r'(?:^|\s)--user-data-dir=' + re.escape(str(profile)) + r'(?:\s|$)', args) is not None


def browser_pids(profile: Path) -> list[int]:
    """这个独立配置目录下的 Chrome 主进程（不带 --type= 的那个）。"""
    try:
        out = subprocess.run(['ps', '-eww', '-o', 'pid=,args='], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    pids = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) != 2 or not parts[0].isdigit():
            continue
        pid, args = int(parts[0]), parts[1]
        if _has_profile_arg(args, profile) and '--type=' not in args and 'crashpad' not in args:
            pids.append(pid)
    return pids


def group_alive(proc: subprocess.Popen) -> bool:
    try:
        os.killpg(proc.pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def terminate_group(proc: subprocess.Popen, label: str) -> None:
    if proc.poll() is not None and not group_alive(proc):
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass
    if group_alive(proc):
        log(f'{label}: 进程组没有退出，强制结束')
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass


def start_visible(exe: str, profile: Path, proxy: str, ua: str, log_path: Path) -> subprocess.Popen:
    args = chrome_args(exe, profile, proxy, ua) + ['--new-window', HOME_URL]
    with open(log_path, 'wb') as err:
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err,
                                start_new_session=True)
    # Chrome 可能换一个进程当浏览器主进程，这里看配置目录对应的主进程是否出现
    deadline = time.time() + 20
    while time.time() < deadline:
        if browser_pids(profile):
            break
        if not group_alive(proc):
            break
        time.sleep(0.5)
    else:
        terminate_group(proc, '可见窗口')
        raise RuntimeError('Chrome 窗口启动超时')
    time.sleep(1)
    if not browser_pids(profile):
        tail = ''
        try:
            tail = log_path.read_text(errors='replace')[-800:]
        except OSError:
            pass
        terminate_group(proc, '可见窗口')
        raise RuntimeError('Chrome 窗口启动失败' + (f'：{tail.strip()}' if tail else ''))
    return proc


def wait_until_closed(profile: Path, proc: subprocess.Popen, timeout: float) -> bool:
    start = time.time()
    while time.time() - start < timeout:
        if not browser_pids(profile):
            time.sleep(1.5)
            if not browser_pids(profile):
                return True
        time.sleep(1)
    terminate_group(proc, '可见窗口')
    return False


def start_headless(exe: str, profile: Path, proxy: str, ua: str, log_path: Path) -> tuple[subprocess.Popen, Any]:
    from app.browser import Cdp

    port_file = profile / 'DevToolsActivePort'
    try:
        port_file.unlink()
    except OSError:
        pass
    args = chrome_args(exe, profile, proxy, ua) + [
        '--headless=new', '--disable-gpu', '--mute-audio',
        '--remote-debugging-port=0', '--remote-debugging-address=127.0.0.1',
        'about:blank',
    ]
    with open(log_path, 'wb') as err:
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err,
                                start_new_session=True)
    deadline = time.time() + 25
    ws = ''
    while time.time() < deadline:
        if proc.poll() is not None and not group_alive(proc):
            tail = ''
            try:
                tail = log_path.read_text(errors='replace')[-800:]
            except OSError:
                pass
            raise RuntimeError('无界面 Chrome 提前退出' + (f'：{tail.strip()}' if tail else ''))
        try:
            lines = port_file.read_text().splitlines()
            if len(lines) >= 2 and lines[0].strip().isdigit() and lines[1].strip():
                ws = f'ws://127.0.0.1:{int(lines[0])}{lines[1].strip()}'
                break
        except OSError:
            pass
        time.sleep(0.2)
    if not ws:
        terminate_group(proc, '无界面 Chrome')
        raise RuntimeError('无界面 Chrome 没有写出调试端口')
    cdp = Cdp(ws)
    return proc, cdp


# ---------------------------------------------------------------- 页面读取

_STATE_JS = r'''
(() => {
  const title = document.title || '';
  const html = document.documentElement ? document.documentElement.outerHTML : '';
  return {
    challengeTitle: /Just a moment|请稍候|Attention Required|Verify you are human/i.test(title),
    challengeMarkup: /cf-chl|challenge-platform|turnstile/i.test(html.slice(0, 200000)),
    ready: document.readyState,
    items: document.querySelectorAll('.video-item-container').length,
    banner: !!document.querySelector('#home-banner-wrapper'),
    rows: !!document.querySelector('#home-rows-wrapper'),
    rowTitles: document.querySelectorAll('a.horizontal-row-title').length,
    player: !!document.querySelector('video#player'),
    videos: document.querySelectorAll('video').length,
    sources: document.querySelectorAll('video#player source, video source').length,
    h1: !!document.querySelector('h1'),
    htmlLen: html.length,
  };
})()
'''


class PageSession:
    def __init__(self, cdp: Any):
        self.cdp = cdp
        self.cookies_all: list[dict] = []
        tid = cdp.call('Target.createTarget', {'url': 'about:blank'})['targetId']
        self.session = cdp.call('Target.attachToTarget', {'targetId': tid, 'flatten': True})['sessionId']
        cdp.call('Page.enable', {}, session=self.session)
        cdp.call('Runtime.enable', {}, session=self.session)

    def cookies(self) -> list[dict]:
        data = self.cdp.call('Storage.getCookies').get('cookies') or []
        self.cookies_all = data
        return data

    def navigate(self, url: str) -> None:
        res = self.cdp.call('Page.navigate', {'url': url}, session=self.session, timeout=30)
        if res.get('errorText'):
            raise RuntimeError(f'页面打开失败：{res["errorText"]}')

    def state(self) -> dict:
        res = self.cdp.call('Runtime.evaluate',
                            {'expression': _STATE_JS, 'returnByValue': True}, session=self.session, timeout=20)
        if res.get('exceptionDetails'):
            raise RuntimeError('页面状态读取失败')
        return res.get('result', {}).get('value') or {}

    def html(self) -> str:
        res = self.cdp.call('Runtime.evaluate',
                            {'expression': 'document.documentElement ? document.documentElement.outerHTML : ""',
                             'returnByValue': True}, session=self.session, timeout=20)
        return res.get('result', {}).get('value') or ''

    def wait_content(self, url: str, label: str, timeout: float = 30) -> tuple[bool, dict, str]:
        self.navigate(url)
        deadline = time.time() + timeout
        last = -1
        st: dict = {}
        while time.time() < deadline:
            try:
                st = self.state()
            except Exception as e:  # noqa: BLE001
                log(f'{label}: 读取状态失败 {type(e).__name__}: {e}')
                st = {}
            content = st.get('banner') or st.get('items') or st.get('rows') or st.get('player') \
                or st.get('h1') or st.get('videos')
            if content and not st.get('challengeTitle'):
                time.sleep(0.6)
                return True, st, self.html()
            now = int(time.time())
            if now != last and (now - int(deadline - timeout)) % 5 == 0:
                last = now
                log(f'{label}: challenge={st.get("challengeTitle")} ready={st.get("ready")} '
                    f'items={st.get("items")} banner={st.get("banner")} player={st.get("player")}')
            time.sleep(1)
        try:
            html = self.html()
        except Exception:  # noqa: BLE001
            html = ''
        return False, st, html


# ---------------------------------------------------------------- Cookie / HTTP

def domain_matches(cookie_domain: str, host: str) -> bool:
    d = (cookie_domain or '').lower().lstrip('.')
    host = (host or '').lower()
    return bool(d) and (host == d or host.endswith('.' + d))


def cookies_for(cookies: list[dict], url: str) -> dict[str, str]:
    host = (urlparse(url).hostname or '').lower()
    path = urlparse(url).path or '/'
    picked: dict[str, str] = {}
    for c in sorted(cookies, key=lambda x: len(x.get('path') or '/')):
        if not c.get('value'):
            continue
        if not domain_matches(c.get('domain') or '', host):
            continue
        cp = c.get('path') or '/'
        if not path.startswith(cp):
            continue
        exp = c.get('expires')
        if isinstance(exp, (int, float)) and 0 < exp < time.time():
            continue
        picked[c.get('name') or ''] = c['value']
    return picked


def cookie_report(cookies: list[dict]) -> list[dict]:
    out = []
    for c in cookies:
        domain = c.get('domain') or ''
        if 'hanime' not in domain and 'cloudflare' not in domain:
            continue
        exp = c.get('expires')
        out.append({
            'name': c.get('name'), 'domain': domain, 'path': c.get('path'),
            'secure': bool(c.get('secure')), 'httpOnly': bool(c.get('httpOnly')),
            'session': bool(c.get('session') or not exp or exp < 0),
            'expires': None if not exp or exp < 0 else int(exp),
        })
    return out


class DirectClient:
    def __init__(self, impersonate: str, ua: str, proxy: str):
        from curl_cffi import requests as cr
        self.session = cr.Session(impersonate=impersonate)
        self.base_headers = {
            'User-Agent': ua,
            'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
            'Sec-Ch-Ua-Platform': '"Linux"',
        }
        self.proxy = proxy
        if proxy:
            self.session.proxies = {'http': proxy, 'https': proxy}
        self.cookies: list[dict] = []
        self.impersonate = impersonate
        self.ua = ua

    def set_cookies(self, cookies: list[dict]) -> None:
        self.cookies = cookies

    def get(self, url: str, *, referer: str = '', stream: bool = False, timeout: float = 30,
            with_cookies: bool = True, extra_headers: dict | None = None):
        headers = dict(self.base_headers)
        if referer:
            headers['Referer'] = referer
        if extra_headers:
            headers.update(extra_headers)
        cookies = cookies_for(self.cookies, url) if with_cookies else {}
        return self.session.get(url, headers=headers, cookies=cookies, stream=stream, timeout=timeout)


def safe_error(exc: BaseException) -> str:
    """异常信息去掉 URL（视频直链可能带签名参数），只留类型和脱敏后的文字。"""
    text = str(exc)
    text = re.sub(r'https?://\S+', '<url>', text)
    return f'{type(exc).__name__}: {text[:300]}'


def looks_like_challenge(status: int, headers: Any, html: str) -> bool:
    if (headers.get('cf-mitigated') or '').lower() == 'challenge':
        return True
    has_content = any(s in html for s in ('video-item-container', 'home-banner-wrapper', 'video#player'))
    if has_content:
        return False
    return status in (403, 429, 503) or bool(CHALLENGE_TITLE_RE.search(html[:5000]))


def status_bits(resp: Any) -> str:
    h = resp.headers
    return (f'status={resp.status_code} cf-mitigated={h.get("cf-mitigated")} '
            f'content-type={h.get("content-type")} len={len(resp.content) if not getattr(resp, "stream", False) else "stream"}')


# ---------------------------------------------------------------- 页面结构分析

def _soup(html: str):
    from bs4 import BeautifulSoup
    return BeautifulSoup(html, 'html.parser')


def _abs(base: str, href: str) -> str:
    return urljoin(base, href) if href else ''


def analyze_home(html: str) -> tuple[dict, dict]:
    """返回 (结构统计 + 链接, 供后续测试用的链接/图片)。"""
    soup = _soup(html)
    info = {
        'items': len(soup.select('.video-item-container')),
        'banner': bool(soup.select_one('#home-banner-wrapper')),
        'rows': bool(soup.select_one('#home-rows-wrapper')),
        'row_titles': len(soup.select('a.horizontal-row-title')),
        'banner_tags': len(soup.select('#home-banner-wrapper div.hidden-sm.hidden-md span')),
        'genres': len(soup.select('#main-nav-home a[href*="/search?genre="], '
                                 '#sub-nav-home-mobile a[href*="/search?genre="]')),
        'main_nav_links': len(soup.select('#main-nav-home a[href]')),
    }
    refs: dict[str, str] = {}
    for a in soup.select('.video-item-container a.video-link'):
        href = (a.get('href') or '').strip()
        if 'watch' in href and 'erolabs' not in href.lower():
            refs['detail'] = _abs(HOME_URL, href)
            break
    if not refs.get('detail'):
        for a in soup.select('a[href*="/watch?v="]'):
            href = (a.get('href') or '').strip()
            if 'erolabs' not in href.lower():
                refs['detail'] = _abs(HOME_URL, href)
                break
    for img in soup.select('.video-item-container img.main-thumb, img.main-thumb'):
        src = (img.get('src') or img.get('data-src') or '').strip()
        if src:
            refs['thumbnail'] = _abs(HOME_URL, src)
            break
    genre = soup.select_one('#main-nav-home a[href*="/search?genre="], '
                            '#sub-nav-home-mobile a[href*="/search?genre="]')
    if genre:
        refs['genre'] = _abs(HOME_URL, genre.get('href') or '')
    if 'detail' not in refs:
        # 结构变了：给出不含正文的诊断信息，方便下一次调整选择器
        info['diagnostic'] = {
            'watch_links': len(soup.select('a[href*="watch"]')),
            'video_links': len(soup.select('a.video-link')),
            'class_hints': _class_hints(soup),
        }
    return info, refs


def _class_hints(soup) -> list[str]:
    counts: dict[str, int] = {}
    for tag in soup.find_all(True):
        for cls in tag.get('class') or []:
            if re.search(r'video|item|card|thumb|row|banner|home|grid|poster', cls, re.I):
                counts[cls] = counts.get(cls, 0) + 1
    return [f'{k}:{v}' for k, v in sorted(counts.items(), key=lambda kv: -kv[1])[:20]]


def analyze_search(html: str) -> dict:
    soup = _soup(html)
    info = {
        'items': len(soup.select('.video-item-container')),
        'video_links': len(soup.select('a.video-link')),
        'pagination': len(soup.select('a[href*="page="]')),
    }
    if not info['items']:
        info['class_hints'] = _class_hints(soup)
    return info


def analyze_detail(html: str, page_url: str) -> tuple[dict, dict]:
    soup = _soup(html)
    player = soup.select_one('video#player')
    sources = player.select('source') if player else []
    qualities: list[str] = []
    src_infos: list[dict] = []
    for s in sources:
        size = (s.get('size') or '').strip()
        src = (s.get('src') or '').strip()
        qualities.append(size or '?')
        host = urlparse(src).hostname if src else ''
        src_infos.append({'size': size, 'host': host})
    # 有些页面把源放在 video 本身或别的容器里
    all_sources = soup.select('source')
    tag_links = [a for a in soup.select('a[href*="/search"]')]
    kinds = {'query': 0, 'tags[]': 0, 'genre': 0}
    for a in tag_links:
        href = a.get('href') or ''
        if '/search?query=' in href and a.get_text(strip=True).startswith('#'):
            kinds['query'] += 1
        elif 'tags%5B%5D=' in href:
            kinds['tags[]'] += 1
        elif '/search?genre=' in href:
            kinds['genre'] += 1
    info = {
        'h1': bool(soup.select_one('h1')),
        'player': bool(player),
        'sources': len(sources),
        'all_sources': len(all_sources),
        'videos': len(soup.select('video')),
        'qualities': qualities,
        'source_hosts': sorted({x['host'] for x in src_infos if x['host']}),
        'poster': bool(player and (player.get('poster') or '').strip()),
        'tags': kinds,
        'search_links': len(tag_links),
    }
    refs: dict[str, Any] = {}
    if src_infos:
        numeric = [x for x in src_infos if x['size'].isdigit()]
        best = max(numeric, key=lambda x: int(x['size'])) if numeric else src_infos[0]
        refs['source_url'] = next((s.get('src') for s in sources if (s.get('size') or '') == best['size']), '')
        refs['source_quality'] = best['size'] or '?'
        refs['source_host'] = best['host']
    if tag_links:
        # 取内容区的一个标签链接；先排除导航
        for a in tag_links:
            href = a.get('href') or ''
            if any(k in href for k in ('/search?query=', 'tags%5B%5D=', '/search?genre=')):
                refs['tag_url'] = _abs(page_url, href)
                break
    if not info['player'] and not info['sources']:
        info['class_hints'] = _class_hints(soup)
    return info, refs


# ---------------------------------------------------------------- 具体实验

def test_headless(exe: str, profile: Path, proxy: str, ua: str, log_path: Path) -> tuple[dict, list[dict]]:
    out: dict = {}
    cookies: list[dict] = []
    proc, cdp = start_headless(exe, profile, proxy, ua, log_path)
    log('无界面 Chrome 已启动，正在读验证后状态')
    try:
        page = PageSession(cdp)
        cookies = page.cookies()
        out['cookie_count'] = len(cookies)
        out['cookies'] = cookie_report(cookies)
        out['has_cf_clearance'] = any(c.get('name') == 'cf_clearance' for c in cookies)
        log('相关 Cookie：' + json.dumps(out['cookies'], ensure_ascii=False))
        ok, st, html = page.wait_content(HOME_URL, '无界面首页', timeout=30)
        out['home_loaded'] = ok
        out['home_state'] = st
        if ok:
            home_info, refs = analyze_home(html)
            out['home'] = home_info
            log('无界面首页结构：' + json.dumps(home_info, ensure_ascii=False))
            detail_url = refs.get('detail')
            if detail_url:
                ok2, st2, html2 = page.wait_content(detail_url, '无界面详情', timeout=30)
                out['detail_loaded'] = ok2
                out['detail_state'] = st2
                if ok2:
                    info, _ = analyze_detail(html2, detail_url)
                    out['detail'] = info
                    log('无界面详情结构：' + json.dumps(info, ensure_ascii=False))
            else:
                log('无界面首页没有找到可测试的详情链接')
        else:
            log('无界面浏览器未通过 Cloudflare 挑战，停止后续无界面页面测试')
        # 重新读一次，页面加载可能会更新 Cookie
        cookies = page.cookies()
        out['cookie_count_after'] = len(cookies)
        out['has_cf_clearance_after'] = any(c.get('name') == 'cf_clearance' for c in cookies)
        out['cookies_after'] = cookie_report(cookies)
    finally:
        try:
            cdp.call('Browser.close', timeout=3)
        except Exception:  # noqa: BLE001
            pass
        try:
            cdp.close()
        except Exception:  # noqa: BLE001
            pass
        terminate_group(proc, '无界面 Chrome')
    return out, cookies


def test_direct(args: argparse.Namespace, ua: str, proxy: str, cookies: list[dict], impersonate: str) -> dict:
    out: dict = {}
    client = DirectClient(impersonate, ua, proxy)
    client.set_cookies(cookies)
    log(f'直连测试：impersonate={impersonate} 代理={proxy_public(proxy)} UA=Chrome/{args.major}')

    # 首页
    try:
        resp = client.get(HOME_URL)
        home_info: dict = {}
        html = resp.text if resp.status_code < 500 else ''
        home_info, refs = analyze_home(html) if html else ({}, {})
        out['home'] = {
            'status': resp.status_code, 'cf_mitigated': resp.headers.get('cf-mitigated'),
            'content_type': resp.headers.get('content-type'), 'bytes': len(resp.content),
            'challenge': looks_like_challenge(resp.status_code, resp.headers, html),
            'structure': home_info,
        }
        log('首页直连：' + json.dumps(out['home'], ensure_ascii=False))
    except Exception as e:  # noqa: BLE001
        out['home'] = {'error': safe_error(e)}
        log('首页直连异常：' + out['home']['error'])
        refs = {}

    # 搜索（关键词）
    try:
        url = SEARCH_URL + '?' + urlencode({'query': 'test', 'type': ''})
        resp = client.get(url)
        info = analyze_search(resp.text) if resp.status_code < 500 else {}
        out['search_query'] = {
            'status': resp.status_code, 'cf_mitigated': resp.headers.get('cf-mitigated'),
            'bytes': len(resp.content),
            'challenge': looks_like_challenge(resp.status_code, resp.headers, resp.text),
            'structure': info,
        }
        log('搜索直连：' + json.dumps(out['search_query'], ensure_ascii=False))
    except Exception as e:  # noqa: BLE001
        out['search_query'] = {'error': safe_error(e)}
        log('搜索直连异常：' + out['search_query']['error'])

    # 类型（genre）搜索
    if refs.get('genre'):
        try:
            resp = client.get(refs['genre'])
            info = analyze_search(resp.text) if resp.status_code < 500 else {}
            out['search_genre'] = {
                'status': resp.status_code, 'cf_mitigated': resp.headers.get('cf-mitigated'),
                'bytes': len(resp.content),
                'challenge': looks_like_challenge(resp.status_code, resp.headers, resp.text),
                'structure': info,
            }
            log('类型搜索直连：' + json.dumps(out['search_genre'], ensure_ascii=False))
        except Exception as e:  # noqa: BLE001
            out['search_genre'] = {'error': safe_error(e)}
            log('类型搜索直连异常：' + out['search_genre']['error'])

    # 详情
    detail_refs: dict = {}
    detail_url = refs.get('detail')
    if detail_url:
        try:
            resp = client.get(detail_url)
            html = resp.text if resp.status_code < 500 else ''
            info, detail_refs = analyze_detail(html, detail_url) if html else ({}, {})
            out['detail'] = {
                'status': resp.status_code, 'cf_mitigated': resp.headers.get('cf-mitigated'),
                'bytes': len(resp.content),
                'challenge': looks_like_challenge(resp.status_code, resp.headers, html),
                'structure': info,
            }
            log('详情直连：' + json.dumps(out['detail'], ensure_ascii=False))
        except Exception as e:  # noqa: BLE001
            out['detail'] = {'error': safe_error(e)}
            log('详情直连异常：' + out['detail']['error'])
    else:
        out['detail'] = {'skipped': '首页没有详情链接'}

    # 标签搜索结果
    if detail_refs.get('tag_url'):
        try:
            resp = client.get(detail_refs['tag_url'])
            info = analyze_search(resp.text) if resp.status_code < 500 else {}
            out['search_tag'] = {
                'status': resp.status_code, 'cf_mitigated': resp.headers.get('cf-mitigated'),
                'bytes': len(resp.content),
                'challenge': looks_like_challenge(resp.status_code, resp.headers, resp.text),
                'structure': info,
            }
            log('标签搜索直连：' + json.dumps(out['search_tag'], ensure_ascii=False))
        except Exception as e:  # noqa: BLE001
            out['search_tag'] = {'error': safe_error(e)}
            log('标签搜索直连异常：' + out['search_tag']['error'])

    # 缩略图
    thumb_url = refs.get('thumbnail')
    if thumb_url:
        try:
            resp = client.get(thumb_url, referer=HOME_URL, stream=True)
            data = b''
            for chunk in resp.iter_content(64 * 1024):
                data += chunk
                if len(data) >= 256 * 1024:
                    break
            out['thumbnail'] = {
                'host': urlparse(thumb_url).hostname, 'status': resp.status_code,
                'content_type': resp.headers.get('content-type'), 'bytes_read': len(data),
            }
            resp.close()
            log('缩略图直连：' + json.dumps(out['thumbnail'], ensure_ascii=False))
        except Exception as e:  # noqa: BLE001
            out['thumbnail'] = {'error': safe_error(e)}
            log('缩略图直连异常：' + out['thumbnail']['error'])

    # 视频源（只取前 4KB，不下载视频）
    source_url = detail_refs.get('source_url')
    if source_url:
        out['media'] = probe_media(client, source_url, detail_url, detail_refs.get('source_quality'))
        log('视频源直连：' + json.dumps(out['media'], ensure_ascii=False))
    else:
        out['media'] = {'skipped': '详情没有解析到视频源'}

    return out


def probe_media(client: DirectClient, source_url: str, page_url: str, quality: str) -> dict:
    host = urlparse(source_url).hostname
    variants = [
        ('headers+cookies', True, True),
        ('没有 Referer', True, False),
        ('没有 Cookie', False, True),
    ]
    results: list[dict] = []
    for name, with_cookies, with_referer in variants:
        try:
            resp = client.get(
                source_url, referer=page_url if with_referer else '', stream=True, timeout=30,
                with_cookies=with_cookies,
                extra_headers={'Range': 'bytes=0-4095'},
            )
            data = b''
            for chunk in resp.iter_content(8 * 1024):
                data += chunk
                if len(data) >= 4096:
                    break
            results.append({
                'variant': name, 'status': resp.status_code,
                'cf_mitigated': resp.headers.get('cf-mitigated'),
                'content_type': resp.headers.get('content-type'),
                'content_range': resp.headers.get('content-range'),
                'content_length': resp.headers.get('content-length'),
                'final_host': urlparse(str(resp.url)).hostname,
                'bytes_read': len(data),
            })
            resp.close()
            # 第一组有请求头+Cookie 已成功，后面的变体不必再发
            if resp.status_code < 400:
                break
        except Exception as e:  # noqa: BLE001
            results.append({'variant': name, 'error': safe_error(e)})
            break
    return {'host': host, 'quality': quality, 'variants': results}


# ---------------------------------------------------------------- 入口

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='Hanime 移植第 0 阶段可行性测试')
    parser.add_argument('--profile', default='', help='独立 Chrome 配置目录（默认新建临时目录）')
    parser.add_argument('--reuse', action='store_true', help='跳过人工验证窗口，直接使用已有配置目录测试')
    parser.add_argument('--cleanup', action='store_true', help='测试结束删除临时配置目录')
    parser.add_argument('--verify-timeout', type=int, default=30 * 60, help='等待人工验证窗口关闭的秒数')
    parser.add_argument('--skip-visible', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--dry-run', action='store_true', help='只打印环境信息，不打开浏览器')
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    profile = Path(args.profile).expanduser().resolve() if args.profile else Path(tempfile.mkdtemp(prefix='hanime-feas-'))
    profile.mkdir(parents=True, exist_ok=True)
    os.chmod(profile, 0o700)
    exe = find_chrome()
    major = chrome_major(exe)
    args.major = major
    ua = make_ua(major)
    impersonate = choose_impersonate(major)
    proxy_key, proxy = select_proxy()
    report: dict[str, Any] = {
        'chrome': exe, 'chrome_major': major, 'user_agent': ua,
        'impersonate': impersonate, 'proxy_source': proxy_key, 'proxy': proxy_public(proxy),
        'profile': str(profile),
    }
    log('环境：' + json.dumps(report, ensure_ascii=False))
    if args.dry_run:
        log('--dry-run，未启动浏览器')
        return 0
    if not args.reuse:
        log('正在打开 Chrome 验证窗口（普通窗口，不开启远程调试）')
        proc = start_visible(exe, profile, proxy, ua, profile / 'visible.log')
        log('BROWSER_OPENED')
        log('请在窗口中完成 Cloudflare 验证，看到网站页面后关闭这个窗口；窗口关闭后脚本会自动继续。')
        closed = wait_until_closed(profile, proc, args.verify_timeout)
        report['closed_by_user'] = closed
        if not closed:
            log('等待验证窗口超时，已结束浏览器')
            return 2
        log('验证窗口已关闭，等待 Cookie 落盘')
        time.sleep(2.5)

    cookies: list[dict] = []
    try:
        headless, cookies = test_headless(exe, profile, proxy, ua, profile / 'headless.log')
    except Exception as e:  # noqa: BLE001
        log(f'无界面测试异常：{safe_error(e)}')
        headless = {'error': safe_error(e)}
    report['headless'] = headless
    report['cookie_count_final'] = len(cookies)
    report['cookie_report_final'] = cookie_report(cookies)
    report['has_cf_clearance_final'] = any(c.get('name') == 'cf_clearance' for c in cookies)

    if not cookies:
        # 无界面页面测试异常时，至少再开一个空会话读一次 Cookie
        try:
            proc2, cdp2 = start_headless(exe, profile, proxy, ua, profile / 'headless-cookies.log')
            try:
                page2 = PageSession(cdp2)
                cookies = page2.cookies()
                report['cookie_count_final'] = len(cookies)
                report['cookie_report_final'] = cookie_report(cookies)
                report['has_cf_clearance_final'] = any(c.get('name') == 'cf_clearance' for c in cookies)
            finally:
                try:
                    cdp2.call('Browser.close', timeout=3)
                except Exception:  # noqa: BLE001
                    pass
                try:
                    cdp2.close()
                except Exception:  # noqa: BLE001
                    pass
                terminate_group(proc2, '无界面读取 Cookie')
        except Exception as e:  # noqa: BLE001
            log(f'读取 Cookie 失败：{safe_error(e)}')
            report['cookie_read_error'] = safe_error(e)

    if not cookies:
        log('没有读到合法 Cookie，后续直连测试仍会尝试（多半会被 Cloudflare 拦截）')
    report['direct'] = test_direct(args, ua, proxy, cookies, impersonate)
    log('=== 汇总 ===')
    log(json.dumps({k: v for k, v in report.items() if k not in ('cookie_report_final',)}, ensure_ascii=False, indent=2))
    log('=== 结束 ===')
    if args.cleanup and not args.profile:
        shutil.rmtree(profile, ignore_errors=True)
        log('已删除临时配置目录')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log('已中断')
        sys.exit(130)
