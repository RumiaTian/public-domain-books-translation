#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
review_mcp.py (v2.1.0) — 全库逐书校审与修订 MCP 服务器（零第三方依赖，stdio JSON-RPC 2.0）

设计目标：
1. 机械保护原文与进程内极速校验：块级修订（支持多章 file_patches）、批量多规则替换、引号统一、
   跨块搬运与段落对齐严格限定在 ===Chinese=== 块与标题中文部分（"/" 右侧），严禁改动 原文/ 或
   ===Original=== 英文原文；每次写入自动运行与 check_bilingual.py 等价的进程内校验（零子进程开销），
   结构违规自动回滚。
2. 100% 全文通读强门禁与紧凑高密度读批：服务端在 ~/.review_mcp_locks/ 下记录书级已读块账本
   （不污染仓库 git status），支持 review_get_next_batch 紧凑纯文本格式（默认 90KB/批，上限 240KB）
   与断点续读；review_finish_book 默认强制校验 100% 块已读 + 全书 EN==CN 段落对齐。
3. 前置自动体检与确定性闭环：review_begin 一次遍历即输出缺章号标题、单引号对话章、相邻重复中文块、
   OCR/繁体异字预警；支持多词单趟检索、不对称块上下文诊断、自动重打 EPUB 与刷新总控看板。

工具清单（15 个）：
  review_list_queue(status?, has_report?, author?, min_kb?, max_kb?, limit?)
  review_claim_book(project?, worker?)
  review_release_lock(project, clear_progress?, worker?)
  review_begin(project, worker?)
  review_get_blocks(project, file, start_block?, max_blocks?, worker?)
  review_get_next_batch(project, target_kb?, start_file?, start_block?, unread_only?, format?, worker?)
  review_get_progress(project)
  review_search_book(project, query?, queries?, is_regex?, scope?, max_hits?, worker?)
  review_patch_blocks(project, file?, patches?, file_patches?, worker?)
  review_replace_in_book(project, old_text?, new_text?, rules?, files?, is_regex?, dry_run?, worker?)
  review_unify_quotes(project, style?, files?, dry_run?, worker?)
  review_move_across_blocks(project, file, from_block, to_block, text, position?, worker?)
  review_align_paragraphs(project, file?, mode?, dry_run?, include_context?, worker?)
  review_update_docs(project, report_content?, glossary_content?, glossary_entries?, worker?)
  review_finish_book(project, grade?, summary_note?, rebuild_epub?, refresh_board?, allow_para_diff?, allow_unread?, worker?)
"""
import csv
import hashlib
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
MAX_BATCH_BYTES = 240000

_SELF_ID = uuid.uuid4().hex[:8]
_LOCK_NAME = "校审认领.md"
_LOCK_RE = re.compile(r"^review-mcp(?:\s+([0-9a-f]{8}))?(?:\s+(.*?))?\s*$")
_ORIG_RE = re.compile(r"^={3,}\s*original\s*={0,}\s*$", re.IGNORECASE)
_ZH_RE = re.compile(r"^={3,}\s*chinese\s*={0,}\s*$", re.IGNORECASE)
_CHECK_MARKER_RE = re.compile(r"^={3,}\s*(original|chinese)\s*={0,}\s*$", re.IGNORECASE)
_CHECK_HEADING_RE = re.compile(r"^#{1,6}\s")
_NUM_RE = re.compile(r"\b\d{2,}\b")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_CH_NUM_RE = re.compile(r"^第[一二三四五六七八九十百零〇两\d]+[章回节部卷]")
_FRONTMATTER_RE = re.compile(r"^(?:封面|扉页|序|序言|前言|引言|导言|目录|献辞|题记|简介|译者序|出版说明|尾声|后记|附录)")
_OCR_TRAD_RE = re.compile(r"[捾攝摥撥惉饳髵寃罵摀饞癲書難們這說來國發對問見聽話]")
_TODO_LINE_RE = re.compile(r"^- \[([ xX])\] \*\*(\d+)｜`([^`]+)`\*\*(.*)$")
_TODO_META_RE = re.compile(r"《([^》]+)》｜(\d+)\s*章\s*·\s*([0-9.]+)\s*KB｜([^（\n]+)")

_DOC_CACHE = {}  # zh_path -> (mtime_ns, size, text, lines, blocks)


class ToolError(Exception):
    pass


# ---------- 基础 IO、环境与锁 ----------

def _subproc_env():
    env = dict(os.environ)
    extra = "/opt/homebrew/bin:/usr/local/bin"
    cur = env.get("PATH", "")
    if "/opt/homebrew/bin" not in cur:
        env["PATH"] = f"{extra}:{cur}" if cur else extra
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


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


def _state_key(project):
    h = hashlib.sha256(f"{ROOT}::{project}".encode("utf-8")).hexdigest()[:16]
    return f"state_{h}"


def _state_path(project):
    os.makedirs(LOCK_DIR, exist_ok=True)
    return os.path.join(LOCK_DIR, _state_key(project) + ".json")


@contextmanager
def _file_lock(key):
    os.makedirs(LOCK_DIR, exist_ok=True)
    lp = os.path.join(LOCK_DIR, hashlib.sha256(f"{ROOT}::{key}".encode("utf-8")).hexdigest()[:16] + ".lock")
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
    _DOC_CACHE.pop(path, None)


def _load_read_state(project):
    sp = _state_path(project)
    if not os.path.isfile(sp):
        return {"project": project, "read_blocks": {}, "updated_at": ""}
    try:
        data = json.loads(_read_text(sp))
        if not isinstance(data, dict) or not isinstance(data.get("read_blocks"), dict):
            return {"project": project, "read_blocks": {}, "updated_at": ""}
        return data
    except Exception:
        return {"project": project, "read_blocks": {}, "updated_at": ""}


def _mark_blocks_read(project, file_block_pairs):
    """记录已通过 MCP 读取的 (orig_fname, block_i) 集合。"""
    if not file_block_pairs:
        return
    with _file_lock("__state__" + project):
        st = _load_read_state(project)
        rb = st.setdefault("read_blocks", {})
        for fn, bi in file_block_pairs:
            cur = set(rb.get(fn) or [])
            cur.add(int(bi))
            rb[fn] = sorted(cur)
        st["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _write_atomic(_state_path(project), json.dumps(st, ensure_ascii=False))


def _clear_read_state(project):
    sp = _state_path(project)
    try:
        if os.path.isfile(sp):
            os.remove(sp)
    except OSError:
        pass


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
        if not (label and worker and label == worker):
            return f"正被另一进程活跃持有 ({age_h * 60:.0f} 分钟 < {ACTIVE_GRACE_H}h)"
    if is_self and label and worker and label != worker and age_h < ACTIVE_GRACE_H:
        return f"正被同进程另一 worker「{label}」持有 ({age_h * 60:.0f} 分钟)"
    return None


def _touch_lock(project, worker=""):
    w = _norm_worker(worker)
    holder = "review-mcp " + _SELF_ID + ((" " + w) if w else "")
    _write_atomic(_lock_path(project), f"{holder} | {time.strftime('%Y-%m-%d %H:%M:%S')}\n")


def _release_lock(project, force=False):
    exists, holder, _age, expired = _lock_info(project)
    if not exists:
        return False
    if force or expired or _holder_parts(holder)[0]:
        try:
            os.remove(_lock_path(project))
            return True
        except OSError:
            return False
    return False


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


def _run_checker(zh_path, text=None):
    """与 scripts/check_bilingual.py 100% 等价的进程内校验 → (struct_ok, suspicious_list, report_text)。"""
    try:
        md = _read_text(zh_path) if text is None else text
    except Exception as e:
        return False, [], f"校验器读取失败: {e}"

    markers = []
    cur_type = None
    buf = []

    def flush():
        nonlocal buf, cur_type
        content = "\n".join(buf).strip()
        if cur_type is not None and (content or buf):
            markers.append((cur_type, content))
        buf = []
        cur_type = None

    md_lines = md.split("\n")
    for line in md_lines:
        m = _CHECK_MARKER_RE.match(line)
        if m:
            flush()
            cur_type = m.group(1).lower()
            continue
        if _CHECK_HEADING_RE.match(line) and cur_type is None:
            flush()
        buf.append(line)
    flush()

    pair_violations = []
    for i in range(len(markers) - 1):
        if markers[i][0] == markers[i + 1][0]:
            pair_violations.append((i, markers[i][0], markers[i + 1][0]))

    pairs = []
    i = 0
    while i < len(markers) - 1:
        if markers[i][0] == "original" and markers[i + 1][0] == "chinese":
            pairs.append((markers[i][1], markers[i + 1][1]))
            i += 2
        else:
            i += 1

    title_warnings = [line.strip()[:50] for line in md_lines if _CHECK_HEADING_RE.match(line) and "/" not in line]

    suspicious = []
    for en, zh in pairs:
        nums = set(_NUM_RE.findall(en)) - {"2024", "2025", "2026"}
        if nums and not (nums & set(_NUM_RE.findall(zh))):
            suspicious.append(
                f"原文:{en[:40].replace(chr(10), ' ')}... | 译文:{zh[:30].replace(chr(10), ' ')}... | 锚点数字:{sorted(nums)}"
            )

    struct_ok = (not pair_violations) and (not title_warnings)
    if struct_ok:
        return True, suspicious, f"标记成对: 满足（{len(pairs)} 对 Original/Chinese）\n标题合并格式: 满足"

    rep = []
    if pair_violations:
        rep.append(f"标记成对: 违反，连续同标记 {len(pair_violations)} 处")
        for idx, a, b in pair_violations[:5]:
            rep.append(f"  [{idx}]->[{idx + 1}] {a} 紧跟 {b}")
    if title_warnings:
        rep.append(f"标题合并格式: 警告，{len(title_warnings)} 个标题无 '/' 分隔")
        for t in title_warnings[:3]:
            rep.append(f'  "{t}"')
    return False, suspicious, "\n".join(rep)


def _run_precheck(project):
    if not os.path.isfile(PRECHECK):
        return "（未找到 scripts/precheck_review.py）"
    try:
        r = subprocess.run(
            [sys.executable, PRECHECK, project],
            capture_output=True, encoding="utf-8", errors="replace", timeout=120, cwd=ROOT, env=_subproc_env(),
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
    """无损解析双语 .zh-CN.md 为 (lines, blocks)。"""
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
                i = j
                pending_heading = None
                continue
            orig_end = j
            zh_start = j + 1
            k = zh_start
            while k < n:
                if _ORIG_RE.match(lines[k]) or _ZH_RE.match(lines[k]):
                    break
                if _HEADING_RE.match(lines[k]):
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


def _parse_doc_cached(zh_path):
    """按 (mtime_ns, size) 缓存已解析的双语文档，避免同一会话内重复读盘解析。"""
    st = os.stat(zh_path)
    key = (st.st_mtime_ns, st.st_size)
    cached = _DOC_CACHE.get(zh_path)
    if cached is not None and cached[0] == key[0] and cached[1] == key[1]:
        return cached[2], cached[3], cached[4]
    raw = _read_text(zh_path)
    lines, blocks = _parse_bilingual_doc(raw)
    if len(_DOC_CACHE) > 256:
        _DOC_CACHE.clear()
    _DOC_CACHE[zh_path] = (key[0], key[1], raw, lines, blocks)
    return raw, lines, blocks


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


def _compute_book_diagnostics(project):
    """扫描全书所有章节，返回总块数、总段数、不对称块清单、引号统计、通读覆盖进度。"""
    chapters = _chapter_list(project)
    st = _load_read_state(project)
    rb = st.get("read_blocks") or {}

    total_blocks = 0
    read_blocks = 0
    read_chapters = 0
    total_en_paras = 0
    total_cn_paras = 0
    asym = []
    unread_chapters = []
    next_unread = None
    corner_open = 0
    curly_open = 0

    for orig_fn, zhp, _kb in chapters:
        if not os.path.isfile(zhp):
            continue
        _raw, lines, blocks = _parse_doc_cached(zhp)
        total_blocks += len(blocks)
        read_set = set(rb.get(orig_fn) or [])
        ch_read = 0
        ch_unread_ids = []
        for b in blocks:
            v = _block_view(lines, b)
            total_en_paras += v["orig_paras"]
            total_cn_paras += v["zh_paras"]
            corner_open += v["chinese"].count("「") + (v["title_zh"].count("「") if v["title_zh"] else 0)
            curly_open += v["chinese"].count("“") + (v["title_zh"].count("“") if v["title_zh"] else 0)
            if v["orig_paras"] != v["zh_paras"]:
                asym.append({
                    "file": orig_fn,
                    "block": v["i"],
                    "orig_paras": v["orig_paras"],
                    "zh_paras": v["zh_paras"],
                    "diff": v["zh_paras"] - v["orig_paras"],
                })
            if v["i"] in read_set:
                ch_read += 1
            else:
                ch_unread_ids.append(v["i"])
                if next_unread is None:
                    next_unread = {"file": orig_fn, "block": v["i"]}
        read_blocks += ch_read
        if blocks and ch_read == len(blocks):
            read_chapters += 1
        elif ch_unread_ids:
            unread_chapters.append({"file": orig_fn, "unread_count": len(ch_unread_ids), "first_unread": ch_unread_ids[0]})

    pct = round(100.0 * read_blocks / total_blocks, 1) if total_blocks else 100.0
    return {
        "total_chapters": len(chapters),
        "read_chapters": read_chapters,
        "total_blocks": total_blocks,
        "read_blocks": read_blocks,
        "read_pct": pct,
        "complete": (total_blocks > 0 and read_blocks == total_blocks),
        "next_unread": next_unread,
        "unread_chapters": unread_chapters,
        "total_en_paras": total_en_paras,
        "total_cn_paras": total_cn_paras,
        "para_diff": total_cn_paras - total_en_paras,
        "asymmetric_blocks": asym,
        "quote_stats": {"corner_open": corner_open, "curly_open": curly_open},
    }


# ---------- 引号统一与 DP 段落对齐 ----------

def _convert_quotes_text(text, style="corner"):
    if style == "corner":
        text = text.replace("‘", "『").replace("’", "』")
        out = []
        depth = 0
        for ch in text:
            if ch == "「":
                depth += 1
                out.append(ch)
            elif ch == "」":
                depth = max(0, depth - 1)
                out.append(ch)
            elif ch == "“":
                if depth > 0:
                    out.append("『")
                else:
                    out.append("「")
                    depth += 1
            elif ch == "”":
                if depth > 1:
                    out.append("』")
                else:
                    out.append("」")
                    depth = max(0, depth - 1)
            else:
                out.append(ch)
        return "".join(out)
    elif style == "curly":
        return text.replace("「", "“").replace("」", "”").replace("『", "‘").replace("』", "’")
    raise ToolError("style 仅支持 corner（「」/『』）或 curly（“”/‘’）")


def _merge_cn_lines(lines):
    out = lines[0]
    for ln in lines[1:]:
        if out.startswith("> ") and ln.startswith("> "):
            out = out + ln[2:]
        else:
            out = out + ln
    return out


def _dp_merge_paragraphs(ep, cp):
    """将多余换行拆分出的 M 条中文行无损合并为 N 条（M > N），按长度比+引号+引用块对齐。"""
    N, M = len(ep), len(cp)
    total_en = max(1, sum(len(x) for x in ep))
    total_cn = max(1, sum(len(x) for x in cp))
    ratio = total_cn / total_en

    en_q = [x.lstrip("> ").startswith(("“", "\"", "‘")) for x in ep]
    cn_q = [x.lstrip("> ").startswith(("「", "『", "“")) for x in cp]
    en_bq = [x.startswith(">") for x in ep]
    cn_bq = [x.startswith(">") for x in cp]

    pref = [0] * (M + 1)
    for j in range(M):
        pref[j + 1] = pref[j] + len(cp[j])

    INF = 1e18
    dp = [[INF] * (M + 1) for _ in range(N + 1)]
    parent = [[-1] * (M + 1) for _ in range(N + 1)]
    dp[0][0] = 0.0

    for i in range(1, N + 1):
        exp_cn = max(1, len(ep[i - 1])) * ratio
        for j in range(i, M - (N - i) + 1):
            for k in range(i - 1, j):
                if dp[i - 1][k] >= INF:
                    continue
                seg_len = pref[j] - pref[k]
                cost = abs(seg_len - exp_cn) / max(15.0, exp_cn)
                if en_q[i - 1] != cn_q[k]:
                    cost += 0.8
                if en_bq[i - 1] != cn_bq[k]:
                    cost += 2.0
                val = dp[i - 1][k] + cost
                if val < dp[i][j]:
                    dp[i][j] = val
                    parent[i][j] = k

    groups = []
    cur = M
    for i in range(N, 0, -1):
        prev = parent[i][cur]
        groups.append(_merge_cn_lines(cp[prev:cur]))
        cur = prev
    groups.reverse()
    return groups


# ---------- 审核报告元数据校验 ----------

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
            rest = m.group(4).strip()
            mm = _TODO_META_RE.search(rest)
            title = mm.group(1) if mm else ""
            ch_cnt = int(mm.group(2)) if mm else 0
            kb = float(mm.group(3)) if mm else 0.0
            rep_tag = mm.group(4).strip() if mm else ""
            has_report = ("已有报告" in rep_tag) or ("已校审" in rep_tag)
            proj = m.group(3)
            author = proj.split(" - ", 1)[0].strip() if " - " in proj else ""
            entries.append({
                "checked": m.group(1).lower() == "x",
                "num": int(m.group(2)),
                "project": proj,
                "author": author,
                "title": title,
                "chapters": ch_cnt,
                "size_kb": kb,
                "has_report": has_report,
                "report_tag": rep_tag,
                "rest": rest,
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
                rest_clean = re.sub(r"\s*（\d{4}-\d{2}-\d{2}\s+[^）]*）\s*$", "", rest)
                lines[idx] = f"- [x] **{m.group(2)}｜`{project}`**{rest_clean}（{note}）"
                break
        if not found:
            return False, f"校审待办.md 中未找到 `{project}`"
        _write_atomic(TODO_MD, "\n".join(lines) + "\n")
        return True, "已更新勾选备注" if already else "已勾选完成"


# ---------- 工具实现 ----------

def tool_review_list_queue(status="pending", has_report=None, author="", min_kb=0.0, max_kb=0.0, limit=30):
    entries = _read_todo_entries()
    done_cnt = sum(1 for e in entries if e["checked"])
    pending_cnt = len(entries) - done_cnt
    locked_list = []
    filtered = []

    for e in entries:
        exists, holder, age_h, expired = _lock_info(e["project"])
        is_locked = exists and not expired
        if is_locked:
            locked_list.append({"num": e["num"], "project": e["project"], "holder": holder, "age_h": round(age_h, 2)})
        if status == "pending" and e["checked"]:
            continue
        if status == "done" and not e["checked"]:
            continue
        if status == "locked" and not is_locked:
            continue
        if has_report is True and not e["has_report"]:
            continue
        if has_report is False and e["has_report"]:
            continue
        if author and author.lower() not in e["author"].lower() and author.lower() not in e["project"].lower():
            continue
        if min_kb and e["size_kb"] < min_kb:
            continue
        if max_kb and e["size_kb"] > max_kb:
            continue
        filtered.append({
            "num": e["num"],
            "project": e["project"],
            "title": e["title"],
            "chapters": e["chapters"],
            "size_kb": e["size_kb"],
            "has_report": e["has_report"],
            "checked": e["checked"],
            "locked": is_locked,
            "locked_by": holder if is_locked else "",
        })

    return json.dumps({
        "total": len(entries),
        "done": done_cnt,
        "pending": pending_cnt,
        "active_locks": locked_list,
        "matched": len(filtered),
        "items": filtered[:max(1, min(int(limit or 30), 200))],
    }, ensure_ascii=False)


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
        "next": f'调用 review_begin("{target}") 获取预检结果、术语表、旧审核报告与章节清单，再循环调用 review_get_next_batch 完成 100% 通读。',
    }, ensure_ascii=False)


def tool_review_release_lock(project, clear_progress=False, worker=""):
    w = _norm_worker(worker)
    _proj_path(project)
    reason = _lock_blocks_worker(project, w)
    if reason:
        raise ToolError(f"无法释放他人的活跃锁: {reason}")
    released = _release_lock(project, force=False)
    if clear_progress:
        _clear_read_state(project)
    return json.dumps({
        "project": project,
        "lock_released": released,
        "progress_cleared": bool(clear_progress),
    }, ensure_ascii=False)


def tool_review_begin(project, worker=""):
    w = _norm_worker(worker)
    pdir = _proj_path(project)
    reason = _lock_blocks_worker(project, w)
    if not reason:
        _touch_lock(project, w)

    chapters = _chapter_list(project)
    precheck_txt = _run_precheck(project)
    diag = _compute_book_diagnostics(project)

    ch_summary = []
    struct_fails = []
    suspicious_total = 0
    first_headings = []  # (orig_fn, title_zh)
    single_quote_chs = []
    dup_adj_blocks = []
    ocr_hits = []
    ocr_total = 0

    for idx, (orig_fn, zhp, kb) in enumerate(chapters, 1):
        if not os.path.isfile(zhp):
            ch_summary.append({"i": idx, "file": orig_fn, "kb": kb, "missing": True})
            struct_fails.append(f"{orig_fn}(译文缺失)")
            continue
        raw, lines, blocks = _parse_doc_cached(zhp)
        ok, susp, _ = _run_checker(zhp, text=raw)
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

        sq_cnt = 0
        prev_zh = ""
        got_h = False
        for b in blocks:
            v = _block_view(lines, b)
            if not got_h and v["title_zh"]:
                first_headings.append((orig_fn, v["title_zh"]))
                got_h = True
            zh_txt = v["chinese"]
            sq_cnt += zh_txt.count("‘")
            if prev_zh and len(zh_txt) >= 15 and zh_txt == prev_zh and len(dup_adj_blocks) < 15:
                dup_adj_blocks.append({
                    "file": orig_fn,
                    "blocks": [v["i"] - 1, v["i"]],
                    "snippet": zh_txt[:45].replace("\n", " "),
                })
            prev_zh = zh_txt
            found_ocr = _OCR_TRAD_RE.findall(zh_txt)
            if found_ocr:
                ocr_total += len(found_ocr)
                if len(ocr_hits) < 15:
                    m0 = _OCR_TRAD_RE.search(zh_txt)
                    s0 = max(0, m0.start() - 15)
                    e0 = min(len(zh_txt), m0.end() + 15)
                    ocr_hits.append({
                        "file": orig_fn,
                        "block": v["i"],
                        "chars": "".join(sorted(set(found_ocr))),
                        "snippet": zh_txt[s0:e0].replace("\n", " "),
                    })
        if sq_cnt >= 3:
            single_quote_chs.append({"file": orig_fn, "single_open_quotes": sq_cnt})

    numbered_cnt = sum(1 for _fn, t in first_headings if _CH_NUM_RE.match(t))
    missing_ch_num = []
    if first_headings and numbered_cnt * 2 >= len(first_headings):
        for fn, t in first_headings:
            if not _CH_NUM_RE.match(t) and not _FRONTMATTER_RE.match(t):
                missing_ch_num.append({"file": fn, "title_zh": t})

    auto_audit = {
        "missing_chapter_num_headings": missing_ch_num[:25],
        "single_quote_dialogue_chapters": single_quote_chs[:20],
        "duplicate_adjacent_cn_blocks": dup_adj_blocks,
        "ocr_trad_char_total": ocr_total,
        "ocr_trad_char_samples": ocr_hits,
    }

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
        "total_blocks": diag["total_blocks"],
        "total_kb": round(sum(kb for _, _, kb in chapters), 1),
        "struct_failures": struct_fails,
        "suspicious_anchors_total": suspicious_total,
        "quote_stats": diag["quote_stats"],
        "auto_audit": auto_audit,
        "para_summary": {
            "en": diag["total_en_paras"],
            "cn": diag["total_cn_paras"],
            "diff": diag["para_diff"],
            "asymmetric_block_count": len(diag["asymmetric_blocks"]),
            "asymmetric_sample": diag["asymmetric_blocks"][:20],
        },
        "read_progress": {
            "read_blocks": diag["read_blocks"],
            "total_blocks": diag["total_blocks"],
            "read_pct": diag["read_pct"],
            "next_unread": diag["next_unread"],
        },
        "has_existing_report": bool(rep_txt),
        "precheck": _clip(precheck_txt, 9000),
        "project_spec": spec_txt,
        "glossary": gloss_txt,
        "existing_report": rep_txt if rep_txt else "（本书当前无旧审核报告，请按 9 项清单全书核查）",
        "chapters": ch_summary,
    }
    raw = json.dumps(payload, ensure_ascii=False)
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
        payload["existing_report"] = _clip(rep_txt, 4500) if rep_txt else payload["existing_report"]
        payload["glossary"] = _clip(gloss_txt, 3000)
        raw = json.dumps(payload, ensure_ascii=False)
    return raw


def tool_review_get_blocks(project, fname, start_block=1, max_blocks=0, worker=""):
    orig_fn, zhp = _resolve_zh_path(project, fname)
    _raw, lines, blocks = _parse_doc_cached(zhp)
    total = len(blocks)
    if start_block < 1:
        start_block = 1
    if start_block > total and total > 0:
        raise ToolError(f"start_block={start_block} 超出本章总块数 {total}")

    def _bytes(obj):
        return len(json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    out_blocks = []
    base = {"project": project, "file": orig_fn, "total_blocks": total, "blocks": []}
    used = _bytes(base) + 300
    for b in blocks[start_block - 1:]:
        if max_blocks and len(out_blocks) >= max_blocks:
            break
        v = _block_view(lines, b)
        need = _bytes(v) + 2
        if out_blocks and used + need > RESULT_SAFE_BYTES:
            break
        out_blocks.append(v)
        used += need

    _mark_blocks_read(project, [(orig_fn, v["i"]) for v in out_blocks])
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


def _format_compact_block(v):
    asym = "!" if v["orig_paras"] != v["zh_paras"] else ""
    h_part = f" {v['heading']}" if v["heading"] else ""
    return f"--- B{v['i']} [{v['orig_paras']}/{v['zh_paras']}{asym}]{h_part} ---\n[EN]\n{v['original']}\n[ZH]\n{v['chinese']}\n"


def tool_review_get_next_batch(project, target_kb=90, start_file="", start_block=1, unread_only=True, fmt="compact", worker=""):
    """按阅读序跨章打包读取下一批双语块（默认 90KB、紧凑文本格式，上限 240KB），自动更新已读账本。"""
    if fmt not in ("compact", "json"):
        raise ToolError("format 仅支持 compact 或 json")
    w = _norm_worker(worker)
    _proj_path(project)
    reason = _lock_blocks_worker(project, w)
    if not reason:
        _touch_lock(project, w)

    target_bytes = max(10000, min(int(float(target_kb or 90) * 1024), MAX_BATCH_BYTES))
    chapters = _chapter_list(project)
    st = _load_read_state(project)
    rb = st.get("read_blocks") or {}

    norm_start = ""
    if start_file:
        norm_start, _ = _resolve_zh_path(project, start_file)
    started = (not norm_start)

    items = []
    compact_chunks = []
    used = 400
    newly_read = []
    files_covered = []
    full = False

    for orig_fn, zhp, _kb in chapters:
        if not started:
            if orig_fn == norm_start:
                started = True
            else:
                continue
        if not os.path.isfile(zhp):
            continue
        _raw, lines, blocks = _parse_doc_cached(zhp)
        read_set = set(rb.get(orig_fn) or [])
        file_header_emitted = False
        for b in blocks:
            if orig_fn == norm_start and b["i"] < int(start_block or 1):
                continue
            if unread_only and b["i"] in read_set:
                continue
            v = _block_view(lines, b)
            if fmt == "compact":
                chunk = ""
                if not file_header_emitted:
                    chunk += f"\n>>> FILE: {orig_fn} ({len(blocks)} blocks)\n"
                chunk += _format_compact_block(v)
                need = len(chunk.encode("utf-8"))
                if newly_read and used + need > target_bytes:
                    full = True
                    break
                compact_chunks.append(chunk)
                file_header_emitted = True
            else:
                entry = {"file": orig_fn, "total_blocks_in_file": len(blocks), **v}
                need = len(json.dumps(entry, ensure_ascii=False).encode("utf-8")) + 2
                if newly_read and used + need > target_bytes:
                    full = True
                    break
                items.append(entry)
            newly_read.append((orig_fn, v["i"]))
            if not files_covered or files_covered[-1] != orig_fn:
                files_covered.append(orig_fn)
            used += need
        if full or (newly_read and used >= target_bytes * 0.94):
            break

    _mark_blocks_read(project, newly_read)
    diag = _compute_book_diagnostics(project)

    if fmt == "compact":
        nxt = diag["next_unread"]
        nxt_str = f"{nxt['file']}#B{nxt['block']}" if nxt else "NONE"
        header = (
            f"=== BATCH project={project} blocks={len(newly_read)} bytes={used} "
            f"read={diag['read_blocks']}/{diag['total_blocks']} ({diag['read_pct']}%) "
            f"chapters={diag['read_chapters']}/{diag['total_chapters']} "
            f"complete={diag['complete']} next={nxt_str} ===\n"
            f"FILES: {', '.join(files_covered)}\n"
        )
        return header + "".join(compact_chunks)

    return json.dumps({
        "project": project,
        "returned_blocks": len(items),
        "returned_bytes": used,
        "files_in_batch": files_covered,
        "progress": {
            "read_blocks": diag["read_blocks"],
            "total_blocks": diag["total_blocks"],
            "read_chapters": diag["read_chapters"],
            "total_chapters": diag["total_chapters"],
            "read_pct": diag["read_pct"],
            "complete": diag["complete"],
            "next_unread": diag["next_unread"],
        },
        "blocks": items,
    }, ensure_ascii=False)


def tool_review_get_progress(project):
    _proj_path(project)
    diag = _compute_book_diagnostics(project)
    exists, holder, age_h, expired = _lock_info(project)
    return json.dumps({
        "project": project,
        "lock": {"exists": exists, "holder": holder, "age_h": round(age_h, 2), "expired": expired},
        "read_blocks": diag["read_blocks"],
        "total_blocks": diag["total_blocks"],
        "read_chapters": diag["read_chapters"],
        "total_chapters": diag["total_chapters"],
        "read_pct": diag["read_pct"],
        "complete": diag["complete"],
        "next_unread": diag["next_unread"],
        "unread_chapters_sample": diag["unread_chapters"][:15],
        "para_diff": diag["para_diff"],
        "asymmetric_block_count": len(diag["asymmetric_blocks"]),
        "quote_stats": diag["quote_stats"],
    }, ensure_ascii=False)


def tool_review_search_book(project, query="", queries=None, is_regex=False, scope="chinese", max_hits=50, worker=""):
    if scope not in ("chinese", "original", "both", "heading"):
        raise ToolError("scope 仅支持 chinese / original / both / heading")
    multi_mode = bool(queries)
    if multi_mode:
        if not isinstance(queries, list) or not all(isinstance(q, str) and q for q in queries):
            raise ToolError("queries 须为非空字符串数组")
        q_list = queries
    else:
        if not query:
            raise ToolError("query 与 queries 不能同时为空")
        q_list = [query]

    compiled = []
    for q in q_list:
        try:
            rx = re.compile(q if is_regex else re.escape(q))
        except re.error as e:
            raise ToolError(f"正则表达式无效 ({q!r}): {e}")
        compiled.append({"query": q, "rx": rx, "total_matches": 0, "hits": []})

    per_query_cap = min(max_hits, 20) if multi_mode and max_hits == 50 else max_hits
    chapters = _chapter_list(project)
    for orig_fn, zhp, _kb in chapters:
        if not os.path.isfile(zhp):
            continue
        _raw, lines, blocks = _parse_doc_cached(zhp)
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
                for item in compiled:
                    for m in item["rx"].finditer(txt):
                        item["total_matches"] += 1
                        if len(item["hits"]) < per_query_cap:
                            s = max(0, m.start() - 35)
                            e = min(len(txt), m.end() + 35)
                            item["hits"].append({
                                "file": orig_fn,
                                "block": v["i"],
                                "field": field,
                                "match": m.group(0),
                                "snippet": txt[s:e].replace("\n", " "),
                            })

    if multi_mode:
        return json.dumps({
            "project": project,
            "scope": scope,
            "queries_count": len(compiled),
            "results": [
                {
                    "query": c["query"],
                    "total_matches": c["total_matches"],
                    "returned": len(c["hits"]),
                    "hits": c["hits"],
                }
                for c in compiled
            ],
        }, ensure_ascii=False)

    c0 = compiled[0]
    return json.dumps({
        "project": project,
        "query": c0["query"],
        "scope": scope,
        "total_matches": c0["total_matches"],
        "returned": len(c0["hits"]),
        "hits": c0["hits"],
    }, ensure_ascii=False)


def _parse_patch_map(patches):
    if not isinstance(patches, dict) or not patches:
        raise ToolError('patches 须为非空对象，如 {"3": {"chinese": "...", "title_zh": "..."}}')
    parsed = {}
    for k, v in patches.items():
        try:
            bi = int(k)
        except (TypeError, ValueError):
            raise ToolError(f"无效块号键: {k!r}")
        parsed[bi] = v
    return parsed


def tool_review_patch_blocks(project, fname="", patches=None, file_patches=None, worker=""):
    w = _norm_worker(worker)
    reason = _lock_blocks_worker(project, w)
    if reason:
        raise ToolError(f"{project} 当前被锁定，禁止写入: {reason}")

    if file_patches is not None:
        if not isinstance(file_patches, dict) or not file_patches:
            raise ToolError('file_patches 须为非空对象，如 {"ch1.md": {"1": {"title_zh": "..."}}}')
        plan = []
        for fn, pm in file_patches.items():
            orig_fn, zhp = _resolve_zh_path(project, fn)
            plan.append((orig_fn, zhp, _parse_patch_map(pm)))
        details = []
        total_changes = 0
        total_susp = 0
        with _file_lock(project):
            for orig_fn, zhp, parsed_patches in plan:
                old_text, lines, blocks = _parse_doc_cached(zhp)
                new_text, changes = _apply_doc_patches(lines, blocks, parsed_patches)
                _write_atomic(zhp, new_text)
                ok, susp, report = _run_checker(zhp, text=new_text)
                if not ok:
                    _write_atomic(zhp, old_text)
                    errs = [ln for ln in report.splitlines() if ln.strip() and not ln.startswith("文件:")][:15]
                    raise ToolError(f"{orig_fn} 结构校验未通过，已自动回滚该文件:\n" + "\n".join(errs))
                total_changes += len(changes)
                total_susp += len(susp)
                details.append({"file": orig_fn, "patched_count": len(changes), "changes": changes})
            _touch_lock(project, w)
        return json.dumps({
            "status": "PASS",
            "project": project,
            "files_patched": len(details),
            "total_patched_count": total_changes,
            "suspicious_anchors": total_susp,
            "details": details,
        }, ensure_ascii=False)

    orig_fn, zhp = _resolve_zh_path(project, fname)
    parsed_patches = _parse_patch_map(patches)

    with _file_lock(project):
        old_text, lines, blocks = _parse_doc_cached(zhp)
        new_text, changes = _apply_doc_patches(lines, blocks, parsed_patches)
        _write_atomic(zhp, new_text)
        ok, susp, report = _run_checker(zhp, text=new_text)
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


def tool_review_replace_in_book(project, old_text="", new_text=None, rules=None, files=None, is_regex=False, dry_run=True, worker=""):
    """支持单规则 (old_text, new_text) 或多规则数组 rules=[{old, new, is_regex?, files?}]。"""
    w = _norm_worker(worker)
    if not dry_run:
        reason = _lock_blocks_worker(project, w)
        if reason:
            raise ToolError(f"{project} 当前被锁定，禁止写入: {reason}")

    compiled_rules = []
    if rules:
        if not isinstance(rules, list):
            raise ToolError("rules 须为对象数组 [{old, new, is_regex?, files?}]")
        for idx, r in enumerate(rules):
            if not isinstance(r, dict) or not r.get("old") or r.get("new") is None:
                raise ToolError(f"rules[{idx}] 缺少 old 或 new")
            r_regex = bool(r.get("is_regex", is_regex))
            try:
                rx = re.compile(r["old"] if r_regex else re.escape(r["old"]))
            except re.error as e:
                raise ToolError(f"rules[{idx}] 正则表达式无效: {e}")
            r_files = None
            if r.get("files"):
                r_files = {_resolve_zh_path(project, f)[0] for f in r["files"]}
            compiled_rules.append({"old": r["old"], "new": r["new"], "rx": rx, "files": r_files, "hits": 0})
    else:
        if not old_text:
            raise ToolError("old_text 与 rules 不能同时为空")
        if new_text is None:
            raise ToolError("new_text 不能为 None")
        try:
            rx = re.compile(old_text if is_regex else re.escape(old_text))
        except re.error as e:
            raise ToolError(f"正则表达式无效: {e}")
        compiled_rules.append({"old": old_text, "new": new_text, "rx": rx, "files": None, "hits": 0})

    chapters = _chapter_list(project)
    if files:
        allow = {_resolve_zh_path(project, f)[0] for f in files}
        chapters = [c for c in chapters if c[0] in allow]

    file_results = []
    total_repl = 0
    samples = []

    with _file_lock(project):
        for orig_fn, zhp, _kb in chapters:
            if not os.path.isfile(zhp):
                continue
            raw, lines, blocks = _parse_doc_cached(zhp)
            patches = {}
            file_hits = 0
            for b in blocks:
                v = _block_view(lines, b)
                zh_cur = v["chinese"]
                t_cur = v["title_zh"]
                zh_changed = False
                t_changed = False
                for r in compiled_rules:
                    if r["files"] is not None and orig_fn not in r["files"]:
                        continue
                    zh_next, n1 = r["rx"].subn(r["new"], zh_cur)
                    if n1:
                        if len(samples) < 15:
                            m = r["rx"].search(zh_cur)
                            if m:
                                s = max(0, m.start() - 20)
                                e = min(len(zh_cur), m.end() + 20)
                                samples.append({"file": orig_fn, "block": v["i"], "rule": r["old"],
                                                "before": zh_cur[s:e].replace("\n", " ")})
                        zh_cur = zh_next
                        zh_changed = True
                        file_hits += n1
                        r["hits"] += n1
                    if t_cur:
                        t_next, n2 = r["rx"].subn(r["new"], t_cur)
                        if n2:
                            if len(samples) < 15:
                                samples.append({"file": orig_fn, "block": v["i"], "field": "title_zh",
                                                "before": t_cur, "after": t_next})
                            t_cur = t_next
                            t_changed = True
                            file_hits += n2
                            r["hits"] += n2
                p = {}
                if zh_changed:
                    p["chinese"] = zh_cur
                if t_changed:
                    p["title_zh"] = t_cur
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
                ok, _susp, report = _run_checker(zhp, text=new_doc)
                if not ok:
                    _write_atomic(zhp, raw)
                    raise ToolError(f"{orig_fn} 替换后结构校验未通过，已回滚该文件:\n{report[:400]}")
                file_results.append({"file": orig_fn, "replacements": file_hits, "blocks": sorted(patches.keys()), "status": "PASS"})
        if not dry_run and total_repl > 0:
            _touch_lock(project, w)

    return json.dumps({
        "dry_run": dry_run,
        "project": project,
        "rules_count": len(compiled_rules),
        "rule_hits": [{"old": r["old"], "new": r["new"], "hits": r["hits"]} for r in compiled_rules],
        "files_affected": len(file_results),
        "total_replacements": total_repl,
        "details": file_results[:40],
        "samples": samples,
    }, ensure_ascii=False)


def tool_review_unify_quotes(project, style="corner", files=None, dry_run=True, worker=""):
    """全书或指定章节统一中文引号体例（仅作用于 ===Chinese=== 与中文标题）。"""
    w = _norm_worker(worker)
    if not dry_run:
        reason = _lock_blocks_worker(project, w)
        if reason:
            raise ToolError(f"{project} 当前被锁定，禁止写入: {reason}")
    chapters = _chapter_list(project)
    if files:
        allow = {_resolve_zh_path(project, f)[0] for f in files}
        chapters = [c for c in chapters if c[0] in allow]

    affected = []
    total_blocks_changed = 0
    with _file_lock(project):
        for orig_fn, zhp, _kb in chapters:
            if not os.path.isfile(zhp):
                continue
            raw, lines, blocks = _parse_doc_cached(zhp)
            patches = {}
            for b in blocks:
                v = _block_view(lines, b)
                p = {}
                new_zh = _convert_quotes_text(v["chinese"], style)
                if new_zh != v["chinese"]:
                    p["chinese"] = new_zh
                if v["title_zh"]:
                    new_t = _convert_quotes_text(v["title_zh"], style)
                    if new_t != v["title_zh"]:
                        p["title_zh"] = new_t
                if p:
                    patches[b["i"]] = p
            if not patches:
                continue
            total_blocks_changed += len(patches)
            if not dry_run:
                new_doc, _ = _apply_doc_patches(lines, blocks, patches)
                _write_atomic(zhp, new_doc)
                ok, _susp, report = _run_checker(zhp, text=new_doc)
                if not ok:
                    _write_atomic(zhp, raw)
                    raise ToolError(f"{orig_fn} 引号统一后校验失败，已回滚:\n{report[:300]}")
            affected.append({"file": orig_fn, "blocks_changed": len(patches)})
        if not dry_run and total_blocks_changed > 0:
            _touch_lock(project, w)

    return json.dumps({
        "dry_run": dry_run,
        "project": project,
        "style": style,
        "files_affected": len(affected),
        "blocks_changed": total_blocks_changed,
        "details": affected[:50],
    }, ensure_ascii=False)


def tool_review_move_across_blocks(project, fname, from_block, to_block, text, position="prepend", worker=""):
    """在相邻中文块间安全搬运错位句段（严禁触碰英文原文），落盘后自动校验回滚。"""
    w = _norm_worker(worker)
    orig_fn, zhp = _resolve_zh_path(project, fname)
    reason = _lock_blocks_worker(project, w)
    if reason:
        raise ToolError(f"{project} 当前被锁定，禁止写入: {reason}")
    fb, tb = int(from_block), int(to_block)
    if fb == tb:
        raise ToolError("from_block 与 to_block 不能相同")
    if position not in ("prepend", "append"):
        raise ToolError("position 仅支持 prepend 或 append")
    seg = text.strip()
    if not seg:
        raise ToolError("text 不能为空")

    with _file_lock(project):
        raw, lines, blocks = _parse_doc_cached(zhp)
        by_i = {b["i"]: b for b in blocks}
        if fb not in by_i or tb not in by_i:
            raise ToolError(f"块号越界: from={fb}, to={tb}（本章共 {len(blocks)} 块）")
        vf = _block_view(lines, by_i[fb])
        vt = _block_view(lines, by_i[tb])
        if seg not in vf["chinese"]:
            raise ToolError(f"块 {fb} 中文正文中未找到指定待搬运文本")
        new_from = vf["chinese"].replace(seg, "", 1).strip()
        new_from = re.sub(r"\n{3,}", "\n\n", new_from)
        if not new_from:
            raise ToolError(f"搬运后块 {fb} 中文正文将为空，拒绝操作")
        new_to = (seg + "\n" + vt["chinese"]) if position == "prepend" else (vt["chinese"] + "\n" + seg)
        new_doc, _ = _apply_doc_patches(lines, blocks, {fb: {"chinese": new_from}, tb: {"chinese": new_to}})
        _write_atomic(zhp, new_doc)
        ok, _susp, report = _run_checker(zhp, text=new_doc)
        if not ok:
            _write_atomic(zhp, raw)
            raise ToolError(f"跨块搬运后校验未通过，已回滚:\n{report[:300]}")
        _touch_lock(project, w)

    return json.dumps({
        "status": "PASS",
        "project": project,
        "file": orig_fn,
        "moved_from": fb,
        "moved_to": tb,
        "position": position,
        "moved_chars": len(seg),
    }, ensure_ascii=False)


def tool_review_align_paragraphs(project, fname="", mode="check", dry_run=True, include_context=True, worker=""):
    """检测或无损对齐中英文段落数（mode=check 仅诊断并附首尾句上下文；mode=merge_extra 对 CN>EN 块跑 DP 合并）。"""
    w = _norm_worker(worker)
    if mode not in ("check", "merge_extra"):
        raise ToolError("mode 仅支持 check 或 merge_extra")
    if mode == "merge_extra" and not dry_run:
        reason = _lock_blocks_worker(project, w)
        if reason:
            raise ToolError(f"{project} 当前被锁定，禁止写入: {reason}")

    chapters = _chapter_list(project)
    if fname:
        target_fn, _ = _resolve_zh_path(project, fname)
        chapters = [c for c in chapters if c[0] == target_fn]

    asym_all = []
    merged_blocks = 0
    remaining_lt = []

    def _snip(s, n=80):
        s = s.replace("\n", " ").strip()
        return s if len(s) <= n else s[:n] + "…"

    with _file_lock(project):
        for orig_fn, zhp, _kb in chapters:
            if not os.path.isfile(zhp):
                continue
            raw, lines, blocks = _parse_doc_cached(zhp)
            views = [_block_view(lines, b) for b in blocks]
            patches = {}
            for idx, v in enumerate(views):
                if v["orig_paras"] == v["zh_paras"]:
                    continue
                item = {
                    "file": orig_fn,
                    "block": v["i"],
                    "orig_paras": v["orig_paras"],
                    "zh_paras": v["zh_paras"],
                    "diff": v["zh_paras"] - v["orig_paras"],
                }
                if include_context and len(asym_all) < 30:
                    ep_l = [l for l in v["original"].split("\n") if l.strip()]
                    cp_l = [l for l in v["chinese"].split("\n") if l.strip()]
                    item["en_first"] = _snip(ep_l[0]) if ep_l else ""
                    item["en_last"] = _snip(ep_l[-1]) if ep_l else ""
                    item["cn_first"] = _snip(cp_l[0]) if cp_l else ""
                    item["cn_last"] = _snip(cp_l[-1]) if cp_l else ""
                    if idx > 0:
                        prev_cp = [l for l in views[idx - 1]["chinese"].split("\n") if l.strip()]
                        if prev_cp:
                            item["prev_cn_last"] = _snip(prev_cp[-1], 60)
                    if idx + 1 < len(views):
                        next_cp = [l for l in views[idx + 1]["chinese"].split("\n") if l.strip()]
                        if next_cp:
                            item["next_cn_first"] = _snip(next_cp[0], 60)
                asym_all.append(item)
                if mode == "merge_extra":
                    if v["zh_paras"] > v["orig_paras"]:
                        ep = [l for l in v["original"].split("\n") if l.strip()]
                        cp = [l for l in v["chinese"].split("\n") if l.strip()]
                        merged = _dp_merge_paragraphs(ep, cp)
                        patches[v["i"]] = {"chinese": "\n".join(merged)}
                        merged_blocks += 1
                    else:
                        remaining_lt.append({"file": orig_fn, "block": v["i"], "orig_paras": v["orig_paras"], "zh_paras": v["zh_paras"]})
            if mode == "merge_extra" and not dry_run and patches:
                new_doc, _ = _apply_doc_patches(lines, blocks, patches)
                _write_atomic(zhp, new_doc)
                ok, _susp, report = _run_checker(zhp, text=new_doc)
                if not ok:
                    _write_atomic(zhp, raw)
                    raise ToolError(f"{orig_fn} 段落对齐后校验未通过，已回滚:\n{report[:300]}")
        if mode == "merge_extra" and not dry_run and merged_blocks > 0:
            _touch_lock(project, w)

    return json.dumps({
        "project": project,
        "mode": mode,
        "dry_run": dry_run,
        "asymmetric_found": len(asym_all),
        "merged_blocks": merged_blocks,
        "remaining_cn_lt_en": remaining_lt,
        "asymmetric_list": asym_all[:60],
    }, ensure_ascii=False)


def _upsert_glossary_entries(gloss_text, entries):
    """增量更新或追加术语表 Markdown 表格条目。"""
    lines = gloss_text.splitlines()
    updated = 0
    added = 0
    for ent in entries:
        en = (ent.get("en") or "").strip()
        zh = (ent.get("zh") or "").strip()
        note = (ent.get("note") or "").strip()
        if not en or not zh:
            raise ToolError("glossary_entries 每条须含非空 en 与 zh")
        row_new = f"| {en} | {zh} | {note} |"
        found = False
        for idx, ln in enumerate(lines):
            if ln.startswith("|") and "|" in ln[1:]:
                cols = [c.strip() for c in ln.strip().strip("|").split("|")]
                if cols and cols[0].lower() == en.lower():
                    lines[idx] = row_new
                    found = True
                    updated += 1
                    break
        if not found:
            # 追加到最后一个表格末尾，若无表格则新建
            last_tbl = -1
            for idx, ln in enumerate(lines):
                if ln.startswith("|"):
                    last_tbl = idx
            if last_tbl >= 0:
                lines.insert(last_tbl + 1, row_new)
            else:
                lines.extend(["", "| 原文 | 译法 | 说明 |", "|------|------|------|", row_new])
            added += 1
    return "\n".join(lines).rstrip() + "\n", updated, added


def tool_review_update_docs(project, report_content="", glossary_content="", glossary_entries=None, worker=""):
    w = _norm_worker(worker)
    pdir = _proj_path(project)
    reason = _lock_blocks_worker(project, w)
    if reason:
        raise ToolError(f"{project} 当前被锁定，禁止写入: {reason}")
    if not report_content and not glossary_content and not glossary_entries:
        raise ToolError("report_content、glossary_content、glossary_entries 至少提供一个")

    updated = []
    if report_content:
        missing, date_str, grade_str = _validate_report_meta(report_content)
        if missing:
            raise ToolError("审核报告缺少 refresh_progress.py 必需字段: " + "、".join(missing))
        _write_atomic(os.path.join(pdir, "审核报告.md"), report_content.rstrip() + "\n")
        updated.append(f"审核报告.md（日期={date_str}，等级={grade_str}）")
    gp = os.path.join(pdir, "术语表.md")
    if glossary_content:
        _write_atomic(gp, glossary_content.rstrip() + "\n")
        updated.append("术语表.md（整篇更新）")
    elif glossary_entries:
        cur = _read_text(gp) if os.path.isfile(gp) else "# 术语表\n"
        new_g, u_cnt, a_cnt = _upsert_glossary_entries(cur, glossary_entries)
        _write_atomic(gp, new_g)
        updated.append(f"术语表.md（更新 {u_cnt} 条，新增 {a_cnt} 条）")
    _touch_lock(project, w)
    return json.dumps({"status": "OK", "project": project, "updated": updated}, ensure_ascii=False)


def tool_review_finish_book(
    project, grade="", summary_note="", rebuild_epub=True, refresh_board=True,
    allow_para_diff=False, allow_unread=False, worker=""
):
    w = _norm_worker(worker)
    pdir = _proj_path(project)
    reason = _lock_blocks_worker(project, w)
    if reason:
        raise ToolError(f"{project} 当前被锁定，无法结案: {reason}")

    # 1. 100% 通读覆盖门禁
    diag = _compute_book_diagnostics(project)
    if not allow_unread and not diag["complete"]:
        sample = ", ".join(f"{u['file']}(缺{u['unread_count']}块)" for u in diag["unread_chapters"][:8])
        raise ToolError(
            f"未完成 100% 全文通读，禁止结案：已读 {diag['read_blocks']}/{diag['total_blocks']} 块"
            f"（{diag['read_pct']}%），未读章节示例：{sample}"
        )

    # 2. 核验审核报告
    rp = os.path.join(pdir, "审核报告.md")
    if not os.path.isfile(rp):
        raise ToolError(f"缺少 翻译项目/{project}/审核报告.md，请先调用 review_update_docs 写入报告")
    missing, date_str, parsed_grade = _validate_report_meta(_read_text(rp))
    if missing:
        raise ToolError("审核报告缺少必需字段: " + "、".join(missing))

    # 3. 段落对齐门禁
    if not allow_para_diff and diag["asymmetric_blocks"]:
        sample = ", ".join(f"{a['file']}#B{a['block']}({a['orig_paras']}!={a['zh_paras']})" for a in diag["asymmetric_blocks"][:8])
        raise ToolError(
            f"存在 {len(diag['asymmetric_blocks'])} 处段落不对称块（EN={diag['total_en_paras']}, CN={diag['total_cn_paras']}），"
            f"请先修复后再结案（或显式传 allow_para_diff=true）：{sample}"
        )

    # 4. 全章结构校验
    chapters = _chapter_list(project)
    fails = []
    for orig_fn, zhp, _kb in chapters:
        if not os.path.isfile(zhp):
            fails.append(f"{orig_fn}(缺失)")
            continue
        raw_txt, _l, _b = _parse_doc_cached(zhp)
        ok, _susp, _ = _run_checker(zhp, text=raw_txt)
        if not ok:
            fails.append(orig_fn)
    if fails:
        raise ToolError(f"存在结构校验未通过的章节（共 {len(fails)} 篇），禁止结案: " + ", ".join(fails[:10]))

    # 5. 重打 EPUB（自动注入 Homebrew PATH）
    epub_msg = "跳过（rebuild_epub=false）"
    if rebuild_epub:
        if os.path.isfile(PACKAGER):
            r = subprocess.run(
                [sys.executable, PACKAGER, "--project", project, "--force"],
                capture_output=True, encoding="utf-8", errors="replace", timeout=300, cwd=ROOT, env=_subproc_env(),
            )
            if r.returncode != 0:
                raise ToolError("EPUB 重打包失败:\n" + ((r.stderr or "") + (r.stdout or ""))[:500])
            epub_msg = (r.stdout or "").strip().splitlines()[-1] if (r.stdout or "").strip() else "打包成功"
        else:
            epub_msg = "未找到 scripts/package_finished_books.py"

    # 6. 勾选校审待办.md
    final_grade = grade.strip() or (parsed_grade.split()[0] if parsed_grade else "")
    todo_ok, todo_msg = _mark_todo_done(project, final_grade, summary_note)

    # 7. 释放校审锁并清理通读状态缓存
    _release_lock(project, force=False)
    _clear_read_state(project)

    # 8. 刷新全局看板
    refresh_msg = "跳过（refresh_board=false）"
    if refresh_board and os.path.isfile(REFRESHER):
        r = subprocess.run(
            [sys.executable, REFRESHER],
            capture_output=True, encoding="utf-8", errors="replace", timeout=180, cwd=ROOT, env=_subproc_env(),
        )
        if r.returncode != 0:
            refresh_msg = "刷新失败: " + ((r.stderr or "") + (r.stdout or ""))[:300]
        else:
            refresh_msg = "Plan.md 与根 translation_queue.csv 已刷新"

    return json.dumps({
        "status": "FINISHED",
        "project": project,
        "chapters_verified": len(chapters),
        "blocks_verified": diag["total_blocks"],
        "read_coverage_pct": diag["read_pct"],
        "para_aligned": (len(diag["asymmetric_blocks"]) == 0),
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
        "name": "review_list_queue",
        "description": "结构化查询 校审待办.md 队列状态，支持按状态（pending/done/locked/all）、有无旧报告、作者、体量区间筛选并返回当前活跃锁。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["pending", "done", "locked", "all"], "default": "pending"},
                "has_report": {"type": "boolean", "description": "可选：true 仅已有报告，false 仅无报告"},
                "author": {"type": "string", "description": "可选：作者或书名关键词过滤"},
                "min_kb": {"type": "number", "default": 0},
                "max_kb": {"type": "number", "default": 0},
                "limit": {"type": "integer", "default": 30},
            },
        },
    },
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
        "name": "review_release_lock",
        "description": "主动释放本书的 校审认领.md 锁（可选是否同时清空已读进度账本）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "clear_progress": {"type": "boolean", "default": False},
                "worker": _WORKER_PARAM,
            },
            "required": ["project"],
        },
    },
    {
        "name": "review_begin",
        "description": "单书校审简报包：一键返回 precheck_review.py 预检结果、进程内全章结构校验、引号统计、前置自动体检 auto_audit（缺章号标题/单引号对话章/相邻重复中文块/OCR异字）、段落不对称块、通读进度、项目说明、术语表与旧审核报告。",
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
        "description": "按块号分页读取单章双语块对（自动记录已读块到通读账本），控制在 46KB 安全载荷内。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "file": {"type": "string", "description": "章节文件名（如 chapter-1.md 或 chapter-1.zh-CN.md）"},
                "start_block": {"type": "integer", "default": 1},
                "max_blocks": {"type": "integer", "default": 0},
                "worker": _WORKER_PARAM,
            },
            "required": ["project", "file"],
        },
    },
    {
        "name": "review_get_next_batch",
        "description": "按阅读序跨章打包读取下一批未读双语块（默认 90KB、紧凑文本 format=compact，上限 240KB；可选 format=json），自动记录通读覆盖进度，支持断点续读。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "target_kb": {"type": "number", "default": 90},
                "start_file": {"type": "string", "default": ""},
                "start_block": {"type": "integer", "default": 1},
                "unread_only": {"type": "boolean", "default": True},
                "format": {"type": "string", "enum": ["compact", "json"], "default": "compact"},
                "worker": _WORKER_PARAM,
            },
            "required": ["project"],
        },
    },
    {
        "name": "review_get_progress",
        "description": "查询本书当前通读覆盖进度、未读章节、段落不对称统计、引号统计与锁状态。",
        "inputSchema": {
            "type": "object",
            "properties": {"project": {"type": "string"}},
            "required": ["project"],
        },
    },
    {
        "name": "review_search_book",
        "description": "全书跨章检索（支持单词 query 或多词数组 queries 单趟扫描，字面量或正则），返回精确文件+块号+上下文片段。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "query": {"type": "string", "description": "单条检索词（与 queries 二选一）"},
                "queries": {"type": "array", "items": {"type": "string"}, "description": "多条检索词数组，单趟遍历全书"},
                "is_regex": {"type": "boolean", "default": False},
                "scope": {"type": "string", "enum": ["chinese", "original", "both", "heading"], "default": "chinese"},
                "max_hits": {"type": "integer", "default": 50},
                "worker": _WORKER_PARAM,
            },
            "required": ["project"],
        },
    },
    {
        "name": "review_patch_blocks",
        "description": "块级精准修订译文：支持单章 (file, patches) 或多章一次提交 file_patches={fname: {block_i: {chinese?, title_zh?}}}，仅修改 ===Chinese=== 正文或标题中文部分（严禁改动英文原文），落盘后进程内校验，违规自动回滚。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "file": {"type": "string", "description": "单章模式目标文件（与 file_patches 二选一）"},
                "patches": {"type": "object", "description": "单章模式块补丁字典"},
                "file_patches": {"type": "object", "description": "多章模式字典 {fname: {block_i: {chinese?, title_zh?}}}"},
                "worker": _WORKER_PARAM,
            },
            "required": ["project"],
        },
    },
    {
        "name": "review_replace_in_book",
        "description": "全书安全批量替换（仅作用于 ===Chinese=== 与中文标题）。支持单对 (old_text, new_text) 或多规则数组 rules=[{old, new, is_regex?, files?}]，默认 dry_run=true。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "old_text": {"type": "string"},
                "new_text": {"type": "string"},
                "rules": {"type": "array", "items": {"type": "object"}},
                "files": {"type": "array", "items": {"type": "string"}},
                "is_regex": {"type": "boolean", "default": False},
                "dry_run": {"type": "boolean", "default": True},
                "worker": _WORKER_PARAM,
            },
            "required": ["project"],
        },
    },
    {
        "name": "review_unify_quotes",
        "description": "全书或指定章节一键统一中文引号体例（corner=「」/『』 或 curly=“”/‘’），严格不碰英文原文，落盘校验失败自动回滚。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "style": {"type": "string", "enum": ["corner", "curly"], "default": "corner"},
                "files": {"type": "array", "items": {"type": "string"}},
                "dry_run": {"type": "boolean", "default": True},
                "worker": _WORKER_PARAM,
            },
            "required": ["project"],
        },
    },
    {
        "name": "review_move_across_blocks",
        "description": "在相邻块的 ===Chinese=== 正文之间安全搬运错位句段，严禁触碰英文原文，落盘自动校验回滚。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "file": {"type": "string"},
                "from_block": {"type": "integer"},
                "to_block": {"type": "integer"},
                "text": {"type": "string"},
                "position": {"type": "string", "enum": ["prepend", "append"], "default": "prepend"},
                "worker": _WORKER_PARAM,
            },
            "required": ["project", "file", "from_block", "to_block", "text"],
        },
    },
    {
        "name": "review_align_paragraphs",
        "description": "检测全书或单章段落不对称块（mode=check，默认附首尾句及邻块边界上下文），或对 CN>EN 多余换行块执行无损 DP 对齐合并（mode=merge_extra）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "file": {"type": "string", "default": ""},
                "mode": {"type": "string", "enum": ["check", "merge_extra"], "default": "check"},
                "dry_run": {"type": "boolean", "default": True},
                "include_context": {"type": "boolean", "default": True},
                "worker": _WORKER_PARAM,
            },
            "required": ["project"],
        },
    },
    {
        "name": "review_update_docs",
        "description": "更新 审核报告.md 和/或 术语表.md（支持整篇覆盖或 glossary_entries 条目级增量增改）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "report_content": {"type": "string"},
                "glossary_content": {"type": "string"},
                "glossary_entries": {"type": "array", "items": {"type": "object"}},
                "worker": _WORKER_PARAM,
            },
            "required": ["project"],
        },
    },
    {
        "name": "review_finish_book",
        "description": "单书校审结案闭环：强制校验 100% 通读覆盖 → 核验审核报告 → 强制校验段落对称 → 全章进程内结构复核 → 重打双语 EPUB（自动补 Homebrew PATH）→ 勾选 校审待办.md → 释锁清账本 → 刷新 Plan.md。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "grade": {"type": "string"},
                "summary_note": {"type": "string"},
                "rebuild_epub": {"type": "boolean", "default": True},
                "refresh_board": {"type": "boolean", "default": True},
                "allow_para_diff": {"type": "boolean", "default": False},
                "allow_unread": {"type": "boolean", "default": False},
                "worker": _WORKER_PARAM,
            },
            "required": ["project"],
        },
    },
]

_DISPATCH = {
    "review_list_queue": lambda a: tool_review_list_queue(
        a.get("status", "pending"), a.get("has_report"), a.get("author", ""),
        float(a.get("min_kb", 0) or 0), float(a.get("max_kb", 0) or 0), int(a.get("limit", 30) or 30)
    ),
    "review_claim_book": lambda a: tool_review_claim_book(a.get("project", ""), a.get("worker", "")),
    "review_release_lock": lambda a: tool_review_release_lock(
        a.get("project", ""), bool(a.get("clear_progress", False)), a.get("worker", "")
    ),
    "review_begin": lambda a: tool_review_begin(a.get("project", ""), a.get("worker", "")),
    "review_get_blocks": lambda a: tool_review_get_blocks(
        a.get("project", ""), a.get("file", ""), int(a.get("start_block", 1)), int(a.get("max_blocks", 0)), a.get("worker", "")
    ),
    "review_get_next_batch": lambda a: tool_review_get_next_batch(
        a.get("project", ""), float(a.get("target_kb", 90) or 90), a.get("start_file", ""),
        int(a.get("start_block", 1) or 1), bool(a.get("unread_only", True)),
        a.get("format", "compact"), a.get("worker", "")
    ),
    "review_get_progress": lambda a: tool_review_get_progress(a.get("project", "")),
    "review_search_book": lambda a: tool_review_search_book(
        a.get("project", ""), a.get("query", ""), a.get("queries"), bool(a.get("is_regex", False)),
        a.get("scope", "chinese"), int(a.get("max_hits", 50)), a.get("worker", "")
    ),
    "review_patch_blocks": lambda a: tool_review_patch_blocks(
        a.get("project", ""), a.get("file", ""), a.get("patches"), a.get("file_patches"), a.get("worker", "")
    ),
    "review_replace_in_book": lambda a: tool_review_replace_in_book(
        a.get("project", ""), a.get("old_text", ""), a.get("new_text"), a.get("rules"),
        a.get("files"), bool(a.get("is_regex", False)), bool(a.get("dry_run", True)), a.get("worker", "")
    ),
    "review_unify_quotes": lambda a: tool_review_unify_quotes(
        a.get("project", ""), a.get("style", "corner"), a.get("files"),
        bool(a.get("dry_run", True)), a.get("worker", "")
    ),
    "review_move_across_blocks": lambda a: tool_review_move_across_blocks(
        a.get("project", ""), a.get("file", ""), int(a.get("from_block", 0)), int(a.get("to_block", 0)),
        a.get("text", ""), a.get("position", "prepend"), a.get("worker", "")
    ),
    "review_align_paragraphs": lambda a: tool_review_align_paragraphs(
        a.get("project", ""), a.get("file", ""), a.get("mode", "check"),
        bool(a.get("dry_run", True)), bool(a.get("include_context", True)), a.get("worker", "")
    ),
    "review_update_docs": lambda a: tool_review_update_docs(
        a.get("project", ""), a.get("report_content", ""), a.get("glossary_content", ""),
        a.get("glossary_entries"), a.get("worker", "")
    ),
    "review_finish_book": lambda a: tool_review_finish_book(
        a.get("project", ""), a.get("grade", ""), a.get("summary_note", ""),
        bool(a.get("rebuild_epub", True)), bool(a.get("refresh_board", True)),
        bool(a.get("allow_para_diff", False)), bool(a.get("allow_unread", False)), a.get("worker", "")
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
                    "serverInfo": {"name": "review-mcp", "version": "2.1.0"},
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
