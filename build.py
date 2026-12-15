#!/usr/bin/env python3
"""打包 Hanime 插件为可被 link-downloader 安装的独立 zip 包。"""
from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TOP_FILES = ('plugin.json', 'LICENSE', 'NOTICE.md')
INCLUDE_DIRS = ('src', 'vendor')


def _should_skip(path: Path) -> bool:
    if '__pycache__' in path.parts:
        return True
    if path.suffix in ('.pyc', '.pyo'):
        return True
    if path.name in ('.DS_Store', 'Thumbs.db'):
        return True
    return False


def build_zip(out_dir: Path | None = None) -> Path:
    manifest_path = ROOT / 'plugin.json'
    if not manifest_path.is_file():
        raise FileNotFoundError(f'缺少 {manifest_path}')
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    plugin_id = manifest['id']
    version = manifest['version']

    dest_dir = out_dir or (ROOT / 'dist')
    dest_dir.mkdir(parents=True, exist_ok=True)
    zip_path = dest_dir / f'{plugin_id}-{version}.zip'

    entries: list[tuple[str, Path]] = []
    for name in TOP_FILES:
        p = ROOT / name
        if not p.is_file():
            raise FileNotFoundError(f'缺少必需文件：{p}')
        entries.append((name, p))

    for dname in INCLUDE_DIRS:
        base = ROOT / dname
        if not base.is_dir():
            raise FileNotFoundError(f'缺少必需目录：{base}')
        for f in sorted(base.rglob('*')):
            if not f.is_file() or f.is_symlink() or _should_skip(f):
                continue
            rel = f.relative_to(ROOT).as_posix()
            entries.append((rel, f))

    with zipfile.ZipFile(zip_path, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for arcname, src in entries:
            zf.write(src, arcname=arcname)

    return zip_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='构建 Hanime 插件 zip 包')
    parser.add_argument('-o', '--out-dir', default='', help='输出目录（默认 dist/）')
    args = parser.parse_args(argv)
    out = Path(args.out_dir).resolve() if args.out_dir else None
    zip_path = build_zip(out)
    size_kb = zip_path.stat().st_size / 1024
    print(f'已生成插件包：{zip_path} ({size_kb:.1f} KB)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
