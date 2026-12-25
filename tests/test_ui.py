"""Hanime 插件 Qt 界面离线测试（内置播放器、观看列表、历史记录、拖拽框选批量操作）。"""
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

from PySide6.QtCore import QEvent, QObject, QPointF, Qt, Signal  # noqa: E402
from PySide6.QtGui import QKeyEvent, QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

import test_core  # noqa: E402
from hanime_plugin import parse  # noqa: E402
from hanime_plugin.client import HanimeClient  # noqa: E402
from hanime_plugin.player import PlayerState  # noqa: E402
from hanime_plugin.ui import HanimePage  # noqa: E402


DETAIL_3001_HTML = test_core.DETAIL_HTML.replace('9999', '3001').replace('測試詳情標題', '視頻 3001')
DETAIL_3002_HTML = test_core.DETAIL_HTML.replace('9999', '3002').replace('測試詳情標題', '視頻 3002')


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
        self.confirm_answer = True

    def run_on_ui(self, fn: Any) -> None:
        self._bridge.call.emit(fn)

    def on_theme_changed(self, fn: Any) -> None:
        self.theme_callbacks.append(fn)

    def open_external(self, url: str) -> None:
        self.external_urls.append(url)

    def notify(self, text: str, kind: str = 'info') -> None:
        self.notifications.append((text, kind))

    def confirm(self, title: str, text: str, ok: str = '确定', danger: bool = False) -> bool:
        return self.confirm_answer

    def trigger_dark_theme(self) -> None:
        self.theme = {'bg': '#191919', 'surface': '#1f1f1f', 'text': '#f9f9f7', 'accent': '#c6613f', 'dark': True}
        for cb in list(self.theme_callbacks):
            cb()


class FakeTaskService:
    def __init__(self, download_dir: str = '/tmp/fake-dl') -> None:
        self.download_dir = download_dir
        self.added: list[tuple[str, int | None, bool, str | None]] = []
        self.batch_calls: list[tuple[list[str], int | None, bool, str | None]] = []

    def add_url(self, url: str, *, prefer_height: int | None = None, auto_download: bool = False,
                subfolder: str | None = None) -> None:
        self.added.append((url, prefer_height, auto_download, subfolder))

    def add_urls(self, urls: list[str], *, prefer_height: int | None = None, auto_download: bool = False,
                 subfolder: str | None = None) -> int:
        clean = list(urls)
        self.batch_calls.append((clean, prefer_height, auto_download, subfolder))
        for u in clean:
            self.added.append((u, prefer_height, auto_download, subfolder))
        return len(clean)


class FakeGuiContext(test_core.FakeContext):
    def __init__(self, bridge: _UiBridge, *, proxy: str = '', capture: Any = None) -> None:
        super().__init__(proxy=proxy, capture=capture)
        self.ui = FakeUiService(bridge)
        self.tasks = FakeTaskService()


class FakePlayerBackend:
    """可编程的假 libmpv 后端，用来离线验证进度保存、切换清晰度、断点续播与自动连播。"""

    def __init__(self, wid: int) -> None:
        self.wid = wid
        self.loads: list[dict[str, Any]] = []
        self.state = PlayerState(time_pos=0.0, duration=600.0, paused=False, eof_reached=False, core_idle=False)
        self.shutdown_called = False

    def load(self, url: str, *, user_agent='', referer='', proxy='', start_sec=0.0, paused=False) -> None:
        self.loads.append({
            'url': url, 'user_agent': user_agent, 'referer': referer,
            'proxy': proxy, 'start_sec': start_sec, 'paused': paused,
        })
        self.state = PlayerState(
            time_pos=start_sec, duration=600.0, paused=paused, eof_reached=False, core_idle=False
        )

    def set_paused(self, paused: bool) -> None:
        self.state = PlayerState(**{**self.state.__dict__, 'paused': paused})

    def toggle_pause(self) -> None:
        self.set_paused(not self.state.paused)

    def stop(self) -> None:
        self.state = PlayerState(core_idle=True)

    def seek_absolute(self, seconds: float) -> None:
        self.state = PlayerState(**{**self.state.__dict__, 'time_pos': seconds, 'eof_reached': False})

    def seek_relative(self, delta: float) -> None:
        self.seek_absolute(max(0.0, self.state.time_pos + delta))

    def set_volume(self, volume: float) -> None:
        self.state = PlayerState(**{**self.state.__dict__, 'volume': volume})

    def set_muted(self, muted: bool) -> None:
        self.state = PlayerState(**{**self.state.__dict__, 'muted': muted})

    def set_speed(self, speed: float) -> None:
        self.state = PlayerState(**{**self.state.__dict__, 'speed': speed})

    def poll_state(self) -> PlayerState:
        return self.state

    def shutdown(self) -> None:
        self.shutdown_called = True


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

        self.assertIs(page._stack.currentWidget(), page._adult_view)
        page._confirm_adult()
        self.assertTrue(ctx.storage.load_json('prefs.json')['adult_confirmed'])
        self.assertIs(page._stack.currentWidget(), page._verify_view)

        ctx.web.capture = None
        page.start_verification()
        self.assertIs(page._stack.currentWidget(), page._verify_view)

        ctx.web.capture = test_core.FakeCapture(
            cookies=[{'name': 'cf_clearance', 'value': 'ok', 'domain': '.hanime1.me', 'path': '/'}],
            user_agent='Mozilla/5.0 Chrome/146.0.0.0 Safari/537.36',
        )
        page.start_verification()
        self.assertTrue(_wait_until(self.app, lambda: page._stack.currentWidget() is page._scroll))
        self.assertEqual(page.status_badge.text(), '已验证')

    def test_embedded_player_history_resume_quality_switch_and_watchlist_autoadvance(self):
        routes = {
            parse.HOME_URL: test_core.FakeResp(200, test_core.HOME_HTML),
            'https://hanime1.me/watch?v=3001': test_core.FakeResp(200, DETAIL_3001_HTML),
            'https://hanime1.me/watch?v=3002': test_core.FakeResp(200, DETAIL_3002_HTML),
        }
        _bridge, ctx, client = self._make_context_and_client(routes)
        backends: list[FakePlayerBackend] = []

        def _make_backend(wid: int) -> FakePlayerBackend:
            b = FakePlayerBackend(wid)
            backends.append(b)
            return b

        page = HanimePage(ctx, client, player_backend_factory=_make_backend)
        self.addCleanup(page.close)
        self.assertTrue(_wait_until(self.app, lambda: page._stack.currentWidget() is page._scroll))

        # 预先把 3001、3002 加入观看列表
        page.library.add_to_watchlist([
            parse.HanimeVideo(title='視頻 3001', url='https://hanime1.me/watch?v=3001', video_id='3001'),
            parse.HanimeVideo(title='視頻 3002', url='https://hanime1.me/watch?v=3002', video_id='3002'),
        ])
        page.open_detail('https://hanime1.me/watch?v=3001', title='視頻 3001', playlist_mode=True)
        self.assertTrue(_wait_until(
            self.app,
            lambda: page._current_detail is not None and page._current_detail.video_id == '3001',
        ))
        # 普通进入详情页默认不自动播放，等待手动点击播放
        self.assertFalse(page._player.is_playing_started())
        self.assertEqual(len(backends), 0)

        # 手动点击开始播放
        page._player.start_playback()
        self.assertTrue(_wait_until(self.app, lambda: len(backends) == 1 and len(backends[0].loads) >= 1))

        backend = backends[0]
        self.assertIn('3001-1080p.mp4', backend.loads[-1]['url'])

        # Alt+3 切换 3 倍速、Alt+0 恢复 1 倍速
        alt3 = QKeyEvent(QEvent.KeyPress, Qt.Key_3, Qt.AltModifier)
        self.assertTrue(page._player.handle_key_event(alt3))
        self.assertAlmostEqual(backend.state.speed, 3.0, places=2)
        self.assertEqual(page._player._speed_combo.currentText(), '3x')
        alt0 = QKeyEvent(QEvent.KeyPress, Qt.Key_0, Qt.AltModifier)
        self.assertTrue(page._player.handle_key_event(alt0))
        self.assertAlmostEqual(backend.state.speed, 1.0, places=2)

        # 模拟播放到 90 秒：自动记录进度到历史记录
        backend.state = PlayerState(time_pos=90.0, duration=600.0, paused=False, eof_reached=False, core_idle=False)
        page._player._poll()
        self.app.processEvents()
        h3001 = page.library.get_history('https://hanime1.me/watch?v=3001')
        self.assertIsNotNone(h3001)
        self.assertAlmostEqual(h3001.position, 90.0, places=1)

        # 切换清晰度到 720p：保留当前 90 秒进度
        src_720 = next(s for s in page._current_detail.sources if s.height == 720)
        page._player.select_source(src_720, keep_position=True)
        self.assertIn('3001-720p.mp4', backend.loads[-1]['url'])
        self.assertAlmostEqual(backend.loads[-1]['start_sec'], 90.0, places=1)

        # 触发播放结束：观看列表自动连播下一个 3002（自动播放）
        backend.state = PlayerState(time_pos=600.0, duration=600.0, paused=True, eof_reached=True, core_idle=False)
        page._player._poll()
        self.assertTrue(_wait_until(
            self.app,
            lambda: page._current_detail is not None and page._current_detail.video_id == '3002',
        ))
        self.assertTrue(page._player.is_playing_started())
        self.assertIn('3002-720p.mp4', backend.loads[-1]['url'])  # 记住了用户偏好的 720p

        # 把 3002 看到 120 秒后离开再重开，验证默认等待播放，手动点击后从 120 秒断点续播
        backend.state = PlayerState(time_pos=120.0, duration=600.0, paused=False, eof_reached=False, core_idle=False)
        page._player._poll()
        page.open_history(push=True)
        self.app.processEvents()
        self.assertEqual(page._current_route.kind, 'history')
        self.assertEqual(len(page.library.history()), 2)

        page.open_detail('https://hanime1.me/watch?v=3002', title='視頻 3002')
        self.assertTrue(_wait_until(
            self.app,
            lambda: page._current_detail is not None and page._current_detail.video_id == '3002',
        ))
        self.assertFalse(page._player.is_playing_started())
        page._player.start_playback()
        self.assertAlmostEqual(backend.loads[-1]['start_sec'], 120.0, places=1)

    def test_rubber_band_drag_selection_batch_watchlist_and_batch_download(self):
        routes = {
            parse.HOME_URL: test_core.FakeResp(200, test_core.HOME_HTML),
            'https://hanime1.me/search?tags%5B%5D=tag1': test_core.FakeResp(200, test_core.SEARCH_NEW_HTML),
            'https://hanime1.me/watch?v=3001': test_core.FakeResp(200, DETAIL_3001_HTML),
        }
        _bridge, ctx, client = self._make_context_and_client(routes)
        page = HanimePage(ctx, client)
        page.resize(960, 720)
        page.show()
        self.addCleanup(page.close)
        self.assertTrue(_wait_until(self.app, lambda: page._stack.currentWidget() is page._scroll))

        # 打开包含 2 张卡片的新布局搜索页
        page.open_search('https://hanime1.me/search?tags%5B%5D=tag1', title='标签：tag1')
        self.assertTrue(_wait_until(self.app, lambda: len(page._selector.cards()) == 2))
        self.app.processEvents()

        cards = page._selector.cards()
        # 普通模式不展示左上角勾选圆圈
        self.assertTrue(all(c.check_btn.isHidden() for c in cards))
        scroll_geom_before = page._scroll.geometry()
        c0_rect = page._selector._card_rect_in_container(cards[0])
        c1_rect = page._selector._card_rect_in_container(cards[1])
        start_pt = c0_rect.topLeft()
        end_pt = c1_rect.bottomRight()

        # 模拟真实鼠标左键拖拽框选两张卡片
        container = page._scroll_content
        g_start = QPointF(container.mapToGlobal(start_pt))
        g_end = QPointF(container.mapToGlobal(end_pt))
        press = QMouseEvent(QEvent.MouseButtonPress, QPointF(start_pt), g_start, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
        move = QMouseEvent(QEvent.MouseMove, QPointF(end_pt), g_end, Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
        release = QMouseEvent(QEvent.MouseButtonRelease, QPointF(end_pt), g_end, Qt.LeftButton, Qt.NoButton, Qt.NoModifier)

        QApplication.sendEvent(container, press)
        QApplication.sendEvent(container, move)
        self.app.processEvents()
        # 悬浮批量条出现时滚动区和卡片位置不得发生任何偏移（防止框选来回震荡）
        self.assertTrue(page._batch_bar.isVisible())
        self.assertEqual(page._scroll.geometry(), scroll_geom_before)
        self.assertEqual(page._selector._card_rect_in_container(cards[0]), c0_rect)

        QApplication.sendEvent(container, release)
        self.app.processEvents()

        # 框选结束后自动进入多选模式并展示左上角勾选圆圈
        self.assertTrue(page._selector.selection_mode())
        self.assertTrue(all(not c.check_btn.isHidden() for c in cards))
        self.assertEqual(page._selector.selected_count(), 2)
        self.assertTrue(all(c.is_selected() for c in cards))
        self.assertTrue(page._batch_bar.isVisible())

        # 多选模式下直接单击卡片逐个取消/重新选中
        c0_center = cards[0].rect().center()
        gc0 = QPointF(cards[0].mapToGlobal(c0_center))
        QApplication.sendEvent(cards[0], QMouseEvent(QEvent.MouseButtonPress, QPointF(c0_center), gc0, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
        QApplication.sendEvent(cards[0], QMouseEvent(QEvent.MouseButtonRelease, QPointF(c0_center), gc0, Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
        self.app.processEvents()
        self.assertEqual(page._selector.selected_count(), 1)
        self.assertFalse(cards[0].is_selected())
        # 再点一次重新勾选上
        QApplication.sendEvent(cards[0], QMouseEvent(QEvent.MouseButtonPress, QPointF(c0_center), gc0, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
        QApplication.sendEvent(cards[0], QMouseEvent(QEvent.MouseButtonRelease, QPointF(c0_center), gc0, Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
        self.app.processEvents()
        self.assertEqual(page._selector.selected_count(), 2)

        # 批量添加到观看列表后自动退出多选模式并隐藏左上角勾选圆圈
        page.batch_watchlist_btn.click()
        self.app.processEvents()
        self.assertFalse(page._selector.selection_mode())
        self.assertTrue(all(c.check_btn.isHidden() for c in cards))
        self.assertEqual(page.library.watchlist_count(), 2)
        self.assertEqual(page.watchlist_btn.text(), '观看列表 (2)')

        # 再次全选并选择 720p 批量下载
        page._selector.select_all()
        idx_720 = next(i for i in range(page._batch_quality.count()) if page._batch_quality.itemData(i) == 720)
        page._batch_quality.setCurrentIndex(idx_720)
        page.batch_download_btn.click()
        self.app.processEvents()

        self.assertEqual(len(ctx.tasks.batch_calls), 1)
        urls, pref_h, auto_dl, sub = ctx.tasks.batch_calls[0]
        self.assertEqual(urls, ['https://hanime1.me/watch?v=3001', 'https://hanime1.me/watch?v=3002'])
        self.assertEqual((pref_h, auto_dl, sub), (720, True, 'hanime'))

        # 普通模式下直接单击卡片封面进入视频详情页（且默认不自动开始播放）
        thumb0 = cards[0].thumb
        t_center = thumb0.rect().center()
        gt0 = QPointF(thumb0.mapToGlobal(t_center))
        QApplication.sendEvent(thumb0, QMouseEvent(QEvent.MouseButtonPress, QPointF(t_center), gt0, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
        QApplication.sendEvent(thumb0, QMouseEvent(QEvent.MouseButtonRelease, QPointF(t_center), gt0, Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
        self.assertTrue(_wait_until(
            self.app,
            lambda: page._current_route.kind == 'detail' and page._current_detail is not None
            and page._current_detail.video_id == '3001',
        ))
        self.assertFalse(page._player.is_playing_started())

        # 切到观看列表页，全选并批量移出
        page.open_watchlist(push=True)
        self.app.processEvents()
        self.assertEqual(len(page._selector.cards()), 2)
        page._selector.select_all()
        page.batch_remove_btn.click()
        self.app.processEvents()
        self.assertEqual(page.library.watchlist_count(), 0)

    def test_collections_playback_shuffle_and_dedicated_subfolder(self):
        routes = {
            parse.HOME_URL: test_core.FakeResp(200, test_core.HOME_HTML),
            'https://hanime1.me/watch?v=3001': test_core.FakeResp(200, DETAIL_3001_HTML),
            'https://hanime1.me/watch?v=3002': test_core.FakeResp(200, DETAIL_3002_HTML),
        }
        _bridge, ctx, client = self._make_context_and_client(routes)
        backends: list[FakePlayerBackend] = []
        page = HanimePage(ctx, client, player_backend_factory=lambda wid: (backends.append(FakePlayerBackend(wid)) or backends[-1]))
        self.addCleanup(page.close)
        self.assertTrue(_wait_until(self.app, lambda: page._stack.currentWidget() is page._scroll))

        # 创建自定义收藏夹并加入 2 个视频
        col = page.library.create_collection('精选')
        page.library.add_to_collection(col.id, [
            parse.HanimeVideo(title='視頻 3001', url='https://hanime1.me/watch?v=3001', video_id='3001'),
            parse.HanimeVideo(title='視頻 3002', url='https://hanime1.me/watch?v=3002', video_id='3002'),
        ])
        page.open_collections(col.id, push=True)
        self.app.processEvents()
        self.assertEqual(page._current_route.kind, 'collections')
        self.assertEqual(len(page._selector.cards()), 2)
        self.assertEqual(page.collections_btn.text(), '收藏夹 (2)')

        # 开启「按收藏夹分子目录」后下载本收藏夹 -> subfolder='hanime/精选'
        page._collection_subfolder = True
        page._download_entire_collection(page.library.get_collection(col.id))
        self.app.processEvents()
        self.assertEqual(ctx.tasks.batch_calls[-1][3], 'hanime/精选')

        # 全局私密保存：保持固定目录名不改名（通过 .nomedia 隐藏），收藏夹自定义目录名同样不加点
        page._private_save = True
        page._download_entire_collection(page.library.get_collection(col.id))
        self.app.processEvents()
        self.assertEqual(ctx.tasks.batch_calls[-1][3], 'hanime/精选')

        col2 = page.library.update_collection_settings(col.id, subfolder='精选v2', private=False)
        page._download_entire_collection(col2)
        self.app.processEvents()
        self.assertEqual(ctx.tasks.batch_calls[-1][3], '精选v2')

        col3 = page.library.update_collection_settings(col.id, subfolder='精选v2', private=True)
        page._download_entire_collection(col3)
        self.app.processEvents()
        self.assertEqual(ctx.tasks.batch_calls[-1][3], '精选v2')
        page._private_save = False

        # 打开「本地下载」页不报错
        page.open_downloads(push=True)
        self.app.processEvents()
        self.assertEqual(page._current_route.kind, 'downloads')

        # 收藏夹随机播放：进入队列播放并播完自动切到另一项
        page._start_collection_queue(col.id, start_index=0, shuffle=True, autoplay=True)
        self.assertTrue(_wait_until(
            self.app,
            lambda: page._current_detail is not None and page._player.is_playing_started(),
        ))
        self.assertTrue(page._queue.is_active())
        self.assertTrue(page._queue.shuffle)
        first_id = page._current_detail.video_id
        self.assertIn(first_id, ('3001', '3002'))

        backends[0].state = PlayerState(time_pos=600.0, duration=600.0, paused=True, eof_reached=True, core_idle=False)
        page._player._poll()
        self.assertTrue(_wait_until(
            self.app,
            lambda: page._current_detail is not None and page._current_detail.video_id != first_id,
        ))

        # 打开管理页面正常渲染
        page.open_manage(push=True)
        self.app.processEvents()
        self.assertEqual(page._current_route.kind, 'manage')

    def test_search_pager_direct_jump_and_fly_particle(self):
        from PySide6.QtCore import QPointF, QRect
        from PySide6.QtGui import QColor, QPixmap
        from hanime_plugin import anim

        page5_html = test_core.SEARCH_NEW_HTML.replace('新佈局卡片一', '第5頁卡片一')
        routes = {
            parse.HOME_URL: test_core.FakeResp(200, test_core.HOME_HTML),
            'https://hanime1.me/search?tags%5B%5D=tag1': test_core.FakeResp(200, test_core.SEARCH_NEW_HTML),
            'https://hanime1.me/search?tags%5B%5D=tag1&page=3': test_core.FakeResp(200, page5_html),
        }
        _bridge, ctx, client = self._make_context_and_client(routes)
        page = HanimePage(ctx, client)
        page.resize(960, 720)
        self.addCleanup(page.close)
        self.assertTrue(_wait_until(self.app, lambda: page._stack.currentWidget() is page._scroll))

        page.open_search('https://hanime1.me/search?tags%5B%5D=tag1', title='标签：tag1')
        self.assertTrue(_wait_until(self.app, lambda: hasattr(page, '_page_jump_input') and page._page_jump_input is not None))

        # 直接输入特定页码 3 并点击跳转
        page._page_jump_input.setText('3')
        page._page_jump_btn.click()
        self.assertTrue(_wait_until(
            self.app,
            lambda: page._current_route.kind == 'search' and 'page=3' in page._current_route.target
            and page._stack.currentWidget() is page._scroll,
        ))
        self.assertEqual(page._selector.cards()[0].video.title, '第5頁卡片一')

        # 验证飞入粒子几何收缩轨迹与绘制无异常
        pix = QPixmap(64, 36)
        pix.fill(QColor('#4488cc'))
        particle = anim._FlyParticle(page, QRect(40, 260, 200, 114), QPointF(220.0, 24.0), pix, QColor('#c6613f'), 54.0)
        start_w = particle.width()
        particle.set_progress(0.5)
        mid_w = particle.width()
        particle.set_progress(1.0)
        end_w = particle.width()
        self.assertGreater(start_w, mid_w)
        self.assertGreaterEqual(mid_w, end_w)
        particle.deleteLater()

    def test_theme_and_stale_request_discard(self):
        gate = threading.Event()
        routes = {
            parse.HOME_URL: test_core.FakeResp(200, test_core.HOME_HTML),
            'https://hanime1.me/watch?v=3001': test_core.FakeResp(200, DETAIL_3001_HTML),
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
        ctx.ui.trigger_dark_theme()
        self.assertIn('#191919', page.styleSheet())

        page.open_detail('https://hanime1.me/watch?v=3001', title='Detail')
        self.assertTrue(_wait_until(
            self.app,
            lambda: page._stack.currentWidget() is page._scroll and any(
                b.text() == '下载 1080p' for b in page.findChildren(QPushButton)
            ),
        ))
        gate.set()
        time.sleep(0.1)
        self.app.processEvents()
        self.assertEqual(page._current_route.kind, 'detail')


if __name__ == '__main__':
    unittest.main()
