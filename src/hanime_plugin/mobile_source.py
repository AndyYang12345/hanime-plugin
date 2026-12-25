"""Hanime 插件跨移动端通用媒体源适配器（Android / 鸿蒙 共用）。

零 Qt 依赖，全部返回标准 JSON 可序列化字典，供宿主原生 UI（Compose / ArkUI）渲染。
支持「驻内小应用」完整体验：浏览、搜索、内置/离线本地播放、下载队列控制、本地已下载库、多收藏夹收纳、历史与 .nomedia 私密模式。
"""
from __future__ import annotations

import json
import random
from typing import Any
from urllib.parse import unquote, urlencode, urlparse

from . import parse
from .client import HanimeClient
from .download_paths import (
    DEFAULT_SUBFOLDER,
    clean_subfolder,
    effective_private,
    per_favorite_subfolder,
    resolve_root_subfolder,
    resolve_subfolder,
)
from .library import HistoryEntry, WatchItem, WatchLibrary

PREFS_FILE = 'prefs.json'
PLATFORM_NAME = 'Hanime'
DEFAULT_GENRES = ('裏番', '泡麵番', 'Motion Anime', '3DCG', '2D動畫', '2.5D', 'AI生成', 'MMD', 'Cosplay')
DEFAULT_SORTS = ('最新上市', '最新上傳', '本日排行', '本週排行', '本月排行', '觀看次數')


def _fmt_size(size: int) -> str:
    if not size or size <= 0:
        return ''
    mb = size / 1_048_576.0
    return f'{mb / 1024.0:.2f} GB' if mb >= 1024.0 else f'{mb:.1f} MB'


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
    """实现宿主通用媒体源协议（status / verify / home / search / detail / download / downloads / library / queue）。"""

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

    # ------------------------------------------------------------ 本地下载索引

    def _host_downloads(self, limit: int = 1000) -> list[dict[str, Any]]:
        fn = getattr(self.context.tasks, 'list_downloads', None)
        if not callable(fn):
            return []
        try:
            rows = fn(platform=PLATFORM_NAME, limit=limit)
            return list(rows) if isinstance(rows, list) else []
        except Exception:  # noqa: BLE001
            return []

    def _local_downloads_index(self) -> dict[str, dict[str, Any]]:
        """返回 {video_id 或 url: 最新且本地存在的下载记录}。"""
        idx: dict[str, dict[str, Any]] = {}
        for r in self._host_downloads():
            if not r.get('exists') or not r.get('filepath'):
                continue
            url = str(r.get('url') or '')
            vid = parse.extract_video_id(url)
            key = vid or url
            if not key or key in idx:
                continue
            idx[key] = r
        return idx

    def _enrich_card(self, card: dict[str, Any], local_idx: dict[str, dict[str, Any]]) -> dict[str, Any]:
        key = str(card.get('id') or '') or parse.extract_video_id(str(card.get('watch_url') or ''))
        rec = local_idx.get(key) or local_idx.get(str(card.get('watch_url') or ''))
        hist = self.library.get_history(key) if key else None
        resume = float(hist.position) if (hist is not None and not hist.completed and hist.position >= 3.0) else 0.0
        if rec or resume > 0.0:
            out = dict(card)
            if rec:
                out['local_uri'] = str(rec.get('filepath') or '')
                out['local_quality'] = str(rec.get('quality') or '')
                out['local_size'] = int(rec.get('size') or 0)
                out['record_id'] = int(rec.get('id') or 0)
                out['downloaded'] = True
            if resume > 0.0:
                out['resume_pos'] = resume
            return out
        return card

    def _group_root_subfolder(self, prefs: dict[str, Any] | None = None) -> str:
        p = prefs if prefs is not None else self._load_prefs()
        is_mobile = str(getattr(self.context, 'platform', 'desktop') or 'desktop') != 'desktop'
        return resolve_root_subfolder(p, force_app_private=is_mobile)

    @staticmethod
    def _infer_group(filepath: str, base_name: str, known_groups: set[str]) -> str:
        if not filepath:
            return ''
        raw = unquote(urlparse(filepath).path) if filepath.startswith(('file://', 'content://')) else filepath
        parts = [seg for seg in raw.replace('\\', '/').split('/') if seg]
        if len(parts) < 2:
            return ''
        parent = parts[-2]
        if parent in known_groups:
            return parent
        clean_base = (base_name or DEFAULT_SUBFOLDER).lstrip('.').lower()
        if len(parts) >= 3 and parts[-3].lstrip('.').lower() == clean_base and not parent.startswith('.'):
            return parent
        return ''

    def _card_from_download_record(self, rec: dict[str, Any], *, base_name: str = DEFAULT_SUBFOLDER,
                                   known_groups: set[str] | None = None) -> dict[str, Any]:
        url = str(rec.get('url') or '')
        vid = parse.extract_video_id(url) or f'dl-{rec.get("id") or 0}'
        meta = self.library.get_cached_meta(vid if parse.extract_video_id(url) else url)
        hist = self.library.get_history(vid) or (self.library.get_history(url) if url else None)
        title = str(rec.get('title') or '') or meta.get('title') or vid
        quality = str(rec.get('quality') or '')
        size = int(rec.get('size') or 0)
        exists = bool(rec.get('exists') and rec.get('filepath'))
        fp = str(rec.get('filepath') or '')
        grp = self._infer_group(fp, base_name, known_groups or set()) if exists else ''
        parts = [p for p in (quality, _fmt_size(size), grp, '文件丢失' if not exists else meta.get('author', '')) if p]
        resume = float(hist.position) if (hist is not None and not hist.completed and hist.position >= 3.0) else 0.0
        return {
            'id': vid,
            'title': title,
            'cover': meta.get('thumbnail', ''),
            'subtitle': ' · '.join(parts),
            'duration': meta.get('duration', ''),
            'watch_url': url or (parse.build_watch_url(vid) if vid.isdigit() else ''),
            'progress_text': hist.progress_text() if hist is not None else '',
            'local_uri': fp if exists else '',
            'local_quality': quality,
            'local_size': size,
            'record_id': int(rec.get('id') or 0),
            'downloaded': exists,
            'exists': exists,
            'group': grp,
            'resume_pos': resume,
        }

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
        local_idx = self._local_downloads_index()
        sections: list[dict[str, Any]] = []
        if data.banner is not None:
            sections.append({'title': '精选推荐', 'items': [self._enrich_card(_card_from_video(data.banner), local_idx)]})
        for cat in data.categories:
            if cat.videos:
                sections.append({
                    'title': cat.name or '推荐',
                    'items': [self._enrich_card(_card_from_video(v), local_idx) for v in cat.videos],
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
        local_idx = self._local_downloads_index()
        return {
            'items': [self._enrich_card(_card_from_video(v), local_idx) for v in res.videos],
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
        vid_guess = parse.extract_video_id(url) or raw_id
        local_idx = self._local_downloads_index()
        local_rec = local_idx.get(vid_guess) or local_idx.get(url)

        try:
            d = self.client.detail(url, use_cache=not force)
        except Exception:
            # 离线或未验证时：若本地已下载，直接返回离线详情与本地播放流
            if local_rec is None:
                raise
            meta = self.library.get_cached_meta(vid_guess)
            hist = self.library.get_history(vid_guess)
            resume_pos = float(hist.position) if (hist is not None and not hist.completed and hist.position >= 3.0) else 0.0
            fav_ids = [c.id for c in self.library.collections_containing(vid_guess)]
            q = str(local_rec.get('quality') or '')
            local_uri = str(local_rec.get('filepath') or '')
            return {
                'id': vid_guess,
                'title': str(local_rec.get('title') or '') or meta.get('title') or vid_guess,
                'cover': meta.get('thumbnail', ''),
                'author': meta.get('author', ''),
                'description': '当前处于离线模式，正在使用本地已下载视频文件。',
                'duration': meta.get('duration', ''),
                'watch_url': str(local_rec.get('url') or url),
                'tags': [],
                'streams': [{
                    'label': f'本地离线 ({q})' if q else '本地离线',
                    'height': 9999,
                    'url': local_uri,
                    'is_local': True,
                    'headers': {},
                }],
                'local_uri': local_uri,
                'related': [],
                'resume_pos': resume_pos,
                'in_watchlist': self.library.in_watchlist(vid_guess),
                'favorite_ids': fav_ids,
            }

        self.library.remember_video(d)
        vid = d.video_id or parse.extract_video_id(d.page_url)
        local_rec = local_rec or local_idx.get(vid) or local_idx.get(d.page_url)
        stream_headers = {
            'Referer': d.page_url,
            'User-Agent': self.client.user_agent,
        }
        streams: list[dict[str, Any]] = []
        local_uri = ''
        if local_rec is not None and local_rec.get('filepath'):
            local_uri = str(local_rec['filepath'])
            q = str(local_rec.get('quality') or '')
            streams.append({
                'label': f'本地离线 ({q})' if q else '本地离线',
                'height': 9999,
                'url': local_uri,
                'is_local': True,
                'headers': {},
            })
        for s in d.sources:
            if s.url:
                streams.append({
                    'label': s.label or (f'{s.height}p' if s.height > 0 else '默认'),
                    'height': int(s.height or 0),
                    'url': s.url,
                    'is_local': False,
                    'headers': dict(stream_headers),
                })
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
            'local_uri': local_uri,
            'related': [],
            'resume_pos': resume_pos,
            'in_watchlist': self.library.in_watchlist(vid or d.page_url),
            'favorite_ids': fav_ids,
        }

    def image(self, url: str) -> bytes | None:
        return self.client.image(str(url or ''))

    # ------------------------------------------------------------ 下载与本地下载库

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

    def _sync_nomedia(self, subfolder: str, hide: bool) -> dict[str, Any]:
        fn = getattr(self.context.tasks, 'ensure_nomedia', None)
        if not callable(fn):
            return {'ok': False, 'mode': 'unsupported', 'message': ''}
        try:
            res = fn(subfolder, bool(hide))
            return res if isinstance(res, dict) else {'ok': False, 'mode': 'error', 'message': ''}
        except Exception:  # noqa: BLE001
            return {'ok': False, 'mode': 'error', 'message': ''}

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
        videos: list[parse.HanimeVideo] = []
        for raw in items or ():
            if not isinstance(raw, dict):
                continue
            v = _video_from_payload(raw)
            if v.url:
                urls.append(v.url)
                videos.append(v)
        if videos:
            self.library.remember_many(videos)
        prefs = self._load_prefs()
        collection = self._find_collection(favorite_id, favorite_name)
        sub = self._effective_subfolder(subfolder, favorite_name=str(favorite_name or ''),
                                        favorite_id=str(favorite_id or ''))
        if effective_private(prefs, collection):
            self._sync_nomedia(sub, True)
        h = int(prefer_height) if prefer_height and int(prefer_height) > 0 else None
        submitted = self.context.tasks.add_urls(
            urls,
            prefer_height=h,
            auto_download=bool(auto_download),
            subfolder=sub or None,
        )
        return {'submitted': int(submitted), 'subfolder': sub}

    def downloads_snapshot(self, *, message: str = '', purged: int = 0) -> dict[str, Any]:
        prefs = self._load_prefs()
        base_name = str(prefs.get('download_subfolder') or DEFAULT_SUBFOLDER).lstrip('.') or DEFAULT_SUBFOLDER
        root_sub = self._group_root_subfolder(prefs)
        list_tasks_fn = getattr(self.context.tasks, 'list_tasks', None)
        tasks = list_tasks_fn(platform=PLATFORM_NAME) if callable(list_tasks_fn) else []
        groups_fn = getattr(self.context.tasks, 'local_groups', None)
        groups = groups_fn(root_sub) if callable(groups_fn) else []
        known_groups = {str(g.get('name') or '') for g in groups if isinstance(g, dict) and g.get('name')}
        rows = self._host_downloads(limit=1000)
        downloads = [self._card_from_download_record(r, base_name=base_name, known_groups=known_groups) for r in rows]
        missing_count = sum(1 for d in downloads if not d.get('exists'))
        active = sum(
            1 for t in tasks
            if str(t.get('status') or '') in ('queued', 'running', 'merging', 'converting', 'burning', 'saving', 'finishing')
        )
        out: dict[str, Any] = {
            'tasks': tasks,
            'downloads': downloads,
            'groups': groups,
            'active_count': active,
            'downloaded_count': len(downloads),
            'missing_count': missing_count,
            'root_subfolder': root_sub,
        }
        if message:
            out['message'] = message
        if purged:
            out['purged'] = int(purged)
        return out

    def download_action(self, action: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        p = payload if isinstance(payload, dict) else {}
        act = str(action or '').strip()
        msg = ''
        purged = 0
        task_act_map = {
            'task_pause': 'pause',
            'task_resume': 'resume',
            'task_cancel': 'cancel',
            'task_retry': 'retry',
            'task_remove': 'remove',
        }
        if act in task_act_map:
            tid = str(p.get('task_id') or '')
            if tid and callable(getattr(self.context.tasks, 'task_action', None)):
                self.context.tasks.task_action(tid, task_act_map[act])
        elif act == 'delete_downloads':
            rids = [int(x) for x in (p.get('record_ids') or ()) if str(x).isdigit()]
            del_file = bool(p.get('delete_file', False))
            fn = getattr(self.context.tasks, 'delete_download', None)
            if callable(fn):
                for rid in rids:
                    fn(rid, delete_file=del_file)
        elif act == 'purge_missing':
            fn = getattr(self.context.tasks, 'purge_missing_downloads', None)
            if callable(fn):
                purged = int(fn(platform=PLATFORM_NAME) or 0)
                msg = f'已清理 {purged} 条失效记录' if purged else '所有下载记录文件均有效'
        elif act == 'scan_local':
            fn = getattr(self.context.tasks, 'scan_local_downloads', None)
            if callable(fn):
                prefs = self._load_prefs()
                base_name = str(prefs.get('download_subfolder') or DEFAULT_SUBFOLDER).lstrip('.') or DEFAULT_SUBFOLDER
                cands: list[str] = [f'@app/{base_name}', base_name, f'.{base_name}', f'_.{base_name}']
                for c in self.library.collections():
                    sub_raw = clean_subfolder(c.subfolder).lstrip('.') if c.subfolder else ''
                    if sub_raw:
                        for x in (f'@app/{sub_raw}', sub_raw, f'.{sub_raw}', f'_.{sub_raw}'):
                            if x not in cands:
                                cands.append(x)
                for extra_dir in (prefs.get('extra_scan_dirs') or ()):
                    s_dir = str(extra_dir or '').strip()
                    if s_dir and s_dir not in cands:
                        cands.append(s_dir)
                res = fn(cands, platform=PLATFORM_NAME)
                if not isinstance(res, dict) or not res.get('ok'):
                    raise ValueError(str((res or {}).get('message') or '扫描本地视频失败'))
                msg = str(res.get('message') or '扫描完成')
        elif act in ('group_create', 'group_rename', 'group_delete'):
            fn = getattr(self.context.tasks, 'manage_local_group', None)
            if callable(fn):
                op = act.split('_', 1)[1]
                root_sub = self._group_root_subfolder()
                res = fn(
                    root_sub,
                    op,
                    str(p.get('name') or ''),
                    new_name=str(p.get('new_name') or ''),
                    delete_files=bool(p.get('delete_files', False)),
                )
                if not res.get('ok'):
                    raise ValueError(str(res.get('message') or '分组操作失败'))
                msg = str(res.get('message') or '')
        elif act == 'move_downloads':
            rids = [int(x) for x in (p.get('record_ids') or ()) if str(x).isdigit()]
            group_name = clean_subfolder(str(p.get('group') or '')).lstrip('.')
            root_sub = self._group_root_subfolder()
            target_sub = f'{root_sub}/{group_name}' if group_name else root_sub
            fn = getattr(self.context.tasks, 'move_download', None)
            moved_cnt = 0
            last_err = ''
            if callable(fn):
                for rid in rids:
                    res = fn(rid, target_sub)
                    if isinstance(res, dict) and res.get('ok'):
                        moved_cnt += 1
                    elif isinstance(res, dict) and res.get('message'):
                        last_err = str(res['message'])
            if moved_cnt == 0 and last_err:
                raise ValueError(last_err)
            dest_label = f'分组「{group_name}」' if group_name else '根目录'
            msg = f'已移动 {moved_cnt} 个视频到{dest_label}'
        elif act == 'export_local':
            fn = getattr(self.context.tasks, 'export_local', None)
            if callable(fn):
                res = fn(str(p.get('uri') or ''), str(p.get('name') or ''))
                if not res.get('ok'):
                    raise ValueError(str(res.get('message') or '导出失败'))
                msg = str(res.get('message') or '')
        elif act == 'open_local':
            uri = str(p.get('uri') or '')
            fn = getattr(self.context.tasks, 'open_local', None)
            if uri and callable(fn):
                fn(uri, reveal=bool(p.get('reveal', False)))
        else:
            raise ValueError(f'未知的下载操作：{act}')
        return self.downloads_snapshot(message=msg, purged=purged)

    # ------------------------------------------------------------ 本地库与队列

    def library_snapshot(self, nomedia_message: str = '') -> dict[str, Any]:
        prefs = self._load_prefs()
        local_idx = self._local_downloads_index()
        settings = {
            'separate_download_dir': bool(prefs.get('separate_download_dir', True)),
            'download_subfolder': str(prefs.get('download_subfolder') or 'hanime'),
            'per_favorite_subfolder': per_favorite_subfolder(prefs),
            'private_save': bool(prefs.get('private_save', False)),
            'use_app_private': bool(prefs.get('use_app_private', False)),
        }
        if nomedia_message:
            settings['nomedia_message'] = nomedia_message
        return {
            'watchlist': [self._enrich_card(_card_from_watch_item(it), local_idx) for it in self.library.watchlist()],
            'favorites': [
                {
                    'id': c.id,
                    'name': c.name,
                    'count': len(c.items),
                    'items': [self._enrich_card(_card_from_watch_item(it), local_idx) for it in c.items],
                    'subfolder': c.subfolder,
                    'private': c.private,
                }
                for c in self.library.collections()
            ],
            'history': [self._enrich_card(_card_from_history(h), local_idx) for h in self.library.history()],
            'settings': settings,
        }

    def library_action(self, action: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        p = payload if isinstance(payload, dict) else {}
        act = str(action or '').strip()
        nomedia_msg = ''

        if act == 'watchlist_add':
            vids = [_video_from_payload(it) for it in (p.get('items') or ()) if isinstance(it, dict)]
            self.library.remember_many(vids)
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
            fid = str(p.get('favorite_id') or '')
            kwargs: dict[str, Any] = {}
            if 'subfolder' in p:
                kwargs['subfolder'] = str(p.get('subfolder') or '')
            if 'private' in p:
                kwargs['private'] = p.get('private')
            self.library.update_collection_settings(fid, **kwargs)
            col = self.library.get_collection(fid)
            if col is not None:
                prefs = self._load_prefs()
                sub = resolve_subfolder(prefs, col)
                res = self._sync_nomedia(sub, effective_private(prefs, col))
                nomedia_msg = str(res.get('message') or '')
        elif act == 'fav_add':
            fav_ids = [str(x) for x in (p.get('favorite_ids') or ()) if x]
            vids = [_video_from_payload(it) for it in (p.get('items') or ()) if isinstance(it, dict)]
            self.library.remember_many(vids)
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
            self.library.remember_video(v)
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
            sub_input = str(p.get('download_subfolder') or '').strip().lstrip('.')
            prefs['separate_download_dir'] = bool(sub_input)
            prefs['download_subfolder'] = sub_input or 'hanime'
            per_fav = bool(p.get('per_favorite_subfolder',
                                 prefs.get('per_favorite_subfolder', prefs.get('collection_subfolder', False))))
            prefs['per_favorite_subfolder'] = per_fav
            prefs['collection_subfolder'] = per_fav
            if 'private_save' in p:
                prefs['private_save'] = bool(p.get('private_save'))
            if 'use_app_private' in p:
                prefs['use_app_private'] = bool(p.get('use_app_private'))
            self._save_prefs(prefs)
            resolved = resolve_subfolder(prefs)
            res = self._sync_nomedia(resolved, bool(prefs.get('private_save', False)))
            nomedia_msg = str(res.get('message') or '')
        elif act == 'clear_cache':
            self.client.clear_cache()
        else:
            raise ValueError(f'未知的本地库操作：{act}')

        return self.library_snapshot(nomedia_message=nomedia_msg)

    def queue_build(
        self,
        source: str = 'watchlist',
        mode: str = 'sequential',
        favorite_id: str = '',
        start_id: str = '',
        local_only: bool = False,
    ) -> dict[str, Any]:
        local_idx = self._local_downloads_index()
        if source == 'downloads':
            cards = [
                self._card_from_download_record(r)
                for r in self._host_downloads(limit=400)
                if r.get('exists') and r.get('filepath')
            ]
        elif source == 'favorite':
            col = self.library.get_collection(str(favorite_id or ''))
            raw_items = list(col.items) if col else []
            cards = [self._enrich_card(_card_from_watch_item(it), local_idx) for it in raw_items]
        else:
            raw_items = list(self.library.watchlist())
            cards = [self._enrich_card(_card_from_watch_item(it), local_idx) for it in raw_items]
        if local_only:
            cards = [c for c in cards if c.get('local_uri')]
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
