"""观看列表（Watchlist）与观看历史（History）持久化离线测试。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
for p in (str(PLUGIN_ROOT / 'src'), str(PLUGIN_ROOT / 'vendor'), str(PLUGIN_ROOT / 'tests')):
    if p not in sys.path:
        sys.path.insert(0, p)

import test_core  # noqa: E402
from hanime_plugin import parse  # noqa: E402
from hanime_plugin.library import WatchLibrary, format_time  # noqa: E402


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


if __name__ == '__main__':
    unittest.main()
