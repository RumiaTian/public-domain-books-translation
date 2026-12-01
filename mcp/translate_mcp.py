#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
translate_mcp.py — 阶段二翻译执行 MCP 服务器（方案 C：省 token 层 + 续接层）

零第三方依赖：stdio 上按行交换 JSON-RPC 2.0（MCP 协议核心子集）。
设计文档见 MCP方案对比.md。

工具:
  batch_begin(batch_id, dry_run, worker)      幂等续跑入口 + doing 残留回收
  claim_task(project, worker)                 章节认领（互斥）+ 书级锁心跳
  claim_and_load(project, worker)             claim + context_pack + get_blocks 一次返回（每章两次请求）
  context_pack(project, file, worker)         术语命中 + 前文定名 + 领域摘要 + 黄金样本 + 前章末尾
  get_blocks(project, file, worker)           原文分块（只带待译块正文）
  submit_translation(project, file, blocks, worker)  服务端拼装双语 + 卡点校验 + 状态回填

地面真相 = 文件（不引入独立状态文件）:
  - 项目 translation_queue.csv 的 todo/doing/done
  - 翻译项目/<书>/认领.md 书级锁（mtime 超 48h 过期，语义同 scan_candidates.py）
  - 译文/<stem>.zh-CN.md 是否落盘、check_bilingual.py 是否通过
  - 译文里的「中文（English）」首现标注 = 前文定名（context_pack 调用时现算，进程内缓存）
分区算法与 scan_candidates.py 完全一致: sorted(项目目录) 下标 % TOTAL_BATCHES + 1（冻结）。
服务器不内嵌任何 LLM 调用。

worker 标签: 调度会话给每个槽位分配的短标签（worker 参数，如 A/B）。同一会话的全部子代理共用同一个
MCP 进程，_SELF_ID 分不出并行 worker，所以「一书一主」互斥、上下文预算、调用风暴熔断都按标签计。
不带标签的调用保持 v1 行为（无预算、无同进程互斥）。
"""
import csv
import difflib
import json
import math
import os
import re
import subprocess
import sys
import time
import uuid
from collections import Counter
from contextlib import contextmanager

try:
    import msvcrt

    def _lock_handle(f):
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)

    def _unlock_handle(f):
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
except ImportError:  # 非 Windows 平台退化为无锁
    def _lock_handle(f):
        pass

    def _unlock_handle(f):
        pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJ_DIR = os.path.join(ROOT, "翻译项目")
CHECKER = os.path.join(ROOT, "scripts", "check_bilingual.py")
LOCK_DIR = os.path.join(os.path.expanduser("~"), ".translate_mcp_locks")  # 跨进程队列锁集中存放，不污染仓库
_MCP_DIR = os.path.dirname(os.path.abspath(__file__))
BLOCKLIST_FILE = os.path.join(_MCP_DIR, "拦截清单.txt")   # 1301 内容拦截回避书目（一行一书名，# 注释）
PARTITION_FILE = os.path.join(_MCP_DIR, "分区覆盖.csv")   # 显式批次分配（项目名,批次；未列出仍走 sorted下标%3+1）
ACTIVITY_LOG = os.path.join(_MCP_DIR, "活动日志.txt")     # 工具活动足迹：worker 暴毙时供调度会话定位卡住的书

TOTAL_BATCHES = 3        # 红线：与 scan_candidates.py 默认一致，冻结
LOCK_TIMEOUT_H = 48.0    # 认领.md 锁超时（小时）
ACTIVE_GRACE_H = 4.0     # MCP 锁活跃宽限：锁龄小于此值视为"该书有主"（活 worker 每次 claim/submit 都会刷锁）；同批次窗口间隔≥8h，取 4h 不阻塞任何接管路径
MAX_BLOCK_CHARS = 2400   # get_blocks 单块目标上限（贴近既有译文「几百字数段一块」粒度）
PACK_STYLE_LINES = 45    # context_pack：领域配置摘要行数
PACK_ENGINE_LINES = 35   # context_pack：通用引擎摘要行数
PACK_GOLDEN_LINES = 35   # context_pack：黄金样本节选行数
PACK_PREV_TAIL = 700     # context_pack：前章译文末尾字符数
GLOSSARY_MAX = 150       # context_pack：术语表命中上限
LEARNED_MAX = 80         # context_pack：前文定名命中上限
CANDIDATE_MAX = 30       # context_pack：候选待定名上限
BACKFILL_CHECK_LIMIT = 30  # batch_begin 单次跑校验器的 doing 回填上限

# 单 worker 上下文预算（估算 token）。实测（2026-12-01 三个窗口）：worker 上下文 ≈ 底座 + 各次工具结果 + 该 worker 的全部模型输出
# （推理 + 译文，平均每次请求约 7.5K token，全部留在上下文里），单请求输入均值高达 94K。按「底座 + 结果字节/4 + 调用次数×ROUND」估算，
# 达到上限即要求收尾轮换；调度会话每次重派约 3–4 个请求，所以上限不宜太低（约 4 个小章一轮换）。
CTX_BASE_TOKENS = 5000
ROUND_TOKENS = 7500               # 每次工具调用对应的模型请求在上下文里留下的输出（推理 + 译文）估算
WORKER_BUDGET_TOKENS = 110000     # 估算上下文达到（上限 - LOOKAHEAD）即停止：再装一章已经不划算
BUDGET_LOOKAHEAD_TOKENS = 20000   # 收尾判定时预留的下一步开销（一次认领载入）
WORKER_IDLE_RESET_S = 600         # worker 标签闲置超过此秒数即视为新一次派生（跨窗口），预算清零
# 客户端对单个工具结果有 50,000 字节硬上限，超出部分被静默截断（实测标记：resultBudget maxModelBytes=50000）。
# 合并载入的大章节原文动辄十几万字节，必须主动按字节分页，否则模型看不到后面的块、也看不到 hint/budget 字段。
RESULT_BUDGET_BYTES = 50000
RESULT_SAFE_BYTES = 46000         # 本服务自发结果的目标上限（留出截断标记与 JSON 转义余量）
INVALID_WINDOW_S = 60             # 调用风暴熔断窗口
INVALID_WINDOW_N = 10             # 窗口内无效调用达此数即拒绝执行并要求收尾
# 失控响应：模型在一条响应里连发成千上万个相同工具调用（实测 3 次，每次输出 128K token 直至 finish=length）。
# 合法 worker 两次工具调用之间至少隔着一次模型生成（≥10 秒），20 秒内不可能有 4 次相同调用，也不可能 60 秒内 30 次调用。
BURST_SAME_S = 20
BURST_SAME_N = 4
RATE_WINDOW_S = 60
RATE_N = 30
DUP_WINDOW_S = 60                 # 相同的只读调用、期间无任何写入：视为重复，不再重复返回大载荷
LEARNED_MIN_BLOCKS = 5        # 前文定名：英文名至少在这么多已译块里出现过才采信
LEARNED_MIN_RATE = 0.5        # 前文定名：译法至少在这一比例的块里沿用才采信

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_SELF_ID = uuid.uuid4().hex[:8]  # 每个 MCP 服务进程唯一：锁持有者身份，自己可重入自己的锁
_LOCK_RE = re.compile(r"^translate-mcp(?:\s+([0-9a-f]{8}))?(?:\s+(.*?))?\s*$")


class ToolError(Exception):
    def __init__(self, msg, redirect=False):
        super().__init__(msg)
        self.redirect = redirect  # 「换一本书」类拒绝：不是调用方出错，不计入风暴熔断


# ---------- 基础 IO ----------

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


@contextmanager
def _queue_lock(project):
    """项目队列的跨进程读-改-写锁"""
    os.makedirs(LOCK_DIR, exist_ok=True)
    lp = os.path.join(LOCK_DIR, _safe_component(project) + ".lock")
    with open(lp, "a+b") as lf:
        _lock_handle(lf)
        try:
            yield
        finally:
            _unlock_handle(lf)


def _read_queue(project):
    q = os.path.join(_proj_path(project), "translation_queue.csv")
    if not os.path.isfile(q):
        raise ToolError(f"缺少队列文件: {project}/translation_queue.csv")
    with open(q, "r", encoding="utf-8", errors="ignore", newline="") as f:
        reader = csv.reader(f)
        rows = list(reader)
    if not rows:
        raise ToolError(f"队列为空: {project}")
    return q, rows


def _write_queue(q, rows):
    tmp = q + ".mcp.tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        csv.writer(f, lineterminator="\n").writerows(rows)
    os.replace(tmp, q)


def _row_status(row):
    # 列顺序 file,size_kb,status
    return row[2].strip() if len(row) >= 3 else ""


def _set_row_status(rows, fname, status):
    for row in rows:
        if row and row[0].strip() == fname:
            row[2] = status
            return True
    return False


def _zh_path(project, fname):
    stem = fname[:-3] if fname.endswith(".md") else fname
    return os.path.join(PROJ_DIR, project, "译文", f"{stem}.zh-CN.md")


def _src_path(project, fname):
    return os.path.join(PROJ_DIR, project, "原文", fname)


def _read_text(path, limit=None):
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        return f.read() if limit is None else f.read(limit)


# ---------- 认领锁 ----------

def _lock_path(project):
    return os.path.join(PROJ_DIR, project, "认领.md")


def _holder_parts(holder):
    """认领.md 首行 → (is_mcp, is_self, label)。行形如「translate-mcp [<hex8>] [<worker 标签>] | 时间」（旧格式无 id/标签）"""
    m = _LOCK_RE.match(holder.split("|")[0].strip())
    if not m:
        return False, False, ""
    return True, m.group(1) == _SELF_ID, (m.group(2) or "").strip()


def _lock_info(project):
    """返回 (exists, holder, age_h, expired)"""
    lp = _lock_path(project)
    if not os.path.isfile(lp):
        return False, "", 0.0, False
    age_h = (time.time() - os.path.getmtime(lp)) / 3600.0
    holder = _read_text(lp, 120).splitlines()[0].strip() if os.path.getsize(lp) else ""
    return True, holder, age_h, age_h >= LOCK_TIMEOUT_H


def _touch_lock(project, worker=None):
    w = _norm_worker(worker)
    holder = "translate-mcp " + _SELF_ID + ((" " + w) if w else "")
    lp = _lock_path(project)
    with open(lp, "w", encoding="utf-8", newline="") as f:
        f.write(f"{holder} | {time.strftime('%Y-%m-%d %H:%M:%S')}\n")


def _run_checker(path):
    """跑 check_bilingual.py，返回 (struct_ok, report_text)"""
    try:
        r = subprocess.run(
            [sys.executable, CHECKER, path],
            capture_output=True, encoding="utf-8", errors="replace", timeout=120,
            cwd=ROOT,
        )
        out = (r.stdout or "") + (r.stderr or "")
    except Exception as e:  # 校验器跑不起来按未通过处理
        return False, f"校验器执行失败: {e}"
    struct_ok = ("标记成对: 满足" in out) and ("标题合并格式: 满足" in out)
    return struct_ok, out


# ---------- worker 运行态（进程内，按标签） ----------

_WORKERS = {}  # 标签 → {book, ctx, pass, invalid[], ok[], same[], same_key, read_key, read_ver, read_at, stopped, storm, last}
_VER = 0        # 全局状态版本：每次认领/提交/回收 +1，用于判断「相同的只读调用期间有没有写入」


def _bump():
    global _VER
    _VER += 1


def _norm_worker(worker):
    return re.sub(r"[^0-9A-Za-z_.\-\u4e00-\u9fff]", "", str(worker or ""))[:24]


def _worker(worker, reset=False):
    """取调用方（worker 标签）的运行态并刷新活跃时间。
    reset="auto"（batch_begin 入口）：上次已触发收尾、或闲置超过 WORKER_IDLE_RESET_S，即视为该标签的新一次派生，计数清零；
    同一 worker 中途换书再调 batch_begin 不清零（预算必须跨书累计）。"""
    key = _norm_worker(worker) or "_"
    now = time.time()
    st = _WORKERS.get(key)
    fresh = (st is None or reset is True
             or (reset == "auto" and ((st.get("stopped") or st.get("storm") or now - st["last"] > WORKER_IDLE_RESET_S))))
    if fresh:
        st = {"book": None, "ctx": CTX_BASE_TOKENS, "pass": 0, "invalid": [], "ok": [], "same": [], "same_key": None,
              "read_key": None, "read_ver": -1, "read_at": 0.0, "stopped": False, "storm": False, "last": now}
        _WORKERS[key] = st
    st["last"] = now
    return st


def _storming(st):
    cut = time.time() - INVALID_WINDOW_S
    st["invalid"] = [t for t in st["invalid"] if t > cut]
    return bool(st.get("storm")) or len(st["invalid"]) >= INVALID_WINDOW_N


_STORM_MSG = (f"⚠ 工具调用风暴：该调用方最近 {INVALID_WINDOW_S} 秒内已有 ≥{INVALID_WINDOW_N} 次无效调用或失控的重复调用，本次调用未执行。"
              "立即停止调用任何工具，直接返回一行总结：完成/断点/跳过各几章、当前书与章、停止原因写「工具循环故障需重派」。")
_STORM_SHORT = "⚠ 已熔断（工具调用风暴）：停止调用任何工具，立即返回一行总结，停止原因写「工具循环故障需重派」。"
_DUP_MSG = "⚠ 重复调用：与上一次同名同参数的调用完全相同，且期间没有任何写入，结果不会变化，不再重复返回。请直接提交译文，不要重复取块。"
_READ_ONLY = ("get_blocks", "context_pack")


def _call_key(name, args):
    return name + " " + json.dumps({k: v for k, v in args.items() if k != "worker"}, ensure_ascii=False, sort_keys=True)


def _pre_check(st, name, args, now):
    """工具执行前的连发判定。返回 ("storm" | "dup" | None)。
    只统计执行成功（或已被短路）的调用：连续的报错由无效调用计数负责，换书重定向不算风暴。"""
    key = _call_key(name, args)
    if st["same_key"] != key:
        st["same_key"], st["same"] = key, []
    st["same"] = [t for t in st["same"] if t > now - BURST_SAME_S]
    dup = (name in _READ_ONLY and st["read_key"] == key and st["read_ver"] == _VER and now - st["read_at"] < DUP_WINDOW_S)
    if len(st["same"]) + 1 >= BURST_SAME_N:  # 含本次在内
        return "storm"
    st["ok"] = [t for t in st["ok"] if t > now - RATE_WINDOW_S]
    if len(st["ok"]) + 1 >= RATE_N:
        return "storm"
    return "dup" if dup else None


def _note_ok(st, name, args, now, ver):
    st["same"].append(now)
    st["ok"].append(now)
    if name in _READ_ONLY:
        st["read_key"], st["read_ver"], st["read_at"] = _call_key(name, args), ver, now


def _budget_stop(st, note=""):
    """上下文预算用尽 → 返回收尾指令（worker 以既有的『容量收尾需重派』原因返回，调度会话沿用原重派路径）"""
    if st["ctx"] + BUDGET_LOOKAHEAD_TOKENS < WORKER_BUDGET_TOKENS:
        return None
    st["stopped"] = True
    return (f"【配额收尾】本 worker 的上下文预算已用尽（估算上下文 {st['ctx'] / 1000:.0f}K token，"
            f"再装下一章将超过上限 {WORKER_BUDGET_TOKENS / 1000:.0f}K，已完成 {st['pass']} 章{note}）。"
            f"不要再认领、不要换书、不要再调用任何工具。立即返回一行总结，"
            f"停止原因写「容量收尾需重派」，当前书写「{st['book'] or '（无）'}」。")


def _release_own_lock(project, worker):
    """预算收尾时释放本书认领锁：该 worker 不再回来，接班 worker 不必等调度会话删锁"""
    if not project:
        return
    lock_exists, holder, _age, _expired = _lock_info(project)
    is_mcp, is_self, label = _holder_parts(holder) if lock_exists else (False, False, "")
    if lock_exists and is_self and label == worker:
        try:
            os.remove(_lock_path(project))
        except OSError:
            pass


def _budget_info(st):
    return {"ctx_est": st["ctx"], "limit": WORKER_BUDGET_TOKENS, "done": st["pass"]}


# ---------- 分块（get_blocks 与 submit 共用，必须确定性一致） ----------

_SENT_RE = re.compile(r"[^.!?。！？…]*[.!?。！？…]+[”’)」』]*", re.S)


def _shatter(text):
    """超长段落（无空行分隔的整段）按句子边界切成 ≤MAX_BLOCK_CHARS 的片段。
    单句仍超限时按字符硬切，保证块上限永远成立（ii-2 类源文实测需要）。"""
    if len(text) <= MAX_BLOCK_CHARS:
        return [text]
    sents, last = [], 0
    for m in _SENT_RE.finditer(text):
        sents.append(text[last:m.end()])
        last = m.end()
    if last < len(text):
        sents.append(text[last:])
    pieces, cur = [], ""
    for s in sents:
        if len(s) > MAX_BLOCK_CHARS:
            if cur:
                pieces.append(cur)
                cur = ""
            for j in range(0, len(s), MAX_BLOCK_CHARS):
                pieces.append(s[j:j + MAX_BLOCK_CHARS])
            continue
        if cur and len(cur) + len(s) > MAX_BLOCK_CHARS:
            pieces.append(cur)
            cur = s
        else:
            cur += s
    if cur:
        pieces.append(cur)
    return pieces


def _split_blocks(src_text):
    """按标题切节、按空行打包成 ≤MAX_BLOCK_CHARS 的块；超长段落句子级兜底。
    返回 [{i, heading(原始行或None), text(正文)}]"""
    lines = src_text.split("\n")
    blocks = []
    cur_paras = []          # 当前块内的段落
    cur_len = 0
    cur_heading = None      # 当前块所属标题行（原始行，含 #）

    def close():
        nonlocal cur_paras, cur_len, cur_heading
        body = "\n\n".join(cur_paras).strip()
        if cur_heading or body:
            blocks.append({"heading": cur_heading, "text": body})
        cur_paras, cur_len, cur_heading = [], 0, None

    para = []

    def flush_para():
        nonlocal para, cur_len
        text = "\n".join(para).strip()
        para = []
        if not text:
            return
        for piece in _shatter(text):
            add_len = len(piece) + 2
            if cur_paras and cur_len + add_len > MAX_BLOCK_CHARS:
                close()
            cur_paras.append(piece)
            cur_len += add_len

    for line in lines:
        m = _HEADING_RE.match(line)
        if m:
            flush_para()
            if cur_paras or cur_heading:
                close()
            cur_heading = line.rstrip()
            continue
        if not line.strip():
            flush_para()
            continue
        para.append(line.rstrip())
    flush_para()
    close()
    for i, b in enumerate(blocks, 1):
        b["i"] = i
    return blocks


_PAIR_ORIG_RE = re.compile(r"^={3,}\s*original\s*={0,}\s*$", re.IGNORECASE)
_PAIR_ZH_RE = re.compile(r"^={3,}\s*chinese\s*={0,}\s*$", re.IGNORECASE)
_MERGED_TITLE_RE = re.compile(r"\s/\s")


def _parse_existing_pairs(path):
    """解析已落盘双语文件 → (pairs, titles)。
    pairs: [(original, chinese)]（仅完整成对块，chinese 不含标题行）；
    titles: 与含标题的块按出现顺序一一对应的中文标题（缺标题为空串）。
    标题行一律结束当前块：合并式「# En / Zh」（也认旧版粘在上一个中文块末尾的），或紧挨着下一个
    ===Original=== 的裸「# En」（缺中文标题的中间态）。紧邻的完全相同标题行只计一次（旧版重写产生的重复）。
    译文正文里偶尔以 # 起首的行既无「 / 」、后面也不紧跟标记，不会被当成标题。"""
    if not os.path.isfile(path):
        return [], []
    lines = _read_text(path).split("\n")
    markers, cur_type, buf = [], None, []
    titles, prev_line = [], None

    def flush():
        nonlocal buf, cur_type
        if cur_type is not None and buf:
            markers.append((cur_type, "\n".join(buf).strip()))
        buf, cur_type = [], None

    for i, line in enumerate(lines):
        if _PAIR_ORIG_RE.match(line):
            flush()
            cur_type = "original"
            continue
        if _PAIR_ZH_RE.match(line):
            flush()
            cur_type = "chinese"
            continue
        if cur_type != "original" and _HEADING_RE.match(line):
            nxt = next((l for l in lines[i + 1:] if l.strip()), "")
            if _MERGED_TITLE_RE.search(line) or _PAIR_ORIG_RE.match(nxt):
                flush()
                if line != prev_line:
                    titles.append(line.rsplit("/", 1)[1].strip() if "/" in line else "")
                    prev_line = line
                continue
        if line.strip():
            prev_line = line
        if cur_type:
            buf.append(line)
    flush()
    pairs = []
    i = 0
    while i < len(markers) - 1:
        if markers[i][0] == "original" and markers[i + 1][0] == "chinese":
            pairs.append((markers[i][1], markers[i + 1][1]))
            i += 2
        else:
            i += 1
    return pairs, titles


def _valid_prefix(src_blocks, pairs):
    """既有译文与当前原文按序比对，返回可复用的完整块数（原文不一致即截断）。"""
    valid = 0
    for b in src_blocks:
        if valid < len(pairs) and pairs[valid][0] == b["text"] and pairs[valid][1]:
            valid += 1
        else:
            break
    return valid


def _missing_titles(blocks, titles):
    """已落盘块（blocks 传已覆盖前缀）中缺中文标题的块号；titles 与其中含标题的块按序对齐。"""
    out, ti = [], 0
    for b in blocks:
        if b["heading"]:
            if not (ti < len(titles) and titles[ti].strip()):
                out.append(b["i"])
            ti += 1
    return out


# ---------- 术语：术语表解析 + 前文定名 ----------

_GLOS_SRC = ("原文", "源词", "源文", "英文", "english", "术语", "source")
_GLOS_TGT = ("译法", "译名", "定名", "中文", "译文", "括注")
_GLOS_CNT = ("出现次数", "次数", "频次", "频数", "出现数", "count")
_GLOS_SKIP = ("弃用", "占位", "待定", "暂定")  # 译法含这些词 = 未定名
_SEP_CELL = re.compile(r"^:?-{2,}:?$")


def _gloss_columns(cells):
    """表头 → (源词列, 译法列, 次数列)；识别不了的表头退回旧版位置法（第 0/1 列）"""
    h = [c.strip().strip("`*").lower() for c in cells]
    src = next((i for i, c in enumerate(h) if c in _GLOS_SRC), 0)
    cnt = next((i for i, c in enumerate(h) if c in _GLOS_CNT), None)
    tgt = next((i for i, c in enumerate(h) if i != src and i != cnt and any(k in c for k in _GLOS_TGT)),
               None if (len(h) > 1 and cnt == 1) else 1)
    return src, tgt, cnt


def _parse_glossary(path):
    """解析术语表 markdown → (defs, cands)。
    defs: {源词: 译法}——仅「原文|译法」类定名表（同词多处定义以最后一处为准）；
    cands: {源词: 出现次数}——候选专有名词表里尚未定名的高频专名。
    按表头识别列（列序有「译名|原文」「原文|出现次数|定名」等多种），不再把次数列当译法。"""
    if not os.path.isfile(path):
        return {}, {}
    lines = _read_text(path).splitlines()
    defs, cands, cols = {}, {}, None
    i = 0
    while i < len(lines):
        ln = lines[i].strip()
        if not ln.startswith("|"):
            i += 1
            continue
        cells = [c.strip() for c in ln.strip("|").split("|")]
        nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
        sep = [c.strip() for c in nxt.strip("|").split("|")] if nxt.startswith("|") else []
        if sep and all(_SEP_CELL.match(c) for c in sep if c):  # 表头行 = 紧跟分隔行
            cols = _gloss_columns(cells)
            i += 2
            continue
        i += 1
        if cols is None:
            cols = _gloss_columns(cells)
        if not cells or all(_SEP_CELL.match(c) for c in cells if c) or len(cells) < 2:
            continue
        s, t, c = cols
        src = re.sub(r"[`*]", "", cells[s]).strip(" -—\u3000") if s < len(cells) else ""
        if not src or len(src) < 2 or set(src) <= set("-— "):
            continue
        tgt = re.sub(r"[`*]", "", cells[t]).strip(" -—\u3000") if (t is not None and t < len(cells)) else ""
        num = cells[c] if (c is not None and c < len(cells)) else ""
        if re.fullmatch(r"[\d,\s]+", tgt):  # 旧版把次数列当译法的兜底
            num, tgt = tgt, ""
        if tgt and not any(k in tgt for k in _GLOS_SKIP):
            defs[src] = tgt
        else:
            src = re.sub(r"['’]s$", "", src)
            m = re.search(r"\d+", num or "")
            cands[src] = cands.get(src, 0) + (int(m.group()) if m else 0)
    return defs, cands


def _term_in(text, term):
    if re.fullmatch(r"[A-Za-z0-9 .'\-]+", term):
        return re.search(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])", text) is not None
    return term in text


def _gloss_alts(target):
    """术语表译法里的备选写法（「A / B」「A；B」）"""
    return [a.strip() for a in re.split(r"\s*[/／;；]\s*", target) if a.strip()]


def _term_regex(terms):
    """多个源词的一次匹配正则（长词优先，词边界）"""
    alt = "|".join(re.escape(t) for t in sorted(terms, key=len, reverse=True))
    return re.compile(r"(?<![A-Za-z0-9])(?:" + alt + r")(?![A-Za-z0-9])")


_ANNOT_RE = re.compile(r"([\u4e00-\u9fff·]{1,24})[（(\[［【〔]\s*([A-Z][A-Za-z'’.\-]*(?:(?:\s+(?:of|the|de|van|von|le|la|and|&|[A-Z][A-Za-z'’.\-]*)){0,5}))(?:['’]s)?\s*[）)\]］】〕]")
_EN_TITLES = {"lord", "lady", "sir", "miss", "mrs", "mr", "ms", "dr", "prof", "professor", "general", "captain", "colonel",
              "major", "lieutenant", "rev", "reverend", "father", "brother", "aunt", "uncle", "grandma", "grandpa",
              "grandmother", "grandfather", "master", "madame", "madam", "monsieur", "mademoiselle", "mme", "mlle",
              "signor", "signora", "herr", "frau", "dame", "count", "countess", "earl", "duke", "duchess", "baron",
              "baroness", "viscount", "marquis", "king", "queen", "prince", "princess", "bishop", "archbishop",
              "governor", "judge", "officer", "nurse", "doctor", "saint", "st", "president", "senator", "squire",
              "canon", "vicar", "curate", "deacon", "priest", "sergeant", "corporal", "admiral", "commander",
              "emperor", "empress", "pope", "cardinal", "mayor", "sheriff", "constable", "inspector", "matron",
              "czar", "tsar", "khan", "sultan", "chief"}
_EN_PARTICLES = {"of", "the", "de", "van", "von", "der", "den", "del", "della", "di", "da", "le", "la", "du",
                 "des", "and", "&", "for", "from", "in", "at", "on"}
_ZH_TITLES = sorted(set(["会吏长", "大法官", "老太太", "老太爷", "大夫人", "大将军", "副官", "医生", "博士", "教授", "将军",
                         "上校", "中校", "少校", "上尉", "中尉", "少尉", "勋爵", "爵士", "夫人", "太太", "小姐", "先生", "女士",
                         "老爷", "少爷", "公爵", "伯爵", "子爵", "男爵", "国王", "女王", "王子", "公主", "主教", "神父", "牧师",
                         "师傅", "外婆", "奶奶", "外公", "爷爷", "姑妈", "姨妈", "叔叔", "伯伯", "舅舅", "姑姑", "婶婶",
                         "阁下", "大人", "老板", "队长", "警官", "法官", "州长", "护士", "修女", "嬷嬷", "大叔", "大婶",
                         "皇后", "皇帝", "教皇", "酋长", "县长", "市长", "院长", "校长", "老师", "姑娘", "船长", "上将",
                         "中将", "少将", "大师", "夫人"]), key=len, reverse=True)
# 候选译名不得以这些虚词/动词开头（标注左侧常粘着前文）；内部不得出现「的/了/是/在」
_LEAD_STOP = set("的了是在有和与或正如只有这那我你去来他她它把被给向从对同跟叫让使称见问为因由也都就还又才已过起着看打找想用请当曾没姓瞧记往到凭俘其随总接赴")
_INNER_STOP = set("的了是在")


def _name_core(en):
    """英文名里去掉头衔/介词后的实词 token 列表"""
    return [t for t in en.split() if t.lower().strip(".") not in _EN_TITLES and t.lower() not in _EN_PARTICLES]


def _strip_zh_title(zh):
    for t in _ZH_TITLES:
        if zh.endswith(t) and len(zh) - len(t) >= 1:
            return zh[:-len(t)]
    return zh


def _zh_bound(tok):
    return max(2, math.ceil(len(tok.strip(".'’-")) * 0.6))


def _name_ok(zh, core):
    if not zh or re.search(r"[^\u4e00-\u9fff·]", zh) or zh[0] in _LEAD_STOP or any(c in zh for c in _INNER_STOP):
        return False
    segs = [s for s in zh.split("·") if s]
    if not segs or any(not s for s in zh.split("·")):
        return False
    letters = sum(len(t.strip(".'’-")) for t in core)
    if len(zh.replace("·", "")) < (2 if letters >= 4 else 1):
        return False
    if len(segs) == len(core) >= 2:
        return all(len(s) <= _zh_bound(t) and (len(s) >= 2 or len(t.strip(".'’-")) < 4) for s, t in zip(segs, core))
    return len(zh.replace("·", "")) <= sum(_zh_bound(t) for t in core)


def _name_candidates(cap, en):
    """一条首现标注 → 若干候选译名：保留尾部头衔，逐个去掉开头 1~6 个字（左侧可能粘着前文），
    每个候选都须像一个人名（纯汉字/·、长度与英文名相称、不以虚词开头）。"""
    core = _name_core(en)
    if not core:
        return []
    body = cap
    first, sep, rest = body.partition("·")
    out = []
    for k in range(0, 7):
        if len(first) - k < 1:
            break
        c = first[k:] + sep + rest
        core_c = _strip_zh_title(c)  # 尾部称谓不计入长度约束
        if c in _ZH_TITLES or (core_c != c and not core_c):  # 只剩「夫人」「小姐」这类称谓本身：不是名字
            continue
        if _name_ok(core_c, core):
            out.append(c)
    return out


def _full_forms(zhs, suffix, maxlen):
    """在原文含某英文名的已译块（zhs = 这些块的中文）里，找出以 suffix 结尾的「完整译名」及出现块数，按出现数降序。
    完整 = 左边再加任意一个字，出现块数都不超过自身的一半（否则只是更长译名的片段，或两种写法的公共后缀）；
    不足主译名四分之一的（「抵达开罗」这类粘着前文的偶发扩展）和以虚词开头的一律丢弃。
    前文同一专名有两种写法时，这里会把两种都找出来。"""
    rx = re.compile(r"([\u4e00-\u9fff]{1,8})" + re.escape(suffix))
    cnt = Counter()
    for zh in zhs:
        found = {suffix} if suffix in zh else set()
        for m in rx.finditer(zh):
            p = m.group(1)
            for k in range(len(p)):
                x = p[k:] + suffix
                if len(_strip_zh_title(x)) <= maxlen:
                    found.add(x)
        cnt.update(found)
    forms = []
    for x, c in cnt.items():
        if any(len(y) == len(x) + 1 and y.endswith(x) and cnt[y] > 0.5 * c for y in cnt):
            continue  # 更长的写法占了自身一半以上：自身只是片段或公共后缀
        if x[0] in _LEAD_STOP or any(ch in x for ch in _INNER_STOP):
            continue
        forms.append((x, c))
    forms.sort(key=lambda f: (-f[1], -len(f[0])))
    return forms[:1] + [f for f in forms[1:] if f[1] > 0.25 * forms[0][1]] if forms else []


_LEARNED_CACHE = {}  # 项目目录 → (签名, data)


def _learned_names(pdir, defs):
    """前文定名：从本书已译章节的「中文（English）」首现标注沉淀 {英文名: info}，并统计术语表定名的实际沿用情况。
    info = {"zh": 采信译法或 None, "hit": 沿用块数, "total": 原文含该英文名的已译块数,
            "gloss": 术语表译法, "gloss_hit": 其中沿用术语表译法的块数, "alt": [(异译, 块数)]}
    采信规则：对每个候选译法数「原文含英文名、且中文含该候选」的块；在最高出现块数的 90% 以内取最长者，
    且总块数 ≥ LEARNED_MIN_BLOCKS、出现率 ≥ LEARNED_MIN_RATE（低频名字没有统计信号，交给本章首现重新标注）。
    结果按 译文/ 目录签名缓存（进程内）。"""
    zh_dir = os.path.join(pdir, "译文")
    files = sorted(f for f in os.listdir(zh_dir) if f.endswith(".zh-CN.md") and not f.endswith(".all.zh-CN.md")) \
        if os.path.isdir(zh_dir) else []
    sig = tuple((f, os.path.getmtime(os.path.join(zh_dir, f))) for f in files)
    cached = _LEARNED_CACHE.get(pdir)
    if cached and cached[0] == sig:
        return cached[1]
    blocks, caps = [], {}
    for f in files:
        pairs, _t = _parse_existing_pairs(os.path.join(zh_dir, f))
        for orig, zh in pairs:
            blocks.append((orig, zh))
            for m in _ANNOT_RE.finditer(zh):
                caps.setdefault(m.group(2), set()).add(m.group(1))
    cand_of = {}
    for en, cps in caps.items():
        cs = set()
        for cap in cps:
            cs.update(_name_candidates(cap, en))
        if cs:
            cand_of[en] = cs
    keys = set(cand_of) | set(defs)
    present = [()] * len(blocks)
    if keys:
        rx = _term_regex(keys)
        present = [set(rx.findall(orig)) for orig, _z in blocks]
    hit, total = Counter(), Counter()
    for pres, (_o, zh) in zip(present, blocks):
        for en in pres:
            total[en] += 1
            for c in cand_of.get(en, ()):
                if c in zh:
                    hit[(en, c)] += 1
            g = defs.get(en)
            if g and any(a in zh for a in _gloss_alts(g)):
                hit[(en, "\x00gloss")] += 1
    data = {}
    for en in keys:
        n = total[en]
        info = {"zh": None, "hit": 0, "total": n, "gloss": defs.get(en), "gloss_hit": hit[(en, "\x00gloss")], "alt": []}
        cs = cand_of.get(en)
        if cs and n:
            mx = max(hit[(en, c)] for c in cs)
            band = [c for c in cs if hit[(en, c)] >= 0.9 * mx and hit[(en, c)] >= mx - (1 if n < 10 else 0)]
            if band:
                # 出现最多的候选做线索（标注左侧可能粘着前文、或只是各写法的公共后缀），再回到译文里还原完整译名
                clue = max(band, key=lambda c: (hit[(en, c)], len(c)))
                forms = _full_forms([zh for pres, (_o, zh) in zip(present, blocks) if en in pres],
                                    clue, sum(_zh_bound(t) for t in _name_core(en)) + 1)
                if forms and n >= LEARNED_MIN_BLOCKS and forms[0][1] / n >= LEARNED_MIN_RATE:
                    info["zh"], info["hit"] = forms[0]
                    # 异译 = 与主译名互不包含、且写法相近（≥0.6，如「麦克纳尔蒂/麦克诺尔蒂」）的独立形式；
                    # 含着主译名的只是上下文扩展（「抵达开罗」），相差太大的只是同块共现的另一个名字（「唐纳森宿舍」）
                    info["alt"] = [f for f in forms[1:] if f[1] >= max(2, 0.2 * forms[0][1])
                                   and f[0] not in forms[0][0] and forms[0][0] not in f[0]
                                   and difflib.SequenceMatcher(None, forms[0][0], f[0]).ratio() >= 0.6][:2]
        if info["zh"] or info["gloss"]:
            data[en] = info
    _LEARNED_CACHE[pdir] = (sig, data)
    return data


def _same_name(a, b):
    return re.sub(r"[\s·•]", "", a or "") == re.sub(r"[\s·•]", "", b or "")


# 自动提取的候选里常见的句首词/普通名词：不是专名，不进「候选待定名」
_CAND_STOP = set("""there however besides then when what after before while because although though still once again now yes oh
well perhaps even just only most many some such both each every neither either nothing something everything anything
nobody somebody everybody anybody several few little much more less first second third last next indeed rather instead
therefore thus hence meanwhile otherwise nevertheless nonetheless moreover furthermore finally suddenly certainly surely
really quite almost nearly hardly already soon later today tomorrow yesterday tonight morning evening night day week
year years time times way ways thing things man men woman women child children people chapter part book volume
i you he she it we they who which why how where that this these those but and or nor so if as at by for from in into
of on upon to up down out over under with without yet not no my your his her our their its me him them us whose whom
mr mrs miss lady lord sir dr gentleman gentlemen""".split())


def _glossary_lines(pdir, src):
    """context_pack 的术语段：术语表命中（硬约束，并核对前文是否真的沿用）+ 前文定名 + 候选待定名"""
    defs, cands = _parse_glossary(os.path.join(pdir, "术语表.md"))
    learned = _learned_names(pdir, defs)
    out = []
    shown = set()
    def_hits = [s for s in defs if _term_in(src, s)][:GLOSSARY_MAX]
    if def_hits:
        out.append(f"\n【术语表·本章命中 {len(def_hits)} 条】（硬约束；表内源词用指定译法）")
        for s in def_hits:
            info = learned.get(s)
            t, tail = defs[s], ""
            if info:
                n, g = info["total"], info["gloss_hit"]
                if info["zh"] and not any(_same_name(info["zh"], a) for a in _gloss_alts(t)) and info["hit"] >= 2 and info["hit"] >= g:
                    t, tail = info["zh"], f"（⚠ 术语表定名「{defs[s]}」，但前文 {info['hit']}/{n} 块作「{info['zh']}」，沿用前者；请人工核对术语表）"
                elif n >= LEARNED_MIN_BLOCKS:
                    tail = f"（前文 {g}/{n} 块沿用）" if g / n >= LEARNED_MIN_RATE else f"（⚠ 前文仅 {g}/{n} 块沿用该译法）"
                elif g:
                    tail = f"（前文 {g} 块沿用）"
            out.append(f"- {s} → {t}{tail}")
            shown.add(s)
    lrn = sorted((en for en, info in learned.items() if info["zh"] and en not in shown and _term_in(src, en)),
                 key=lambda e: -learned[e]["total"])[:LEARNED_MAX]
    if lrn:
        out.append(f"\n【前文定名·本章命中 {len(lrn)} 条】（前文译文首现标注沉淀；沿用，勿另起译名）")
        for en in lrn:
            info = learned[en]
            tail = f"前文 {info['hit']}/{info['total']} 块沿用"
            if info["alt"]:
                tail += "；⚠ 另有异译" + "、".join(f"「{a}」{k} 块" for a, k in info["alt"]) + "，统一用前者"
            out.append(f"- {en} → {info['zh']}（{tail}）")
            shown.add(en)
    todo = [(s, c) for s, c in cands.items() if s not in shown and s not in learned and "'" not in s and "’" not in s
            and s.lower() not in _CAND_STOP and _term_in(src, s)]
    if todo:
        todo.sort(key=lambda x: -x[1])
        out.append(f"\n【候选待定名·本章命中 {len(todo[:CANDIDATE_MAX])} 条】（术语表自动提取、前文尚未定名；"
                   "本章首现请标「中文（English）」，全书统一）")
        out.append("- " + "、".join(f"{s}（全书 {c} 次）" if c else s for s, c in todo[:CANDIDATE_MAX]))
    return out


# ---------- 工具实现 ----------

def _load_blocklist():
    if not os.path.isfile(BLOCKLIST_FILE):
        return []
    out = []
    for ln in _read_text(BLOCKLIST_FILE).splitlines():
        s = ln.strip()
        if s and not s.startswith("#"):
            out.append(s)
    return out


def _load_partition_override():
    if not os.path.isfile(PARTITION_FILE):
        return {}
    out = {}
    for ln in _read_text(PARTITION_FILE).splitlines():
        s = ln.strip()
        if s and not s.startswith("#") and "," in s:
            name, _, b = s.rpartition(",")
            try:
                out[name.strip()] = int(b)
            except ValueError:
                pass
    return out


def _log_activity(tool, project, fname=""):
    try:
        with open(ACTIVITY_LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}|{tool}|{project}|{fname}\n")
    except OSError:
        pass


def tool_batch_begin(batch_id, dry_run=False, worker=None):
    if batch_id not in (0, 1, 2, 3):
        raise ToolError("batch_id 取值 1/2/3（0=只读全局总览）")
    w = _norm_worker(worker)
    st = _worker(w, reset="auto")  # 新一次派生入口：已收尾/长闲置的标签在此清零预算
    _bump()  # 回收可能改动队列状态
    blocklist = _load_blocklist()
    part_ovr = _load_partition_override()
    all_dirs = sorted(d for d in os.listdir(PROJ_DIR) if os.path.isdir(os.path.join(PROJ_DIR, d)))
    retry_queue, backfilled, pending_next = [], [], []
    candidates = []
    checked = 0
    for idx, name in enumerate(all_dirs):
        b = part_ovr.get(name, idx % TOTAL_BATCHES + 1)
        q = os.path.join(PROJ_DIR, name, "translation_queue.csv")
        if not os.path.isfile(q):
            continue
        try:
            _, rows = _read_queue(name)
        except ToolError:
            continue
        lock_exists, holder, age_h, expired = _lock_info(name)
        changed = False
        # 幽灵锁清理（与 claim_task 的接管规则一致）：MCP 锁超过活跃宽限仍无心跳 = 持有者已死，直接清掉。
        # 旧逻辑只在"回改动过队列"时才清锁：worker 在两章之间死亡（没有 doing 残留）时，锁会把这本书挡在候选池外整整 48h
        #（2026-12-01 实测：批次 2 只剩 2 章，候选池却为空）。本进程内仍有活跃 worker 持有的书不清；拦截书目冻结不动。
        if (not dry_run and lock_exists and not expired and age_h >= ACTIVE_GRACE_H and name not in blocklist
                and _holder_parts(holder)[0]
                and not any(v.get("book") == name and time.time() - v["last"] < ACTIVE_GRACE_H * 3600 for v in _WORKERS.values())):
            try:
                os.remove(_lock_path(name))
            except OSError:
                pass
            lock_exists = False
        # 残留回收：只动本批次、且无活跃外部锁的项目；粒度到块（锁内读改写）；拦截书目冻结不动（防经重试队列回流）；
        # 活跃 MCP 锁（< ACTIVE_GRACE_H 心跳）= 并行 worker 正在做，冻结不动（防误重置在译章节）
        if batch_id != 0 and b == batch_id and name not in blocklist and not (lock_exists and not expired and not _holder_parts(holder)[0]) and not (lock_exists and not expired and _holder_parts(holder)[0] and age_h < ACTIVE_GRACE_H):
            with _queue_lock(name):
                try:
                    _, rows = _read_queue(name)
                except ToolError:
                    rows = []
                if rows:
                    for row in rows:
                        if not row or _row_status(row) != "doing":
                            continue
                        fname = row[0].strip()
                        zh = _zh_path(name, fname)
                        srcf = _src_path(name, fname)
                        if os.path.isfile(zh) and os.path.isfile(srcf):
                            sblocks = _split_blocks(_read_text(srcf))
                            pairs, titles = _parse_existing_pairs(zh)
                            valid = _valid_prefix(sblocks, pairs)
                            if sblocks and valid == len(sblocks):
                                mt = _missing_titles(sblocks[:valid], titles)
                                if mt:  # 正文齐、只缺标题：留在重试队列，由 worker 用 get_blocks 看到后只补 title_zh
                                    retry_queue.append(f"{name}/{fname}(缺标题:块{mt})")
                                    continue
                                # 全部块已译：卡点校验后回填 done
                                if checked < BACKFILL_CHECK_LIMIT:
                                    checked += 1
                                    ok, _ = _run_checker(zh)
                                    if ok:
                                        if not dry_run:
                                            _set_row_status(rows, fname, "done")
                                            changed = True
                                        backfilled.append(f"{name}/{fname}")
                                        continue
                                pending_next.append(f"{name}/{fname}")
                                continue
                            if valid > 0:
                                # 块级断点：已有译文保留在盘，下一窗口补剩余块
                                retry_queue.append(f"{name}/{fname}(断点:已译{valid}/{len(sblocks)}块)")
                                continue
                            # 无可复用块：整章重投
                        if not dry_run:
                            _set_row_status(rows, fname, "todo")
                            changed = True
                        retry_queue.append(f"{name}/{fname}")
                    if changed:
                        _write_queue(q, rows)
                    # 回收动过本书 = 持有者已死，MCP 幽灵锁一并清除（防候选池被排除 48h）
                    if changed and not dry_run and lock_exists and not expired and _holder_parts(holder)[0]:
                        try:
                            os.remove(_lock_path(name))
                        except OSError:
                            pass
        # 候选统计（回收后重算）
        todo_n = sum(1 for r in rows if r and _row_status(r) == "todo")
        done_n = sum(1 for r in rows if r and _row_status(r) == "done")
        doing_n = sum(1 for r in rows if r and _row_status(r) == "doing")
        if todo_n == 0 and doing_n == 0:
            continue
        if (batch_id == 0 or b == batch_id) and not (lock_exists and not expired) and name not in blocklist:
            todo_kb = 0.0
            for r in rows:
                if r and _row_status(r) == "todo":
                    try:
                        todo_kb += float(r[1] or 0)
                    except ValueError:
                        pass
            candidates.append((todo_kb, name, todo_n, done_n, len(rows) - 1))
    candidates.sort(key=lambda x: (x[0], x[2]))
    bp_cnt = sum(1 for x in retry_queue if "断点" in x)
    tt_cnt = sum(1 for x in retry_queue if "缺标题" in x)
    lines = [f"批次 {batch_id} 续跑清单（dry_run={str(dry_run).lower()}；分区 index%{TOTAL_BATCHES}，参数冻结）"]
    lines.append(f"回收: 回填done {len(backfilled)} 章 | 块级断点续译 {bp_cnt} 章 | 缺标题 {tt_cnt} 章 | 整章重投 {len(retry_queue) - bp_cnt - tt_cnt} 章 | 待下轮回收 {len(pending_next)} 章")
    if retry_queue:
        lines.append("[重试队列·本批最优先] " + "; ".join(retry_queue[:8]) + ("…" if len(retry_queue) > 8 else ""))
    if backfilled:
        lines.append("[已回填done] " + "; ".join(backfilled[:8]) + ("…" if len(backfilled) > 8 else ""))
    lines.append(f"[候选·todo_kb升序·共{len(candidates)}本·显示前12]")
    if blocklist:
        lines.append(f"[内容拦截回避 {len(blocklist)} 本·见 mcp/拦截清单.txt] " + "; ".join(blocklist[:5]) + ("…" if len(blocklist) > 5 else ""))
    now = time.time()
    held = {v["book"]: k for k, v in _WORKERS.items() if k != "_" and v.get("book") and now - v["last"] < ACTIVE_GRACE_H * 3600}
    for rank, (tkb, name, tn, dn, tot) in enumerate(candidates[:12], 1):
        mark = f"  [worker {held[name]} 在译]" if name in held and held[name] != w else ""
        lines.append(f" {rank:2d}. {tkb:7.1f}KB 待译{tn:3d}/{tot:3d} 已译{dn:3d} | {name}{mark}")
    if candidates:
        pick = next((c for c in candidates if c[1] not in held or held[c[1]] == w), candidates[0])
        call = f'claim_and_load("{pick[1]}", worker="{w}")' if w else f'claim_and_load("{pick[1]}")'
        lines.append(f"[建议首选] {pick[1]} —— 调用 {call} 认领并载入")
    else:
        lines.append("[候选] 本批次无待译书目")
    return "\n".join(lines)


def tool_claim_task(project, worker=None):
    w = _norm_worker(worker)
    st = _worker(w)
    stop = _budget_stop(st)
    if stop:
        _release_own_lock(st["book"], w)
        return stop
    _proj_path(project)
    if project in _load_blocklist():
        raise ToolError(f"{project} 在 mcp/拦截清单.txt 中（1301 回避），请从候选单另选；人工核查后删除该行即可解冻", redirect=True)
    _log_activity("claim", project)
    with _queue_lock(project):  # 锁检查、置 doing、刷认领锁在同一把队列锁内：两个 worker 同时认领同一本书时互斥
        lock_exists, holder, age_h, expired = _lock_info(project)
        if lock_exists and not expired:
            is_mcp, is_self, label = _holder_parts(holder)
            if not is_mcp:
                raise ToolError(f"{project} 被外部锁持有({holder}，{age_h:.1f}h)，未超 {LOCK_TIMEOUT_H}h 不可接管", redirect=True)
            if not is_self and age_h < ACTIVE_GRACE_H:
                raise ToolError(f"{project} 正被另一进程的 worker 活跃持有（锁龄 {age_h * 60:.0f} 分钟 < {ACTIVE_GRACE_H}h），请换候选单下一本", redirect=True)
            if is_self and label and w and label != w and age_h < ACTIVE_GRACE_H:
                raise ToolError(f"{project} 正被同窗口另一 worker「{label}」持有（锁龄 {age_h * 60:.0f} 分钟，一书一主），请换候选单下一本", redirect=True)
        q, rows = _read_queue(project)
        target, resumed, skipped = None, False, []
        # 优先接管本书的断点章（doing 且已有部分译文）：worker 按上下文预算在章中轮换后，接班者由此续译
        for row in rows[1:]:
            if row and _row_status(row) == "doing":
                fname = row[0].strip()
                if os.path.isfile(_src_path(project, fname)):
                    sb = _split_blocks(_read_text(_src_path(project, fname)))
                    if sb and _valid_prefix(sb, _parse_existing_pairs(_zh_path(project, fname))[0]) > 0:
                        target, resumed = fname, True
                        break
        if target is None:
            for row in rows[1:]:
                if row and _row_status(row) == "todo":
                    fname = row[0].strip()
                    if os.path.isfile(_src_path(project, fname)):
                        target = fname
                        break
                    skipped.append(fname)  # 队列行指向不存在的原文：跳过，不让 worker 撞「原文不存在」
        if target is None:
            extra = f"；已跳过 {len(skipped)} 个原文缺失的队列行" if skipped else ""
            # 没有 todo 也不回头重认「认领后未产出译文」的 doing 行：那是暴毙 worker 的残留，由下次 batch_begin 回收（锁龄超宽限后）
            return f"{project}: 无 todo 章节（全书完成或状态异常{extra}），请换下一本"
        _set_row_status(rows, target, "doing")
        _write_queue(q, rows)
        size_kb = next((r[1] for r in rows[1:] if r and r[0].strip() == target), "?")
        todo_left = sum(1 for r in rows[1:] if r and _row_status(r) == "todo")
        _touch_lock(project, w)
    _bump()
    st["book"] = project
    return json.dumps({
        "claimed": target,
        "resumed": resumed,
        "size_kb": size_kb,
        "todo_left": todo_left,
        "budget": _budget_info(st),
        "next": (f'本章为断点续译（之前已有块落盘）：blocks 里只有剩余块带正文，翻完后 submit_translation("{project}", "{target}", blocks)，'
                 f'blocks 里只放剩余块号' if resumed else
                 f'翻译后用 submit_translation("{project}", "{target}", blocks) 提交；换章用 claim_and_load("{project}")'),
    }, ensure_ascii=False)


def tool_context_pack(project, fname, worker=None):
    _safe_component(fname)
    w = _norm_worker(worker)
    _log_activity("context_pack", project, fname)
    src_path = _src_path(project, fname)
    if not os.path.isfile(src_path):
        raise ToolError(f"原文不存在: {project}/原文/{fname}")
    src = _read_text(src_path)
    pdir = _proj_path(project)
    out = []

    # 领域配置摘要
    domain_file = None
    desc_path = os.path.join(pdir, "项目说明.md")
    if os.path.isfile(desc_path):
        m = re.search(r"prompts/(\S+?\.md)", _read_text(desc_path, 4000))
        if m:
            domain_file = os.path.join(ROOT, "prompts", m.group(1))
    if domain_file and os.path.isfile(domain_file):
        out.append("【领域配置·摘要】")
        out.extend(_read_text(domain_file, 8000).splitlines()[:PACK_STYLE_LINES])
    else:
        out.append("【领域配置·摘要】未找到，按小说文学通用规范执行")

    # 术语：术语表命中 + 前文定名 + 候选待定名
    out.extend(_glossary_lines(pdir, src))

    # 黄金样本（译文目录里最小的一篇）
    zh_dir = os.path.join(pdir, "译文")
    golden = None
    if os.path.isdir(zh_dir):
        cands = [f for f in os.listdir(zh_dir) if f.endswith(".zh-CN.md") and not f.endswith(".all.zh-CN.md")]
        if cands:
            golden = min(cands, key=lambda f: os.path.getsize(os.path.join(zh_dir, f)))
    if golden:
        out.append(f"\n【黄金样本节选·{golden}】")
        out.extend(_read_text(os.path.join(zh_dir, golden), 9000).splitlines()[:PACK_GOLDEN_LINES])

    # 前章末尾：主逻辑按 translation_queue.csv 物理行序（阅读序）定位上一章；
    # 仅当文件不在队列中时退回字母序兜底（严禁以 原文/ 目录字母序作主逻辑）
    src_dir = os.path.join(pdir, "原文")
    prev = None
    tail_file = None
    found, q_prev = _queue_prev_chapter(project, fname)
    if found:
        prev = q_prev
        if prev:
            prev_zh = _zh_path(project, prev)
            tail_file = prev_zh if os.path.isfile(prev_zh) else _src_path(project, prev)
    elif os.path.isdir(src_dir):
        files = sorted(f for f in os.listdir(src_dir) if f.endswith(".md"))
        if fname in files and files.index(fname) > 0:
            prev = files[files.index(fname) - 1]
            prev_zh = _zh_path(project, prev)
            tail_file = prev_zh if os.path.isfile(prev_zh) else os.path.join(src_dir, prev)
    if prev and tail_file and os.path.isfile(tail_file):
        tail = _read_text(tail_file).strip()[-PACK_PREV_TAIL:]
        out.append(f"\n【前章末尾衔接·{'译文' if tail_file == _zh_path(project, prev) else '原文'}·{prev}】")
        out.append(tail)

    # 本章标题清单
    heads = [ln.rstrip() for ln in src.splitlines() if _HEADING_RE.match(ln)]
    if heads:
        out.append("\n【本章标题（翻译时合并为「英文 / 中文」单行）】")
        out.extend("- " + h for h in heads)
    text = "\n".join(out)
    _worker(w)["ctx"] += len(text.encode("utf-8")) // 4
    return text


def _queue_prev_chapter(project, fname):
    """translation_queue.csv 物理行序（=阅读序）中 fname 的上一行文件名。
    返回 (found, prev)：found=True 表示 fname 在队列中（prev 可为 None=首行）；
    found=False 表示队列中找不到该文件。"""
    q = os.path.join(_proj_path(project), "translation_queue.csv")
    if not os.path.isfile(q):
        return False, None
    try:
        _, rows = _read_queue(project)
    except ToolError:
        return False, None
    prev = None
    for row in rows[1:]:
        if not row:
            continue
        cur = row[0].strip()
        if cur == fname:
            return True, prev
        prev = cur
    return False, None


def _blocks_payload(project, fname, max_bytes=RESULT_SAFE_BYTES):
    """get_blocks 的 JSON 载荷：已译块不回传；待译块按字节上限分页带正文（见 RESULT_BUDGET_BYTES），
    本次放不下的待译块只列块号（deferred_blocks），译完提交后再调 get_blocks 取下一页。"""
    src = _read_text(_src_path(project, fname))
    blocks = _split_blocks(src)
    pairs, titles = _parse_existing_pairs(_zh_path(project, fname))
    valid = _valid_prefix(blocks, pairs)
    remaining = [b["i"] for b in blocks if b["i"] > valid]
    missing = _missing_titles(blocks[:valid], titles)
    if missing and not remaining:
        hint = (f"本章正文已全部译完，只缺标题：仅提交标题补丁 {json.dumps({str(i): {'title_zh': '中文标题'} for i in missing}, ensure_ascii=False)}"
                "（纯中文标题，不带#，不必重发正文）")
    elif remaining:
        hint = ("块级断点续译：只翻带正文的块；已译块正文不回传、服务端自动保留，submit_translation 只提交剩余块；"
                "含 heading 的块必须提供 title_zh（纯中文标题，不带#）；"
                "长章分批提交（每批 3–6 块、译文约 5000 字以内——单次输出过大会被截断，整批作废）")
    else:
        hint = "本章已译完"

    def _mk(entries, deferred, note):
        payload = {
            "file": fname,
            "total_chars": len(src),
            "translated_blocks": valid,
            "remaining_blocks": remaining,
            "hint": hint + note,
            "blocks": entries,
        }
        if missing:
            payload["missing_titles"] = missing
        if deferred:
            payload["deferred_blocks"] = deferred
        return payload

    def _bytes(obj):
        return len(json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    used = _bytes(_mk([], [], ""))
    entries, deferred = [], []
    for b in blocks[valid:]:
        e = {"i": b["i"], "heading": b["heading"], "chars": len(b["text"]), "text": b["text"]}
        need = _bytes(e) + 1
        if entries and used + need > max_bytes:
            deferred = [x["i"] for x in blocks[valid + len(entries):]]
            break
        entries.append(e)
        used += need
    note = ""
    if deferred:
        note = (f"\n⚠ 工具结果有 {RESULT_BUDGET_BYTES // 1000}KB 上限：本次只带了块 {entries[0]['i']}–{entries[-1]['i']} 的正文，"
                f"块 {deferred[0]}–{deferred[-1]}（共 {len(deferred)} 块）未带。译完并提交本次各块后再调一次 get_blocks 即可取到后续块（已译块不再回传）。")
    return _mk(entries, deferred, note)


def tool_get_blocks(project, fname, worker=None):
    _safe_component(fname)
    w = _norm_worker(worker)
    st = _worker(w)
    stop = _budget_stop(st)
    if stop:  # 上下文已满：再装原文只会让每个后续请求更贵
        _release_own_lock(st["book"], w)
        return stop
    _log_activity("get_blocks", project, fname)
    payload = _blocks_payload(project, fname)
    text = json.dumps(payload, ensure_ascii=False)
    st["ctx"] += len(text.encode("utf-8")) // 4
    payload["budget"] = _budget_info(st)
    return json.dumps(payload, ensure_ascii=False)


def tool_claim_and_load(project, worker=None):
    """claim_task + context_pack + get_blocks 合一：一章的认领与载入只占一次请求。"""
    w = _norm_worker(worker)
    claimed = tool_claim_task(project, w)
    if not claimed.startswith("{"):
        return claimed  # 预算收尾指令 / 无 todo
    info = json.loads(claimed)
    info.pop("next", None)
    _log_activity("claim_load", project, info["claimed"])
    pack = tool_context_pack(project, info["claimed"], w)
    pack_bytes = len(json.dumps(pack, ensure_ascii=False).encode("utf-8"))
    _worker(w)["ctx"] += pack_bytes // 4
    info["context_pack"] = pack
    # 整个结果必须落在客户端的字节上限内：术语包占多少，原文就只带多少
    blocks_max = max(8000, RESULT_SAFE_BYTES - pack_bytes - 400)
    payload = _blocks_payload(project, info["claimed"], blocks_max)
    text = json.dumps(payload, ensure_ascii=False)
    st = _worker(w)
    st["ctx"] += len(text.encode("utf-8")) // 4
    info["blocks"] = payload
    info["budget"] = _budget_info(st)
    return json.dumps(info, ensure_ascii=False)


def tool_submit_translation(project, fname, blocks, worker=None):
    w = _norm_worker(worker)
    st = _worker(w)
    _safe_component(fname)
    _log_activity("submit", project, fname)
    if not isinstance(blocks, dict) or not blocks:
        raise ToolError("blocks 须为 {块号: {chinese: 正文, title_zh: 中文标题?}} 非空对象；允许只提交部分块（按序前缀），服务端自动合并既有译文")
    src_path = _src_path(project, fname)
    if not os.path.isfile(src_path):
        raise ToolError(f"原文不存在: {project}/原文/{fname}")
    _touch_lock(project, w)  # 提交即心跳：维持"一书一主"的活跃锁
    src_blocks = _split_blocks(_read_text(src_path))
    _bump()  # 提交（无论结果）之后，相同的只读调用不再视为重复
    # 合并既有部分译文（前缀对齐 + 原文比对，防原文变更后错位复用）
    zh_path = _zh_path(project, fname)
    pairs, old_titles = _parse_existing_pairs(zh_path)
    valid = _valid_prefix(src_blocks, pairs)
    zh_map, title_map = {}, {}
    ti = 0
    for b in src_blocks[:valid]:
        zh_map[b["i"]] = pairs[b["i"] - 1][1]
        if b["heading"]:
            title_map[b["i"]] = old_titles[ti] if ti < len(old_titles) else ""
            ti += 1
    # 应用本次提交（同号覆盖旧译）；只有 title_zh 的条目 = 给已落盘块补标题
    for b in src_blocks:
        key = str(b["i"])
        if key not in blocks:
            continue
        item = blocks[key]
        if not isinstance(item, dict):
            raise ToolError(f"第 {b['i']} 块的取值须为对象 {{chinese: 正文, title_zh: 中文标题?}}")
        chinese = item.get("chinese").strip() if isinstance(item.get("chinese"), str) else ""
        title_zh = item.get("title_zh").strip().lstrip("#").strip() if isinstance(item.get("title_zh"), str) else ""
        if not chinese and not title_zh:
            raise ToolError(f"第 {b['i']} 块既无 chinese 也无 title_zh")
        if chinese:
            zh_map[b["i"]] = chinese
        elif b["i"] not in zh_map:
            raise ToolError(f"第 {b['i']} 块的 chinese 译文为空")
        if b["heading"] and title_zh:
            title_map[b["i"]] = title_zh
    # 只落盘连续覆盖的前缀块（保证块序完整、可被断点复用）
    parts, covered = [], 0
    for b in src_blocks:
        if b["i"] not in zh_map:
            break
        title = title_map.get(b["i"], "").strip()
        if b["heading"]:
            # 缺中文标题时写裸英文标题（不含 "/"）：校验器判不合格、不会被回填 done，等标题补丁补上
            parts.append(f"{b['heading']} / {title}" if title else b["heading"])
        parts.append("===Original===\n\n" + b["text"] + "\n\n===Chinese===\n\n" + zh_map[b["i"]] + "\n")
        covered += 1
    if covered == 0:
        raise ToolError("没有任何可落盘的完整块")
    os.makedirs(os.path.dirname(zh_path), exist_ok=True)
    with open(zh_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(parts).rstrip() + "\n")
    missing = _missing_titles(src_blocks[:covered], [title_map.get(b["i"], "") for b in src_blocks[:covered] if b["heading"]])
    stem = fname[:-3] if fname.endswith(".md") else fname
    csv_name = f"{stem}.md"
    if covered < len(src_blocks):
        # 块级断点：部分落盘，保持 doing，不回填、不判 done
        _set_doing(project, csv_name)
        held = [b["i"] for b in src_blocks[covered:] if b["i"] in zh_map]
        msg = (f"PARTIAL: {covered}/{len(src_blocks)} 块已落盘 {zh_path}（CSV 保持 doing）\n"
               f"剩余块: {[b['i'] for b in src_blocks[covered:]]}\n"
               f"续译: 翻译剩余块后再次 submit_translation，blocks 里只放剩余块号——已落盘块服务端自动保留，不要重发；"
               f"若已不持有原文，用 get_blocks 只取剩余块")
        if held:
            msg += f"\n注意: 块 {held} 已提交但因前缀未连续暂未落盘，下次提交请包含它们"
        if missing:
            msg += f"\n缺标题: 块 {missing} 含标题但未给 title_zh，续译提交时请一并带上"
        stop = _budget_stop(st, note=f"，本章已落盘 {covered}/{len(src_blocks)} 块，接班 worker 会从断点续译")
        if stop:  # 章中轮换：上下文已满，剩下的块交给接班 worker（它从很小的上下文起步）
            _release_own_lock(project, w)
            msg += "\n" + stop
        return msg
    if missing:
        _set_doing(project, csv_name)
        patch = json.dumps({str(i): {"title_zh": "中文标题"} for i in missing}, ensure_ascii=False)
        return (f"PARTIAL(缺标题): {covered}/{len(src_blocks)} 块译文已落盘 {zh_path}（CSV 保持 doing）。"
                f"含标题的块 {missing} 缺中文标题，整章未判 done。只需提交标题补丁，不必重发正文："
                f'submit_translation(blocks={patch})')
    struct_ok, report = _run_checker(zh_path)
    suspicious = [ln for ln in report.splitlines() if ln.strip().startswith("原文:")]
    if struct_ok:
        with _queue_lock(project):
            q, rows = _read_queue(project)
            _set_row_status(rows, csv_name, "done")
            _write_queue(q, rows)
            book_done = not any(
                r and _row_status(r) in ("todo", "doing") for r in rows[1:]
            )
        st["pass"] += 1
        # 整书收官：清掉本书 MCP 认领锁，避免换书后残留 48h 幽灵锁
        if book_done:
            lock_exists, holder, _age, expired = _lock_info(project)
            if lock_exists and (expired or _holder_parts(holder)[0]):
                try:
                    os.remove(_lock_path(project))
                except OSError:
                    pass
        msg = f"PASS: {zh_path}（{covered} 块，校验通过，CSV 已回填 done）"
        if book_done:
            msg += "；本书 todo 清零，认领锁已清除"
        if suspicious:
            msg += f"\n数字锚点提示（多为误报，供人工抽查）: {len(suspicious)} 处，前5: " + " | ".join(s.strip()[:60] for s in suspicious[:5])
        stop = _budget_stop(st)
        if stop:  # 上下文已满：收尾指令直接附在 PASS 后面，省掉一次注定被拒的认领请求
            _release_own_lock(project, w)
            msg += "\n" + stop
        return msg
    # 结构违规：不回填 done，返回错误行供按行修复后重新 submit（幂等覆盖）
    errs = [ln for ln in report.splitlines() if ln.strip() and not ln.startswith("文件:")][:20]
    return "FAIL(结构契约未过，未回填 done；修复后重新 submit_translation 即可覆盖):\n" + "\n".join(errs)


def _set_doing(project, fname):
    with _queue_lock(project):
        q, rows = _read_queue(project)
        _set_row_status(rows, fname, "doing")
        _write_queue(q, rows)


# ---------- MCP stdio 服务 ----------

_WORKER_PARAM = {"type": "string", "description": "调用方标签（调度会话分配的槽位，如 A/B）；同一 worker 的全部调用带同一标签"}

TOOLS_SPEC = [
    {
        "name": "batch_begin",
        "description": "翻译批次续跑入口（幂等）。按确定性分区计算批次书单；块级回收 doing 残留（全部块已译且过校验→回填done；部分块已译→保持doing标注断点待续；无可复用→重置todo）；返回重试队列+候选书单+建议首选。每个 worker 启动时调用一次。batch_id=0 仅只读总览。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "batch_id": {"type": "integer", "enum": [0, 1, 2, 3]},
                "dry_run": {"type": "boolean", "default": False},
                "worker": _WORKER_PARAM,
            },
            "required": ["batch_id"],
        },
    },
    {
        "name": "claim_task",
        "description": "认领项目下一章（优先接管本书已有的断点章，否则取首个 todo；置 doing + 刷新认领锁）。返回章节文件名、剩余 todo 数、预算。并发 worker 各自调用即互斥。",
        "inputSchema": {
            "type": "object",
            "properties": {"project": {"type": "string"}, "worker": _WORKER_PARAM},
            "required": ["project"],
        },
    },
    {
        "name": "claim_and_load",
        "description": "认领下一章并一次载入翻译所需上下文（claim_task + context_pack + get_blocks）。每章流程：本工具 → 直译 → submit_translation。结果受 50KB 上限约束：长章只带前面若干块的正文，其余列入 deferred_blocks，提交后再取。",
        "inputSchema": {
            "type": "object",
            "properties": {"project": {"type": "string"}, "worker": _WORKER_PARAM},
            "required": ["project"],
        },
    },
    {
        "name": "context_pack",
        "description": "单章翻译上下文包：术语表命中 + 前文定名（前文译文首现标注沉淀）+ 候选待定名 + 领域配置摘要 + 黄金样本节选 + 前章末尾衔接。",
        "inputSchema": {
            "type": "object",
            "properties": {"project": {"type": "string"}, "file": {"type": "string"}, "worker": _WORKER_PARAM},
            "required": ["project", "file"],
        },
    },
    {
        "name": "get_blocks",
        "description": "读取原文并分块返回（块约≤2.4KB，单次结果≤50KB）。已译块不回传；只翻带正文的块，deferred_blocks 需提交后再取。",
        "inputSchema": {
            "type": "object",
            "properties": {"project": {"type": "string"}, "file": {"type": "string"}, "worker": _WORKER_PARAM},
            "required": ["project", "file"],
        },
    },
    {
        "name": "submit_translation",
        "description": "提交各块中文译文：服务端合并既有已译块、拼装双语文件、落盘、跑 check_bilingual.py。全部块齐且校验通过→回填 CSV done（PASS）；只交部分块→部分落盘保持 doing（PARTIAL，再交时只交剩余块）；缺标题→PARTIAL(缺标题)，只需补 title_zh。幂等。blocks 格式: {\"1\": {\"chinese\": \"...\", \"title_zh\": \"...\"}}",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "file": {"type": "string"},
                "blocks": {"type": "object"},
                "worker": _WORKER_PARAM,
            },
            "required": ["project", "file", "blocks"],
        },
    },
]

_DISPATCH = {
    "batch_begin": lambda a: tool_batch_begin(a.get("batch_id", 0), bool(a.get("dry_run", False)), a.get("worker", "")),
    "claim_task": lambda a: tool_claim_task(a.get("project", ""), a.get("worker", "")),
    "claim_and_load": lambda a: tool_claim_and_load(a.get("project", ""), a.get("worker", "")),
    "context_pack": lambda a: tool_context_pack(a.get("project", ""), a.get("file", ""), a.get("worker", "")),
    "get_blocks": lambda a: tool_get_blocks(a.get("project", ""), a.get("file", ""), a.get("worker", "")),
    "submit_translation": lambda a: tool_submit_translation(a.get("project", ""), a.get("file", ""), a.get("blocks"), a.get("worker", "")),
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
        if mid is None:  # notification
            continue
        try:
            if method == "initialize":
                pv = (msg.get("params") or {}).get("protocolVersion") or "2024-11-05"
                result = {
                    "protocolVersion": pv,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "translate-mcp", "version": "1.2.0"},
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS_SPEC}
            elif method == "tools/call":
                params = msg.get("params") or {}
                name = params.get("name", "")
                args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
                st = _worker(args.get("worker"))
                now = time.time()
                # 已因熔断收尾的标签，其 batch_begin 是接班 worker 的入口：放行，由 batch_begin 清零计数
                storm = _storming(st) and not (name == "batch_begin" and st.get("storm"))
                verdict = None if storm else _pre_check(st, name, args, now)
                if storm or verdict == "storm":
                    first = not st.get("storm")  # 首次熔断给完整说明；其后同一失控响应里的调用只回短句，少占上下文
                    st["storm"] = True
                    result = {"content": [{"type": "text", "text": _STORM_MSG if first else _STORM_SHORT}], "isError": True}
                elif verdict == "dup":
                    st["same"].append(now)  # 被短路的重复同样计入连发：持续重复即升级为风暴
                    result = {"content": [{"type": "text", "text": _DUP_MSG}]}
                else:
                    st["ctx"] += ROUND_TOKENS  # 这次调用对应一次模型请求，其输出会留在该 worker 的上下文里
                    ver = _VER
                    try:
                        if name not in _DISPATCH:
                            raise ToolError(f"未知工具: {name}")
                        text = _DISPATCH[name](args)
                        result = {"content": [{"type": "text", "text": text}]}
                        _note_ok(st, name, args, now, ver)
                    except ToolError as e:
                        if not e.redirect:
                            st["invalid"].append(time.time())
                        storm = _storming(st)
                        if storm:
                            st["storm"] = True
                        result = {"content": [{"type": "text", "text": _STORM_MSG if storm else f"错误: {e}"}], "isError": True}
            elif method in ("resources/list", "resources/templates/list"):
                result = {"resources": []}
            elif method == "prompts/list":
                result = {"prompts": []}
            else:
                _send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}})
                continue
            _send({"jsonrpc": "2.0", "id": mid, "result": result})
        except Exception as e:  # 兜底：不让单次异常杀死服务器
            _send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": f"internal error: {e}"}})


if __name__ == "__main__":
    if not os.path.isdir(PROJ_DIR):
        print(f"错误: 找不到项目目录 {PROJ_DIR}", file=sys.stderr)
        sys.exit(1)
    main()
