"""移动端（Android / 鸿蒙）通用 JSON 插件桥接与 HanimeMediaSource 端到端离线测试。

全程不导入 PySide6，也不依赖 curl_cffi，验证同一份 hanime-*.zip 能在移动端 Chaquopy / CPython N-API 上完整运行。
"""
from __future__ import annotations

import base64
import json
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
HOST_ROOT = PLUGIN_ROOT.parent / 'link-downloader'

for p in (str(HOST_ROOT), str(PLUGIN_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from tests.test_core import DETAIL_HTML, HOME_HTML, SEARCH_OLD_HTML  # noqa: E402


class MobileSourceEndToEndTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='hanime-mobile-e2e-'))
        from app.plugins import mobile_bridge, registry
        self.mb = mobile_bridge
        self.registry = registry
        self.mb.reset_for_tests()
        self.registry.reset()

    def tearDown(self):
        self.mb.reset_for_tests()
        self.registry.reset()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_full_mobile_lifecycle_without_qt_or_curl_cffi(self):
        import build as plugin_build

        zip_path = plugin_build.build_zip(out_dir=self.tmp / 'dist')
        self.assertTrue(zip_path.is_file())

        submitted_downloads = []
        fetch_urls = []

        def fake_capture(pid, url, title, msg, profile):
            return json.dumps({
                'cancelled': False,
                'cookies': [
                    {'name': 'cf_clearance', 'value': 'android-tok', 'domain': '.hanime1.me', 'path': '/'},
                    {'name': 'hanime1_session', 'value': 'sess-1', 'domain': '.hanime1.me', 'path': '/'},
                ],
                'user_agent': 'Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/136.0.0.0 Mobile Safari/537.36',
                'browser': 'AndroidWebView',
            })

        def fake_web_fetch(pid, url, method, headers_json, timeout_ms, binary):
            fetch_urls.append((url, binary))
            if binary:
                return json.dumps({
                    'status': 200,
                    'url': url,
                    'body_b64': base64.b64encode(b'\x89PNG-cover').decode('ascii'),
                })
            if '/watch' in url:
                return json.dumps({'status': 200, 'url': url, 'text': DETAIL_HTML})
            if '/search' in url:
                return json.dumps({'status': 200, 'url': url, 'text': SEARCH_OLD_HTML})
            return json.dumps({'status': 200, 'url': url, 'text': HOME_HTML})

        nomedia_calls: list[tuple[str, str, bool]] = []
        task_actions: list[tuple[str, str, str]] = []
        deleted_files: list[str] = []
        group_ops: list[tuple[str, str, str, str, bool]] = []
        moved_files: list[tuple[str, str]] = []
        exported_files: list[tuple[str, str]] = []
        existing_uris: set[str] = {
            'content://media/external/downloads/1001',
            'file:///app/Movies/hanime/合集/1001.mp4',
            'file:///app/Movies/hanime/scanned_extra.mp4',
        }
        scanned_subs: list[list[str]] = []
        native = types.SimpleNamespace(
            capture_site=fake_capture,
            web_fetch=fake_web_fetch,
            add_urls=lambda pid, urls_json, prefer_height, auto_download, subfolder: (
                submitted_downloads.append((pid, json.loads(urls_json), prefer_height, auto_download, subfolder))
                or len(json.loads(urls_json))
            ),
            download_dir=lambda: '下载/链接解析下载器',
            notify=lambda pid, text, kind: None,
            open_external=lambda pid, url: None,
            ensure_nomedia=lambda pid, sub, hide: (
                nomedia_calls.append((pid, sub, bool(hide)))
                or json.dumps({'ok': True, 'mode': 'dotdir', 'message': f'nomedia:{sub}:{hide}'})
            ),
            list_tasks=lambda pid, plat: json.dumps([
                {'id': '99', 'title': '進行中視頻', 'platform': 'Hanime', 'url': 'https://hanime1.me/watch?v=1001',
                 'quality': '720p', 'status': 'running', 'progress': 0.5, 'speed': 1048576, 'done': 50, 'total': 100,
                 'stage': '', 'error': '', 'saved_uri': '', 'saved_where': ''},
            ]),
            task_action=lambda pid, tid, act: (task_actions.append((pid, tid, act)) or True),
            check_files=lambda pid, uris_json: json.dumps({u: (u in existing_uris) for u in json.loads(uris_json)}),
            delete_file=lambda pid, uri: (deleted_files.append(uri) or existing_uris.discard(uri) or True),
            open_local=lambda pid, uri, mime: True,
            local_groups=lambda pid, root: json.dumps([{'name': '合集', 'count': 1, 'size': 1024, 'path': 'file:///app/Movies/hanime/合集'}]),
            manage_local_group=lambda pid, root, act, name, new_name, del_files: (
                group_ops.append((root, act, name, new_name, bool(del_files)))
                or json.dumps({'ok': True, 'name': new_name or name, 'message': f'group:{act}:{name}'})
            ),
            move_local_file=lambda pid, uri, target: (
                moved_files.append((uri, target))
                or json.dumps({'ok': True, 'new_uri': 'file:///app/Movies/hanime/合集/1001.mp4', 'message': '已移动'})
            ),
            export_local_file=lambda pid, uri, name: (
                exported_files.append((uri, name))
                or json.dumps({'ok': True, 'uri': 'content://downloads/1001', 'message': '已导出'})
            ),
            scan_local_videos=lambda pid, subs_json: (
                scanned_subs.append(json.loads(subs_json))
                or json.dumps([
                    {'uri': 'file:///app/Movies/hanime/scanned_extra.mp4', 'name': 'scanned_extra.mp4',
                     'title': '掃描發現影片', 'size': 4096, 'mtime': 1700000000, 'group': ''},
                ])
            ),
        )

        # 使用真实 Android 目录层级：files_dir/history.db 与 files_dir/VideoDownloader/plugins
        files_dir = self.tmp / 'files'
        data_dir = files_dir / 'VideoDownloader'
        self.mb.init(data_dir, native, platform='android', history_db=files_dir / 'history.db')

        # 1. 安装并启用插件，模拟重启加载
        r_inst = json.loads(self.mb.install_zip_json(str(zip_path)))
        self.assertTrue(r_inst['ok'], r_inst)
        self.assertEqual(r_inst['plugin']['id'], 'hanime')
        self.assertFalse(r_inst['plugin']['enabled'])

        r_en = json.loads(self.mb.set_enabled_json('hanime', True))
        self.assertTrue(r_en['ok'])

        self.mb.reset_for_tests()
        self.registry.reset()
        self.mb.init(data_dir, native, platform='android')

        sources = json.loads(self.mb.media_sources_json())['sources']
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]['plugin_id'], 'hanime')
        self.assertEqual(sources[0]['key'], 'browse')
        self.assertTrue(sources[0]['adult'])

        def call(action, payload=None):
            return json.loads(
                self.mb.media_call_json('hanime', 'browse', action, json.dumps(payload or {}, ensure_ascii=False))
            )

        # 2. 年龄确认 & 未验证拦截
        st0 = call('status')['data']
        self.assertTrue(st0['adult'])
        self.assertFalse(st0['age_confirmed'])
        self.assertFalse(st0['verified'])

        st1 = call('confirm_age')['data']
        self.assertTrue(st1['age_confirmed'])

        r_home_unverified = call('home')
        self.assertFalse(r_home_unverified['ok'])
        self.assertEqual(r_home_unverified['code'], 'verification_required')

        # 3. 站点验证 → 首页 / 搜索 / 详情 / 封面图片（全走 WebView web_fetch）
        r_ver = call('verify')
        self.assertTrue(r_ver['ok'])
        self.assertTrue(r_ver['data']['verified'])

        r_home = call('home')
        self.assertTrue(r_home['ok'], r_home)
        self.assertGreaterEqual(len(r_home['data']['sections']), 1)

        r_search = call('search', {'query': '測試', 'page': 1, 'filters': {'genre': '3D'}})
        self.assertTrue(r_search['ok'], r_search)
        self.assertGreaterEqual(len(r_search['data']['items']), 1)

        r_detail = call('detail', {'media_id': '1001'})
        self.assertTrue(r_detail['ok'], r_detail)
        self.assertGreaterEqual(len(r_detail['data']['streams']), 1)
        self.assertIn('Referer', r_detail['data']['streams'][0]['headers'])

        img_bytes = self.mb.media_image_bytes('hanime', 'browse', 'https://vdownload.hembed.com/thumbnail/1001.jpg')
        self.assertEqual(img_bytes, b'\x89PNG-cover')

        # 4. 观看列表、自定义多收藏夹、导出导入、随机队列、观看历史与断点续播
        v1 = {'id': '1001', 'title': '標題 A', 'watch_url': 'https://hanime1.me/watch?v=1001'}
        v2 = {'id': '2001', 'title': '舊佈局卡片一', 'watch_url': 'https://hanime1.me/watch?v=2001'}

        lib = call('library_action', {'action': 'watchlist_add', 'payload': {'items': [v1, v2]}})['data']
        self.assertEqual(len(lib['watchlist']), 2)

        lib = call('library_action', {'action': 'fav_create', 'payload': {'name': '精选'}})['data']
        fav_id = next(f['id'] for f in lib['favorites'] if f['name'] == '精选')

        lib = call('library_action', {'action': 'fav_add', 'payload': {'favorite_ids': [fav_id], 'items': [v1, v2]}})['data']
        fav = next(f for f in lib['favorites'] if f['id'] == fav_id)
        self.assertEqual(len(fav['items']), 2)

        q_seq = call('queue_build', {'source': 'favorite', 'favorite_id': fav_id, 'mode': 'sequential'})['data']
        self.assertEqual([x['id'] for x in q_seq['items']], ['1001', '2001'])

        q_shuf = call('queue_build', {'source': 'favorite', 'favorite_id': fav_id, 'mode': 'shuffle'})['data']
        self.assertEqual(set(x['id'] for x in q_shuf['items']), {'1001', '2001'})
        self.assertEqual(q_shuf['mode'], 'shuffle')

        # 记录进度后重新查 detail 应带回 resume_pos
        call('library_action', {'action': 'history_record', 'payload': {**v1, 'position': 125.0, 'duration': 600.0}})
        d2 = call('detail', {'media_id': '1001'})['data']
        self.assertAlmostEqual(d2['resume_pos'], 125.0, places=1)
        self.assertTrue(d2['in_watchlist'])
        self.assertIn(fav_id, d2['favorite_ids'])

        # 开启按收藏夹分子目录后批量下载
        call('library_action', {'action': 'save_settings', 'payload': {'download_subfolder': 'hanime', 'per_favorite_subfolder': True}})
        r_dl = call('download', {'items': [v1, v2], 'prefer_height': 720, 'auto_download': True, 'favorite_name': '精选'})
        self.assertTrue(r_dl['ok'])
        self.assertEqual(r_dl['data']['submitted'], 2)
        self.assertEqual(submitted_downloads[-1], (
            'hanime',
            ['https://hanime1.me/watch?v=1001', 'https://hanime1.me/watch?v=2001'],
            720,
            True,
            'hanime/精选',
        ))

        # 外部目录私密模式（点号隐藏目录，适配鸿蒙无法创建 .nomedia）+ 插件独立私有库（@app/）
        lib = call('library_action', {
            'action': 'save_settings',
            'payload': {'download_subfolder': 'hanime', 'per_favorite_subfolder': True, 'private_save': True, 'use_app_private': False},
        })['data']
        self.assertTrue(lib['settings']['private_save'])
        self.assertIn(('hanime', '.hanime', True), nomedia_calls)
        lib = call('library_action', {
            'action': 'fav_settings',
            'payload': {'favorite_id': fav_id, 'subfolder': '精选v2', 'private': None},
        })['data']
        fav = next(f for f in lib['favorites'] if f['id'] == fav_id)
        self.assertEqual((fav['subfolder'], fav['private']), ('精选v2', None))
        r_dl = call('download', {'items': [v1], 'favorite_id': fav_id})
        self.assertEqual(submitted_downloads[-1][-1], '.精选v2')

        # 收藏夹单独设为「普通」：不加点
        call('library_action', {'action': 'fav_settings', 'payload': {'favorite_id': fav_id, 'subfolder': '精选v2', 'private': False}})
        r_dl = call('download', {'items': [v1], 'favorite_id': fav_id})
        self.assertEqual(submitted_downloads[-1][-1], '精选v2')

        # 开启插件独立私有库：返回 @app/hanime/精选（完全独立于宿主目录设置）
        call('library_action', {
            'action': 'save_settings',
            'payload': {'download_subfolder': 'hanime', 'per_favorite_subfolder': True, 'private_save': True, 'use_app_private': True},
        })
        call('library_action', {'action': 'fav_settings', 'payload': {'favorite_id': fav_id, 'subfolder': '', 'private': None}})
        r_dl = call('download', {'items': [v1], 'favorite_id': fav_id})
        self.assertEqual(submitted_downloads[-1][-1], '@app/hanime/精选')

        # 恢复普通设置，后面的提取器测试期望 hanime
        call('library_action', {
            'action': 'save_settings',
            'payload': {'download_subfolder': 'hanime', 'per_favorite_subfolder': True, 'private_save': False, 'use_app_private': False},
        })

        # 4.5 模拟宿主 Android history.db（位于 files_dir/history.db）：1 条有效 + 1 条文件已丢失，验证扫描、分组管理、移动、导出与清理
        from app import history as host_history
        hdb = host_history.History(str(files_dir / 'history.db'))
        rec_id = hdb.add_record('hanime:1001', '測試影片 1001', 'Hanime', '作者A',
                                'https://hanime1.me/watch?v=1001', '1080p', 'content://media/external/downloads/1001', 1024 * 1024 * 50)
        hdb.add_record('hanime:9999', '丢失影片 9999', 'Hanime', '作者B',
                       'https://hanime1.me/watch?v=9999', '720p', 'content://media/external/downloads/missing', 1024)
        hdb.conn.close()

        snap = call('downloads_snapshot')['data']
        self.assertEqual(snap['active_count'], 1)
        self.assertEqual(snap['downloaded_count'], 2)
        self.assertEqual(snap['missing_count'], 1)
        self.assertEqual(len(snap['groups']), 1)
        rec_card = next(d for d in snap['downloads'] if d['id'] == '1001')
        self.assertAlmostEqual(rec_card['resume_pos'], 125.0, places=1)

        # 一键清理失效记录
        purged_snap = call('download_action', {'action': 'purge_missing'})['data']
        self.assertEqual(purged_snap['purged'], 1)
        self.assertEqual(purged_snap['downloaded_count'], 1)
        self.assertEqual(purged_snap['missing_count'], 0)

        # 扫描本地未登记视频：自动导入 history.db 并出现在 downloads_snapshot 中
        scanned_snap = call('download_action', {'action': 'scan_local'})['data']
        self.assertEqual(scanned_snap['downloaded_count'], 2)
        self.assertIn('@app/hanime', scanned_subs[-1])
        self.assertIn('.hanime', scanned_subs[-1])
        self.assertTrue(any(d['title'] == '掃描發現影片' for d in scanned_snap['downloads']))

        # 新建分组 + 移动视频到分组 + 导出到公开下载目录
        call('download_action', {'action': 'group_create', 'payload': {'name': '合集'}})
        self.assertIn(('@app/hanime', 'create', '合集', '', False), group_ops)
        mv_snap = call('download_action', {'action': 'move_downloads', 'payload': {'record_ids': [rec_id], 'group': '合集'}})['data']
        self.assertEqual(moved_files[-1], ('content://media/external/downloads/1001', '@app/hanime/合集'))
        moved_1001 = next(d for d in mv_snap['downloads'] if d['id'] == '1001')
        self.assertEqual(moved_1001['group'], '合集')
        self.assertEqual(moved_1001['local_uri'], 'file:///app/Movies/hanime/合集/1001.mp4')

        call('download_action', {'action': 'export_local', 'payload': {'uri': 'file:///app/Movies/hanime/合集/1001.mp4', 'name': '1001'}})
        self.assertEqual(exported_files[-1], ('file:///app/Movies/hanime/合集/1001.mp4', '1001'))

        # detail 应把移动后的本地离线流放在首位
        d_local = call('detail', {'media_id': '1001'})['data']
        self.assertTrue(d_local['streams'][0]['is_local'])
        self.assertEqual(d_local['streams'][0]['url'], 'file:///app/Movies/hanime/合集/1001.mp4')

        # 本地离线队列与任务控制
        q_dl = call('queue_build', {'source': 'downloads', 'mode': 'sequential', 'local_only': True})['data']
        q_1001 = next(x for x in q_dl['items'] if x['id'] == '1001')
        self.assertEqual(q_1001['local_uri'], 'file:///app/Movies/hanime/合集/1001.mp4')

        call('download_action', {'action': 'task_pause', 'payload': {'task_id': '99'}})
        self.assertIn(('hanime', '99', 'pause'), task_actions)

        # 清除会话后（未验证/离线状态），仍可通过本地文件打开 detail 进行离线播放
        call('clear_session')
        d_offline = call('detail', {'media_id': '1001'})['data']
        self.assertTrue(d_offline['streams'][0]['is_local'])
        self.assertEqual(d_offline['local_uri'], 'file:///app/Movies/hanime/合集/1001.mp4')
        call('verify')

        # 删除记录连同本地文件
        call('download_action', {'action': 'delete_downloads', 'payload': {'record_ids': [rec_id], 'delete_file': True}})
        self.assertIn('file:///app/Movies/hanime/合集/1001.mp4', deleted_files)
        self.assertEqual(call('downloads_snapshot')['data']['downloaded_count'], 1)

        # 5. 验证 yt-dlp HanimeIE 提取器在移动端也能直接工作并返回 vd_subfolder
        from app import core
        y = core.yt()
        ydl = y.YoutubeDL({'quiet': True, 'no_warnings': True}, auto_init=False)
        y.extractors.register(ydl)
        info = ydl.extract_info('https://hanime1.me/watch?v=1001', download=False)
        self.assertEqual(info['vd_subfolder'], 'hanime')
        self.assertGreaterEqual(len(info['formats']), 1)


if __name__ == '__main__':
    unittest.main()
