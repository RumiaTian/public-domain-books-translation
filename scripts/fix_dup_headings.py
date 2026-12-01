#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_dup_headings.py — 清理双语译文里「粘进上一块中文末尾的重复标题」。

成因：translate_mcp 旧版 _parse_existing_pairs 把下一个块的标题行粘进上一个中文块，
PARTIAL 续译 / 幂等重交时整文件重写，于是每重写一次就多一份重复标题。解析器已修复（2026-11-30），
本脚本一次性清理存量。

规则：标题行 H（以 # 开头、含「 / 」）之后只隔空行就出现一模一样的 H → 删掉前一个 H 及其后的空行。
只处理分章译文 *.zh-CN.md；*.all.zh-CN.md 是打包脚本从分章文件生成的，不单独修。

用法:
    python scripts/fix_dup_headings.py            # dry-run：只列出会改动的文件
    python scripts/fix_dup_headings.py --apply    # 实际改写（改后逐个跑 check_bilingual.py 结构校验）
"""
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRANS = os.path.join(ROOT, "翻译项目")
CHECKER = os.path.join(ROOT, "scripts", "check_bilingual.py")
HEADING = re.compile(r"^#{1,6}\s.*?/")


def _dedupe(lines):
    """返回 (新行列表, 删除的重复标题数)"""
    out, removed = [], 0
    i = 0
    while i < len(lines):
        line = lines[i]
        if HEADING.match(line):
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            if j < len(lines) and lines[j] == line:
                removed += 1
                i = j  # 丢掉前一份 H 与两者之间的空行，保留紧挨 ===Original=== 的那份
                continue
        out.append(line)
        i += 1
    return out, removed


def _structure_ok(path):
    r = subprocess.run([sys.executable, CHECKER, path], capture_output=True, encoding="utf-8", errors="replace")
    out = (r.stdout or "") + (r.stderr or "")
    return ("标记成对: 满足" in out) and ("标题合并格式: 满足" in out)


def main():
    apply = "--apply" in sys.argv[1:]
    if not os.path.isdir(TRANS):
        print(f"错误: 找不到 {TRANS}")
        sys.exit(1)
    changed = 0
    for d in sorted(os.listdir(TRANS)):
        zd = os.path.join(TRANS, d, "译文")
        if not os.path.isdir(zd):
            continue
        for f in sorted(os.listdir(zd)):
            if not f.endswith(".zh-CN.md") or f.endswith(".all.zh-CN.md"):
                continue
            p = os.path.join(zd, f)
            with open(p, "r", encoding="utf-8", newline="") as fh:
                raw = fh.read()
            # 行尾原样保留：按 \n 切，\r 留在行尾不影响比较（两份 H 行尾一致）
            lines = raw.split("\n")
            new, removed = _dedupe(lines)
            if not removed:
                continue
            changed += 1
            print(f"{'fix' if apply else 'dry'}  {d}/{f}  重复标题 {removed} 处")
            if apply:
                with open(p, "w", encoding="utf-8", newline="") as fh:
                    fh.write("\n".join(new))
                if not _structure_ok(p):
                    print(f"  !! 改后结构校验未过，请人工检查: {p}")
    print(f"\n{'已修改' if apply else '待修改'} {changed} 个文件")


if __name__ == "__main__":
    main()
