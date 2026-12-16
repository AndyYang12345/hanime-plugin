"""Hanime 插件的观看列表（播放列表）与观看历史持久化存储。

数据保存在插件自己的数据目录（context.storage JSON），与宿主下载历史互相独立。
"""
from __future__ import annotations

import threading
import time
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from typing import Any

from . import parse

WATCHLIST_FILE = 'watchlist.json'
HISTORY_FILE = 'history.json'
MAX_HISTORY = 200


def format_time(seconds: float) -> str:
    sec = max(0, int(seconds or 0))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f'{h:d}:{m:02d}:{s:02d}'
    return f'{m:02d}:{s:02d}'


def _video_key(video_id: str = '', url: str = '') -> str:
    vid = (video_id or '').strip() or parse.extract_video_id(url)
    if vid:
        return f'id:{vid}'
    return f'url:{(url or "").strip()}'


def _normalize_fields(item: Any) -> dict[str, str]:
    if isinstance(item, WatchItem):
        return {
            'video_id': item.video_id or parse.extract_video_id(item.url),
            'title': item.title,
            'url': item.url,
            'thumbnail': item.thumbnail,
            'author': item.author,
            'duration': item.duration,
        }
    if isinstance(item, HistoryEntry):
        return {
            'video_id': item.video_id or parse.extract_video_id(item.url),
            'title': item.title,
            'url': item.url,
            'thumbnail': item.thumbnail,
            'author': item.author,
            'duration': item.duration,
        }
    if isinstance(item, parse.HanimeDetail):
        return {
            'video_id': item.video_id or parse.extract_video_id(item.page_url),
            'title': item.title,
            'url': item.page_url,
            'thumbnail': item.poster,
            'author': item.author,
            'duration': item.duration,
        }
    if isinstance(item, parse.HanimeVideo):
        return {
            'video_id': item.video_id or parse.extract_video_id(item.url),
            'title': item.title,
            'url': item.url,
            'thumbnail': item.thumbnail,
            'author': item.author,
            'duration': item.duration,
        }
    raise TypeError(f'不支持的视频对象类型：{type(item).__name__}')


@dataclass(frozen=True)
class WatchItem:
    video_id: str
    title: str
    url: str
    thumbnail: str = ''
    author: str = ''
    duration: str = ''
    added_at: float = 0.0

    @property
    def key(self) -> str:
        return _video_key(self.video_id, self.url)

    def to_video(self) -> parse.HanimeVideo:
        return parse.HanimeVideo(
            title=self.title,
            url=self.url,
            thumbnail=self.thumbnail,
            duration=self.duration,
            author=self.author,
            video_id=self.video_id,
        )


@dataclass(frozen=True)
class HistoryEntry:
    video_id: str
    title: str
    url: str
    thumbnail: str = ''
    author: str = ''
    duration: str = ''
    watched_at: float = 0.0
    position: float = 0.0
    total_duration: float = 0.0
    quality: str = ''

    @property
    def key(self) -> str:
        return _video_key(self.video_id, self.url)

    @property
    def completed(self) -> bool:
        return self.total_duration > 10.0 and self.position >= self.total_duration * 0.95

    def progress_text(self) -> str:
        if self.completed:
            return '已看完'
        if self.position >= 3.0 and self.total_duration > 0.0:
            return f'看到 {format_time(self.position)} / {format_time(self.total_duration)}'
        if self.position >= 3.0:
            return f'看到 {format_time(self.position)}'
        return ''

    def to_video(self) -> parse.HanimeVideo:
        return parse.HanimeVideo(
            title=self.title,
            url=self.url,
            thumbnail=self.thumbnail,
            duration=self.duration or (format_time(self.total_duration) if self.total_duration > 0 else ''),
            author=self.author,
            video_id=self.video_id,
        )


class WatchLibrary:
    """线程安全的观看列表与观看历史管理器。"""

    def __init__(self, storage: Any):
        self._storage = storage
        self._lock = threading.RLock()
        self._watchlist: list[WatchItem] = []
        self._history: list[HistoryEntry] = []
        self._load()

    def _load(self) -> None:
        raw_wl = self._storage.load_json(WATCHLIST_FILE, [])
        if isinstance(raw_wl, list):
            seen: set[str] = set()
            for row in raw_wl:
                if not isinstance(row, dict) or not row.get('url'):
                    continue
                item = WatchItem(
                    video_id=str(row.get('video_id') or parse.extract_video_id(str(row['url']))),
                    title=str(row.get('title') or ''),
                    url=str(row['url']),
                    thumbnail=str(row.get('thumbnail') or ''),
                    author=str(row.get('author') or ''),
                    duration=str(row.get('duration') or ''),
                    added_at=float(row.get('added_at') or 0.0),
                )
                if item.key not in seen:
                    seen.add(item.key)
                    self._watchlist.append(item)

        raw_hist = self._storage.load_json(HISTORY_FILE, [])
        if isinstance(raw_hist, list):
            seen = set()
            for row in raw_hist[:MAX_HISTORY]:
                if not isinstance(row, dict) or not row.get('url'):
                    continue
                entry = HistoryEntry(
                    video_id=str(row.get('video_id') or parse.extract_video_id(str(row['url']))),
                    title=str(row.get('title') or ''),
                    url=str(row['url']),
                    thumbnail=str(row.get('thumbnail') or ''),
                    author=str(row.get('author') or ''),
                    duration=str(row.get('duration') or ''),
                    watched_at=float(row.get('watched_at') or 0.0),
                    position=max(0.0, float(row.get('position') or 0.0)),
                    total_duration=max(0.0, float(row.get('total_duration') or 0.0)),
                    quality=str(row.get('quality') or ''),
                )
                if entry.key not in seen:
                    seen.add(entry.key)
                    self._history.append(entry)

    def _save_watchlist_locked(self) -> None:
        self._storage.save_json(WATCHLIST_FILE, [asdict(x) for x in self._watchlist])

    def _save_history_locked(self) -> None:
        self._storage.save_json(HISTORY_FILE, [asdict(x) for x in self._history])

    # ------------------------------------------------------------ 观看列表

    def watchlist(self) -> list[WatchItem]:
        with self._lock:
            return list(self._watchlist)

    def watchlist_count(self) -> int:
        with self._lock:
            return len(self._watchlist)

    def in_watchlist(self, key_or_url: str) -> bool:
        k = _video_key(url=key_or_url) if '://' in key_or_url else _video_key(video_id=key_or_url)
        with self._lock:
            return any(x.key == k for x in self._watchlist)

    def add_to_watchlist(self, items: Iterable[Any]) -> tuple[int, int]:
        """批量添加至观看列表（去重并保持添加顺序）。返回 (新增数量, 跳过重复数量)。"""
        now = time.time()
        added = 0
        skipped = 0
        with self._lock:
            existing = {x.key for x in self._watchlist}
            for raw in items:
                fields = _normalize_fields(raw)
                if not fields['url']:
                    continue
                k = _video_key(fields['video_id'], fields['url'])
                if k in existing:
                    skipped += 1
                    continue
                existing.add(k)
                self._watchlist.append(WatchItem(
                    video_id=fields['video_id'],
                    title=fields['title'] or f'Hanime {fields["video_id"]}',
                    url=fields['url'],
                    thumbnail=fields['thumbnail'],
                    author=fields['author'],
                    duration=fields['duration'],
                    added_at=now,
                ))
                added += 1
            if added:
                self._save_watchlist_locked()
        return added, skipped

    def remove_from_watchlist(self, key_or_url: str) -> bool:
        return self.remove_many_from_watchlist([key_or_url]) > 0

    def remove_many_from_watchlist(self, keys_or_urls: Iterable[str]) -> int:
        targets = {
            _video_key(url=x) if '://' in x else _video_key(video_id=x)
            for x in keys_or_urls if x
        }
        if not targets:
            return 0
        with self._lock:
            before = len(self._watchlist)
            self._watchlist = [x for x in self._watchlist if x.key not in targets]
            removed = before - len(self._watchlist)
            if removed:
                self._save_watchlist_locked()
            return removed

    def move_watchlist_item(self, key_or_url: str, delta: int) -> bool:
        k = _video_key(url=key_or_url) if '://' in key_or_url else _video_key(video_id=key_or_url)
        with self._lock:
            idx = next((i for i, x in enumerate(self._watchlist) if x.key == k), -1)
            if idx < 0:
                return False
            new_idx = idx + delta
            if not (0 <= new_idx < len(self._watchlist)):
                return False
            self._watchlist[idx], self._watchlist[new_idx] = self._watchlist[new_idx], self._watchlist[idx]
            self._save_watchlist_locked()
            return True

    def clear_watchlist(self) -> None:
        with self._lock:
            if not self._watchlist:
                return
            self._watchlist.clear()
            self._save_watchlist_locked()

    def watchlist_index(self, key_or_url: str) -> int:
        k = _video_key(url=key_or_url) if '://' in key_or_url else _video_key(video_id=key_or_url)
        with self._lock:
            return next((i for i, x in enumerate(self._watchlist) if x.key == k), -1)

    def adjacent_in_watchlist(self, key_or_url: str) -> tuple[WatchItem | None, WatchItem | None, int, int]:
        """返回 (上一项, 下一项, 当前索引0起, 总数)。不在列表中返回 (None, None, -1, 总数)。"""
        with self._lock:
            total = len(self._watchlist)
            idx = self.watchlist_index(key_or_url)
            if idx < 0:
                return None, None, -1, total
            prev_item = self._watchlist[idx - 1] if idx > 0 else None
            next_item = self._watchlist[idx + 1] if idx + 1 < total else None
            return prev_item, next_item, idx, total

    # ------------------------------------------------------------ 观看历史

    def history(self) -> list[HistoryEntry]:
        with self._lock:
            return list(self._history)

    def get_history(self, key_or_url: str) -> HistoryEntry | None:
        k = _video_key(url=key_or_url) if '://' in key_or_url else _video_key(video_id=key_or_url)
        with self._lock:
            return next((x for x in self._history if x.key == k), None)

    def record_history(
        self,
        item: Any,
        *,
        position: float | None = None,
        total_duration: float | None = None,
        quality: str = '',
    ) -> HistoryEntry:
        """记录或刷新一条观看历史并置顶。"""
        fields = _normalize_fields(item)
        k = _video_key(fields['video_id'], fields['url'])
        now = time.time()
        with self._lock:
            old = next((x for x in self._history if x.key == k), None)
            self._history = [x for x in self._history if x.key != k]
            pos = max(0.0, float(position)) if position is not None else (old.position if old else 0.0)
            dur = max(0.0, float(total_duration)) if total_duration is not None else (old.total_duration if old else 0.0)
            qual = quality or (old.quality if old else '')
            entry = HistoryEntry(
                video_id=fields['video_id'],
                title=fields['title'] or (old.title if old else f'Hanime {fields["video_id"]}'),
                url=fields['url'],
                thumbnail=fields['thumbnail'] or (old.thumbnail if old else ''),
                author=fields['author'] or (old.author if old else ''),
                duration=fields['duration'] or (old.duration if old else ''),
                watched_at=now,
                position=pos,
                total_duration=dur,
                quality=qual,
            )
            self._history.insert(0, entry)
            if len(self._history) > MAX_HISTORY:
                self._history = self._history[:MAX_HISTORY]
            self._save_history_locked()
            return entry

    def update_progress(
        self,
        key_or_url: str,
        position: float,
        total_duration: float,
        *,
        quality: str = '',
    ) -> bool:
        k = _video_key(url=key_or_url) if '://' in key_or_url else _video_key(video_id=key_or_url)
        pos = max(0.0, float(position or 0.0))
        dur = max(0.0, float(total_duration or 0.0))
        with self._lock:
            idx = next((i for i, x in enumerate(self._history) if x.key == k), -1)
            if idx < 0:
                return False
            old = self._history[idx]
            self._history[idx] = HistoryEntry(
                video_id=old.video_id,
                title=old.title,
                url=old.url,
                thumbnail=old.thumbnail,
                author=old.author,
                duration=old.duration or (format_time(dur) if dur > 0 else ''),
                watched_at=time.time(),
                position=pos,
                total_duration=dur if dur > 0 else old.total_duration,
                quality=quality or old.quality,
            )
            self._save_history_locked()
            return True

    def remove_history(self, key_or_url: str) -> bool:
        return self.remove_many_history([key_or_url]) > 0

    def remove_many_history(self, keys_or_urls: Iterable[str]) -> int:
        targets = {
            _video_key(url=x) if '://' in x else _video_key(video_id=x)
            for x in keys_or_urls if x
        }
        if not targets:
            return 0
        with self._lock:
            before = len(self._history)
            self._history = [x for x in self._history if x.key not in targets]
            removed = before - len(self._history)
            if removed:
                self._save_history_locked()
            return removed

    def clear_history(self) -> None:
        with self._lock:
            if not self._history:
                return
            self._history.clear()
            self._save_history_locked()
