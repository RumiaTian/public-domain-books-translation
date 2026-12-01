#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_translate_mcp.py — translate_mcp.py 的回归测试（仅标准库 unittest）。

在临时目录里按仓库结构搭一个最小沙箱：复制 translate_mcp.py、check_bilingual.py 和一份领域配置，
再人工构造几个翻译项目；用 stdio JSON-RPC 驱动真实的 MCP 服务进程，断言各工具的返回与落盘结果。
不读写真实的 翻译项目/ 目录（队列锁文件落在 ~/.translate_mcp_locks，项目名带 tmc- 前缀）。

用法: python mcp/test_translate_mcp.py [-v]
"""
import csv
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SERVER = os.path.join(HERE, "translate_mcp.py")
CHECKER = os.path.join(ROOT, "scripts", "check_bilingual.py")
DOMAIN = os.path.join(ROOT, "prompts", "领域配置", "小说文学.md")

_spec = importlib.util.spec_from_file_location("translate_mcp_under_test", SERVER)
tm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tm)


# ---------- 纯函数：术语表解析 ----------

_open = open


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


class TestGlossaryParse(unittest.TestCase):
    def _parse(self, text):
        p = os.path.join(self.tmp, "术语表.md")
        _write(p, text)
        return tm._parse_glossary(p)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tmc_gloss_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_count_column_is_not_a_translation(self):
        defs, cands = self._parse("""# 术语表

## 定名术语（硬约束）

| 原文 | 译法 | 备注 |
|------|------|------|
| Lizzie Eustace | 莉齐·尤斯塔斯 | 女主 |
| Fawn | 132 | 旧版脏数据：次数落在译法列 |

## 候选专有名词（自动提取，译时定夺后回填上表）

| 原文 | 出现次数 |
|------|------|
| Vance | 225 |
| Vance's | 13 |
| I'll | 16 |
""")
        self.assertEqual(defs, {"Lizzie Eustace": "莉齐·尤斯塔斯"})
        self.assertEqual(cands, {"Vance": 238, "Fawn": 132, "I'll": 16})  # 旧版脏数据与候选一并归为待定名；所有格并回本体

    def test_three_column_candidate_table_with_some_named(self):
        defs, cands = self._parse("""## 候选专名（自动提取·待定名）

| 源词 | 出现次数 | 定名 |
|------|------|------|
| Greystock | 23 | 格雷斯托克 |
| Portray | 14 |  |
| Lucinda | 9 | （待定名） |
""")
        self.assertEqual(defs, {"Greystock": "格雷斯托克"})
        self.assertEqual(cands, {"Portray": 14, "Lucinda": 9})

    def test_reversed_and_odd_column_orders(self):
        defs, cands = self._parse("""## 译名表

| 译名 | 原文 | 说明 |
|------|------|------|
| 坎特里普 | Camperdown | 律师 |

## 其他

| 原文 | - | 中文 |
|------|------|------|
| Eustace Diamonds |  | 尤斯塔斯钻石 |

| English | 中文 | 类型 |
|------|------|------|
| Boodle | 布德尔 | 人物 |
""")
        self.assertEqual(defs, {"Camperdown": "坎特里普", "Eustace Diamonds": "尤斯塔斯钻石", "Boodle": "布德尔"})
        self.assertEqual(cands, {})

    def test_placeholders_are_not_definitions(self):
        defs, cands = self._parse("""## 定名术语（硬约束）

| 原文 | 译法 | 备注 |
|------|------|------|
| Violet? no— | （弃用占位） |  |
| Kaiser | 暂定 |  |
""")
        self.assertEqual(defs, {})
        self.assertEqual(cands, {"Violet? no": 0, "Kaiser": 0})  # 占位译法 = 尚未定名


# ---------- 纯函数：前文定名挖掘 ----------

class TestNameMining(unittest.TestCase):
    def test_candidates_strip_leading_context(self):
        # 标注左侧粘着前文：逐个去字生成候选（可能仍带 1~2 个字的前文，最终取哪个由出现率决定）
        self.assertEqual(tm._name_candidates("她们全都相信福恩勋爵", "Lord Fawn"), ["信福恩勋爵", "福恩勋爵"])
        self.assertEqual(tm._name_candidates("麦克诺尔蒂小姐", "Miss Macnulty"),
                         ["麦克诺尔蒂小姐", "克诺尔蒂小姐", "诺尔蒂小姐", "尔蒂小姐"])  # 「小姐」本身不是候选

    def test_candidates_reject_bare_titles_and_odd_shapes(self):
        self.assertEqual(tm._name_candidates("夫人", "Lady Eustace"), [])
        self.assertEqual(tm._name_candidates("小小的莉齐·尤斯塔斯", "Lizzie Eustace"), ["莉齐·尤斯塔斯"])
        self.assertEqual(tm._name_candidates("竟敢踢教会", "Church"), ["敢踢教会", "踢教会", "教会"])  # 取「教会」由出现率决定
        self.assertEqual(tm._name_candidates("沃尔夫从厄克特", "Urquhart"), ["夫从厄克特", "厄克特", "克特"])

    def test_full_forms_find_both_spellings(self):
        zhs = ["麦克纳尔蒂小姐来了", "麦克诺尔蒂小姐走了", "她们同麦克纳尔蒂小姐说话", "麦克纳尔蒂小姐和麦克诺尔蒂小姐都在"]
        forms = tm._full_forms(zhs, "尔蒂小姐", 6)
        self.assertEqual([f[0] for f in forms], ["麦克纳尔蒂小姐", "麦克诺尔蒂小姐"])
        self.assertEqual(forms[0][1], 3)

    def test_full_forms_drop_fragments_and_context_extensions(self):
        forms = tm._full_forms(["抵达开罗", "开罗", "开罗", "开罗"], "开罗", 4)
        self.assertEqual(forms, [("开罗", 4)])


# ---------- 纯函数：双语文件解析 ----------

class TestBilingualParser(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tmc_parse_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _pairs(self, text):
        p = os.path.join(self.tmp, "x.zh-CN.md")
        _write(p, text)
        return tm._parse_existing_pairs(p)

    def test_legacy_glued_heading_is_not_part_of_chinese(self):
        pairs, titles = self._pairs("""## Chapter One / 第一章

===Original===

p1

===Chinese===

译一

## Part I / 第一部

## Part I / 第一部

===Original===

p2

===Chinese===

译二
""")
        self.assertEqual(pairs, [("p1", "译一"), ("p2", "译二")])
        self.assertEqual(titles, ["第一章", "第一部"])

    def test_bare_heading_means_missing_title_and_stays_aligned(self):
        pairs, titles = self._pairs("""## Chapter One / 第一章

===Original===

p1

===Chinese===

译一

## Part I

===Original===

p2

===Chinese===

译二

## Part II / 第二部

===Original===

p3

===Chinese===

译三
""")
        self.assertEqual(pairs, [("p1", "译一"), ("p2", "译二"), ("p3", "译三")])
        self.assertEqual(titles, ["第一章", "", "第二部"])

    def test_hash_line_inside_translation_is_kept(self):
        pairs, titles = self._pairs("""## T / 标

===Original===

p1

===Chinese===

译一

# 1 不是标题

译二
""")
        self.assertEqual(pairs, [("p1", "译一\n\n# 1 不是标题\n\n译二")])
        self.assertEqual(titles, ["标"])


# ---------- stdio 协议级：真实服务进程 + 沙箱项目 ----------

def _para(tag, n=600):
    base = f"Lord Fawn said that the matter was settled {tag}, and Miss Macnulty agreed with him before Camperdown arrived at Fawn Court. "
    return (base * 40)[:n]


def _book(root, name, chapters, queue=None):
    d = os.path.join(root, "翻译项目", name)
    for fname, text in chapters.items():
        _write(os.path.join(d, "原文", fname), text)
    _write(os.path.join(d, "项目说明.md"), "# 项目说明\n\n领域配置：prompts/领域配置/小说文学.md\n")
    rows = queue if queue is not None else [[f, "1.0", "todo"] for f in chapters]
    _write(os.path.join(d, "translation_queue.csv"),
           "file,size_kb,status\n" + "".join(",".join(r) + "\n" for r in rows))


class TestServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp(prefix="tmc_sandbox_")
        mcp = os.path.join(cls.root, "mcp")
        _write(os.path.join(mcp, "translate_mcp.py"), _read(SERVER))
        _write(os.path.join(cls.root, "scripts", "check_bilingual.py"), _read(CHECKER))
        _write(os.path.join(cls.root, "prompts", "领域配置", "小说文学.md"), _read(DOMAIN))
        _write(os.path.join(mcp, "拦截清单.txt"), "tmc-c\n")
        _write(os.path.join(mcp, "分区覆盖.csv"), "tmc-a,1\ntmc-b,1\ntmc-c,1\ntmc-x,2\ntmc-budget,1\ntmc-d,1\ntmc-e,1\n"
               + "tmc-page,3\ntmc-storm,3\ntmc-burst,3\ntmc-ghost,3\n")

        ch1 = "# Chapter One\n\n" + _para("one") + "\n\n## Part I\n\n" + _para("two") + "\n\n" + _para("three") + "\n\n## Part II\n\n" + _para("four")
        ch2 = "# Chapter Two\n\n" + "\n\n".join(_para(f"p{i}") for i in range(12))
        ch3 = "# Chapter Three\n\n" + _para("five")
        ch4 = ("# Chapter Four\n\n" + "Lizzie Eustace met Vance at Portray with Lord Fawn and Miss Macnulty; Camperdown watched. " * 12
               + "\n\n" + _para("six"))
        _write(os.path.join(cls.root, "翻译项目", "tmc-a", "术语表.md"), """# 术语表（《测试书》）

## 翻译策略

- 人名用通行音译，首现标「中文（English）」。

## 定名术语（硬约束）

| 原文 | 译法 | 备注 |
|------|------|------|
| Lizzie Eustace | 莉齐·尤斯塔斯 | 女主 |
| Fawn | 132 | 旧版脏数据 |

## 候选专有名词（自动提取，译时定夺后回填上表）

| 原文 | 出现次数 |
|------|------|
| Vance | 225 |
| I'll | 16 |

| 源词 | 出现次数 | 定名 |
|------|------|------|
| Greystock | 23 | 格雷斯托克 |
| Portray | 14 |  |

| 译名 | 原文 | 说明 |
|------|------|------|
| 坎特里普 | Camperdown | 律师 |
""")
        _book(cls.root, "tmc-a", {"ch1.md": ch1, "ch2.md": ch2, "ch3.md": ch3, "ch4.md": ch4})
        _book(cls.root, "tmc-b", {"b1.md": "# B One\n\nHello there.\n\n## B Two\n\nGoodbye now.", "b2.md": "# B Three\n\nThird."})
        _book(cls.root, "tmc-c", {"c1.md": "# C\n\nBlocked."})
        _book(cls.root, "tmc-d", {"d1.md": "# D One\n\nDee one."})
        _book(cls.root, "tmc-e", {"e1.md": "# E One\n\nEe one."})
        _book(cls.root, "tmc-x", {"x1.md": "# X One\n\nEx one.", "x2.md": "# X Two\n\nEx two."},
              queue=[["ghost.md", "10.0", "todo"], ["x1.md", "5.0", "todo"], ["x2.md", "5.0", "doing"]])
        big = "Big paragraph. " * 4200  # ~60K 字符
        _book(cls.root, "tmc-budget", {"big1.md": big, "big2.md": big, "big3.md": big})
        # 44 段、每段约 1.5K 字符的长章（~64K 字符）：超过客户端 50KB 结果上限，必须分页
        page = "# Page One\n\n" + "\n\n".join(
            " ".join(f"Paragraph {i} sentence {j} carries a few plain words for the paging test." for j in range(22)) for i in range(44))
        _book(cls.root, "tmc-page", {"p1.md": page, "p2.md": "# Page Two\n\nShort."})
        _book(cls.root, "tmc-storm", {"s1.md": "# S One\n\n" + "\n\n".join(_para(f"s{i}", 2000) for i in range(3))})
        _book(cls.root, "tmc-burst", {f"u{i}.md": f"# U {i}\n\nParagraph {i}." for i in range(1, 7)})
        _book(cls.root, "tmc-ghost", {"g1.md": "# G One\n\nParagraph.", "g2.md": "# G Two\n\nParagraph."})

        env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        cls.proc = subprocess.Popen([sys.executable, os.path.join(mcp, "translate_mcp.py")],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    env=env, text=True, encoding="utf-8")
        cls.seq = 0
        cls.rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                               "clientInfo": {"name": "test", "version": "0"}})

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

    # -- helpers --
    def proj(self, name):
        return os.path.join(self.root, "翻译项目", name)

    def queue(self, name):
        with closing(_open(os.path.join(self.proj(name), "translation_queue.csv"))) as f:
            return {r[0]: r[2] for r in csv.reader(f) if r and r[0] != "file"}

    def zh(self, name, fname):
        return _read(os.path.join(self.proj(name), "译文", fname[:-3] + ".zh-CN.md"))

    def headings(self, name, fname):
        return [l for l in self.zh(name, fname).split("\n") if l.startswith("#")]

    # -- tests (按编号顺序执行，共用一个服务进程的状态) --
    def test_01_tools_list(self):
        tools = self.rpc("tools/list")["result"]["tools"]
        self.assertEqual([t["name"] for t in tools],
                         ["batch_begin", "claim_task", "claim_and_load", "context_pack", "get_blocks", "submit_translation"])
        for t in tools:
            self.assertIn("worker", t["inputSchema"]["properties"], t["name"])

    def test_02_unknown_tool_is_an_error(self):
        text, err = self.tool("no_such_tool")
        self.assertTrue(err)
        self.assertIn("未知工具", text)

    def test_03_batch_begin_lists_candidates(self):
        text, err = self.tool("batch_begin", batch_id=1, worker="A")
        self.assertFalse(err)
        self.assertIn("tmc-a", text)
        self.assertNotIn("| tmc-x", text)      # 别的批次
        self.assertNotIn("| tmc-c", text)      # 拦截清单
        self.assertIn("内容拦截回避 1 本", text)
        self.assertRegex(text, r"\[建议首选\] tmc-\w+ —— 调用 claim_and_load\(\"tmc-\w+\", worker=\"A\"\)")

    def test_04_glossary_counts_are_not_translations(self):
        text, err = self.tool("context_pack", project="tmc-a", file="ch4.md", worker="A")
        self.assertFalse(err)
        self.assertIn("- Lizzie Eustace → 莉齐·尤斯塔斯", text)
        self.assertIn("- Camperdown → 坎特里普", text)                      # 倒序表
        self.assertIn("Vance（全书 225 次）", text)                         # 候选待定名
        self.assertIn("Portray（全书 14 次）", text)
        self.assertNotIn("I'll", text)
        self.assertNotRegex(text, r"→ \d+(\s|$)")                          # 旧版会把次数当译法
        self.assertNotIn("【前文定名", text)                                 # 还没有任何译文

    def test_05_claim_and_book_exclusivity(self):
        text, err = self.tool("claim_and_load", project="tmc-a", worker="A")
        self.assertFalse(err)
        info = json.loads(text)
        self.assertEqual(info["claimed"], "ch1.md")
        self.assertEqual(info["todo_left"], 3)
        self.assertGreater(info["budget"]["ctx_est"], 0)
        self.assertIn("【领域配置·摘要】", info["context_pack"])
        self.assertEqual(info["blocks"]["remaining_blocks"], [1, 2, 3])
        self.assertTrue(all(b["text"] for b in info["blocks"]["blocks"]))
        # 同一进程的另一个 worker 不能进同一本书；自己可以接着认领下一章；别的书不受影响
        text, err = self.tool("claim_task", project="tmc-a", worker="B")
        self.assertTrue(err)
        self.assertIn("另一 worker「A」", text)
        text, err = self.tool("claim_task", project="tmc-a", worker="A")
        self.assertFalse(err)
        self.assertEqual(json.loads(text)["claimed"], "ch2.md")
        text, err = self.tool("claim_task", project="tmc-b", worker="B")
        self.assertFalse(err)
        self.assertEqual(json.loads(text)["claimed"], "b1.md")
        with open(os.path.join(self.proj("tmc-a"), "认领.md"), encoding="utf-8") as f:
            self.assertIn(" A |", f.readline())

    def test_06_multi_heading_submit_and_idempotent_resubmit(self):
        blocks = {str(i): {"chinese": f"译文{i}。", **({"title_zh": t} if t else {})}
                  for i, t in ((1, "第一章"), (2, "第一部"), (3, "第二部"))}
        text, err = self.tool("submit_translation", project="tmc-a", file="ch1.md", blocks=blocks, worker="A")
        self.assertFalse(err)
        self.assertTrue(text.startswith("PASS"), text)
        self.assertEqual(self.headings("tmc-a", "ch1.md"), ["# Chapter One / 第一章", "## Part I / 第一部", "## Part II / 第二部"])
        self.assertEqual(self.queue("tmc-a")["ch1.md"], "done")
        text, err = self.tool("submit_translation", project="tmc-a", file="ch1.md", blocks=blocks, worker="A")
        self.assertTrue(text.startswith("PASS"), text)
        self.assertEqual(len(self.headings("tmc-a", "ch1.md")), 3)        # 重交不产生重复标题

    def test_07_partial_then_remaining_only_continuation(self):
        blocks = json.loads(self.tool("get_blocks", project="tmc-a", file="ch2.md", worker="A")[0])
        self.assertEqual(len(blocks["blocks"]), 4)
        first = {"1": {"chinese": "二·一。", "title_zh": "第二章"}, "2": {"chinese": "二·二。"}}
        text, err = self.tool("submit_translation", project="tmc-a", file="ch2.md", blocks=first, worker="A")
        self.assertFalse(err)
        self.assertTrue(text.startswith("PARTIAL:"), text)
        self.assertIn("只放剩余块号", text)
        self.assertEqual(self.queue("tmc-a")["ch2.md"], "doing")
        again = json.loads(self.tool("get_blocks", project="tmc-a", file="ch2.md", worker="A")[0])
        self.assertEqual(again["translated_blocks"], 2)
        self.assertEqual(again["remaining_blocks"], [3, 4])
        self.assertEqual([b["i"] for b in again["blocks"]], [3, 4])                  # 已译块连条目都不回传
        self.assertTrue(all(b["text"] for b in again["blocks"]))
        text, err = self.tool("submit_translation", project="tmc-a", file="ch2.md",
                              blocks={"3": {"chinese": "二·三。"}, "4": {"chinese": "二·四。"}}, worker="A")
        self.assertTrue(text.startswith("PASS"), text)                      # 续译不必重发已落盘块的标题
        self.assertEqual(self.headings("tmc-a", "ch2.md"), ["# Chapter Two / 第二章"])
        self.assertEqual(self.queue("tmc-a")["ch2.md"], "done")

    def test_08_missing_title_patch_flow(self):
        # 标签 A 在前序用例里累计的调用会把估算上下文推到上限：按接班流程先 batch_begin 清零（认领锁已随收尾释放）
        text, err = self.tool("claim_and_load", project="tmc-a", worker="A")
        if text.startswith("【配额收尾】"):
            self.tool("batch_begin", batch_id=1, worker="A")
            text, err = self.tool("claim_and_load", project="tmc-a", worker="A")
        self.assertEqual(json.loads(text)["claimed"], "ch3.md")
        text, err = self.tool("submit_translation", project="tmc-a", file="ch3.md",
                              blocks={"1": {"chinese": "三。"}}, worker="A")
        self.assertFalse(err)
        self.assertTrue(text.startswith("PARTIAL(缺标题)"), text)
        self.assertIn('"title_zh"', text)
        self.assertIn("# Chapter Three\n", self.zh("tmc-a", "ch3.md"))    # 裸标题：不会被校验器放过
        self.assertNotIn("Chapter Three /", self.zh("tmc-a", "ch3.md"))
        self.assertEqual(self.queue("tmc-a")["ch3.md"], "doing")
        gb = json.loads(self.tool("get_blocks", project="tmc-a", file="ch3.md", worker="A")[0])
        self.assertEqual(gb["missing_titles"], [1])
        self.assertEqual(gb["remaining_blocks"], [])
        text, err = self.tool("submit_translation", project="tmc-a", file="ch3.md",
                              blocks={"1": {"title_zh": "第三章"}}, worker="A")
        self.assertTrue(text.startswith("PASS"), text)                      # 只补标题，不重发正文
        self.assertEqual(self.headings("tmc-a", "ch3.md"), ["# Chapter Three / 第三章"])
        self.assertIn("三。", self.zh("tmc-a", "ch3.md"))
        # 多标题章节只缺其中一个标题
        text, err = self.tool("submit_translation", project="tmc-b", file="b1.md",
                              blocks={"1": {"chinese": "乙一。", "title_zh": "乙之一"}, "2": {"chinese": "乙二。"}}, worker="B")
        self.assertTrue(text.startswith("PARTIAL(缺标题)"), text)
        self.assertIn("[2]", text)
        self.assertEqual(self.headings("tmc-b", "b1.md"), ["# B One / 乙之一", "## B Two"])
        text, err = self.tool("submit_translation", project="tmc-b", file="b1.md",
                              blocks={"2": {"title_zh": "乙之二"}}, worker="B")
        self.assertTrue(text.startswith("PASS"), text)
        self.assertEqual(self.headings("tmc-b", "b1.md"), ["# B One / 乙之一", "## B Two / 乙之二"])

    def test_09_learned_names_from_annotations(self):
        # ch1–ch3 已由上面的测试写入译文……这里改写它们：加入首现标注与两种写法
        spec = [
            ("ch1.md", {"1": "福恩勋爵（Lord Fawn）说此事已定。", "2": "她们全都相信福恩勋爵（Lord Fawn），麦克纳尔蒂小姐（Miss Macnulty）也同意。", "3": "福恩勋爵点头，麦克纳尔蒂小姐离开。"},
             {"1": "第一章", "2": "第一部", "3": "第二部"}),
            ("ch2.md", {"1": "福恩勋爵与麦克纳尔蒂小姐同行。", "2": "麦克诺尔蒂小姐（Miss Macnulty）到了。", "3": "福恩勋爵沉默。麦克诺尔蒂小姐亦然。", "4": "麦克诺尔蒂小姐告辞，福恩勋爵相送。"},
             {"1": "第二章"}),
            ("ch3.md", {"1": "福恩勋爵（Lord Fawn）留步，麦克纳尔蒂小姐（Miss Macnulty）回望。"}, {"1": "第三章"}),
        ]
        for fname, zhs, titles in spec:
            blocks = {k: {"chinese": v, **({"title_zh": titles[k]} if k in titles else {})} for k, v in zhs.items()}
            text, err = self.tool("submit_translation", project="tmc-a", file=fname, blocks=blocks, worker="A")
            self.assertTrue(text.startswith("PASS"), (fname, text))
        text, err = self.tool("context_pack", project="tmc-a", file="ch4.md", worker="A")
        self.assertFalse(err)
        self.assertIn("【前文定名·本章命中 2 条】", text)
        self.assertRegex(text, r"- Lord Fawn → 福恩勋爵（前文 7/8 块沿用）")
        self.assertRegex(text, r"- Miss Macnulty → 麦克纳尔蒂小姐（前文 4/8 块沿用；⚠ 另有异译「麦克诺尔蒂小姐」3 块，统一用前者）")
        self.assertNotIn(" → 她们全都相信", text)

    def test_10_batch_begin_queues_missing_title_for_repair(self):
        # b2 全文已译但标题未合并：留在重试队列（不被回填 done，也不归入「待下轮回收」）
        _write(os.path.join(self.proj("tmc-b"), "译文", "b2.zh-CN.md"), "# B Three\n\n===Original===\n\nThird.\n\n===Chinese===\n\n丙。\n")
        _write(os.path.join(self.proj("tmc-b"), "translation_queue.csv"), "file,size_kb,status\nb1.md,1.0,done\nb2.md,1.0,doing\n")
        lock = os.path.join(self.proj("tmc-b"), "认领.md")
        os.utime(lock, (time.time() - 5 * 3600,) * 2)                      # 持有者已死：锁龄拨过活跃宽限
        text, err = self.tool("batch_begin", batch_id=1, worker="B")
        self.assertIn("缺标题 1 章", text)
        self.assertIn("tmc-b/b2.md(缺标题:块[1])", text)
        self.assertEqual(self.queue("tmc-b")["b2.md"], "doing")

    def test_11_claim_skips_rows_without_source(self):
        text, err = self.tool("batch_begin", batch_id=2, worker="X")
        self.assertIn("tmc-x/x2.md", text)                                   # doing 且无译文 → 整章重投
        for expect in ("x1.md", "x2.md"):
            text, err = self.tool("claim_task", project="tmc-x", worker="X")
            self.assertEqual(json.loads(text)["claimed"], expect)
        text, err = self.tool("claim_task", project="tmc-x", worker="X")
        self.assertFalse(err)
        self.assertIn("无 todo 章节", text)
        self.assertIn("已跳过 1 个原文缺失的队列行", text)

    def test_12_worker_budget_stops_then_resets_on_batch_begin(self):
        text, err = self.tool("claim_and_load", project="tmc-budget", worker="W")
        self.assertEqual(json.loads(text)["claimed"], "big1.md")
        for fname in ("big1.md", "big2.md", "big3.md", "big1.md"):   # 每次载入的结果都计入估算上下文
            self.tool("get_blocks", project="tmc-budget", file=fname, worker="W")
        text, err = self.tool("claim_and_load", project="tmc-budget", worker="W")  # 再装一章将超过上限
        self.assertFalse(err)
        self.assertTrue(text.startswith("【配额收尾】"), text)
        self.assertIn("容量收尾需重派", text)
        self.assertIn("tmc-budget", text)
        self.assertEqual(self.queue("tmc-budget")["big2.md"], "todo")
        self.assertFalse(os.path.isfile(os.path.join(self.proj("tmc-budget"), "认领.md")))   # 认领锁已随收尾释放
        text, err = self.tool("batch_begin", batch_id=1, worker="W")          # 接班 worker 的入口：预算清零
        self.assertIn("整章重投 1 章", text)                                    # 载入过但未译的一章回到重试队列
        text, err = self.tool("claim_and_load", project="tmc-budget", worker="W")
        self.assertEqual(json.loads(text)["claimed"], "big1.md")

    def test_13_storm_guard(self):
        for _ in range(tm.INVALID_WINDOW_N - 1):
            text, err = self.tool("claim_task", project="tmc-nope", worker="S")
            self.assertTrue(err)
            self.assertIn("项目不存在", text)
        text, err = self.tool("claim_task", project="tmc-nope", worker="S")  # 第 10 次无效调用即熔断
        self.assertTrue(err)
        self.assertIn("工具调用风暴", text)
        self.assertIn("工具循环故障需重派", text)
        text, err = self.tool("claim_task", project="tmc-e", worker="S")     # 合法调用也被拦下，且没有被执行
        self.assertTrue(err)
        self.assertEqual(self.queue("tmc-e")["e1.md"], "todo")
        text, err = self.tool("claim_task", project="tmc-d", worker="T")     # 另一个 worker 不受影响
        self.assertEqual(json.loads(text)["claimed"], "d1.md")
        self.tool("batch_begin", batch_id=1, worker="S")                     # 接班 worker 可立即开工
        text, err = self.tool("claim_task", project="tmc-e", worker="S")
        self.assertEqual(json.loads(text)["claimed"], "e1.md")

    def test_14_blocklist_redirect_is_not_a_storm(self):
        for _ in range(tm.INVALID_WINDOW_N - 1):
            text, err = self.tool("claim_task", project="tmc-c", worker="R")
            self.assertIn("拦截清单", text)
            self.assertNotIn("工具调用风暴", text)
        text, err = self.tool("claim_task", project="tmc-nope", worker="R")  # 重定向不计入无效调用：再加 1 次真正的报错也不会熔断
        self.assertIn("项目不存在", text)

    def test_15_calls_without_worker_still_work(self):
        text, err = self.tool("batch_begin", batch_id=0, dry_run=True)
        self.assertFalse(err)
        self.assertIn("批次 0 续跑清单", text)
        text, err = self.tool("get_blocks", project="tmc-a", file="ch4.md")
        self.assertFalse(err)
        self.assertEqual(json.loads(text)["remaining_blocks"], [1])
        text, err = self.tool("submit_translation", project="tmc-a", file="ch4.md", blocks={})
        self.assertTrue(err)
        self.assertIn("非空对象", text)
        full = {"1": {"chinese": "四·一。", "title_zh": "第四章"}}
        text, err = self.tool("submit_translation", project="tmc-a", file="ch4.md", blocks=full)
        self.assertTrue(text.startswith("PASS"), text)
        self.assertIn("本书 todo 清零", text)
        self.assertFalse(os.path.isfile(os.path.join(self.proj("tmc-a"), "认领.md")))   # 整书收官清锁

    def test_16_results_respect_the_50kb_budget_and_page_blocks(self):
        text, err = self.tool("claim_and_load", project="tmc-page", worker="P")
        self.assertFalse(err)
        self.assertLessEqual(len(text.encode("utf-8")), tm.RESULT_SAFE_BYTES)       # 客户端对单个结果有 50KB 硬上限，超出即静默截断
        info = json.loads(text)
        bl = info["blocks"]
        self.assertGreaterEqual(len(bl["remaining_blocks"]), 30)
        self.assertTrue(bl["deferred_blocks"])                                        # 长章分页：本次只带一部分块的正文
        self.assertEqual([b["i"] for b in bl["blocks"]] + bl["deferred_blocks"], bl["remaining_blocks"])
        self.assertTrue(all(b["text"] for b in bl["blocks"]))
        self.assertIn("上限", bl["hint"])
        served = [b["i"] for b in bl["blocks"]]
        blocks = {str(i): {"chinese": f"页·{i}。", **({"title_zh": "第一页"} if i == 1 else {})} for i in served}
        text, err = self.tool("submit_translation", project="tmc-page", file="p1.md", blocks=blocks, worker="P")
        self.assertTrue(text.startswith("PARTIAL:"), text)
        self.assertNotIn("【配额收尾】", text)
        text, err = self.tool("get_blocks", project="tmc-page", file="p1.md", worker="P")   # 下一页从首个未译块开始
        self.assertLessEqual(len(text.encode("utf-8")), tm.RESULT_SAFE_BYTES)
        nxt = json.loads(text)
        self.assertEqual([b["i"] for b in nxt["blocks"]], bl["deferred_blocks"])
        self.assertEqual(nxt["translated_blocks"], len(served))
        self.assertNotIn("deferred_blocks", nxt)                                   # 剩余的这次都带上了

    def test_17_mid_chapter_rotation_and_resume(self):
        # 承接上一用例：P 的估算上下文已不小；每次只交 1 块，若干轮后在章中触发收尾轮换
        text, err = self.tool("claim_and_load", project="tmc-page", worker="P")
        info = json.loads(text)
        self.assertTrue(info["resumed"])                                            # 接管本书断点章，而不是另开一章
        self.assertEqual(info["claimed"], "p1.md")
        todo = [b["i"] for b in info["blocks"]["blocks"] if b["text"]]
        rotated = None
        for _ in range(12):
            text, err = self.tool("submit_translation", project="tmc-page", file="p1.md",
                                  blocks={str(todo.pop(0)): {"chinese": "续。"}}, worker="P")
            self.assertTrue(text.startswith("PARTIAL"), text)
            if "【配额收尾】" in text:
                rotated = text
                break
        self.assertIsNotNone(rotated, "章中轮换应在剩余块译完前触发")
        self.assertTrue(todo, "触发收尾时本章仍有未译块")
        self.assertIn("接班 worker 会从断点续译", rotated)
        self.assertEqual(self.queue("tmc-page")["p1.md"], "doing")
        self.assertFalse(os.path.isfile(os.path.join(self.proj("tmc-page"), "认领.md")))   # 锁已释放，接班者可直接接管
        # 接班 worker（同槽位标签）：预算清零后 claim_and_load 直接从断点续译，只带剩余块正文
        text, err = self.tool("batch_begin", batch_id=3, worker="P")
        self.assertIn("块级断点续译 1 章", text)
        text, err = self.tool("claim_and_load", project="tmc-page", worker="P")
        info = json.loads(text)
        self.assertTrue(info["resumed"])
        self.assertEqual([b["i"] for b in info["blocks"]["blocks"]], todo)
        self.assertTrue(all(b["text"] for b in info["blocks"]["blocks"]))

    def test_18_storm_guards_identical_and_burst_calls(self):
        full = json.loads(self.tool("get_blocks", project="tmc-storm", file="s1.md", worker="Z")[0])
        n = len(full["blocks"])
        self.assertGreaterEqual(n, 2)
        for _ in range(tm.BURST_SAME_N - 2):
            text, err = self.tool("get_blocks", project="tmc-storm", file="s1.md", worker="Z")   # 相同只读调用且无写入：不再重复返回
            self.assertFalse(err)
            self.assertEqual(text, tm._DUP_MSG)
        text, err = self.tool("get_blocks", project="tmc-storm", file="s1.md", worker="Z")        # 持续重复 → 熔断
        self.assertTrue(err)
        self.assertIn("工具调用风暴", text)
        text, err = self.tool("get_blocks", project="tmc-storm", file="s1.md", worker="Z")        # 同一失控响应里的后续调用只回短句
        self.assertTrue(err)
        self.assertEqual(text, tm._STORM_SHORT)
        self.tool("batch_begin", batch_id=3, worker="Z")                                             # 接班 worker 入口：清零
        self.assertEqual(len(json.loads(self.tool("get_blocks", project="tmc-storm", file="s1.md", worker="Z")[0])["blocks"]), n)
        text, err = self.tool("submit_translation", project="tmc-storm", file="s1.md",
                              blocks={"1": {"chinese": "一。", "title_zh": "第一节"}}, worker="Z")
        self.assertTrue(text.startswith("PARTIAL"), text)
        after = json.loads(self.tool("get_blocks", project="tmc-storm", file="s1.md", worker="Z")[0])   # 期间有写入：相同调用照常执行
        self.assertEqual(after["translated_blocks"], 1)
        self.assertEqual([b["i"] for b in after["blocks"]], list(range(2, n + 1)))
        for expect in ("u1.md", "u2.md", "u3.md"):                                                   # 认领连发：第 4 次相同认领被拒
            self.assertEqual(json.loads(self.tool("claim_and_load", project="tmc-burst", worker="Y")[0])["claimed"], expect)
        text, err = self.tool("claim_and_load", project="tmc-burst", worker="Y")
        self.assertTrue(err)
        self.assertIn("工具调用风暴", text)
        self.assertEqual(self.queue("tmc-burst")["u4.md"], "todo")

    def test_19_batch_begin_clears_ghost_lock_of_dead_worker(self):
        # worker 在两章之间死亡：没有 doing 残留可回收，只剩一把超过活跃宽限的 MCP 锁——不能让它把书挡在候选池外
        _write(os.path.join(self.proj("tmc-ghost"), "translation_queue.csv"), "file,size_kb,status\ng1.md,1.0,done\ng2.md,1.0,todo\n")
        lock = os.path.join(self.proj("tmc-ghost"), "认领.md")
        _write(lock, "translate-mcp deadbeef Z | 2026-12-01 07:47:08\n")
        os.utime(lock, (time.time() - 5 * 3600,) * 2)                      # 锁龄拨过活跃宽限：持有者已死
        text, err = self.tool("batch_begin", batch_id=0, dry_run=True)
        self.assertNotIn("| tmc-ghost", text)                               # 只读总览不动锁，也就不列为候选
        text, err = self.tool("batch_begin", batch_id=3, worker="G")
        self.assertFalse(os.path.isfile(lock))                              # 幽灵锁被清
        self.assertIn("| tmc-ghost", text)
        self.assertRegex(text, r"\[建议首选\] tmc-ghost —— 调用 claim_and_load\(\"tmc-ghost\", worker=\"G\"\)")


if __name__ == "__main__":
    unittest.main()
