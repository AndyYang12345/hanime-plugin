"""Hanime 插件界面（PySide6）：首页、搜索、详情与站点验证引导。

严格遵循宿主主题令牌（context.ui.theme），全部网络与图片请求放后台线程，
结果通过 context.ui.run_on_ui 回到界面线程，并用代次（generation）丢弃切屏后的过期结果。
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtGui import QFont, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from . import parse
from .client import HanimeClient, HanimeClientError, VerificationRequiredError

PREFS_FILE = 'prefs.json'


def _widget_alive(widget: QWidget | None) -> bool:
    if widget is None:
        return False
    try:
        import shiboken6
        return shiboken6.isValid(widget)
    except Exception:  # noqa: BLE001
        return True


class FlowLayout(QLayout):
    """自动换行的流式布局，用于分类标签与自适应视频卡片网格。"""

    def __init__(self, parent: QWidget | None = None, h_spacing: int = 8, v_spacing: int = 8):
        super().__init__(parent)
        self._items: list[Any] = []
        self._h = h_spacing
        self._v = v_spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item: Any) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> Any:
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int) -> Any:
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), dry_run=True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, dry_run=False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QSize(m.left() + m.right(), m.top() + m.bottom())
        return size

    def _do_layout(self, rect: QRect, *, dry_run: bool) -> int:
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x = eff.x()
        y = eff.y()
        line_h = 0
        for item in self._items:
            sz = item.sizeHint()
            next_x = x + sz.width() + self._h
            if next_x - self._h > eff.right() and line_h > 0:
                x = eff.x()
                y += line_h + self._v
                next_x = x + sz.width() + self._h
                line_h = 0
            if not dry_run:
                item.setGeometry(QRect(QPoint(x, y), sz))
            x = next_x
            line_h = max(line_h, sz.height())
        return y + line_h - rect.y() + m.bottom()


class _ClickableCard(QFrame):
    """可点击的视频卡片。"""

    def __init__(self, video: parse.HanimeVideo, on_click: Callable[[parse.HanimeVideo], None],
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.video = video
        self._on_click = on_click
        self.setObjectName('hanimeCard')
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedWidth(216)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 10)
        lay.setSpacing(6)

        self.thumb = QLabel('封面加载中…')
        self.thumb.setObjectName('hanimeThumb')
        self.thumb.setAlignment(Qt.AlignCenter)
        self.thumb.setFixedSize(200, 114)
        lay.addWidget(self.thumb)

        title = QLabel(video.title or '未命名视频')
        title.setObjectName('hanimeCardTitle')
        title.setWordWrap(True)
        title.setMaximumHeight(42)
        title.setToolTip(video.title)
        lay.addWidget(title)

        meta_parts = [p for p in (video.duration, video.author, video.views) if p]
        if meta_parts:
            meta = QLabel(' · '.join(meta_parts))
            meta.setObjectName('hanimeMeta')
            meta.setWordWrap(False)
            meta.setToolTip(' · '.join(meta_parts))
            lay.addWidget(meta)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self._on_click(self.video)
            return
        super().mouseReleaseEvent(event)


@dataclass(frozen=True)
class _Route:
    kind: str       # 'home' | 'search' | 'detail'
    target: str = ''
    title: str = ''


class HanimePage(QWidget):
    """Hanime 浏览主页面：内含首页、搜索、详情与验证状态视图。"""

    def __init__(self, context: Any, client: HanimeClient, parent: QWidget | None = None):
        super().__init__(parent)
        self.context = context
        self.client = client
        self.setObjectName('hanimeRoot')

        self._gen = 0
        self._history: list[_Route] = []
        self._current_route = _Route('home')
        self._img_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix='hanime-img')
        self._closed = False
        self._theme_tokens: dict[str, Any] = {}

        prefs = self.context.storage.load_json(PREFS_FILE, {}) or {}
        self._adult_ok = bool(prefs.get('adult_confirmed', False))

        self._build_ui()
        self._apply_theme()
        self.context.ui.on_theme_changed(self._on_theme_changed)

        if not self._adult_ok:
            self._stack.setCurrentWidget(self._adult_view)
        elif not self.client.has_session:
            self._show_verify_view('首次使用需要先在浏览器里完成 Hanime1 的 Cloudflare 验证。')
        else:
            self.open_home(push=True)

    # ------------------------------------------------------------ 生命周期与主题

    def closeEvent(self, event) -> None:
        self._closed = True
        self._gen += 1
        self._img_pool.shutdown(wait=False, cancel_futures=True)
        super().closeEvent(event)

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
        primary = self._tok('primary', '#131313')
        primary_hover = self._tok('primary_hover', '#2c2c2a')
        on_primary = self._tok('on_primary', '#f9f9f7')
        ok = self._tok('ok', '#3f7a2e')
        tint_ok = self._tok('tint_ok', '#244f8a3a')
        err = self._tok('err', '#c0392f')
        tint_err = self._tok('tint_err', '#1cd03b3b')

        families = self._theme_tokens.get('font_families') or []
        if families:
            font = QFont(families[0])
            self.setFont(font)

        self.setStyleSheet(f"""
            QWidget#hanimeRoot {{
                background: {bg};
                color: {text};
            }}
            QFrame#hanimeTopBar {{
                background: {surface};
                border-bottom: 1px solid {border};
            }}
            QScrollArea#hanimeScroll {{
                background: {bg};
                border: none;
            }}
            QWidget#hanimeContent {{
                background: {bg};
            }}
            QLineEdit#hanimeSearchInput {{
                background: {field};
                color: {text};
                border: 1px solid {border_strong};
                border-radius: 8px;
                padding: 6px 12px;
                min-height: 22px;
            }}
            QLineEdit#hanimeSearchInput:focus {{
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
            QPushButton#hanimeBtn:disabled {{
                color: {text3};
                border-color: {border};
            }}
            QPushButton#hanimePrimaryBtn {{
                background: {accent};
                color: {on_accent};
                border: none;
                border-radius: 8px;
                padding: 7px 16px;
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
            QFrame#hanimeCard, QFrame#hanimePanel {{
                background: {surface};
                border: 1px solid {border};
                border-radius: 12px;
            }}
            QFrame#hanimeCard:hover {{
                border: 1px solid {accent};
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
        tl.setContentsMargins(20, 12, 20, 12)
        tl.setSpacing(8)

        self.back_btn = QPushButton('← 返回')
        self.back_btn.setObjectName('hanimeBtn')
        self.back_btn.setEnabled(False)
        self.back_btn.clicked.connect(self.go_back)
        tl.addWidget(self.back_btn)

        self.home_btn = QPushButton('首页')
        self.home_btn.setObjectName('hanimeBtn')
        self.home_btn.clicked.connect(lambda: self.open_home(push=True))
        tl.addWidget(self.home_btn)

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

        # 主内容栈
        self._stack = QStackedWidget()
        root.addWidget(self._stack, 1)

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
        self._scroll_layout.setContentsMargins(24, 20, 24, 28)
        self._scroll_layout.setSpacing(18)
        self._scroll.setWidget(self._scroll_content)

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
            'Hanime 插件用于浏览和下载 hanime1.me 的成人向视频内容，仅限年满 18 周岁（或当地法定成年年龄）'
            '的用户使用。你可以随时在「设置 → 插件」中关闭或卸载本插件。'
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

    def _confirm_adult(self) -> None:
        self._adult_ok = True
        prefs = self.context.storage.load_json(PREFS_FILE, {}) or {}
        prefs['adult_confirmed'] = True
        self.context.storage.save_json(PREFS_FILE, prefs)
        if not self.client.has_session:
            self._show_verify_view('首次使用需要先完成 Hanime1 站点验证。')
        else:
            self.open_home(push=True)

    # ------------------------------------------------------------ 导航与异步调度

    def _next_gen(self) -> int:
        self._gen += 1
        return self._gen

    def _clear_scroll(self) -> None:
        while self._scroll_layout.count():
            item = self._scroll_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
            elif item.layout() is not None:
                self._clear_layout(item.layout())
        self._scroll.verticalScrollBar().setValue(0)

    def _clear_layout(self, layout: QLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
            elif item.layout() is not None:
                self._clear_layout(item.layout())

    def _push_route(self, route: _Route, *, push: bool) -> None:
        self._current_route = route
        if push and (not self._history or self._history[-1] != route):
            self._history.append(route)
            if len(self._history) > 30:
                self._history = self._history[-30:]
        self.back_btn.setEnabled(len(self._history) > 1)

    def go_back(self) -> None:
        if len(self._history) <= 1:
            return
        self._history.pop()
        prev = self._history[-1]
        self.back_btn.setEnabled(len(self._history) > 1)
        self._load_route(prev, push=False, use_cache=True)

    def reload_current(self) -> None:
        if not self._adult_ok:
            return
        self._load_route(self._current_route, push=False, use_cache=False)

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
        self._load_route(_Route('home', '', '首页'), push=push, use_cache=use_cache)

    def open_search(self, url: str, *, title: str = '搜索结果', push: bool = True, use_cache: bool = True) -> None:
        if not self._adult_ok:
            return
        self._load_route(_Route('search', url, title), push=push, use_cache=use_cache)

    def open_detail(self, url: str, *, title: str = '', push: bool = True, use_cache: bool = True) -> None:
        if not self._adult_ok:
            return
        self._load_route(_Route('detail', url, title), push=push, use_cache=use_cache)

    def _load_route(self, route: _Route, *, push: bool, use_cache: bool) -> None:
        self._push_route(route, push=push)
        gen = self._next_gen()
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
                self._ui_call(gen, lambda d=data: self._render_detail(d, gen))

        threading.Thread(target=_work, daemon=True, name=f'hanime-load-{gen}').start()

    def _ui_call(self, gen: int, fn: Callable[[], None]) -> None:
        def _wrapped() -> None:
            if self._closed or gen != self._gen or not _widget_alive(self):
                return
            fn()
        self.context.ui.run_on_ui(_wrapped)

    def _show_verify_view(self, msg: str) -> None:
        self._refresh_status_badge()
        self._verify_msg.setText(msg)
        self._stack.setCurrentWidget(self._verify_view)

    def _show_error_view(self, msg: str) -> None:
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
        self._load_route(self._current_route, push=False, use_cache=False)

    # ------------------------------------------------------------ 异步图片加载

    def _load_image_async(self, url: str, target_label: QLabel, size: QSize, gen: int) -> None:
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
                    # 居中裁剪到目标尺寸
                    x = max(0, (scaled.width() - size.width()) // 2)
                    y = max(0, (scaled.height() - size.height()) // 2)
                    cropped = scaled.copy(x, y, min(size.width(), scaled.width()), min(size.height(), scaled.height()))
                    target_label.setText('')
                    target_label.setPixmap(cropped)
                else:
                    target_label.setText('封面不可用')

            self.context.ui.run_on_ui(_apply)

        try:
            self._img_pool.submit(_fetch)
        except RuntimeError:
            pass

    # ------------------------------------------------------------ 视图渲染

    def _render_home(self, data: parse.HanimeHome, gen: int) -> None:
        self._refresh_status_badge()
        self._clear_scroll()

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
                open_btn = QPushButton('查看详情与清晰度')
                open_btn.setObjectName('hanimePrimaryBtn')
                open_btn.setCursor(Qt.PointingHandCursor)
                open_btn.clicked.connect(
                    lambda _=False, u=data.banner.url, t=data.banner.title: self.open_detail(u, title=t, push=True)
                )
                act.addWidget(open_btn)
                act.addStretch(1)
                info.addLayout(act)

            bl.addLayout(info, 1)
            self._scroll_layout.addWidget(banner)

        # 2. 类型（Genre）快捷入口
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
                card = _ClickableCard(v, lambda vid: self.open_detail(vid.url, title=vid.title, push=True))
                grid.addWidget(card)
                self._load_image_async(v.thumbnail, card.thumb, QSize(200, 114), gen)
            self._scroll_layout.addWidget(grid_wrap)

        self._scroll_layout.addStretch(1)
        self._stack.setCurrentWidget(self._scroll)

    def _render_search(self, data: parse.HanimeSearchPage, route: _Route, gen: int) -> None:
        self._refresh_status_badge()
        self._clear_scroll()

        hdr = QHBoxLayout()
        title = QLabel(route.title or '搜索结果')
        title.setObjectName('hanimePageTitle')
        hdr.addWidget(title)
        count = QLabel(f'第 {data.page} 页 · {len(data.videos)} 条结果')
        count.setObjectName('hanimeMeta')
        hdr.addWidget(count)
        hdr.addStretch(1)
        self._scroll_layout.addLayout(hdr)

        if not data.videos:
            empty = QLabel('没有找到匹配的视频，可以换个关键词或标签试试。')
            empty.setObjectName('hanimeSub')
            self._scroll_layout.addWidget(empty)
        else:
            grid_wrap = QWidget()
            grid = FlowLayout(grid_wrap, h_spacing=12, v_spacing=12)
            for v in data.videos:
                card = _ClickableCard(v, lambda vid: self.open_detail(vid.url, title=vid.title, push=True))
                grid.addWidget(card)
                self._load_image_async(v.thumbnail, card.thumb, QSize(200, 114), gen)
            self._scroll_layout.addWidget(grid_wrap)

        if data.prev_url or data.next_url:
            pager = QHBoxLayout()
            pager.addStretch(1)
            prev_btn = QPushButton('← 上一页')
            prev_btn.setObjectName('hanimeBtn')
            prev_btn.setEnabled(bool(data.prev_url))
            if data.prev_url:
                prev_btn.clicked.connect(
                    lambda _=False, u=data.prev_url, t=route.title: self.open_search(u, title=t, push=True)
                )
            pager.addWidget(prev_btn)

            page_lbl = QLabel(f'第 {data.page} 页')
            page_lbl.setObjectName('hanimeMeta')
            pager.addWidget(page_lbl)

            next_btn = QPushButton('下一页 →')
            next_btn.setObjectName('hanimeBtn')
            next_btn.setEnabled(bool(data.next_url))
            if data.next_url:
                next_btn.clicked.connect(
                    lambda _=False, u=data.next_url, t=route.title: self.open_search(u, title=t, push=True)
                )
            pager.addWidget(next_btn)
            pager.addStretch(1)
            self._scroll_layout.addLayout(pager)

        self._scroll_layout.addStretch(1)
        self._stack.setCurrentWidget(self._scroll)

    def _render_detail(self, detail: parse.HanimeDetail, gen: int) -> None:
        self._refresh_status_badge()
        self._clear_scroll()

        hero = QFrame()
        hero.setObjectName('hanimePanel')
        hl = QHBoxLayout(hero)
        hl.setContentsMargins(18, 18, 18, 18)
        hl.setSpacing(20)

        poster = QLabel('海报加载中…')
        poster.setObjectName('hanimeThumb')
        poster.setAlignment(Qt.AlignCenter)
        poster.setFixedSize(320, 184)
        hl.addWidget(poster, 0, Qt.AlignTop)
        self._load_image_async(detail.poster, poster, QSize(320, 184), gen)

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

        # 清晰度操作列表
        src_title = QLabel('清晰度与操作')
        src_title.setObjectName('hanimeSectionTitle')
        right.addWidget(src_title)

        for src in detail.sources:
            row = QHBoxLayout()
            row.setSpacing(8)

            q_lbl = QLabel(src.label)
            q_lbl.setObjectName('hanimeCardTitle')
            q_lbl.setMinimumWidth(64)
            row.addWidget(q_lbl)

            dl_btn = QPushButton(f'下载 {src.label}')
            dl_btn.setObjectName('hanimePrimaryBtn')
            dl_btn.setCursor(Qt.PointingHandCursor)
            dl_btn.clicked.connect(
                lambda _=False, s=src, u=detail.page_url: self._download_source(u, s, auto_download=True)
            )
            row.addWidget(dl_btn)

            parse_btn = QPushButton('加入解析')
            parse_btn.setObjectName('hanimeBtn')
            parse_btn.setCursor(Qt.PointingHandCursor)
            parse_btn.clicked.connect(
                lambda _=False, s=src, u=detail.page_url: self._download_source(u, s, auto_download=False)
            )
            row.addWidget(parse_btn)

            watch_btn = QPushButton('外部观看')
            watch_btn.setObjectName('hanimeDarkBtn')
            watch_btn.setCursor(Qt.PointingHandCursor)
            watch_btn.clicked.connect(lambda _=False, s=src: self._watch_external(s))
            row.addWidget(watch_btn)

            row.addStretch(1)
            right.addLayout(row)

        page_row = QHBoxLayout()
        open_orig = QPushButton('在浏览器打开原页面')
        open_orig.setObjectName('hanimeBtn')
        open_orig.setCursor(Qt.PointingHandCursor)
        open_orig.clicked.connect(lambda _=False, u=detail.page_url: self.context.ui.open_external(u))
        page_row.addWidget(open_orig)
        page_row.addStretch(1)
        right.addLayout(page_row)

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

    # ------------------------------------------------------------ 观看 / 下载动作

    def _watch_external(self, source: parse.HanimeSource) -> None:
        self.context.ui.open_external(source.url)
        self.context.ui.notify(f'已用系统默认程序打开 {source.label}', 'info')

    def _download_source(self, page_url: str, source: parse.HanimeSource, *, auto_download: bool) -> None:
        height = source.height if source.height > 0 else None
        self.context.tasks.add_url(page_url, prefer_height=height, auto_download=auto_download)
