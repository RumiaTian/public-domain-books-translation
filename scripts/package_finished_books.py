#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
package_finished_books.py — 全自动打包已完成翻译的书籍为标准双语 EPUB。

特性：
1. 质量门禁：仅对已完成翻译（todo==0, doing==0, total>0）的书目打包；
2. 防乱序机制：严格遵循 translation_queue.csv 行物理顺序合并章节；
3. 元数据抽取：智能提取中文书名与作者信息，生成规范的 <项目名>.epub；
4. 排版样式：注入双语对照样式（中文译文淡黄底色高亮容器），字体自适应；
5. 原书图片完整回嵌（本项目硬性要求）：自动从英文原书 EPUB 提取封面、扉页（titlepage）、
   卷首插画（frontispiece）、全部正文与附录插图（illustration-* 等）及出版商徽标（logo），
   优先采用 2x 高清图，按原书位置精准嵌回双语 EPUB（不拆散任何一组原文/译文对照块）；
6. 多进程并发：支持多核并发打包，海量书目极速完成。
"""
import argparse
import concurrent.futures
import csv
import html
import os
import posixpath
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECTS_DIR = os.path.join(ROOT, "翻译项目")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bilingual_to_epub import EPUB_CSS, PANDOC_INPUT_FORMAT, process_markdown

manual_zh_titles = {
    "alexander-mackenzie_journals": "亚历山大·麦肯齐探险日志",
    "anthony-trollope_short-fiction": "安东尼·特罗洛普短篇小说集",
    "calvin-coolidge_the-autobiography-of-calvin-coolidge": "柯立芝自传",
    "edward-whymper_scrambles-amongst-the-alps-in-the-years-1860-69": "阿尔卑斯攀登记",
    "frederik-pohl_short-fiction": "弗雷德里克·波尔短篇小说集",
    "geronimo_geronimos-story-of-his-life": "杰罗尼莫自述生平",
    "manly-wade-wellman_short-fiction": "曼利·韦德·威尔曼短篇小说集",
}


def get_epub_dir(pdir):
    new_dir = os.path.join(pdir, "原书&翻译后")
    if os.path.isdir(new_dir):
        return new_dir
    return os.path.join(pdir, "原书")


def _find_raw_epub(pname, pdir):
    """定位原书英文 EPUB 路径，未找到返回 None"""
    orig_epub_dir = get_epub_dir(pdir)
    if not os.path.isdir(orig_epub_dir):
        return None
    raw_epubs = [
        f for f in sorted(os.listdir(orig_epub_dir))
        if f.endswith(".epub") and f != f"{pname}.epub" and not any("\u4e00" <= c <= "\u9fff" for c in f)
    ]
    if not raw_epubs:
        return None
    return os.path.join(orig_epub_dir, raw_epubs[0])


def extract_cover_image(pname, pdir, tmp_dir):
    """从原书 EPUB 提取封面图片到临时目录，未找到则返回 None"""
    raw_epub = _find_raw_epub(pname, pdir)
    if not raw_epub:
        return None
    try:
        with zipfile.ZipFile(raw_epub) as z:
            opf_names = [n for n in z.namelist() if n.endswith(".opf")]
            if not opf_names:
                return None
            opf_path = opf_names[0]
            opf_dir = posixpath.dirname(opf_path)
            tree = ET.fromstring(z.read(opf_path))
            manifest = {}
            cover_href = None
            for item in tree.iter():
                if item.tag.endswith("}item") or item.tag == "item":
                    iid = item.attrib.get("id", "")
                    href = item.attrib.get("href", "")
                    mtype = item.attrib.get("media-type", "")
                    props = item.attrib.get("properties", "")
                    manifest[iid] = (href, mtype)
                    if "cover-image" in props.split() and mtype.startswith("image/"):
                        cover_href = href
            if not cover_href:
                for meta in tree.iter():
                    if (meta.tag.endswith("}meta") or meta.tag == "meta") and meta.attrib.get("name") == "cover":
                        cid = meta.attrib.get("content", "")
                        if cid in manifest and manifest[cid][1].startswith("image/"):
                            cover_href = manifest[cid][0]
                            break
            if not cover_href:
                for iid, (href, mtype) in manifest.items():
                    if mtype.startswith("image/") and ("cover" in iid.lower() or "cover" in os.path.basename(href).lower()):
                        cover_href = href
                        break
            if not cover_href:
                return None
            inner_path = posixpath.normpath(posixpath.join(opf_dir, cover_href)) if opf_dir else cover_href
            if inner_path not in z.namelist():
                return None
            ext = os.path.splitext(cover_href)[1] or ".jpg"
            out_cover = os.path.join(tmp_dir, f"cover{ext}")
            with open(out_cover, "wb") as f:
                f.write(z.read(inner_path))
            return out_cover
    except Exception:
        return None


def _norm_text(s):
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def _make_figure_html(rel_src, alt, caption, css_class):
    esc_src = html.escape(rel_src, quote=True)
    esc_alt = html.escape((alt or "").strip(), quote=True)
    cap = (caption or "").strip()
    if cap:
        esc_cap = html.escape(cap)
        return (
            f'<figure class="{css_class}">\n'
            f'<img src="{esc_src}" alt="{esc_alt}" />\n'
            f'<figcaption>{esc_cap}</figcaption>\n'
            f'</figure>'
        )
    return (
        f'<figure class="{css_class}">\n'
        f'<img src="{esc_src}" alt="{esc_alt}" />\n'
        f'</figure>'
    )


def _split_processed_units(processed_md):
    """将 process_markdown() 的输出切分为原子单元，保证原文与紧随的译文 div 不被拆散。"""
    lines = processed_md.split("\n")
    raw_blocks = []  # ("heading"|"orig"|"trans", text)
    i = 0
    n = len(lines)
    cur = []

    def flush_cur():
        nonlocal cur
        txt = "\n".join(cur).strip()
        if txt:
            raw_blocks.append(("orig", txt))
        cur = []

    while i < n:
        line = lines[i]
        if line.strip() == "::: {.translation}":
            flush_cur()
            t_lines = [line]
            i += 1
            while i < n:
                t_lines.append(lines[i])
                if lines[i].strip() == ":::":
                    i += 1
                    break
                i += 1
            raw_blocks.append(("trans", "\n".join(t_lines)))
            continue
        if re.match(r"^#{1,6}\s+", line):
            flush_cur()
            raw_blocks.append(("heading", line))
            i += 1
            continue
        cur.append(line)
        i += 1
    flush_cur()

    # 将每个 orig 块与紧随的 trans 块合并成原子 pair
    units = []  # ("heading"|"pair", full_text, norm_en_for_match)
    idx = 0
    while idx < len(raw_blocks):
        btype, btxt = raw_blocks[idx]
        if btype == "heading":
            en_part = btxt.lstrip("#").strip().split("/")[0]
            units.append(("heading", btxt, _norm_text(en_part)))
            idx += 1
        elif btype == "orig":
            if idx + 1 < len(raw_blocks) and raw_blocks[idx + 1][0] == "trans":
                combined = btxt + "\n\n" + raw_blocks[idx + 1][1]
                units.append(("pair", combined, _norm_text(btxt)))
                idx += 2
            else:
                units.append(("pair", btxt, _norm_text(btxt)))
                idx += 1
        else:
            units.append(("pair", btxt, ""))
            idx += 1
    return units


def extract_and_embed_original_images(pname, pdir, processed_md, tmp_dir):
    """从英文原书 EPUB 提取全部图片（扉页、卷首插画、正文/附录插图、出版商徽标）并按原位置回嵌。"""
    raw_epub = _find_raw_epub(pname, pdir)
    if not raw_epub:
        return processed_md

    img_out_dir = os.path.join(tmp_dir, "se_images")
    os.makedirs(img_out_dir, exist_ok=True)

    try:
        with zipfile.ZipFile(raw_epub) as z:
            namelist = set(z.namelist())
            opfs = [n for n in z.namelist() if n.endswith(".opf")]
            if not opfs:
                return processed_md
            opf_path = opfs[0]
            opf_dir = posixpath.dirname(opf_path)
            tree = ET.fromstring(z.read(opf_path))

            manifest = {}
            for item in tree.iter():
                if item.tag.endswith("}item") or item.tag == "item":
                    manifest[item.attrib.get("id", "")] = item.attrib.get("href", "")
            spine_hrefs = []
            for itemref in tree.iter():
                if itemref.tag.endswith("}itemref") or itemref.tag == "itemref":
                    idref = itemref.attrib.get("idref", "")
                    if idref in manifest:
                        spine_hrefs.append(manifest[idref])

            extracted_map = {}  # inner_zip_path -> rel_src ("se_images/xxx")
            used_names = set()

            def ensure_extracted(inner_img_path):
                if inner_img_path not in namelist:
                    return None
                if inner_img_path in extracted_map:
                    return extracted_map[inner_img_path]
                base = os.path.basename(inner_img_path)
                stem, ext = os.path.splitext(base)
                cand = base
                c_idx = 2
                while cand in used_names:
                    cand = f"{stem}_{c_idx}{ext}"
                    c_idx += 1
                used_names.add(cand)
                with open(os.path.join(img_out_dir, cand), "wb") as fw:
                    fw.write(z.read(inner_img_path))
                rel = f"se_images/{cand}"
                extracted_map[inner_img_path] = rel
                return rel

            def resolve_img_el(im_el, xhtml_inner):
                src = im_el.attrib.get("src", "").strip()
                srcset = im_el.attrib.get("srcset", "").strip()
                best_src = src
                if srcset:
                    m2 = re.search(r"([^\s,]+)\s+2x", srcset)
                    if m2:
                        best_src = m2.group(1)
                xdir = posixpath.dirname(xhtml_inner)
                cand_path = posixpath.normpath(posixpath.join(xdir, best_src)) if best_src else ""
                if cand_path not in namelist and src:
                    cand_path = posixpath.normpath(posixpath.join(xdir, src))
                return ensure_extracted(cand_path)

            front_figs = []
            logo_figs = []
            logo_seen = set()
            body_imgs = []

            back_like_stems = {"maps", "appendix", "endnotes", "solution", "afterword", "glossary", "notes"}
            skip_meta_stems = {"toc", "loi", "halftitlepage", "cover", "uncopyright"}

            for href in spine_hrefs:
                inner = posixpath.normpath(posixpath.join(opf_dir, href)) if opf_dir else href
                if not inner.endswith(".xhtml") or inner not in namelist:
                    continue
                xstem = os.path.splitext(os.path.basename(inner))[0].lower()
                if xstem in skip_meta_stems:
                    continue
                raw_html = z.read(inner).decode("utf-8", errors="ignore")
                if "<img" not in raw_html.lower():
                    continue
                try:
                    root = ET.fromstring(raw_html)
                except Exception:
                    continue

                if xstem == "titlepage":
                    for sub in root.iter():
                        if sub.tag.split("}")[-1].lower() == "img":
                            rel = resolve_img_el(sub, inner)
                            if rel:
                                front_figs.append(_make_figure_html(rel, sub.attrib.get("alt", ""), "", "se-titlepage"))
                    continue

                if xstem in ("imprint", "colophon"):
                    for sub in root.iter():
                        if sub.tag.split("}")[-1].lower() == "img":
                            rel = resolve_img_el(sub, inner)
                            if rel and rel not in logo_seen:
                                logo_seen.add(rel)
                                logo_figs.append(_make_figure_html(rel, sub.attrib.get("alt", ""), "", "se-logo"))
                    continue

                if xstem == "frontispiece":
                    for sub in root.iter():
                        st = sub.tag.split("}")[-1].lower()
                        if st == "figure":
                            cap_el = next((c for c in sub.iter() if c.tag.split("}")[-1].lower() == "figcaption"), None)
                            cap_txt = "".join(cap_el.itertext()).strip() if cap_el is not None else ""
                            for im in sub.iter():
                                if im.tag.split("}")[-1].lower() == "img":
                                    rel = resolve_img_el(im, inner)
                                    if rel:
                                        front_figs.append(_make_figure_html(rel, im.attrib.get("alt", ""), cap_txt, "se-frontispiece"))
                            break
                    else:
                        for sub in root.iter():
                            if sub.tag.split("}")[-1].lower() == "img":
                                rel = resolve_img_el(sub, inner)
                                if rel:
                                    front_figs.append(_make_figure_html(rel, sub.attrib.get("alt", ""), "", "se-frontispiece"))
                    continue

                # 正文章节：按文档顺序收集文本块与图片
                events = []

                def walk(el):
                    tag = el.tag.split("}")[-1].lower()
                    if tag in ("head", "style", "script"):
                        return
                    if tag == "img":
                        rel = resolve_img_el(el, inner)
                        if rel:
                            events.append(("img", rel, el.attrib.get("alt", ""), ""))
                        return
                    if tag == "figure":
                        cap_el = None
                        imgs_in_fig = []
                        for sub in el.iter():
                            st = sub.tag.split("}")[-1].lower()
                            if st == "img":
                                imgs_in_fig.append(sub)
                            elif st == "figcaption":
                                cap_el = sub
                        cap_txt = "".join(cap_el.itertext()).strip() if cap_el is not None else ""
                        for im in imgs_in_fig:
                            rel = resolve_img_el(im, inner)
                            if rel:
                                events.append(("img", rel, im.attrib.get("alt", ""), cap_txt))
                        return
                    if tag in ("p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "td", "blockquote"):
                        has_img = any(sub.tag.split("}")[-1].lower() == "img" for sub in el.iter())
                        if not has_img:
                            t = _norm_text("".join(el.itertext()))
                            if t:
                                events.append(("text", t, tag.startswith("h")))
                            return
                    for ch in el:
                        walk(ch)

                walk(root)
                last_heading = ""
                for idx, ev in enumerate(events):
                    if ev[0] == "text" and ev[2]:
                        last_heading = ev[1]
                    elif ev[0] == "img":
                        prev_t = ""
                        for j in range(idx - 1, -1, -1):
                            if events[j][0] == "text" and not events[j][2] and len(events[j][1]) >= 8:
                                prev_t = events[j][1]
                                break
                        next_t = ""
                        for j in range(idx + 1, len(events)):
                            if events[j][0] == "text" and not events[j][2] and len(events[j][1]) >= 8:
                                next_t = events[j][1]
                                break
                        body_imgs.append({
                            "rel": ev[1],
                            "alt": ev[2],
                            "caption": ev[3],
                            "prev": prev_t,
                            "next": next_t,
                            "heading": last_heading,
                            "xstem": xstem,
                        })
    except Exception:
        return processed_md

    if not front_figs and not body_imgs and not logo_figs:
        return processed_md

    units = _split_processed_units(processed_md)
    before_unit = defaultdict(list)
    after_unit = defaultdict(list)
    back_appendix_figs = []

    pair_indices = [idx for idx, u in enumerate(units) if u[0] == "pair"]
    cursor = 0
    total_body = len(body_imgs)

    for b_idx, im in enumerate(body_imgs):
        fig_html = _make_figure_html(im["rel"], im["alt"], im["caption"], "se-illustration")
        placed = False

        # 1. 匹配紧邻前一段英文 -> 插在对应双语对之后
        if im["prev"]:
            keys = [k for k in (im["prev"][-50:], im["prev"][:50]) if len(k) >= 8]
            for u_idx in range(cursor, len(units)):
                if units[u_idx][0] == "pair" and any(k in units[u_idx][2] for k in keys):
                    after_unit[u_idx].append(fig_html)
                    cursor = u_idx
                    placed = True
                    break
            if not placed:
                for u_idx in range(0, cursor):
                    if units[u_idx][0] == "pair" and any(k in units[u_idx][2] for k in keys):
                        after_unit[u_idx].append(fig_html)
                        placed = True
                        break

        # 2. 匹配紧邻后一段英文 -> 插在对应双语对之前
        if not placed and im["next"]:
            keys = [k for k in (im["next"][:50], im["next"][-50:]) if len(k) >= 8]
            for u_idx in range(cursor, len(units)):
                if units[u_idx][0] == "pair" and any(k in units[u_idx][2] for k in keys):
                    before_unit[u_idx].append(fig_html)
                    cursor = u_idx
                    placed = True
                    break
            if not placed:
                for u_idx in range(0, cursor):
                    if units[u_idx][0] == "pair" and any(k in units[u_idx][2] for k in keys):
                        before_unit[u_idx].append(fig_html)
                        placed = True
                        break

        # 3. 匹配所属章节标题 -> 插在标题之后
        if not placed and im["heading"] and len(im["heading"]) >= 3:
            h_key = im["heading"]
            for u_idx in range(cursor, len(units)):
                if units[u_idx][0] == "heading" and len(units[u_idx][2]) >= 3 and (h_key in units[u_idx][2] or units[u_idx][2] in h_key):
                    after_unit[u_idx].append(fig_html)
                    cursor = u_idx
                    placed = True
                    break

        # 4. 书末附录独立图页 -> 放全书正文末尾
        if not placed and (im["xstem"] in back_like_stems or im["xstem"].startswith("appendix")):
            back_appendix_figs.append(fig_html)
            placed = True

        # 5. 兜底：按原书相对位置插入，确保不丢图
        if not placed:
            if pair_indices:
                rel_pos = (b_idx + 0.5) / max(1, total_body)
                target = pair_indices[min(len(pair_indices) - 1, int(rel_pos * len(pair_indices)))]
                after_unit[target].append(fig_html)
            else:
                back_appendix_figs.append(fig_html)

    out_parts = []
    if front_figs:
        out_parts.extend(front_figs)
    for idx, (_, utxt, _) in enumerate(units):
        if idx in before_unit:
            out_parts.extend(before_unit[idx])
        out_parts.append(utxt)
        if idx in after_unit:
            out_parts.extend(after_unit[idx])
    if back_appendix_figs:
        out_parts.extend(back_appendix_figs)
    if logo_figs:
        out_parts.extend(logo_figs)

    return "\n\n".join(out_parts) + "\n"


def extract_metadata(pname, pdir):
    """提取书目中文名称与作者"""
    raw_epub = _find_raw_epub(pname, pdir)
    raw_title, raw_author = "", ""
    if raw_epub:
        try:
            with zipfile.ZipFile(raw_epub) as z:
                opf = [n for n in z.namelist() if n.endswith(".opf")][0]
                tree = ET.fromstring(z.read(opf))
                ns = {"dc": "http://purl.org/dc/elements/1.1/"}
                t_node = tree.find(".//dc:title", ns)
                c_node = tree.find(".//dc:creator", ns)
                if t_node is not None and t_node.text:
                    raw_title = t_node.text.strip()
                if c_node is not None and c_node.text:
                    raw_author = c_node.text.strip()
        except Exception:
            pass

    zh_title = manual_zh_titles.get(pname, "")
    rev_path = os.path.join(pdir, "审核报告.md")
    if not zh_title and os.path.exists(rev_path):
        try:
            with open(rev_path, "r", encoding="utf-8") as f:
                for line in f:
                    m = re.search(r"#\s*审[核校]报告[：:]\s*《([^》]+)》", line)
                    if m:
                        zh_title = m.group(1).strip()
                        break
        except Exception:
            pass

    pm_path = os.path.join(pdir, "项目说明.md")
    author = raw_author
    if os.path.exists(pm_path):
        try:
            with open(pm_path, "r", encoding="utf-8") as f:
                pm_txt = f.read()
            if not zh_title:
                m = re.search(r"#\s*项目说明[：:]\s*《([^》]+)》", pm_txt)
                if m:
                    zh_title = m.group(1).strip()
            if not zh_title:
                m = re.search(r"#\s*项目说明[（\(]([^）\)]+)[）\)]", pm_txt)
                if m:
                    zh_title = m.group(1).strip()
            if not zh_title:
                m = re.search(r"-\s*\*\*项目名称\*\*：.*?《([^》]+)》", pm_txt)
                if m:
                    zh_title = m.group(1).strip()
            if not zh_title:
                m = re.search(r"《([^》\n]{2,30})》", pm_txt[:400])
                if m:
                    zh_title = m.group(1).strip()

            if not author:
                m_a = re.search(r"-\s*\*\*(?:原作者|作者)\*\*：([^\n]+)", pm_txt)
                if m_a:
                    author = m_a.group(1).strip()
        except Exception:
            pass

    if not zh_title:
        zh_title = raw_title or pname

    if not author:
        author = pname.split("_")[0].replace("-", " ").title()

    if " - " in pname and len(pname.split(" - ")) >= 3:
        clean_filename = pname
        zh_title = pname.split(" - ")[-1].strip()
    else:
        clean_author = re.sub(r'[\\/*?:"<>|]', "", author.replace(":", " -")).strip()
        clean_en = re.sub(r'[\\/*?:"<>|]', "", (raw_title or pname).replace(":", " -")).strip()
        clean_zh = re.sub(r'[\\/*?:"<>|]', "", zh_title.replace(":", " -")).strip()
        clean_filename = f"{clean_author} - {clean_en} - {clean_zh}" if (clean_author and clean_en and clean_zh) else pname

    return {
        "title": zh_title,
        "author": author,
        "filename": f"{clean_filename}.epub",
    }


def assemble_chapters(pname, pdir):
    """按照 translation_queue.csv 行物理顺序合并所有章节译文"""
    csv_path = os.path.join(pdir, "translation_queue.csv")
    if not os.path.exists(csv_path):
        return None, "未找到 translation_queue.csv"

    rows = []
    with open(csv_path, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for r in reader:
            rows.append(r)

    if not rows:
        return None, "translation_queue.csv 为空"

    # 门禁检查：所有行必须均为 done
    not_done = [r["file"] for r in rows if r.get("status") != "done"]
    if not_done:
        return None, f"存在未完成章节 ({len(not_done)} 篇未 done)"

    chapters_content = []
    for r in rows:
        f_orig = r.get("file", "").strip()
        stem = os.path.splitext(f_orig)[0]

        cand1 = os.path.join(pdir, "译文", f"{stem}.zh-CN.md")
        cand2 = os.path.join(pdir, "译文", f"{f_orig}.zh-CN.md")
        cand3 = os.path.join(pdir, "译文", f_orig)

        chosen = None
        for c in (cand1, cand2, cand3):
            if os.path.isfile(c):
                chosen = c
                break

        if chosen:
            with open(chosen, "r", encoding="utf-8") as f:
                content = f.read().strip()
                if content:
                    chapters_content.append(content)
        else:
            # 容错：个别分片仅为卷名或题献，原分章可能直接放在原文目录
            orig_file = os.path.join(pdir, "原文", f_orig)
            if os.path.isfile(orig_file):
                with open(orig_file, "r", encoding="utf-8") as f:
                    content = f.read().strip()
                    if content:
                        chapters_content.append(content)

    if not chapters_content:
        return None, "未能收集到任何章节内容"

    all_md = "\n\n".join(chapters_content)
    return all_md, None


def package_project(pname, force=False):
    """打包单个项目为 EPUB"""
    pdir = os.path.join(PROJECTS_DIR, pname)
    if not os.path.isdir(pdir):
        return False, pname, "目录不存在"

    meta = extract_metadata(pname, pdir)
    out_dir = os.path.join(pdir, "原书&翻译后")
    old_orig_dir = os.path.join(pdir, "原书")
    if not os.path.isdir(out_dir) and os.path.isdir(old_orig_dir):
        os.rename(old_orig_dir, out_dir)
    os.makedirs(out_dir, exist_ok=True)
    out_epub = os.path.join(out_dir, meta["filename"])

    # 检查是否已存在译后 EPUB
    if os.path.isfile(out_epub) and not force:
        return True, pname, f"已存在 EPUB: 原书&翻译后/{meta['filename']} (跳过)"

    all_md, err = assemble_chapters(pname, pdir)
    if err:
        return False, pname, err

    # 写入合并全量文件 翻译项目/<项目名>/译文/<项目名>.all.zh-CN.md
    trans_dir = os.path.join(pdir, "译文")
    os.makedirs(trans_dir, exist_ok=True)
    all_md_path = os.path.join(trans_dir, f"{pname}.all.zh-CN.md")
    with open(all_md_path, "w", encoding="utf-8") as f:
        f.write(all_md)

    processed_md = process_markdown(all_md)

    with tempfile.TemporaryDirectory() as tmp:
        css_path = os.path.join(tmp, "style.css")
        with open(css_path, "w", encoding="utf-8") as f:
            f.write(EPUB_CSS)

        cover_path = extract_cover_image(pname, pdir, tmp)
        processed_md_with_imgs = extract_and_embed_original_images(
            pname, pdir, processed_md, tmp
        )

        cmd = [
            "pandoc",
            "-f",
            PANDOC_INPUT_FORMAT,
            "-t",
            "epub3",
            "--standalone",
            "--toc",
            "--css",
            css_path,
            "--resource-path",
            tmp,
            "--metadata",
            f"title={meta['title']}",
            "--metadata",
            f"author={meta['author']}",
            "--metadata",
            "lang=zh-CN",
        ]
        if cover_path:
            cmd.extend(["--epub-cover-image", cover_path])
        cmd.extend(["-o", out_epub])

        res = subprocess.run(
            cmd, input=processed_md_with_imgs, capture_output=True, text=True
        )
        if res.returncode != 0:
            return False, pname, f"Pandoc 编译错误: {res.stderr[:200]}"

    if not os.path.isfile(out_epub) or not zipfile.is_zipfile(out_epub):
        return False, pname, "生成的 EPUB 文件损坏或不存在"

    size_kb = os.path.getsize(out_epub) / 1024
    return True, pname, f"打包成功: 《{meta['title']}》 -> {meta['filename']} ({size_kb:.1f}KB)"


def get_finished_projects():
    """扫描所有翻译完成且已准备好打包的项目"""
    candidates = []
    for pname in sorted(os.listdir(PROJECTS_DIR)):
        pdir = os.path.join(PROJECTS_DIR, pname)
        if not os.path.isdir(pdir):
            continue
        csv_path = os.path.join(pdir, "translation_queue.csv")
        if not os.path.exists(csv_path):
            continue
        try:
            with open(csv_path, "r", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                rows = list(reader)
            if rows and all(r.get("status") == "done" for r in rows):
                candidates.append(pname)
        except Exception:
            continue
    return candidates


def main():
    parser = argparse.ArgumentParser(
        description="全自动打包已完成翻译的书籍为标准双语 EPUB"
    )
    parser.add_argument("--project", help="指定打包的单个项目名称")
    parser.add_argument("--all-finished", action="store_true", help="打包所有已翻译完成的书籍")
    parser.add_argument("--force", action="store_true", help="强制重新打包已存在 EPUB 的项目")
    parser.add_argument(
        "--workers",
        type=int,
        default=min(8, os.cpu_count() or 4),
        help="并发打包进程数 (默认: CPU 核心数或 8)",
    )

    args = parser.parse_args()

    # 校验 pandoc 是否已安装
    try:
        subprocess.run(["pandoc", "--version"], capture_output=True, check=True)
    except Exception:
        print("❌ 错误: 系统未安装 pandoc，无法编译 EPUB！", file=sys.stderr)
        sys.exit(1)

    if args.project:
        ok, pname, msg = package_project(args.project, force=args.force)
        if ok:
            print(f"✅ {pname}: {msg}")
        else:
            print(f"❌ {pname}: {msg}", file=sys.stderr)
            sys.exit(1)
        return

    if args.all_finished:
        finished = get_finished_projects()
        print(f"🔍 扫描到已 100% 翻译完成的项目共 {len(finished)} 部")

        to_build = []
        for pname in finished:
            pdir = os.path.join(PROJECTS_DIR, pname)
            out_dir = os.path.join(pdir, "原书&翻译后")
            has_epub = os.path.isfile(os.path.join(out_dir, f"{pname}.epub")) or any(
                f.endswith(".epub") for f in os.listdir(pdir)
            )
            if not has_epub or args.force:
                to_build.append(pname)

        print(f"📦 其中待打包项目共 {len(to_build)} 部 (已跳过 {len(finished) - len(to_build)} 部已有产物)")
        if not to_build:
            print("🎉 所有已完成书籍均已打包完成，无需操作。")
            return

        success_cnt = 0
        fail_cnt = 0

        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as executor:
            future_to_proj = {
                executor.submit(package_project, pname, args.force): pname
                for pname in to_build
            }

            total = len(to_build)
            done_idx = 0
            for future in concurrent.futures.as_completed(future_to_proj):
                done_idx += 1
                ok, pname, msg = future.result()
                if ok:
                    success_cnt += 1
                    print(f"[{done_idx}/{total}] ✅ {msg}")
                else:
                    fail_cnt += 1
                    print(f"[{done_idx}/{total}] ❌ {pname}: {msg}", file=sys.stderr)

        print("\n" + "=" * 50)
        print(f"📊 打包完成统计: 成功 {success_cnt} 部，失败 {fail_cnt} 部。")
        print("=" * 50)
        if fail_cnt > 0:
            sys.exit(1)
        return

    parser.print_help()


if __name__ == "__main__":
    main()
