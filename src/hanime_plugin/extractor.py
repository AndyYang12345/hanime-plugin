"""Hanime1 的 yt-dlp InfoExtractor。

通过插件注册到宿主 yt-dlp，使粘贴 hanime1.me/watch?v=... 或从插件页发起下载时，
全部复用宿主原生的解析卡片、清晰度选择、下载队列、断点续传与历史记录。
"""
from __future__ import annotations

from typing import Any

from yt_dlp.extractor.common import InfoExtractor
from yt_dlp.utils import ExtractorError

from . import parse
from .client import HanimeClient, HanimeClientError, VerificationRequiredError
from .download_paths import resolve_subfolder


class HanimeIE(InfoExtractor):
    IE_NAME = 'hanime'
    _VALID_URL = r'https?://(?:www\.)?hanime1\.me/watch\?(?:[^#]*&)?v=(?P<id>\d+)'

    def __init__(self, client: HanimeClient, downloader: Any = None):
        super().__init__(downloader)
        self._client = client

    def _real_extract(self, url: str) -> dict[str, Any]:
        vid = self._match_id(url)
        canonical = parse.build_watch_url(vid)
        try:
            detail = self._client.detail(canonical)
        except VerificationRequiredError as e:
            raise ExtractorError(
                f'{e}（请打开左侧「Hanime」页面完成站点验证后再重试）',
                expected=True,
            ) from None
        except (HanimeClientError, parse.ParseError) as e:
            raise ExtractorError(str(e), expected=True) from None

        headers = {
            'User-Agent': self._client.user_agent,
            'Referer': detail.page_url,
        }
        formats: list[dict[str, Any]] = []
        used_ids: set[str] = set()
        for idx, src in enumerate(detail.sources):
            is_hls = parse.is_hls_url(src.url)
            base_fid = f'{src.height}p' if src.height > 0 else f'source-{idx}'
            if is_hls:
                base_fid = f'{base_fid}-hls'
            fid = base_fid
            n = 2
            while fid in used_ids:
                fid = f'{base_fid}-{n}'
                n += 1
            used_ids.add(fid)
            fmt: dict[str, Any] = {
                'format_id': fid,
                'url': src.url,
                'ext': 'mp4',
                'http_headers': dict(headers),
            }
            if is_hls:
                fmt['protocol'] = 'm3u8_native'
                fmt['preference'] = -1
            if src.height > 0:
                fmt['height'] = src.height
            else:
                fmt['format_note'] = src.label or ('HLS' if is_hls else '默认')
            formats.append(fmt)

        if not formats:
            raise ExtractorError('没有在 Hanime1 页面中找到可下载的视频源', expected=True)

        info: dict[str, Any] = {
            'id': detail.video_id or vid,
            'title': detail.title or f'Hanime {vid}',
            'webpage_url': detail.page_url,
            'age_limit': 18,
            'formats': formats,
        }
        # 若用户启用了独立下载目录（默认开启，存放在 <下载目录>/hanime），直接粘贴链接也自动生效；
        # 开了全局私密保存时目录名前面带点（.hanime）
        try:
            prefs = self._client.context.storage.load_json('prefs.json', {}) or {}
        except Exception:  # noqa: BLE001
            prefs = {}
        sub = resolve_subfolder(prefs)
        if sub:
            info['vd_subfolder'] = sub
        if detail.poster:
            info['thumbnail'] = detail.poster
        if detail.author:
            info['uploader'] = detail.author
        if detail.tags:
            info['tags'] = [t.label for t in detail.tags]
        return info
