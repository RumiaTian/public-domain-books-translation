#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
epub_paths.py — 统一解析「原书EPUB/」与「翻译结果EPUB/」同级目录路径（兼容旧版 翻译项目/<项目>/原书&翻译后/）。
"""
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJ_DIR = os.path.join(ROOT, "翻译项目")
ORIG_EPUB_DIR = os.path.join(ROOT, "原书EPUB")
TRANS_EPUB_DIR = os.path.join(ROOT, "翻译结果EPUB")
ORIG_EPUB_MAP_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "orig_epub_map.json")

_ORIG_MAP_CACHE = None


def _load_orig_map():
    global _ORIG_MAP_CACHE
    if _ORIG_MAP_CACHE is not None:
        return _ORIG_MAP_CACHE
    if os.path.isfile(ORIG_EPUB_MAP_PATH):
        try:
            with open(ORIG_EPUB_MAP_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                _ORIG_MAP_CACHE = data
                return _ORIG_MAP_CACHE
        except Exception:
            pass
    _ORIG_MAP_CACHE = {}
    return _ORIG_MAP_CACHE


def _slugify(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def find_orig_epubs(pname, pdir=None):
    """返回指定项目对应的英文原书 EPUB 绝对路径列表（优先查 原书EPUB/ + 索引，兜底查旧目录）。"""
    omap = _load_orig_map()
    mapped = omap.get(pname)
    if mapped:
        names = mapped if isinstance(mapped, list) else [mapped]
        found = [os.path.join(ORIG_EPUB_DIR, n) for n in names if os.path.isfile(os.path.join(ORIG_EPUB_DIR, n))]
        if found:
            return found

    # 兜底1：按 "Author - Title - 中文名" 生成 slug 在 原书EPUB/ 匹配
    if os.path.isdir(ORIG_EPUB_DIR) and " - " in pname:
        parts = pname.split(" - ")
        if len(parts) >= 2:
            prefix = f"{_slugify(parts[0])}_{_slugify(parts[1])}"
            cands = sorted(
                os.path.join(ORIG_EPUB_DIR, f)
                for f in os.listdir(ORIG_EPUB_DIR)
                if f.endswith(".epub") and f.lower().startswith(prefix)
            )
            if cands:
                return cands

    # 兜底2：旧目录 翻译项目/<项目>/原书&翻译后/ 或 原书/
    proj_path = pdir or os.path.join(PROJ_DIR, pname)
    for sub in ("原书&翻译后", "原书"):
        d = os.path.join(proj_path, sub)
        if not os.path.isdir(d):
            continue
        eps = [
            os.path.join(d, f)
            for f in sorted(os.listdir(d))
            if f.endswith(".epub") and f != f"{pname}.epub" and not any("\u4e00" <= c <= "\u9fff" for c in f)
        ]
        if eps:
            return eps
    return []


def find_orig_epub(pname, pdir=None):
    eps = find_orig_epubs(pname, pdir)
    return eps[0] if eps else None


def trans_epub_path(pname, filename=None):
    """返回翻译结果双语 EPUB 的标准输出路径（翻译结果EPUB/<filename>）。"""
    os.makedirs(TRANS_EPUB_DIR, exist_ok=True)
    return os.path.join(TRANS_EPUB_DIR, filename or f"{pname}.epub")


def find_trans_epubs(pname, pdir=None):
    """返回 [(filename, size_kb, rel_path)]，优先查 翻译结果EPUB/，兜底查旧目录。"""
    expected = f"{pname}.epub"
    fp = os.path.join(TRANS_EPUB_DIR, expected)
    if os.path.isfile(fp):
        return [(expected, os.path.getsize(fp) / 1024.0, f"翻译结果EPUB/{expected}")]

    proj_path = pdir or os.path.join(PROJ_DIR, pname)
    for sub in ("原书&翻译后", ""):
        d = os.path.join(proj_path, sub) if sub else proj_path
        if not os.path.isdir(d):
            continue
        efp = os.path.join(d, expected)
        if os.path.isfile(efp):
            rel = f"翻译项目/{pname}/{sub}/{expected}" if sub else f"翻译项目/{pname}/{expected}"
            return [(expected, os.path.getsize(efp) / 1024.0, rel)]
        for f in sorted(os.listdir(d)):
            if f.endswith(".epub") and any("\u4e00" <= c <= "\u9fff" for c in f):
                ffp = os.path.join(d, f)
                rel = f"翻译项目/{pname}/{sub}/{f}" if sub else f"翻译项目/{pname}/{f}"
                return [(f, os.path.getsize(ffp) / 1024.0, rel)]
    return []
