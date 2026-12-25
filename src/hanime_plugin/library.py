"""Hanime 插件的观看列表、自定义多收藏夹、观看历史与顺序/随机播放队列。

数据保存在插件自己的数据目录（context.storage JSON），与宿主下载历史互相独立。
"""
from __future__ import annotations

import random
import threading
import time
import uuid
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from typing import Any

from . import parse
from .download_paths import clean_subfolder

WATCHLIST_FILE = 'watchlist.json'
HISTORY_FILE = 'history.json'
COLLECTIONS_FILE = 'collections.json'
META_CACHE_FILE = 'meta_cache.json'
DEFAULT_COLLECTION_ID = 'default'
DEFAULT_COLLECTION_NAME = '默认收藏夹'
MAX_HISTORY = 200
MAX_META_CACHE = 600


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


def _normalize_key(key_or_url: str) -> str:
    raw = (key_or_url or '').strip()
    if raw.startswith(('id:', 'url:')):
        return raw
    return _video_key(url=raw) if '://' in raw else _video_key(video_id=raw)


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
class Collection:
    id: str
    name: str
    created_at: float = 0.0
    items: tuple[WatchItem, ...] = ()
    subfolder: str = ''                # 收藏夹自定义下载目录名（不含前面的 .）
    private: bool | None = None        # None 跟随全局私密设置；True 私密；False 普通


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


def _parse_watch_item(row: Any) -> WatchItem | None:
    if not isinstance(row, dict) or not row.get('url'):
        return None
    return WatchItem(
        video_id=str(row.get('video_id') or parse.extract_video_id(str(row['url']))),
        title=str(row.get('title') or ''),
        url=str(row['url']),
        thumbnail=str(row.get('thumbnail') or ''),
        author=str(row.get('author') or ''),
        duration=str(row.get('duration') or ''),
        added_at=float(row.get('added_at') or 0.0),
    )


class PlaybackQueue:
    """统一播放队列：支持观看列表与任意自定义收藏夹的顺序播放与随机播放。"""

    def __init__(self, *, rng: random.Random | None = None):
        self._rng = rng or random.Random()
        self.kind: str = ''          # 'watchlist' | 'collection' | ''
        self.source_id: str = ''
        self.label: str = ''
        self._original: list[WatchItem] = []
        self._order: list[WatchItem] = []
        self._index: int = -1
        self.shuffle: bool = False

    def clear(self) -> None:
        self.kind = ''
        self.source_id = ''
        self.label = ''
        self._original.clear()
        self._order.clear()
        self._index = -1
        self.shuffle = False

    def is_active(self) -> bool:
        return bool(self._order) and 0 <= self._index < len(self._order)

    def start(
        self,
        items: list[WatchItem] | tuple[WatchItem, ...],
        *,
        kind: str,
        source_id: str = '',
        label: str = '',
        start_index: int = 0,
        shuffle: bool = False,
    ) -> WatchItem | None:
        clean = list(items)
        if not clean:
            self.clear()
            return None
        self.kind = kind
        self.source_id = source_id
        self.label = label
        self._original = list(clean)
        self.shuffle = bool(shuffle)
        if self.shuffle:
            if 0 <= start_index < len(clean) and start_index != 0:
                chosen = clean[start_index]
                rest = [x for i, x in enumerate(clean) if i != start_index]
                self._rng.shuffle(rest)
                self._order = [chosen, *rest]
            else:
                self._order = list(clean)
                self._rng.shuffle(self._order)
            self._index = 0
        else:
            self._order = list(clean)
            self._index = max(0, min(len(clean) - 1, int(start_index)))
        return self._order[self._index]

    def set_shuffle(self, enabled: bool) -> None:
        want = bool(enabled)
        if self.shuffle == want or not self._original:
            self.shuffle = want
            return
        cur = self.current()
        self.shuffle = want
        if want:
            if cur is not None:
                rest = [x for x in self._original if x.key != cur.key]
                self._rng.shuffle(rest)
                self._order = [cur, *rest]
                self._index = 0
            else:
                self._order = list(self._original)
                self._rng.shuffle(self._order)
                self._index = 0
        else:
            self._order = list(self._original)
            if cur is not None:
                idx = next((i for i, x in enumerate(self._order) if x.key == cur.key), 0)
                self._index = idx
            else:
                self._index = 0

    def sync_current(self, url_or_id: str) -> bool:
        k = _normalize_key(url_or_id)
        idx = next((i for i, x in enumerate(self._order) if x.key == k), -1)
        if idx >= 0:
            self._index = idx
            return True
        return False

    def current(self) -> WatchItem | None:
        if 0 <= self._index < len(self._order):
            return self._order[self._index]
        return None

    def position_info(self) -> tuple[int, int]:
        return self._index, len(self._order)

    def has_prev(self) -> bool:
        return self._index > 0

    def has_next(self) -> bool:
        return 0 <= self._index < len(self._order) - 1

    def step_prev(self) -> WatchItem | None:
        if not self.has_prev():
            return None
        self._index -= 1
        return self._order[self._index]

    def step_next(self) -> WatchItem | None:
        if not self.has_next():
            return None
        self._index += 1
        return self._order[self._index]


class WatchLibrary:
    """线程安全的观看列表、自定义多收藏夹与观看历史管理器。"""

    def __init__(self, storage: Any):
        self._storage = storage
        self._lock = threading.RLock()
        self._watchlist: list[WatchItem] = []
        self._history: list[HistoryEntry] = []
        self._collections: list[dict[str, Any]] = []
        self._meta_cache: dict[str, dict[str, str]] = {}
        self._load()

    def _load(self) -> None:
        raw_wl = self._storage.load_json(WATCHLIST_FILE, [])
        if isinstance(raw_wl, list):
            seen: set[str] = set()
            for row in raw_wl:
                item = _parse_watch_item(row)
                if item is not None and item.key not in seen:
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

        raw_meta = self._storage.load_json(META_CACHE_FILE, {})
        if isinstance(raw_meta, dict):
            self._meta_cache = {
                str(k): dict(v)
                for k, v in raw_meta.items()
                if isinstance(v, dict)
            }
        else:
            self._meta_cache = {}

        raw_cols = self._storage.load_json(COLLECTIONS_FILE, None)
        if isinstance(raw_cols, list):
            seen_ids: set[str] = set()
            for col in raw_cols:
                if not isinstance(col, dict):
                    continue
                cid = str(col.get('id') or '').strip()
                cname = str(col.get('name') or '').strip()
                if not cid or not cname or cid in seen_ids:
                    continue
                seen_ids.add(cid)
                items: list[WatchItem] = []
                seen_items: set[str] = set()
                for r in (col.get('items') or []):
                    it = _parse_watch_item(r)
                    if it is not None and it.key not in seen_items:
                        seen_items.add(it.key)
                        items.append(it)
                priv = col.get('private')
                self._collections.append({
                    'id': cid,
                    'name': cname,
                    'created_at': float(col.get('created_at') or 0.0),
                    'items': items,
                    'subfolder': clean_subfolder(str(col.get('subfolder') or '')),
                    'private': priv if isinstance(priv, bool) else None,
                })

        if not any(c['id'] == DEFAULT_COLLECTION_ID for c in self._collections):
            self._collections.insert(0, {
                'id': DEFAULT_COLLECTION_ID,
                'name': DEFAULT_COLLECTION_NAME,
                'created_at': time.time(),
                'items': [],
                'subfolder': '',
                'private': None,
            })

    def _save_watchlist_locked(self) -> None:
        self._storage.save_json(WATCHLIST_FILE, [asdict(x) for x in self._watchlist])

    def _save_history_locked(self) -> None:
        self._storage.save_json(HISTORY_FILE, [asdict(x) for x in self._history])

    def _save_collections_locked(self) -> None:
        payload = [
            {
                'id': c['id'],
                'name': c['name'],
                'created_at': c['created_at'],
                'items': [asdict(it) for it in c['items']],
                'subfolder': c.get('subfolder') or '',
                'private': c.get('private'),
            }
            for c in self._collections
        ]
        self._storage.save_json(COLLECTIONS_FILE, payload)

    def _to_collection(self, raw: dict[str, Any]) -> Collection:
        return Collection(
            id=raw['id'],
            name=raw['name'],
            created_at=float(raw.get('created_at') or 0.0),
            items=tuple(raw['items']),
            subfolder=raw.get('subfolder') or '',
            private=raw.get('private') if isinstance(raw.get('private'), bool) else None,
        )

    # ------------------------------------------------------------ 自定义多收藏夹

    def collections(self) -> list[Collection]:
        with self._lock:
            return [self._to_collection(c) for c in self._collections]

    def get_collection(self, col_id: str) -> Collection | None:
        with self._lock:
            raw = next((c for c in self._collections if c['id'] == col_id), None)
            return self._to_collection(raw) if raw is not None else None

    def total_favorites_count(self) -> int:
        with self._lock:
            keys = {it.key for c in self._collections for it in c['items']}
            return len(keys)

    def collections_containing(self, key_or_url: str) -> list[Collection]:
        k = _normalize_key(key_or_url)
        with self._lock:
            return [self._to_collection(c) for c in self._collections if any(it.key == k for it in c['items'])]

    def is_favorited(self, key_or_url: str) -> bool:
        k = _normalize_key(key_or_url)
        with self._lock:
            return any(it.key == k for c in self._collections for it in c['items'])

    def create_collection(self, name: str) -> Collection:
        clean = (name or '').strip()
        if not clean:
            raise ValueError('收藏夹名称不能为空')
        if len(clean) > 40:
            clean = clean[:40]
        with self._lock:
            if any(c['name'].lower() == clean.lower() for c in self._collections):
                raise ValueError(f'已存在同名收藏夹「{clean}」')
            raw = {
                'id': f'col-{uuid.uuid4().hex[:8]}',
                'name': clean,
                'created_at': time.time(),
                'items': [],
                'subfolder': '',
                'private': None,
            }
            self._collections.append(raw)
            self._save_collections_locked()
            return self._to_collection(raw)

    def rename_collection(self, col_id: str, new_name: str) -> Collection:
        clean = (new_name or '').strip()
        if not clean:
            raise ValueError('收藏夹名称不能为空')
        if len(clean) > 40:
            clean = clean[:40]
        with self._lock:
            target = next((c for c in self._collections if c['id'] == col_id), None)
            if target is None:
                raise ValueError('收藏夹不存在')
            if any(c['id'] != col_id and c['name'].lower() == clean.lower() for c in self._collections):
                raise ValueError(f'已存在同名收藏夹「{clean}」')
            target['name'] = clean
            self._save_collections_locked()
            return self._to_collection(target)

    def update_collection_settings(self, col_id: str, *, subfolder: Any = ..., private: Any = ...) -> Collection:
        """修改收藏夹的下载目录名 / 私密覆盖。private：None 跟随全局，True 私密，False 普通。"""
        with self._lock:
            target = next((c for c in self._collections if c['id'] == col_id), None)
            if target is None:
                raise ValueError('收藏夹不存在')
            if subfolder is not ...:
                raw_name = str(subfolder or '').strip()
                cleaned = clean_subfolder(raw_name)
                if raw_name and not cleaned:
                    raise ValueError('下载目录名不合法')
                target['subfolder'] = cleaned
            if private is not ...:
                if private is not None and not isinstance(private, bool):
                    raise ValueError('私密设置必须是 true / false / null')
                target['private'] = private
            self._save_collections_locked()
            return self._to_collection(target)

    def delete_collection(self, col_id: str) -> bool:
        if col_id == DEFAULT_COLLECTION_ID:
            raise ValueError('默认收藏夹不能删除（可以重命名或清空内容）')
        with self._lock:
            before = len(self._collections)
            self._collections = [c for c in self._collections if c['id'] != col_id]
            if len(self._collections) == before:
                return False
            self._save_collections_locked()
            return True

    def add_to_collection(self, col_id: str, items: Iterable[Any]) -> tuple[int, int]:
        now = time.time()
        added = 0
        skipped = 0
        with self._lock:
            target = next((c for c in self._collections if c['id'] == col_id), None)
            if target is None:
                raise ValueError('收藏夹不存在')
            existing = {x.key for x in target['items']}
            for raw in items:
                fields = _normalize_fields(raw)
                if not fields['url']:
                    continue
                k = _video_key(fields['video_id'], fields['url'])
                if k in existing:
                    skipped += 1
                    continue
                existing.add(k)
                target['items'].append(WatchItem(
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
                self._save_collections_locked()
        return added, skipped

    def remove_from_collection(self, col_id: str, keys_or_urls: Iterable[str]) -> int:
        targets = {_normalize_key(x) for x in keys_or_urls if x}
        if not targets:
            return 0
        with self._lock:
            col = next((c for c in self._collections if c['id'] == col_id), None)
            if col is None:
                return 0
            before = len(col['items'])
            col['items'] = [x for x in col['items'] if x.key not in targets]
            removed = before - len(col['items'])
            if removed:
                self._save_collections_locked()
            return removed

    def move_in_collection(self, col_id: str, key_or_url: str, delta: int) -> bool:
        k = _normalize_key(key_or_url)
        with self._lock:
            col = next((c for c in self._collections if c['id'] == col_id), None)
            if col is None:
                return False
            items = col['items']
            idx = next((i for i, x in enumerate(items) if x.key == k), -1)
            new_idx = idx + delta
            if idx < 0 or not (0 <= new_idx < len(items)):
                return False
            items[idx], items[new_idx] = items[new_idx], items[idx]
            self._save_collections_locked()
            return True

    def move_items_between_collections(self, src_id: str, dst_id: str, keys_or_urls: Iterable[str]) -> int:
        if src_id == dst_id:
            return 0
        targets = {_normalize_key(x) for x in keys_or_urls if x}
        if not targets:
            return 0
        with self._lock:
            src = next((c for c in self._collections if c['id'] == src_id), None)
            dst = next((c for c in self._collections if c['id'] == dst_id), None)
            if src is None or dst is None:
                return 0
            moving = [x for x in src['items'] if x.key in targets]
            if not moving:
                return 0
            dst_keys = {x.key for x in dst['items']}
            for it in moving:
                if it.key not in dst_keys:
                    dst_keys.add(it.key)
                    dst['items'].append(it)
            src['items'] = [x for x in src['items'] if x.key not in targets]
            self._save_collections_locked()
            return len(moving)

    def clear_collection(self, col_id: str) -> None:
        with self._lock:
            col = next((c for c in self._collections if c['id'] == col_id), None)
            if col is None or not col['items']:
                return
            col['items'].clear()
            self._save_collections_locked()

    # ------------------------------------------------------------ 观看列表

    def watchlist(self) -> list[WatchItem]:
        with self._lock:
            return list(self._watchlist)

    def watchlist_count(self) -> int:
        with self._lock:
            return len(self._watchlist)

    def in_watchlist(self, key_or_url: str) -> bool:
        k = _normalize_key(key_or_url)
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
        targets = {_normalize_key(x) for x in keys_or_urls if x}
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
        k = _normalize_key(key_or_url)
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
        k = _normalize_key(key_or_url)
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
        k = _normalize_key(key_or_url)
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
        k = _normalize_key(key_or_url)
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
        targets = {_normalize_key(x) for x in keys_or_urls if x}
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

    # ------------------------------------------------------------ 备份导出 / 恢复

    def export_backup(self) -> dict[str, Any]:
        with self._lock:
            return {
                'version': 1,
                'exported_at': time.time(),
                'collections': [
                    {
                        'id': c['id'],
                        'name': c['name'],
                        'created_at': c['created_at'],
                        'items': [asdict(it) for it in c['items']],
                        'subfolder': c.get('subfolder') or '',
                        'private': c.get('private'),
                    }
                    for c in self._collections
                ],
                'watchlist': [asdict(x) for x in self._watchlist],
            }

    def import_backup(self, data: dict[str, Any]) -> tuple[int, int]:
        """合并导入收藏夹与观看列表备份，返回 (新增收藏条数, 新增观看列表条数)。"""
        if not isinstance(data, dict):
            raise ValueError('备份文件格式无效')
        fav_added = 0
        wl_added = 0
        with self._lock:
            for raw_col in (data.get('collections') or []):
                if not isinstance(raw_col, dict):
                    continue
                cname = str(raw_col.get('name') or '').strip()
                if not cname:
                    continue
                existing = next((c for c in self._collections if c['name'].lower() == cname.lower()), None)
                if existing is None:
                    cid = str(raw_col.get('id') or f'col-{uuid.uuid4().hex[:8]}')
                    if any(c['id'] == cid for c in self._collections):
                        cid = f'col-{uuid.uuid4().hex[:8]}'
                    priv = raw_col.get('private')
                    existing = {
                        'id': cid,
                        'name': cname[:40],
                        'created_at': float(raw_col.get('created_at') or time.time()),
                        'items': [],
                        'subfolder': clean_subfolder(str(raw_col.get('subfolder') or '')),
                        'private': priv if isinstance(priv, bool) else None,
                    }
                    self._collections.append(existing)
                parsed_items = [it for r in (raw_col.get('items') or []) if (it := _parse_watch_item(r)) is not None]
                keys = {x.key for x in existing['items']}
                for it in parsed_items:
                    if it.key not in keys:
                        keys.add(it.key)
                        existing['items'].append(it)
                        fav_added += 1
            self._save_collections_locked()

            wl_items = [it for r in (data.get('watchlist') or []) if (it := _parse_watch_item(r)) is not None]
            wl_added, _ = self.add_to_watchlist(wl_items)
        return fav_added, wl_added

    # ------------------------------------------------------------ 本地元数据索引（离线展示已下载封面与信息）

    def _save_meta_cache_locked(self) -> None:
        if len(self._meta_cache) > MAX_META_CACHE:
            keys = list(self._meta_cache.keys())[-MAX_META_CACHE:]
            self._meta_cache = {k: self._meta_cache[k] for k in keys}
        self._storage.save_json(META_CACHE_FILE, self._meta_cache)

    def remember_video(self, item: Any) -> None:
        """缓存单个视频的展示元数据（封面、作者、时长等），供本地下载库离线展示。"""
        self.remember_many((item,))

    def remember_many(self, items: Iterable[Any]) -> None:
        changed = False
        with self._lock:
            for item in items or ():
                try:
                    f = _normalize_fields(item)
                except TypeError:
                    continue
                key = _video_key(f['video_id'], f['url'])
                if not key or key in ('id:', 'url:'):
                    continue
                prev = self._meta_cache.get(key) or {}
                merged = {
                    'video_id': f['video_id'] or prev.get('video_id', ''),
                    'title': f['title'] or prev.get('title', ''),
                    'url': f['url'] or prev.get('url', ''),
                    'thumbnail': f['thumbnail'] or prev.get('thumbnail', ''),
                    'author': f['author'] or prev.get('author', ''),
                    'duration': f['duration'] or prev.get('duration', ''),
                }
                if merged != prev:
                    self._meta_cache[key] = merged
                    changed = True
            if changed:
                self._save_meta_cache_locked()

    def get_cached_meta(self, key_or_url: str) -> dict[str, str]:
        """按 video_id 或 URL 查询已知展示元数据（依次查缓存、观看列表、收藏夹、历史）。"""
        key = _normalize_key(key_or_url)
        with self._lock:
            if key in self._meta_cache:
                return dict(self._meta_cache[key])
            for it in self._watchlist:
                if it.key == key:
                    return _normalize_fields(it)
            for col in self._collections:
                for it in col['items']:
                    if it.key == key:
                        return _normalize_fields(it)
            for h in self._history:
                if h.key == key:
                    return _normalize_fields(h)
        return {}
