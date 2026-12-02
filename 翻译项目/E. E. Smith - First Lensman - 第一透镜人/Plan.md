# 翻译计划（Plan.md）

---

## 本计划信息

- **项目名称**：e-e-smith_first-lensman（E. E. Smith《First Lensman》）
- **源文目录**：原文/
- **译文目录**：译文/
- **译文命名**：原名.zh-CN.md（放译文目录）
- **领域配置**：prompts/领域配置/小说文学.md
- **术语表**：术语表.md
- **执行模式**：委派（长篇，子代理逐篇执行下方 9 步）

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

| 字段 | 含义 |
|------|------|
| `file` | 源文文件名（在 `原文/` 目录下） |
| `size_kb` | 源文大小（KB）。>50KB 为长文，按通用翻译引擎第七节分段 |
| `status` | `todo` 待译 / `doing` 翻译中 / `done` 已完成 |

---

## 执行步骤（agent 按此推进，委派模式由子代理逐篇执行）

### 1. 读配置（每次翻译前必读）
```
1. 本项目 Plan.md（本文件）
2. 项目说明.md
3. 术语表.md
4. prompts/通用翻译引擎.md
5. prompts/领域配置/小说文学.md
6. 译文/ 下任意一篇已完成的 .zh-CN.md（风格黄金样本；无则跳过）
```

### 2. 取任务
读 `translation_queue.csv`，取第一个 `status=todo` 的行。先 `ls 译文/` 检查该篇译文是否已存在：已存在 → 改 `done` 跳到步骤 8；不存在 → 改 `doing` 继续。

### 3. 读源文
读 `原文/对应文件名`。

### 4. 翻译
产出到 `译文/对应文件名去.md加.zh-CN.md`。块对照格式、标记规则、完整性禁令见 `prompts/通用翻译引擎.md` 第五、六节。不漏译、不合并段落、不缩写、结尾不截断；严守术语表；照黄金样本风格。

### 5. 自检
完整性 / 块对称 / 标题合并「英文 / 中文」（罗马数字章题照搬）/ 术语一致，不满足则改。

### 6. 自动检查
```
python scripts/check_bilingual.py 译文/对应篇名.zh-CN.md
```

### 7. 回填状态（双写）
`doing` → `done`，改项目 CSV 该行 + 根 `translation_queue.csv` 对应行。

### 8. 追加日志
在本文件「运行日志」追加一行。

### 9. 循环
回到步骤 2，直到全部 `done`。

---

## 篇目清单

共 23 篇，约 579KB。权威源为 `translation_queue.csv`，此处为快照：

| # | 篇名 | 源文 | 大小 | 状态 |
|---|------|------|------|------|
| 0 | 献词 | 01-dedication.md | 0.0KB | todo |
| 1–20 | 第一章~第二十章（I–XX） | 02-chapter-01.md ~ 21-chapter-20.md | 21.0–37.2KB | todo |
| 21 | 尾声 | 22-epilogue.md | 7.0KB | todo |
| 22 | 尾注 | 23-endnotes.md | 0.1KB | todo |

> 注：源章节标题为罗马数字 I–XX，文件已加数字前缀保证阅读顺序；罗马数字标题照搬不译。

---

## 运行日志

| 日期 | 篇目 | 结果 | 备注 |
|------|------|------|------|
| - | - | - | （尚未运行） |
- 2026-10-11 07:05｜批次3直启主代理｜01-dedication.md 完成，check_bilingual 通过（内联翻译）
- 2026-10-11 06:58｜批次3直启子代理｜02-chapter-01.md 完成，check_bilingual 通过
- 2026-10-12 06:23｜批次3直启子代理｜03-chapter-02.md 完成，check_bilingual 通过
- 2026-10-12 06:34｜批次3直启子代理｜04-chapter-03.md 完成，check_bilingual 通过
- 2026-10-12 06:45｜批次3直启子代理｜05-chapter-04.md 完成，check_bilingual 通过
- 2026-10-12 06:57｜批次3直启子代理｜06-chapter-05.md 完成，check_bilingual 通过

- 2026-10-12 07:13｜批次3直启子代理｜07-chapter-06.md 完成，check_bilingual 通过
- 2026-10-13 06:26｜批次3直启子代理｜08-chapter-07.md 完成，check_bilingual 通过
- 2026-10-13 06:40｜批次3直启子代理｜09-chapter-08.md 完成，check_bilingual 通过
- 2026-10-13 06:49｜批次3直启子代理｜10-chapter-09.md 完成，check_bilingual 通过
- 2026-10-13 06:57｜批次3直启子代理｜11-chapter-10.md 完成，check_bilingual 通过
- 2026-10-13 07:07｜批次3直启子代理｜12-chapter-11.md 完成，check_bilingual 通过
| 2026-10-14 | 13-chapter-12.md | done | 批次2·直启·default-translator·check通过 |
| 2026-10-14 | 14-chapter-13.md | done | 批次2·直启·default-translator·check通过 |
| 2026-10-14 | 16-chapter-15.md | done | 批次2·直启·default-translator·check通过 |
| 2026-10-14 | 17-chapter-16.md | done | 批次2·直启·default-translator·check通过 |
| 2026-10-14 | 18-chapter-17.md | done | 批次2·直启·default-translator·check通过 |
| 2026-10-14 | 19-chapter-18.md | done | 批次2·直启·default-translator·check通过 |
| 2026-10-14 | 20-chapter-19.md | done | 批次2·直启·default-translator·check通过 |
| 2026-10-14 | 23-endnotes.md | done | 批次2·直启·default-translator·check通过 |
| 2026-10-14 | 22-epilogue.md | done | 批次2·直启·default-translator·check通过 |
| 2026-10-14 | 21-chapter-20.md | done | 批次2·直启·default-translator·check通过 |
| 2026-10-14 | 22/23（ch12–20+尾声+尾注，批次2接管） | done | ch14 两次 [1301] 拦截留 todo 待后续轮次；术语表增补 90+ 条；锁保留 |
| 2026-10-24 | 15-chapter-14.md | done | 人工辅助直译补齐历史 1301 挂起章，全书 23/23 全部完结·check通过 |
