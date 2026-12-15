"""Hanime 插件 Qt 界面离线测试（QT_QPA_PLATFORM=offscreen + Fake Host）。"""
from __future__ import annotations

import os
import sys
import threading
import time
import unittest
from pathlib import Path
from typing import Any

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
for p in (str(PLUGIN_ROOT / 'src'), str(PLUGIN_ROOT / 'vendor'), str(PLUGIN_ROOT / 'tests')):
    if p not in sys.path:
        sys.path.insert(0, p)

from PySide6.QtCore import QObject, Signal  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

import test_core  # noqa: E402
from hanime_plugin import parse  # noqa: E402
from hanime_plugin.client import HanimeClient  # noqa: E402
from hanime_plugin.ui import HanimePage  # noqa: E402


class _UiBridge(QObject):
    call = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.call.connect(lambda fn: fn())


class FakeUiService:
    def __init__(self, bridge: _UiBridge) -> None:
        self._bridge = bridge
        self.theme: dict[str, Any] = {'bg': '#fcfcfb', 'surface': '#ffffff', 'text': '#131313', 'accent': '#c6613f'}
        self.theme_callbacks: list[Any] = []
        self.external_urls: list[str] = []
        self.notifications: list[tuple[str, str]] = []

    def run_on_ui(self, fn: Any) -> None:
        self._bridge.call.emit(fn)

    def on_theme_changed(self, fn: Any) -> None:
        self.theme_callbacks.append(fn)

    def open_external(self, url: str) -> None:
        self.external_urls.append(url)

    def notify(self, text: str, kind: str = 'info') -> None:
        self.notifications.append((text, kind))

    def trigger_dark_theme(self) -> None:
        self.theme = {'bg': '#191919', 'surface': '#1f1f1f', 'text': '#f9f9f7', 'accent': '#c6613f', 'dark': True}
        for cb in list(self.theme_callbacks):
            cb()


class FakeTaskService:
    def __init__(self) -> None:
        self.added: list[tuple[str, int | None, bool]] = []

    def add_url(self, url: str, *, prefer_height: int | None = None, auto_download: bool = False) -> None:
        self.added.append((url, prefer_height, auto_download))


class FakeGuiContext(test_core.FakeContext):
    def __init__(self, bridge: _UiBridge, *, proxy: str = '', capture: Any = None) -> None:
        super().__init__(proxy=proxy, capture=capture)
        self.ui = FakeUiService(bridge)
        self.tasks = FakeTaskService()


def _wait_until(app: QApplication, predicate: Any, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    app.processEvents()
    return bool(predicate())


class HanimeUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _make_context_and_client(self, routes: dict[str, Any], *, capture: Any = None,
                                 pre_verified: bool = True, adult_confirmed: bool = True):
        bridge = _UiBridge()
        cap = capture if capture is not None else test_core.FakeCapture(
            cookies=[{'name': 'cf_clearance', 'value': 'v', 'domain': '.hanime1.me', 'path': '/'}],
            user_agent='Mozilla/5.0 Chrome/146.0.0.0 Safari/537.36',
        )
        ctx = FakeGuiContext(bridge, capture=cap)
        if adult_confirmed:
            ctx.storage.save_json('prefs.json', {'adult_confirmed': True})
        calls: list[dict[str, Any]] = []
        client = HanimeClient(ctx, session_factory=lambda imp, p: test_core.FakeHttpSession(routes, calls))
        if pre_verified:
            client.save_capture(cap)
        return bridge, ctx, client

    def test_adult_gate_and_verification_flow(self):
        routes = {parse.HOME_URL: test_core.FakeResp(200, test_core.HOME_HTML)}
        _bridge, ctx, client = self._make_context_and_client(routes, pre_verified=False, adult_confirmed=False)
        page = HanimePage(ctx, client)
        self.addCleanup(page.close)

        # 初次进入显示 18+ 提示
        self.assertIs(page._stack.currentWidget(), page._adult_view)
        page._confirm_adult()
        self.assertTrue(ctx.storage.load_json('prefs.json')['adult_confirmed'])
        # 尚未验证，切到验证引导页
        self.assertIs(page._stack.currentWidget(), page._verify_view)

        # 用户取消验证
        ctx.web.capture = None
        page.start_verification()
        self.assertIs(page._stack.currentWidget(), page._verify_view)

        # 完成验证后自动加载首页
        ctx.web.capture = test_core.FakeCapture(
            cookies=[{'name': 'cf_clearance', 'value': 'ok', 'domain': '.hanime1.me', 'path': '/'}],
            user_agent='Mozilla/5.0 Chrome/146.0.0.0 Safari/537.36',
        )
        page.start_verification()
        self.assertTrue(_wait_until(self.app, lambda: page._stack.currentWidget() is page._scroll))
        self.assertEqual(page.status_badge.text(), '已验证')

    def test_home_search_detail_actions_and_theme(self):
        routes = {
            parse.HOME_URL: test_core.FakeResp(200, test_core.HOME_HTML),
            'https://hanime1.me/search?query=test&type=': test_core.FakeResp(200, test_core.SEARCH_OLD_HTML),
            'https://hanime1.me/watch?v=9999': test_core.FakeResp(200, test_core.DETAIL_HTML),
            'https://hanime1.me/search?tags%5B%5D=*': test_core.FakeResp(200, test_core.SEARCH_NEW_HTML),
        }
        _bridge, ctx, client = self._make_context_and_client(routes)
        page = HanimePage(ctx, client)
        self.addCleanup(page.close)
        self.assertTrue(_wait_until(self.app, lambda: page._stack.currentWidget() is page._scroll))

        # 主题切换刷新样式
        ctx.ui.trigger_dark_theme()
        self.assertIn('#191919', page.styleSheet())

        # 搜索关键词
        page.search_input.setText('test')
        page._on_search_submit()
        self.assertTrue(_wait_until(self.app, lambda: page._stack.currentWidget() is page._scroll and page.back_btn.isEnabled()))

        # 打开详情页
        page.open_detail('https://hanime1.me/watch?v=9999', title='測試詳情標題')
        self.assertTrue(_wait_until(
            self.app,
            lambda: page._stack.currentWidget() is page._scroll and any(
                b.text() == '下载 1080p' for b in page.findChildren(QPushButton)
            ),
        ))

        # 点击下载 1080p 与外部观看
        dl_1080 = next(b for b in page.findChildren(QPushButton) if b.text() == '下载 1080p')
        dl_1080.click()
        self.assertEqual(ctx.tasks.added[-1], ('https://hanime1.me/watch?v=9999', 1080, True))

        parse_btn = next(b for b in page.findChildren(QPushButton) if b.text() == '加入解析')
        parse_btn.click()
        self.assertEqual(ctx.tasks.added[-1], ('https://hanime1.me/watch?v=9999', 1080, False))

        watch_btn = next(b for b in page.findChildren(QPushButton) if b.text() == '外部观看')
        watch_btn.click()
        self.assertEqual(ctx.ui.external_urls[-1], 'https://vdownload.hembed.com/9999-1080p.mp4?sig=ghi')

        # 点击标签跳转新布局搜索
        tag_btn = next(b for b in page.findChildren(QPushButton) if b.text() == '純愛')
        tag_btn.click()
        self.assertTrue(_wait_until(
            self.app,
            lambda: page._stack.currentWidget() is page._scroll and page._current_route.kind == 'search',
        ))

    def test_stale_request_is_discarded_after_navigation(self):
        gate = threading.Event()
        routes = {
            parse.HOME_URL: test_core.FakeResp(200, test_core.HOME_HTML),
            'https://hanime1.me/watch?v=9999': test_core.FakeResp(200, test_core.DETAIL_HTML),
        }

        class SlowHomeSession(test_core.FakeHttpSession):
            def get(self, url: str, **kw):
                if url == parse.HOME_URL:
                    gate.wait(timeout=2.0)
                return super().get(url, **kw)

        bridge = _UiBridge()
        cap = test_core.FakeCapture(
            cookies=[{'name': 'cf_clearance', 'value': 'v', 'domain': '.hanime1.me', 'path': '/'}],
            user_agent='Mozilla/5.0 Chrome/146.0.0.0 Safari/537.36',
        )
        ctx = FakeGuiContext(bridge, capture=cap)
        ctx.storage.save_json('prefs.json', {'adult_confirmed': True})
        client = HanimeClient(ctx, session_factory=lambda imp, p: SlowHomeSession(routes, []))
        client.save_capture(cap)

        page = HanimePage(ctx, client)
        self.addCleanup(page.close)
        # 在首页还在卡住时立刻切到详情页
        page.open_detail('https://hanime1.me/watch?v=9999', title='Detail')
        self.assertTrue(_wait_until(
            self.app,
            lambda: page._stack.currentWidget() is page._scroll and any(
                b.text() == '下载 1080p' for b in page.findChildren(QPushButton)
            ),
        ))
        # 放行慢首页请求，确认它不会覆盖已打开的详情页
        gate.set()
        time.sleep(0.1)
        self.app.processEvents()
        self.assertEqual(page._current_route.kind, 'detail')
        self.assertTrue(any(b.text() == '下载 1080p' for b in page.findChildren(QPushButton)))


if __name__ == '__main__':
    unittest.main()
