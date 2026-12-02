# Plan.md

## 本计划信息

- **项目名称**：jack-london_when-god-laughs（《当上帝大笑时》，杰克·伦敦短篇集）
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
01-when-god-laughs.md,21.5,todo
02-the-apostate.md,40.8,todo
...
```

| 字段 | 含义 | 取值 |
|------|------|------|
| `file` | 源文文件名（在 `原文/` 目录下） | 如 `01-when-god-laughs.md` |
| `size_kb` | 源文大小（KB）。>50KB 为长文，按通用翻译引擎第七节分段 | 数字 |
| `status` | 翻译状态 | `todo` 待译 / `doing` 翻译中 / `done` 已完成 |

---

## 执行步骤（agent 按此推进，两种模式共用）

> **谁执行**由 `项目说明.md` 的「内容形态」字段决定：本项目为短篇集 → **委派模式**，主 agent 只当调度员，把每篇的 9 步下沉到一次性子代理执行（调度循环与子代理简报见 `WORKFLOW.md`「单篇翻译流程」）。

### 1. 读配置（每次翻译前必读）
```
1. 本项目 Plan.md（本文件）
2. 项目说明.md
3. 术语表.md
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
| 1 | When God Laughs 当上帝大笑时 | 01-when-god-laughs.md | 22KB | todo |
| 2 | The Apostate 叛教者 | 02-the-apostate.md | 41KB | todo |
| 3 | A Wicked Woman 一个坏女人 | 03-a-wicked-woman.md | 17KB | todo |
| 4 | "Just Meat" 只是肉 | 04-just-meat.md | 35KB | todo |
| 5 | Created He Them 他创造了他们 | 05-created-he-them.md | 20KB | todo |
| 6 | The Chinago 中国佬 | 06-the-chinago.md | 31KB | todo |
| 7 | Make Westing 向西抢航 | 07-make-westing.md | 17KB | todo |
| 8 | Semper Idem 始终如一 | 08-semper-idem.md | 9KB | todo |
| 9 | A Nose for the King 献给国王的鼻子 | 09-a-nose-for-the-king.md | 10KB | todo |
| 10 | The Francis Spaight 「弗朗西斯·斯佩特号」 | 10-the-francis-spaight.md | 19KB | todo |
| 11 | A Curious Fragment 一个奇特的断片 | 11-a-curious-fragment.md | 19KB | todo |
| 12 | A Piece of Steak 一块牛排 | 12-a-piece-of-steak.md | 42KB | todo |

---

## 运行日志

> 每次翻译完成后在此追加一行。

| 日期 | 篇目 | 结果 | 备注 |
|------|------|------|------|
| 2026-09-01 | 全书 12 篇短篇 | 完成 12/12 | 批次1三段并发触发[1302]速率限制（18:16 A/B 双死，C 段存活完成），降并发重派两轮补齐；零[1301]零重译；12 件全量过检零告警；短篇人物独立零漂移；时代用语全书单形（中国佬33/苦力10/黑鬼1）；海难食人与种植园暴力场景按历史事实如实译出 |
