"""流式布局、可选视频卡片与鼠标拖拽框选管理器。

支持：
- 在页面空白处或卡片上按住鼠标左键拖拽，实时绘制半透明选框并高亮框内所有视频卡片
- 按住 Ctrl 拖拽/点击可增删选；按住 Shift 点击可连续范围选中
- 点击卡片左上角勾选框快速选中/取消选中
- 点击空白处取消选择；右键菜单快捷操作（详情、加入/移出观看列表、下载、加入解析）
- 拖拽到滚动区边缘时自动平滑滚动
"""
from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from . import parse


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


class _RubberBandOverlay(QWidget):
    """半透明框选矩形覆盖层（不拦截鼠标事件，颜色跟随宿主主题强调色）。"""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self._accent = QColor('#c6613f')
        self.hide()

    def set_accent(self, color_str: str) -> None:
        c = QColor(color_str)
        if c.isValid():
            self._accent = c
            self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        fill = QColor(self._accent)
        fill.setAlpha(42)
        border = QColor(self._accent)
        border.setAlpha(210)
        p.setBrush(fill)
        p.setPen(QPen(border, 1.5))
        p.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 4, 4)


class SelectableVideoCard(QFrame):
    """支持单击打开、勾选框、Ctrl/Shift、框选高亮和快捷按钮的视频卡片。"""

    def __init__(
        self,
        video: parse.HanimeVideo,
        *,
        subtitle_extra: str = '',
        badge_text: str = '',
        in_watchlist: bool = False,
        on_open: Callable[[parse.HanimeVideo], None] | None = None,
        on_toggle_select: Callable[[SelectableVideoCard], None] | None = None,
        on_context_menu: Callable[[SelectableVideoCard, QPoint], None] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.video = video
        self.card_key = f'id:{video.video_id}' if video.video_id else f'url:{video.url}'
        self._selected = False
        self._on_open = on_open
        self._on_toggle_select = on_toggle_select
        self._on_context_menu = on_context_menu

        self.setObjectName('hanimeCard')
        self.setProperty('selected', False)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedWidth(220)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._emit_context_menu)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 10)
        lay.setSpacing(6)

        # 封面区（左上角浮放勾选按钮）
        thumb_wrap = QWidget(self)
        thumb_wrap.setFixedSize(204, 116)
        self.thumb = QLabel('封面加载中…', thumb_wrap)
        self.thumb.setObjectName('hanimeThumb')
        self.thumb.setAlignment(Qt.AlignCenter)
        self.thumb.setGeometry(0, 0, 204, 116)

        self.check_btn = QPushButton('✓', thumb_wrap)
        self.check_btn.setObjectName('hanimeCheckBadge')
        self.check_btn.setProperty('checked_state', False)
        self.check_btn.setFixedSize(24, 24)
        self.check_btn.move(6, 6)
        self.check_btn.setCursor(Qt.PointingHandCursor)
        self.check_btn.setToolTip('选中 / 取消选中')
        self.check_btn.clicked.connect(self._handle_check_click)
        self.check_btn.hide()       # 默认普通浏览模式不显示左上角勾选圆圈

        if badge_text or in_watchlist:
            tag_txt = badge_text or '在列表'
            self.badge = QLabel(tag_txt, thumb_wrap)
            self.badge.setObjectName('hanimeCardBadge')
            self.badge.adjustSize()
            bw = min(130, self.badge.width() + 12)
            self.badge.setFixedWidth(bw)
            self.badge.setAlignment(Qt.AlignCenter)
            self.badge.move(204 - bw - 6, 6)
        else:
            self.badge = None

        lay.addWidget(thumb_wrap)

        title = QLabel(video.title or '未命名视频')
        title.setObjectName('hanimeCardTitle')
        title.setWordWrap(True)
        title.setMaximumHeight(42)
        title.setToolTip(video.title)
        lay.addWidget(title)

        meta_parts = [p for p in (video.duration, video.author, video.views, subtitle_extra) if p]
        if meta_parts:
            meta = QLabel(' · '.join(meta_parts))
            meta.setObjectName('hanimeMeta')
            meta.setWordWrap(False)
            meta.setToolTip(' · '.join(meta_parts))
            lay.addWidget(meta)

        self.footer_layout = QHBoxLayout()
        self.footer_layout.setContentsMargins(0, 2, 0, 0)
        self.footer_layout.setSpacing(4)
        lay.addLayout(self.footer_layout)

    def _handle_check_click(self) -> None:
        if self._on_toggle_select is not None:
            self._on_toggle_select(self)

    def _emit_context_menu(self, pos: QPoint) -> None:
        if self._on_context_menu is not None:
            self._on_context_menu(self, self.mapToGlobal(pos))

    def set_check_visible(self, visible: bool) -> None:
        self.check_btn.setVisible(bool(visible))

    def is_selected(self) -> bool:
        return self._selected

    def set_selected(self, value: bool) -> None:
        val = bool(value)
        if self._selected == val:
            return
        self._selected = val
        self.setProperty('selected', val)
        self.check_btn.setProperty('checked_state', val)
        for w in (self, self.check_btn):
            w.style().unpolish(w)
            w.style().polish(w)
            w.update()

    def trigger_open(self) -> None:
        if self._on_open is not None:
            self._on_open(self.video)


class RubberBandSelector(QObject):
    """挂载在滚动内容容器上的拖拽框选与多选协调器。"""

    selection_changed = Signal()

    def __init__(self, scroll_area: QScrollArea, container: QWidget):
        super().__init__(container)
        self._scroll = scroll_area
        self._container = container
        self._cards: list[SelectableVideoCard] = []
        self._selected_keys: set[str] = set()
        self._anchor_index = -1
        self._selection_mode = False

        self._overlay = _RubberBandOverlay(container)
        self._pressing = False
        self._dragging = False
        self._press_pos = QPoint()
        self._press_card: SelectableVideoCard | None = None
        self._base_selection: set[str] = set()
        self._additive_drag = False
        self._last_global_pos = QPoint()

        self._autoscroll_timer = QTimer(self)
        self._autoscroll_timer.setInterval(30)
        self._autoscroll_timer.timeout.connect(self._auto_scroll_step)

        container.installEventFilter(self)

    def set_accent(self, color_str: str) -> None:
        self._overlay.set_accent(color_str)

    def set_selection_mode(self, enabled: bool) -> None:
        val = bool(enabled)
        if self._selection_mode == val:
            return
        self._selection_mode = val
        self._sync_cards()

    def selection_mode(self) -> bool:
        return self._selection_mode

    def reset_cards(self) -> None:
        self._cancel_drag()
        for card in self._cards:
            if _widget_alive(card):
                self._uninstall_recursive(card)
        self._cards.clear()
        self._selected_keys.clear()
        self._anchor_index = -1
        self.selection_changed.emit()

    def register_card(self, card: SelectableVideoCard) -> None:
        self._cards.append(card)
        self._install_recursive(card)
        card.set_check_visible(self._selection_mode or bool(self._selected_keys))
        if card.card_key in self._selected_keys:
            card.set_selected(True)

    def _install_recursive(self, widget: QWidget) -> None:
        if isinstance(widget, (QPushButton, QComboBox, QLineEdit, QSlider)):
            return
        widget.installEventFilter(self)
        for child in widget.findChildren(QWidget):
            if not isinstance(child, (QPushButton, QComboBox, QLineEdit, QSlider)):
                child.installEventFilter(self)

    def _uninstall_recursive(self, widget: QWidget) -> None:
        try:
            widget.removeEventFilter(self)
            for child in widget.findChildren(QWidget):
                child.removeEventFilter(self)
        except RuntimeError:
            pass

    # ------------------------------------------------------------ 选择操作 API

    def cards(self) -> list[SelectableVideoCard]:
        return [c for c in self._cards if _widget_alive(c)]

    def selected_cards(self) -> list[SelectableVideoCard]:
        out: list[SelectableVideoCard] = []
        seen: set[str] = set()
        for card in self.cards():
            if card.card_key in self._selected_keys and card.card_key not in seen:
                seen.add(card.card_key)
                out.append(card)
        return out

    def selected_videos(self) -> list[parse.HanimeVideo]:
        return [c.video for c in self.selected_cards()]

    def selected_count(self) -> int:
        return len(self.selected_videos())

    def toggle_card(self, card: SelectableVideoCard) -> None:
        cards = self.cards()
        idx = cards.index(card) if card in cards else -1
        if card.card_key in self._selected_keys:
            self._selected_keys.discard(card.card_key)
        else:
            self._selected_keys.add(card.card_key)
            self._selection_mode = True
        self._anchor_index = idx
        self._sync_cards()

    def select_all(self) -> None:
        self._selected_keys = {c.card_key for c in self.cards()}
        if self._selected_keys:
            self._selection_mode = True
        self._sync_cards()

    def invert_selection(self) -> None:
        all_keys = {c.card_key for c in self.cards()}
        self._selected_keys = all_keys - self._selected_keys
        self._sync_cards()

    def clear_selection(self) -> None:
        if not self._selected_keys and not self._selection_mode:
            return
        self._selected_keys.clear()
        self._anchor_index = -1
        self._sync_cards()

    def _select_range(self, target_idx: int) -> None:
        cards = self.cards()
        if not (0 <= target_idx < len(cards)):
            return
        start = self._anchor_index if 0 <= self._anchor_index < len(cards) else target_idx
        lo, hi = min(start, target_idx), max(start, target_idx)
        for i in range(lo, hi + 1):
            self._selected_keys.add(cards[i].card_key)
        if self._selected_keys:
            self._selection_mode = True
        self._sync_cards()

    def _sync_cards(self) -> None:
        show_checks = self._selection_mode or bool(self._selected_keys)
        for card in self.cards():
            card.set_check_visible(show_checks)
            card.set_selected(card.card_key in self._selected_keys)
        self.selection_changed.emit()

    # ------------------------------------------------------------ 框选事件处理

    def _card_for(self, obj: QObject | None) -> SelectableVideoCard | None:
        cur = obj
        while isinstance(cur, QWidget):
            if isinstance(cur, SelectableVideoCard):
                return cur
            if cur is self._container:
                return None
            cur = cur.parentWidget()
        return None

    def _card_rect_in_container(self, card: SelectableVideoCard) -> QRect:
        tl = card.mapTo(self._container, QPoint(0, 0))
        return QRect(tl, card.size())

    def _card_at_pos(self, pos: QPoint) -> SelectableVideoCard | None:
        for card in self.cards():
            if self._card_rect_in_container(card).contains(pos):
                return card
        return None

    def _update_drag_rect(self, cur_pos: QPoint) -> None:
        rect = QRect(self._press_pos, cur_pos).normalized()
        self._overlay.setGeometry(rect)
        self._overlay.raise_()
        if not self._overlay.isVisible():
            self._overlay.show()

        hit_keys: set[str] = set()
        for card in self.cards():
            if rect.intersects(self._card_rect_in_container(card)):
                hit_keys.add(card.card_key)

        if self._additive_drag:
            new_sel = self._base_selection ^ hit_keys
        else:
            new_sel = hit_keys

        if new_sel != self._selected_keys:
            self._selected_keys = new_sel
            self._sync_cards()

    def _auto_scroll_step(self) -> None:
        if not self._dragging:
            self._autoscroll_timer.stop()
            return
        vp = self._scroll.viewport()
        vp_pos = vp.mapFromGlobal(self._last_global_pos)
        bar = self._scroll.verticalScrollBar()
        margin = 36
        delta = 0
        if vp_pos.y() < margin:
            delta = -max(6, (margin - vp_pos.y()) // 2)
        elif vp_pos.y() > vp.height() - margin:
            delta = max(6, (vp_pos.y() - (vp.height() - margin)) // 2)
        if delta:
            bar.setValue(bar.value() + delta)
            cur = self._container.mapFromGlobal(self._last_global_pos)
            self._update_drag_rect(cur)

    def _cancel_drag(self) -> None:
        self._pressing = False
        self._dragging = False
        self._press_card = None
        self._autoscroll_timer.stop()
        if _widget_alive(self._overlay):
            self._overlay.hide()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if not self._cards:
            return False
        etype = event.type()

        if etype == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            if isinstance(obj, (QPushButton, QComboBox, QLineEdit, QSlider)):
                return False
            gpos = event.globalPosition().toPoint()
            pos = self._container.mapFromGlobal(gpos)
            self._pressing = True
            self._dragging = False
            self._press_pos = pos
            self._last_global_pos = gpos
            self._press_card = self._card_for(obj) or self._card_at_pos(pos)
            self._additive_drag = bool(event.modifiers() & Qt.ControlModifier)
            self._base_selection = set(self._selected_keys)
            return True

        if etype == QEvent.MouseMove and self._pressing:
            if not (event.buttons() & Qt.LeftButton):
                self._cancel_drag()
                return False
            gpos = event.globalPosition().toPoint()
            pos = self._container.mapFromGlobal(gpos)
            self._last_global_pos = gpos
            if not self._dragging:
                dist = (pos - self._press_pos).manhattanLength()
                if dist >= max(8, QApplication.startDragDistance()):
                    self._dragging = True
                    self._autoscroll_timer.start()
            if self._dragging:
                self._update_drag_rect(pos)
                return True
            return False

        if etype == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton and self._pressing:
            was_dragging = self._dragging
            press_card = self._press_card
            mods = event.modifiers()
            self._cancel_drag()

            if was_dragging:
                # 框选命中视频后自动开启多选模式，方便继续逐个点击增删选
                if self._selected_keys and not self._selection_mode:
                    self._selection_mode = True
                    self._sync_cards()
                return True

            # 单击行为
            if press_card is None:
                if not (mods & (Qt.ControlModifier | Qt.ShiftModifier)):
                    self._selection_mode = False
                    self.clear_selection()
                return False

            cards = self.cards()
            idx = cards.index(press_card) if press_card in cards else -1
            if mods & Qt.ShiftModifier:
                self._select_range(idx)
                return True
            if (mods & Qt.ControlModifier) or self._selection_mode:
                self.toggle_card(press_card)
                return True
            # 普通模式单击：直接进入视频播放界面
            press_card.trigger_open()
            return True

        return False


def build_card_context_menu(
    parent: QWidget,
    card: SelectableVideoCard,
    *,
    in_watchlist: bool,
    on_open: Callable[[], None],
    on_toggle_select: Callable[[], None],
    on_toggle_watchlist: Callable[[], None],
    on_download: Callable[[], None],
    on_parse: Callable[[], None],
    extra_actions: list[tuple[str, Callable[[], None]]] | None = None,
) -> QMenu:
    menu = QMenu(parent)
    menu.addAction('打开详情并播放', on_open)
    menu.addSeparator()
    menu.addAction('取消选中' if card.is_selected() else '选中此视频', on_toggle_select)
    menu.addAction('移出观看列表' if in_watchlist else '加入观看列表', on_toggle_watchlist)
    menu.addSeparator()
    menu.addAction('直接下载（最高画质）', on_download)
    menu.addAction('加入解析列表', on_parse)
    if extra_actions:
        menu.addSeparator()
        for label, cb in extra_actions:
            menu.addAction(label, cb)
    return menu
