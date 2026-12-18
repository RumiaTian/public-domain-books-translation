#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cloud_import.py — 云端沙箱校审产物一键校验与回灌脚本。

功能：
1. 读取一个或多个云端输出的 review_done_*.zip（或目录内的全部 *.zip）；
2. 自动过滤 .all.zh-CN.md、原文/、校审待办.md、校审认领.md 等非目标或危险条目；
3. 落盘前执行四重硬门禁：章节完整性、原文块与英文标题逐字零改动、
   review_mcp 进程内双语结构校验、全书 EN==CN 段落对齐与审核报告元数据校验；
4. 原子写入 译文/*.zh-CN.md、术语表.md、审核报告.md，运行 precheck_review.py；
5. 按 cloud_result*.json 定向勾选根目录 校审待办.md 对应书目行；
6. 调用 package_finished_books.py 重打含原书插图的双语 EPUB，并在批次末尾刷新总控看板。
"""
import argparse
import glob
import io
import json
import os
import posixpath
import re
import subprocess
import sys
import time
import unicodedata
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MCP_DIR = os.path.join(ROOT, "mcp")
SCRIPTS_DIR = os.path.join(ROOT, "scripts")
PROJ_DIR = os.path.join(ROOT, "翻译项目")

sys.path.insert(0, MCP_DIR)
import review_mcp as rm  # noqa: E402


def _nfc(s):
    return unicodedata.normalize("NFC", s)


def _is_safe_zip_member(name):
    norm = posixpath.normpath(name.replace("\\", "/"))
    if norm.startswith("/") or norm.startswith("..") or "/../" in f"/{norm}/":
        return False
    return True


def _extract_en_invariant(text):
    """提取全篇 ===Original=== 块与块外英文标题，用于与本地逐字比对。"""
    lines, blocks = rm._parse_bilingual_doc(text)
    origs = []
    block_heading_indices = set()
    for b in blocks:
        view = rm._block_view(lines, b)
        origs.append(view["original"])
        if b["heading_idx"] is not None:
            block_heading_indices.add(b["heading_idx"])

    # 覆盖块内外全部标题行的英文部分，防止块外标题被篡改
    in_block_line = [False] * len(lines)
    for b in blocks:
        for idx in range(b["orig_start"], b["orig_end"]):
            in_block_line[idx] = True
        for idx in range(b["zh_start"], b["zh_end"]):
            in_block_line[idx] = True

    en_headings = []
    for idx, ln in enumerate(lines):
        if in_block_line[idx]:
            continue
        hashes, t_en, _t_zh, _sep = rm._split_title(ln)
        if hashes:
            en_headings.append((hashes, t_en))

    asymmetric = []
    for b in blocks:
        v = rm._block_view(lines, b)
        if v["orig_paras"] != v["zh_paras"]:
            asymmetric.append((b["i"], v["orig_paras"], v["zh_paras"]))
    return origs, en_headings, asymmetric, len(blocks)


def _collect_zip_paths(inputs):
    zips = []
    seen = set()
    for raw in inputs:
        p = os.path.abspath(raw)
        if os.path.isdir(p):
            candidates = sorted(glob.glob(os.path.join(p, "*.zip")))
        elif os.path.isfile(p) and p.lower().endswith(".zip"):
            candidates = [p]
        else:
            raise FileNotFoundError(f"找不到有效的 zip 文件或目录: {raw}")
        for c in candidates:
            if os.path.basename(c).startswith("._"):
                continue
            if c not in seen:
                seen.add(c)
                zips.append(c)
    if not zips:
        raise FileNotFoundError("未在输入路径中找到任何 .zip 文件")
    return zips


def _build_todo_note(meta):
    raw_grade = str(meta.get("grade") or "").strip()
    grade = raw_grade.split()[0] if raw_grade else ""
    date_str = str(meta.get("review_date") or "").strip() or time.strftime("%Y-%m-%d")
    note = str(meta.get("summary_note") or "").strip().rstrip("。")
    if not note:
        return f"{date_str} 已校审修订，定级 {grade}" if grade else f"{date_str} 已校审修订"
    if not re.match(r"^\d{4}-\d{2}-\d{2}\b", note):
        note = f"{date_str} {note}"
    if grade and "定级" not in note and "评级" not in note:
        note = f"{note}，定级 {grade}"
    return note


def _parse_zip_archive(zip_path, label=None):
    """解析单个 zip（支持嵌套 .zip），返回 {project: {"meta": dict, "chapters": {orig_fn: text}, "glossary": str|None, "report": str|None, "skipped": list}}。"""
    books = {}
    metas_by_proj = {}
    skipped_global = []
    display_label = label or (zip_path if isinstance(zip_path, str) else "<memory>")

    with zipfile.ZipFile(zip_path, "r") as z:
        members = z.namelist()
        for raw_name in members:
            if raw_name.endswith("/") or os.path.basename(raw_name).startswith("._"):
                continue
            if not _is_safe_zip_member(raw_name):
                raise ValueError(f"{display_label} 包含非法路径: {raw_name}")
            norm_name = _nfc(raw_name.replace("\\", "/").lstrip("./"))
            base = posixpath.basename(norm_name)

            if base.lower().endswith(".zip"):
                nested_books = _parse_zip_archive(
                    io.BytesIO(z.read(raw_name)),
                    label=f"{display_label}::{norm_name}",
                )
                for nproj, npayload in nested_books.items():
                    books[nproj] = npayload
                continue

            if re.fullmatch(r"cloud_result.*\.json", base):
                data = json.loads(z.read(raw_name).decode("utf-8"))
                proj = _nfc(str(data.get("project") or "").strip())
                if not proj:
                    raise ValueError(f"{display_label} 中的 {raw_name} 缺少 project 字段")
                metas_by_proj[proj] = data
                continue

            parts = norm_name.split("/")
            if len(parts) < 3 or parts[0] != "翻译项目":
                skipped_global.append(raw_name)
                continue

            proj = parts[1]
            sub = "/".join(parts[2:])
            entry = books.setdefault(proj, {"meta": {}, "chapters": {}, "glossary": None, "report": None, "skipped": []})

            if sub.startswith("原文/") or base == "校审认领.md" or base == "校审待办.md":
                entry["skipped"].append(raw_name)
                continue

            if sub.startswith("译文/"):
                if base.endswith(".all.zh-CN.md"):
                    entry["skipped"].append(f"{raw_name} (合并文件自动跳过)")
                    continue
                if base.endswith(".zh-CN.md") and "/" not in sub[len("译文/"):]:
                    orig_fn = base[:-len(".zh-CN.md")] + ".md"
                    entry["chapters"][orig_fn] = z.read(raw_name).decode("utf-8")
                else:
                    entry["skipped"].append(raw_name)
            elif sub == "术语表.md":
                entry["glossary"] = z.read(raw_name).decode("utf-8")
            elif sub == "审核报告.md":
                entry["report"] = z.read(raw_name).decode("utf-8")
            else:
                entry["skipped"].append(raw_name)

    for proj, meta in metas_by_proj.items():
        if proj not in books:
            raise ValueError(f"{display_label} 中存在 {proj} 的 result json，但未找到对应 翻译项目/{proj}/ 文件")
        books[proj]["meta"] = meta

    for proj, entry in books.items():
        if "skipped_global" not in entry:
            entry["skipped_global"] = list(skipped_global)
    return books


def _verify_book(project, payload, allow_para_diff=False, allow_en_repair=False):
    """在写入任何本地文件之前执行全部硬门禁校验；失败抛出 ValueError。"""
    pdir = rm._proj_path(project)
    local_chapters = rm._chapter_list(project)
    if not local_chapters:
        raise ValueError(f"{project}: 本地未找到章节列表")

    zip_chapters = payload["chapters"]
    expected_names = [fn for fn, _zhp, _kb in local_chapters]
    missing = [fn for fn in expected_names if fn not in zip_chapters]
    if missing:
        raise ValueError(f"{project}: 压缩包缺少 {len(missing)} 个章节，示例: {missing[:5]}")

    extra = sorted(set(zip_chapters.keys()) - set(expected_names))
    if extra:
        raise ValueError(f"{project}: 压缩包包含本地不存在的多余章节: {extra[:5]}")

    report_txt = payload.get("report")
    if not report_txt or not report_txt.strip():
        raise ValueError(f"{project}: 压缩包缺少 审核报告.md")
    missing_meta, date_str, parsed_grade = rm._validate_report_meta(report_txt)
    if missing_meta:
        raise ValueError(f"{project}: 审核报告.md 缺少必需字段: {'、'.join(missing_meta)}")

    total_blocks = 0
    total_asym = []
    struct_fails = []

    for orig_fn, local_zhp, _kb in local_chapters:
        if not os.path.isfile(local_zhp):
            raise ValueError(f"{project}: 本地译文缺失 {local_zhp}")
        local_txt = rm._read_text(local_zhp)
        zip_txt = zip_chapters[orig_fn]

        l_origs, l_heads, _l_asym, _lb = _extract_en_invariant(local_txt)
        z_origs, z_heads, z_asym, z_blocks = _extract_en_invariant(zip_txt)

        if l_origs != z_origs:
            if allow_en_repair:
                print(f"[放行原文修复] {project}: {orig_fn} 的 ===Original=== 块已按允许清单放行")
            else:
                raise ValueError(f"{project}: {orig_fn} 的 ===Original=== 块与本地不一致，拒绝回灌")
        if l_heads != z_heads:
            if allow_en_repair:
                print(f"[放行标题修复] {project}: {orig_fn} 的章节英文标题已按允许清单放行")
            else:
                raise ValueError(f"{project}: {orig_fn} 的章节英文标题与本地不一致，拒绝回灌")

        ok, _susp, checker_msg = rm._run_checker(local_zhp, text=zip_txt)
        if not ok:
            struct_fails.append(f"{orig_fn}: {checker_msg}")

        if z_asym:
            for bi, en_p, cn_p in z_asym:
                total_asym.append(f"{orig_fn}#B{bi}({en_p}!={cn_p})")
        total_blocks += z_blocks

    if struct_fails:
        raise ValueError(f"{project}: 双语结构校验未通过（{len(struct_fails)} 篇）: {struct_fails[0]}")
    if total_asym and not allow_para_diff:
        raise ValueError(f"{project}: 存在 {len(total_asym)} 处段落不对称（可用 --allow-para-diff 跳过）: {total_asym[:5]}")

    meta = dict(payload.get("meta") or {})
    meta.setdefault("project", project)
    meta.setdefault("review_date", date_str)
    if not meta.get("grade") and parsed_grade:
        meta["grade"] = parsed_grade.split()[0]

    return {
        "project": project,
        "chapters": len(local_chapters),
        "blocks": total_blocks,
        "date": date_str,
        "grade": meta.get("grade") or parsed_grade,
        "meta": meta,
        "local_chapters": local_chapters,
    }


def _apply_book(project, payload, verified, rebuild_epub=True):
    pdir = rm._proj_path(project)
    written_chapters = 0
    for orig_fn, local_zhp, _kb in verified["local_chapters"]:
        new_txt = payload["chapters"][orig_fn]
        old_txt = rm._read_text(local_zhp)
        if new_txt != old_txt:
            rm._write_atomic(local_zhp, new_txt)
            written_chapters += 1

    if payload.get("glossary") is not None:
        rm._write_atomic(os.path.join(pdir, "术语表.md"), payload["glossary"])
    rm._write_atomic(os.path.join(pdir, "审核报告.md"), payload["report"])

    # 移除可能残留的本地认领锁与旧通读账本
    rm._release_lock(project, force=True)
    rm._clear_read_state(project)

    # 运行 precheck_review.py 汇报摘要
    pre_out = rm._run_precheck(project)
    pre_lines = [ln for ln in pre_out.splitlines() if "块:" in ln or "不对称" in ln]

    note = _build_todo_note(verified["meta"])
    todo_ok, todo_msg = rm._mark_todo_done(project, grade=str(verified["grade"]), summary_note=note)
    if not todo_ok:
        raise RuntimeError(f"{project}: 勾选 校审待办.md 失败: {todo_msg}")

    epub_status = "跳过"
    if rebuild_epub:
        packager = os.path.join(SCRIPTS_DIR, "package_finished_books.py")
        r = subprocess.run(
            [sys.executable, packager, "--project", project, "--force"],
            capture_output=True, encoding="utf-8", errors="replace", timeout=300, cwd=ROOT, env=rm._subproc_env(),
        )
        if r.returncode != 0:
            raise RuntimeError(f"{project}: EPUB 打包失败:\n{(r.stderr or '') + (r.stdout or '')}")
        out_lines = [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()]
        epub_status = out_lines[-1] if out_lines else "打包成功"

    return {
        "written_chapters": written_chapters,
        "precheck_line": pre_lines[0].strip() if pre_lines else "precheck ok",
        "todo_status": todo_msg,
        "epub_status": epub_status,
    }


def main():
    parser = argparse.ArgumentParser(description="校验并回灌云端沙箱校审结果 zip 包")
    parser.add_argument("inputs", nargs="+", help="一个或多个 review_done_*.zip 路径，或包含它们的目录")
    parser.add_argument("--dry-run", action="store_true", help="仅运行硬门禁校验，不写入任何本地文件")
    parser.add_argument("--no-epub", action="store_true", help="跳过重打双语 EPUB")
    parser.add_argument("--no-refresh", action="store_true", help="跳过刷新 Plan.md 与根 translation_queue.csv")
    parser.add_argument("--allow-para-diff", action="store_true", help="允许存在 EN/CN 段落数差异")
    parser.add_argument("--skip-done", action="store_true", help="跳过 校审待办.md 中已勾选 [x] 的书籍")
    parser.add_argument("--allow-en-repair", action="append", default=[], help="显式放行指定项目名（可重复传入）的 ===Original=== 或英文标题修复差异")
    args = parser.parse_args()

    zip_paths = _collect_zip_paths(args.inputs)
    merged_books = {}
    for zp in zip_paths:
        parsed = _parse_zip_archive(zp)
        for proj, payload in parsed.items():
            if proj in merged_books:
                print(f"[提示] 项目 {proj} 在多个压缩包中出现，采用较后传入的包: {os.path.basename(zp)}")
            payload["source_zip"] = os.path.basename(zp)
            merged_books[proj] = payload

    if not merged_books:
        print("未在输入压缩包中解析到任何 翻译项目/<项目名>/ 数据", file=sys.stderr)
        sys.exit(1)

    if args.skip_done:
        done_projects = {_nfc(e["project"]) for e in rm._read_todo_entries() if e["checked"]}
        skipped_done_count = sum(1 for proj in merged_books if _nfc(proj) in done_projects)
        if skipped_done_count:
            merged_books = {proj: payload for proj, payload in merged_books.items() if _nfc(proj) not in done_projects}
            print(f"[跳过已结案] 共跳过 {skipped_done_count} 本已在 校审待办.md 勾选 [x] 的书目")
        if not merged_books:
            print("所有输入书目均已在 校审待办.md 勾选完成，无需回灌。")
            return

    en_repair_set = {_nfc(p) for p in args.allow_en_repair}
    verified_list = []
    for proj, payload in merged_books.items():
        skipped = payload.get("skipped", []) + payload.get("skipped_global", [])
        if skipped:
            print(f"[过滤] {proj} 跳过非目标条目: {', '.join(skipped[:5])}" + (f" 等共 {len(skipped)} 项" if len(skipped) > 5 else ""))
        info = _verify_book(proj, payload, allow_para_diff=args.allow_para_diff, allow_en_repair=(_nfc(proj) in en_repair_set))
        verified_list.append((proj, payload, info))
        print(f"[门禁通过] {proj} | {info['chapters']} 章 {info['blocks']} 块 | 日期={info['date']} | 等级={info['grade']} | 来源={payload['source_zip']}")

    if args.dry_run:
        print(f"\nDRY-RUN 完成：共校验通过 {len(verified_list)} 本书，未修改任何本地文件。")
        return

    results = []
    for proj, payload, info in verified_list:
        res = _apply_book(proj, payload, info, rebuild_epub=not args.no_epub)
        results.append((proj, info, res))
        print(f"[已回灌] {proj} | 写入变更章 {res['written_chapters']}/{info['chapters']} | {res['todo_status']} | {res['epub_status']}")

    if not args.no_refresh:
        refresher = os.path.join(SCRIPTS_DIR, "refresh_progress.py")
        r = subprocess.run(
            [sys.executable, refresher],
            capture_output=True, encoding="utf-8", errors="replace", timeout=180, cwd=ROOT, env=rm._subproc_env(),
        )
        if r.returncode != 0:
            print("刷新总控看板失败:\n" + (r.stderr or "") + (r.stdout or ""), file=sys.stderr)
            sys.exit(1)
        print("[看板已刷新] Plan.md 与根 translation_queue.csv 已更新")

    print("\n=== 回灌汇总 ===")
    for proj, info, res in results:
        print(f"- {proj} | {info['chapters']} 章/{info['blocks']} 块 | 等级 {info['grade']} | {res['todo_status']} | {res['epub_status']}")


if __name__ == "__main__":
    main()
