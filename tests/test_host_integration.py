"""Hanime 插件与 link-downloader 宿主的完整打包、安装、启用、解析与禁用集成测试。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_TMP = tempfile.mkdtemp(prefix='hanime-int-test-')
os.environ['APPDATA'] = _TMP
os.environ['XDG_DATA_HOME'] = _TMP
os.environ['XDG_CONFIG_HOME'] = _TMP
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
HOST_ROOT = PLUGIN_ROOT.parent / 'link-downloader'

if str(HOST_ROOT) not in sys.path:
    sys.path.insert(0, str(HOST_ROOT))
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))
if str(PLUGIN_ROOT / 'tests') not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / 'tests'))

import build as plugin_build  # noqa: E402
import test_core  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402
from app import core, gui  # noqa: E402
from app.plugins import registry, store as plugin_store_mod  # noqa: E402
from app.plugins.store import PluginStore  # noqa: E402

# 移除源码树路径，确保集成测试严格从安装解压后的 zip 加载插件代码
for _dev_path in (str(PLUGIN_ROOT / 'src'), str(PLUGIN_ROOT / 'vendor')):
    while _dev_path in sys.path:
        sys.path.remove(_dev_path)


def _clear_hanime_modules() -> None:
    for name in [k for k in sys.modules if k == 'hanime_plugin' or k.startswith('hanime_plugin.')]:
        sys.modules.pop(name, None)


class HostIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _open_window(self, data_dir: Path):
        def _fake_tray(win):
            win.tray = None

        patches = [
            mock.patch.object(plugin_store_mod, 'DATA', str(data_dir)),
            mock.patch.object(gui.MainWindow, '_check_app_update', lambda self, *a, **kw: None),
            mock.patch.object(gui.MainWindow, '_check_bili', lambda self, *a, **kw: None),
            mock.patch.object(gui.MainWindow, '_bili_recheck_soon', lambda self, *a, **kw: None),
            mock.patch.object(gui.MainWindow, '_setup_tray', _fake_tray),
            mock.patch.object(gui.MainWindow, '_restore_tasks', lambda self, *a, **kw: None),
            mock.patch.object(gui.MainWindow, '_resume_retry', lambda self, *a, **kw: None),
            mock.patch.object(gui.MainWindow, '_secure_cookies', lambda self, *a, **kw: None),
        ]
        for p in patches:
            p.start()
        win = gui.MainWindow()
        win._really_quit = True
        win.thumbs.request = lambda *a, **kw: None
        return win, patches

    def _close_window(self, win, patches) -> None:
        for timer in (win._bili_timer, win._tick_timer, win._tasks_save_timer, win._render_timer):
            timer.stop()
        win.close()
        win.deleteLater()
        self.app.processEvents()
        for p in reversed(patches):
            p.stop()

    def test_zip_install_enable_parse_and_disable_lifecycle(self):
        registry.reset()
        _clear_hanime_modules()
        self.addCleanup(registry.reset)
        self.addCleanup(_clear_hanime_modules)

        data_dir = Path(tempfile.mkdtemp(prefix='host-data-', dir=_TMP))
        zip_path = plugin_build.build_zip(data_dir / 'dist')
        self.assertTrue(zip_path.is_file())

        # 1. 安装 zip：默认关闭
        store = PluginStore(data_dir / 'plugins')
        manifest = store.install_zip(zip_path)
        self.assertEqual(manifest.id, 'hanime')
        self.assertTrue(manifest.adult)
        self.assertFalse(store.installed()[0].enabled)

        # 2. 关闭状态下启动宿主：无 Hanime 页面和提取器
        win0, p0 = self._open_window(data_dir)
        try:
            self.assertEqual(win0.plugins.loaded(), {})
            self.assertNotIn('plugin:hanime:browse', win0._plugin_navs)
            self.assertEqual(registry.extractor_specs(), [])
        finally:
            self._close_window(win0, p0)

        # 3. 启用并重启宿主：加载页面、注册提取器并接入原生解析卡片
        store.set_enabled('hanime', True)
        registry.reset()
        _clear_hanime_modules()

        win1, p1 = self._open_window(data_dir)
        try:
            self.assertEqual(win1.plugins.errors, {})
            self.assertIn('hanime', win1.plugins.loaded())
            self.assertIn('plugin:hanime:browse', win1._plugin_navs)
            self.assertEqual([s.key for s in registry.extractor_specs()], ['Hanime'])
            self.assertEqual(core.platform_name({'extractor_key': 'Hanime'}), 'Hanime')

            # 打开插件页：惰性构造 HanimePage，且代码来自已安装的 zip 解压目录
            win1._go('plugin:hanime:browse')
            self.app.processEvents()
            page = win1.pages['plugin:hanime:browse']
            self.assertEqual(type(page).__name__, 'HanimePage')
            import inspect
            self.assertIn(str(store.code_dir('hanime')), inspect.getfile(page.__class__))

            # 注入验证会话并拦截 HTTP，验证从插件页提交 URL 进入宿主原生解析卡片并选中 720p
            page.client.save_capture(test_core.FakeCapture(
                cookies=[{'name': 'cf_clearance', 'value': 'tok', 'domain': '.hanime1.me', 'path': '/'}],
                user_agent='Mozilla/5.0 Chrome/146.0.0.0 Safari/537.36',
            ))
            page.client._session_factory = lambda imp, proxy: test_core.FakeHttpSession(
                {'https://hanime1.me/watch?v=9999': test_core.FakeResp(200, test_core.DETAIL_HTML)}, []
            )
            page.client.clear_cache()

            submitted = []
            win1.parser.submit = lambda u, on_ok, on_err, on_exp, **kw: submitted.append((u, on_ok))

            ctx = win1.plugins.context('hanime')
            ctx.tasks.add_url('https://hanime1.me/watch?v=9999', prefer_height=720, auto_download=False)
            self.app.processEvents()
            self.assertEqual(len(submitted), 1)

            # 使用真实 yt-dlp + 已注册的 HanimeIE 执行解析
            y = core.yt()
            ydl = y.YoutubeDL({'quiet': True, 'no_warnings': True}, auto_init=False)
            y.extractors.register(ydl)
            self.assertIn('Hanime', ydl._ies)
            info = ydl.extract_info('https://hanime1.me/watch?v=9999', download=False)
            options = core.build_options(info)
            parsed = core.ParsedVideo(
                url='https://hanime1.me/watch?v=9999', info=info, title=info['title'],
                uploader=info.get('uploader') or '', duration=None,
                platform=core.platform_name(info), options=options,
            )
            submitted[0][1](submitted[0][0], parsed)
            self.app.processEvents()

            self.assertEqual(win1.page, 'parse')
            row = next(r for r in win1.rows.values() if r.url == 'https://hanime1.me/watch?v=9999')
            self.assertEqual(row.state, 'ok')
            self.assertEqual(row.video.platform, 'Hanime')
            self.assertEqual(row.combo.currentData().res, 720)
            self.assertEqual(row.picked, '720p')
        finally:
            self._close_window(win1, p1)

        # 4. 禁用并重启宿主：不再加载 Hanime 页面和提取器
        store.set_enabled('hanime', False)
        registry.reset()
        _clear_hanime_modules()

        win2, p2 = self._open_window(data_dir)
        try:
            self.assertEqual(win2.plugins.loaded(), {})
            self.assertNotIn('plugin:hanime:browse', win2._plugin_navs)
            self.assertEqual(registry.extractor_specs(), [])
        finally:
            self._close_window(win2, p2)


if __name__ == '__main__':
    unittest.main()
