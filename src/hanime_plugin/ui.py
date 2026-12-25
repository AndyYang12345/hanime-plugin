"""Hanime 插件界面（PySide6）：首页、搜索、详情（含内置播放器）、观看列表、历史记录与框选批量操作。

严格遵循宿主主题令牌（context.ui.theme），全部网络与图片请求放后台线程，
结果通过 context.ui.run_on_ui 回到界面线程，并用代次（generation）丢弃切屏后的过期结果。
"""
from __future__ import annotations

import datetime
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QPoint, QPointF, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QFont, QIntValidator, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLayout,
    QLineEdit,
    QMenu,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from . import anim, parse
from .client import HanimeClient, HanimeClientError, VerificationRequiredError
from .download_paths import effective_private, per_favorite_subfolder, resolve_subfolder
from .library import (
    DEFAULT_COLLECTION_ID,
    Collection,
    HistoryEntry,
    PlaybackQueue,
    WatchItem,
    WatchLibrary,
    format_time,
)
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
    kind: str       # 'home' | 'search' | 'detail' | 'watchlist' | 'collections' | 'history' | 'manage'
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
        self._queue = PlaybackQueue()
        self._active_collection_id = DEFAULT_COLLECTION_ID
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
        self._separate_dl_dir = bool(prefs.get('separate_download_dir', True))
        self._dl_subfolder = str(prefs.get('download_subfolder') or 'hanime').strip() or 'hanime'
        self._private_save = bool(prefs.get('private_save', False))
        self._collection_subfolder = per_favorite_subfolder(prefs)
        self._col_local_only = False
        self._active_dl_group = ''
        self._dl_poll_timer = QTimer(self)
        self._dl_poll_timer.setInterval(2000)
        self._dl_poll_timer.timeout.connect(self._poll_downloads_if_active)

        self._build_ui()
        self._apply_theme()
        self.context.ui.on_theme_changed(self._on_theme_changed)
        self._refresh_nav_counts()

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
        self._dl_poll_timer.stop()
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

        self.downloads_btn = QPushButton('本地下载')
        self.downloads_btn.setObjectName('hanimeBtn')
        self.downloads_btn.clicked.connect(lambda: self.open_downloads(push=True))
        tl.addWidget(self.downloads_btn)

        self.watchlist_btn = QPushButton('观看列表')
        self.watchlist_btn.setObjectName('hanimeBtn')
        self.watchlist_btn.clicked.connect(lambda: self.open_watchlist(push=True))
        tl.addWidget(self.watchlist_btn)

        self.collections_btn = QPushButton('收藏夹')
        self.collections_btn.setObjectName('hanimeBtn')
        self.collections_btn.clicked.connect(lambda: self.open_collections(push=True))
        tl.addWidget(self.collections_btn)

        self.history_btn = QPushButton('历史记录')
        self.history_btn.setObjectName('hanimeBtn')
        self.history_btn.clicked.connect(lambda: self.open_history(push=True))
        tl.addWidget(self.history_btn)

        self.manage_btn = QPushButton('管理')
        self.manage_btn.setObjectName('hanimeBtn')
        self.manage_btn.clicked.connect(lambda: self.open_manage(push=True))
        tl.addWidget(self.manage_btn)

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

        self.batch_fav_btn = QPushButton('批量收藏…')
        self.batch_fav_btn.setObjectName('hanimeBtn')
        self.batch_fav_btn.clicked.connect(self._batch_add_to_collection)
        bl.addWidget(self.batch_fav_btn)

        self.batch_move_col_btn = QPushButton('移动到收藏夹…')
        self.batch_move_col_btn.setObjectName('hanimeBtn')
        self.batch_move_col_btn.clicked.connect(self._batch_move_collection)
        self.batch_move_col_btn.hide()
        bl.addWidget(self.batch_move_col_btn)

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
        self._refresh_nav_counts()

    def _refresh_nav_counts(self) -> None:
        wn = self.library.watchlist_count()
        self.watchlist_btn.setText(f'观看列表 ({wn})' if wn else '观看列表')
        fn = self.library.total_favorites_count()
        self.collections_btn.setText(f'收藏夹 ({fn})' if fn else '收藏夹')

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
        visible = show and self._current_route.kind in ('home', 'search', 'watchlist', 'collections', 'history')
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
        self.batch_fav_btn.setEnabled(has_sel)
        self.batch_move_col_btn.setEnabled(has_sel)
        self.batch_remove_btn.setEnabled(has_sel)

        is_wl = self._current_route.kind == 'watchlist'
        is_col = self._current_route.kind == 'collections'
        is_hist = self._current_route.kind == 'history'
        self.batch_watchlist_btn.setVisible(not is_wl)
        self.batch_fav_btn.setVisible(not is_col)
        self.batch_move_col_btn.setVisible(is_col and len(self.library.collections()) > 1)
        self.batch_remove_btn.setVisible(is_wl or is_col or is_hist)
        if is_wl:
            self.batch_remove_btn.setText('批量移出列表')
        elif is_col:
            self.batch_remove_btn.setText('批量移出收藏夹')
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

    def _resolve_download_subfolder(self, collection: Collection | None = None) -> str | None:
        prefs = {
            'separate_download_dir': self._separate_dl_dir,
            'download_subfolder': self._dl_subfolder,
            'private_save': self._private_save,
            'per_favorite_subfolder': self._collection_subfolder,
        }
        return resolve_subfolder(prefs, collection) or None

    def _submit_urls(
        self,
        urls: list[str],
        *,
        prefer_height: int | None,
        auto_download: bool,
        collection: Collection | None = None,
    ) -> int:
        sub = self._resolve_download_subfolder(collection)
        prefs = {
            'separate_download_dir': self._separate_dl_dir,
            'download_subfolder': self._dl_subfolder,
            'private_save': self._private_save,
            'per_favorite_subfolder': self._collection_subfolder,
        }
        if effective_private(prefs, collection) and callable(getattr(self.context.tasks, 'ensure_nomedia', None)):
            try:
                self.context.tasks.ensure_nomedia(sub or '', True)
            except Exception:  # noqa: BLE001
                pass
        if hasattr(self.context.tasks, 'add_urls'):
            try:
                return int(
                    self.context.tasks.add_urls(
                        urls, prefer_height=prefer_height, auto_download=auto_download, subfolder=sub
                    ) or 0
                )
            except TypeError:
                return int(
                    self.context.tasks.add_urls(urls, prefer_height=prefer_height, auto_download=auto_download) or 0
                )
        for u in urls:
            try:
                self.context.tasks.add_url(u, prefer_height=prefer_height, auto_download=auto_download, subfolder=sub)
            except TypeError:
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

    def _collections_target_pos(self) -> QPointF:
        tl = self.collections_btn.mapTo(self, QPoint(0, 0))
        return QPointF(tl.x() + self.collections_btn.width() * 0.5, tl.y() + self.collections_btn.height() * 0.5)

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

    def _fly_to_collections(self, sources: list[tuple[QRect, QPixmap | None]]) -> None:
        accent = self._tok('accent', '#c6613f')
        anim.launch_fly_animation(
            self,
            sources,
            self._collections_target_pos(),
            accent=accent,
            on_arrive=lambda: anim.pulse_widget(self.collections_btn),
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
        self.library.remember_many(videos)
        sources = self._capture_cards_sources(cards)
        height = self._batch_quality.currentData()
        urls = [v.url for v in videos if v.url]
        self._exit_batch_selection()

        col = None
        if self._current_route.kind == 'collections':
            col = self.library.get_collection(self._active_collection_id)

        def _commit() -> None:
            added = self._submit_urls(
                urls, prefer_height=height, auto_download=auto_download, collection=col
            )
            action = '加入下载队列' if auto_download else '加入解析列表'
            if added > 0:
                self.context.ui.notify(f'已将 {added} 个视频{action}', 'ok')

        self._fly_to_download(sources, _commit)

    def _batch_add_to_watchlist(self) -> None:
        cards = self._selector.selected_cards()
        videos = [c.video for c in cards]
        if not videos:
            return
        self.library.remember_many(videos)
        sources = self._capture_cards_sources(cards)
        added, skipped = self.library.add_to_watchlist(videos)
        self._refresh_nav_counts()
        self._exit_batch_selection()
        if added > 0:
            self._fly_to_watchlist(sources)
        if added and skipped:
            self.context.ui.notify(f'已添加 {added} 个视频到观看列表（跳过 {skipped} 个已存在）', 'ok')
        elif added:
            self.context.ui.notify(f'已添加 {added} 个视频到观看列表', 'ok')
        else:
            self.context.ui.notify('选中的视频都已在观看列表中', 'info')

    def _add_videos_to_collection(
        self,
        col_id: str,
        videos: list[Any],
        sources: list[tuple[QRect, QPixmap | None]],
    ) -> None:
        col = self.library.get_collection(col_id)
        if col is None:
            return
        added, skipped = self.library.add_to_collection(col_id, videos)
        self._refresh_nav_counts()
        if added > 0:
            self._fly_to_collections(sources)
        if added and skipped:
            self.context.ui.notify(f'已收藏 {added} 个视频到「{col.name}」（跳过 {skipped} 个已存在）', 'ok')
        elif added:
            self.context.ui.notify(f'已收藏 {added} 个视频到「{col.name}」', 'ok')
        else:
            self.context.ui.notify(f'选中的视频都已在「{col.name}」中', 'info')

    def _prompt_new_collection(self) -> Collection | None:
        name, ok = QInputDialog.getText(self, '新建收藏夹', '请输入新收藏夹名称：')
        if not ok or not name.strip():
            return None
        try:
            col = self.library.create_collection(name.strip())
            self._refresh_nav_counts()
            return col
        except ValueError as e:
            self.context.ui.notify(str(e), 'error')
            return None

    def _batch_add_to_collection(self) -> None:
        cards = self._selector.selected_cards()
        videos = [c.video for c in cards]
        if not videos:
            return
        self.library.remember_many(videos)
        sources = self._capture_cards_sources(cards)
        cols = self.library.collections()
        if len(cols) == 1:
            self._exit_batch_selection()
            self._add_videos_to_collection(cols[0].id, videos, sources)
            return

        menu = QMenu(self)
        for col in cols:
            menu.addAction(
                f'{col.name} ({len(col.items)})',
                lambda cid=col.id: (self._exit_batch_selection(), self._add_videos_to_collection(cid, videos, sources)),
            )
        menu.addSeparator()

        def _create_and_add() -> None:
            new_col = self._prompt_new_collection()
            if new_col is not None:
                self._exit_batch_selection()
                self._add_videos_to_collection(new_col.id, videos, sources)

        menu.addAction('+ 新建收藏夹并收藏…', _create_and_add)
        menu.exec(self.batch_fav_btn.mapToGlobal(QPoint(0, 0)))

    def _batch_move_collection(self) -> None:
        if self._current_route.kind != 'collections':
            return
        videos = self._selector.selected_videos()
        if not videos:
            return
        urls = [v.url for v in videos if v.url]
        others = [c for c in self.library.collections() if c.id != self._active_collection_id]
        if not others:
            return
        menu = QMenu(self)
        for col in others:
            def _move(dst_id: str = col.id, dst_name: str = col.name) -> None:
                moved = self.library.move_items_between_collections(self._active_collection_id, dst_id, urls)
                self._refresh_nav_counts()
                self._exit_batch_selection()
                if moved:
                    self.context.ui.notify(f'已将 {moved} 个视频移动到「{dst_name}」', 'ok')
                self.open_collections(self._active_collection_id, push=False)
            menu.addAction(f'移动到「{col.name}」({len(col.items)})', _move)
        menu.exec(self.batch_move_col_btn.mapToGlobal(QPoint(0, 0)))

    def _batch_remove_selected(self) -> None:
        videos = self._selector.selected_videos()
        if not videos:
            return
        urls = [v.url for v in videos if v.url]
        if self._current_route.kind == 'watchlist':
            removed = self.library.remove_many_from_watchlist(urls)
            self._refresh_nav_counts()
            self._exit_batch_selection()
            self.context.ui.notify(f'已从观看列表移出 {removed} 个视频', 'info')
            self.open_watchlist(push=False)
        elif self._current_route.kind == 'collections':
            removed = self.library.remove_from_collection(self._active_collection_id, urls)
            self._refresh_nav_counts()
            self._exit_batch_selection()
            self.context.ui.notify(f'已从收藏夹移出 {removed} 个视频', 'info')
            self.open_collections(self._active_collection_id, push=False)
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

    def open_downloads(self, *, push: bool = True) -> None:
        if not self._adult_ok:
            return
        self._open_route(_Route('downloads', '', '本地下载'), push=push, use_cache=True)

    def open_watchlist(self, *, push: bool = True) -> None:
        if not self._adult_ok:
            return
        self._open_route(_Route('watchlist', '', '观看列表'), push=push, use_cache=True)

    def open_collections(self, col_id: str | None = None, *, push: bool = True) -> None:
        if not self._adult_ok:
            return
        target = col_id or self._active_collection_id or DEFAULT_COLLECTION_ID
        if self.library.get_collection(target) is None:
            target = DEFAULT_COLLECTION_ID
        self._active_collection_id = target
        self._open_route(_Route('collections', target, '收藏夹'), push=push, use_cache=True)

    def open_history(self, *, push: bool = True) -> None:
        if not self._adult_ok:
            return
        self._open_route(_Route('history', '', '历史记录'), push=push, use_cache=True)

    def open_manage(self, *, push: bool = True) -> None:
        if not self._adult_ok:
            return
        self._open_route(_Route('manage', '', '管理与存储'), push=push, use_cache=True)

    def _open_route(self, route: _Route, *, push: bool, use_cache: bool) -> None:
        self._push_route(route, push=push)
        self._selector.set_selection_mode(False)
        self._dl_poll_timer.stop()
        gen = self._next_gen()

        if route.kind == 'downloads':
            self._render_downloads(gen)
            return
        if route.kind == 'watchlist':
            self._render_watchlist(gen)
            return
        if route.kind == 'collections':
            self._active_collection_id = route.target or self._active_collection_id or DEFAULT_COLLECTION_ID
            self._render_collections(gen)
            return
        if route.kind == 'history':
            self._render_history(gen)
            return
        if route.kind == 'manage':
            self._render_manage()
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
                if route.kind == 'detail':
                    offline = self._offline_detail_for(route.target)
                    if offline is not None:
                        self._ui_call(gen, lambda d=offline, r=route: self._render_detail(d, r, gen))
                        return
                self._ui_call(gen, lambda msg=str(e): self._show_verify_view(msg))
                return
            except (HanimeClientError, parse.ParseError) as e:
                if route.kind == 'detail':
                    offline = self._offline_detail_for(route.target)
                    if offline is not None:
                        self._ui_call(gen, lambda d=offline, r=route: self._render_detail(d, r, gen))
                        return
                self._ui_call(gen, lambda msg=str(e): self._show_error_view(msg))
                return
            except Exception as e:  # noqa: BLE001
                if route.kind == 'detail':
                    offline = self._offline_detail_for(route.target)
                    if offline is not None:
                        self._ui_call(gen, lambda d=offline, r=route: self._render_detail(d, r, gen))
                        return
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
            fav_sub = menu.addMenu('收藏到收藏夹')
            containing = {c.id for c in self.library.collections_containing(card.video.url)}
            for col in self.library.collections():
                mark = '✓ ' if col.id in containing else ''
                fav_sub.addAction(
                    f'{mark}{col.name} ({len(col.items)})',
                    lambda cid=col.id, in_c=(col.id in containing), c_ref=card: self._toggle_video_in_collection(
                        cid, c_ref.video, currently_in=in_c, source_widget=c_ref.thumb
                    ),
                )
            fav_sub.addSeparator()
            fav_sub.addAction(
                '+ 新建收藏夹并收藏…',
                lambda c_ref=card: self._create_collection_and_add([c_ref.video], self._capture_widget_source(c_ref.thumb)),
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

    def _toggle_video_in_collection(
        self,
        col_id: str,
        video: Any,
        *,
        currently_in: bool,
        source_widget: QWidget | None = None,
    ) -> bool:
        url = video.page_url if isinstance(video, parse.HanimeDetail) else video.url
        col = self.library.get_collection(col_id)
        cname = col.name if col is not None else '收藏夹'
        if currently_in:
            self.library.remove_from_collection(col_id, [url])
            self._refresh_nav_counts()
            self.context.ui.notify(f'已从「{cname}」移出', 'info')
            return False
        self._add_videos_to_collection(col_id, [video], self._capture_widget_source(source_widget))
        return True

    def _create_collection_and_add(
        self,
        videos: list[Any],
        sources: list[tuple[QRect, QPixmap | None]],
    ) -> Collection | None:
        new_col = self._prompt_new_collection()
        if new_col is not None:
            self._add_videos_to_collection(new_col.id, videos, sources)
        return new_col

    # ------------------------------------------------------------ 观看列表视图

    # ------------------------------------------------------------ 本地下载库与队列（驻内小应用）

    def _host_downloads(self) -> list[dict[str, Any]]:
        fn = getattr(self.context.tasks, 'list_downloads', None)
        if not callable(fn):
            return []
        try:
            rows = fn(platform='Hanime', limit=400)
            return list(rows) if isinstance(rows, list) else []
        except Exception:  # noqa: BLE001
            return []

    def _host_downloads_index(self) -> dict[str, dict[str, Any]]:
        idx: dict[str, dict[str, Any]] = {}
        for r in self._host_downloads():
            if not r.get('exists') or not r.get('filepath'):
                continue
            url = str(r.get('url') or '')
            vid = parse.extract_video_id(url)
            key = vid or url
            if key and key not in idx:
                idx[key] = r
        return idx

    def _local_download_for(self, url_or_id: str) -> dict[str, Any] | None:
        idx = self._host_downloads_index()
        vid = parse.extract_video_id(url_or_id) if '://' in url_or_id else url_or_id.strip()
        return idx.get(vid) or idx.get(url_or_id)

    def _offline_detail_for(self, url_or_id: str) -> parse.HanimeDetail | None:
        rec = self._local_download_for(url_or_id)
        if rec is None or not rec.get('filepath'):
            return None
        url = str(rec.get('url') or url_or_id)
        vid = parse.extract_video_id(url) or str(rec.get('id') or '')
        meta = self.library.get_cached_meta(vid or url)
        q = str(rec.get('quality') or '')
        return parse.HanimeDetail(
            video_id=vid,
            title=str(rec.get('title') or '') or meta.get('title') or vid,
            page_url=url or parse.build_watch_url(vid),
            poster=meta.get('thumbnail', ''),
            author=meta.get('author', ''),
            duration=meta.get('duration', ''),
            sources=(parse.HanimeSource(label=f'本地离线 ({q})' if q else '本地离线', url=str(rec['filepath']), height=9999),),
        )

    def _poll_downloads_if_active(self) -> None:
        if self._closed or not self._history or self._history[self._hist_idx].kind != 'downloads':
            self._dl_poll_timer.stop()
            return
        if self._selector.selection_mode():
            return
        self._render_downloads(self._gen)

    def _start_downloads_queue(self, records: list[dict[str, Any]], *, start_index: int = 0,
                               shuffle: bool = False, autoplay: bool = True) -> None:
        watch_items: list[WatchItem] = []
        for r in records:
            if not r.get('exists') or not r.get('filepath'):
                continue
            url = str(r.get('url') or '')
            vid = parse.extract_video_id(url) or f'dl-{r.get("id") or 0}'
            meta = self.library.get_cached_meta(vid or url)
            watch_items.append(
                WatchItem(
                    video_id=vid,
                    title=str(r.get('title') or '') or meta.get('title') or vid,
                    url=url or parse.build_watch_url(vid),
                    thumbnail=meta.get('thumbnail', ''),
                    author=meta.get('author', ''),
                    duration=meta.get('duration', ''),
                )
            )
        if not watch_items:
            self.context.ui.notify('没有可播放的本地已下载视频', 'info')
            return
        first = self._queue.start(
            watch_items,
            kind='downloads',
            source_id='downloads',
            label='本地下载',
            start_index=min(start_index, len(watch_items) - 1),
            shuffle=shuffle,
        )
        if first is not None:
            self.open_detail(first.url, title=first.title, push=True, playlist_mode=True, autoplay=autoplay)

    def _render_downloads(self, gen: int) -> None:
        self._refresh_status_badge()
        self._clear_scroll()
        list_tasks_fn = getattr(self.context.tasks, 'list_tasks', None)
        tasks = list_tasks_fn(platform='Hanime') if callable(list_tasks_fn) else []
        root_sub = self._resolve_download_subfolder() or ''
        groups_fn = getattr(self.context.tasks, 'local_groups', None)
        groups = groups_fn(root_sub) if callable(groups_fn) else []
        known_groups = {str(g.get('name') or '') for g in groups if isinstance(g, dict) and g.get('name')}
        if self._active_dl_group and self._active_dl_group != '__root__' and self._active_dl_group not in known_groups:
            self._active_dl_group = ''

        all_records = self._host_downloads()
        missing_count = sum(1 for r in all_records if not (r.get('exists') and r.get('filepath')))

        def _rec_group(rec: dict[str, Any]) -> str:
            fp = str(rec.get('filepath') or '')
            if not (rec.get('exists') and fp):
                return ''
            parent = os.path.basename(os.path.dirname(fp))
            return parent if parent in known_groups else ''

        if self._active_dl_group == '__root__':
            records = [r for r in all_records if _rec_group(r) == '']
        elif self._active_dl_group:
            records = [r for r in all_records if _rec_group(r) == self._active_dl_group]
        else:
            records = all_records
        playable = [r for r in records if r.get('exists') and r.get('filepath')]

        active_tasks = [
            t for t in tasks
            if str(t.get('status') or '') in ('queued', 'running', 'merging', 'converting', 'saving', 'finishing', '排队中', '下载中', '合并中')
        ]
        if active_tasks and not self._dl_poll_timer.isActive():
            self._dl_poll_timer.start()
        elif not active_tasks:
            self._dl_poll_timer.stop()

        play_seq = QPushButton('▶ 顺序播本地')
        play_seq.setObjectName('hanimePrimaryBtn')
        play_seq.setEnabled(bool(playable))
        play_seq.clicked.connect(lambda: self._start_downloads_queue(playable, start_index=0, shuffle=False, autoplay=True))

        play_shuf = QPushButton('🔀 随机播本地')
        play_shuf.setObjectName('hanimeDarkBtn')
        play_shuf.setEnabled(bool(playable))
        play_shuf.clicked.connect(lambda: self._start_downloads_queue(playable, start_index=0, shuffle=True, autoplay=True))

        scan_btn = QPushButton('扫描本地')
        scan_btn.setObjectName('hanimeBtn')
        scan_btn.clicked.connect(self._scan_local_downloads)

        add_scan_btn = QPushButton('+ 扫描目录')
        add_scan_btn.setObjectName('hanimeBtn')
        add_scan_btn.clicked.connect(self._add_scan_dir_desktop)

        purge_btn = QPushButton(f'清理失效 ({missing_count})' if missing_count else '清理失效')
        purge_btn.setObjectName('hanimeDangerBtn' if missing_count else 'hanimeBtn')
        purge_btn.clicked.connect(self._purge_missing_downloads)

        open_dir = QPushButton('打开下载目录')
        open_dir.setObjectName('hanimeBtn')
        open_dir.clicked.connect(self._open_hanime_download_dir)

        self._scroll_layout.addLayout(
            self._build_grid_hint_bar(
                f'本地下载（进行中 {len(active_tasks)} · 本地可用 {len(playable)} · 失效 {missing_count}）',
                [play_seq, play_shuf, scan_btn, add_scan_btn, purge_btn, open_dir],
            )
        )

        # 本地分组文件夹管理栏
        grp_panel = QFrame()
        grp_panel.setObjectName('hanimePanel')
        gl = QHBoxLayout(grp_panel)
        gl.setContentsMargins(14, 8, 14, 8)
        gl.setSpacing(6)
        pills_wrap = QWidget()
        pills_lay = FlowLayout(pills_wrap, h_spacing=6, v_spacing=6)

        def _set_grp(g: str) -> None:
            self._active_dl_group = g
            self._render_downloads(self._gen)

        for key, lbl in [('', f'全部 ({len(all_records)})'), ('__root__', '未分组')] + [
            (str(g['name']), f'{g["name"]} ({g.get("count", 0)})') for g in groups
        ]:
            b = QPushButton(lbl)
            b.setObjectName('hanimePrimaryBtn' if self._active_dl_group == key else 'hanimeChip')
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: _set_grp(k))
            pills_lay.addWidget(b)

        new_grp_btn = QPushButton('+ 新建分组')
        new_grp_btn.setObjectName('hanimeBtn')
        new_grp_btn.clicked.connect(lambda: self._create_local_group(root_sub))
        pills_lay.addWidget(new_grp_btn)

        if self._active_dl_group and self._active_dl_group != '__root__':
            ren_btn = QPushButton('重命名分组')
            ren_btn.setObjectName('hanimeBtn')
            ren_btn.clicked.connect(lambda: self._rename_local_group(root_sub, self._active_dl_group))
            pills_lay.addWidget(ren_btn)

            del_grp_btn = QPushButton('删除分组')
            del_grp_btn.setObjectName('hanimeDangerBtn')
            del_grp_btn.clicked.connect(lambda: self._delete_local_group(root_sub, self._active_dl_group))
            pills_lay.addWidget(del_grp_btn)

        gl.addWidget(pills_wrap, 1)
        self._scroll_layout.addWidget(grp_panel)

        # 进行中的下载任务面板（已完成的任务直接归入下方本地已下载，不再留在队列挤占空间）
        visible_tasks = [t for t in tasks if str(t.get('status') or '') not in ('done', '已完成')]
        if visible_tasks:
            q_panel = QFrame()
            q_panel.setObjectName('hanimePanel')
            ql = QVBoxLayout(q_panel)
            ql.setContentsMargins(16, 12, 16, 12)
            ql.setSpacing(8)
            qt = QLabel(f'下载队列（{len(visible_tasks)}）')
            qt.setObjectName('hanimeSectionTitle')
            ql.addWidget(qt)
            for t in visible_tasks:
                row = QHBoxLayout()
                row.setSpacing(10)
                info_col = QVBoxLayout()
                info_col.setSpacing(3)
                tl = QLabel(str(t.get('title') or t.get('url') or '任务'))
                tl.setObjectName('hanimeCardTitle')
                info_col.addWidget(tl)
                st = str(t.get('status') or '')
                pct = int(float(t.get('progress') or 0.0) * 100)
                spd = int(t.get('speed') or 0)
                spd_txt = f' · {spd / 1048576:.1f} MB/s' if spd > 0 else ''
                err = str(t.get('error') or '')
                sub = QLabel(f'{t.get("quality") or ""} · {st} {pct}%{spd_txt}' + (f' · {err}' if err else ''))
                sub.setObjectName('hanimeMeta')
                info_col.addWidget(sub)
                bar = QProgressBar()
                bar.setRange(0, 100)
                bar.setValue(max(0, min(100, pct)))
                bar.setTextVisible(False)
                bar.setFixedHeight(5)
                info_col.addWidget(bar)
                row.addLayout(info_col, 1)

                tid = str(t.get('id') or '')
                if st in ('downloading', 'running', 'queued', '下载中', '排队中'):
                    pb = QPushButton('暂停')
                    pb.setObjectName('hanimeBtn')
                    pb.clicked.connect(lambda _=False, i=tid: self._do_task_action(i, 'pause'))
                    row.addWidget(pb)
                elif st in ('paused', 'failed', 'canceled', 'cancelled', '已暂停', '失败', '已取消'):
                    rb = QPushButton('继续/重试')
                    rb.setObjectName('hanimePrimaryBtn')
                    rb.clicked.connect(lambda _=False, i=tid: self._do_task_action(i, 'resume'))
                    row.addWidget(rb)
                cb = QPushButton('取消')
                cb.setObjectName('hanimeDangerBtn')
                cb.clicked.connect(lambda _=False, i=tid: self._do_task_action(i, 'cancel'))
                row.addWidget(cb)
                ql.addLayout(row)
            self._scroll_layout.addWidget(q_panel)

        if not records:
            empty = QLabel('暂无本地已下载记录。批量下载后视频会直接出现在这里，支持离线本地播放、外部播放与归入收藏夹。')
            empty.setObjectName('hanimeSub')
            empty.setWordWrap(True)
            self._scroll_layout.addWidget(empty)
        else:
            grid_wrap = QWidget()
            grid = FlowLayout(grid_wrap, h_spacing=12, v_spacing=12)
            for idx, rec in enumerate(records):
                url = str(rec.get('url') or '')
                vid = parse.extract_video_id(url) or f'dl-{rec.get("id") or idx}'
                meta = self.library.get_cached_meta(vid or url)
                fp = str(rec.get('filepath') or '')
                exists = bool(rec.get('exists') and fp)
                q = str(rec.get('quality') or '')
                sz = int(rec.get('size') or 0)
                sz_txt = f'{sz / 1048576:.1f} MB' if sz > 0 else ''
                v = parse.HanimeVideo(
                    title=str(rec.get('title') or '') or meta.get('title') or vid,
                    url=url or parse.build_watch_url(vid),
                    thumbnail=meta.get('thumbnail', ''),
                    duration=meta.get('duration', ''),
                    author=' · '.join(p for p in (q, sz_txt, '本地可用' if exists else '文件已移走') if p),
                    video_id=vid,
                )
                rid = int(rec.get('id') or 0)
                card = self._make_card(
                    v,
                    gen,
                    badge_text='本地' if exists else '缺失',
                    on_open=(
                        (lambda _vid, recs=playable, r=rec: self._start_downloads_queue(
                            recs, start_index=recs.index(r) if r in recs else 0, shuffle=False, autoplay=False
                        ))
                        if exists else None
                    ),
                    extra_menu_actions=[
                        ('移至本地分组…', lambda i=rid, rs=root_sub, gs=groups: self._move_download_to_group(i, rs, gs)),
                        ('在外部播放器打开', lambda p=fp: self._open_local_file(p, reveal=False)),
                        ('打开文件所在位置', lambda p=fp: self._open_local_file(p, reveal=True)),
                        ('仅删除下载记录', lambda i=rid: self._delete_download_record(i, delete_file=False)),
                        ('删除记录与本地文件', lambda i=rid: self._delete_download_record(i, delete_file=True)),
                    ],
                )
                grid.addWidget(card)
            self._scroll_layout.addWidget(grid_wrap)

        self._scroll_layout.addStretch(1)
        self._stack.setCurrentWidget(self._scroll)

    def _do_task_action(self, task_id: str, action: str) -> None:
        fn = getattr(self.context.tasks, 'task_action', None)
        if callable(fn):
            fn(task_id, action)
        self._render_downloads(self._gen)

    def _open_local_file(self, path: str, *, reveal: bool) -> None:
        fn = getattr(self.context.tasks, 'open_local', None)
        if not path or not callable(fn) or not fn(path, reveal=reveal):
            self.context.ui.notify('本地文件不存在或无法打开', 'error')

    def _delete_download_record(self, record_id: int, *, delete_file: bool) -> None:
        if delete_file and not self.context.ui.confirm(
            '删除本地文件',
            '确定同时删除下载记录和磁盘上的本地视频文件？删除后不可恢复。',
            ok='删除文件',
            danger=True,
        ):
            return
        fn = getattr(self.context.tasks, 'delete_download', None)
        if callable(fn) and fn(record_id, delete_file=delete_file):
            self.context.ui.notify('已删除本地文件与记录' if delete_file else '已移除下载记录', 'ok')
            self._render_downloads(self._gen)
        else:
            self.context.ui.notify('删除失败', 'error')

    def _add_scan_dir_desktop(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, '选择要扫描的本地视频目录')
        if not chosen or not os.path.isdir(chosen):
            return
        prefs = self._load_prefs()
        extras = [str(x) for x in (prefs.get('extra_scan_dirs') or ()) if isinstance(x, str) and x.strip()]
        if chosen not in extras:
            extras.append(chosen)
            prefs['extra_scan_dirs'] = extras
            self._save_prefs(prefs)
        self._scan_local_downloads()

    def _scan_local_downloads(self) -> None:
        fn = getattr(self.context.tasks, 'scan_local_downloads', None)
        if not callable(fn):
            self.context.ui.notify('当前宿主不支持扫描本地视频', 'error')
            return
        prefs = self._load_prefs()
        base = str(prefs.get('download_subfolder') or DEFAULT_SUBFOLDER).lstrip('.') or DEFAULT_SUBFOLDER
        cands = [base, f'.{base}', f'_.{base}']
        for c in self.library.collections():
            sub_raw = clean_subfolder(c.subfolder).lstrip('.') if c.subfolder else ''
            if sub_raw:
                for x in (sub_raw, f'.{sub_raw}', f'_.{sub_raw}'):
                    if x not in cands:
                        cands.append(x)
        for extra_dir in (prefs.get('extra_scan_dirs') or ()):
            s_dir = str(extra_dir or '').strip()
            if s_dir and s_dir not in cands:
                cands.append(s_dir)
        res = fn(cands, platform='Hanime')
        self.context.ui.notify(str((res or {}).get('message') or '扫描完成'), 'ok' if (res or {}).get('ok') else 'error')
        self._render_downloads(self._gen)

    def _purge_missing_downloads(self) -> None:
        fn = getattr(self.context.tasks, 'purge_missing_downloads', None)
        if not callable(fn):
            self.context.ui.notify('当前宿主不支持清理失效记录', 'error')
            return
        n = int(fn(platform='Hanime') or 0)
        self.context.ui.notify(f'已清理 {n} 条失效下载记录' if n else '所有下载记录的本地文件均有效', 'ok')
        self._render_downloads(self._gen)

    def _create_local_group(self, root_sub: str) -> None:
        name, ok = QInputDialog.getText(self, '新建本地分组', '请输入分组文件夹名称：')
        if not ok or not name.strip():
            return
        fn = getattr(self.context.tasks, 'manage_local_group', None)
        if callable(fn):
            res = fn(root_sub, 'create', name.strip())
            self.context.ui.notify(str(res.get('message') or '操作完成'), 'ok' if res.get('ok') else 'error')
            self._render_downloads(self._gen)

    def _rename_local_group(self, root_sub: str, old_name: str) -> None:
        new_name, ok = QInputDialog.getText(self, f'重命名分组「{old_name}」', '新分组名称：', text=old_name)
        if not ok or not new_name.strip() or new_name.strip() == old_name:
            return
        fn = getattr(self.context.tasks, 'manage_local_group', None)
        if callable(fn):
            res = fn(root_sub, 'rename', old_name, new_name=new_name.strip())
            if res.get('ok'):
                self._active_dl_group = str(res.get('name') or new_name.strip())
            self.context.ui.notify(str(res.get('message') or '操作完成'), 'ok' if res.get('ok') else 'error')
            self._render_downloads(self._gen)

    def _delete_local_group(self, root_sub: str, name: str) -> None:
        del_files = self.context.ui.confirm(
            f'删除分组「{name}」',
            '点击「确定」将同时删除该分组内的本地视频文件；点击「取消」则仅删除分组文件夹并将视频移回根目录。',
            ok='连文件一起删除',
            danger=True,
        )
        fn = getattr(self.context.tasks, 'manage_local_group', None)
        if callable(fn):
            res = fn(root_sub, 'delete', name, delete_files=del_files)
            if res.get('ok'):
                self._active_dl_group = ''
            self.context.ui.notify(str(res.get('message') or '操作完成'), 'ok' if res.get('ok') else 'error')
            self._render_downloads(self._gen)

    def _move_download_to_group(self, record_id: int, root_sub: str, groups: list[dict[str, Any]]) -> None:
        choices = ['（根目录 / 未分组）'] + [str(g['name']) for g in groups if g.get('name')]
        picked, ok = QInputDialog.getItem(self, '移至本地分组', '选择目标分组：', choices, 0, False)
        if not ok:
            return
        grp = '' if picked == choices[0] else picked
        target = f'{root_sub}/{grp}' if (root_sub and grp) else (grp or root_sub)
        fn = getattr(self.context.tasks, 'move_download', None)
        if callable(fn):
            res = fn(record_id, target)
            self.context.ui.notify(str(res.get('message') or '已移动'), 'ok' if res.get('ok') else 'error')
            self._render_downloads(self._gen)

    def _render_watchlist(self, gen: int) -> None:
        self._refresh_nav_counts()
        self._clear_scroll()
        items = self.library.watchlist()

        play_all_btn = QPushButton('▶ 顺序播放')
        play_all_btn.setObjectName('hanimePrimaryBtn')
        play_all_btn.setEnabled(bool(items))
        play_all_btn.clicked.connect(lambda: self._start_watchlist_queue(start_index=0, shuffle=False, autoplay=True))

        shuffle_btn = QPushButton('🔀 随机播放')
        shuffle_btn.setObjectName('hanimeDarkBtn')
        shuffle_btn.setEnabled(bool(items))
        shuffle_btn.clicked.connect(lambda: self._start_watchlist_queue(start_index=0, shuffle=True, autoplay=True))

        clear_btn = QPushButton('清空列表')
        clear_btn.setObjectName('hanimeDangerBtn')
        clear_btn.setEnabled(bool(items))
        clear_btn.clicked.connect(self._clear_watchlist)

        self._scroll_layout.addLayout(
            self._build_grid_hint_bar(f'观看列表（{len(items)}）', [play_all_btn, shuffle_btn, clear_btn])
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
                    on_open=lambda _vid, i=idx: self._start_watchlist_queue(start_index=i, shuffle=False, autoplay=False),
                )
                play_b = QPushButton('播放')
                play_b.setObjectName('hanimeMiniBtn')
                play_b.clicked.connect(
                    lambda _=False, i=idx: self._start_watchlist_queue(start_index=i, shuffle=False, autoplay=False)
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

    def _start_watchlist_queue(self, *, start_index: int = 0, shuffle: bool = False, autoplay: bool = True) -> None:
        items = self.library.watchlist()
        first = self._queue.start(
            items,
            kind='watchlist',
            source_id='watchlist',
            label='观看列表',
            start_index=start_index,
            shuffle=shuffle,
        )
        if first is None:
            return
        self.open_detail(first.url, title=first.title, push=True, playlist_mode=True, autoplay=autoplay)

    def _play_watchlist_from_start(self) -> None:
        self._start_watchlist_queue(start_index=0, shuffle=False, autoplay=True)

    def _move_watchlist(self, url: str, delta: int) -> None:
        if self.library.move_watchlist_item(url, delta):
            self.open_watchlist(push=False)

    def _remove_watchlist_one(self, url: str) -> None:
        self.library.remove_from_watchlist(url)
        self._refresh_nav_counts()
        self.open_watchlist(push=False)

    def _clear_watchlist(self) -> None:
        if not self.library.watchlist_count():
            return
        if self.context.ui.confirm('清空观看列表', '确定要清空全部观看列表吗？', ok='清空', danger=True):
            self.library.clear_watchlist()
            self._refresh_nav_counts()
            self.open_watchlist(push=False)

    # ------------------------------------------------------------ 自定义多收藏夹视图

    def _render_collections(self, gen: int) -> None:
        self._refresh_nav_counts()
        self._clear_scroll()
        cols = self.library.collections()
        active = self.library.get_collection(self._active_collection_id)
        if active is None and cols:
            active = cols[0]
            self._active_collection_id = active.id
        if active is None:
            return

        # 收藏夹切换条 + 新建 / 重命名 / 删除
        tabs_panel = QFrame()
        tabs_panel.setObjectName('hanimePanel')
        tpl = QVBoxLayout(tabs_panel)
        tpl.setContentsMargins(14, 12, 14, 12)
        tpl.setSpacing(10)

        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        sec_lbl = QLabel(f'我的收藏夹（共 {len(cols)} 个）')
        sec_lbl.setObjectName('hanimeSectionTitle')
        top_row.addWidget(sec_lbl)
        top_row.addStretch(1)

        new_btn = QPushButton('+ 新建收藏夹')
        new_btn.setObjectName('hanimePrimaryBtn')
        new_btn.clicked.connect(self._create_collection_from_page)
        top_row.addWidget(new_btn)

        dir_btn = QPushButton('目录设置')
        dir_btn.setObjectName('hanimeBtn')
        dir_btn.setToolTip('给这个收藏夹指定单独的下载目录和私密策略')
        dir_btn.clicked.connect(lambda: self._edit_collection_settings(active))
        top_row.addWidget(dir_btn)

        rename_btn = QPushButton('重命名')
        rename_btn.setObjectName('hanimeBtn')
        rename_btn.clicked.connect(lambda: self._rename_active_collection(active))
        top_row.addWidget(rename_btn)

        del_btn = QPushButton('删除收藏夹')
        del_btn.setObjectName('hanimeDangerBtn')
        del_btn.setEnabled(active.id != DEFAULT_COLLECTION_ID)
        del_btn.clicked.connect(lambda: self._delete_active_collection(active))
        top_row.addWidget(del_btn)
        tpl.addLayout(top_row)

        pills_wrap = QWidget()
        pills_lay = FlowLayout(pills_wrap, h_spacing=8, v_spacing=8)
        for col in cols:
            b = QPushButton(f'{col.name} ({len(col.items)})')
            b.setObjectName('hanimePrimaryBtn' if col.id == active.id else 'hanimeChip')
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, cid=col.id: self.open_collections(cid, push=False))
            pills_lay.addWidget(b)
        tpl.addWidget(pills_wrap)
        self._scroll_layout.addWidget(tabs_panel)

        local_idx = self._host_downloads_index()
        all_items = list(active.items)
        items = [
            it for it in all_items
            if (not self._col_local_only) or (it.video_id in local_idx or it.url in local_idx)
        ]
        play_btn = QPushButton('▶ 离线连播' if self._col_local_only else '▶ 顺序播放')
        play_btn.setObjectName('hanimePrimaryBtn')
        play_btn.setEnabled(bool(items))
        play_btn.clicked.connect(lambda: self._start_collection_queue(active.id, start_index=0, shuffle=False, autoplay=True))

        shuffle_btn = QPushButton('🔀 随机播放')
        shuffle_btn.setObjectName('hanimeDarkBtn')
        shuffle_btn.setEnabled(bool(items))
        shuffle_btn.clicked.connect(lambda: self._start_collection_queue(active.id, start_index=0, shuffle=True, autoplay=True))

        local_only_btn = QPushButton('仅看本地')
        local_only_btn.setObjectName('hanimePrimaryBtn' if self._col_local_only else 'hanimeBtn')
        local_only_btn.setCheckable(True)
        local_only_btn.setChecked(self._col_local_only)

        def _toggle_col_local(checked: bool) -> None:
            self._col_local_only = checked
            self._render_collections(self._gen)

        local_only_btn.toggled.connect(_toggle_col_local)

        dl_all_btn = QPushButton('下载本收藏夹')
        dl_all_btn.setObjectName('hanimeBtn')
        dl_all_btn.setEnabled(bool(all_items))
        dl_all_btn.clicked.connect(lambda: self._download_entire_collection(active))

        clear_btn = QPushButton('清空内容')
        clear_btn.setObjectName('hanimeDangerBtn')
        clear_btn.setEnabled(bool(all_items))
        clear_btn.clicked.connect(lambda: self._clear_active_collection(active))

        self._scroll_layout.addLayout(
            self._build_grid_hint_bar(
                f'{active.name}（{len(items)}）',
                [play_btn, shuffle_btn, local_only_btn, dl_all_btn, clear_btn],
            )
        )

        if not items:
            empty = QLabel(
                f'收藏夹「{active.name}」还没有本地已下载视频。' if self._col_local_only else
                f'收藏夹「{active.name}」还是空的。可在首页/搜索/历史/本地下载页拖拽框选点击「批量收藏…」，'
                '或在卡片右键菜单 / 详情页中收藏视频到此收藏夹。'
            )
            empty.setObjectName('hanimeSub')
            empty.setWordWrap(True)
            self._scroll_layout.addWidget(empty)
        else:
            grid_wrap = QWidget()
            grid = FlowLayout(grid_wrap, h_spacing=12, v_spacing=12)
            total = len(items)
            for idx, item in enumerate(items):
                v = item.to_video()
                is_dl = item.video_id in local_idx or item.url in local_idx
                card = self._make_card(
                    v,
                    gen,
                    badge_text=f'本地 · #{idx + 1}' if is_dl else f'#{idx + 1}',
                    on_open=lambda _vid, cid=active.id, i=idx: self._start_collection_queue(
                        cid, start_index=i, shuffle=False, autoplay=False
                    ),
                )
                play_b = QPushButton('播放')
                play_b.setObjectName('hanimeMiniBtn')
                play_b.clicked.connect(
                    lambda _=False, cid=active.id, i=idx: self._start_collection_queue(
                        cid, start_index=i, shuffle=False, autoplay=False
                    )
                )
                card.footer_layout.addWidget(play_b)

                up_b = QPushButton('↑')
                up_b.setObjectName('hanimeMiniBtn')
                up_b.setEnabled(idx > 0)
                up_b.setToolTip('上移')
                up_b.clicked.connect(lambda _=False, cid=active.id, u=item.url: self._move_in_collection(cid, u, -1))
                card.footer_layout.addWidget(up_b)

                down_b = QPushButton('↓')
                down_b.setObjectName('hanimeMiniBtn')
                down_b.setEnabled(idx + 1 < total)
                down_b.setToolTip('下移')
                down_b.clicked.connect(lambda _=False, cid=active.id, u=item.url: self._move_in_collection(cid, u, 1))
                card.footer_layout.addWidget(down_b)

                dl_b = QPushButton('下载')
                dl_b.setObjectName('hanimeMiniBtn')
                dl_b.clicked.connect(
                    lambda _=False, u=item.url, c=active, t=card.thumb: self._fly_to_download(
                        self._capture_widget_source(t),
                        lambda url=u, col=c: self._submit_urls(
                            [url], prefer_height=None, auto_download=True, collection=col
                        ),
                    )
                )
                card.footer_layout.addWidget(dl_b)

                rm_b = QPushButton('移出')
                rm_b.setObjectName('hanimeMiniBtn')
                rm_b.clicked.connect(lambda _=False, cid=active.id, u=item.url: self._remove_from_collection_one(cid, u))
                card.footer_layout.addWidget(rm_b)
                card.footer_layout.addStretch(1)
                grid.addWidget(card)
            self._scroll_layout.addWidget(grid_wrap)

        self._scroll_layout.addStretch(1)
        self._stack.setCurrentWidget(self._scroll)
        self._on_selection_changed()

    def _start_collection_queue(
        self, col_id: str, *, start_index: int = 0, shuffle: bool = False, autoplay: bool = True
    ) -> None:
        col = self.library.get_collection(col_id)
        if col is None or not col.items:
            return
        first = self._queue.start(
            col.items,
            kind='collection',
            source_id=col.id,
            label=f'收藏夹「{col.name}」',
            start_index=start_index,
            shuffle=shuffle,
        )
        if first is None:
            return
        self.open_detail(first.url, title=first.title, push=True, playlist_mode=True, autoplay=autoplay)

    def _create_collection_from_page(self) -> None:
        col = self._prompt_new_collection()
        if col is not None:
            self.context.ui.notify(f'已创建收藏夹「{col.name}」', 'ok')
            self.open_collections(col.id, push=False)

    def _edit_collection_settings(self, col: Collection) -> None:
        name, ok = QInputDialog.getText(
            self,
            '收藏夹目录设置',
            '自定义下载目录名（留空则用全局目录 / 按收藏夹名分子目录；私密时目录名前会自动加 .）：',
            text=col.subfolder,
        )
        if not ok:
            return
        choices = ['跟随全局设置', '私密（目录名前加 .）', '普通（不加 .）']
        current = 0 if col.private is None else (1 if col.private else 2)
        choice, ok = QInputDialog.getItem(self, '收藏夹目录设置', '私密保存策略：', choices, current, False)
        if not ok:
            return
        private = None if choice == choices[0] else (choice == choices[1])
        try:
            self.library.update_collection_settings(col.id, subfolder=name, private=private)
        except ValueError as e:
            self.context.ui.notify(str(e), 'error')
            return
        self.open_collections(col.id, push=False)
        self.context.ui.notify(f'已更新收藏夹「{col.name}」的目录设置', 'ok')

    def _rename_active_collection(self, col: Collection) -> None:
        new_name, ok = QInputDialog.getText(self, '重命名收藏夹', '请输入新的收藏夹名称：', text=col.name)
        if not ok or not new_name.strip() or new_name.strip() == col.name:
            return
        try:
            updated = self.library.rename_collection(col.id, new_name.strip())
            self.context.ui.notify(f'已重命名为「{updated.name}」', 'ok')
            self.open_collections(col.id, push=False)
        except ValueError as e:
            self.context.ui.notify(str(e), 'error')

    def _delete_active_collection(self, col: Collection) -> None:
        if col.id == DEFAULT_COLLECTION_ID:
            return
        if not self.context.ui.confirm('删除收藏夹', f'确定要删除收藏夹「{col.name}」及其中的 {len(col.items)} 条记录吗？', ok='删除', danger=True):
            return
        try:
            self.library.delete_collection(col.id)
            self._refresh_nav_counts()
            self.context.ui.notify(f'已删除收藏夹「{col.name}」', 'info')
            self.open_collections(DEFAULT_COLLECTION_ID, push=False)
        except ValueError as e:
            self.context.ui.notify(str(e), 'error')

    def _move_in_collection(self, col_id: str, url: str, delta: int) -> None:
        if self.library.move_in_collection(col_id, url, delta):
            self.open_collections(col_id, push=False)

    def _remove_from_collection_one(self, col_id: str, url: str) -> None:
        self.library.remove_from_collection(col_id, [url])
        self._refresh_nav_counts()
        self.open_collections(col_id, push=False)

    def _clear_active_collection(self, col: Collection) -> None:
        if not col.items:
            return
        if self.context.ui.confirm('清空收藏夹', f'确定要清空收藏夹「{col.name}」中的全部视频吗？', ok='清空', danger=True):
            self.library.clear_collection(col.id)
            self._refresh_nav_counts()
            self.open_collections(col.id, push=False)

    def _download_entire_collection(self, col: Collection) -> None:
        if not col.items:
            return
        urls = [it.url for it in col.items if it.url]
        sources = self._capture_cards_sources(self._selector.cards())

        def _commit() -> None:
            added = self._submit_urls(urls, prefer_height=None, auto_download=True, collection=col)
            if added > 0:
                self.context.ui.notify(f'已将收藏夹「{col.name}」的 {added} 个视频加入下载队列', 'ok')

        self._fly_to_download(sources, _commit)

    # ------------------------------------------------------------ 管理与独立存储视图

    def _target_download_path(self) -> str:
        base = str(getattr(self.context.tasks, 'download_dir', '') or '').strip()
        sub = self._resolve_download_subfolder()
        if base and sub:
            return os.path.join(base, sub)
        return base or (sub or '')

    def _render_manage(self) -> None:
        self._refresh_nav_counts()
        self._clear_scroll()
        self._batch_bar.hide()

        title = QLabel('管理与存储设置')
        title.setObjectName('hanimePageTitle')
        self._scroll_layout.addWidget(title)

        # 1. 独立下载目录管理
        dl_panel = QFrame()
        dl_panel.setObjectName('hanimePanel')
        dl_lay = QVBoxLayout(dl_panel)
        dl_lay.setContentsMargins(18, 16, 18, 16)
        dl_lay.setSpacing(10)

        dl_title = QLabel('独立下载存储目录')
        dl_title.setObjectName('hanimeSectionTitle')
        dl_lay.addWidget(dl_title)

        sep_chk = QCheckBox('将 Hanime 下载的视频独立存放在单独子目录中（默认：hanime）')
        sep_chk.setChecked(self._separate_dl_dir)
        dl_lay.addWidget(sep_chk)

        sub_row = QHBoxLayout()
        sub_row.setSpacing(8)
        sub_lbl = QLabel('子目录名：')
        sub_lbl.setObjectName('hanimeSub')
        sub_row.addWidget(sub_lbl)

        sub_input = QLineEdit(self._dl_subfolder)
        sub_input.setObjectName('hanimeSearchInput')
        sub_input.setMaximumWidth(240)
        sub_input.setPlaceholderText('hanime')
        sub_row.addWidget(sub_input)
        sub_row.addStretch(1)
        dl_lay.addLayout(sub_row)

        col_sub_chk = QCheckBox('从收藏夹下载时按收藏夹名称再分一层子目录（如 hanime/精选）')
        col_sub_chk.setChecked(self._collection_subfolder)
        dl_lay.addWidget(col_sub_chk)

        priv_chk = QCheckBox('私密隐藏：存为点号开头的隐藏目录（如 .hanime；适配鸿蒙/安卓等不支持 .nomedia 的系统）')
        priv_chk.setChecked(self._private_save)
        dl_lay.addWidget(priv_chk)

        path_lbl = QLabel(f'当前存储路径：{self._target_download_path() or "（跟随宿主下载目录）"}')
        path_lbl.setObjectName('hanimeMeta')
        path_lbl.setWordWrap(True)
        dl_lay.addWidget(path_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        save_dl_btn = QPushButton('保存目录设置')
        save_dl_btn.setObjectName('hanimePrimaryBtn')

        def _save_dl_settings() -> None:
            self._separate_dl_dir = sep_chk.isChecked()
            clean_sub = sub_input.text().strip().replace('\\', '/').strip('/').lstrip('.') or 'hanime'
            self._dl_subfolder = clean_sub
            self._collection_subfolder = col_sub_chk.isChecked()
            self._private_save = priv_chk.isChecked()
            self._save_prefs(
                separate_download_dir=self._separate_dl_dir,
                download_subfolder=self._dl_subfolder,
                private_save=self._private_save,
                per_favorite_subfolder=self._collection_subfolder,
                collection_subfolder=self._collection_subfolder,
            )
            sub_input.setText(self._dl_subfolder)
            path_lbl.setText(f'当前存储路径：{self._target_download_path() or "（跟随宿主下载目录）"}')
            msg = '下载目录设置已保存'
            fn = getattr(self.context.tasks, 'ensure_nomedia', None)
            if callable(fn):
                res = fn(self._resolve_download_subfolder() or '', self._private_save)
                if isinstance(res, dict) and res.get('message'):
                    msg = str(res['message'])
            self.context.ui.notify(msg, 'ok')

        save_dl_btn.clicked.connect(_save_dl_settings)
        btn_row.addWidget(save_dl_btn)

        open_dir_btn = QPushButton('打开下载目录')
        open_dir_btn.setObjectName('hanimeBtn')
        open_dir_btn.clicked.connect(self._open_hanime_download_dir)
        btn_row.addWidget(open_dir_btn)
        btn_row.addStretch(1)
        dl_lay.addLayout(btn_row)
        self._scroll_layout.addWidget(dl_panel)

        # 2. 本地收藏夹与备份管理
        fav_panel = QFrame()
        fav_panel.setObjectName('hanimePanel')
        fl = QVBoxLayout(fav_panel)
        fl.setContentsMargins(18, 16, 18, 16)
        fl.setSpacing(10)

        fav_title = QLabel('收藏夹与数据备份')
        fav_title.setObjectName('hanimeSectionTitle')
        fl.addWidget(fav_title)

        cols = self.library.collections()
        stats = QLabel(
            f'自定义收藏夹：{len(cols)} 个（共收藏 {self.library.total_favorites_count()} 个视频） · '
            f'观看列表：{self.library.watchlist_count()} 个 · '
            f'历史记录：{len(self.library.history())} 条'
        )
        stats.setObjectName('hanimeSub')
        stats.setWordWrap(True)
        fl.addWidget(stats)

        fav_btns = QHBoxLayout()
        fav_btns.setSpacing(8)
        manage_cols_btn = QPushButton('打开收藏夹')
        manage_cols_btn.setObjectName('hanimeBtn')
        manage_cols_btn.clicked.connect(lambda: self.open_collections(push=True))
        fav_btns.addWidget(manage_cols_btn)

        new_col_btn = QPushButton('+ 新建收藏夹')
        new_col_btn.setObjectName('hanimeBtn')
        new_col_btn.clicked.connect(lambda: (self._prompt_new_collection(), self._render_manage()))
        fav_btns.addWidget(new_col_btn)

        exp_btn = QPushButton('导出备份 (JSON)…')
        exp_btn.setObjectName('hanimeBtn')
        exp_btn.clicked.connect(self._export_library_backup)
        fav_btns.addWidget(exp_btn)

        imp_btn = QPushButton('导入备份 (JSON)…')
        imp_btn.setObjectName('hanimeBtn')
        imp_btn.clicked.connect(self._import_library_backup)
        fav_btns.addWidget(imp_btn)
        fav_btns.addStretch(1)
        fl.addLayout(fav_btns)
        self._scroll_layout.addWidget(fav_panel)

        # 3. 缓存与会话维护
        maint_panel = QFrame()
        maint_panel.setObjectName('hanimePanel')
        ml = QVBoxLayout(maint_panel)
        ml.setContentsMargins(18, 16, 18, 16)
        ml.setSpacing(10)

        m_title = QLabel('缓存与会话管理')
        m_title.setObjectName('hanimeSectionTitle')
        ml.addWidget(m_title)

        m_row = QHBoxLayout()
        m_row.setSpacing(8)
        clr_cache = QPushButton('清理页面内存缓存')
        clr_cache.setObjectName('hanimeBtn')
        clr_cache.clicked.connect(lambda: (self.client.clear_cache(), self.context.ui.notify('已清理页面内存缓存', 'ok')))
        m_row.addWidget(clr_cache)

        clr_hist = QPushButton('清空观看历史')
        clr_hist.setObjectName('hanimeDangerBtn')
        clr_hist.clicked.connect(lambda: (self._clear_history(), self._render_manage()))
        m_row.addWidget(clr_hist)

        clr_sess = QPushButton('清除站点验证会话')
        clr_sess.setObjectName('hanimeDangerBtn')
        clr_sess.clicked.connect(self._clear_site_session)
        m_row.addWidget(clr_sess)
        m_row.addStretch(1)
        ml.addLayout(m_row)
        self._scroll_layout.addWidget(maint_panel)

        self._scroll_layout.addStretch(1)
        self._stack.setCurrentWidget(self._scroll)

    def _open_hanime_download_dir(self) -> None:
        target = self._target_download_path()
        if not target:
            self.context.ui.notify('无法获取宿主下载目录', 'info')
            return
        try:
            Path(target).mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self.context.ui.notify(f'创建下载目录失败：{e}', 'error')
            return
        self.context.ui.open_external(target)

    def _export_library_backup(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, '导出 Hanime 收藏与观看列表备份', 'hanime-backup.json', 'JSON 文件 (*.json)'
        )
        if not path:
            return
        try:
            data = self.library.export_backup()
            Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
            self.context.ui.notify('备份已导出', 'ok')
        except OSError as e:
            self.context.ui.notify(f'导出失败：{e}', 'error')

    def _import_library_backup(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, '导入 Hanime 收藏与观看列表备份', '', 'JSON 文件 (*.json)'
        )
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding='utf-8'))
            fav_n, wl_n = self.library.import_backup(data)
            self._refresh_nav_counts()
            self.context.ui.notify(f'导入完成：新增收藏 {fav_n} 条、观看列表 {wl_n} 条', 'ok')
            self._render_manage()
        except Exception as e:  # noqa: BLE001
            self.context.ui.notify(f'导入失败：{e}', 'error')

    def _clear_site_session(self) -> None:
        if not self.client.has_session:
            self.context.ui.notify('当前没有已保存的站点验证会话', 'info')
            return
        if self.context.ui.confirm('清除验证会话', '清除后下次访问 Hanime1 需要重新完成浏览器验证，确定继续吗？', ok='清除', danger=True):
            self.client.clear_session()
            self._refresh_status_badge()
            self.context.ui.notify('已清除站点验证会话', 'info')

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
        self.library.remember_video(detail)
        local_rec = self._local_download_for(detail.page_url)
        local_fp = str(local_rec.get('filepath') or '') if (local_rec and local_rec.get('exists')) else ''

        # 绑定统一播放队列（支持观看列表与任意自定义收藏夹的顺序/随机播放）
        queue_active = False
        if route.playlist_mode and self._queue.is_active() and self._queue.sync_current(detail.page_url):
            queue_active = True
        else:
            wl_idx = self.library.watchlist_index(detail.page_url)
            if wl_idx >= 0:
                self._queue.start(
                    self.library.watchlist(),
                    kind='watchlist',
                    source_id='watchlist',
                    label='观看列表',
                    start_index=wl_idx,
                    shuffle=self._queue.shuffle if self._queue.kind == 'watchlist' else False,
                )
                queue_active = True
            elif not route.playlist_mode:
                self._queue.clear()

        # 队列播放控制条（观看列表 / 收藏夹）
        if queue_active:
            q_idx, q_total = self._queue.position_info()
            pl_bar = QFrame()
            pl_bar.setObjectName('hanimePanel')
            pll = QHBoxLayout(pl_bar)
            pll.setContentsMargins(14, 8, 14, 8)
            pll.setSpacing(10)

            mode_tag = '随机' if self._queue.shuffle else '顺序'
            pl_lbl = QLabel(f'{self._queue.label}（{mode_tag}） · 第 {q_idx + 1} / {q_total} 个')
            pl_lbl.setObjectName('hanimeCardTitle')
            pll.addWidget(pl_lbl)

            shuffle_btn = QPushButton('🔀 随机播放')
            shuffle_btn.setObjectName('hanimeBtn')
            shuffle_btn.setCheckable(True)
            shuffle_btn.setChecked(self._queue.shuffle)

            def _toggle_queue_shuffle(checked: bool, lbl=pl_lbl) -> None:
                self._queue.set_shuffle(checked)
                ni, nt = self._queue.position_info()
                tag = '随机' if self._queue.shuffle else '顺序'
                if _widget_alive(lbl):
                    lbl.setText(f'{self._queue.label}（{tag}） · 第 {ni + 1} / {nt} 个')
                prev_b.setEnabled(self._queue.has_prev())
                next_b.setEnabled(self._queue.has_next())
                self._player.set_playlist_nav(
                    visible=True, has_prev=self._queue.has_prev(), has_next=self._queue.has_next()
                )
                self.context.ui.notify('已切换为随机播放' if checked else '已切换为顺序播放', 'info')

            shuffle_btn.toggled.connect(_toggle_queue_shuffle)
            pll.addWidget(shuffle_btn)

            auto_chk = QCheckBox('播完自动播放下一个')
            auto_chk.setChecked(self._auto_advance)
            auto_chk.toggled.connect(self._on_auto_advance_toggled)
            pll.addWidget(auto_chk)
            pll.addStretch(1)

            prev_b = QPushButton('⏮ 上一个')
            prev_b.setObjectName('hanimeBtn')
            prev_b.setEnabled(self._queue.has_prev())
            prev_b.clicked.connect(self._play_prev_in_watchlist)
            pll.addWidget(prev_b)

            next_b = QPushButton('下一个 ⏭')
            next_b.setObjectName('hanimeBtn')
            next_b.setEnabled(self._queue.has_next())
            next_b.clicked.connect(self._play_next_in_watchlist)
            pll.addWidget(next_b)

            self._scroll_layout.addWidget(pl_bar)

        # 内置播放器挂载到详情页顶部
        self._player.set_playlist_nav(
            visible=queue_active,
            has_prev=self._queue.has_prev() if queue_active else False,
            has_next=self._queue.has_next() if queue_active else False,
        )
        self._scroll_layout.addWidget(self._player)
        self._player.show()

        # 读取历史进度（未看完且 ≥5 秒则断点续播）
        prev_hist = self.library.get_history(detail.page_url)
        start_sec = 0.0
        if prev_hist is not None and not prev_hist.completed and prev_hist.position >= 5.0:
            start_sec = prev_hist.position

        prefer_q = (prev_hist.quality if prev_hist and prev_hist.quality else '') or self._prefer_quality
        play_sources = list(detail.sources)
        if local_fp and not any(s.url == local_fp for s in play_sources):
            q = str((local_rec or {}).get('quality') or '')
            play_sources.insert(0, parse.HanimeSource(label=f'本地离线 ({q})' if q else '本地离线', url=local_fp, height=9999))
            prefer_q = play_sources[0].label
        chosen = self._player.load_video(
            play_sources,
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

        fav_cols = self.library.collections_containing(detail.page_url)
        fav_btn = QPushButton(f'★ 已收藏 ({len(fav_cols)})' if fav_cols else '☆ 收藏到…')
        fav_btn.setObjectName('hanimeBtn')
        fav_btn.setCursor(Qt.PointingHandCursor)
        fav_btn.clicked.connect(
            lambda _=False, d=detail, b=fav_btn, p=poster: self._open_detail_fav_menu(d, b, poster=p)
        )
        quick_row.addWidget(fav_btn)

        open_orig = QPushButton('在浏览器打开原页面')
        open_orig.setObjectName('hanimeBtn')
        open_orig.setCursor(Qt.PointingHandCursor)
        open_orig.clicked.connect(lambda _=False, u=detail.page_url: self.context.ui.open_external(u))
        quick_row.addWidget(open_orig)
        if local_fp:
            ext_local = QPushButton('外部播放器')
            ext_local.setObjectName('hanimePrimaryBtn')
            ext_local.setCursor(Qt.PointingHandCursor)
            ext_local.clicked.connect(lambda _=False, p=local_fp: self._open_local_file(p, reveal=False))
            quick_row.addWidget(ext_local)

            reveal_local = QPushButton('定位本地文件')
            reveal_local.setObjectName('hanimeBtn')
            reveal_local.setCursor(Qt.PointingHandCursor)
            reveal_local.clicked.connect(lambda _=False, p=local_fp: self._open_local_file(p, reveal=True))
            quick_row.addWidget(reveal_local)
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

    def _open_detail_fav_menu(self, detail: parse.HanimeDetail, btn: QPushButton, *, poster: QWidget) -> None:
        menu = QMenu(self)
        containing = {c.id for c in self.library.collections_containing(detail.page_url)}

        def _refresh_btn() -> None:
            if _widget_alive(btn):
                n = len(self.library.collections_containing(detail.page_url))
                btn.setText(f'★ 已收藏 ({n})' if n else '☆ 收藏到…')

        for col in self.library.collections():
            mark = '✓ ' if col.id in containing else ''
            menu.addAction(
                f'{mark}{col.name} ({len(col.items)})',
                lambda cid=col.id, in_c=(col.id in containing): (
                    self._toggle_video_in_collection(cid, detail, currently_in=in_c, source_widget=poster),
                    _refresh_btn(),
                ),
            )
        menu.addSeparator()
        menu.addAction(
            '+ 新建收藏夹并收藏…',
            lambda: (
                self._create_collection_and_add([detail], self._capture_widget_source(poster)),
                _refresh_btn(),
            ),
        )
        menu.exec(btn.mapToGlobal(QPoint(0, btn.height())))

    def _on_player_finished(self) -> None:
        if self._current_detail is None or not self._auto_advance:
            return
        if self._queue.is_active():
            next_item = self._queue.step_next()
            if next_item is not None:
                self.context.ui.notify(f'即将播放下一项：{next_item.title}', 'info')
                self.open_detail(next_item.url, title=next_item.title, push=True, playlist_mode=True, autoplay=True)

    def _play_prev_in_watchlist(self) -> None:
        if self._current_detail is None or not self._queue.is_active():
            return
        prev_item = self._queue.step_prev()
        if prev_item is not None:
            self.open_detail(prev_item.url, title=prev_item.title, push=True, playlist_mode=True, autoplay=True)

    def _play_next_in_watchlist(self) -> None:
        if self._current_detail is None or not self._queue.is_active():
            return
        next_item = self._queue.step_next()
        if next_item is not None:
            self.open_detail(next_item.url, title=next_item.title, push=True, playlist_mode=True, autoplay=True)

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
        col = None
        if self._queue.is_active() and self._queue.kind == 'collection':
            col = self.library.get_collection(self._queue.source_id)
        self._fly_to_download(
            sources,
            lambda: self._submit_urls(
                [page_url], prefer_height=height, auto_download=auto_download, collection=col
            ),
        )
