"""缩略图飞入目标小动画（加入观看列表 / 加入下载时的视觉反馈）。

将选中视频的缩略图沿柔和的二次贝塞尔弧线缩小成发光圆点并飞向目标按钮（观看列表或侧栏下载区），
到达时触发脉冲反馈；在无界面测试（offscreen）或窗口未显示时自动跳过动画延时并立即执行回调。
"""
from __future__ import annotations

import os
from typing import Callable

from PySide6.QtCore import QEasingCurve, QPointF, QRect, QRectF, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QWidget

MAX_PARTICLES = 12


def _widget_alive(widget: QWidget | None) -> bool:
    if widget is None:
        return False
    try:
        import shiboken6
        return shiboken6.isValid(widget)
    except Exception:  # noqa: BLE001
        return True


def _animations_enabled(host: QWidget) -> bool:
    if (os.environ.get('QT_QPA_PLATFORM') or '').strip().lower() == 'offscreen':
        return False
    return _widget_alive(host) and host.isVisible() and host.width() > 40 and host.height() > 40


class _FlyParticle(QWidget):
    """单个缩略图飞入粒子：从卡片封面平滑缩小为发光强调色圆点。"""

    def __init__(
        self,
        parent: QWidget,
        start_rect: QRect,
        target_center: QPointF,
        pixmap: QPixmap | None,
        accent: QColor,
        arc_offset_y: float,
    ):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_NoSystemBackground)

        self._pixmap = pixmap if (pixmap is not None and not pixmap.isNull()) else None
        self._accent = QColor(accent) if accent.isValid() else QColor('#c6613f')

        # 初始尺寸控制在较轻巧的比例，避免大面积遮挡
        sw = min(136.0, max(36.0, float(start_rect.width()) * 0.68))
        sh = min(78.0, max(36.0, float(start_rect.height()) * 0.68))
        self._start_w = sw
        self._start_h = sh
        self._end_size = 12.0

        self._p0 = QPointF(start_rect.center())
        self._p2 = QPointF(target_center)
        mid = QPointF((self._p0.x() + self._p2.x()) * 0.5, (self._p0.y() + self._p2.y()) * 0.5)
        self._p1 = QPointF(mid.x(), min(self._p0.y(), self._p2.y()) - arc_offset_y)

        self._t = 0.0
        self._update_geometry(0.0)

    def set_progress(self, t: float) -> None:
        self._t = max(0.0, min(1.0, float(t)))
        self._update_geometry(self._t)
        self.update()

    def _update_geometry(self, t: float) -> None:
        u = 1.0 - t
        # 二次贝塞尔曲线插值
        cx = u * u * self._p0.x() + 2.0 * u * t * self._p1.x() + t * t * self._p2.x()
        cy = u * u * self._p0.y() + 2.0 * u * t * self._p1.y() + t * t * self._p2.y()

        # 先快速收缩成圆点，再飞向目标
        shrink = min(1.0, t / 0.72)
        ease_shrink = 1.0 - (1.0 - shrink) * (1.0 - shrink)
        w = self._start_w + (self._end_size - self._start_w) * ease_shrink
        h = self._start_h + (self._end_size - self._start_h) * ease_shrink
        pad = 6.0
        self.setGeometry(
            int(round(cx - w / 2.0 - pad)),
            int(round(cy - h / 2.0 - pad)),
            int(round(w + pad * 2.0)),
            int(round(h + pad * 2.0)),
        )

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)

        t = self._t
        pad = 6.0
        body = QRectF(pad, pad, max(4.0, self.width() - pad * 2.0), max(4.0, self.height() - pad * 2.0))
        radius = min(body.width(), body.height()) * 0.5
        cur_radius = 8.0 + (radius - 8.0) * min(1.0, t / 0.65)

        # 末尾淡入目标按钮
        overall_alpha = 1.0 if t < 0.85 else max(0.15, (1.0 - t) / 0.15)
        p.setOpacity(overall_alpha)

        # 外圈柔和光晕
        halo = QColor(self._accent)
        halo.setAlpha(int(80 * min(1.0, t * 1.6)))
        p.setPen(Qt.NoPen)
        p.setBrush(halo)
        p.drawRoundedRect(body.adjusted(-2.5, -2.5, 2.5, 2.5), cur_radius + 2.5, cur_radius + 2.5)

        # 缩略图主体（前段清晰显示封面，后段过渡成强调色圆点）
        clip = QPainterPath()
        clip.addRoundedRect(body, cur_radius, cur_radius)

        if self._pixmap is not None and t < 0.78:
            p.save()
            p.setClipPath(clip)
            img_alpha = 1.0 if t < 0.4 else max(0.0, 1.0 - (t - 0.4) / 0.38)
            p.setOpacity(overall_alpha * img_alpha)
            p.drawPixmap(body.toRect(), self._pixmap)
            p.restore()

        dot_alpha = 1.0 if self._pixmap is None else max(0.0, min(1.0, (t - 0.32) / 0.38))
        if dot_alpha > 0.01:
            fill = QColor(self._accent)
            fill.setAlpha(int(245 * dot_alpha))
            p.setOpacity(overall_alpha)
            p.setBrush(fill)
            p.setPen(QPen(QColor('#ffffff'), 1.2))
            p.drawPath(clip)
        else:
            p.setOpacity(overall_alpha)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(self._accent, 1.5))
            p.drawPath(clip)


def pulse_widget(widget: QWidget | None, *, duration_ms: int = 260) -> None:
    """给目标按钮短暂加一个强调高亮属性（hanimePulse），提示粒子到达。"""
    if not _widget_alive(widget):
        return
    widget.setProperty('pulse', True)
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()

    def _clear() -> None:
        if _widget_alive(widget):
            widget.setProperty('pulse', False)
            widget.style().unpolish(widget)
            widget.style().polish(widget)
            widget.update()

    QTimer.singleShot(duration_ms, _clear)


def launch_fly_animation(
    host: QWidget,
    sources: list[tuple[QRect, QPixmap | None]],
    target_pos: QPointF,
    *,
    accent: str = '#c6613f',
    duration_ms: int = 430,
    on_arrive: Callable[[], None] | None = None,
) -> int:
    """发射一组缩略图飞入动画，返回实际发射的粒子数。"""
    if not sources or not _animations_enabled(host):
        if on_arrive is not None:
            on_arrive()
        return 0

    # 超过上限时均匀抽样，避免大量粒子卡顿
    if len(sources) > MAX_PARTICLES:
        step = len(sources) / MAX_PARTICLES
        picked = [sources[int(i * step)] for i in range(MAX_PARTICLES)]
    else:
        picked = list(sources)

    active: list[object] = getattr(host, '_active_fly_anims', None)
    if active is None:
        active = []
        setattr(host, '_active_fly_anims', active)

    accent_color = QColor(accent)
    stagger = min(30, 220 // max(1, len(picked)))
    remaining = [len(picked)]
    arrived_called = [False]

    def _finish_one(particle: _FlyParticle, anim: QVariantAnimation) -> None:
        if anim in active:
            active.remove(anim)
        if _widget_alive(particle):
            particle.hide()
            particle.deleteLater()
        remaining[0] -= 1
        if remaining[0] <= 0 and not arrived_called[0]:
            arrived_called[0] = True
            if on_arrive is not None and _widget_alive(host):
                on_arrive()

    for idx, (rect, pix) in enumerate(picked):
        arc_y = 48.0 + (idx % 4) * 18.0
        particle = _FlyParticle(host, rect, target_pos, pix, accent_color, arc_y)
        anim = QVariantAnimation(host)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setDuration(duration_ms)
        anim.setEasingCurve(QEasingCurve.InOutCubic)
        anim.valueChanged.connect(lambda val, pt=particle: _widget_alive(pt) and pt.set_progress(float(val)))
        anim.finished.connect(lambda pt=particle, an=anim: _finish_one(pt, an))
        active.append(anim)

        def _start(pt: _FlyParticle = particle, an: QVariantAnimation = anim) -> None:
            if not _widget_alive(host) or not _widget_alive(pt):
                _finish_one(pt, an)
                return
            pt.show()
            pt.raise_()
            an.start()

        delay = idx * stagger
        if delay > 0:
            QTimer.singleShot(delay, _start)
        else:
            _start()

    return len(picked)
