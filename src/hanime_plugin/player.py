"""Hanime 插件内置播放器（基于 QOpenGLWidget + libmpv Render API，零额外 Python 依赖）。

采用开源 Qt+mpv 播放器（Haruna / mpvqt / Jellyfin Media Player）通用的 `vo=libmpv` + OpenGL FBO 渲染方案：
- 画面完全由 Qt 原生控件承载，不创建抢占事件的 X11 子窗口，单击暂停/播放、双击全屏、滚轮与快捷键 100% 可靠
- 兼容 X11 与 Wayland，滚动容器内无裁剪撕裂
- 未起播与暂停时在画面正中绘制经典的半透明圆形向右三角形（▶），无多余文字按钮
- 支持自定义 User-Agent / Referer / HTTP 代理、无缝切换清晰度、断点续播、观看列表连播、全屏与 Alt+数字整数倍速
"""
from __future__ import annotations

import ctypes
import locale
import os
import time
from dataclasses import dataclass
from typing import Any, Callable

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QKeyEvent,
    QOpenGLContext,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
    QPolygonF,
)
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from . import parse
from .library import format_time

MPV_FORMAT_STRING = 1
MPV_FORMAT_FLAG = 3
MPV_FORMAT_INT64 = 4
MPV_FORMAT_DOUBLE = 5

MPV_RENDER_PARAM_API_TYPE = 1
MPV_RENDER_PARAM_OPENGL_INIT_PARAMS = 2
MPV_RENDER_PARAM_OPENGL_FBO = 3
MPV_RENDER_PARAM_FLIP_Y = 4

_GET_PROC_ADDR_FN = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p)
_UPDATE_CB_FN = ctypes.CFUNCTYPE(None, ctypes.c_void_p)

_MPV_LIB_NAMES = (
    'libmpv.so.2',
    'libmpv.so.1',
    'libmpv.so',
    'mpv-2.dll',
    'libmpv.2.dylib',
    'libmpv.dylib',
)


class _MpvOpenGLInitParams(ctypes.Structure):
    _fields_ = [
        ('get_proc_address', _GET_PROC_ADDR_FN),
        ('get_proc_address_ctx', ctypes.c_void_p),
    ]


class _MpvOpenGLFbo(ctypes.Structure):
    _fields_ = [
        ('fbo', ctypes.c_int),
        ('w', ctypes.c_int),
        ('h', ctypes.c_int),
        ('internal_format', ctypes.c_int),
    ]


class _MpvRenderParam(ctypes.Structure):
    _fields_ = [
        ('type', ctypes.c_int),
        ('data', ctypes.c_void_p),
    ]


@dataclass(frozen=True)
class PlayerState:
    time_pos: float = 0.0
    duration: float = 0.0
    paused: bool = False
    eof_reached: bool = False
    core_idle: bool = True
    buffering: bool = False
    cache_pct: float = 0.0
    volume: float = 100.0
    muted: bool = False
    speed: float = 1.0


def _load_mpv_library() -> ctypes.CDLL | None:
    for name in _MPV_LIB_NAMES:
        try:
            lib = ctypes.CDLL(name)
            if hasattr(lib, 'mpv_create') and hasattr(lib, 'mpv_render_context_create'):
                return lib
        except OSError:
            continue
    return None


def mpv_available() -> bool:
    if (os.environ.get('QT_QPA_PLATFORM') or '').strip().lower() == 'offscreen':
        return False
    return _load_mpv_library() is not None


class MpvBackend:
    """libmpv C API + Render Context 轻量 ctypes 封装（vo=libmpv）。"""

    def __init__(self, _wid: int = 0):
        lib = _load_mpv_library()
        if lib is None:
            raise RuntimeError('未找到系统 libmpv 动态库')
        self._lib = lib
        self._configure_ctypes(lib)

        # libmpv 要求 LC_NUMERIC 为 C，Qt 初始化可能改动 locale
        try:
            locale.setlocale(locale.LC_NUMERIC, 'C')
        except locale.Error:
            pass

        ctx = lib.mpv_create()
        if not ctx:
            raise RuntimeError('mpv_create 失败')
        self._ctx: int | None = int(ctx)
        self._render_ctx: int | None = None
        self._get_proc_cb: Any = None
        self._update_cb: Any = None

        opts = [
            ('vo', 'libmpv'),
            ('hwdec', 'auto-copy'),
            ('audio-client-name', 'link-downloader-hanime'),
            ('keep-open', 'yes'),
            ('ytdl', 'no'),
            ('osc', 'no'),
            ('input-default-bindings', 'no'),
            ('input-vo-keyboard', 'no'),
            ('cache', 'yes'),
            ('demuxer-max-bytes', '80MiB'),
            ('demuxer-max-back-bytes', '20MiB'),
            ('network-timeout', '20'),
        ]
        for k, v in opts:
            lib.mpv_set_option_string(self._ctx, k.encode('utf-8'), v.encode('utf-8'))

        rc = lib.mpv_initialize(self._ctx)
        if rc < 0:
            self.shutdown()
            raise RuntimeError(f'mpv_initialize 失败（错误码 {rc}）')

    @staticmethod
    def _configure_ctypes(lib: ctypes.CDLL) -> None:
        lib.mpv_create.restype = ctypes.c_void_p
        lib.mpv_set_option_string.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
        lib.mpv_set_option_string.restype = ctypes.c_int
        lib.mpv_set_property_string.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
        lib.mpv_set_property_string.restype = ctypes.c_int
        lib.mpv_set_property.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p]
        lib.mpv_set_property.restype = ctypes.c_int
        lib.mpv_get_property.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p]
        lib.mpv_get_property.restype = ctypes.c_int
        lib.mpv_initialize.argtypes = [ctypes.c_void_p]
        lib.mpv_initialize.restype = ctypes.c_int
        lib.mpv_command.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_char_p)]
        lib.mpv_command.restype = ctypes.c_int
        lib.mpv_terminate_destroy.argtypes = [ctypes.c_void_p]
        lib.mpv_terminate_destroy.restype = None

        lib.mpv_render_context_create.argtypes = [
            ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.POINTER(_MpvRenderParam)
        ]
        lib.mpv_render_context_create.restype = ctypes.c_int
        lib.mpv_render_context_set_update_callback.argtypes = [ctypes.c_void_p, _UPDATE_CB_FN, ctypes.c_void_p]
        lib.mpv_render_context_set_update_callback.restype = None
        lib.mpv_render_context_render.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MpvRenderParam)]
        lib.mpv_render_context_render.restype = ctypes.c_int
        lib.mpv_render_context_free.argtypes = [ctypes.c_void_p]
        lib.mpv_render_context_free.restype = None

    # ------------------------------------------------------------ OpenGL Render Context

    def attach_gl(self, get_proc_address: Callable[[bytes], int], on_update: Callable[[], None]) -> bool:
        if not self._ctx:
            return False
        self.detach_gl()

        def _proc(_ctx: Any, name: bytes) -> int:
            return int(get_proc_address(name) or 0)

        def _upd(_ctx: Any) -> None:
            on_update()

        self._get_proc_cb = _GET_PROC_ADDR_FN(_proc)
        self._update_cb = _UPDATE_CB_FN(_upd)
        init_p = _MpvOpenGLInitParams(self._get_proc_cb, None)
        api_str = ctypes.create_string_buffer(b'opengl')
        params = (_MpvRenderParam * 3)(
            _MpvRenderParam(MPV_RENDER_PARAM_API_TYPE, ctypes.cast(api_str, ctypes.c_void_p)),
            _MpvRenderParam(MPV_RENDER_PARAM_OPENGL_INIT_PARAMS, ctypes.cast(ctypes.byref(init_p), ctypes.c_void_p)),
            _MpvRenderParam(0, None),
        )
        out = ctypes.c_void_p()
        rc = self._lib.mpv_render_context_create(ctypes.byref(out), self._ctx, params)
        if rc < 0 or not out.value:
            return False
        self._render_ctx = int(out.value)
        self._lib.mpv_render_context_set_update_callback(self._render_ctx, self._update_cb, None)
        return True

    def render_gl(self, fbo_id: int, width: int, height: int) -> None:
        if not self._render_ctx:
            return
        fbo = _MpvOpenGLFbo(int(fbo_id), max(1, int(width)), max(1, int(height)), 0)
        flip = ctypes.c_int(1)
        params = (_MpvRenderParam * 3)(
            _MpvRenderParam(MPV_RENDER_PARAM_OPENGL_FBO, ctypes.cast(ctypes.byref(fbo), ctypes.c_void_p)),
            _MpvRenderParam(MPV_RENDER_PARAM_FLIP_Y, ctypes.cast(ctypes.byref(flip), ctypes.c_void_p)),
            _MpvRenderParam(0, None),
        )
        self._lib.mpv_render_context_render(self._render_ctx, params)

    def detach_gl(self) -> None:
        rctx = self._render_ctx
        self._render_ctx = None
        if rctx:
            try:
                self._lib.mpv_render_context_free(rctx)
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------ 播放控制

    def _cmd(self, *args: str) -> int:
        if not self._ctx:
            return -1
        arr = (ctypes.c_char_p * (len(args) + 1))(*(a.encode('utf-8') for a in args), None)
        return int(self._lib.mpv_command(self._ctx, arr))

    def _set_str(self, name: str, value: str) -> int:
        if not self._ctx:
            return -1
        return int(self._lib.mpv_set_property_string(self._ctx, name.encode('utf-8'), value.encode('utf-8')))

    def _set_flag(self, name: str, value: bool) -> int:
        if not self._ctx:
            return -1
        flag = ctypes.c_int(1 if value else 0)
        return int(self._lib.mpv_set_property(self._ctx, name.encode('utf-8'), MPV_FORMAT_FLAG, ctypes.byref(flag)))

    def _set_double(self, name: str, value: float) -> int:
        if not self._ctx:
            return -1
        val = ctypes.c_double(float(value))
        return int(self._lib.mpv_set_property(self._ctx, name.encode('utf-8'), MPV_FORMAT_DOUBLE, ctypes.byref(val)))

    def _get_double(self, name: str, default: float = 0.0) -> float:
        if not self._ctx:
            return default
        val = ctypes.c_double(default)
        rc = self._lib.mpv_get_property(self._ctx, name.encode('utf-8'), MPV_FORMAT_DOUBLE, ctypes.byref(val))
        return float(val.value) if rc == 0 else default

    def _get_flag(self, name: str, default: bool = False) -> bool:
        if not self._ctx:
            return default
        val = ctypes.c_int(1 if default else 0)
        rc = self._lib.mpv_get_property(self._ctx, name.encode('utf-8'), MPV_FORMAT_FLAG, ctypes.byref(val))
        return bool(val.value) if rc == 0 else default

    def load(
        self,
        url: str,
        *,
        user_agent: str = '',
        referer: str = '',
        proxy: str = '',
        start_sec: float = 0.0,
        paused: bool = False,
    ) -> None:
        if not self._ctx:
            return
        if user_agent:
            self._set_str('user-agent', user_agent)
        if referer:
            self._set_str('referrer', referer)
        clean_proxy = (proxy or '').strip().rstrip('/')
        if clean_proxy.lower().startswith(('http://', 'https://')):
            self._set_str('http-proxy', clean_proxy)
        else:
            self._set_str('http-proxy', '')
        self._set_str('start', f'+{start_sec:.1f}' if start_sec >= 1.0 else 'none')
        self._set_flag('pause', paused)
        self._cmd('loadfile', url, 'replace')

    def set_paused(self, paused: bool) -> None:
        self._set_flag('pause', paused)

    def toggle_pause(self) -> None:
        self._cmd('cycle', 'pause')

    def stop(self) -> None:
        self._cmd('stop')

    def seek_absolute(self, seconds: float) -> None:
        self._cmd('seek', f'{max(0.0, float(seconds)):.2f}', 'absolute')

    def seek_relative(self, delta: float) -> None:
        self._cmd('seek', f'{float(delta):.2f}', 'relative')

    def set_volume(self, volume: float) -> None:
        self._set_double('volume', max(0.0, min(130.0, float(volume))))

    def set_muted(self, muted: bool) -> None:
        self._set_flag('mute', muted)
        if not muted:
            self._set_flag('ao-mute', False)

    def ensure_audio_active(self) -> None:
        """若系统音频流（PipeWire/PulseAudio）被历史记忆静音或音量归零，自动解除以便正常发声。"""
        if not self._ctx:
            return
        if self._get_flag('ao-mute', False):
            self._set_flag('ao-mute', False)
        ao_vol = self._get_double('ao-volume', -1.0)
        if 0.0 <= ao_vol < 1.0:
            self._set_double('ao-volume', 100.0)

    def set_speed(self, speed: float) -> None:
        self._set_double('speed', max(0.25, min(10.0, float(speed))))

    def poll_state(self) -> PlayerState:
        if not self._ctx:
            return PlayerState()
        return PlayerState(
            time_pos=max(0.0, self._get_double('time-pos', 0.0)),
            duration=max(0.0, self._get_double('duration', 0.0)),
            paused=self._get_flag('pause', False),
            eof_reached=self._get_flag('eof-reached', False),
            core_idle=self._get_flag('core-idle', True),
            buffering=self._get_flag('paused-for-cache', False),
            cache_pct=self._get_double('cache-buffering-state', 0.0),
            volume=self._get_double('volume', 100.0),
            muted=self._get_flag('mute', False),
            speed=self._get_double('speed', 1.0),
        )

    def shutdown(self) -> None:
        self.detach_gl()
        ctx = self._ctx
        self._ctx = None
        if ctx:
            try:
                self._lib.mpv_terminate_destroy(ctx)
            except Exception:  # noqa: BLE001
                pass


class _ClickSlider(QSlider):
    """支持直接点击定位和拖拽平滑定位的进度条/音量条。"""

    jumped = Signal(int)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self.width() > 0:
            val = QStyle.sliderValueFromPosition(
                self.minimum(), self.maximum(), int(event.position().x()), self.width()
            )
            self.setValue(val)
            self.jumped.emit(val)
        super().mousePressEvent(event)


class _CanvasOverlay(QWidget):
    """画布覆盖层：未起播时画封面 + 居中经典 ▶ 三角形；暂停时在画面上画 ▶；切倍速时短暂显示 OSD。"""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_NoSystemBackground)

        self._poster: QPixmap | None = None
        self._show_poster = True
        self._show_play_icon = True
        self._osd_text = ''
        self._osd_timer = QTimer(self)
        self._osd_timer.setSingleShot(True)
        self._osd_timer.timeout.connect(self._clear_osd)

    def set_poster(self, pix: QPixmap | None) -> None:
        self._poster = pix if (pix is not None and not pix.isNull()) else None
        self.update()

    def set_visual_state(self, *, show_poster: bool, show_play_icon: bool) -> None:
        if self._show_poster == show_poster and self._show_play_icon == show_play_icon:
            return
        self._show_poster = show_poster
        self._show_play_icon = show_play_icon
        self.update()

    def flash_osd(self, text: str, duration_ms: int = 1200) -> None:
        self._osd_text = text
        self._osd_timer.start(duration_ms)
        self.update()

    def _clear_osd(self) -> None:
        self._osd_text = ''
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        w, h = self.width(), self.height()
        if w <= 0 or h <= 0:
            return

        # 未起播时绘制暗底 + 居中封面图
        if self._show_poster:
            p.fillRect(self.rect(), QColor('#0d0d0d'))
            if self._poster is not None:
                scaled = self._poster.scaled(w, h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                x = (w - scaled.width()) // 2
                y = (h - scaled.height()) // 2
                p.drawPixmap(x, y, scaled)
                # 轻度暗角提升中央播放三角形对比度
                p.fillRect(self.rect(), QColor(0, 0, 0, 56))

        # 经典居中圆形向右三角形（▶）
        if self._show_play_icon:
            r = min(34.0, max(24.0, min(w, h) * 0.085))
            cx, cy = w * 0.5, h * 0.5
            circle = QRectF(cx - r, cy - r, r * 2.0, r * 2.0)

            p.setBrush(QColor(15, 15, 15, 168))
            p.setPen(QPen(QColor(255, 255, 255, 195), 2.0))
            p.drawEllipse(circle)

            # 视觉居中偏移（向右微偏 2px，符合三角形重心视觉）
            tri_r = r * 0.42
            ox = cx + r * 0.08
            poly = QPolygonF([
                QPointF(ox - tri_r * 0.72, cy - tri_r * 0.92),
                QPointF(ox - tri_r * 0.72, cy + tri_r * 0.92),
                QPointF(ox + tri_r * 1.05, cy),
            ])
            path = QPainterPath()
            path.addPolygon(poly)
            path.closeSubpath()
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 240))
            p.drawPath(path)

        # 倍速/状态短暂 OSD 提示
        if self._osd_text:
            font = QFont(self.font())
            font.setPointSize(14)
            font.setBold(True)
            p.setFont(font)
            fm = p.fontMetrics()
            tw = fm.horizontalAdvance(self._osd_text)
            th = fm.height()
            box_w = tw + 28
            box_h = th + 14
            box = QRectF((w - box_w) * 0.5, 22.0, box_w, box_h)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(18, 18, 18, 188))
            p.drawRoundedRect(box, 10.0, 10.0)
            p.setPen(QColor('#ffffff'))
            p.drawText(box, Qt.AlignCenter, self._osd_text)


class _VideoSurface(QOpenGLWidget):
    """基于 QOpenGLWidget 的视频画布：Qt 原生接收所有鼠标/键盘事件，彻底解决 X11 吃点击问题。"""

    clicked = Signal()
    double_clicked = Signal()
    _frame_ready = Signal()

    def __init__(self, key_handler: Callable[[QKeyEvent], bool], parent: QWidget | None = None):
        super().__init__(parent)
        self._key_handler = key_handler
        self._backend: Any = None
        self._gl_ready = False
        self._connected_gl_ctx: Any = None
        self.setMinimumHeight(360)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)

        self.overlay = _CanvasOverlay(self)
        self._frame_ready.connect(self.update, Qt.QueuedConnection)

        # 单击延迟 220ms 触发，若期间收到双击则取消单击，避免双击全屏时误暂停
        self._click_timer = QTimer(self)
        self._click_timer.setSingleShot(True)
        self._click_timer.setInterval(220)
        self._click_timer.timeout.connect(self.clicked.emit)

    def set_backend(self, backend: Any) -> None:
        if self._backend is backend:
            return
        self.detach_backend()
        self._backend = backend
        if self._gl_ready and backend is not None and hasattr(backend, 'attach_gl'):
            self.makeCurrent()
            self._attach_gl_current()
            self.doneCurrent()
            self.update()

    def detach_backend(self) -> None:
        if self._backend is not None and hasattr(self._backend, 'detach_gl'):
            if self._gl_ready and self.context() is not None:
                try:
                    self.makeCurrent()
                    self._backend.detach_gl()
                    self.doneCurrent()
                except Exception:  # noqa: BLE001
                    self._backend.detach_gl()
            else:
                self._backend.detach_gl()
        self._backend = None

    def _attach_gl_current(self) -> None:
        if self._backend is None or not hasattr(self._backend, 'attach_gl'):
            return

        def _get_proc(name: bytes) -> int:
            glctx = QOpenGLContext.currentContext()
            if glctx is None:
                return 0
            return int(glctx.getProcAddress(name))

        self._backend.attach_gl(_get_proc, self._frame_ready.emit)

    def initializeGL(self) -> None:
        self._gl_ready = True
        glctx = self.context()
        if glctx is not None and glctx is not self._connected_gl_ctx:
            self._connected_gl_ctx = glctx
            glctx.aboutToBeDestroyed.connect(self._on_gl_about_to_destroy)
        if self._backend is not None and hasattr(self._backend, 'attach_gl'):
            self._attach_gl_current()

    def _on_gl_about_to_destroy(self) -> None:
        if self._backend is not None and hasattr(self._backend, 'detach_gl'):
            try:
                self.makeCurrent()
                self._backend.detach_gl()
                self.doneCurrent()
            except Exception:  # noqa: BLE001
                self._backend.detach_gl()
        self._connected_gl_ctx = None
        self._gl_ready = False

    def paintGL(self) -> None:
        if self._backend is not None and hasattr(self._backend, 'render_gl'):
            dpr = self.devicePixelRatioF()
            w = max(1, int(round(self.width() * dpr)))
            h = max(1, int(round(self.height() * dpr)))
            self._backend.render_gl(int(self.defaultFramebufferObject()), w, h)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.overlay.setGeometry(self.rect())
        self.overlay.raise_()

    def mousePressEvent(self, event) -> None:
        self.setFocus()
        if event.button() == Qt.LeftButton:
            self._click_timer.start()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._click_timer.stop()
            self.double_clicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self._key_handler(event):
            event.accept()
            return
        super().keyPressEvent(event)


class _FullscreenHostFilter(QObject):
    """全屏期间挂载在宿主顶层窗口上的事件过滤器：同步铺满尺寸并响应 Esc/快捷键。

    始终停留在同一个顶层窗口内全屏，避免重挂 QOpenGLWidget 销毁 OpenGL 上下文导致黑屏。
    """

    def __init__(
        self,
        host_win: QWidget,
        inner: QWidget,
        on_exit: Callable[[], None],
        key_handler: Callable[[QKeyEvent], bool],
    ):
        super().__init__(host_win)
        self._host_win = host_win
        self._inner = inner
        self._on_exit = on_exit
        self._key_handler = key_handler

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if obj is self._host_win:
            etype = event.type()
            if etype in (QEvent.Resize, QEvent.WindowStateChange):
                self._inner.setGeometry(self._host_win.rect())
                self._inner.raise_()
            elif etype == QEvent.KeyPress:
                if event.key() == Qt.Key_Escape:
                    self._on_exit()
                    return True
                if self._key_handler(event):
                    return True
        return False


class EmbeddedPlayerWidget(QFrame):
    """内置播放器组件：QOpenGLWidget 视频画面 + 居中播放三角 + 控制栏 + 全屏 + 快捷键。"""

    progress_updated = Signal(float, float, str)   # position, duration, quality_label
    playback_finished = Signal()
    quality_changed = Signal(object)               # HanimeSource
    external_requested = Signal(str)               # source_url
    prev_requested = Signal()
    next_requested = Signal()

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        backend_factory: Callable[[int], Any] | None = None,
    ):
        super().__init__(parent)
        self.setObjectName('hanimePlayerBox')
        self.setFocusPolicy(Qt.StrongFocus)

        self._backend_factory = backend_factory
        self._backend: Any = None
        self._backend_error = ''
        self._sources: list[parse.HanimeSource] = []
        self._current_source: parse.HanimeSource | None = None
        self._page_url = ''
        self._user_agent = ''
        self._proxy = ''
        self._duration = 0.0
        self._position = 0.0
        self._pending_start_sec = 0.0
        self._last_reported_pos = -10.0
        self._seeking = False
        self._eof_emitted = False
        self._fullscreen = False
        self._fs_host: QWidget | None = None
        self._fs_filter: _FullscreenHostFilter | None = None
        self._fs_prev_state: Qt.WindowStates = Qt.WindowNoState
        self._audio_checked = False
        self._volume = 100
        self._muted = False
        self._speed = 1.0
        self._loaded = False
        self._osd_until = 0.0
        self._osd_text = ''

        self._build_ui()

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(250)
        self._poll_timer.timeout.connect(self._poll)

    # ------------------------------------------------------------ UI 构造

    def _build_ui(self) -> None:
        self._outer_layout = QVBoxLayout(self)
        self._outer_layout.setContentsMargins(0, 0, 0, 0)
        self._outer_layout.setSpacing(0)

        self._inner = QWidget(self)
        il = QVBoxLayout(self._inner)
        il.setContentsMargins(0, 0, 0, 0)
        il.setSpacing(0)

        # 单一原生 Qt 视频画布（内置封面与居中 ▶ 覆盖层）
        self._surface = _VideoSurface(self.handle_key_event, self._inner)
        self._surface.clicked.connect(self.toggle_pause)
        self._surface.double_clicked.connect(self.toggle_fullscreen)
        il.addWidget(self._surface, 1)

        self._fallback_banner = QLabel('')
        self._fallback_banner.setObjectName('hanimeSub')
        self._fallback_banner.setAlignment(Qt.AlignCenter)
        self._fallback_banner.setWordWrap(True)
        self._fallback_banner.setMinimumHeight(80)
        self._fallback_banner.hide()
        il.addWidget(self._fallback_banner)

        # 断点续播提示条
        self._resume_bar = QFrame(self._inner)
        self._resume_bar.setObjectName('hanimeSubBar')
        rbl = QHBoxLayout(self._resume_bar)
        rbl.setContentsMargins(12, 6, 12, 6)
        rbl.setSpacing(8)
        self._resume_label = QLabel('')
        self._resume_label.setObjectName('hanimeMeta')
        rbl.addWidget(self._resume_label)
        rbl.addStretch(1)
        restart_btn = QPushButton('从头播放')
        restart_btn.setObjectName('hanimeBtn')
        restart_btn.clicked.connect(self._restart_from_zero)
        rbl.addWidget(restart_btn)
        close_hint = QPushButton('知道了')
        close_hint.setObjectName('hanimeBtn')
        close_hint.clicked.connect(self._resume_bar.hide)
        rbl.addWidget(close_hint)
        self._resume_bar.hide()
        il.addWidget(self._resume_bar)

        # 控制栏
        ctrl = QFrame(self._inner)
        ctrl.setObjectName('hanimePlayerControls')
        cl = QVBoxLayout(ctrl)
        cl.setContentsMargins(12, 8, 12, 10)
        cl.setSpacing(6)

        # 进度条行
        seek_row = QHBoxLayout()
        seek_row.setSpacing(10)
        self._seek_slider = _ClickSlider(Qt.Horizontal)
        self._seek_slider.setRange(0, 1000)
        self._seek_slider.setValue(0)
        self._seek_slider.sliderPressed.connect(self._on_seek_press)
        self._seek_slider.sliderReleased.connect(self._on_seek_release)
        self._seek_slider.sliderMoved.connect(self._on_seek_move)
        self._seek_slider.jumped.connect(self._on_seek_jump)
        seek_row.addWidget(self._seek_slider, 1)

        self._time_label = QLabel('00:00 / 00:00')
        self._time_label.setObjectName('hanimeMeta')
        self._time_label.setMinimumWidth(116)
        self._time_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        seek_row.addWidget(self._time_label)
        cl.addLayout(seek_row)

        # 按钮行
        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)

        self._prev_btn = QPushButton('⏮ 上一个')
        self._prev_btn.setObjectName('hanimeBtn')
        self._prev_btn.clicked.connect(self.prev_requested.emit)
        self._prev_btn.hide()
        btn_row.addWidget(self._prev_btn)

        self._play_btn = QPushButton('▶ 播放')
        self._play_btn.setObjectName('hanimePrimaryBtn')
        self._play_btn.setMinimumWidth(78)
        self._play_btn.clicked.connect(self.toggle_pause)
        btn_row.addWidget(self._play_btn)

        self._next_btn = QPushButton('下一个 ⏭')
        self._next_btn.setObjectName('hanimeBtn')
        self._next_btn.clicked.connect(self.next_requested.emit)
        self._next_btn.hide()
        btn_row.addWidget(self._next_btn)

        self._status_label = QLabel('')
        self._status_label.setObjectName('hanimeMeta')
        btn_row.addWidget(self._status_label)

        btn_row.addStretch(1)

        # 清晰度选择
        self._quality_combo = QComboBox()
        self._quality_combo.setMinimumWidth(84)
        self._quality_combo.activated.connect(self._on_quality_selected)
        btn_row.addWidget(self._quality_combo)

        # 倍速（支持 Alt+1..9 快捷切换整数倍速）
        self._speed_combo = QComboBox()
        self._speed_combo.setToolTip('倍速（快捷键 Alt+1~9 切换整数倍速，Alt+0 恢复 1x）')
        for spd in (0.75, 1.0, 1.25, 1.5, 2.0, 3.0, 4.0):
            self._speed_combo.addItem(f'{spd:g}x', spd)
        self._speed_combo.setCurrentIndex(1)
        self._speed_combo.activated.connect(self._on_speed_selected)
        btn_row.addWidget(self._speed_combo)

        # 音量
        self._mute_btn = QPushButton('音量')
        self._mute_btn.setObjectName('hanimeBtn')
        self._mute_btn.clicked.connect(self.toggle_mute)
        btn_row.addWidget(self._mute_btn)

        self._vol_slider = _ClickSlider(Qt.Horizontal)
        self._vol_slider.setRange(0, 100)
        self._vol_slider.setValue(100)
        self._vol_slider.setFixedWidth(84)
        self._vol_slider.valueChanged.connect(self._on_volume_changed)
        btn_row.addWidget(self._vol_slider)

        # 全屏
        self._fs_btn = QPushButton('全屏')
        self._fs_btn.setObjectName('hanimeBtn')
        self._fs_btn.clicked.connect(self.toggle_fullscreen)
        btn_row.addWidget(self._fs_btn)

        # 外部打开
        self._ext_btn = QPushButton('外部播放')
        self._ext_btn.setObjectName('hanimeBtn')
        self._ext_btn.clicked.connect(self._on_external_click)
        btn_row.addWidget(self._ext_btn)

        cl.addLayout(btn_row)
        il.addWidget(ctrl)
        self._outer_layout.addWidget(self._inner)

    # ------------------------------------------------------------ 后端初始化与控制

    def _ensure_backend(self) -> Any:
        if self._backend is not None:
            return self._backend
        if self._backend_error:
            return None
        try:
            if self._backend_factory is not None:
                self._backend = self._backend_factory(0)
            elif mpv_available():
                self._backend = MpvBackend()
            else:
                self._backend_error = '当前环境不可用内置播放（未检测到 libmpv 或处于无界面模式），可使用「外部播放」。'
                self._show_fallback(self._backend_error)
                return None
            self._surface.set_backend(self._backend)
            self._backend.set_volume(self._volume)
            self._backend.set_muted(self._muted)
            self._backend.set_speed(self._speed)
            return self._backend
        except Exception as e:  # noqa: BLE001
            self._backend_error = f'内置播放器初始化失败：{e}。可使用「外部播放」。'
            self._show_fallback(self._backend_error)
            return None

    def _show_fallback(self, msg: str) -> None:
        self._surface.hide()
        self._fallback_banner.setText(msg)
        self._fallback_banner.show()

    def set_poster_pixmap(self, pix: QPixmap | None) -> None:
        self._surface.overlay.set_poster(pix)

    def set_playlist_nav(self, *, visible: bool, has_prev: bool = False, has_next: bool = False) -> None:
        self._prev_btn.setVisible(visible)
        self._next_btn.setVisible(visible)
        self._prev_btn.setEnabled(has_prev)
        self._next_btn.setEnabled(has_next)

    def load_video(
        self,
        sources: list[parse.HanimeSource] | tuple[parse.HanimeSource, ...],
        *,
        page_url: str,
        user_agent: str = '',
        proxy: str = '',
        prefer_quality: str = '',
        start_sec: float = 0.0,
        autoplay: bool = False,
    ) -> parse.HanimeSource | None:
        self._sources = list(sources)
        self._page_url = page_url
        self._user_agent = user_agent
        self._proxy = proxy
        self._duration = 0.0
        self._position = max(0.0, float(start_sec or 0.0))
        self._pending_start_sec = self._position
        self._last_reported_pos = -10.0
        self._eof_emitted = False
        self._loaded = False
        self._surface.overlay.set_poster(None)

        self._quality_combo.blockSignals(True)
        self._quality_combo.clear()
        chosen_idx = 0
        for idx, src in enumerate(self._sources):
            self._quality_combo.addItem(src.label, src)
            if prefer_quality and src.label == prefer_quality:
                chosen_idx = idx
        if self._sources:
            self._quality_combo.setCurrentIndex(chosen_idx)
            self._current_source = self._sources[chosen_idx]
        else:
            self._current_source = None
        self._quality_combo.blockSignals(False)

        if self._current_source is None:
            self.stop()
            return None

        if start_sec >= 5.0:
            self._resume_label.setText(f'将从上次观看位置 {format_time(start_sec)} 继续播放')
            self._resume_bar.show()
        else:
            self._resume_bar.hide()

        if autoplay:
            self.start_playback()
        else:
            self._poll_timer.stop()
            if self._backend is not None:
                self._backend.stop()
            self._fallback_banner.hide()
            self._surface.show()
            self._surface.overlay.set_visual_state(show_poster=True, show_play_icon=True)
            self._seek_slider.setValue(0)
            self._time_label.setText(f'{format_time(self._pending_start_sec)} / 00:00')
            self._play_btn.setText('▶ 播放')
            self._status_label.setText('')
        return self._current_source

    def start_playback(self) -> None:
        """用户点击画面/播放按钮开始播放（或连播自动触发）。"""
        if self._current_source is None:
            return
        if self._loaded:
            self.toggle_pause()
            return
        self._surface.show()
        self._surface.overlay.set_visual_state(show_poster=False, show_play_icon=False)
        self._start_stream(self._current_source, start_sec=self._pending_start_sec, paused=False)
        self._surface.setFocus()

    def select_source(self, source: parse.HanimeSource, *, keep_position: bool = True) -> None:
        idx = next((i for i, s in enumerate(self._sources) if s.url == source.url), -1)
        if idx >= 0:
            self._quality_combo.setCurrentIndex(idx)
        pos = self._position if keep_position else 0.0
        self._current_source = source
        self._pending_start_sec = pos
        self._surface.show()
        self._surface.overlay.set_visual_state(show_poster=False, show_play_icon=False)
        self._start_stream(source, start_sec=pos, paused=False)
        self.quality_changed.emit(source)

    def _start_stream(self, source: parse.HanimeSource, *, start_sec: float = 0.0, paused: bool = False) -> None:
        backend = self._ensure_backend()
        self._eof_emitted = False
        self._seek_slider.setValue(0)
        self._time_label.setText(f'{format_time(start_sec)} / 00:00')
        if backend is None:
            self._status_label.setText('外部播放模式')
            self._play_btn.setText('▶ 播放')
            return
        self._loaded = True
        self._audio_checked = False
        is_local = bool(source.url and (source.url.startswith(('file://', '/')) or os.path.exists(source.url)))
        self._status_label.setText('本地加载中…' if is_local else '缓冲中…')
        self._play_btn.setText('▶ 播放' if paused else '⏸ 暂停')
        self._surface.overlay.set_visual_state(show_poster=False, show_play_icon=paused)
        backend.load(
            source.url,
            user_agent='' if is_local else self._user_agent,
            referer='' if is_local else self._page_url,
            proxy='' if is_local else self._proxy,
            start_sec=start_sec,
            paused=paused,
        )
        if not self._poll_timer.isActive():
            self._poll_timer.start()

    def current_source(self) -> parse.HanimeSource | None:
        return self._current_source

    def current_position(self) -> tuple[float, float]:
        return self._position, self._duration

    def is_playing_started(self) -> bool:
        return self._loaded

    def toggle_pause(self) -> None:
        if not self._loaded:
            self.start_playback()
            return
        if self._backend is None:
            if self._current_source is not None:
                self._start_stream(self._current_source, start_sec=self._position, paused=False)
            return
        if self._eof_emitted:
            self._eof_emitted = False
            self._backend.seek_absolute(0.0)
            self._backend.set_paused(False)
            self._play_btn.setText('⏸ 暂停')
            self._surface.overlay.set_visual_state(show_poster=False, show_play_icon=False)
            return
        self._backend.toggle_pause()
        self._poll()

    def stop(self, *, emit_progress: bool = True) -> None:
        self._poll_timer.stop()
        if emit_progress and self._loaded and self._position > 0.0:
            label = self._current_source.label if self._current_source else ''
            self.progress_updated.emit(self._position, self._duration, label)
        self._loaded = False
        if self._fullscreen:
            self.exit_fullscreen()
        if self._backend is not None:
            self._backend.stop()
        self._surface.overlay.set_visual_state(show_poster=True, show_play_icon=True)
        self._play_btn.setText('▶ 播放')
        self._status_label.setText('')

    def shutdown(self) -> None:
        self.stop(emit_progress=False)
        self._surface.detach_backend()
        if self._backend is not None:
            self._backend.shutdown()
            self._backend = None

    # ------------------------------------------------------------ 交互槽函数

    def _restart_from_zero(self) -> None:
        self._resume_bar.hide()
        self._position = 0.0
        self._pending_start_sec = 0.0
        if self._loaded and self._backend is not None:
            self._backend.seek_absolute(0.0)
            self._backend.set_paused(False)
            self._surface.overlay.set_visual_state(show_poster=False, show_play_icon=False)
        elif self._current_source is not None:
            self.start_playback()

    def _on_quality_selected(self, idx: int) -> None:
        src = self._quality_combo.itemData(idx)
        if src is not None and (self._current_source is None or src.url != self._current_source.url):
            if self._loaded:
                self.select_source(src, keep_position=True)
            else:
                self._current_source = src
                self.quality_changed.emit(src)

    def set_speed(self, speed: float, *, show_hint: bool = False) -> None:
        spd = max(0.25, min(10.0, float(speed)))
        self._speed = spd
        if self._backend is not None:
            self._backend.set_speed(spd)
        idx = next(
            (i for i in range(self._speed_combo.count()) if abs(float(self._speed_combo.itemData(i) or 0) - spd) < 1e-3),
            -1,
        )
        self._speed_combo.blockSignals(True)
        if idx < 0:
            self._speed_combo.addItem(f'{spd:g}x', spd)
            idx = self._speed_combo.count() - 1
        self._speed_combo.setCurrentIndex(idx)
        self._speed_combo.blockSignals(False)
        if show_hint:
            self._osd_text = f'倍速 {spd:g}x'
            self._osd_until = time.monotonic() + 1.5
            self._status_label.setText(self._osd_text)
            self._surface.overlay.flash_osd(f'{spd:g}x')

    def _on_speed_selected(self, idx: int) -> None:
        spd = float(self._speed_combo.itemData(idx) or 1.0)
        self.set_speed(spd, show_hint=True)

    def toggle_mute(self) -> None:
        self._muted = not self._muted
        self._mute_btn.setText('已静音' if self._muted else '音量')
        if self._backend is not None:
            self._backend.set_muted(self._muted)

    def _on_volume_changed(self, value: int) -> None:
        self._volume = int(value)
        if self._backend is not None:
            self._backend.set_volume(self._volume)
        if self._muted and value > 0:
            self._muted = False
            self._mute_btn.setText('音量')
            if self._backend is not None:
                self._backend.set_muted(False)

    def _on_seek_press(self) -> None:
        self._seeking = True

    def _on_seek_move(self, val: int) -> None:
        if self._duration > 0:
            sec = self._duration * (val / 1000.0)
            self._time_label.setText(f'{format_time(sec)} / {format_time(self._duration)}')

    def _on_seek_release(self) -> None:
        self._seeking = False
        self._commit_seek(self._seek_slider.value())

    def _on_seek_jump(self, val: int) -> None:
        self._commit_seek(val)

    def _commit_seek(self, val: int) -> None:
        if self._duration <= 0 or self._backend is None:
            return
        target = self._duration * (val / 1000.0)
        self._position = target
        self._eof_emitted = False
        self._backend.seek_absolute(target)

    def _on_external_click(self) -> None:
        if self._current_source is not None:
            self.external_requested.emit(self._current_source.url)

    # ------------------------------------------------------------ 全屏与快捷键

    def toggle_fullscreen(self) -> None:
        if self._fullscreen:
            self.exit_fullscreen()
        else:
            self.enter_fullscreen()

    def enter_fullscreen(self) -> None:
        if self._fullscreen:
            return
        top = self.window()
        if top is None:
            return
        self._fullscreen = True
        self._fs_host = top
        self._fs_prev_state = top.windowState()
        self._fs_btn.setText('退出全屏')

        self._outer_layout.removeWidget(self._inner)
        self._inner.setParent(top)
        self._inner.setGeometry(top.rect())
        self._inner.show()
        self._inner.raise_()

        self._fs_filter = _FullscreenHostFilter(top, self._inner, self.exit_fullscreen, self.handle_key_event)
        top.installEventFilter(self._fs_filter)
        top.showFullScreen()
        self._inner.setGeometry(top.rect())
        self._inner.raise_()
        self._surface.setFocus()

    def exit_fullscreen(self) -> None:
        if not self._fullscreen:
            return
        self._fullscreen = False
        self._fs_btn.setText('全屏')
        top = self._fs_host
        self._fs_host = None
        if top is not None:
            if self._fs_filter is not None:
                top.removeEventFilter(self._fs_filter)
                self._fs_filter.deleteLater()
                self._fs_filter = None
            if self._fs_prev_state & Qt.WindowMaximized:
                top.showMaximized()
            else:
                top.showNormal()
        self._inner.setParent(self)
        self._outer_layout.addWidget(self._inner)
        self._inner.show()
        self._surface.setFocus()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self._fullscreen and event.key() == Qt.Key_Escape:
            self.exit_fullscreen()
            event.accept()
            return
        if self.handle_key_event(event):
            event.accept()
            return
        super().keyPressEvent(event)

    def handle_key_event(self, event: QKeyEvent) -> bool:
        key = event.key()
        mods = event.modifiers()

        # Alt + 数字键（1~9 切换对应整数倍速，Alt+0 恢复 1x）
        if mods & Qt.AltModifier:
            if Qt.Key_1 <= key <= Qt.Key_9:
                self.set_speed(float(key - Qt.Key_0), show_hint=True)
                return True
            if key == Qt.Key_0:
                self.set_speed(1.0, show_hint=True)
                return True

        if key == Qt.Key_Space:
            self.toggle_pause()
            return True
        if key == Qt.Key_Left and self._backend is not None and self._loaded:
            self._backend.seek_relative(-5.0)
            self._surface.overlay.flash_osd('-5s', 700)
            return True
        if key == Qt.Key_Right and self._backend is not None and self._loaded:
            self._backend.seek_relative(5.0)
            self._surface.overlay.flash_osd('+5s', 700)
            return True
        if key == Qt.Key_Up:
            self._vol_slider.setValue(min(100, self._vol_slider.value() + 5))
            return True
        if key == Qt.Key_Down:
            self._vol_slider.setValue(max(0, self._vol_slider.value() - 5))
            return True
        if key == Qt.Key_M:
            self.toggle_mute()
            return True
        if key == Qt.Key_F:
            self.toggle_fullscreen()
            return True
        return False

    # ------------------------------------------------------------ 定时轮询同步

    def _poll(self) -> None:
        if self._backend is None or not self._loaded:
            return
        st: PlayerState = self._backend.poll_state()
        if st.duration > 0:
            self._duration = st.duration
            if not self._audio_checked and not self._muted and hasattr(self._backend, 'ensure_audio_active'):
                self._audio_checked = True
                self._backend.ensure_audio_active()
        if st.time_pos >= 0:
            self._position = st.time_pos

        if not self._seeking:
            if self._duration > 0:
                ratio = max(0.0, min(1.0, self._position / self._duration))
                self._seek_slider.blockSignals(True)
                self._seek_slider.setValue(int(round(ratio * 1000)))
                self._seek_slider.blockSignals(False)
            self._time_label.setText(f'{format_time(self._position)} / {format_time(self._duration)}')

        paused_or_eof = st.paused or st.eof_reached
        self._play_btn.setText('▶ 播放' if paused_or_eof else '⏸ 暂停')
        self._surface.overlay.set_visual_state(show_poster=False, show_play_icon=paused_or_eof)

        if time.monotonic() < self._osd_until and self._osd_text:
            self._status_label.setText(self._osd_text)
        elif st.eof_reached:
            self._status_label.setText('播放完毕')
        elif st.buffering:
            self._status_label.setText(f'缓冲中 {int(st.cache_pct)}%' if st.cache_pct > 0 else '缓冲中…')
        elif st.core_idle and self._duration <= 0:
            self._status_label.setText('正在连接视频流…')
        else:
            self._status_label.setText('')

        # 每变化 ≥3 秒上报一次观看进度
        if self._duration > 0 and abs(self._position - self._last_reported_pos) >= 3.0:
            self._last_reported_pos = self._position
            label = self._current_source.label if self._current_source else ''
            self.progress_updated.emit(self._position, self._duration, label)

        if st.eof_reached and not self._eof_emitted and self._duration > 0:
            self._eof_emitted = True
            label = self._current_source.label if self._current_source else ''
            self.progress_updated.emit(self._duration, self._duration, label)
            self.playback_finished.emit()
