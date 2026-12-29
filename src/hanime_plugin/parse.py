"""Hanime1（hanime1.me）纯 HTML 解析模块。

本模块的首页、搜索与详情解析逻辑部分移植自 get-hanime（MIT License, Copyright (c) 2026），
并按 2026-12 站点实测结果扩展了对新旧双搜索布局、无 <h1> 详情标题和 .video-tags-wrapper 的支持。
"""
from __future__ import annotations

import html as _html
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, parse_qsl, unquote, urlencode, urljoin, urlparse, urlsplit, urlunsplit

from bs4 import BeautifulSoup

BASE_URL = 'https://hanime1.me'
HOME_URL = f'{BASE_URL}/'
SEARCH_URL = f'{BASE_URL}/search'

WATCH_URL_RE = re.compile(r'^https?://(?:www\.)?hanime1\.me/watch\?(?:[^#]*&)?v=(\d+)', re.I)

_TITLE_SEPARATORS: tuple[str, ...] = (
    '\xa0-\xa0H動漫',
    '\xa0-\xa0Hanime1.me',
    ' - H動漫',
    ' - Hanime1.me',
)
_AD_MARKERS: tuple[str, ...] = ('erolabs', 'erodalabs')

_CHALLENGE_TITLE_RE = re.compile(
    r'Just a moment|请稍候|請稍候|Attention Required|Verify you are human',
    re.I,
)
_CHALLENGE_HTML_RE = re.compile(
    r'cf-chl|challenge-platform|__cf_chl|cf-turnstile|challenges\.cloudflare\.com',
    re.I,
)

# 集中维护站点选择器，站点结构微调时只需改这里
SEL_OLD_CARD = '.video-item-container'
SEL_NEW_CARD_WRAP = '.home-rows-videos-wrapper'
SEL_NEW_CARD_LINK = '.home-rows-videos-wrapper > a[href*="/watch"], .home-rows-videos-wrapper a[href*="/watch"]'
SEL_BANNER = '#home-banner-wrapper'
SEL_HOME_ROWS = '#home-rows-wrapper'
SEL_NAV_GENRES = '#main-nav-home a[href*="/search?genre="], #sub-nav-home-mobile a[href*="/search?genre="]'
SEL_DETAIL_TITLE = 'h3.video-details-wrapper#shareBtn-title'
SEL_DETAIL_TITLE_ALT = 'h3#shareBtn-title'
SEL_DETAIL_TAGS = '.video-tags-wrapper'
SEL_PLAYER = 'video#player'


class ParseError(RuntimeError):
    """HTML 解析错误基类。"""


class ChallengeError(ParseError):
    """返回页面是 Cloudflare 挑战页，需要重新验证。"""


class StructureError(ParseError):
    """站点页面结构与预期不符，无法解析。"""


@dataclass(frozen=True)
class HanimeVideo:
    title: str
    url: str
    thumbnail: str = ''
    duration: str = ''
    views: str = ''
    likes: str = ''
    author: str = ''
    video_id: str = ''


@dataclass(frozen=True)
class HanimeSource:
    height: int
    url: str
    label: str = ''

    def __post_init__(self) -> None:
        if not self.label:
            object.__setattr__(self, 'label', f'{self.height}p')


@dataclass(frozen=True)
class HanimeTag:
    kind: str       # 'query' | 'tags[]' | 'genre'
    label: str
    value: str
    url: str


@dataclass(frozen=True)
class HanimeDetail:
    video_id: str
    title: str
    page_url: str
    poster: str = ''
    sources: tuple[HanimeSource, ...] = ()
    tags: tuple[HanimeTag, ...] = ()
    duration: str = ''
    views: str = ''
    likes: str = ''
    author: str = ''


@dataclass(frozen=True)
class HanimeCategory:
    name: str
    url: str
    videos: tuple[HanimeVideo, ...] = ()


@dataclass(frozen=True)
class HanimeHome:
    banner: HanimeVideo | None = None
    banner_tags: tuple[str, ...] = ()
    categories: tuple[HanimeCategory, ...] = ()
    genres: tuple[HanimeTag, ...] = ()


@dataclass(frozen=True)
class HanimeSearchPage:
    videos: tuple[HanimeVideo, ...] = ()
    layout: str = 'old'     # 'old' | 'new' | 'empty'
    page: int = 1
    total_pages: int = 1
    has_next: bool = False
    next_url: str = ''
    prev_url: str = ''
    extra_pages: tuple[tuple[int, str], ...] = field(default_factory=tuple)


# ---------------------------------------------------------------- URL 工具

def extract_video_id(url: str) -> str:
    m = WATCH_URL_RE.match((url or '').strip())
    if m:
        return m.group(1)
    parsed = urlparse((url or '').strip())
    qs = parse_qs(parsed.query)
    vals = qs.get('v') or []
    if vals and vals[0].isdigit():
        return vals[0]
    return ''


def build_watch_url(video_id: str) -> str:
    return f'{BASE_URL}/watch?v={video_id}'


def build_search_url(query: str = '', *, page: int = 1) -> str:
    params: list[tuple[str, str]] = [('query', query), ('type', '')]
    if page > 1:
        params.append(('page', str(page)))
    return f'{SEARCH_URL}?{urlencode(params)}'


def build_genre_url(genre: str, *, page: int = 1) -> str:
    params: list[tuple[str, str]] = [('genre', genre)]
    if page > 1:
        params.append(('page', str(page)))
    return f'{SEARCH_URL}?{urlencode(params)}'


def build_tag_url(tag: str, *, page: int = 1) -> str:
    params: list[tuple[str, str]] = [('tags[]', tag)]
    if page > 1:
        params.append(('page', str(page)))
    return f'{SEARCH_URL}?{urlencode(params)}'


def build_page_url(base_url: str, page: int) -> str:
    """在保留原有搜索/标签/分类参数的前提下构造指定页码 URL。"""
    target_page = max(1, int(page))
    raw = (base_url or '').strip() or SEARCH_URL
    parts = urlsplit(raw)
    pairs = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != 'page']
    if target_page > 1:
        pairs.append(('page', str(target_page)))
    return urlunsplit((parts.scheme or 'https', parts.netloc or 'hanime1.me', parts.path or '/search',
                       urlencode(pairs), ''))


def _abs_url(href: str, base: str = BASE_URL) -> str:
    href = (href or '').strip()
    if not href:
        return ''
    return urljoin(base, href)


def _is_ad_href(href: str) -> bool:
    low = (href or '').lower()
    return any(marker in low for marker in _AD_MARKERS)


def _is_watch_href(href: str) -> bool:
    if not href or _is_ad_href(href):
        return False
    parsed = urlparse(href)
    if parsed.scheme and parsed.scheme not in ('http', 'https'):
        return False
    if parsed.netloc and 'hanime1.me' not in parsed.netloc.lower():
        return False
    return '/watch' in parsed.path and bool(parse_qs(parsed.query).get('v'))


# ---------------------------------------------------------------- 页面状态检测

def is_challenge_html(html: str) -> bool:
    if not html:
        return False
    head = html[:8000]
    has_content = any(
        marker in html
        for marker in ('video-item-container', 'home-banner-wrapper', 'home-rows-videos-wrapper',
                       'id="player"', "id='player'", 'shareBtn-title')
    )
    if has_content:
        return False
    if _CHALLENGE_TITLE_RE.search(head):
        return True
    if _CHALLENGE_HTML_RE.search(html[:200000]):
        return True
    return False


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html or '', 'html.parser')


def _clean_title(raw: str) -> str:
    text = (raw or '').strip()
    for sep in _TITLE_SEPARATORS:
        if sep in text:
            return text.split(sep, 1)[0].strip()
    return text


def _clean_tag_text(text: str) -> str:
    return re.sub(r'\s*\(\d+\)\s*$', '', (text or '').strip()).strip()


def _img_src(img) -> str:
    if img is None:
        return ''
    for attr in ('src', 'data-src', 'data-original'):
        val = (img.get(attr) or '').strip()
        if val and not val.startswith('data:'):
            return _abs_url(val)
    return ''


# ---------------------------------------------------------------- 卡片解析

def _parse_old_card(el) -> HanimeVideo | None:
    link_el = el.select_one('a.video-link')
    href = (link_el.get('href') or '').strip() if link_el else ''
    if not href or _is_ad_href(href):
        return None
    abs_href = _abs_url(href)
    if not _is_watch_href(abs_href):
        return None

    full_title = (el.get('title') or '').strip()
    title_el = el.select_one('div.title')
    title = (title_el.get_text(strip=True) if title_el else '') or full_title

    thumb_el = el.select_one('img.main-thumb') or el.select_one('img')
    thumbnail = _img_src(thumb_el)

    dur_el = el.select_one('div.duration')
    duration = dur_el.get_text(strip=True) if dur_el else ''

    likes = ''
    views = ''
    stats = el.select('div.stat-item')
    if len(stats) > 0:
        likes = _stat_text(stats[0])
    if len(stats) > 1:
        views = _stat_text(stats[1])

    sub_el = el.select_one('div.subtitle a')
    author = sub_el.get_text(strip=True) if sub_el else ''

    return HanimeVideo(
        title=title or f'视频 {extract_video_id(abs_href)}',
        url=abs_href,
        thumbnail=thumbnail,
        duration=duration,
        views=views,
        likes=likes,
        author=author,
        video_id=extract_video_id(abs_href),
    )


def _stat_text(stat_el) -> str:
    parts = [
        s.strip()
        for s in stat_el.find_all(string=True)
        if getattr(s.parent, 'name', '') != 'i' and s.strip()
    ]
    return ' '.join(parts).strip()


def _parse_new_card(anchor) -> HanimeVideo | None:
    href = (anchor.get('href') or '').strip()
    if not href or _is_ad_href(href):
        return None
    abs_href = _abs_url(href)
    if not _is_watch_href(abs_href):
        return None

    title_el = anchor.select_one('.home-rows-videos-title')
    title = (title_el.get_text(strip=True) if title_el else '') or (anchor.get('title') or '').strip()
    if not title:
        img_alt = anchor.select_one('img')
        title = (img_alt.get('alt') or '').strip() if img_alt else ''

    # 优先取 .video-card-inner img，跳过背景/角标占位图
    thumb = ''
    for img in anchor.select('.video-card-inner img, img'):
        cand = _img_src(img)
        if cand:
            thumb = cand
            if 'thumbnail' in cand or 'cover' in cand:
                break

    return HanimeVideo(
        title=title or f'视频 {extract_video_id(abs_href)}',
        url=abs_href,
        thumbnail=thumb,
        video_id=extract_video_id(abs_href),
    )


# ---------------------------------------------------------------- 首页解析

def _parse_banner(soup: BeautifulSoup) -> tuple[HanimeVideo | None, tuple[str, ...]]:
    banner = soup.select_one(SEL_BANNER)
    if not banner:
        return None, ()

    title_el = banner.select_one('h1') or banner.select_one('h2') or banner.select_one('h3')
    title = title_el.get_text(strip=True) if title_el else ''

    subtitle_el = banner.select_one('h4.hidden-xs') or banner.select_one('h4')
    subtitle = subtitle_el.get_text(strip=True) if subtitle_el else ''

    tags: list[str] = []
    tag_box = banner.select_one('div.hidden-sm.hidden-md')
    if tag_box:
        for span in tag_box.select('span'):
            t = span.get_text(strip=True)
            if t and t not in tags:
                tags.append(t)

    play_btn = banner.select_one('a.home-banner-play-btn')
    play_url = _abs_url(play_btn.get('href') or '') if play_btn else ''

    thumbnail = ''
    parent = banner.parent
    if parent:
        parent_img = parent.select_one('img')
        thumbnail = _img_src(parent_img)
    if not thumbnail:
        thumbnail = _img_src(banner.select_one('img'))
    if not thumbnail:
        style = banner.get('style') or ''
        m = re.search(r'url\(["\']?([^"\')\s]+)["\']?\)', style)
        if m:
            thumbnail = _abs_url(m.group(1))

    if not play_url and thumbnail:
        m = re.search(r'/thumbnail/(\d+)', thumbnail)
        if m:
            play_url = build_watch_url(m.group(1))

    if not title and not play_url and not thumbnail:
        return None, tuple(tags)

    video = HanimeVideo(
        title=title,
        url=play_url,
        thumbnail=thumbnail,
        author=subtitle,
        video_id=extract_video_id(play_url),
    )
    return video, tuple(tags)


def _parse_category_rows(soup: BeautifulSoup) -> tuple[HanimeCategory, ...]:
    categories: list[HanimeCategory] = []
    home_rows = soup.select_one(SEL_HOME_ROWS)
    if not home_rows:
        return ()

    current_name = ''
    current_url = ''
    current_videos: list[HanimeVideo] = []

    def _flush() -> None:
        if current_name or current_videos:
            categories.append(HanimeCategory(current_name, current_url, tuple(current_videos)))

    for child in home_rows.children:
        name = getattr(child, 'name', None)
        if not name:
            continue
        classes = child.get('class') or []
        if name == 'a' and 'horizontal-row-title' in classes:
            if current_name or current_videos:
                _flush()
            raw_text = child.get_text(strip=True)
            current_name = raw_text.replace('查看更多arrow_forward_ios', '').replace('arrow_forward_ios', '').strip()
            current_url = _abs_url(child.get('href') or '')
            current_videos = []
        elif name == 'div' and (current_name or current_url):
            for vi in child.select(SEL_OLD_CARD):
                v = _parse_old_card(vi)
                if v is not None:
                    current_videos.append(v)

    if current_name or current_videos:
        _flush()
    return tuple(categories)


def _parse_nav_genres(soup: BeautifulSoup) -> tuple[HanimeTag, ...]:
    genres: list[HanimeTag] = []
    seen: set[str] = set()
    for a in soup.select(SEL_NAV_GENRES):
        href = (a.get('href') or '').strip()
        if '/search?genre=' not in href:
            continue
        text = a.get_text(strip=True)
        if not text or '查看更多' in text or text in seen:
            continue
        seen.add(text)
        abs_href = _abs_url(href)
        qs = parse_qs(urlparse(abs_href).query)
        val = (qs.get('genre') or [text])[0]
        genres.append(HanimeTag(kind='genre', label=text, value=val, url=abs_href))
    return tuple(genres)


def parse_home(html: str) -> HanimeHome:
    if is_challenge_html(html):
        raise ChallengeError('页面触发了 Cloudflare 验证')
    soup = _soup(html)
    banner, banner_tags = _parse_banner(soup)
    categories = _parse_category_rows(soup)
    genres = _parse_nav_genres(soup)
    if banner is None and not categories and not genres:
        raise StructureError('首页结构异常，未找到推荐横幅或分类列表')
    return HanimeHome(banner=banner, banner_tags=banner_tags, categories=categories, genres=genres)


# ---------------------------------------------------------------- 搜索解析

def _parse_pagination(
    soup: BeautifulSoup, page_url: str
) -> tuple[int, int, bool, str, str, tuple[tuple[int, str], ...]]:
    current_page = 1
    if page_url:
        qs = parse_qs(urlparse(page_url).query)
        raw_p = (qs.get('page') or ['1'])[0]
        if raw_p.isdigit() and int(raw_p) > 0:
            current_page = int(raw_p)

    page_map: dict[int, str] = {}
    for a in soup.select('a[href*="page="]'):
        href = (a.get('href') or '').strip()
        if not href:
            continue
        abs_href = _abs_url(href, page_url or BASE_URL)
        qs = parse_qs(urlparse(abs_href).query)
        raw_p = (qs.get('page') or [''])[0]
        if raw_p.isdigit():
            pnum = int(raw_p)
            if pnum > 0 and pnum not in page_map:
                page_map[pnum] = abs_href

    total_pages = max([current_page, *page_map.keys()])
    next_url = page_map.get(current_page + 1, '')
    prev_url = page_map.get(current_page - 1, '') if current_page > 1 else ''
    if current_page > 1 and not prev_url and page_url:
        prev_url = build_page_url(page_url, current_page - 1)
    has_next = bool(next_url) or any(p > current_page for p in page_map)
    if not next_url and has_next:
        next_p = min(p for p in page_map if p > current_page)
        next_url = page_map[next_p]
    return current_page, total_pages, has_next, next_url, prev_url, tuple(sorted(page_map.items()))


def _looks_like_hanime_page(soup: BeautifulSoup, html: str) -> bool:
    if soup.select_one(SEL_NEW_CARD_WRAP) or soup.select_one('#main-nav-home') or soup.select_one('form[action*="/search"]'):
        return True
    low = html.lower()
    return 'hanime1' in low and ('/search' in low or 'navbar' in low or 'pagination' in low)


def parse_search(html: str, page_url: str = '') -> HanimeSearchPage:
    if is_challenge_html(html):
        raise ChallengeError('搜索页触发了 Cloudflare 验证')
    soup = _soup(html)
    page, total_pages, has_next, next_url, prev_url, extra = _parse_pagination(soup, page_url)

    # 1. 旧布局（关键词搜索）
    old_items = soup.select(SEL_OLD_CARD)
    if old_items:
        videos: list[HanimeVideo] = []
        seen_urls: set[str] = set()
        for el in old_items:
            v = _parse_old_card(el)
            if v is not None and v.url not in seen_urls:
                seen_urls.add(v.url)
                videos.append(v)
        return HanimeSearchPage(
            videos=tuple(videos), layout='old', page=page, total_pages=total_pages,
            has_next=has_next, next_url=next_url, prev_url=prev_url, extra_pages=extra,
        )

    # 2. 新布局（tags[] / genre 搜索）
    new_links = soup.select(SEL_NEW_CARD_LINK)
    if new_links:
        videos = []
        seen_urls = set()
        for a in new_links:
            v = _parse_new_card(a)
            if v is not None and v.url not in seen_urls:
                seen_urls.add(v.url)
                videos.append(v)
        if videos:
            return HanimeSearchPage(
                videos=tuple(videos), layout='new', page=page, total_pages=total_pages,
                has_next=has_next, next_url=next_url, prev_url=prev_url, extra_pages=extra,
            )

    # 3. 无结果 vs 结构异常
    if _looks_like_hanime_page(soup, html):
        return HanimeSearchPage(
            videos=(), layout='empty', page=page, total_pages=total_pages,
            has_next=has_next, next_url=next_url, prev_url=prev_url, extra_pages=extra,
        )
    raise StructureError('搜索页结构异常，未能识别视频卡片或搜索页面')


# ---------------------------------------------------------------- 详情解析

_JS_CONST_SOURCE_RE = re.compile(r"""const\s+source\s*=\s*['"]([^'"]+)['"]""", re.I)
_SCRIPT_SRC_RE = re.compile(
    r"""(?:source|src)\s*[:=]\s*['"](https?://[^'"]+|//[^'"]+|[^'"]+\.(?:mp4|m3u8)[^'"]*)['"]""",
    re.I,
)
_MEDIA_URL_RE = re.compile(r"""https?://[^"'\s<>]+\.(?:mp4|m3u8)[^"'\s<>]*""", re.I)
_DATA_URL_RE = re.compile(r"""data-url=["']([^"']+)["']""", re.I)
_QUALITY_IN_TEXT_RE = re.compile(r'(?<!\d)(2160|1440|1080|720|480|360|240)p?(?!\d)', re.I)
_IGNORE_MEDIA_HOSTS = ('cdnjs.cloudflare.com', 'cdn.jsdelivr.net')


def is_hls_url(url: str) -> bool:
    """判断地址是否为 HLS（.m3u8）流。"""
    if not url:
        return False
    return urlparse(url.strip()).path.lower().endswith('.m3u8') or '.m3u8' in urlparse(url.strip()).path.lower()


def _looks_like_media_url(raw_url: str) -> bool:
    u = _html.unescape(raw_url or '').strip()
    if not u:
        return False
    low = u.lower()
    if any(h in low for h in _IGNORE_MEDIA_HOSTS):
        return False
    path = urlparse(u).path.lower()
    return path.endswith('.mp4') or path.endswith('.m3u8')


def _parse_height(size_attr: str) -> int | None:
    s = (size_attr or '').strip().lower()
    if s.endswith('p'):
        s = s[:-1].strip()
    if s.isdigit():
        val = int(s)
        if 100 <= val <= 4320:
            return val
    return None


def _infer_height(text: str) -> int:
    m = _QUALITY_IN_TEXT_RE.search(text or '')
    if m:
        val = int(m.group(1))
        if 100 <= val <= 4320:
            return val
    return 0


def _clean_media_url(raw_url: str) -> str:
    return _abs_url(_html.unescape(raw_url or '').strip())


def merge_sources(*groups: tuple[HanimeSource, ...] | list[HanimeSource]) -> tuple[HanimeSource, ...]:
    """合并多组视频源：按 URL 去重，优先高清晰度，同清晰度优先直链 MP4（再排 HLS .m3u8）。"""
    seen_urls: set[str] = set()
    items: list[HanimeSource] = []
    for g in groups:
        for src in g or ():
            u = _clean_media_url(src.url)
            if not u or u in seen_urls:
                continue
            seen_urls.add(u)
            h = int(src.height or 0)
            lbl = src.label or (f'{h}p' if h > 0 else ('HLS' if is_hls_url(u) else '默认'))
            items.append(HanimeSource(height=h, url=u, label=lbl))
    items.sort(key=lambda s: (-int(s.height or 0), 1 if is_hls_url(s.url) else 0))
    return tuple(items)


def _extract_fallback_sources(soup: BeautifulSoup, html: str) -> list[HanimeSource]:
    """从非标准 <video#player> 结构中兜底提取视频源（input 隐藏域 / JS const source / m3u8 / mp4）。"""
    found: list[HanimeSource] = []
    seen: set[str] = set()

    def _add(raw_url: str, hint: str = '') -> None:
        if not _looks_like_media_url(raw_url):
            return
        u = _clean_media_url(raw_url)
        if not u or u in seen:
            return
        seen.add(u)
        h = _parse_height(hint) or _infer_height(hint) or _infer_height(u)
        lbl = f'{h}p' if h > 0 else ('HLS' if is_hls_url(u) else '默认')
        found.append(HanimeSource(height=h, url=u, label=lbl))

    # 1. 页面中任意 <source> 或 <input type="hidden" value="...mp4/m3u8">
    for s in soup.select('video source, source'):
        _add(s.get('src') or s.get('data-src') or '', s.get('size') or s.get('label') or '')
    for inp in soup.select('input[value]'):
        val = inp.get('value') or ''
        if _looks_like_media_url(val):
            _add(val, inp.get('id') or inp.get('name') or '')

    # 2. 内联脚本变量：const source = 'https://...m3u8' 等（hanime1 HLS/新视频常用）
    for m in _JS_CONST_SOURCE_RE.finditer(html):
        _add(m.group(1))
    for m in _SCRIPT_SRC_RE.finditer(html):
        _add(m.group(1))
    for m in _MEDIA_URL_RE.finditer(html):
        _add(m.group(0))

    found.sort(key=lambda s: (-int(s.height or 0), 1 if is_hls_url(s.url) else 0))
    return found


def build_download_url(video_id: str) -> str:
    vid = re.sub(r'\D+', '', str(video_id or ''))
    return f'{BASE_URL}/download?v={vid}' if vid else ''


def parse_download_page(html: str, page_url: str = '') -> HanimeDetail | None:
    """解析 https://hanime1.me/download?v=<id> 页面里的直接下载源（a[data-url] / a[href] / mp4 / m3u8）。"""
    if is_challenge_html(html):
        raise ChallengeError('下载页触发了 Cloudflare 验证')
    soup = _soup(html)
    found: list[HanimeSource] = []
    seen: set[str] = set()

    def _add(raw_url: str, hint: str = '') -> None:
        if not _looks_like_media_url(raw_url):
            return
        u = _clean_media_url(raw_url)
        if not u or u in seen:
            return
        seen.add(u)
        h = _parse_height(hint) or _infer_height(hint) or _infer_height(u)
        lbl = f'{h}p' if h > 0 else ('HLS' if is_hls_url(u) else '默认')
        found.append(HanimeSource(height=h, url=u, label=lbl))

    for a in soup.select('a[data-url]'):
        hint = a.get_text(' ', strip=True) or (a.parent.get_text(' ', strip=True) if a.parent else '')
        _add(a.get('data-url') or '', hint)
    for a in soup.select('a[href]'):
        href = a.get('href') or ''
        if _looks_like_media_url(href):
            _add(href, a.get_text(' ', strip=True))
    for s in soup.select('video source[src], source[src]'):
        _add(s.get('src') or '', s.get('size') or '')
    for m in _DATA_URL_RE.finditer(html):
        _add(m.group(1))
    for m in _MEDIA_URL_RE.finditer(html):
        _add(m.group(0))

    ordered = merge_sources(found)
    if not ordered:
        return None

    title_el = soup.select_one('title')
    raw_title = title_el.get_text(strip=True) if title_el else ''
    raw_title = re.sub(r'^(?:下載|下载)\s+', '', raw_title.replace('\xa0', ' ')).strip()
    title = _clean_title(raw_title)
    og_img = soup.select_one('meta[property="og:image"], meta[name="og:image"]')
    poster = _abs_url((og_img.get('content') or '').strip()) if og_img else ''
    vid = extract_video_id(page_url)
    return HanimeDetail(
        video_id=vid or 'unknown',
        title=title or (f'Hanime {vid}' if vid else 'Hanime 视频'),
        page_url=build_watch_url(vid) if vid else page_url,
        poster=poster,
        sources=ordered,
    )


def _is_navigation_element(element) -> bool:
    for parent in element.parents:
        pid = (parent.get('id') or '').strip()
        pclasses = ' '.join(parent.get('class') or [])
        if pid in ('main-nav-home', 'sub-nav-home-mobile', 'navbar'):
            return True
        if parent.name in ('nav', 'header', 'footer'):
            return True
        if any(m in pclasses for m in ('navbar', 'nav-menu', 'sidebar', 'side-nav', 'main-nav', 'sub-nav')):
            return True
    return False


def _classify_tag_link(a) -> HanimeTag | None:
    href = (a.get('href') or '').strip()
    text = a.get_text(strip=True)
    if not href or not text:
        return None
    abs_href = _abs_url(href)
    parsed = urlparse(abs_href)
    if not parsed.path.endswith('/search'):
        return None
    qs = parse_qs(parsed.query)

    # 1. tags[] 标签（最常见）
    if 'tags[]' in qs or 'tags%5B%5D=' in href or 'tags[]=' in href:
        vals = qs.get('tags[]') or []
        cleaned = _clean_tag_text(text)
        value = vals[0] if vals else cleaned
        if cleaned:
            return HanimeTag(kind='tags[]', label=cleaned, value=value, url=abs_href)

    # 2. Hashtag query 标签
    if 'query' in qs and text.startswith('#'):
        val = unquote(qs['query'][0]) if qs['query'] else text.lstrip('#')
        return HanimeTag(kind='query', label=text, value=val, url=abs_href)

    # 3. Genre 标签
    if 'genre' in qs:
        val = unquote(qs['genre'][0]) if qs['genre'] else text
        cleaned = _clean_tag_text(text)
        if cleaned:
            return HanimeTag(kind='genre', label=cleaned, value=val, url=abs_href)

    return None


def _extract_detail_tags(soup: BeautifulSoup) -> tuple[HanimeTag, ...]:
    tags: list[HanimeTag] = []
    seen: set[str] = set()

    wrapper = soup.select_one(SEL_DETAIL_TAGS)
    if wrapper is not None:
        links = wrapper.select('a[href*="/search"]')
    else:
        # 仅在 .video-tags-wrapper 不存在时回退，仍排除导航与相关视频卡片
        links = []
        for a in soup.select('a[href*="/search"]'):
            if _is_navigation_element(a):
                continue
            if a.find_parent(class_='video-item-container') or a.find_parent(class_='home-rows-videos-wrapper'):
                continue
            links.append(a)

    for a in links:
        tag = _classify_tag_link(a)
        if tag is None:
            continue
        key = f'{tag.kind}:{tag.label.lower()}'
        if key not in seen:
            seen.add(key)
            tags.append(tag)
    return tuple(tags)


def parse_detail(html: str, page_url: str) -> HanimeDetail:
    if is_challenge_html(html):
        raise ChallengeError('详情页触发了 Cloudflare 验证')
    soup = _soup(html)

    # 标题：优先实测主选择器 h3.video-details-wrapper#shareBtn-title
    raw_title = ''
    for sel in (SEL_DETAIL_TITLE, SEL_DETAIL_TITLE_ALT, 'h1'):
        el = soup.select_one(sel)
        if el and el.get_text(strip=True):
            raw_title = el.get_text(strip=True)
            break
    if not raw_title:
        og = soup.select_one('meta[property="og:title"]')
        if og and (og.get('content') or '').strip():
            raw_title = (og.get('content') or '').strip()
    if not raw_title:
        t = soup.select_one('title')
        if t and t.get_text(strip=True):
            raw_title = t.get_text(strip=True)
    title = _clean_title(raw_title)

    # 播放器与视频源
    player = soup.select_one(SEL_PLAYER) or soup.select_one('video')
    poster = _abs_url(player.get('poster') or '') if player is not None else ''
    if not poster:
        og_img = soup.select_one('meta[property="og:image"], meta[name="og:image"]')
        if og_img and (og_img.get('content') or '').strip():
            poster = _abs_url((og_img.get('content') or '').strip())

    by_height: dict[int, HanimeSource] = {}
    fallback_sources: list[HanimeSource] = []

    if player is not None:
        for s in player.select('source'):
            src = _clean_media_url(s.get('src') or s.get('data-src') or '')
            if not src:
                continue
            height = _parse_height(s.get('size') or '')
            if height is not None:
                by_height.setdefault(height, HanimeSource(height=height, url=src))
            else:
                fallback_sources.append(HanimeSource(height=0, url=src, label=(s.get('size') or '默认').strip()))

        if not by_height and not fallback_sources:
            direct_src = _clean_media_url(player.get('src') or player.get('data-src') or '')
            if direct_src:
                h = _infer_height(direct_src)
                fallback_sources.append(HanimeSource(height=h, url=direct_src, label=f'{h}p' if h else '默认'))

    ordered = [by_height[h] for h in sorted(by_height.keys(), reverse=True)]
    if not ordered:
        ordered = fallback_sources
    if not ordered:
        ordered = _extract_fallback_sources(soup, html)
    if not ordered:
        if player is None:
            raise StructureError('详情页未找到播放器元素（video#player）')
        raise StructureError('详情页未找到可用的视频源地址')

    tags = _extract_detail_tags(soup)

    author_el = soup.select_one('#video-artist-name, a#video-artist-name')
    author = author_el.get_text(strip=True) if author_el else ''

    vid = extract_video_id(page_url)
    return HanimeDetail(
        video_id=vid or 'unknown',
        title=title or (f'Hanime {vid}' if vid else 'Hanime 视频'),
        page_url=page_url,
        poster=poster,
        sources=tuple(ordered),
        tags=tags,
        author=author,
    )
