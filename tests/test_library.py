"""观看列表（Watchlist）与观看历史（History）持久化离线测试。"""
from __future__ import annotations

import random
import sys
import unittest
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
for p in (str(PLUGIN_ROOT / 'src'), str(PLUGIN_ROOT / 'vendor'), str(PLUGIN_ROOT / 'tests')):
    if p not in sys.path:
        sys.path.insert(0, p)

import test_core  # noqa: E402
from hanime_plugin import parse  # noqa: E402
from hanime_plugin.library import (  # noqa: E402
    DEFAULT_COLLECTION_ID,
    PlaybackQueue,
    WatchItem,
    WatchLibrary,
    format_time,
)


class WatchLibraryTests(unittest.TestCase):
    def _v(self, vid: str) -> parse.HanimeVideo:
        return parse.HanimeVideo(
            title=f'Video {vid}',
            url=f'https://hanime1.me/watch?v={vid}',
            thumbnail=f'https://vdownload.hembed.com/thumbnail/{vid}.jpg',
            duration='10:00',
            author='Author',
            video_id=vid,
        )

    def test_watchlist_batch_add_reorder_adjacent_and_remove(self):
        storage = test_core.FakeStorage()
        lib = WatchLibrary(storage)

        added, skipped = lib.add_to_watchlist([self._v('1'), self._v('2'), self._v('1'), self._v('3')])
        self.assertEqual((added, skipped), (3, 1))
        self.assertEqual([x.video_id for x in lib.watchlist()], ['1', '2', '3'])
        self.assertTrue(lib.in_watchlist('https://hanime1.me/watch?v=2'))

        # 重建实例验证持久化
        lib2 = WatchLibrary(storage)
        self.assertEqual([x.video_id for x in lib2.watchlist()], ['1', '2', '3'])

        # 排序与上下项查询
        self.assertTrue(lib2.move_watchlist_item('https://hanime1.me/watch?v=3', -1))
        self.assertEqual([x.video_id for x in lib2.watchlist()], ['1', '3', '2'])
        prev_it, next_it, idx, total = lib2.adjacent_in_watchlist('https://hanime1.me/watch?v=3')
        self.assertEqual((prev_it.video_id, next_it.video_id, idx, total), ('1', '2', 1, 3))

        # 批量移出与清空
        removed = lib2.remove_many_from_watchlist(['https://hanime1.me/watch?v=1', 'https://hanime1.me/watch?v=2'])
        self.assertEqual(removed, 2)
        self.assertEqual([x.video_id for x in lib2.watchlist()], ['3'])
        lib2.clear_watchlist()
        self.assertEqual(lib2.watchlist_count(), 0)

    def test_history_record_progress_and_delete(self):
        storage = test_core.FakeStorage()
        lib = WatchLibrary(storage)

        lib.record_history(self._v('10'), position=0.0, total_duration=600.0, quality='1080p')
        lib.record_history(self._v('20'), position=120.0, total_duration=600.0, quality='720p')
        self.assertEqual([h.video_id for h in lib.history()], ['20', '10'])
        self.assertEqual(lib.get_history('https://hanime1.me/watch?v=20').progress_text(), '看到 02:00 / 10:00')

        # 更新进度至看完
        lib.update_progress('https://hanime1.me/watch?v=20', 580.0, 600.0, quality='1080p')
        e20 = lib.get_history('https://hanime1.me/watch?v=20')
        self.assertTrue(e20.completed)
        self.assertEqual(e20.progress_text(), '已看完')

        # 重新观看 10 置顶
        lib.record_history(self._v('10'))
        self.assertEqual([h.video_id for h in lib.history()], ['10', '20'])

        # 持久化恢复与批量删除
        lib2 = WatchLibrary(storage)
        self.assertEqual([h.video_id for h in lib2.history()], ['10', '20'])
        self.assertEqual(lib2.remove_many_history(['https://hanime1.me/watch?v=10']), 1)
        self.assertEqual([h.video_id for h in lib2.history()], ['20'])
        lib2.clear_history()
        self.assertEqual(lib2.history(), [])

    def test_format_time(self):
        self.assertEqual(format_time(0), '00:00')
        self.assertEqual(format_time(95), '01:35')
        self.assertEqual(format_time(3665), '1:01:05')

    def test_custom_multi_collections_and_backup(self):
        storage = test_core.FakeStorage()
        lib = WatchLibrary(storage)
        self.assertEqual(len(lib.collections()), 1)
        self.assertEqual(lib.collections()[0].id, DEFAULT_COLLECTION_ID)

        # 新建、重名校验、重命名与默认收藏夹保护
        c1 = lib.create_collection('精选')
        with self.assertRaises(ValueError):
            lib.create_collection('精选')
        with self.assertRaises(ValueError):
            lib.delete_collection(DEFAULT_COLLECTION_ID)

        added, skipped = lib.add_to_collection(c1.id, [self._v('1'), self._v('2'), self._v('1')])
        self.assertEqual((added, skipped), (2, 1))
        self.assertTrue(lib.is_favorited('https://hanime1.me/watch?v=1'))
        self.assertEqual([c.name for c in lib.collections_containing('https://hanime1.me/watch?v=1')], ['精选'])

        # 排序与跨收藏夹移动
        self.assertTrue(lib.move_in_collection(c1.id, 'https://hanime1.me/watch?v=2', -1))
        self.assertEqual([x.video_id for x in lib.get_collection(c1.id).items], ['2', '1'])

        moved = lib.move_items_between_collections(c1.id, DEFAULT_COLLECTION_ID, ['https://hanime1.me/watch?v=1'])
        self.assertEqual(moved, 1)
        self.assertEqual([x.video_id for x in lib.get_collection(c1.id).items], ['2'])
        self.assertEqual([x.video_id for x in lib.get_collection(DEFAULT_COLLECTION_ID).items], ['1'])

        # 持久化 + 备份导出/导入
        backup = lib.export_backup()
        storage2 = test_core.FakeStorage()
        lib2 = WatchLibrary(storage2)
        fav_n, _ = lib2.import_backup(backup)
        self.assertEqual(fav_n, 2)
        self.assertEqual(len(lib2.collections()), 2)

        # 收藏夹自定义目录 / 私密覆盖 + 持久化
        updated = lib.update_collection_settings(c1.id, subfolder='精选v2', private=True)
        self.assertEqual(updated.subfolder, '精选v2')
        self.assertTrue(updated.private)
        self.assertEqual(lib.get_collection(DEFAULT_COLLECTION_ID).private, None)
        reloaded = WatchLibrary(storage)
        col_reloaded = reloaded.get_collection(c1.id)
        self.assertEqual((col_reloaded.subfolder, col_reloaded.private), ('精选v2', True))
        with self.assertRaises(ValueError):
            lib.update_collection_settings(c1.id, subfolder='../escape')
        with self.assertRaises(ValueError):
            lib.update_collection_settings('missing', subfolder='x')
        backup2 = lib.export_backup()
        self.assertEqual(backup2['collections'][1]['subfolder'], '精选v2')
        self.assertTrue(backup2['collections'][1]['private'])

        lib.rename_collection(c1.id, '必看')
        self.assertEqual(lib.get_collection(c1.id).name, '必看')
        self.assertTrue(lib.delete_collection(c1.id))
        self.assertEqual(len(lib.collections()), 1)

    def test_playback_queue_sequential_and_shuffle(self):
        items = [WatchItem(video_id=str(i), title=f'V{i}', url=f'https://hanime1.me/watch?v={i}') for i in range(1, 7)]
        q = PlaybackQueue(rng=random.Random(42))
        first = q.start(items, kind='collection', source_id='c1', label='收藏夹「精选」', start_index=1, shuffle=False)
        self.assertEqual(first.video_id, '2')
        self.assertTrue(q.has_prev() and q.has_next())
        self.assertEqual(q.step_next().video_id, '3')
        self.assertEqual(q.step_prev().video_id, '2')

        # 实时开启随机：当前播放项保持在第 0 位，其余项打乱且不重复
        q.set_shuffle(True)
        self.assertEqual(q.current().video_id, '2')
        self.assertEqual(q.position_info(), (0, 6))
        visited = [q.current().video_id]
        while q.has_next():
            visited.append(q.step_next().video_id)
        self.assertEqual(sorted(visited), ['1', '2', '3', '4', '5', '6'])

        # 关闭随机：恢复原始顺序并停在当前项
        cur_id = q.current().video_id
        q.set_shuffle(False)
        self.assertEqual(q.current().video_id, cur_id)
        self.assertEqual(q.position_info()[0], int(cur_id) - 1)


if __name__ == '__main__':
    unittest.main()
