"""Hanime 插件入口（Host API v1，跨桌面与移动端）。"""
from __future__ import annotations

from typing import Any

from .client import HanimeClient
from .extractor import HanimeIE
from .library import WatchLibrary
from .mobile_source import HanimeMediaSource


def register(context: Any) -> None:
    """宿主加载插件时调用。注册 yt-dlp 提取器、桌面侧栏页与移动端通用媒体源。"""
    client = HanimeClient(context)
    context.extractors.register(lambda: HanimeIE(client), platform_name='Hanime')

    platform = str(getattr(context, 'platform', 'desktop') or 'desktop')
    if platform == 'desktop':
        def _make_page():
            from .ui import HanimePage
            return HanimePage(context, client)

        context.ui.add_page('browse', 'Hanime', _make_page, icon='film')

    if callable(getattr(context.ui, 'register_media_source', None)):
        library = WatchLibrary(context.storage)
        source = HanimeMediaSource(context, client, library)
        context.ui.register_media_source('browse', 'Hanime', source, icon='film', adult=True)

    context.log.info(f'Hanime 插件已初始化（platform={platform}, api_version={context.info.api_version}）')
