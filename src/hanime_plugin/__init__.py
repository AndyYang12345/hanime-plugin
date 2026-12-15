"""Hanime 插件入口（Host API v1）。"""
from __future__ import annotations

from typing import Any

from .client import HanimeClient
from .extractor import HanimeIE


def register(context: Any) -> None:
    """宿主加载插件时调用。注册 yt-dlp 提取器与侧栏浏览页面。"""
    client = HanimeClient(context)
    context.extractors.register(lambda: HanimeIE(client), platform_name='Hanime')

    def _make_page():
        from .ui import HanimePage
        return HanimePage(context, client)

    context.ui.add_page('browse', 'Hanime', _make_page, icon='film')
    context.log.info(f'Hanime 插件已初始化（api_version={context.info.api_version}）')
