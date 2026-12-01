#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
review_mcp.py — 全库逐书校审与修订 MCP 服务器（零第三方依赖，stdio JSON-RPC 2.0）

设计目标：
1. 机械保护原文：块级修订与全书批量替换严格限定在 ===Chinese=== 块与标题中文部分（"/" 右侧），
   严禁改动 原文/ 或 ===Original=== 英文原文；每次写入自动内联跑 check_bilingual.py，结构违规自动回滚。
2. 省 token / 大书分页：review_begin 一键聚合「项目说明 + 术语表 + 旧审核报告 + precheck_review 预检 +
   全章结构/数字锚点汇总」；review_get_blocks 按 46KB 安全分页返回块对，避免撞客户端 50KB 截断上限。
3. 确定性认领与闭环收尾：复用 校审待办.md 勾选状态 + 翻译项目/<书>/校审认领.md 书级锁（与翻译阶段
   认领.md 隔离），review_finish_book 一键完成全章校验 → 按需重打 EPUB → 勾选待办 → 清锁 → 刷新 Plan.md。

工具清单（8 个）：
  review_claim_book(project?, worker?)
  review_begin(project, worker?)
  review_get_blocks(project, file, start_block?, max_blocks?, worker?)
  review_search_book(project, query, is_regex?, scope?, max_hits?, worker?)
  review_patch_blocks(project, file, patches, worker?)
  review_replace_in_book(project, old_text, new_text, files?, is_regex?, dry_run?, worker?)
  review_update_docs(project, report_content?, glossary_content?, worker?)
  review_finish_book(project, grade?, summary_note?, rebuild_epub?, refresh_board?, worker?)
"""
import csv
import json
import os
import re
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager

try:
    import fcntl

    def _lock_handle(f):
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)

    def _unlock_handle(f):
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
except ImportError:
    try:
        import msvcrt

        def _lock_handle(f):
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)

        def _unlock_handle(f):
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    except ImportError:
        def _lock_handle(f):
            pass

        def _unlock_handle(f):
            pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJ_DIR = os.path.join(ROOT, "翻译项目")
TODO_MD = os.path.join(ROOT, "校审待办.md")
CHECKER = os.path.join(ROOT, "scripts", "check_bilingual.py")
PRECHECK = os.path.join(ROOT, "scripts", "precheck_review.py")
PACKAGER = os.path.join(ROOT, "scripts", "package_finished_books.py")
REFRESHER = os.path.join(ROOT, "scripts", "refresh_progress.py")
LOCK_DIR = os.path.join(os.path.expanduser("~"), ".review_mcp_locks")

LOCK_TIMEOUT_H = 48.0
ACTIVE_GRACE_H = 4.0
RESULT_SAFE_BYTES = 46000

_SELF_ID = uuid.uuid4().hex[:8]
_LOCK_NAME = "校审认领.md"
_LOCK_RE = re.compile(r"^review-mcp(?:\s+([0-9a-f]{8}))?(?:\s+(.*?))?\s*$")
_ORIG_RE = re.compile(r"^={3,}\s*original\s*={0,}\s*$", re.IGNORECASE)
_ZH_RE = re.compile(r"^={3,}\s*chinese\s*={0,}\s*$", re.IGNORECASE)
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_TODO_LINE_RE = re.compile(r"^- \[([ xX])\] \*\*(\d+)｜`([^`]+)`\*\*(.*)$")


class ToolError(Exception):
    pass


# ---------- 基础 IO 与锁 ----------

def _safe_component(name):
    if not name or "/" in name or "\\" in name or ".." in name or name.startswith("."):
        raise ToolError(f"非法名称: {name!r}")
    return name


def _proj_path(project):
    _safe_component(project)
    p = os.path.join(PROJ_DIR, project)
    if not os.path.isdir(p):
        raise ToolError(f"项目不存在: {project}")
    return p


def _norm_worker(worker):
    return re.sub(r"[^0-9A-Za-z_.\-\u4e00-\u9fff]", "", str(worker or ""))[:24]


@contextmanager
def _file_lock(key):
    os.makedirs(LOCK_DIR, exist_ok=True)
    lp = os.path.join(LOCK_DIR, _safe_component(key) + ".lock")
    with open(lp, "a+b") as lf:
        _lock_handle(lf)
        try:
            yield
        finally:
            _unlock_handle(lf)


def _read_text(path, limit=None):
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        return f.read() if limit is None else f.read(limit)


def _write_atomic(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + f".rmcp.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def _lock_path(project):
    return os.path.join(PROJ_DIR, project, _LOCK_NAME)


def _holder_parts(holder):
    m = _LOCK_RE.match(holder.split("|")[0].strip())
    if not m:
        return False, False, ""
    return True, m.group(1) == _SELF_ID, (m.group(2) or "").strip()


def _lock_info(project):
    lp = _lock_path(project)
    if not os.path.isfile(lp):
        return False, "", 0.0, False
    age_h = (time.time() - os.path.getmtime(lp)) / 3600.0
    holder = _read_text(lp, 120).splitlines()[0].strip() if os.path.getsize(lp) else ""
    return True, holder, age_h, age_h >= LOCK_TIMEOUT_H


def _lock_blocks_worker(project, worker):
    """检查本书校审锁是否阻止当前 worker 接手；返回阻止原因字符串或 None。"""
    exists, holder, age_h, expired = _lock_info(project)
    if not exists or expired:
        return None
    is_mcp, is_self, label = _holder_parts(holder)
    if not is_mcp:
        return f"被外部锁持有 ({holder}, {age_h:.1f}h < {LOCK_TIMEOUT_H}h)"
    if not is_self and age_h < ACTIVE_GRACE_H:
        return f"正被另一进程活跃持有 ({age_h * 60:.0f} 分钟 < {ACTIVE_GRACE_H}h)"
    if is_self and label and worker and label != worker and age_h < ACTIVE_GRACE_H:
        return f"正被同进程另一 worker「{label}」持有 ({age_h * 60:.0f} 分钟)"
    return None


def _touch_lock(project, worker=""):
    w = _norm_worker(worker)
    holder = "review-mcp " + _SELF_ID + ((" " + w) if w else "")
    _write_atomic(_lock_path(project), f"{holder} | {time.strftime('%Y-%m-%d %H:%M:%S')}\n")


def _release_lock(project):
    exists, holder, _age, expired = _lock_info(project)
    if exists and (expired or _holder_parts(holder)[0]):
        try:
            os.remove(_lock_path(project))
        except OSError:
            pass


# ---------- 章节清单与脚本调用 ----------

def _chapter_list(project):
    """按 translation_queue.csv 物理行序（阅读序）返回 [(orig_fname, zh_path, size_kb)]。"""
    pdir = _proj_path(project)
    qpath = os.path.join(pdir, "translation_queue.csv")
    out = []
    seen = set()
    if os.path.isfile(qpath):
        with open(qpath, "r", encoding="utf-8", errors="ignore", newline="") as f:
            for r in csv.DictReader(f):
                fn = (r.get("file") or "").strip()
                if not fn or fn in seen:
                    continue
                seen.add(fn)
                stem = fn[:-3] if fn.endswith(".md") else fn
                zhp = os.path.join(pdir, "译文", f"{stem}.zh-CN.md")
                try:
                    kb = float(r.get("size_kb") or 0)
                except ValueError:
                    kb = 0.0
                out.append((fn, zhp, kb))
    else:
        zh_dir = os.path.join(pdir, "译文")
        if os.path.isdir(zh_dir):
            for fn in sorted(os.listdir(zh_dir)):
                if fn.endswith(".zh-CN.md") and not fn.endswith(".all.zh-CN.md"):
                    orig = fn[:-len(".zh-CN.md")] + ".md"
                    zhp = os.path.join(zh_dir, fn)
                    out.append((orig, zhp, round(os.path.getsize(zhp) / 1024.0, 1)))
    return out


def _resolve_zh_path(project, fname):
    """接受 chapter-1.md / chapter-1.zh-CN.md / chapter-1 三种写法，返回规范 (orig_fname, zh_path)。"""
    _safe_component(fname)
    pdir = _proj_path(project)
    if fname.endswith(".all.zh-CN.md"):
        raise ToolError("禁止直接编辑合并文件 .all.zh-CN.md，请修改分章 .zh-CN.md 文件")
    if fname.endswith(".zh-CN.md"):
        stem = fname[:-len(".zh-CN.md")]
    elif fname.endswith(".md"):
        stem = fname[:-3]
    else:
        stem = fname
    zhp = os.path.join(pdir, "译文", f"{stem}.zh-CN.md")
    if not os.path.isfile(zhp):
        raise ToolError(f"译文文件不存在: 翻译项目/{project}/译文/{stem}.zh-CN.md")
    return f"{stem}.md", zhp


def _run_checker(zh_path):
    """跑 check_bilingual.py → (struct_ok, suspicious_list, raw_output)"""
    try:
        r = subprocess.run(
            [sys.executable, CHECKER, zh_path],
            capture_output=True, encoding="utf-8", errors="replace", timeout=60, cwd=ROOT,
        )
        out = (r.stdout or "") + (r.stderr or "")
    except Exception as e:
        return False, [], f"校验器执行失败: {e}"
    struct_ok = ("标记成对: 满足" in out) and ("标题合并格式: 满足" in out)
    suspicious = [ln.strip() for ln in out.splitlines() if ln.strip().startswith("原文:")]
    return struct_ok, suspicious, out


def _run_precheck(project):
    if not os.path.isfile(PRECHECK):
        return "（未找到 scripts/precheck_review.py）"
    try:
        r = subprocess.run(
            [sys.executable, PRECHECK, project],
            capture_output=True, encoding="utf-8", errors="replace", timeout=120, cwd=ROOT,
        )
        return ((r.stdout or "") + (r.stderr or "")).strip()
    except Exception as e:
        return f"预检执行失败: {e}"


# ---------- 无损双语文档解析与重建 ----------

def _split_title(line):
    """解析标题行 '# En / Zh' → (hashes, title_en, title_zh, has_sep)"""
    m = _HEADING_RE.match(line)
    if not m:
        return "", "", "", False
    hashes, rest = m.group(1), m.group(2)
    if " / " in rest:
        en, zh = rest.rsplit(" / ", 1)
        return hashes, en.strip(), zh.strip(), True
    if "/" in rest:
        en, zh = rest.rsplit("/", 1)
        return hashes, en.strip(), zh.strip(), True
    return hashes, rest.strip(), "", False


def _parse_bilingual_doc(text):
    """无损解析双语 .zh-CN.md 为 (lines, blocks)。
    每个 block 包含：
      i: 1-based 块号
      heading_idx: 紧邻该块之前、位于块外的标题行索引（或 None）
      orig_start, orig_end: ===Original=== 正文在 lines 中的切片 [start, end)
      zh_start, zh_end: ===Chinese=== 正文在 lines 中的切片 [start, end)
    重建时仅修改 heading_idx 处标题的 "/" 右侧，以及 [zh_start:zh_end] 的中文正文，
    保证 ===Original===、标记行、空白行与未改块 100% 原样保留。
    """
    lines = text.split("\n")
    blocks = []
    i = 0
    n = len(lines)
    pending_heading = None

    while i < n:
        line = lines[i]
        if _ORIG_RE.match(line):
            orig_start = i + 1
            j = orig_start
            while j < n and not _ZH_RE.match(lines[j]) and not _ORIG_RE.match(lines[j]):
                j += 1
            if j >= n or not _ZH_RE.match(lines[j]):
                # 异常孤立 Original 块，跳过到 j
                i = j
                pending_heading = None
                continue
            orig_end = j
            zh_start = j + 1
            k = zh_start
            # Chinese 块终止于下一个 ===Original===、===Chinese===，或紧邻 ===Original=== 的块外标题行
            while k < n:
                if _ORIG_RE.match(lines[k]) or _ZH_RE.match(lines[k]):
                    break
                if _HEADING_RE.match(lines[k]):
                    # 往后找第一个非空行，判断该标题是否为块外章节标题
                    p = k + 1
                    while p < n and not lines[p].strip():
                        p += 1
                    if p < n and (_ORIG_RE.match(lines[p]) or _HEADING_RE.match(lines[p])):
                        break
                k += 1
            zh_end = k
            blocks.append({
                "i": len(blocks) + 1,
                "heading_idx": pending_heading,
                "orig_start": orig_start,
                "orig_end": orig_end,
                "zh_start": zh_start,
                "zh_end": zh_end,
            })
            pending_heading = None
            i = k
            continue
        if _HEADING_RE.match(line):
            pending_heading = i
        i += 1
    return lines, blocks


def _block_view(lines, b):
    orig = "\n".join(lines[b["orig_start"]:b["orig_end"]]).strip()
    zh = "\n".join(lines[b["zh_start"]:b["zh_end"]]).strip()
    h_idx = b["heading_idx"]
    heading = lines[h_idx] if h_idx is not None else None
    hashes, t_en, t_zh, _ = _split_title(heading) if heading else ("", "", "", False)
    return {
        "i": b["i"],
        "heading": heading,
        "title_en": t_en,
        "title_zh": t_zh,
        "original": orig,
        "chinese": zh,
        "orig_paras": len([l for l in orig.split("\n") if l.strip()]),
        "zh_paras": len([l for l in zh.split("\n") if l.strip()]),
    }


def _apply_doc_patches(lines, blocks, patches):
    """将 {block_i(int): {"chinese": str?, "title_zh": str?}} 应用到 lines，返回新文本与修改摘要。"""
    new_lines = list(lines)
    changes = []
    # 倒序替换，避免行号偏移
    by_i = {b["i"]: b for b in blocks}
    for bi in sorted(patches.keys(), reverse=True):
        if bi not in by_i:
            raise ToolError(f"块号越界: {bi}（本章共 {len(blocks)} 块）")
        b = by_i[bi]
        spec = patches[bi]
        if not isinstance(spec, dict):
            raise ToolError(f"块 {bi} 补丁须为对象 {{chinese?, title_zh?}}")
        has_zh = isinstance(spec.get("chinese"), str) and spec.get("chinese").strip() != ""
        has_title = isinstance(spec.get("title_zh"), str) and spec.get("title_zh").strip() != ""
        if not has_zh and not has_title:
            raise ToolError(f"块 {bi} 补丁既无有效 chinese 也无有效 title_zh")
        if has_zh:
            old_zh = "\n".join(new_lines[b["zh_start"]:b["zh_end"]]).strip()
            new_zh = spec["chinese"].strip()
            # 保留标记行后一个空行与结尾一个空行（与全库体例一致）
            replacement = [""] + new_zh.split("\n") + [""]
            new_lines[b["zh_start"]:b["zh_end"]] = replacement
            changes.append({"block": bi, "field": "chinese", "old_len": len(old_zh), "new_len": len(new_zh)})
        if has_title:
            h_idx = b["heading_idx"]
            if h_idx is None:
                raise ToolError(f"块 {bi} 不含章节标题行，无法修改 title_zh")
            hashes, t_en, old_tzh, _ = _split_title(new_lines[h_idx])
            new_tzh = spec["title_zh"].strip().lstrip("#").strip()
            if not t_en:
                raise ToolError(f"块 {bi} 标题缺少英文部分: {new_lines[h_idx]}")
            new_lines[h_idx] = f"{hashes} {t_en} / {new_tzh}"
            changes.append({"block": bi, "field": "title_zh", "old": old_tzh, "new": new_tzh})
    changes.reverse()
    return "\n".join(new_lines), changes


# ---------- 审核报告元数据校验（与 refresh_progress.py 严格对齐） ----------

def _validate_report_meta(txt):
    m_date = re.search(r"审校日期[*：:\s]+([0-9]{4}-[0-9]{2}-[0-9]{2})", txt)
    m_grade = re.search(r"(?:质量等级|综合评级)[*：:\s]+([^\n\r]+)", txt)
    m_sum = re.search(r"一句话结论[*：:\s]+([^\n\r]+)", txt)
    if not m_sum:
        m_sum = re.search(r"一句话结论[*：:\s]*\n+([^\n\r]+)", txt)
    missing = []
    if not m_date:
        missing.append("审校日期（格式：YYYY-MM-DD）")
    if not m_grade:
        missing.append("质量等级（如：A 优秀 / B 良好 / C 需关注 / D 严重）")
    if not m_sum:
        missing.append("一句话结论")
    return missing, (m_date.group(1) if m_date else ""), (m_grade.group(1).replace("*", "").strip() if m_grade else "")


# ---------- 校审待办.md 读写 ----------

def _read_todo_entries():
    if not os.path.isfile(TODO_MD):
        return []
    entries = []
    for ln in _read_text(TODO_MD).splitlines():
        m = _TODO_LINE_RE.match(ln)
        if m:
            entries.append({
                "checked": m.group(1).lower() == "x",
                "num": int(m.group(2)),
                "project": m.group(3),
                "rest": m.group(4).strip(),
            })
    return entries


def _mark_todo_done(project, grade="", summary_note=""):
    if not os.path.isfile(TODO_MD):
        return False, "未找到 校审待办.md"
    with _file_lock("__todo_md__"):
        lines = _read_text(TODO_MD).splitlines()
        found = False
        already = False
        today = time.strftime("%Y-%m-%d")
        note = summary_note.strip() if summary_note else (f"{today} 已校审修订，定级 {grade}" if grade else f"{today} 已校审修订")
        for idx, ln in enumerate(lines):
            m = _TODO_LINE_RE.match(ln)
            if m and m.group(3) == project:
                found = True
                already = (m.group(1).lower() == "x")
                rest = m.group(4)
                # 避免重复追加括号备注
                rest_clean = re.sub(r"\s*（\d{4}-\d{2}-\d{2}\s+已校审修订[^）]*）\s*$", "", rest)
                lines[idx] = f"- [x] **{m.group(2)}｜`{project}`**{rest_clean}（{note}）"
                break
        if not found:
            return False, f"校审待办.md 中未找到 `{project}`"
        _write_atomic(TODO_MD, "\n".join(lines) + "\n")
        return True, "已更新勾选备注" if already else "已勾选完成"


# ---------- 工具实现 ----------

def tool_review_claim_book(project="", worker=""):
    w = _norm_worker(worker)
    with _file_lock("__claim_book__"):
        entries = _read_todo_entries()
        target = project.strip()
        skipped = []
        if not target:
            for e in entries:
                if e["checked"]:
                    continue
                if not os.path.isdir(os.path.join(PROJ_DIR, e["project"])):
                    continue
                reason = _lock_blocks_worker(e["project"], w)
                if reason:
                    skipped.append(f"{e['project']}({reason})")
                    continue
                target = e["project"]
                break
            if not target:
                return json.dumps({
                    "claimed": None,
                    "message": "校审待办.md 中已无未勾选且未加锁的书目",
                    "skipped_locked": skipped[:10],
                }, ensure_ascii=False)
        else:
            _proj_path(target)
            reason = _lock_blocks_worker(target, w)
            if reason:
                raise ToolError(f"{target} 当前不可认领: {reason}")
        _touch_lock(target, w)

    pdir = _proj_path(target)
    chapters = _chapter_list(target)
    tot_kb = round(sum(kb for _, _, kb in chapters), 1)
    has_report = os.path.isfile(os.path.join(pdir, "审核报告.md"))
    unchecked_left = sum(1 for e in entries if not e["checked"])
    return json.dumps({
        "claimed": target,
        "chapters": len(chapters),
        "total_kb": tot_kb,
        "has_existing_report": has_report,
        "unchecked_remaining": unchecked_left,
        "skipped_locked": skipped[:5],
        "next": f'调用 review_begin("{target}") 获取预检结果、术语表、旧审核报告与章节清单。',
    }, ensure_ascii=False)


def tool_review_begin(project, worker=""):
    w = _norm_worker(worker)
    pdir = _proj_path(project)
    reason = _lock_blocks_worker(project, w)
    if not reason:
        _touch_lock(project, w)

    chapters = _chapter_list(project)
    precheck_txt = _run_precheck(project)

    ch_summary = []
    struct_fails = []
    suspicious_total = 0
    for idx, (orig_fn, zhp, kb) in enumerate(chapters, 1):
        if not os.path.isfile(zhp):
            ch_summary.append({"i": idx, "file": orig_fn, "kb": kb, "missing": True})
            struct_fails.append(f"{orig_fn}(译文缺失)")
            continue
        lines, blocks = _parse_bilingual_doc(_read_text(zhp))
        ok, susp, _ = _run_checker(zhp)
        suspicious_total += len(susp)
        if not ok:
            struct_fails.append(orig_fn)
        ch_summary.append({
            "i": idx,
            "file": orig_fn,
            "kb": kb,
            "blocks": len(blocks),
            "struct_ok": ok,
            "suspicious": len(susp),
            "suspicious_samples": susp[:3] if susp else [],
        })

    def _clip(text, max_chars):
        if len(text) <= max_chars:
            return text
        return text[:max_chars] + f"\n...（已截断，原文共 {len(text)} 字）"

    spec_p = os.path.join(pdir, "项目说明.md")
    gloss_p = os.path.join(pdir, "术语表.md")
    rep_p = os.path.join(pdir, "审核报告.md")

    spec_txt = _clip(_read_text(spec_p), 3000) if os.path.isfile(spec_p) else "（无项目说明.md）"
    gloss_txt = _clip(_read_text(gloss_p), 6000) if os.path.isfile(gloss_p) else "（无术语表.md）"
    rep_txt = _clip(_read_text(rep_p), 10000) if os.path.isfile(rep_p) else ""

    payload = {
        "project": project,
        "chapters_count": len(chapters),
        "total_kb": round(sum(kb for _, _, kb in chapters), 1),
        "struct_failures": struct_fails,
        "suspicious_anchors_total": suspicious_total,
        "has_existing_report": bool(rep_txt),
        "precheck": _clip(precheck_txt, 10000),
        "project_spec": spec_txt,
        "glossary": gloss_txt,
        "existing_report": rep_txt if rep_txt else "（本书当前无旧审核报告，请按 9 项清单全书核查）",
        "chapters": ch_summary,
    }
    raw = json.dumps(payload, ensure_ascii=False)
    # 若章节特别多（例如 931 首诗）导致超 46KB，压缩 chapters 列表为紧凑摘要
    if len(raw.encode("utf-8")) > RESULT_SAFE_BYTES:
        payload["chapters"] = [
            f"{c['i']}:{c['file']}({c.get('blocks', 0)}块,{c['kb']}KB"
            + ("" if c.get("struct_ok", True) else ",FAIL")
            + (f",锚点{c['suspicious']}" if c.get("suspicious") else "") + ")"
            for c in ch_summary
        ]
        raw = json.dumps(payload, ensure_ascii=False)
    if len(raw.encode("utf-8")) > RESULT_SAFE_BYTES:
        payload["precheck"] = _clip(precheck_txt, 4000)
        payload["existing_report"] = _clip(rep_txt, 5000) if rep_txt else payload["existing_report"]
        payload["glossary"] = _clip(gloss_txt, 3000)
        raw = json.dumps(payload, ensure_ascii=False)
    return raw


def tool_review_get_blocks(project, fname, start_block=1, max_blocks=0, worker=""):
    orig_fn, zhp = _resolve_zh_path(project, fname)
    lines, blocks = _parse_bilingual_doc(_read_text(zhp))
    total = len(blocks)
    if start_block < 1:
        start_block = 1
    if start_block > total and total > 0:
        raise ToolError(f"start_block={start_block} 超出本章总块数 {total}")

    def _bytes(obj):
        return len(json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    out_blocks = []
    base = {"project": project, "file": orig_fn, "total_blocks": total, "blocks": []}
    used = _bytes(base) + 200
    for b in blocks[start_block - 1:]:
        if max_blocks and len(out_blocks) >= max_blocks:
            break
        v = _block_view(lines, b)
        need = _bytes(v) + 2
        if out_blocks and used + need > RESULT_SAFE_BYTES:
            break
        out_blocks.append(v)
        used += need

    last_i = out_blocks[-1]["i"] if out_blocks else start_block - 1
    payload = {
        "project": project,
        "file": orig_fn,
        "total_blocks": total,
        "returned_range": [out_blocks[0]["i"], last_i] if out_blocks else [],
        "next_start_block": (last_i + 1) if last_i < total else None,
        "blocks": out_blocks,
    }
    return json.dumps(payload, ensure_ascii=False)


def tool_review_search_book(project, query, is_regex=False, scope="chinese", max_hits=50, worker=""):
    if not query:
        raise ToolError("query 不能为空")
    if scope not in ("chinese", "original", "both", "heading"):
        raise ToolError("scope 仅支持 chinese / original / both / heading")
    try:
        rx = re.compile(query if is_regex else re.escape(query))
    except re.error as e:
        raise ToolError(f"正则表达式无效: {e}")

    chapters = _chapter_list(project)
    hits = []
    total_matches = 0
    for orig_fn, zhp, _kb in chapters:
        if not os.path.isfile(zhp):
            continue
        lines, blocks = _parse_bilingual_doc(_read_text(zhp))
        for b in blocks:
            v = _block_view(lines, b)
            targets = []
            if scope in ("chinese", "both"):
                targets.append(("chinese", v["chinese"]))
            if scope in ("original", "both"):
                targets.append(("original", v["original"]))
            if scope == "heading" and v["heading"]:
                targets.append(("heading", v["heading"]))
            for field, txt in targets:
                for m in rx.finditer(txt):
                    total_matches += 1
                    if len(hits) < max_hits:
                        s = max(0, m.start() - 35)
                        e = min(len(txt), m.end() + 35)
                        hits.append({
                            "file": orig_fn,
                            "block": v["i"],
                            "field": field,
                            "match": m.group(0),
                            "snippet": txt[s:e].replace("\n", " "),
                        })
    return json.dumps({
        "project": project,
        "query": query,
        "scope": scope,
        "total_matches": total_matches,
        "returned": len(hits),
        "hits": hits,
    }, ensure_ascii=False)


def tool_review_patch_blocks(project, fname, patches, worker=""):
    w = _norm_worker(worker)
    orig_fn, zhp = _resolve_zh_path(project, fname)
    reason = _lock_blocks_worker(project, w)
    if reason:
        raise ToolError(f"{project} 当前被锁定，禁止写入: {reason}")
    if not isinstance(patches, dict) or not patches:
        raise ToolError('patches 须为非空对象，如 {"3": {"chinese": "...", "title_zh": "..."}}')
    parsed_patches = {}
    for k, v in patches.items():
        try:
            bi = int(k)
        except (TypeError, ValueError):
            raise ToolError(f"无效块号键: {k!r}")
        parsed_patches[bi] = v

    with _file_lock(project):
        old_text = _read_text(zhp)
        lines, blocks = _parse_bilingual_doc(old_text)
        new_text, changes = _apply_doc_patches(lines, blocks, parsed_patches)
        _write_atomic(zhp, new_text)
        ok, susp, report = _run_checker(zhp)
        if not ok:
            _write_atomic(zhp, old_text)
            errs = [ln for ln in report.splitlines() if ln.strip() and not ln.startswith("文件:")][:15]
            raise ToolError("结构校验未通过，已自动回滚原文件:\n" + "\n".join(errs))
        _touch_lock(project, w)

    return json.dumps({
        "status": "PASS",
        "project": project,
        "file": orig_fn,
        "patched_count": len(changes),
        "changes": changes,
        "suspicious_anchors": len(susp),
        "suspicious_samples": susp[:5],
    }, ensure_ascii=False)


def tool_review_replace_in_book(project, old_text, new_text, files=None, is_regex=False, dry_run=True, worker=""):
    w = _norm_worker(worker)
    if not old_text:
        raise ToolError("old_text 不能为空")
    if new_text is None:
        raise ToolError("new_text 不能为空字符串以外的 None")
    if not dry_run:
        reason = _lock_blocks_worker(project, w)
        if reason:
            raise ToolError(f"{project} 当前被锁定，禁止写入: {reason}")
    try:
        rx = re.compile(old_text if is_regex else re.escape(old_text))
    except re.error as e:
        raise ToolError(f"正则表达式无效: {e}")

    chapters = _chapter_list(project)
    if files:
        allow = set()
        for f in files:
            ofn, _ = _resolve_zh_path(project, f)
            allow.add(ofn)
        chapters = [c for c in chapters if c[0] in allow]

    file_results = []
    total_repl = 0
    samples = []

    with _file_lock(project):
        for orig_fn, zhp, _kb in chapters:
            if not os.path.isfile(zhp):
                continue
            raw = _read_text(zhp)
            lines, blocks = _parse_bilingual_doc(raw)
            patches = {}
            file_hits = 0
            for b in blocks:
                v = _block_view(lines, b)
                p = {}
                zh_new, n1 = rx.subn(new_text, v["chinese"])
                if n1:
                    p["chinese"] = zh_new
                    file_hits += n1
                    if len(samples) < 12:
                        m = rx.search(v["chinese"])
                        if m:
                            s = max(0, m.start() - 25)
                            e = min(len(v["chinese"]), m.end() + 25)
                            samples.append({"file": orig_fn, "block": v["i"], "field": "chinese",
                                            "before": v["chinese"][s:e].replace("\n", " ")})
                if v["title_zh"]:
                    t_new, n2 = rx.subn(new_text, v["title_zh"])
                    if n2:
                        p["title_zh"] = t_new
                        file_hits += n2
                        if len(samples) < 12:
                            samples.append({"file": orig_fn, "block": v["i"], "field": "title_zh",
                                            "before": v["title_zh"], "after": t_new})
                if p:
                    patches[b["i"]] = p
            if not patches:
                continue
            total_repl += file_hits
            if dry_run:
                file_results.append({"file": orig_fn, "replacements": file_hits, "blocks": sorted(patches.keys())})
            else:
                new_doc, _ = _apply_doc_patches(lines, blocks, patches)
                _write_atomic(zhp, new_doc)
                ok, _susp, report = _run_checker(zhp)
                if not ok:
                    _write_atomic(zhp, raw)
                    raise ToolError(f"{orig_fn} 替换后结构校验未通过，已回滚该文件:\n{report[:400]}")
                file_results.append({"file": orig_fn, "replacements": file_hits, "blocks": sorted(patches.keys()), "status": "PASS"})
        if not dry_run and total_repl > 0:
            _touch_lock(project, w)

    return json.dumps({
        "dry_run": dry_run,
        "project": project,
        "files_affected": len(file_results),
        "total_replacements": total_repl,
        "details": file_results,
        "samples": samples,
    }, ensure_ascii=False)


def tool_review_update_docs(project, report_content="", glossary_content="", worker=""):
    w = _norm_worker(worker)
    pdir = _proj_path(project)
    reason = _lock_blocks_worker(project, w)
    if reason:
        raise ToolError(f"{project} 当前被锁定，禁止写入: {reason}")
    if not report_content and not glossary_content:
        raise ToolError("report_content 与 glossary_content 至少提供一个")

    updated = []
    if report_content:
        missing, date_str, grade_str = _validate_report_meta(report_content)
        if missing:
            raise ToolError("审核报告缺少 refresh_progress.py 必需字段: " + "、".join(missing))
        _write_atomic(os.path.join(pdir, "审核报告.md"), report_content.rstrip() + "\n")
        updated.append(f"审核报告.md（日期={date_str}，等级={grade_str}）")
    if glossary_content:
        _write_atomic(os.path.join(pdir, "术语表.md"), glossary_content.rstrip() + "\n")
        updated.append("术语表.md")
    _touch_lock(project, w)
    return json.dumps({"status": "OK", "project": project, "updated": updated}, ensure_ascii=False)


def tool_review_finish_book(project, grade="", summary_note="", rebuild_epub=True, refresh_board=True, worker=""):
    w = _norm_worker(worker)
    pdir = _proj_path(project)
    reason = _lock_blocks_worker(project, w)
    if reason:
        raise ToolError(f"{project} 当前被锁定，无法结案: {reason}")

    # 1. 核验审核报告
    rp = os.path.join(pdir, "审核报告.md")
    if not os.path.isfile(rp):
        raise ToolError(f"缺少 翻译项目/{project}/审核报告.md，请先调用 review_update_docs 写入报告")
    missing, date_str, parsed_grade = _validate_report_meta(_read_text(rp))
    if missing:
        raise ToolError("审核报告缺少必需字段: " + "、".join(missing))

    # 2. 全章结构校验
    chapters = _chapter_list(project)
    fails = []
    for orig_fn, zhp, _kb in chapters:
        if not os.path.isfile(zhp):
            fails.append(f"{orig_fn}(缺失)")
            continue
        ok, _susp, _ = _run_checker(zhp)
        if not ok:
            fails.append(orig_fn)
    if fails:
        raise ToolError(f"存在结构校验未通过的章节（共 {len(fails)} 篇），禁止结案: " + ", ".join(fails[:10]))

    # 3. 重打 EPUB
    epub_msg = "跳过（rebuild_epub=false）"
    if rebuild_epub:
        if os.path.isfile(PACKAGER):
            r = subprocess.run(
                [sys.executable, PACKAGER, "--project", project, "--force"],
                capture_output=True, encoding="utf-8", errors="replace", timeout=300, cwd=ROOT,
            )
            if r.returncode != 0:
                raise ToolError("EPUB 重打包失败:\n" + ((r.stderr or "") + (r.stdout or ""))[:500])
            epub_msg = (r.stdout or "").strip().splitlines()[-1] if (r.stdout or "").strip() else "打包成功"
        else:
            epub_msg = "未找到 scripts/package_finished_books.py"

    # 4. 勾选校审待办.md
    final_grade = grade.strip() or (parsed_grade.split()[0] if parsed_grade else "")
    todo_ok, todo_msg = _mark_todo_done(project, final_grade, summary_note)

    # 5. 释放校审锁
    _release_lock(project)

    # 6. 刷新全局看板
    refresh_msg = "跳过（refresh_board=false）"
    if refresh_board and os.path.isfile(REFRESHER):
        r = subprocess.run(
            [sys.executable, REFRESHER],
            capture_output=True, encoding="utf-8", errors="replace", timeout=180, cwd=ROOT,
        )
        if r.returncode != 0:
            refresh_msg = "刷新失败: " + ((r.stderr or "") + (r.stdout or ""))[:300]
        else:
            refresh_msg = "Plan.md 与根 translation_queue.csv 已刷新"

    return json.dumps({
        "status": "FINISHED",
        "project": project,
        "chapters_verified": len(chapters),
        "report_date": date_str,
        "report_grade": parsed_grade,
        "epub": epub_msg,
        "todo_checklist": f"{todo_msg} (ok={todo_ok})",
        "board_refresh": refresh_msg,
    }, ensure_ascii=False)


# ---------- MCP stdio JSON-RPC 2.0 服务 ----------

_WORKER_PARAM = {"type": "string", "description": "可选：并发槽位标签（如 A/B），用于多窗口书级互斥"}

TOOLS_SPEC = [
    {
        "name": "review_claim_book",
        "description": "认领下一本待校审书目（不传 project 时自动取 校审待办.md 第 1 个未勾选且未加锁书目），并写入 校审认领.md 书级锁。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "可选：指定项目目录名；留空则自动取待办第 1 本"},
                "worker": _WORKER_PARAM,
            },
        },
    },
    {
        "name": "review_begin",
        "description": "单书校审简报包：一键返回 precheck_review.py 预检结果、全章 check_bilingual 结构与数字锚点汇总、项目说明、术语表与旧审核报告。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "worker": _WORKER_PARAM,
            },
            "required": ["project"],
        },
    },
    {
        "name": "review_get_blocks",
        "description": "按块号分页读取单章双语块对（含标题、===Original===、===Chinese=== 与段落数），自动控制在 46KB 安全载荷内。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "file": {"type": "string", "description": "章节文件名（如 chapter-1.md 或 chapter-1.zh-CN.md）"},
                "start_block": {"type": "integer", "default": 1},
                "max_blocks": {"type": "integer", "default": 0, "description": "0 表示在 46KB 内尽量多返回"},
                "worker": _WORKER_PARAM,
            },
            "required": ["project", "file"],
        },
    },
    {
        "name": "review_search_book",
        "description": "全书跨章检索（支持字面量或正则），用于核查同名异译、术语违规、旧报告引文定位等，返回精确文件+块号+上下文片段。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "query": {"type": "string"},
                "is_regex": {"type": "boolean", "default": False},
                "scope": {"type": "string", "enum": ["chinese", "original", "both", "heading"], "default": "chinese"},
                "max_hits": {"type": "integer", "default": 50},
                "worker": _WORKER_PARAM,
            },
            "required": ["project", "query"],
        },
    },
    {
        "name": "review_patch_blocks",
        "description": "块级精准修订单章译文：仅修改指定块号的 ===Chinese=== 正文或标题中文部分（严禁改动英文原文），落盘后立即跑 check_bilingual.py，违规自动回滚。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "file": {"type": "string"},
                "patches": {
                    "type": "object",
                    "description": '形如 {"3": {"chinese": "修订后中文...", "title_zh": "可选新中文标题"}}',
                },
                "worker": _WORKER_PARAM,
            },
            "required": ["project", "file", "patches"],
        },
    },
    {
        "name": "review_replace_in_book",
        "description": "全书安全批量替换（仅作用于 ===Chinese=== 块与标题中文部分，绝不改动英文原文）。默认 dry_run=true 预览命中；dry_run=false 时逐章落盘并校验，异常自动回滚。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "old_text": {"type": "string"},
                "new_text": {"type": "string"},
                "files": {"type": "array", "items": {"type": "string"}, "description": "可选：限定只处理指定章节列表"},
                "is_regex": {"type": "boolean", "default": False},
                "dry_run": {"type": "boolean", "default": True},
                "worker": _WORKER_PARAM,
            },
            "required": ["project", "old_text", "new_text"],
        },
    },
    {
        "name": "review_update_docs",
        "description": "更新项目的 审核报告.md 和/或 术语表.md。写入审核报告时自动校验审校日期、质量等级、一句话结论字段，确保兼容 refresh_progress.py。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "report_content": {"type": "string"},
                "glossary_content": {"type": "string"},
                "worker": _WORKER_PARAM,
            },
            "required": ["project"],
        },
    },
    {
        "name": "review_finish_book",
        "description": "单书校审结案闭环：核验审核报告 → 全章 check_bilingual 复核 → 重打双语 EPUB → 勾选 校审待办.md → 释放 校审认领.md → 运行 refresh_progress.py。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "grade": {"type": "string", "description": "可选：覆盖写入待办备注的等级（如 A/B）"},
                "summary_note": {"type": "string", "description": "可选：自定义待办行尾备注"},
                "rebuild_epub": {"type": "boolean", "default": True},
                "refresh_board": {"type": "boolean", "default": True},
                "worker": _WORKER_PARAM,
            },
            "required": ["project"],
        },
    },
]

_DISPATCH = {
    "review_claim_book": lambda a: tool_review_claim_book(a.get("project", ""), a.get("worker", "")),
    "review_begin": lambda a: tool_review_begin(a.get("project", ""), a.get("worker", "")),
    "review_get_blocks": lambda a: tool_review_get_blocks(
        a.get("project", ""), a.get("file", ""), int(a.get("start_block", 1)), int(a.get("max_blocks", 0)), a.get("worker", "")
    ),
    "review_search_book": lambda a: tool_review_search_book(
        a.get("project", ""), a.get("query", ""), bool(a.get("is_regex", False)),
        a.get("scope", "chinese"), int(a.get("max_hits", 50)), a.get("worker", "")
    ),
    "review_patch_blocks": lambda a: tool_review_patch_blocks(
        a.get("project", ""), a.get("file", ""), a.get("patches"), a.get("worker", "")
    ),
    "review_replace_in_book": lambda a: tool_review_replace_in_book(
        a.get("project", ""), a.get("old_text", ""), a.get("new_text"),
        a.get("files"), bool(a.get("is_regex", False)), bool(a.get("dry_run", True)), a.get("worker", "")
    ),
    "review_update_docs": lambda a: tool_review_update_docs(
        a.get("project", ""), a.get("report_content", ""), a.get("glossary_content", ""), a.get("worker", "")
    ),
    "review_finish_book": lambda a: tool_review_finish_book(
        a.get("project", ""), a.get("grade", ""), a.get("summary_note", ""),
        bool(a.get("rebuild_epub", True)), bool(a.get("refresh_board", True)), a.get("worker", "")
    ),
}


def _send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main():
    try:
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        method = msg.get("method", "")
        mid = msg.get("id")
        if mid is None:
            continue
        try:
            if method == "initialize":
                pv = (msg.get("params") or {}).get("protocolVersion") or "2024-11-05"
                result = {
                    "protocolVersion": pv,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "review-mcp", "version": "1.0.0"},
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS_SPEC}
            elif method == "tools/call":
                params = msg.get("params") or {}
                name = params.get("name", "")
                args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
                try:
                    if name not in _DISPATCH:
                        raise ToolError(f"未知工具: {name}")
                    text = _DISPATCH[name](args)
                    result = {"content": [{"type": "text", "text": text}]}
                except ToolError as e:
                    result = {"content": [{"type": "text", "text": f"错误: {e}"}], "isError": True}
            elif method in ("resources/list", "resources/templates/list"):
                result = {"resources": []}
            elif method == "prompts/list":
                result = {"prompts": []}
            else:
                _send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}})
                continue
            _send({"jsonrpc": "2.0", "id": mid, "result": result})
        except Exception as e:
            _send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": f"internal error: {e}"}})


if __name__ == "__main__":
    if not os.path.isdir(PROJ_DIR):
        print(f"错误: 找不到项目目录 {PROJ_DIR}", file=sys.stderr)
        sys.exit(1)
    main()
