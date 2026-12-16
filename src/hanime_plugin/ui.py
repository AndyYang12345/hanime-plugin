"""Hanime 插件界面（PySide6）：首页、搜索、详情（含内置播放器）、观看列表、历史记录与框选批量操作。

严格遵循宿主主题令牌（context.ui.theme），全部网络与图片请求放后台线程，
结果通过 context.ui.run_on_ui 回到界面线程，并用代次（generation）丢弃切屏后的过期结果。
"""
from __future__ import annotations

import datetime
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable

from PySide6.QtCore import QPoint, QPointF, QRect, QSize, Qt
from PySide6.QtGui import QFont, QIntValidator, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from . import anim, parse
from .client import HanimeClient, HanimeClientError, VerificationRequiredError
from .library import HistoryEntry, WatchItem, WatchLibrary, format_time
from .player import EmbeddedPlayerWidget
from .selection import (
    FlowLayout,
    RubberBandSelector,
    SelectableVideoCard,
    build_card_context_menu,
)

PREFS_FILE = 'prefs.json'


def _widget_alive(widget: QWidget | None) -> bool:
    if widget is None:
        return False
    try:
        import shiboken6
        return shiboken6.isValid(widget)
    except Exception:  # noqa: BLE001
        return True


def _format_watched_time(ts: float) -> str:
    if not ts or ts <= 0:
        return ''
    dt = datetime.datetime.fromtimestamp(ts)
    today = datetime.date.today()
    if dt.date() == today:
        return f'今天 {dt.strftime("%H:%M")}'
    if dt.year == today.year:
        return dt.strftime('%m-%d %H:%M')
    return dt.strftime('%Y-%m-%d %H:%M')


@dataclass(frozen=True)
class _Route:
    kind: str       # 'home' | 'search' | 'detail' | 'watchlist' | 'history'
    target: str = ''
    title: str = ''
    playlist_mode: bool = False
    autoplay: bool = False


class HanimePage(QWidget):
    """Hanime 浏览与播放主页面。"""

    def __init__(
        self,
        context: Any,
        client: HanimeClient,
        parent: QWidget | None = None,
        *,
        player_backend_factory: Callable[[int], Any] | None = None,
    ):
        super().__init__(parent)
        self.context = context
        self.client = client
        self.library = WatchLibrary(context.storage)
        self.setObjectName('hanimeRoot')

        self._gen = 0
        self._history: list[_Route] = []
        self._current_route = _Route('home')
        self._current_detail: parse.HanimeDetail | None = None
        self._sel_mode_btn: QPushButton | None = None
        self._img_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix='hanime-img')
        self._closed = False
        self._theme_tokens: dict[str, Any] = {}
        self._player_backend_factory = player_backend_factory

        prefs = self.context.storage.load_json(PREFS_FILE, {}) or {}
        self._adult_ok = bool(prefs.get('adult_confirmed', False))
        self._prefer_quality = str(prefs.get('prefer_quality') or '')
        self._auto_advance = bool(prefs.get('auto_advance', True))

        self._build_ui()
        self._apply_theme()
        self.context.ui.on_theme_changed(self._on_theme_changed)
        self._refresh_watchlist_nav()

        if not self._adult_ok:
            self._stack.setCurrentWidget(self._adult_view)
        elif not self.client.has_session:
            self._show_verify_view('首次使用需要先在浏览器里完成 Hanime1 的 Cloudflare 验证。')
        else:
            self.open_home(push=True)

    # ------------------------------------------------------------ 生命周期与偏好

    def closeEvent(self, event) -> None:
        self._closed = True
        self._gen += 1
        self._save_current_progress()
        self._player.shutdown()
        self._img_pool.shutdown(wait=False, cancel_futures=True)
        super().closeEvent(event)

    def _save_prefs(self, **updates: Any) -> None:
        prefs = self.context.storage.load_json(PREFS_FILE, {}) or {}
        prefs.update(updates)
        self.context.storage.save_json(PREFS_FILE, prefs)

    def _on_theme_changed(self) -> None:
        if not self._closed and _widget_alive(self):
            self._apply_theme()

    def _tok(self, key: str, fallback: str) -> str:
        val = self._theme_tokens.get(key)
        return str(val) if val else fallback

    def _apply_theme(self) -> None:
        raw = self.context.ui.theme
        self._theme_tokens = dict(raw) if isinstance(raw, dict) else {}
        bg = self._tok('bg', '#fcfcfb')
        surface = self._tok('surface', '#ffffff')
        field = self._tok('field', '#ffffff')
        subtle = self._tok('subtle', '#f3f3f0')
        chip = self._tok('chip', '#f6f6f4')
        hover = self._tok('hover', '#0d1e1e1d')
        border = self._tok('border', '#1c1e1e1d')
        border_strong = self._tok('border_strong', '#331e1e1d')
        text = self._tok('text', '#131313')
        text2 = self._tok('text2', '#383835')
        text3 = self._tok('text3', '#7b7974')
        accent = self._tok('accent', '#c6613f')
        accent_hover = self._tok('accent_hover', '#b45636')
        on_accent = self._tok('on_accent', '#ffffff')
        tint_accent = self._tok('tint_accent', '#21d97757')
        primary = self._tok('primary', '#131313')
        primary_hover = self._tok('primary_hover', '#2c2c2a')
        on_primary = self._tok('on_primary', '#f9f9f7')
        ok = self._tok('ok', '#3f7a2e')
        tint_ok = self._tok('tint_ok', '#244f8a3a')
        err = self._tok('err', '#c0392f')
        tint_err = self._tok('tint_err', '#1cd03b3b')

        self._selector.set_accent(accent)

        families = self._theme_tokens.get('font_families') or []
        if families:
            self.setFont(QFont(families[0]))

        self.setStyleSheet(f"""
            QWidget#hanimeRoot {{
                background: {bg};
                color: {text};
            }}
            QFrame#hanimeTopBar {{
                background: {surface};
                border-bottom: 1px solid {border};
            }}
            QFrame#hanimeBatchBar {{
                background: {surface};
                border: 1px solid {border_strong};
                border-radius: 12px;
            }}
            QScrollArea#hanimeScroll {{
                background: {bg};
                border: none;
            }}
            QWidget#hanimeContent {{
                background: {bg};
            }}
            QLineEdit#hanimeSearchInput, QComboBox {{
                background: {field};
                color: {text};
                border: 1px solid {border_strong};
                border-radius: 8px;
                padding: 5px 10px;
                min-height: 22px;
            }}
            QLineEdit#hanimeSearchInput:focus, QComboBox:focus {{
                border: 1px solid {accent};
            }}
            QPushButton#hanimeBtn {{
                background: {surface};
                color: {text};
                border: 1px solid {border_strong};
                border-radius: 8px;
                padding: 6px 12px;
            }}
            QPushButton#hanimeBtn:hover {{
                background: {hover};
            }}
            QPushButton#hanimeBtn:checked {{
                background: {tint_accent};
                border: 1px solid {accent};
                color: {accent};
                font-weight: 600;
            }}
            QPushButton#hanimeBtn[pulse="true"] {{
                background: {accent};
                color: {on_accent};
                border: 1px solid {accent};
                font-weight: 700;
            }}
            QLineEdit#hanimePageJumpInput {{
                background: {field};
                color: {text};
                border: 1px solid {border_strong};
                border-radius: 8px;
                padding: 4px 8px;
                min-height: 22px;
            }}
            QLineEdit#hanimePageJumpInput:focus {{
                border: 1px solid {accent};
            }}
            QPushButton#hanimeBtn:disabled {{
                color: {text3};
                border-color: {border};
            }}
            QPushButton#hanimeMiniBtn {{
                background: {chip};
                color: {text2};
                border: 1px solid {border};
                border-radius: 6px;
                padding: 3px 8px;
                font-size: 12px;
            }}
            QPushButton#hanimeMiniBtn:hover {{
                background: {hover};
                color: {text};
                border-color: {border_strong};
            }}
            QPushButton#hanimePrimaryBtn {{
                background: {accent};
                color: {on_accent};
                border: none;
                border-radius: 8px;
                padding: 7px 14px;
                font-weight: 600;
            }}
            QPushButton#hanimePrimaryBtn:hover {{
                background: {accent_hover};
            }}
            QPushButton#hanimeDarkBtn {{
                background: {primary};
                color: {on_primary};
                border: none;
                border-radius: 8px;
                padding: 7px 14px;
                font-weight: 600;
            }}
            QPushButton#hanimeDarkBtn:hover {{
                background: {primary_hover};
            }}
            QPushButton#hanimeDangerBtn {{
                background: {tint_err};
                color: {err};
                border: 1px solid {err};
                border-radius: 8px;
                padding: 6px 12px;
            }}
            QPushButton#hanimeChip {{
                background: {chip};
                color: {text2};
                border: 1px solid {border};
                border-radius: 14px;
                padding: 4px 12px;
            }}
            QPushButton#hanimeChip:hover {{
                background: {hover};
                color: {text};
                border-color: {border_strong};
            }}
            QFrame#hanimeCard, QFrame#hanimePanel, QFrame#hanimePlayerBox {{
                background: {surface};
                border: 1px solid {border};
                border-radius: 12px;
            }}
            QFrame#hanimeCard:hover {{
                border: 1px solid {accent};
            }}
            QFrame#hanimeCard[selected="true"] {{
                background: {tint_accent};
                border: 2px solid {accent};
            }}
            QFrame#hanimePlayerControls, QFrame#hanimeSubBar {{
                background: {surface};
                border-top: 1px solid {border};
            }}
            QPushButton#hanimeCheckBadge {{
                background: rgba(20, 20, 20, 150);
                color: rgba(255, 255, 255, 110);
                border: 1.5px solid rgba(255, 255, 255, 190);
                border-radius: 12px;
                font-size: 13px;
                font-weight: 700;
                padding: 0;
            }}
            QPushButton#hanimeCheckBadge[checked_state="true"] {{
                background: {accent};
                color: {on_accent};
                border: 1.5px solid {on_accent};
            }}
            QLabel#hanimeCardBadge {{
                background: rgba(18, 18, 18, 195);
                color: #ffffff;
                border-radius: 6px;
                padding: 2px 6px;
                font-size: 11px;
                font-weight: 600;
            }}
            QLabel#hanimeThumb {{
                background: {subtle};
                color: {text3};
                border-radius: 8px;
            }}
            QLabel#hanimePageTitle {{
                color: {text};
                font-size: 20px;
                font-weight: 700;
            }}
            QLabel#hanimeSectionTitle {{
                color: {text};
                font-size: 16px;
                font-weight: 600;
            }}
            QLabel#hanimeCardTitle {{
                color: {text};
                font-size: 13px;
                font-weight: 600;
            }}
            QLabel#hanimeMeta {{
                color: {text3};
                font-size: 12px;
            }}
            QLabel#hanimeSub {{
                color: {text2};
                font-size: 13px;
            }}
            QLabel#hanimeStatusOk {{
                background: {tint_ok};
                color: {ok};
                border-radius: 10px;
                padding: 3px 10px;
                font-size: 12px;
                font-weight: 600;
            }}
            QLabel#hanimeStatusWarn {{
                background: {tint_err};
                color: {err};
                border-radius: 10px;
                padding: 3px 10px;
                font-size: 12px;
                font-weight: 600;
            }}
        """)
        self._refresh_status_badge()

    # ------------------------------------------------------------ 构建骨架

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 顶栏
        top = QFrame()
        top.setObjectName('hanimeTopBar')
        tl = QHBoxLayout(top)
        tl.setContentsMargins(18, 10, 18, 10)
        tl.setSpacing(6)

        self.back_btn = QPushButton('← 返回')
        self.back_btn.setObjectName('hanimeBtn')
        self.back_btn.setEnabled(False)
        self.back_btn.clicked.connect(self.go_back)
        tl.addWidget(self.back_btn)

        self.home_btn = QPushButton('首页')
        self.home_btn.setObjectName('hanimeBtn')
        self.home_btn.clicked.connect(lambda: self.open_home(push=True))
        tl.addWidget(self.home_btn)

        self.watchlist_btn = QPushButton('观看列表')
        self.watchlist_btn.setObjectName('hanimeBtn')
        self.watchlist_btn.clicked.connect(lambda: self.open_watchlist(push=True))
        tl.addWidget(self.watchlist_btn)

        self.history_btn = QPushButton('历史记录')
        self.history_btn.setObjectName('hanimeBtn')
        self.history_btn.clicked.connect(lambda: self.open_history(push=True))
        tl.addWidget(self.history_btn)

        self.search_input = QLineEdit()
        self.search_input.setObjectName('hanimeSearchInput')
        self.search_input.setPlaceholderText('搜索 Hanime1 关键词…')
        self.search_input.returnPressed.connect(self._on_search_submit)
        tl.addWidget(self.search_input, 1)

        self.search_btn = QPushButton('搜索')
        self.search_btn.setObjectName('hanimePrimaryBtn')
        self.search_btn.clicked.connect(self._on_search_submit)
        tl.addWidget(self.search_btn)

        self.refresh_btn = QPushButton('刷新')
        self.refresh_btn.setObjectName('hanimeBtn')
        self.refresh_btn.clicked.connect(self.reload_current)
        tl.addWidget(self.refresh_btn)

        self.status_badge = QLabel('')
        tl.addWidget(self.status_badge)

        self.verify_btn = QPushButton('站点验证')
        self.verify_btn.setObjectName('hanimeBtn')
        self.verify_btn.clicked.connect(self.start_verification)
        tl.addWidget(self.verify_btn)

        root.addWidget(top)

        # 主内容栈（占据顶栏下方全部空间，批量操作条悬浮在底部不挤占布局）
        self._stack = QStackedWidget()
        root.addWidget(self._stack, 1)

        # 悬浮底部批量操作条（不放进 root 布局，显示/隐藏不会导致页面上下跳动或框选震荡）
        self._batch_bar = QFrame(self)
        self._batch_bar.setObjectName('hanimeBatchBar')
        bl = QHBoxLayout(self._batch_bar)
        bl.setContentsMargins(16, 8, 16, 8)
        bl.setSpacing(8)

        self._batch_label = QLabel('已选 0 个视频')
        self._batch_label.setObjectName('hanimeCardTitle')
        bl.addWidget(self._batch_label)

        self._batch_quality = QComboBox()
        self._batch_quality.addItem('最高清晰度', None)
        self._batch_quality.addItem('1080p', 1080)
        self._batch_quality.addItem('720p', 720)
        self._batch_quality.addItem('480p', 480)
        bl.addWidget(self._batch_quality)

        self.batch_download_btn = QPushButton('批量下载')
        self.batch_download_btn.setObjectName('hanimePrimaryBtn')
        self.batch_download_btn.clicked.connect(lambda: self._batch_submit_tasks(auto_download=True))
        bl.addWidget(self.batch_download_btn)

        self.batch_parse_btn = QPushButton('批量加入解析')
        self.batch_parse_btn.setObjectName('hanimeBtn')
        self.batch_parse_btn.clicked.connect(lambda: self._batch_submit_tasks(auto_download=False))
        bl.addWidget(self.batch_parse_btn)

        self.batch_watchlist_btn = QPushButton('批量加入观看列表')
        self.batch_watchlist_btn.setObjectName('hanimeDarkBtn')
        self.batch_watchlist_btn.clicked.connect(self._batch_add_to_watchlist)
        bl.addWidget(self.batch_watchlist_btn)

        self.batch_remove_btn = QPushButton('批量移出')
        self.batch_remove_btn.setObjectName('hanimeDangerBtn')
        self.batch_remove_btn.clicked.connect(self._batch_remove_selected)
        self.batch_remove_btn.hide()
        bl.addWidget(self.batch_remove_btn)

        bl.addStretch(1)

        select_all_btn = QPushButton('全选')
        select_all_btn.setObjectName('hanimeBtn')
        select_all_btn.clicked.connect(lambda: self._selector.select_all())
        bl.addWidget(select_all_btn)

        invert_btn = QPushButton('反选')
        invert_btn.setObjectName('hanimeBtn')
        invert_btn.clicked.connect(lambda: self._selector.invert_selection())
        bl.addWidget(invert_btn)

        clear_sel_btn = QPushButton('取消选择')
        clear_sel_btn.setObjectName('hanimeBtn')
        clear_sel_btn.clicked.connect(self._exit_batch_selection)
        bl.addWidget(clear_sel_btn)

        self._batch_bar.hide()

        self._adult_view = self._build_adult_view()
        self._loading_view = self._build_loading_view()
        self._verify_view = self._build_verify_view()
        self._error_view = self._build_error_view()

        self._scroll = QScrollArea()
        self._scroll.setObjectName('hanimeScroll')
        self._scroll.setWidgetResizable(True)
        self._scroll_content = QWidget()
        self._scroll_content.setObjectName('hanimeContent')
        self._scroll_layout = QVBoxLayout(self._scroll_content)
        self._scroll_layout.setContentsMargins(24, 20, 24, 84)
        self._scroll_layout.setSpacing(18)
        self._scroll.setWidget(self._scroll_content)

        # 框选管理器
        self._selector = RubberBandSelector(self._scroll, self._scroll_content)
        self._selector.selection_changed.connect(self._on_selection_changed)

        # 复用的内置播放器实例（不在详情页时隐藏托管在 self 下，不随 _clear_scroll 销毁）
        self._player = EmbeddedPlayerWidget(self, backend_factory=self._player_backend_factory)
        self._player.hide()
        self._player.progress_updated.connect(self._on_player_progress)
        self._player.playback_finished.connect(self._on_player_finished)
        self._player.quality_changed.connect(self._on_player_quality_changed)
        self._player.external_requested.connect(self._open_external_url)
        self._player.prev_requested.connect(self._play_prev_in_watchlist)
        self._player.next_requested.connect(self._play_next_in_watchlist)

        for w in (self._adult_view, self._loading_view, self._verify_view, self._error_view, self._scroll):
            self._stack.addWidget(w)

        self._refresh_status_badge()

    def _build_adult_view(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setAlignment(Qt.AlignCenter)
        card = QFrame()
        card.setObjectName('hanimePanel')
        card.setMaximumWidth(520)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(28, 28, 28, 28)
        cl.setSpacing(14)

        title = QLabel('成人内容提示（18+）')
        title.setObjectName('hanimePageTitle')
        cl.addWidget(title)

        desc = QLabel(
            'Hanime 插件用于浏览、内置播放和下载 hanime1.me 的成人向视频内容，仅限年满 18 周岁'
            '（或当地法定成年年龄）的用户使用。你可以随时在「设置 → 插件」中关闭或卸载本插件。'
        )
        desc.setObjectName('hanimeSub')
        desc.setWordWrap(True)
        cl.addWidget(desc)

        row = QHBoxLayout()
        row.addStretch(1)
        btn = QPushButton('我已年满 18 周岁，继续')
        btn.setObjectName('hanimePrimaryBtn')
        btn.clicked.connect(self._confirm_adult)
        row.addWidget(btn)
        cl.addLayout(row)

        lay.addWidget(card)
        return w

    def _build_loading_view(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setAlignment(Qt.AlignCenter)
        self._loading_label = QLabel('正在加载…')
        self._loading_label.setObjectName('hanimeSub')
        lay.addWidget(self._loading_label)
        return w

    def _build_verify_view(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setAlignment(Qt.AlignCenter)
        card = QFrame()
        card.setObjectName('hanimePanel')
        card.setMaximumWidth(540)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(28, 28, 28, 28)
        cl.setSpacing(12)

        title = QLabel('需要完成 Hanime1 站点验证')
        title.setObjectName('hanimePageTitle')
        cl.addWidget(title)

        self._verify_msg = QLabel('')
        self._verify_msg.setObjectName('hanimeSub')
        self._verify_msg.setWordWrap(True)
        cl.addWidget(self._verify_msg)

        hint = QLabel(
            '点击下方按钮后，软件会用本插件独立的浏览器配置打开 hanime1.me。'
            '请等待页面通过 Cloudflare 验证并显示内容后，正常关闭那个浏览器窗口，'
            '软件会自动读取 Cookie 和浏览器标识并加密保存在插件数据目录中。'
        )
        hint.setObjectName('hanimeMeta')
        hint.setWordWrap(True)
        cl.addWidget(hint)

        row = QHBoxLayout()
        row.addStretch(1)
        btn = QPushButton('打开浏览器完成验证')
        btn.setObjectName('hanimePrimaryBtn')
        btn.clicked.connect(self.start_verification)
        row.addWidget(btn)
        cl.addLayout(row)

        lay.addWidget(card)
        return w

    def _build_error_view(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setAlignment(Qt.AlignCenter)
        card = QFrame()
        card.setObjectName('hanimePanel')
        card.setMaximumWidth(540)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(28, 28, 28, 28)
        cl.setSpacing(12)

        title = QLabel('页面加载失败')
        title.setObjectName('hanimePageTitle')
        cl.addWidget(title)

        self._error_msg = QLabel('')
        self._error_msg.setObjectName('hanimeSub')
        self._error_msg.setWordWrap(True)
        cl.addWidget(self._error_msg)

        row = QHBoxLayout()
        row.addStretch(1)
        retry = QPushButton('重试')
        retry.setObjectName('hanimePrimaryBtn')
        retry.clicked.connect(self.reload_current)
        row.addWidget(retry)

        reverify = QPushButton('重新验证')
        reverify.setObjectName('hanimeBtn')
        reverify.clicked.connect(self.start_verification)
        row.addWidget(reverify)
        cl.addLayout(row)

        lay.addWidget(card)
        return w

    def _refresh_status_badge(self) -> None:
        if self.client.has_session:
            self.status_badge.setText('已验证')
            self.status_badge.setObjectName('hanimeStatusOk')
        else:
            self.status_badge.setText('未验证')
            self.status_badge.setObjectName('hanimeStatusWarn')
        self.status_badge.style().unpolish(self.status_badge)
        self.status_badge.style().polish(self.status_badge)

    def _refresh_watchlist_nav(self) -> None:
        n = self.library.watchlist_count()
        self.watchlist_btn.setText(f'观看列表 ({n})' if n else '观看列表')

    def _confirm_adult(self) -> None:
        self._adult_ok = True
        self._save_prefs(adult_confirmed=True)
        if not self.client.has_session:
            self._show_verify_view('首次使用需要先完成 Hanime1 站点验证。')
        else:
            self.open_home(push=True)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._position_batch_bar()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._position_batch_bar()

    def keyPressEvent(self, event) -> None:
        if self._current_route.kind == 'detail' and not isinstance(self.focusWidget(), QLineEdit):
            if self._player.handle_key_event(event):
                event.accept()
                return
        super().keyPressEvent(event)

    def _position_batch_bar(self) -> None:
        if not hasattr(self, '_batch_bar') or not _widget_alive(self._batch_bar):
            return
        margin_x = 20
        margin_bottom = 14
        w = max(320, self.width() - margin_x * 2)
        h = max(50, self._batch_bar.sizeHint().height())
        x = max(8, (self.width() - w) // 2)
        y = max(8, self.height() - h - margin_bottom)
        self._batch_bar.setGeometry(x, y, w, h)
        if self._batch_bar.isVisible():
            self._batch_bar.raise_()

    # ------------------------------------------------------------ 批量选择与操作

    def _on_selection_changed(self) -> None:
        count = self._selector.selected_count()
        mode_on = self._selector.selection_mode()
        if self._sel_mode_btn is not None and _widget_alive(self._sel_mode_btn):
            self._sel_mode_btn.blockSignals(True)
            self._sel_mode_btn.setChecked(mode_on)
            self._sel_mode_btn.setText('退出多选' if mode_on else '多选')
            self._sel_mode_btn.blockSignals(False)
        show = count > 0 or mode_on
        visible = show and self._current_route.kind in ('home', 'search', 'watchlist', 'history')
        self._batch_bar.setVisible(visible)
        if visible:
            self._position_batch_bar()
            self._batch_bar.raise_()
        if count > 0:
            self._batch_label.setText(f'已选中 {count} 个视频（可继续点击卡片增删选）')
        else:
            self._batch_label.setText('多选模式（点击视频卡片逐个选中，或按住左键拖拽框选）')

        has_sel = count > 0
        self.batch_download_btn.setEnabled(has_sel)
        self.batch_parse_btn.setEnabled(has_sel)
        self.batch_watchlist_btn.setEnabled(has_sel)
        self.batch_remove_btn.setEnabled(has_sel)

        is_wl = self._current_route.kind == 'watchlist'
        is_hist = self._current_route.kind == 'history'
        self.batch_watchlist_btn.setVisible(not is_wl)
        self.batch_remove_btn.setVisible(is_wl or is_hist)
        if is_wl:
            self.batch_remove_btn.setText('批量移出列表')
        elif is_hist:
            self.batch_remove_btn.setText('批量删除记录')

    def _toggle_selection_mode(self, checked: bool) -> None:
        self._selector.set_selection_mode(checked)
        if not checked:
            self._selector.clear_selection()
        self._on_selection_changed()

    def _exit_batch_selection(self) -> None:
        self._selector.set_selection_mode(False)
        self._selector.clear_selection()
        self._on_selection_changed()

    def _submit_urls(self, urls: list[str], *, prefer_height: int | None, auto_download: bool) -> int:
        if hasattr(self.context.tasks, 'add_urls'):
            return int(self.context.tasks.add_urls(urls, prefer_height=prefer_height, auto_download=auto_download) or 0)
        for u in urls:
            self.context.tasks.add_url(u, prefer_height=prefer_height, auto_download=auto_download)
        return len(urls)

    def _capture_widget_source(self, widget: QWidget | None) -> list[tuple[QRect, QPixmap | None]]:
        if not _widget_alive(widget):
            return []
        tl = widget.mapTo(self, QPoint(0, 0))
        rect = QRect(tl, widget.size())
        pix = widget.pixmap() if isinstance(widget, QLabel) else None
        if pix is not None and pix.isNull():
            pix = None
        return [(rect, pix)]

    def _capture_cards_sources(self, cards: list[SelectableVideoCard]) -> list[tuple[QRect, QPixmap | None]]:
        out: list[tuple[QRect, QPixmap | None]] = []
        for card in cards:
            if not _widget_alive(card):
                continue
            src = self._capture_widget_source(card.thumb)
            if src:
                out.extend(src)
        return out

    def _watchlist_target_pos(self) -> QPointF:
        tl = self.watchlist_btn.mapTo(self, QPoint(0, 0))
        return QPointF(tl.x() + self.watchlist_btn.width() * 0.5, tl.y() + self.watchlist_btn.height() * 0.5)

    def _download_target_pos(self) -> QPointF:
        # 指向宿主左侧侧栏的「解析结果 / 下载」区域
        return QPointF(16.0, 28.0)

    def _fly_to_watchlist(self, sources: list[tuple[QRect, QPixmap | None]]) -> None:
        accent = self._tok('accent', '#c6613f')
        anim.launch_fly_animation(
            self,
            sources,
            self._watchlist_target_pos(),
            accent=accent,
            on_arrive=lambda: anim.pulse_widget(self.watchlist_btn),
        )

    def _fly_to_download(
        self,
        sources: list[tuple[QRect, QPixmap | None]],
        on_arrive: Callable[[], None],
    ) -> None:
        accent = self._tok('accent', '#c6613f')
        anim.launch_fly_animation(
            self,
            sources,
            self._download_target_pos(),
            accent=accent,
            duration_ms=360,
            on_arrive=on_arrive,
        )

    def _batch_submit_tasks(self, *, auto_download: bool) -> None:
        cards = self._selector.selected_cards()
        videos = [c.video for c in cards]
        if not videos:
            return
        sources = self._capture_cards_sources(cards)
        height = self._batch_quality.currentData()
        urls = [v.url for v in videos if v.url]
        self._exit_batch_selection()

        def _commit() -> None:
            added = self._submit_urls(urls, prefer_height=height, auto_download=auto_download)
            action = '加入下载队列' if auto_download else '加入解析列表'
            if added > 0:
                self.context.ui.notify(f'已将 {added} 个视频{action}', 'ok')

        self._fly_to_download(sources, _commit)

    def _batch_add_to_watchlist(self) -> None:
        cards = self._selector.selected_cards()
        videos = [c.video for c in cards]
        if not videos:
            return
        sources = self._capture_cards_sources(cards)
        added, skipped = self.library.add_to_watchlist(videos)
        self._refresh_watchlist_nav()
        self._exit_batch_selection()
        if added > 0:
            self._fly_to_watchlist(sources)
        if added and skipped:
            self.context.ui.notify(f'已添加 {added} 个视频到观看列表（跳过 {skipped} 个已存在）', 'ok')
        elif added:
            self.context.ui.notify(f'已添加 {added} 个视频到观看列表', 'ok')
        else:
            self.context.ui.notify('选中的视频都已在观看列表中', 'info')

    def _batch_remove_selected(self) -> None:
        videos = self._selector.selected_videos()
        if not videos:
            return
        urls = [v.url for v in videos if v.url]
        if self._current_route.kind == 'watchlist':
            removed = self.library.remove_many_from_watchlist(urls)
            self._refresh_watchlist_nav()
            self._exit_batch_selection()
            self.context.ui.notify(f'已从观看列表移出 {removed} 个视频', 'info')
            self.open_watchlist(push=False)
        elif self._current_route.kind == 'history':
            removed = self.library.remove_many_history(urls)
            self._exit_batch_selection()
            self.context.ui.notify(f'已删除 {removed} 条观看历史', 'info')
            self.open_history(push=False)

    # ------------------------------------------------------------ 导航与异步调度

    def _next_gen(self) -> int:
        self._gen += 1
        return self._gen

    def _detach_player(self) -> None:
        """在清空滚动区前把复用的播放器挪回自身托管，防止被 deleteLater 销毁。"""
        if self._player.parentWidget() is not self:
            self._player.setParent(self)
        self._player.hide()

    def _clear_scroll(self) -> None:
        self._detach_player()
        self._sel_mode_btn = None
        self._selector.reset_cards()
        while self._scroll_layout.count():
            item = self._scroll_layout.takeAt(0)
            w = item.widget()
            if w is not None and w is not self._player:
                w.deleteLater()
            elif item.layout() is not None:
                self._clear_layout(item.layout())
        self._scroll.verticalScrollBar().setValue(0)

    def _clear_layout(self, layout: QLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None and w is not self._player:
                w.deleteLater()
            elif item.layout() is not None:
                self._clear_layout(item.layout())

    def _push_route(self, route: _Route, *, push: bool) -> None:
        if self._current_route.kind == 'detail' and route.kind != 'detail':
            self._save_current_progress()
            self._player.stop(emit_progress=False)
            self._current_detail = None
        self._current_route = route
        if push and (not self._history or self._history[-1] != route):
            self._history.append(route)
            if len(self._history) > 40:
                self._history = self._history[-40:]
        self.back_btn.setEnabled(len(self._history) > 1)

    def go_back(self) -> None:
        if len(self._history) <= 1:
            return
        self._history.pop()
        prev = self._history[-1]
        self.back_btn.setEnabled(len(self._history) > 1)
        self._open_route(prev, push=False, use_cache=True)

    def reload_current(self) -> None:
        if not self._adult_ok:
            return
        self._open_route(self._current_route, push=False, use_cache=False)

    def _on_search_submit(self) -> None:
        query = self.search_input.text().strip()
        if not query:
            self.open_home(push=True)
            return
        url = parse.build_search_url(query)
        self.open_search(url, title=f'关键词：「{query}」', push=True)

    def open_home(self, *, push: bool = True, use_cache: bool = True) -> None:
        if not self._adult_ok:
            return
        self._open_route(_Route('home', '', '首页'), push=push, use_cache=use_cache)

    def open_search(self, url: str, *, title: str = '搜索结果', push: bool = True, use_cache: bool = True) -> None:
        if not self._adult_ok:
            return
        self._open_route(_Route('search', url, title), push=push, use_cache=use_cache)

    def open_detail(
        self,
        url: str,
        *,
        title: str = '',
        push: bool = True,
        use_cache: bool = True,
        playlist_mode: bool = False,
        autoplay: bool = False,
    ) -> None:
        if not self._adult_ok:
            return
        self._open_route(
            _Route('detail', url, title, playlist_mode=playlist_mode, autoplay=autoplay),
            push=push,
            use_cache=use_cache,
        )

    def open_watchlist(self, *, push: bool = True) -> None:
        if not self._adult_ok:
            return
        self._open_route(_Route('watchlist', '', '观看列表'), push=push, use_cache=True)

    def open_history(self, *, push: bool = True) -> None:
        if not self._adult_ok:
            return
        self._open_route(_Route('history', '', '历史记录'), push=push, use_cache=True)

    def _open_route(self, route: _Route, *, push: bool, use_cache: bool) -> None:
        self._push_route(route, push=push)
        self._selector.set_selection_mode(False)
        gen = self._next_gen()

        if route.kind == 'watchlist':
            self._render_watchlist(gen)
            return
        if route.kind == 'history':
            self._render_history(gen)
            return

        self._batch_bar.hide()
        self._loading_label.setText(f'正在加载 {route.title or "页面"}…')
        self._stack.setCurrentWidget(self._loading_view)

        def _work() -> None:
            try:
                if route.kind == 'home':
                    data: Any = self.client.home(use_cache=use_cache)
                elif route.kind == 'search':
                    data = self.client.search_url(route.target, use_cache=use_cache)
                elif route.kind == 'detail':
                    data = self.client.detail(route.target, use_cache=use_cache)
                else:
                    raise HanimeClientError('未知页面类型')
            except VerificationRequiredError as e:
                self._ui_call(gen, lambda msg=str(e): self._show_verify_view(msg))
                return
            except (HanimeClientError, parse.ParseError) as e:
                self._ui_call(gen, lambda msg=str(e): self._show_error_view(msg))
                return
            except Exception as e:  # noqa: BLE001
                self._ui_call(gen, lambda msg=f'未知错误：{e}': self._show_error_view(msg))
                return

            if route.kind == 'home':
                self._ui_call(gen, lambda d=data: self._render_home(d, gen))
            elif route.kind == 'search':
                self._ui_call(gen, lambda d=data, r=route: self._render_search(d, r, gen))
            elif route.kind == 'detail':
                self._ui_call(gen, lambda d=data, r=route: self._render_detail(d, r, gen))

        threading.Thread(target=_work, daemon=True, name=f'hanime-load-{gen}').start()

    def _ui_call(self, gen: int, fn: Callable[[], None]) -> None:
        def _wrapped() -> None:
            if self._closed or gen != self._gen or not _widget_alive(self):
                return
            fn()
        self.context.ui.run_on_ui(_wrapped)

    def _show_verify_view(self, msg: str) -> None:
        self._batch_bar.hide()
        self._refresh_status_badge()
        self._verify_msg.setText(msg)
        self._stack.setCurrentWidget(self._verify_view)

    def _show_error_view(self, msg: str) -> None:
        self._batch_bar.hide()
        self._refresh_status_badge()
        self._error_msg.setText(msg)
        self._stack.setCurrentWidget(self._error_view)

    def start_verification(self) -> None:
        """必须在界面线程调用：弹出宿主站点验证窗口，完成后重新加载当前页面。"""
        try:
            sd = self.client.verify_in_browser(browser='Chrome')
        except VerificationRequiredError as e:
            self.context.ui.notify(str(e), 'error')
            self._show_verify_view(str(e))
            return
        except Exception as e:  # noqa: BLE001
            self.context.ui.notify(f'站点验证失败：{e}', 'error')
            self._show_verify_view(f'站点验证失败：{e}')
            return

        if sd is None:
            self.context.ui.notify('已取消站点验证', 'info')
            return

        self._refresh_status_badge()
        self.context.ui.notify('站点验证完成，正在加载页面…', 'ok')
        if not self._adult_ok:
            self._adult_ok = True
            self._save_prefs(adult_confirmed=True)
        self._open_route(self._current_route, push=False, use_cache=False)

    # ------------------------------------------------------------ 异步图片加载

    def _load_image_async(
        self,
        url: str,
        target_label: QLabel,
        size: QSize,
        gen: int,
        *,
        on_loaded: Callable[[QPixmap], None] | None = None,
    ) -> None:
        if not url:
            target_label.setText('无封面')
            return

        def _fetch() -> None:
            if self._closed or gen != self._gen:
                return
            data = self.client.image(url)
            if self._closed or gen != self._gen:
                return

            def _apply() -> None:
                if self._closed or gen != self._gen or not _widget_alive(target_label):
                    return
                if not data:
                    target_label.setText('封面加载失败')
                    return
                pix = QPixmap()
                if pix.loadFromData(data):
                    scaled = pix.scaled(size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                    x = max(0, (scaled.width() - size.width()) // 2)
                    y = max(0, (scaled.height() - size.height()) // 2)
                    cropped = scaled.copy(x, y, min(size.width(), scaled.width()), min(size.height(), scaled.height()))
                    target_label.setText('')
                    target_label.setPixmap(cropped)
                    if on_loaded is not None:
                        on_loaded(pix)
                else:
                    target_label.setText('封面不可用')

            self.context.ui.run_on_ui(_apply)

        try:
            self._img_pool.submit(_fetch)
        except RuntimeError:
            pass

    # ------------------------------------------------------------ 卡片构建助手

    def _make_card(
        self,
        video: parse.HanimeVideo,
        gen: int,
        *,
        subtitle_extra: str = '',
        badge_text: str = '',
        on_open: Callable[[parse.HanimeVideo], None] | None = None,
        extra_context_actions: list[tuple[str, Callable[[], None]]] | None = None,
    ) -> SelectableVideoCard:
        in_wl = self.library.in_watchlist(video.url)
        open_cb = on_open or (lambda v: self.open_detail(v.url, title=v.title, push=True))

        def _show_menu(card: SelectableVideoCard, global_pos: QPoint) -> None:
            cur_in_wl = self.library.in_watchlist(card.video.url)
            menu = build_card_context_menu(
                self,
                card,
                in_watchlist=cur_in_wl,
                on_open=lambda: open_cb(card.video),
                on_toggle_select=lambda: self._selector.toggle_card(card),
                on_toggle_watchlist=lambda: self._toggle_single_watchlist(card.video, source_widget=card.thumb),
                on_download=lambda: self._fly_to_download(
                    self._capture_widget_source(card.thumb),
                    lambda u=card.video.url: self._submit_urls([u], prefer_height=None, auto_download=True),
                ),
                on_parse=lambda: self._fly_to_download(
                    self._capture_widget_source(card.thumb),
                    lambda u=card.video.url: self._submit_urls([u], prefer_height=None, auto_download=False),
                ),
                extra_actions=extra_context_actions,
            )
            menu.exec(global_pos)

        card = SelectableVideoCard(
            video,
            subtitle_extra=subtitle_extra,
            badge_text=badge_text,
            in_watchlist=in_wl,
            on_open=open_cb,
            on_toggle_select=lambda c: self._selector.toggle_card(c),
            on_context_menu=_show_menu,
        )
        self._selector.register_card(card)
        self._load_image_async(video.thumbnail, card.thumb, QSize(204, 116), gen)
        return card

    def _toggle_single_watchlist(
        self,
        video: Any,
        *,
        button: QPushButton | None = None,
        source_widget: QWidget | None = None,
    ) -> bool:
        url = video.page_url if isinstance(video, parse.HanimeDetail) else video.url
        if self.library.in_watchlist(url):
            self.library.remove_from_watchlist(url)
            self._refresh_watchlist_nav()
            if button is not None and _widget_alive(button):
                button.setText('+ 列表')
            self.context.ui.notify('已移出观看列表', 'info')
            return False
        self.library.add_to_watchlist([video])
        self._refresh_watchlist_nav()
        if button is not None and _widget_alive(button):
            button.setText('✓ 已在列表')
        if source_widget is not None:
            self._fly_to_watchlist(self._capture_widget_source(source_widget))
        self.context.ui.notify('已加入观看列表', 'ok')
        return True

    def _build_grid_hint_bar(self, title_text: str, extra_buttons: list[QWidget] | None = None) -> QHBoxLayout:
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        title = QLabel(title_text)
        title.setObjectName('hanimePageTitle')
        hdr.addWidget(title)

        tip = QLabel('单击进入播放；按住鼠标左键拖拽可框选，或点「多选」逐个勾选')
        tip.setObjectName('hanimeMeta')
        hdr.addWidget(tip)
        hdr.addStretch(1)

        sel_toggle = QPushButton('退出多选' if self._selector.selection_mode() else '多选')
        sel_toggle.setObjectName('hanimeBtn')
        sel_toggle.setCheckable(True)
        sel_toggle.setChecked(self._selector.selection_mode())
        sel_toggle.toggled.connect(self._toggle_selection_mode)
        self._sel_mode_btn = sel_toggle
        hdr.addWidget(sel_toggle)

        for b in (extra_buttons or ()):
            hdr.addWidget(b)
        return hdr

    # ------------------------------------------------------------ 首页视图

    def _render_home(self, data: parse.HanimeHome, gen: int) -> None:
        self._refresh_status_badge()
        self._clear_scroll()

        self._scroll_layout.addLayout(self._build_grid_hint_bar('首页'))

        # 1. 头版推荐 Banner
        if data.banner is not None:
            banner = QFrame()
            banner.setObjectName('hanimePanel')
            bl = QHBoxLayout(banner)
            bl.setContentsMargins(16, 16, 16, 16)
            bl.setSpacing(18)

            thumb = QLabel('封面加载中…')
            thumb.setObjectName('hanimeThumb')
            thumb.setAlignment(Qt.AlignCenter)
            thumb.setFixedSize(300, 170)
            bl.addWidget(thumb)
            self._load_image_async(data.banner.thumbnail, thumb, QSize(300, 170), gen)

            info = QVBoxLayout()
            info.setSpacing(8)
            badge = QLabel('头版推荐')
            badge.setObjectName('hanimeMeta')
            info.addWidget(badge)

            title = QLabel(data.banner.title or '精选推荐')
            title.setObjectName('hanimePageTitle')
            title.setWordWrap(True)
            info.addWidget(title)

            if data.banner.author:
                sub = QLabel(data.banner.author)
                sub.setObjectName('hanimeSub')
                sub.setWordWrap(True)
                info.addWidget(sub)

            if data.banner_tags:
                tag_wrap = QWidget()
                tag_lay = FlowLayout(tag_wrap, h_spacing=6, v_spacing=6)
                for tag_name in data.banner_tags[:12]:
                    btn = QPushButton(tag_name)
                    btn.setObjectName('hanimeChip')
                    btn.setCursor(Qt.PointingHandCursor)
                    btn.clicked.connect(
                        lambda _=False, t=tag_name: self.open_search(
                            parse.build_tag_url(t), title=f'标签：{t}', push=True
                        )
                    )
                    tag_lay.addWidget(btn)
                info.addWidget(tag_wrap)

            info.addStretch(1)
            if data.banner.url:
                act = QHBoxLayout()
                open_btn = QPushButton('播放与详情')
                open_btn.setObjectName('hanimePrimaryBtn')
                open_btn.setCursor(Qt.PointingHandCursor)
                open_btn.clicked.connect(
                    lambda _=False, u=data.banner.url, t=data.banner.title: self.open_detail(u, title=t, push=True)
                )
                act.addWidget(open_btn)

                wl_btn = QPushButton('✓ 已在列表' if self.library.in_watchlist(data.banner.url) else '+ 观看列表')
                wl_btn.setObjectName('hanimeBtn')
                wl_btn.setCursor(Qt.PointingHandCursor)
                wl_btn.clicked.connect(
                    lambda _=False, v=data.banner, b=wl_btn, t=thumb: self._toggle_single_watchlist(
                        v, button=b, source_widget=t
                    )
                )
                act.addWidget(wl_btn)
                act.addStretch(1)
                info.addLayout(act)

            bl.addLayout(info, 1)
            self._scroll_layout.addWidget(banner)

        # 2. 类型入口
        if data.genres:
            sec_title = QLabel('类型入口')
            sec_title.setObjectName('hanimeSectionTitle')
            self._scroll_layout.addWidget(sec_title)

            genre_wrap = QWidget()
            genre_lay = FlowLayout(genre_wrap, h_spacing=8, v_spacing=8)
            for g in data.genres:
                btn = QPushButton(g.label)
                btn.setObjectName('hanimeChip')
                btn.setCursor(Qt.PointingHandCursor)
                btn.clicked.connect(
                    lambda _=False, tag=g: self.open_search(tag.url, title=f'类型：{tag.label}', push=True)
                )
                genre_lay.addWidget(btn)
            self._scroll_layout.addWidget(genre_wrap)

        # 3. 分类视频行
        for cat in data.categories:
            if not cat.videos:
                continue
            hdr = QHBoxLayout()
            lbl = QLabel(cat.name or '推荐')
            lbl.setObjectName('hanimeSectionTitle')
            hdr.addWidget(lbl)
            hdr.addStretch(1)
            if cat.url:
                more = QPushButton('查看更多 →')
                more.setObjectName('hanimeBtn')
                more.setCursor(Qt.PointingHandCursor)
                more.clicked.connect(
                    lambda _=False, c=cat: self.open_search(c.url, title=f'分类：{c.name}', push=True)
                )
                hdr.addWidget(more)
            self._scroll_layout.addLayout(hdr)

            grid_wrap = QWidget()
            grid = FlowLayout(grid_wrap, h_spacing=12, v_spacing=12)
            for v in cat.videos:
                card = self._make_card(v, gen)
                wl_btn = QPushButton('✓ 已在列表' if self.library.in_watchlist(v.url) else '+ 列表')
                wl_btn.setObjectName('hanimeMiniBtn')
                wl_btn.clicked.connect(
                    lambda _=False, vid=v, b=wl_btn, t=card.thumb: self._toggle_single_watchlist(
                        vid, button=b, source_widget=t
                    )
                )
                card.footer_layout.addWidget(wl_btn)
                dl_btn = QPushButton('下载')
                dl_btn.setObjectName('hanimeMiniBtn')
                dl_btn.clicked.connect(
                    lambda _=False, u=v.url, t=card.thumb: self._fly_to_download(
                        self._capture_widget_source(t),
                        lambda url=u: self._submit_urls([url], prefer_height=None, auto_download=True),
                    )
                )
                card.footer_layout.addWidget(dl_btn)
                card.footer_layout.addStretch(1)
                grid.addWidget(card)
            self._scroll_layout.addWidget(grid_wrap)

        self._scroll_layout.addStretch(1)
        self._stack.setCurrentWidget(self._scroll)

    # ------------------------------------------------------------ 搜索视图

    def _render_search(self, data: parse.HanimeSearchPage, route: _Route, gen: int) -> None:
        self._refresh_status_badge()
        self._clear_scroll()

        count_lbl = QLabel(f'第 {data.page} 页 · {len(data.videos)} 条结果')
        count_lbl.setObjectName('hanimeMeta')
        self._scroll_layout.addLayout(self._build_grid_hint_bar(route.title or '搜索结果', [count_lbl]))

        if not data.videos:
            empty = QLabel('没有找到匹配的视频，可以换个关键词或标签试试。')
            empty.setObjectName('hanimeSub')
            self._scroll_layout.addWidget(empty)
        else:
            grid_wrap = QWidget()
            grid = FlowLayout(grid_wrap, h_spacing=12, v_spacing=12)
            for v in data.videos:
                card = self._make_card(v, gen)
                wl_btn = QPushButton('✓ 已在列表' if self.library.in_watchlist(v.url) else '+ 列表')
                wl_btn.setObjectName('hanimeMiniBtn')
                wl_btn.clicked.connect(
                    lambda _=False, vid=v, b=wl_btn, t=card.thumb: self._toggle_single_watchlist(
                        vid, button=b, source_widget=t
                    )
                )
                card.footer_layout.addWidget(wl_btn)
                dl_btn = QPushButton('下载')
                dl_btn.setObjectName('hanimeMiniBtn')
                dl_btn.clicked.connect(
                    lambda _=False, u=v.url, t=card.thumb: self._fly_to_download(
                        self._capture_widget_source(t),
                        lambda url=u: self._submit_urls([url], prefer_height=None, auto_download=True),
                    )
                )
                card.footer_layout.addWidget(dl_btn)
                card.footer_layout.addStretch(1)
                grid.addWidget(card)
            self._scroll_layout.addWidget(grid_wrap)

        if data.total_pages > 1 or data.prev_url or data.next_url or data.page > 1:
            self._scroll_layout.addLayout(self._build_pager(data, route))

        self._scroll_layout.addStretch(1)
        self._stack.setCurrentWidget(self._scroll)

    def _build_pager(self, data: parse.HanimeSearchPage, route: _Route) -> QHBoxLayout:
        pager = QHBoxLayout()
        pager.setSpacing(6)
        pager.addStretch(1)

        page_map = dict(data.extra_pages)
        cur = data.page
        total = max(cur, data.total_pages)

        def _go_page(p: int) -> None:
            target = max(1, int(p))
            if target == cur:
                return
            url = page_map.get(target) or parse.build_page_url(route.target, target)
            self.open_search(url, title=route.title, push=True)

        prev_btn = QPushButton('← 上一页')
        prev_btn.setObjectName('hanimeBtn')
        prev_btn.setEnabled(cur > 1)
        prev_btn.clicked.connect(lambda _=False: _go_page(cur - 1))
        pager.addWidget(prev_btn)

        # 生成紧凑页码序列（首页、当前页左右各 2 页、末页，中间用 … 省略）
        nums: set[int] = {1, cur, total}
        for p in range(max(1, cur - 2), min(total, cur + 2) + 1):
            nums.add(p)
        sorted_nums = sorted(p for p in nums if p >= 1)

        last_p = 0
        for p in sorted_nums:
            if last_p and p - last_p > 1:
                dots = QLabel('…')
                dots.setObjectName('hanimeMeta')
                pager.addWidget(dots)
            btn = QPushButton(str(p))
            btn.setObjectName('hanimePrimaryBtn' if p == cur else 'hanimeBtn')
            btn.setMinimumWidth(36)
            btn.setEnabled(p != cur)
            if p != cur:
                btn.setCursor(Qt.PointingHandCursor)
                btn.clicked.connect(lambda _=False, target=p: _go_page(target))
            pager.addWidget(btn)
            last_p = p

        next_btn = QPushButton('下一页 →')
        next_btn.setObjectName('hanimeBtn')
        next_btn.setEnabled(data.has_next or cur < total)
        next_btn.clicked.connect(lambda _=False: _go_page(cur + 1))
        pager.addWidget(next_btn)

        pager.addSpacing(10)
        jump_lbl = QLabel('跳至')
        jump_lbl.setObjectName('hanimeMeta')
        pager.addWidget(jump_lbl)

        jump_input = QLineEdit()
        jump_input.setObjectName('hanimePageJumpInput')
        jump_input.setFixedWidth(58)
        jump_input.setAlignment(Qt.AlignCenter)
        jump_input.setPlaceholderText(str(cur))
        jump_input.setValidator(QIntValidator(1, max(9999, total), jump_input))
        pager.addWidget(jump_input)
        self._page_jump_input = jump_input

        suffix = QLabel(f'/ {total} 页' if total > 1 else '页')
        suffix.setObjectName('hanimeMeta')
        pager.addWidget(suffix)

        def _do_jump() -> None:
            raw = jump_input.text().strip()
            if not raw or not raw.isdigit():
                self.context.ui.notify('请输入有效的页码数字', 'info')
                return
            target = int(raw)
            if target < 1:
                target = 1
            elif total > 1 and target > total and not data.has_next:
                target = total
            _go_page(target)

        jump_input.returnPressed.connect(_do_jump)
        jump_btn = QPushButton('跳转')
        jump_btn.setObjectName('hanimeBtn')
        jump_btn.setCursor(Qt.PointingHandCursor)
        jump_btn.clicked.connect(_do_jump)
        pager.addWidget(jump_btn)
        self._page_jump_btn = jump_btn

        pager.addStretch(1)
        return pager

    # ------------------------------------------------------------ 观看列表视图

    def _render_watchlist(self, gen: int) -> None:
        self._refresh_watchlist_nav()
        self._clear_scroll()
        items = self.library.watchlist()

        play_all_btn = QPushButton('▶ 顺序播放')
        play_all_btn.setObjectName('hanimePrimaryBtn')
        play_all_btn.setEnabled(bool(items))
        play_all_btn.clicked.connect(self._play_watchlist_from_start)

        clear_btn = QPushButton('清空列表')
        clear_btn.setObjectName('hanimeDangerBtn')
        clear_btn.setEnabled(bool(items))
        clear_btn.clicked.connect(self._clear_watchlist)

        self._scroll_layout.addLayout(
            self._build_grid_hint_bar(f'观看列表（{len(items)}）', [play_all_btn, clear_btn])
        )

        if not items:
            empty = QLabel('观看列表还是空的。可在首页、搜索结果或历史记录中拖拽框选视频，点击「批量加入观看列表」。')
            empty.setObjectName('hanimeSub')
            empty.setWordWrap(True)
            self._scroll_layout.addWidget(empty)
        else:
            grid_wrap = QWidget()
            grid = FlowLayout(grid_wrap, h_spacing=12, v_spacing=12)
            total = len(items)
            for idx, item in enumerate(items):
                v = item.to_video()
                card = self._make_card(
                    v,
                    gen,
                    badge_text=f'#{idx + 1}',
                    on_open=lambda vid: self.open_detail(vid.url, title=vid.title, push=True, playlist_mode=True),
                )
                play_b = QPushButton('播放')
                play_b.setObjectName('hanimeMiniBtn')
                play_b.clicked.connect(
                    lambda _=False, it=item: self.open_detail(it.url, title=it.title, push=True, playlist_mode=True)
                )
                card.footer_layout.addWidget(play_b)

                up_b = QPushButton('↑')
                up_b.setObjectName('hanimeMiniBtn')
                up_b.setEnabled(idx > 0)
                up_b.setToolTip('上移')
                up_b.clicked.connect(lambda _=False, u=item.url: self._move_watchlist(u, -1))
                card.footer_layout.addWidget(up_b)

                down_b = QPushButton('↓')
                down_b.setObjectName('hanimeMiniBtn')
                down_b.setEnabled(idx + 1 < total)
                down_b.setToolTip('下移')
                down_b.clicked.connect(lambda _=False, u=item.url: self._move_watchlist(u, 1))
                card.footer_layout.addWidget(down_b)

                rm_b = QPushButton('移出')
                rm_b.setObjectName('hanimeMiniBtn')
                rm_b.clicked.connect(lambda _=False, u=item.url: self._remove_watchlist_one(u))
                card.footer_layout.addWidget(rm_b)
                card.footer_layout.addStretch(1)
                grid.addWidget(card)
            self._scroll_layout.addWidget(grid_wrap)

        self._scroll_layout.addStretch(1)
        self._stack.setCurrentWidget(self._scroll)
        self._on_selection_changed()

    def _play_watchlist_from_start(self) -> None:
        items = self.library.watchlist()
        if not items:
            return
        first = items[0]
        self.open_detail(first.url, title=first.title, push=True, playlist_mode=True, autoplay=True)

    def _move_watchlist(self, url: str, delta: int) -> None:
        if self.library.move_watchlist_item(url, delta):
            self.open_watchlist(push=False)

    def _remove_watchlist_one(self, url: str) -> None:
        self.library.remove_from_watchlist(url)
        self._refresh_watchlist_nav()
        self.open_watchlist(push=False)

    def _clear_watchlist(self) -> None:
        if not self.library.watchlist_count():
            return
        if self.context.ui.confirm('清空观看列表', '确定要清空全部观看列表吗？', ok='清空', danger=True):
            self.library.clear_watchlist()
            self._refresh_watchlist_nav()
            self.open_watchlist(push=False)

    # ------------------------------------------------------------ 历史记录视图

    def _render_history(self, gen: int) -> None:
        self._clear_scroll()
        entries = self.library.history()

        clear_btn = QPushButton('清空历史')
        clear_btn.setObjectName('hanimeDangerBtn')
        clear_btn.setEnabled(bool(entries))
        clear_btn.clicked.connect(self._clear_history)

        self._scroll_layout.addLayout(self._build_grid_hint_bar(f'观看历史（{len(entries)}）', [clear_btn]))

        if not entries:
            empty = QLabel('还没有观看记录。打开任意视频详情页观看后会自动记录播放位置。')
            empty.setObjectName('hanimeSub')
            self._scroll_layout.addWidget(empty)
        else:
            grid_wrap = QWidget()
            grid = FlowLayout(grid_wrap, h_spacing=12, v_spacing=12)
            for entry in entries:
                v = entry.to_video()
                prog = entry.progress_text()
                when = _format_watched_time(entry.watched_at)
                card = self._make_card(
                    v,
                    gen,
                    subtitle_extra=when,
                    badge_text=prog or (entry.quality or ''),
                )
                resume_b = QPushButton('继续播放' if prog and not entry.completed else '播放')
                resume_b.setObjectName('hanimeMiniBtn')
                resume_b.clicked.connect(
                    lambda _=False, e=entry: self.open_detail(e.url, title=e.title, push=True)
                )
                card.footer_layout.addWidget(resume_b)

                wl_b = QPushButton('✓ 已在列表' if self.library.in_watchlist(entry.url) else '+ 列表')
                wl_b.setObjectName('hanimeMiniBtn')
                wl_b.clicked.connect(
                    lambda _=False, e=entry, b=wl_b, t=card.thumb: self._toggle_single_watchlist(
                        e, button=b, source_widget=t
                    )
                )
                card.footer_layout.addWidget(wl_b)

                del_b = QPushButton('删除')
                del_b.setObjectName('hanimeMiniBtn')
                del_b.clicked.connect(lambda _=False, u=entry.url: self._remove_history_one(u))
                card.footer_layout.addWidget(del_b)
                card.footer_layout.addStretch(1)
                grid.addWidget(card)
            self._scroll_layout.addWidget(grid_wrap)

        self._scroll_layout.addStretch(1)
        self._stack.setCurrentWidget(self._scroll)
        self._on_selection_changed()

    def _remove_history_one(self, url: str) -> None:
        self.library.remove_history(url)
        self.open_history(push=False)

    def _clear_history(self) -> None:
        if not self.library.history():
            return
        if self.context.ui.confirm('清空观看历史', '确定要清空全部观看历史与播放进度吗？', ok='清空', danger=True):
            self.library.clear_history()
            self.open_history(push=False)

    # ------------------------------------------------------------ 详情与内置播放视图

    def _render_detail(self, detail: parse.HanimeDetail, route: _Route, gen: int) -> None:
        self._refresh_status_badge()
        self._clear_scroll()
        self._current_detail = detail

        prev_item, next_item, wl_idx, wl_total = self.library.adjacent_in_watchlist(detail.page_url)
        in_playlist_ctx = wl_idx >= 0

        # 观看列表连播状态条
        if in_playlist_ctx:
            pl_bar = QFrame()
            pl_bar.setObjectName('hanimePanel')
            pll = QHBoxLayout(pl_bar)
            pll.setContentsMargins(14, 8, 14, 8)
            pll.setSpacing(10)

            pl_lbl = QLabel(f'观看列表 · 第 {wl_idx + 1} / {wl_total} 个')
            pl_lbl.setObjectName('hanimeCardTitle')
            pll.addWidget(pl_lbl)

            auto_chk = QCheckBox('播完自动播放下一个')
            auto_chk.setChecked(self._auto_advance)
            auto_chk.toggled.connect(self._on_auto_advance_toggled)
            pll.addWidget(auto_chk)
            pll.addStretch(1)

            prev_b = QPushButton('⏮ 上一个')
            prev_b.setObjectName('hanimeBtn')
            prev_b.setEnabled(prev_item is not None)
            prev_b.clicked.connect(self._play_prev_in_watchlist)
            pll.addWidget(prev_b)

            next_b = QPushButton('下一个 ⏭')
            next_b.setObjectName('hanimeBtn')
            next_b.setEnabled(next_item is not None)
            next_b.clicked.connect(self._play_next_in_watchlist)
            pll.addWidget(next_b)

            self._scroll_layout.addWidget(pl_bar)

        # 内置播放器挂载到详情页顶部
        self._player.set_playlist_nav(
            visible=in_playlist_ctx,
            has_prev=prev_item is not None,
            has_next=next_item is not None,
        )
        self._scroll_layout.addWidget(self._player)
        self._player.show()

        # 读取历史进度（未看完且 ≥5 秒则断点续播）
        prev_hist = self.library.get_history(detail.page_url)
        start_sec = 0.0
        if prev_hist is not None and not prev_hist.completed and prev_hist.position >= 5.0:
            start_sec = prev_hist.position

        prefer_q = (prev_hist.quality if prev_hist and prev_hist.quality else '') or self._prefer_quality
        chosen = self._player.load_video(
            detail.sources,
            page_url=detail.page_url,
            user_agent=self.client.user_agent,
            proxy=self.client.proxy,
            prefer_quality=prefer_q,
            start_sec=start_sec,
            autoplay=route.autoplay,
        )
        self.library.record_history(
            detail,
            position=start_sec,
            total_duration=prev_hist.total_duration if prev_hist else 0.0,
            quality=chosen.label if chosen else '',
        )

        # 视频信息与操作面板
        hero = QFrame()
        hero.setObjectName('hanimePanel')
        hl = QHBoxLayout(hero)
        hl.setContentsMargins(18, 16, 18, 16)
        hl.setSpacing(18)

        poster = QLabel('海报加载中…')
        poster.setObjectName('hanimeThumb')
        poster.setAlignment(Qt.AlignCenter)
        poster.setFixedSize(220, 126)
        hl.addWidget(poster, 0, Qt.AlignTop)
        self._load_image_async(
            detail.poster,
            poster,
            QSize(220, 126),
            gen,
            on_loaded=self._player.set_poster_pixmap,
        )

        right = QVBoxLayout()
        right.setSpacing(10)

        title = QLabel(detail.title)
        title.setObjectName('hanimePageTitle')
        title.setWordWrap(True)
        title.setTextInteractionFlags(Qt.TextSelectableByMouse)
        right.addWidget(title)

        meta_parts = [f'ID: {detail.video_id}']
        if detail.author:
            meta_parts.append(f'作者：{detail.author}')
        meta_parts.append(f'{len(detail.sources)} 个清晰度')
        meta = QLabel(' · '.join(meta_parts))
        meta.setObjectName('hanimeMeta')
        right.addWidget(meta)

        quick_row = QHBoxLayout()
        quick_row.setSpacing(8)
        wl_toggle = QPushButton('✓ 已在观看列表' if self.library.in_watchlist(detail.page_url) else '+ 加入观看列表')
        wl_toggle.setObjectName('hanimeBtn')
        wl_toggle.setCursor(Qt.PointingHandCursor)
        wl_toggle.clicked.connect(
            lambda _=False, d=detail, b=wl_toggle, p=poster: self._toggle_detail_watchlist(d, b, source_widget=p)
        )
        quick_row.addWidget(wl_toggle)

        open_orig = QPushButton('在浏览器打开原页面')
        open_orig.setObjectName('hanimeBtn')
        open_orig.setCursor(Qt.PointingHandCursor)
        open_orig.clicked.connect(lambda _=False, u=detail.page_url: self.context.ui.open_external(u))
        quick_row.addWidget(open_orig)
        quick_row.addStretch(1)
        right.addLayout(quick_row)

        # 清晰度操作列表
        src_title = QLabel('清晰度与下载')
        src_title.setObjectName('hanimeSectionTitle')
        right.addWidget(src_title)

        for src in detail.sources:
            row = QHBoxLayout()
            row.setSpacing(8)

            q_lbl = QLabel(src.label)
            q_lbl.setObjectName('hanimeCardTitle')
            q_lbl.setMinimumWidth(64)
            row.addWidget(q_lbl)

            play_btn = QPushButton('内置播放')
            play_btn.setObjectName('hanimeDarkBtn')
            play_btn.setCursor(Qt.PointingHandCursor)
            play_btn.clicked.connect(lambda _=False, s=src: self._player.select_source(s, keep_position=True))
            row.addWidget(play_btn)

            dl_btn = QPushButton(f'下载 {src.label}')
            dl_btn.setObjectName('hanimePrimaryBtn')
            dl_btn.setCursor(Qt.PointingHandCursor)
            dl_btn.clicked.connect(
                lambda _=False, s=src, u=detail.page_url, p=poster: self._download_source(
                    u, s, auto_download=True, source_widget=p
                )
            )
            row.addWidget(dl_btn)

            parse_btn = QPushButton('加入解析')
            parse_btn.setObjectName('hanimeBtn')
            parse_btn.setCursor(Qt.PointingHandCursor)
            parse_btn.clicked.connect(
                lambda _=False, s=src, u=detail.page_url, p=poster: self._download_source(
                    u, s, auto_download=False, source_widget=p
                )
            )
            row.addWidget(parse_btn)

            watch_btn = QPushButton('外部观看')
            watch_btn.setObjectName('hanimeBtn')
            watch_btn.setCursor(Qt.PointingHandCursor)
            watch_btn.clicked.connect(lambda _=False, s=src: self._watch_external(s))
            row.addWidget(watch_btn)

            row.addStretch(1)
            right.addLayout(row)

        hl.addLayout(right, 1)
        self._scroll_layout.addWidget(hero)

        # 标签区域
        if detail.tags:
            tag_title = QLabel(f'标签（{len(detail.tags)}）')
            tag_title.setObjectName('hanimeSectionTitle')
            self._scroll_layout.addWidget(tag_title)

            tag_wrap = QWidget()
            tag_lay = FlowLayout(tag_wrap, h_spacing=8, v_spacing=8)
            for tag in detail.tags:
                btn = QPushButton(tag.label)
                btn.setObjectName('hanimeChip')
                btn.setCursor(Qt.PointingHandCursor)
                btn.clicked.connect(
                    lambda _=False, t=tag: self.open_search(t.url, title=f'标签：{t.label}', push=True)
                )
                tag_lay.addWidget(btn)
            self._scroll_layout.addWidget(tag_wrap)

        self._scroll_layout.addStretch(1)
        self._stack.setCurrentWidget(self._scroll)

    def _toggle_detail_watchlist(
        self, detail: parse.HanimeDetail, btn: QPushButton, *, source_widget: QWidget | None = None
    ) -> None:
        added = self._toggle_single_watchlist(detail, source_widget=source_widget)
        if _widget_alive(btn):
            btn.setText('✓ 已在观看列表' if added else '+ 加入观看列表')

    # ------------------------------------------------------------ 播放器回调与连播

    def _on_auto_advance_toggled(self, checked: bool) -> None:
        self._auto_advance = bool(checked)
        self._save_prefs(auto_advance=self._auto_advance)

    def _on_player_quality_changed(self, source: Any) -> None:
        if source is None:
            return
        self._prefer_quality = source.label
        self._save_prefs(prefer_quality=source.label)
        if self._current_detail is not None:
            pos, dur = self._player.current_position()
            self.library.update_progress(self._current_detail.page_url, pos, dur, quality=source.label)

    def _on_player_progress(self, position: float, duration: float, quality: str) -> None:
        if self._current_detail is None:
            return
        self.library.update_progress(self._current_detail.page_url, position, duration, quality=quality)

    def _save_current_progress(self) -> None:
        if self._current_detail is None:
            return
        pos, dur = self._player.current_position()
        if pos > 0.0:
            src = self._player.current_source()
            self.library.update_progress(
                self._current_detail.page_url, pos, dur, quality=src.label if src else ''
            )

    def _on_player_finished(self) -> None:
        if self._current_detail is None or not self._auto_advance:
            return
        _, next_item, wl_idx, _ = self.library.adjacent_in_watchlist(self._current_detail.page_url)
        if wl_idx >= 0 and next_item is not None:
            self.context.ui.notify(f'即将播放下一项：{next_item.title}', 'info')
            self.open_detail(next_item.url, title=next_item.title, push=True, playlist_mode=True, autoplay=True)

    def _play_prev_in_watchlist(self) -> None:
        if self._current_detail is None:
            return
        prev_item, _, _, _ = self.library.adjacent_in_watchlist(self._current_detail.page_url)
        if prev_item is not None:
            self.open_detail(prev_item.url, title=prev_item.title, push=True, playlist_mode=True)

    def _play_next_in_watchlist(self) -> None:
        if self._current_detail is None:
            return
        _, next_item, _, _ = self.library.adjacent_in_watchlist(self._current_detail.page_url)
        if next_item is not None:
            self.open_detail(next_item.url, title=next_item.title, push=True, playlist_mode=True)

    # ------------------------------------------------------------ 外部打开 / 下载

    def _open_external_url(self, url: str) -> None:
        self.context.ui.open_external(url)
        self.context.ui.notify('已用系统默认程序打开视频流', 'info')

    def _watch_external(self, source: parse.HanimeSource) -> None:
        self.context.ui.open_external(source.url)
        self.context.ui.notify(f'已用系统默认程序打开 {source.label}', 'info')

    def _download_source(
        self,
        page_url: str,
        source: parse.HanimeSource,
        *,
        auto_download: bool,
        source_widget: QWidget | None = None,
    ) -> None:
        height = source.height if source.height > 0 else None
        sources = self._capture_widget_source(source_widget) if source_widget is not None else []
        self._fly_to_download(
            sources,
            lambda: self.context.tasks.add_url(page_url, prefer_height=height, auto_download=auto_download),
        )
