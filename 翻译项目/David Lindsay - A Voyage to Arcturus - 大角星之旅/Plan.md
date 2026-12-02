# 翻译计划：大角星之旅（A Voyage to Arcturus）

---

## 本计划信息

- **项目名称**：david-lindsay_a-voyage-to-arcturus
- **源文目录**：原文/
- **译文目录**：译文/
- **译文命名**：原名.zh-CN.md（放译文目录）
- **领域配置**：prompts/领域配置/小说文学.md
- **术语表**：术语表.md

---

## 文件分工

| 文件 | 作用 | 谁来改 |
|------|------|--------|
| `项目说明.md` | 项目基本信息、领域配置、篇目清单 | 人工 |
| `术语表.md` | 翻译硬约束层。每篇译完补充新词 | agent / 人工 |
| `translation_queue.csv` | 任务队列。每行一文件，`file, size_kb, status` 三列 | 翻译前改 doing，完成后改 done |
| `Plan.md`（本文件） | 执行步骤 + 运行日志 | agent 追加日志 |
| `原文/*.md` | 源文 | 不改 |
| `译文/*.zh-CN.md` | 译文产出（块对照双语） | 翻译 agent 产出 |

---

## translation_queue.csv 格式

```
file,size_kb,status
01-chapter-01-the-sance.md,24.5,todo
02-chapter-02-in-the-street.md,9.5,todo
...
```

| 字段 | 含义 | 取值 |
|------|------|------|
| `file` | 源文文件名（在 `原文/` 目录下） | 如 `01-chapter-01-the-sance.md` |
| `size_kb` | 源文大小（KB）。>50KB 为长文，按通用翻译引擎第七节分段 | 数字 |
| `status` | 翻译状态 | `todo` 待译 / `doing` 翻译中 / `done` 已完成 |

---

## 执行步骤（agent 按此推进，两种模式共用）

> **谁执行**由 `项目说明.md` 的「内容形态」字段决定（见 `WORKFLOW.md`「判断内容形态」）：委派模式由子代理逐篇执行本流程；连续模式（中篇）由主 agent 自己执行。无论谁执行，这 9 步不变。

### 1. 读配置（每次翻译前必读）
```
1. 本项目 Plan.md（本文件）
2. 项目说明.md
3. 术语表.md（如无则跳过）
4. prompts/通用翻译引擎.md
5. prompts/领域配置/小说文学.md
6. 译文/ 下任意一篇已完成的 .zh-CN.md（作为风格黄金样本，照此风格译；无则跳过）
```

### 2. 取任务
读 `translation_queue.csv`，取第一个 `status=todo` 的行。先 `ls 译文/` 检查该篇译文是否已存在：
- 已存在 → 直接改 `done`，跳到步骤 8。
- 不存在 → 把该行 `status` 改为 `doing` 并保存 CSV，继续。

### 3. 读源文
读 `原文/对应文件名`。

### 4. 翻译
产出到 `译文/对应文件名去.md加.zh-CN.md`。

**双语对照格式、标记规则、完整性禁令**：见 `prompts/通用翻译引擎.md` 第五、六节（标记成对、标题合并「英文 / 中文」、不跳过不缩写、UTF-8 无 BOM）。此处不重复。

**本流程专有提醒**：
- 逐块对照原文，绝不漏译、不合并段落、不缩写、不总结，尤其结尾别截断。
- 严守术语表：遇表内源词必译为指定译法。新词自行确定统一译法，首次附原文「中文（English）」。
- 人物/语气/风格全文一致（文学类尤其重要），照黄金样本风格译。
- 长文（源文 >50KB）分段处理见通用翻译引擎第七节。

### 5. 自检
- 完整性：源文每一段都在译文 Original 块中出现，末尾无截断。
- 块对称：Original/Chinese 数量相等，每块内段数对应。
- 标题格式：全部「英文 / 中文」合并。
- 术语一致：抽查 5 个术语词，全文译法统一。
- 不满足则改到满足。

### 6. 自动检查
```
python scripts/check_bilingual.py 译文/对应篇名.zh-CN.md
```
结构契约满足（标记成对、标题合并格式、可疑错配少）则继续；有违规回步骤 4 修订。

### 7. 回填状态（双写）
检查通过后，`status` 从 `doing` 改 `done`，改两处：
- ① 项目 `translation_queue.csv` 该行；
- ② 根 `translation_queue.csv` 中 `<本项目名>,<本篇名>` 那一行（`WORKFLOW.md`「双写状态」）。

### 8. 追加日志
在本文件「运行日志」追加一行。

### 9. 循环
回到步骤 2，取下一篇 `todo`，直到全部 `done`。委派模式下由主 agent 决定是否继续派单（见 `WORKFLOW.md`「委派模式调度循环」）。

---

## 篇目清单

| # | 篇名 | 源文 | 大小 | 状态 |
|---|------|------|------|------|
| 1 | The Séance 降神会 | 01-chapter-01-the-sance.md | 24.5KB | todo |
| 2 | In the Street 街头 | 02-chapter-02-in-the-street.md | 9.5KB | todo |
| 3 | Starkness 斯塔克内斯 | 03-chapter-03-starkness.md | 8.5KB | todo |
| 4 | The Voice 声音 | 04-chapter-04-the-voice.md | 9.7KB | todo |
| 5 | The Night of Departure 启程之夜 | 05-chapter-05-the-night-of-departure.md | 12.4KB | todo |
| 6 | Joiwind 乔伊温德 | 06-chapter-06-joiwind.md | 30.2KB | todo |
| 7 | Panawe 帕纳威 | 07-chapter-07-panawe.md | 26.9KB | todo |
| 8 | The Lusion Plain 鲁西翁平原 | 08-chapter-08-the-lusion-plain.md | 16.6KB | todo |
| 9 | Oceaxe 奥西娅克丝 | 09-chapter-09-oceaxe.md | 39.0KB | todo |
| 10 | Tydomin 蒂多明 | 10-chapter-10-tydomin.md | 39.3KB | todo |
| 11 | On Disscourn 登迪斯科恩 | 11-chapter-11-on-disscourn.md | 17.1KB | todo |
| 12 | Spadevil 铁锹魔 | 12-chapter-12-spadevil.md | 28.9KB | todo |
| 13 | The Wombflash Forest 胎闪森林 | 13-chapter-13-the-wombflash-forest.md | 10.2KB | todo |
| 14 | Polecrab 极蟹 | 14-chapter-14-polecrab.md | 28.9KB | todo |
| 15 | Swaylone's Island 斯韦隆之岛 | 15-chapter-15-swaylones-island.md | 35.0KB | todo |
| 16 | Leehallfae 利霍尔菲 | 16-chapter-16-leehallfae.md | 39.1KB | todo |
| 17 | Corpang 科尔潘 | 17-chapter-17-corpang.md | 35.4KB | todo |
| 18 | Haunte 豪恩特 | 18-chapter-18-haunte.md | 36.5KB | todo |
| 19 | Sullenbode 萨伦博德 | 19-chapter-19-sullenbode.md | 31.4KB | todo |
| 20 | Barey 巴里 | 20-chapter-20-barey.md | 31.1KB | todo |
| 21 | Muspel 穆佩尔 | 21-chapter-21-muspel.md | 19.1KB | todo |

---

## 运行日志

> 每次翻译完成后在此追加一行。

| 日期 | 篇目 | 结果 | 备注 |
|------|------|------|------|
| - | - | - | （尚未运行） |
- 2026-10-06 06:31｜批次3直启子代理｜01-chapter-01-the-sance.md 完成，check_bilingual 通过

- 2026-10-06 06:36｜批次3直启子代理｜02-chapter-02-in-the-street.md 完成，check_bilingual 通过
- 2026-10-06 06:40｜批次3直启子代理｜03-chapter-03-starkness.md 完成，check_bilingual 通过
- 2026-10-06 06:44｜批次3直启子代理｜04-chapter-04-the-voice.md 完成，check_bilingual 通过
- 2026-10-06 06:50｜批次3直启子代理｜05-chapter-05-the-night-of-departure.md 完成，check_bilingual 通过

- 2026-10-06 06:58｜批次3直启子代理｜06-chapter-06-joiwind.md 完成，check_bilingual 通过
- 2026-10-06 07:10｜批次3直启子代理｜07-chapter-07-panawe.md 完成，check_bilingual 通过
- 2026-10-06 07:17｜批次3直启子代理｜08-chapter-08-the-lusion-plain.md 完成，check_bilingual 通过
- 2026-10-06 07:26｜批次3直启子代理｜09-chapter-09-oceaxe.md 完成，check_bilingual 通过
- 2026-10-06 07:37｜批次3直启子代理｜10-chapter-10-tydomin.md 完成，check_bilingual 通过
- 2026-10-06 07:49｜批次3直启子代理｜11-chapter-11-on-disscourn.md 完成，check_bilingual 通过
- 2026-10-07 06:19｜批次3直启子代理｜12-chapter-12-spadevil.md 完成，check_bilingual 通过
- 2026-10-07 06:24｜批次3直启子代理｜13-chapter-13-the-wombflash-forest.md 完成，check_bilingual 通过

- 2026-10-07 06:33｜批次3直启子代理｜14-chapter-14-polecrab.md 完成，check_bilingual 通过

- 2026-10-07 06:43｜批次3直启子代理｜15-chapter-15-swaylones-island.md 完成，check_bilingual 通过

- 2026-10-07 06:52｜批次3直启子代理｜16-chapter-16-leehallfae.md 完成，check_bilingual 通过

- 2026-10-07 07:01｜批次3直启子代理｜17-chapter-17-corpang.md 完成，check_bilingual 通过

- 2026-10-07 07:12｜批次3直启子代理｜18-chapter-18-haunte.md 完成，check_bilingual 通过

- 2026-10-07 07:22｜批次3直启子代理｜19-chapter-19-sullenbode.md 完成，check_bilingual 通过
- 2026-10-07 07:29｜批次3直启子代理｜20-chapter-20-barey.md 完成，check_bilingual 通过
- 2026-10-08 06:16｜批次3直启子代理｜21-chapter-21-muspel.md 完成，check_bilingual 通过

## 完书纪要（2026-10-08）
《A Voyage to Arcturus》全书竣工：21/21（哲思奇想小说，CRLF 全书，异星概念词体系完整定名：塑形/晶人/穆佩尔/血黯时分/乌尔火色/杰尔色/法恩代词系「伊」等）。终章 21-chapter-21-muspel.md（19.1KB，82 对块）经 3 次派发（2 次额度中断）后完成，check_bilingual exit 0。CSV 行数=输出文件数=21，零缺失（ch9 曾发生 CSV 清零事故经重建审计无损）。认领锁已删除。全书第 27 本完工。
