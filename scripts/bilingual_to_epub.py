#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
bilingual_to_epub.py — 把双语对照 md 转成 EPUB，译文用淡黄色背景区分。

用法:
    python3 bilingual_to_epub.py <输入.md> <输出.epub> [--title 标题] [--author 作者]

输入格式（唯一支持）:
    每个段落块用显式标记标注语言，标记独占一行，前后各三个等号：
        ===Original===
        English text
        ===Chinese===
        中文译文

    标题（#/##/###）合并写成一行「英文 / 中文」，不加块标记：
        ## Safety Instructions / 安全指令

输入契约见 prompts/通用翻译引擎.md 第五节。标记格式由标记直接声明语言，
不依赖交替结构，也不受译文块含大量英文运算符的影响。

原理:
    1. 状态机逐行扫描：===Original=== 块原样输出，===Chinese=== 块包进
       ::: {.translation} 围栏 div（pandoc 转成 <div class="translation">）。
       标题行作为游离内容，不进任何块、不加译文背景。
    2. pandoc 转 EPUB3，注入 CSS：译文淡黄底色，字体一律阅读器默认。

依赖: pandoc (命令行)
"""
import argparse
import os
import re
import subprocess
import sys
import tempfile

# 标记格式：独占一行的 ===Original=== 或 ===Chinese===（等号数≥3，大小写不敏感）
_MARKER_RE = re.compile(r'^={3,}\s*(original|chinese)\s*={0,}\s*$', re.IGNORECASE)
# 标题行：以 # 开头
_HEADING_RE = re.compile(r'^(#{1,6})(\s.*)$')
# 围栏代码块边界
_FENCE_RE = re.compile(r'^\s*(`{3,}|~{3,})')
# 独占一行的分隔线（--- / *** / ___ 或带空格的 * * * 等）
_HR_RE = re.compile(r'^\s*(?:([-*_])(?:\s*\1){2,}|[-*_]{3,})\s*$')
# 非标记的独占等号行与短横线（防止误触发 Setext 标题）
_SETEXT_EQ_TRIPLE_RE = re.compile(r'^\s*={3,}\s*$')
_SETEXT_EQ_SHORT_RE = re.compile(r'^(\s*)(={1,2}\s*)$')
_SETEXT_DASH_SHORT_RE = re.compile(r'^(\s*)(-{1,2}\s*)$')

# Pandoc 输入格式：关闭 yaml_metadata_block 与易误判正文的 multiline/simple/grid 表格
PANDOC_INPUT_FORMAT = (
    'markdown+pipe_tables+backtick_code_blocks+fenced_code_blocks'
    '-yaml_metadata_block-multiline_tables-simple_tables-grid_tables'
)


def _update_fence_state(line, in_code, fence_char, fence_len):
    """更新围栏代码块状态，返回 (是否为围栏边界行, 新状态, 围栏字符, 围栏长度)。"""
    fm = _FENCE_RE.match(line)
    if not fm:
        return False, in_code, fence_char, fence_len
    tok = fm.group(1)
    if not in_code:
        return True, True, tok[0], len(tok)
    if tok[0] == fence_char and len(tok) >= fence_len and line.strip() == tok:
        return True, False, None, 0
    return False, in_code, fence_char, fence_len


def process_markdown(md_text):
    """把标记格式的双语 md 转成 pandoc 可渲染的 md。

    状态机逐行扫描，三种段落类型：
    - Original 块：原样输出（原文无背景）
    - Chinese 块：包进 ::: {.translation} 围栏 div（译文淡黄背景）
    - 游离内容（标题等）：原样输出，不进任何块
    同时执行三项规范化：
    1. 统一提升 ATX 标题层级，使全书最高级标题对齐一级标题，便于按章拆分与生成干净目录；
    2. 规范化独占分隔线为前后带空行的 `* * *`，避免紧贴正文触发 Setext H2 或多行表格；
    3. 转义可能误触发 Setext 标题的独占 `=` / `===` / 紧贴 `-` 行。
    """
    lines = md_text.split('\n')

    # 第一遍扫描：找出代码块外全书最小 ATX 标题层级
    levels = []
    in_code, fence_char, fence_len = False, None, 0
    for line in lines:
        if _MARKER_RE.match(line):
            in_code, fence_char, fence_len = False, None, 0
            continue
        toggled, in_code, fence_char, fence_len = _update_fence_state(
            line, in_code, fence_char, fence_len
        )
        if toggled or in_code:
            continue
        hm = _HEADING_RE.match(line)
        if hm:
            levels.append(len(hm.group(1)))

    min_level = min(levels) if levels else 1
    heading_shift = (min_level - 1) if min_level > 1 else 0

    out = []
    buf = []         # 当前块的内容行
    cur_type = None  # 'original' | 'chinese' | None(游离)

    def flush():
        nonlocal buf, cur_type
        content = '\n'.join(buf).strip()
        if content:
            if cur_type == 'chinese':
                out.append('::: {.translation}')
                out.append('')
                out.append(content)
                out.append('')
                out.append(':::')
                out.append('')
            else:  # original 或游离，原样输出
                out.append(content)
                out.append('')
        buf = []
        cur_type = None

    in_code, fence_char, fence_len = False, None, 0
    for line in lines:
        m = _MARKER_RE.match(line)
        if m:
            in_code, fence_char, fence_len = False, None, 0
            flush()
            cur_type = m.group(1).lower()
            continue
        toggled, in_code, fence_char, fence_len = _update_fence_state(
            line, in_code, fence_char, fence_len
        )
        if toggled or in_code:
            buf.append(line)
            continue
        # 标题行：结束当前块，标题作为游离内容并对齐层级
        hm = _HEADING_RE.match(line)
        if hm:
            flush()
            cur_type = None
            if heading_shift > 0:
                line = '#' * (len(hm.group(1)) - heading_shift) + hm.group(2)
            buf.append(line)
            continue
        # 独占分隔线：转为前后带空行的 * * *，避免触发 Setext H2 或表格
        if _HR_RE.match(line):
            if buf and buf[-1].strip() != '':
                buf.append('')
            buf.append('* * *')
            buf.append('')
            continue
        # 非标记独占等号行（=== 及以上）：独立成段并转义
        if _SETEXT_EQ_TRIPLE_RE.match(line):
            if buf and buf[-1].strip() != '':
                buf.append('')
            buf.append('\\' + line.strip())
            buf.append('')
            continue
        # 短等号行（= / ==）：转义前导等号，避免把上一行变成 Setext H1
        m_eq = _SETEXT_EQ_SHORT_RE.match(line)
        if m_eq:
            buf.append(m_eq.group(1) + '\\' + m_eq.group(2))
            continue
        # 紧贴正文的短横线（- / --）：转义前导横线，避免误触发 Setext H2
        m_dash = _SETEXT_DASH_SHORT_RE.match(line)
        if m_dash and buf and buf[-1].strip() != '':
            buf.append(m_dash.group(1) + '\\' + m_dash.group(2))
            continue
        buf.append(line)
    flush()

    return '\n'.join(out)


EPUB_CSS = """
/* 译文：淡黄色背景 + 左边竖线，字体一律阅读器默认 */
div.translation {
    background-color: #FFF8DC;
    border-left: 3px solid #E0C36A;
    padding: 0.6em 0.9em;
    margin: 0.6em 0;
    page-break-inside: avoid;
}
/* 原文段无特殊样式，用阅读器默认字体 */
/* 代码块保持等宽字体 */
pre, code { font-family: monospace; }
/* 原书扉页、卷首插画、正文插图与出版商徽标 */
figure.se-titlepage, figure.se-frontispiece, figure.se-illustration, figure.se-logo {
    text-align: center;
    margin: 1.2em auto;
    page-break-inside: avoid;
}
figure.se-titlepage img, figure.se-frontispiece img, figure.se-illustration img {
    max-width: 100%;
    height: auto;
}
figure.se-logo img {
    max-width: 160px;
    height: auto;
}
figure.se-illustration figcaption {
    font-size: 0.9em;
    color: #555;
    margin-top: 0.4em;
    text-align: center;
}
"""


def build_epub(processed_md, css_path, out_epub, title, author, cover=None, resource_path=None):
    cmd = [
        'pandoc',
        '-f', PANDOC_INPUT_FORMAT,
        '-t', 'epub3',
        '--standalone',
        '--toc',
        '--css', css_path,
        '--metadata', f'title={title}',
        '--metadata', f'author={author}',
        '--metadata', 'lang=zh-CN',
    ]
    if resource_path:
        cmd.extend(['--resource-path', resource_path])
    if cover:
        cmd.extend(['--epub-cover-image', cover])
    cmd.extend(['-o', out_epub])
    result = subprocess.run(cmd, input=processed_md, capture_output=True, text=True)
    if result.returncode != 0:
        print('pandoc 出错:', result.stderr, file=sys.stderr)
        sys.exit(1)


def main():
    ap = argparse.ArgumentParser(description='双语 md 转 EPUB（译文淡黄背景）')
    ap.add_argument('input', help='输入 md 文件（===标记=== 格式）')
    ap.add_argument('output', help='输出 epub 文件')
    ap.add_argument('--title', default='双语对照', help='书名')
    ap.add_argument('--author', default='', help='作者')
    ap.add_argument('--cover', default=None, help='封面图片路径')
    args = ap.parse_args()

    md_text = open(args.input, encoding='utf-8').read()
    processed = process_markdown(md_text)

    with tempfile.TemporaryDirectory() as tmp:
        css_path = os.path.join(tmp, 'style.css')
        open(css_path, 'w', encoding='utf-8').write(EPUB_CSS)
        build_epub(processed, css_path, args.output, args.title, args.author, args.cover)

    print(f'已生成: {args.output}')


if __name__ == '__main__':
    main()
