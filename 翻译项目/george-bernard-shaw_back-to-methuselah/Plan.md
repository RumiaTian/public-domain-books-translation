# 翻译计划（Plan.md）

---

## 本计划信息

- **项目名称**：george-bernard-shaw_back-to-methuselah（《回到玛士撒拉》）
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
0-preface.md,167.6,todo
2-part-1-in-the-beginning.md,58.3,todo
...
```

| 字段 | 含义 | 取值 |
|------|------|------|
| `file` | 源文文件名（在 `原文/` 目录下） | 如 `0-preface.md` |
| `size_kb` | 源文大小（KB）。>50KB 为长文，按通用翻译引擎第七节分段 | 数字 |
| `status` | 翻译状态 | `todo` 待译 / `doing` 翻译中 / `done` 已完成 |

---

## 执行步骤（agent 按此推进，两种模式共用）

> **谁执行**由 `项目说明.md` 的「内容形态」字段决定：本项目为短篇集 → 委派模式，子代理逐篇执行。9 步流程不变。

### 1. 读配置（每次翻译前必读）
```
1. 本项目 Plan.md（本文件）
2. 项目说明.md
3. 术语表.md
4. prompts/通用翻译引擎.md
5. prompts/领域配置/小说文学.md
6. 译文/ 下任意一篇已完成的 .zh-CN.md（作为风格黄金样本；无则跳过）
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
- 长文（源文 >50KB，本项目各篇均超）分段处理见通用翻译引擎第七节。
- 剧本对白行 `**人物名**：台词` 与舞台说明格式保持不变。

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
结构契约满足则继续；有违规回步骤 4 修订。

### 7. 回填状态（双写）
检查通过后，`status` 从 `doing` 改 `done`，改两处：
- ① 项目 `translation_queue.csv` 该行；
- ② 根 `translation_queue.csv` 中 `<本项目名>,<本篇名>` 那一行。

### 8. 追加日志
在本文件「运行日志」追加一行。

### 9. 循环
回到步骤 2，取下一篇 `todo`，直到全部 `done`。

---

## 篇目清单

| # | 篇名 | 源文 | 大小 | 状态 |
|---|------|------|------|------|
| 1 | 序：不信神的半个世纪 | 0-preface.md | 167.6KB | done |
| 2 | 剧中人物 | 1-dramatis-personae.md | 1.0KB | done |
| 3 | 第一部 太初（公元前4004年） | 2-part-1-in-the-beginning.md | 58.3KB | done |
| 4 | 第二部 巴纳巴斯兄弟的福音（现代） | 3-part-2-the-gospel-of-the-brothers-barnabas.md | 94.9KB | done |
| 5 | 第三部 事情发生了（公元2170年） | 4-part-3-the-thing-happens.md | 80.5KB | done |
| 6 | 第四部 一位老绅士的悲剧（公元3000年） | 5-part-4-tragedy-of-an-elderly-gentleman.md | 115.3KB | done |
| 7 | 第五部 思之所极（公元31920年） | 6-part-5-as-far-as-thought-can-reach.md | 103.2KB | done |

---

## 运行日志

> 每次翻译完成后在此追加一行。

| 日期 | 篇目 | 结果 | 备注 |
|------|------|------|------|
| 2026-10-24 | 0-preface.md | pass | 历史完成，已归档 |
| 2026-10-24 | 1-dramatis-personae.md | pass | 历史完成，已归档 |
| 2026-10-24 | 2-part-1-in-the-beginning.md | pass | 30块双语对照落盘，check_bilingual校验通过 |
| 2026-10-24 | 3-part-2-the-gospel-of-the-brothers-barnabas.md | pass | 43块双语对照落盘，check_bilingual校验通过 |
| 2026-10-24 | 4-part-3-the-thing-happens.md | pass | 36块双语对照落盘，check_bilingual校验通过 |
| 2026-10-24 | 5-part-4-tragedy-of-an-elderly-gentleman.md | pass | 56块双语对照落盘，check_bilingual校验通过 |
| 2026-10-24 | 6-part-5-as-far-as-thought-can-reach.md | pass | 47块双语对照落盘，全剧终章，check_bilingual校验通过 |
