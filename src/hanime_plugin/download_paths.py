"""Hanime 下载子目录策略：固定子目录名 + .nomedia 私密标记 + App 私有库兜底。

规则：
- 目录名保持固定不变（默认 hanime），开启/关闭私密模式不再改名为 .hanime，避免已下载文件因目录迁移失联；
- 开启私密模式（全局 prefs.private_save 或收藏夹 collection.private）时，由宿主在对应目录内原地写入/移除 .nomedia；
- 移动端若开启 prefs.use_app_private，则返回 @app/<子目录>，交由宿主保存到 Android/data 应用专属目录（系统图库天生永不扫描）。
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


def _strip_leading_dot(name: str) -> str:
    if not name:
        return ''
    first, sep, rest = name.partition('/')
    core = first.lstrip('.')
    if not core:
        return ''
    return core + (sep + rest if sep else '')


def resolve_subfolder(prefs: dict[str, Any] | None, collection: Any = None) -> str:
    """返回本次下载的相对子目录（固定目录名，不再因私密开关改名）；开启 App 私有库时带 @app/ 前缀。"""
    p = prefs or {}
    use_app_private = bool(p.get('use_app_private', False))
    custom = _strip_leading_dot(clean_subfolder(getattr(collection, 'subfolder', '') if collection is not None else ''))
    if custom:
        name = custom
    elif not bool(p.get('separate_download_dir', True)) and not use_app_private:
        return ''
    else:
        base = _strip_leading_dot(clean_subfolder(p.get('download_subfolder') or DEFAULT_SUBFOLDER)) or DEFAULT_SUBFOLDER
        name = base
        if collection is not None and per_favorite_subfolder(p):
            col_name = _strip_leading_dot(clean_subfolder(getattr(collection, 'name', '') or ''))
            if col_name:
                name = f'{name}/{col_name}'
    if use_app_private:
        return f'@app/{name}' if name else '@app'
    return name
