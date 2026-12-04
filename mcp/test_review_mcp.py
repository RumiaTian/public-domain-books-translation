#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_review_mcp.py — review_mcp.py (v2.0.0) 端到端回归测试（纯标准库 unittest）。

在临时沙箱目录里复刻最小仓库结构，通过 stdio JSON-RPC 驱动真实的 review_mcp.py 进程，
验证队列筛选、认领与释放互斥锁、预检简报、跨章批量读取与 100% 通读覆盖门禁、
多规则批量替换、引号统一、跨块搬运、段落对齐、术语表增量更新、报告字段校验及结案闭环。
不触碰真实 翻译项目/ 与 校审待办.md。

用法: python3 mcp/test_review_mcp.py [-v]
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SERVER = os.path.join(HERE, "review_mcp.py")
CHECKER = os.path.join(ROOT, "scripts", "check_bilingual.py")
PRECHECK = os.path.join(ROOT, "scripts", "precheck_review.py")


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


class TestReviewMCP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp(prefix="rmc_sandbox_")
        mcp = os.path.join(cls.root, "mcp")
        _write(os.path.join(mcp, "review_mcp.py"), _read(SERVER))
        _write(os.path.join(cls.root, "scripts", "check_bilingual.py"), _read(CHECKER))
        _write(os.path.join(cls.root, "scripts", "precheck_review.py"), _read(PRECHECK))

        _write(os.path.join(cls.root, "校审待办.md"), """# 测试校审待办

## R

- [ ] **001｜`rmc-book1`** 《测试书一》｜2 章 · 3.0 KB｜已有报告（B/2026-09-01）
- [ ] **002｜`rmc-book2`** 《测试书二》｜1 章 · 1.0 KB｜无报告
""")

        b1 = os.path.join(cls.root, "翻译项目", "rmc-book1")
        _write(os.path.join(b1, "项目说明.md"), "# 项目说明：《测试书一》\n\n- **原作者**：Test Author\n")
        _write(os.path.join(b1, "术语表.md"), "# 术语表\n\n| 原文 | 译法 | 备注 |\n|---|---|---|\n| Alice | 爱丽丝 | 主角 |\n")
        _write(os.path.join(b1, "审核报告.md"), """# 审核报告：《测试书一》

**审校日期**: 2026-09-01
**质量等级：B 良好**
**一句话结论：发现 1 处人名异译待修。**
""")
        _write(os.path.join(b1, "translation_queue.csv"), "file,size_kb,status\nch1.md,1.5,done\nch2.md,1.5,done\n")
        _write(os.path.join(b1, "原文", "ch1.md"), "# Chapter 1\n\nAlice went to London in 1895. “Hello,” she said.\n\n## Part II\n\nAlice saw a cat.\n")
        _write(os.path.join(b1, "原文", "ch2.md"), "# Chapter 2\n\nAlice returned home.\n")
        _write(os.path.join(b1, "译文", "ch1.zh-CN.md"), """# Chapter 1 / 第一章

===Original===

Alice went to London in 1895. “Hello,” she said.

===Chinese===

艾丽丝在 1895 年去了伦敦。
“你好，”她说。

## Part II / 第二节

===Original===

Alice saw a cat.

===Chinese===

爱丽丝看见一只猫。
""")
        _write(os.path.join(b1, "译文", "ch2.zh-CN.md"), """# Chapter 2 / 艾丽丝归来

===Original===

Alice returned home.

===Chinese===

艾丽丝回到家中。
""")

        b2 = os.path.join(cls.root, "翻译项目", "rmc-book2")
        _write(os.path.join(b2, "项目说明.md"), "# 项目说明：《测试书二》\n")
        _write(os.path.join(b2, "术语表.md"), "# 术语表\n")
        _write(os.path.join(b2, "translation_queue.csv"), "file,size_kb,status\nc1.md,1.0,done\n")
        _write(os.path.join(b2, "原文", "c1.md"), "# One\n\nHello.\n")
        _write(os.path.join(b2, "译文", "c1.zh-CN.md"), "# One / 一\n\n===Original===\n\nHello.\n\n===Chinese===\n\n你好。\n")

        env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        cls.proc = subprocess.Popen(
            [sys.executable, os.path.join(mcp, "review_mcp.py")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=env, text=True, encoding="utf-8",
        )
        cls.seq = 0
        cls.rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}})

    @classmethod
    def tearDownClass(cls):
        try:
            cls.proc.stdin.close()
            cls.proc.wait(timeout=10)
        except Exception:
            cls.proc.kill()
        shutil.rmtree(cls.root, ignore_errors=True)

    @classmethod
    def rpc(cls, method, params=None):
        cls.seq += 1
        cls.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": cls.seq, "method": method, "params": params or {}}) + "\n")
        cls.proc.stdin.flush()
        line = cls.proc.stdout.readline()
        if not line:
            raise AssertionError("server died:\n" + cls.proc.stderr.read())
        return json.loads(line)

    @classmethod
    def tool(cls, name, **args):
        res = cls.rpc("tools/call", {"name": name, "arguments": args}).get("result") or {}
        return "".join(c.get("text", "") for c in res.get("content", [])), bool(res.get("isError"))

    def test_01_tools_list_and_queue(self):
        tools = self.rpc("tools/list")["result"]["tools"]
        names = [t["name"] for t in tools]
        self.assertEqual(len(names), 15)
        for req in [
            "review_list_queue", "review_claim_book", "review_release_lock", "review_begin",
            "review_get_blocks", "review_get_next_batch", "review_get_progress", "review_search_book",
            "review_patch_blocks", "review_replace_in_book", "review_unify_quotes",
            "review_move_across_blocks", "review_align_paragraphs", "review_update_docs", "review_finish_book",
        ]:
            self.assertIn(req, names)

        q_txt, q_err = self.tool("review_list_queue", status="pending", has_report=False)
        self.assertFalse(q_err, q_txt)
        q = json.loads(q_txt)
        self.assertEqual(q["total"], 2)
        self.assertEqual(q["matched"], 1)
        self.assertEqual(q["items"][0]["project"], "rmc-book2")

    def test_02_claim_and_release_exclusivity(self):
        txt, err = self.tool("review_claim_book", worker="W1")
        self.assertFalse(err, txt)
        self.assertEqual(json.loads(txt)["claimed"], "rmc-book1")

        txt2, err2 = self.tool("review_claim_book", worker="W2")
        self.assertFalse(err2, txt2)
        self.assertEqual(json.loads(txt2)["claimed"], "rmc-book2")

        txt3, err3 = self.tool("review_claim_book", project="rmc-book1", worker="W2")
        self.assertTrue(err3)
        self.assertIn("不可认领", txt3)

        # W2 释放 rmc-book2 的锁
        rel_txt, rel_err = self.tool("review_release_lock", project="rmc-book2", worker="W2")
        self.assertFalse(rel_err, rel_txt)
        self.assertTrue(json.loads(rel_txt)["lock_released"])

    def test_03_begin_batch_read_and_unread_gate(self):
        txt, err = self.tool("review_begin", project="rmc-book1", worker="W1")
        self.assertFalse(err, txt)
        info = json.loads(txt)
        self.assertEqual(info["chapters_count"], 2)
        self.assertEqual(info["quote_stats"]["curly_open"], 1)
        self.assertEqual(info["para_summary"]["asymmetric_block_count"], 1)
        # v2.1.0 前置自动体检 auto_audit
        self.assertIn("auto_audit", info)
        self.assertEqual(len(info["auto_audit"]["missing_chapter_num_headings"]), 1)
        self.assertEqual(info["auto_audit"]["missing_chapter_num_headings"][0]["file"], "ch2.md")

        # 未通读完前调用 finish 必须被拦截
        fin_txt, fin_err = self.tool(
            "review_finish_book", project="rmc-book1", rebuild_epub=False, refresh_board=False, worker="W1"
        )
        self.assertTrue(fin_err)
        self.assertIn("未完成 100% 全文通读", fin_txt)

        # v2.1.0 默认紧凑纯文本格式跨章批量读取全部块
        c_txt, c_err = self.tool("review_get_next_batch", project="rmc-book1", target_kb=90, worker="W1")
        self.assertFalse(c_err, c_txt)
        self.assertIn("=== BATCH project=rmc-book1 blocks=3", c_txt)
        self.assertIn("complete=True", c_txt)
        self.assertIn(">>> FILE: ch1.md", c_txt)
        self.assertIn("--- B1 [1/2!]", c_txt)

        # v2.1.0 format=json 向后兼容（unread_only=False 重读）
        b_txt, b_err = self.tool(
            "review_get_next_batch", project="rmc-book1", target_kb=55, unread_only=False, format="json", worker="W1"
        )
        self.assertFalse(b_err, b_txt)
        b_data = json.loads(b_txt)
        self.assertEqual(b_data["returned_blocks"], 3)
        self.assertTrue(b_data["progress"]["complete"])
        self.assertEqual(b_data["progress"]["read_pct"], 100.0)

        # v2.1.0 多词单趟检索 queries=[...]
        s_txt, s_err = self.tool("review_search_book", project="rmc-book1", queries=["艾丽丝", "爱丽丝", "伦敦"])
        self.assertFalse(s_err, s_txt)
        s_data = json.loads(s_txt)
        self.assertEqual(s_data["queries_count"], 3)
        counts = {r["query"]: r["total_matches"] for r in s_data["results"]}
        self.assertEqual(counts["艾丽丝"], 2)
        self.assertEqual(counts["爱丽丝"], 1)
        self.assertEqual(counts["伦敦"], 1)

        # v2.1.0 段落对齐诊断附首尾句及邻块上下文
        ac_txt, ac_err = self.tool("review_align_paragraphs", project="rmc-book1", mode="check")
        self.assertFalse(ac_err, ac_txt)
        ac_data = json.loads(ac_txt)
        self.assertEqual(ac_data["asymmetric_found"], 1)
        a0 = ac_data["asymmetric_list"][0]
        self.assertIn("en_first", a0)
        self.assertIn("cn_last", a0)
        self.assertIn("next_cn_first", a0)

        # 进度查询
        p_txt, p_err = self.tool("review_get_progress", project="rmc-book1")
        self.assertFalse(p_err, p_txt)
        self.assertTrue(json.loads(p_txt)["complete"])

    def test_04_multi_rule_replace_quotes_and_paragraph_align(self):
        # v2.1.0 多章 file_patches 一次修改两章标题
        fp_txt, fp_err = self.tool(
            "review_patch_blocks",
            project="rmc-book1",
            file_patches={
                "ch1.md": {"1": {"title_zh": "第一章 初程"}},
                "ch2.md": {"1": {"title_zh": "第二章 艾丽丝归来"}},
            },
            worker="W1",
        )
        self.assertFalse(fp_err, fp_txt)
        fp_data = json.loads(fp_txt)
        self.assertEqual(fp_data["files_patched"], 2)
        self.assertEqual(fp_data["total_patched_count"], 2)

        # 多规则批量替换
        r_txt, r_err = self.tool(
            "review_replace_in_book",
            project="rmc-book1",
            rules=[{"old": "艾丽丝", "new": "爱丽丝"}, {"old": "一只猫", "new": "一只黑猫"}],
            dry_run=False,
            worker="W1",
        )
        self.assertFalse(r_err, r_txt)
        r = json.loads(r_txt)
        self.assertEqual(r["total_replacements"], 4)

        # 引号统一
        u_txt, u_err = self.tool("review_unify_quotes", project="rmc-book1", style="corner", dry_run=False, worker="W1")
        self.assertFalse(u_err, u_txt)
        self.assertEqual(json.loads(u_txt)["blocks_changed"], 1)
        ch1 = _read(os.path.join(self.root, "翻译项目", "rmc-book1", "译文", "ch1.zh-CN.md"))
        self.assertIn("「你好，」她说。", ch1)
        self.assertIn("“Hello,” she said.", ch1)  # 原文不变

        # 存在段落不对称时结案必须被拦截
        good_rep = """# 审核报告：《测试书一》

**审校日期**: 2026-12-05
**质量等级：A 优秀**
**一句话结论：全书 2 章 100% 通读并修订完毕，A/B/C 级问题归零。**
"""
        self.tool("review_update_docs", project="rmc-book1", report_content=good_rep,
                  glossary_entries=[{"en": "London", "zh": "伦敦", "note": "地名"}], worker="W1")
        fin_txt, fin_err = self.tool(
            "review_finish_book", project="rmc-book1", rebuild_epub=False, refresh_board=False, worker="W1"
        )
        self.assertTrue(fin_err)
        self.assertIn("段落不对称", fin_txt)

        # DP 段落对齐修复
        a_txt, a_err = self.tool("review_align_paragraphs", project="rmc-book1", mode="merge_extra", dry_run=False, worker="W1")
        self.assertFalse(a_err, a_txt)
        self.assertEqual(json.loads(a_txt)["merged_blocks"], 1)

        # 跨块搬运测试（往返一次确保无损）
        m_txt, m_err = self.tool(
            "review_move_across_blocks", project="rmc-book1", file="ch1.md",
            from_block=1, to_block=2, text="「你好，」她说。", position="prepend", worker="W1"
        )
        self.assertFalse(m_err, m_txt)
        m2_txt, m2_err = self.tool(
            "review_move_across_blocks", project="rmc-book1", file="ch1.md",
            from_block=2, to_block=1, text="「你好，」她说。", position="append", worker="W1"
        )
        self.assertFalse(m2_err, m2_txt)
        # 重新合并回 1 段
        self.tool("review_align_paragraphs", project="rmc-book1", mode="merge_extra", dry_run=False, worker="W1")

    def test_05_finish_book_end_to_end(self):
        fin_txt, fin_err = self.tool(
            "review_finish_book",
            project="rmc-book1",
            grade="A",
            rebuild_epub=False,
            refresh_board=False,
            worker="W1",
        )
        self.assertFalse(fin_err, fin_txt)
        fin = json.loads(fin_txt)
        self.assertEqual(fin["status"], "FINISHED")
        self.assertTrue(fin["para_aligned"])
        self.assertEqual(fin["read_coverage_pct"], 100.0)
        self.assertFalse(os.path.isfile(os.path.join(self.root, "翻译项目", "rmc-book1", "校审认领.md")))
        todo = _read(os.path.join(self.root, "校审待办.md"))
        self.assertIn("- [x] **001｜`rmc-book1`**", todo)
        gloss = _read(os.path.join(self.root, "翻译项目", "rmc-book1", "术语表.md"))
        self.assertIn("| London | 伦敦 | 地名 |", gloss)


if __name__ == "__main__":
    unittest.main()
