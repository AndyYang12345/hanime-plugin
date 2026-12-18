"""Hanime 下载子目录策略：全局私密开关 + 收藏夹自定义目录 / 私密覆盖。

规则：
- 全局 prefs.private_save 打开时，基准子目录名前加 "."（默认 hanime → .hanime），关闭回到 hanime。
- 收藏夹可以单独覆盖私密设置（collection.private：None 继承全局，True 私密，False 普通）。
- 收藏夹可以自定义目录名（collection.subfolder），私密时在该目录名前加 "."；
  不填时沿用「按收藏夹名再分一层子目录」或全局子目录。
"""
from __future__ import annotations

from typing import Any

DEFAULT_SUBFOLDER = 'hanime'


def clean_subfolder(raw: Any) -> str:
    """清洗相对子目录名：保留开头的点（隐藏目录），拒绝 .. 越界、绝对路径和非法字符。"""
    if not isinstance(raw, str):
        return ''
    text = raw.strip().replace('\\', '/')
    if not text or text.startswith('/'):
        return ''
    parts: list[str] = []
    for seg in text.split('/'):
        seg = seg.strip()
        if not seg or seg == '.':
            continue
        if seg == '..' or ':' in seg:
            return ''
        clean = ''.join('_' if ch in '<>:"|?*' or ord(ch) < 32 else ch for ch in seg)
        clean = clean.strip(' ').rstrip('. ')      # Windows 不允许结尾的点/空格；开头的点保留
        if not clean or clean.strip('.') == '':
            return ''
        parts.append(clean[:80])
        if len(parts) >= 3:
            break
    return '/'.join(parts)


def per_favorite_subfolder(prefs: dict[str, Any] | None) -> bool:
    p = prefs or {}
    if 'per_favorite_subfolder' in p:
        return bool(p.get('per_favorite_subfolder'))
    return bool(p.get('collection_subfolder', False))


def effective_private(prefs: dict[str, Any] | None, collection: Any = None) -> bool:
    if collection is not None:
        flag = getattr(collection, 'private', None)
        if flag is not None:
            return bool(flag)
    return bool((prefs or {}).get('private_save', False))


def _with_privacy(name: str, private: bool) -> str:
    if not name:
        return ''
    first, sep, rest = name.partition('/')
    core = first.lstrip('.')
    if not core:
        return ''
    if private:
        core = '.' + core
    return core + (sep + rest if sep else '')


def resolve_subfolder(prefs: dict[str, Any] | None, collection: Any = None) -> str:
    """返回这次下载的相对子目录；'' 表示直接用宿主下载根目录。"""
    p = prefs or {}
    private = effective_private(p, collection)
    custom = clean_subfolder(getattr(collection, 'subfolder', '') if collection is not None else '')
    if custom:
        return _with_privacy(custom, private)
    if not bool(p.get('separate_download_dir', True)) and not private:
        return ''
    base = clean_subfolder(p.get('download_subfolder') or DEFAULT_SUBFOLDER) or DEFAULT_SUBFOLDER
    name = _with_privacy(base, private)
    if collection is not None and per_favorite_subfolder(p):
        col_name = clean_subfolder(getattr(collection, 'name', '') or '')
        if col_name:
            name = f'{name}/{col_name}'
    return name
