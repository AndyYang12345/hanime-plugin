"""Hanime 下载子目录策略：插件独立私有库 + 外部点号隐藏目录（兼容鸿蒙/安卓/Linux）。

规则：
- 开启「插件独立私有库（prefs.use_app_private）」时，返回 `@app/<子目录>`（如 `@app/hanime`、`@app/hanime/精选`）：
  完全独立于宿主下载目录设置，系统图库永不收录，支持完整的创建分组/移动文件/物理删除；
- 未开启独立私有库、但开启「私密模式（prefs.private_save 或 collection.private）」时，
  在外部目录名前加 `.`（如 `.hanime`、`.精选`），适配鸿蒙等无法创建 `.nomedia`（会被强制改名为 `_.nomedia`）的系统；
- 普通模式返回常规相对子目录（如 `hanime`、`hanime/精选`）。
"""
from __future__ import annotations

from typing import Any

DEFAULT_SUBFOLDER = 'hanime'


def clean_subfolder(raw: Any) -> str:
    """清洗相对子目录名：拒绝 .. 越界、绝对路径、@app 前缀篡改和非法字符。"""
    if not isinstance(raw, str):
        return ''
    text = raw.strip().replace('\\', '/')
    if text == '@app':
        return ''
    if text.startswith('@app/'):
        text = text[5:]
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
        clean = clean.strip(' ').rstrip('. ')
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


def _with_dot(name: str, hidden: bool) -> str:
    if not name:
        return ''
    first, sep, rest = name.partition('/')
    core = first.lstrip('.')
    if not core:
        return ''
    if hidden:
        core = '.' + core
    return core + (sep + rest if sep else '')


def resolve_root_subfolder(prefs: dict[str, Any] | None, *, force_app_private: bool = False) -> str:
    """返回插件下载根目录（供本地分组文件夹管理使用）。"""
    p = prefs or {}
    use_app_private = force_app_private or bool(p.get('use_app_private', False))
    base = _with_dot(clean_subfolder(p.get('download_subfolder') or DEFAULT_SUBFOLDER) or DEFAULT_SUBFOLDER, False)
    if use_app_private:
        return f'@app/{base}' if base else '@app'
    private = bool(p.get('private_save', False))
    if not bool(p.get('separate_download_dir', True)) and not private:
        return ''
    return _with_dot(base, private)


def resolve_subfolder(prefs: dict[str, Any] | None, collection: Any = None) -> str:
    """返回本次下载的相对子目录；开启 App 私有库时带 @app/ 前缀，外部私密模式带点号前缀。"""
    p = prefs or {}
    use_app_private = bool(p.get('use_app_private', False))
    private = effective_private(p, collection)
    custom = _with_dot(clean_subfolder(getattr(collection, 'subfolder', '') if collection is not None else ''), False)
    if custom:
        name = custom
    elif not bool(p.get('separate_download_dir', True)) and not use_app_private and not private:
        return ''
    else:
        base = _with_dot(clean_subfolder(p.get('download_subfolder') or DEFAULT_SUBFOLDER) or DEFAULT_SUBFOLDER, False)
        name = base
        if collection is not None and per_favorite_subfolder(p):
            col_name = _with_dot(clean_subfolder(getattr(collection, 'name', '') or ''), False)
            if col_name:
                name = f'{name}/{col_name}'
    if use_app_private:
        return f'@app/{name}' if name else '@app'
    return _with_dot(name, private)
