#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_review_mcp.py — review_mcp.py 的端到端回归测试（纯标准库 unittest）。

在临时沙箱目录里复刻最小仓库结构，通过 stdio JSON-RPC 驱动真实的 review_mcp.py 进程，
验证认领互斥、预检简报、分页读取、跨章检索、块级精准修订（保证英文原文零改动）、
安全批量替换、报告字段校验及结案勾选闭环。不触碰真实 翻译项目/ 与 校审待办.md。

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

        # 构造 2 本测试书 + 校审待办.md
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
        _write(os.path.join(b1, "原文", "ch1.md"), "# Chapter 1\n\nAlice went to London in 1895.\n\n## Part II\n\nAlice saw a cat.\n")
        _write(os.path.join(b1, "原文", "ch2.md"), "# Chapter 2\n\nAlice returned home.\n")
        _write(os.path.join(b1, "译文", "ch1.zh-CN.md"), """# Chapter 1 / 第一章

===Original===

Alice went to London in 1895.

===Chinese===

艾丽丝在 1895 年去了伦敦。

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

    def test_01_tools_list(self):
        tools = self.rpc("tools/list")["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], [
            "review_claim_book", "review_begin", "review_get_blocks", "review_search_book",
            "review_patch_blocks", "review_replace_in_book", "review_update_docs", "review_finish_book",
        ])

    def test_02_claim_and_worker_exclusivity(self):
        txt, err = self.tool("review_claim_book", worker="W1")
        self.assertFalse(err, txt)
        data = json.loads(txt)
        self.assertEqual(data["claimed"], "rmc-book1")
        self.assertTrue(data["has_existing_report"])

        # 另一 worker 自动跳过已锁定的 rmc-book1，认领 rmc-book2
        txt2, err2 = self.tool("review_claim_book", worker="W2")
        self.assertFalse(err2, txt2)
        self.assertEqual(json.loads(txt2)["claimed"], "rmc-book2")

        # 另一 worker 显式认领 rmc-book1 应被拒绝
        txt3, err3 = self.tool("review_claim_book", project="rmc-book1", worker="W2")
        self.assertTrue(err3)
        self.assertIn("不可认领", txt3)

    def test_03_begin_and_get_blocks_and_search(self):
        txt, err = self.tool("review_begin", project="rmc-book1", worker="W1")
        self.assertFalse(err, txt)
        info = json.loads(txt)
        self.assertEqual(info["chapters_count"], 2)
        self.assertEqual(info["struct_failures"], [])
        self.assertIn("Alice", info["glossary"])
        self.assertIn("人名异译", info["existing_report"])

        # 分页取块
        b_txt, b_err = self.tool("review_get_blocks", project="rmc-book1", file="ch1.md", start_block=1, max_blocks=1, worker="W1")
        self.assertFalse(b_err, b_txt)
        b_data = json.loads(b_txt)
        self.assertEqual(b_data["total_blocks"], 2)
        self.assertEqual(b_data["next_start_block"], 2)
        self.assertEqual(b_data["blocks"][0]["title_en"], "Chapter 1")
        self.assertEqual(b_data["blocks"][0]["title_zh"], "第一章")

        # 跨章检索
        s_txt, s_err = self.tool("review_search_book", project="rmc-book1", query="艾丽丝", scope="chinese", worker="W1")
        self.assertFalse(s_err, s_txt)
        s_data = json.loads(s_txt)
        self.assertEqual(s_data["total_matches"], 2)

    def test_04_replace_in_book_and_patch_preserve_original(self):
        # 先 dry_run
        d_txt, d_err = self.tool("review_replace_in_book", project="rmc-book1", old_text="艾丽丝", new_text="爱丽丝", dry_run=True, worker="W1")
        self.assertFalse(d_err, d_txt)
        d_data = json.loads(d_txt)
        self.assertTrue(d_data["dry_run"])
        self.assertEqual(d_data["total_replacements"], 3)  # ch1 正文1 + ch2 标题1 + ch2 正文1

        # 执行替换
        r_txt, r_err = self.tool("review_replace_in_book", project="rmc-book1", old_text="艾丽丝", new_text="爱丽丝", dry_run=False, worker="W1")
        self.assertFalse(r_err, r_txt)
        self.assertEqual(json.loads(r_txt)["total_replacements"], 3)

        ch2 = _read(os.path.join(self.root, "翻译项目", "rmc-book1", "译文", "ch2.zh-CN.md"))
        self.assertIn("# Chapter 2 / 爱丽丝归来", ch2)
        self.assertIn("Alice returned home.", ch2)  # 原文完全不变
        self.assertIn("爱丽丝回到家中。", ch2)

        # 单块修订 + 标题修订
        p_txt, p_err = self.tool(
            "review_patch_blocks",
            project="rmc-book1",
            file="ch1.zh-CN.md",
            patches={"2": {"chinese": "爱丽丝看见了一只猫。", "title_zh": "第二部分"}},
            worker="W1",
        )
        self.assertFalse(p_err, p_txt)
        self.assertEqual(json.loads(p_txt)["status"], "PASS")
        ch1 = _read(os.path.join(self.root, "翻译项目", "rmc-book1", "译文", "ch1.zh-CN.md"))
        self.assertIn("Alice saw a cat.", ch1)
        self.assertIn("## Part II / 第二部分", ch1)
        self.assertIn("爱丽丝看见了一只猫。", ch1)

    def test_05_update_docs_and_finish_book(self):
        # 缺必需字段应被拒
        bad_txt, bad_err = self.tool("review_update_docs", project="rmc-book1", report_content="# 审核报告\n无元信息", worker="W1")
        self.assertTrue(bad_err)
        self.assertIn("必需字段", bad_txt)

        # 合法报告写入
        good_rep = """# 审核报告：《测试书一》

**审校日期**: 2026-12-01
**质量等级：A 优秀**
**一句话结论：全书 2 章复核完毕，已将旧报告指出的 3 处人名异译统一修订为爱丽丝，A/B/C 级问题均归零。**
"""
        ok_txt, ok_err = self.tool("review_update_docs", project="rmc-book1", report_content=good_rep, worker="W1")
        self.assertFalse(ok_err, ok_txt)

        # 结案（沙箱无 pandoc/refresh，关闭 rebuild_epub 与 refresh_board）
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
        self.assertEqual(fin["chapters_verified"], 2)

        # 锁已清除，待办已勾选
        self.assertFalse(os.path.isfile(os.path.join(self.root, "翻译项目", "rmc-book1", "校审认领.md")))
        todo = _read(os.path.join(self.root, "校审待办.md"))
        self.assertIn("- [x] **001｜`rmc-book1`**", todo)
        self.assertIn("定级 A", todo)


if __name__ == "__main__":
    unittest.main()
