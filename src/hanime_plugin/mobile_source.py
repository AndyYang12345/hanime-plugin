"""Hanime 插件跨移动端通用媒体源适配器（Android / 鸿蒙 共用）。

零 Qt 依赖，全部返回标准 JSON 可序列化字典，供宿主原生 UI（Compose / ArkUI）渲染。
"""
from __future__ import annotations

import json
import random
from typing import Any
from urllib.parse import urlencode

from . import parse
from .client import HanimeClient
from .download_paths import per_favorite_subfolder, resolve_subfolder
from .library import HistoryEntry, WatchItem, WatchLibrary

PREFS_FILE = 'prefs.json'
DEFAULT_GENRES = ('裏番', '泡麵番', 'Motion Anime', '3DCG', '2D動畫', '2.5D', 'AI生成', 'MMD', 'Cosplay')
DEFAULT_SORTS = ('最新上市', '最新上傳', '本日排行', '本週排行', '本月排行', '觀看次數')


def _card_from_video(v: parse.HanimeVideo) -> dict[str, Any]:
    vid = v.video_id or parse.extract_video_id(v.url)
    subtitle_parts = [p for p in (v.author, v.views) if p]
    return {
        'id': vid,
        'title': v.title or vid,
        'cover': v.thumbnail or '',
        'subtitle': ' · '.join(subtitle_parts),
        'duration': v.duration or '',
        'watch_url': v.url or (parse.build_watch_url(vid) if vid else ''),
    }


def _card_from_watch_item(it: WatchItem) -> dict[str, Any]:
    vid = it.video_id or parse.extract_video_id(it.url)
    return {
        'id': vid,
        'title': it.title or vid,
        'cover': it.thumbnail or '',
        'subtitle': it.author or '',
        'duration': it.duration or '',
        'watch_url': it.url or (parse.build_watch_url(vid) if vid else ''),
    }


def _card_from_history(h: HistoryEntry) -> dict[str, Any]:
    vid = h.video_id or parse.extract_video_id(h.url)
    return {
        'id': vid,
        'title': h.title or vid,
        'cover': h.thumbnail or '',
        'subtitle': h.author or '',
        'duration': h.duration or '',
        'watch_url': h.url or (parse.build_watch_url(vid) if vid else ''),
        'progress_text': h.progress_text(),
        'position': float(h.position or 0.0),
        'total_duration': float(h.total_duration or 0.0),
    }


def _video_from_payload(raw: dict[str, Any]) -> parse.HanimeVideo:
    vid = str(raw.get('id') or raw.get('video_id') or '').strip()
    url = str(raw.get('watch_url') or raw.get('url') or '').strip()
    if not url and vid:
        url = parse.build_watch_url(vid)
    if not vid and url:
        vid = parse.extract_video_id(url)
    return parse.HanimeVideo(
        title=str(raw.get('title') or vid or url),
        url=url,
        thumbnail=str(raw.get('cover') or raw.get('thumbnail') or ''),
        duration=str(raw.get('duration') or ''),
        author=str(raw.get('author') or raw.get('subtitle') or ''),
        video_id=vid,
    )


class HanimeMediaSource:
    """实现宿主通用媒体源协议（status / verify / home / search / detail / download / library / queue）。"""

    def __init__(self, context: Any, client: HanimeClient, library: WatchLibrary | None = None):
        self.context = context
        self.client = client
        self.library = library or WatchLibrary(context.storage)

    def _load_prefs(self) -> dict[str, Any]:
        try:
            data = self.context.storage.load_json(PREFS_FILE, {})
            return dict(data) if isinstance(data, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    def _save_prefs(self, prefs: dict[str, Any]) -> None:
        self.context.storage.save_json(PREFS_FILE, prefs)

    # ------------------------------------------------------------ 状态与验证

    def status(self) -> dict[str, Any]:
        prefs = self._load_prefs()
        sd = self.client.session_data
        verified = bool(sd and sd.cookies)
        if verified and sd is not None:
            msg = f'已验证（{sd.browser or "WebView"}，{len(sd.cookies)} 条 Cookie）'
        else:
            msg = '尚未完成 Hanime 站点验证'
        return {
            'adult': True,
            'age_confirmed': bool(prefs.get('age_confirmed')),
            'verified': verified,
            'can_verify': True,
            'message': msg,
        }

    def confirm_age(self) -> dict[str, Any]:
        prefs = self._load_prefs()
        prefs['age_confirmed'] = True
        self._save_prefs(prefs)
        return self.status()

    def verify(self) -> dict[str, Any]:
        sd = self.client.verify_in_browser()
        if sd is None:
            return {'verified': False, 'cancelled': True}
        return {'verified': True, 'cancelled': False, 'cookies': len(sd.cookies), 'ua': sd.user_agent}

    def clear_session(self) -> dict[str, Any]:
        self.client.clear_session()
        return self.status()

    # ------------------------------------------------------------ 浏览与搜索

    def home(self, force: bool = False) -> dict[str, Any]:
        data = self.client.home(use_cache=not force)
        sections: list[dict[str, Any]] = []
        if data.banner is not None:
            sections.append({'title': '精选推荐', 'items': [_card_from_video(data.banner)]})
        for cat in data.categories:
            if cat.videos:
                sections.append({
                    'title': cat.name or '推荐',
                    'items': [_card_from_video(v) for v in cat.videos],
                })
        categories: list[dict[str, Any]] = []
        for g in data.genres:
            categories.append({
                'label': g.label,
                'genre': g.value if g.kind == 'genre' else '',
                'sort': '',
                'query': g.value if g.kind != 'genre' else '',
            })
        if not categories:
            for g in DEFAULT_GENRES:
                categories.append({'label': g, 'genre': g, 'sort': '', 'query': ''})
        return {'sections': sections, 'categories': categories}

    def search(
        self,
        query: str = '',
        page: int = 1,
        filters: dict[str, Any] | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        f = filters if isinstance(filters, dict) else {}
        q = str(query or '').strip()
        genre = str(f.get('genre') or '').strip()
        sort = str(f.get('sort') or '').strip()
        p = max(1, int(page or 1))

        params: dict[str, Any] = {}
        if q:
            params['query'] = q
        if genre:
            params['genre'] = genre
        if sort:
            params['sort'] = sort
        if p > 1:
            params['page'] = str(p)
        url = f'{parse.BASE_URL}/search' + (f'?{urlencode(params)}' if params else '')

        res = self.client.search_url(url, use_cache=not force)
        return {
            'items': [_card_from_video(v) for v in res.videos],
            'page': res.page,
            'total_pages': max(res.page, res.total_pages),
            'has_next': bool(res.has_next),
            'filters_schema': {
                'genres': list(DEFAULT_GENRES),
                'sorts': list(DEFAULT_SORTS),
            },
        }

    def detail(self, media_id: str, force: bool = False) -> dict[str, Any]:
        raw_id = str(media_id or '').strip()
        url = raw_id if '://' in raw_id else parse.build_watch_url(raw_id)
        d = self.client.detail(url, use_cache=not force)
        vid = d.video_id or parse.extract_video_id(d.page_url)
        stream_headers = {
            'Referer': d.page_url,
            'User-Agent': self.client.user_agent,
        }
        streams = [
            {
                'label': s.label or (f'{s.height}p' if s.height > 0 else '默认'),
                'height': int(s.height or 0),
                'url': s.url,
                'headers': dict(stream_headers),
            }
            for s in d.sources
            if s.url
        ]
        hist = self.library.get_history(vid or d.page_url)
        resume_pos = 0.0
        if hist is not None and not hist.completed and hist.position >= 3.0:
            resume_pos = float(hist.position)
        fav_ids = [c.id for c in self.library.collections_containing(vid or d.page_url)]
        return {
            'id': vid,
            'title': d.title or vid,
            'cover': d.poster or '',
            'author': d.author or '',
            'description': '',
            'duration': d.duration or '',
            'watch_url': d.page_url,
            'tags': [t.label for t in d.tags if t.label],
            'streams': streams,
            'related': [],
            'resume_pos': resume_pos,
            'in_watchlist': self.library.in_watchlist(vid or d.page_url),
            'favorite_ids': fav_ids,
        }

    def image(self, url: str) -> bytes | None:
        return self.client.image(str(url or ''))

    # ------------------------------------------------------------ 下载

    def _find_collection(self, favorite_id: str = '', favorite_name: str = ''):
        fid = str(favorite_id or '').strip()
        if fid:
            col = self.library.get_collection(fid)
            if col is not None:
                return col
        fname = str(favorite_name or '').strip()
        if fname:
            return next((c for c in self.library.collections() if c.name == fname), None)
        return None

    def _effective_subfolder(self, explicit_sub: str | None = None, favorite_name: str = '',
                             favorite_id: str = '') -> str:
        if isinstance(explicit_sub, str) and explicit_sub.strip():
            return explicit_sub.strip()
        collection = self._find_collection(favorite_id, favorite_name)
        return resolve_subfolder(self._load_prefs(), collection)

    def download(
        self,
        items: list[dict[str, Any]],
        prefer_height: int | None = None,
        subfolder: str | None = None,
        auto_download: bool = True,
        favorite_name: str = '',
        favorite_id: str = '',
    ) -> dict[str, Any]:
        urls: list[str] = []
        for raw in items or ():
            if not isinstance(raw, dict):
                continue
            v = _video_from_payload(raw)
            if v.url:
                urls.append(v.url)
        sub = self._effective_subfolder(subfolder, favorite_name=str(favorite_name or ''),
                                        favorite_id=str(favorite_id or ''))
        h = int(prefer_height) if prefer_height and int(prefer_height) > 0 else None
        submitted = self.context.tasks.add_urls(
            urls,
            prefer_height=h,
            auto_download=bool(auto_download),
            subfolder=sub or None,
        )
        return {'submitted': int(submitted), 'subfolder': sub}

    # ------------------------------------------------------------ 本地库与队列

    def library_snapshot(self) -> dict[str, Any]:
        prefs = self._load_prefs()
        return {
            'watchlist': [_card_from_watch_item(it) for it in self.library.watchlist()],
            'favorites': [
                {
                    'id': c.id,
                    'name': c.name,
                    'count': len(c.items),
                    'items': [_card_from_watch_item(it) for it in c.items],
                    'subfolder': c.subfolder,
                    'private': c.private,
                }
                for c in self.library.collections()
            ],
            'history': [_card_from_history(h) for h in self.library.history()],
            'settings': {
                'separate_download_dir': bool(prefs.get('separate_download_dir', True)),
                'download_subfolder': str(prefs.get('download_subfolder') or 'hanime'),
                'per_favorite_subfolder': per_favorite_subfolder(prefs),
                'private_save': bool(prefs.get('private_save', False)),
            },
        }

    def library_action(self, action: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        p = payload if isinstance(payload, dict) else {}
        act = str(action or '').strip()

        if act == 'watchlist_add':
            vids = [_video_from_payload(it) for it in (p.get('items') or ()) if isinstance(it, dict)]
            self.library.add_to_watchlist(vids)
        elif act == 'watchlist_remove':
            ids = [str(x) for x in (p.get('ids') or ()) if x]
            self.library.remove_many_from_watchlist(ids)
        elif act == 'watchlist_clear':
            self.library.clear_watchlist()
        elif act == 'fav_create':
            self.library.create_collection(str(p.get('name') or '').strip())
        elif act == 'fav_rename':
            self.library.rename_collection(str(p.get('favorite_id') or ''), str(p.get('name') or '').strip())
        elif act == 'fav_delete':
            self.library.delete_collection(str(p.get('favorite_id') or ''))
        elif act == 'fav_settings':
            kwargs: dict[str, Any] = {}
            if 'subfolder' in p:
                kwargs['subfolder'] = str(p.get('subfolder') or '')
            if 'private' in p:
                kwargs['private'] = p.get('private')
            self.library.update_collection_settings(str(p.get('favorite_id') or ''), **kwargs)
        elif act == 'fav_add':
            fav_ids = [str(x) for x in (p.get('favorite_ids') or ()) if x]
            vids = [_video_from_payload(it) for it in (p.get('items') or ()) if isinstance(it, dict)]
            for fid in fav_ids:
                self.library.add_to_collection(fid, vids)
        elif act == 'fav_remove':
            fid = str(p.get('favorite_id') or '')
            ids = [str(x) for x in (p.get('ids') or ()) if x]
            self.library.remove_from_collection(fid, ids)
        elif act == 'fav_move':
            self.library.move_items_between_collections(
                str(p.get('src_id') or ''),
                str(p.get('dst_id') or ''),
                [str(x) for x in (p.get('ids') or ()) if x],
            )
        elif act == 'fav_export':
            data = self.library.export_backup()
            return {'json_text': json.dumps(data, ensure_ascii=False, indent=2)}
        elif act == 'fav_import':
            raw_text = str(p.get('json_text') or '')
            data = json.loads(raw_text)
            self.library.import_backup(data)
        elif act == 'history_record':
            v = _video_from_payload(p)
            self.library.record_history(
                v,
                position=float(p.get('position') or 0.0),
                total_duration=float(p.get('duration') or 0.0),
            )
        elif act == 'history_remove':
            ids = [str(x) for x in (p.get('ids') or ()) if x]
            self.library.remove_many_history(ids)
        elif act == 'history_clear':
            self.library.clear_history()
        elif act == 'save_settings':
            prefs = self._load_prefs()
            sub = str(p.get('download_subfolder') or '').strip()
            prefs['separate_download_dir'] = bool(sub)
            prefs['download_subfolder'] = sub or 'hanime'
            per_fav = bool(p.get('per_favorite_subfolder',
                                 prefs.get('per_favorite_subfolder', prefs.get('collection_subfolder', False))))
            prefs['per_favorite_subfolder'] = per_fav
            prefs['collection_subfolder'] = per_fav
            if 'private_save' in p:
                prefs['private_save'] = bool(p.get('private_save'))
            self._save_prefs(prefs)
        elif act == 'clear_cache':
            self.client.clear_cache()
        else:
            raise ValueError(f'未知的本地库操作：{act}')

        return self.library_snapshot()

    def queue_build(
        self,
        source: str = 'watchlist',
        mode: str = 'sequential',
        favorite_id: str = '',
        start_id: str = '',
    ) -> dict[str, Any]:
        if source == 'favorite':
            col = self.library.get_collection(str(favorite_id or ''))
            raw_items = list(col.items) if col else []
        else:
            raw_items = list(self.library.watchlist())
        cards = [_card_from_watch_item(it) for it in raw_items]
        m = 'shuffle' if str(mode or '').lower() == 'shuffle' else 'sequential'
        if m == 'shuffle' and len(cards) > 1:
            random.shuffle(cards)
        idx = 0
        if start_id:
            for i, c in enumerate(cards):
                if c['id'] == start_id:
                    idx = i
                    break
        return {'items': cards, 'index': idx, 'mode': m}
