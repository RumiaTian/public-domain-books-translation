# 翻译计划（j-j-connington_mystery-at-lynden-sands）

## 本计划信息

- **项目名称**：j-j-connington_mystery-at-lynden-sands（Mystery At Lynden Sands）
- **源文目录**：原文/
- **译文目录**：译文/
- **译文命名**：原名.zh-CN.md（放译文目录）
- **领域配置**：prompts/领域配置/小说文学.md
- **术语表**：术语表.md

## 文件分工

| 文件 | 作用 | 谁来改 |
|------|------|--------|
| `项目说明.md` | 项目基本信息、领域配置 | 人工 |
| `术语表.md` | 翻译硬约束层，每篇译完补充新词 | agent / 人工 |
| `translation_queue.csv` | 任务队列（file,size_kb,status） | 翻译前改 doing，完成后改 done（双写根表） |
| `Plan.md`（本文件） | 执行步骤 + 运行日志 | agent 追加日志 |
| `原文/*.md` | 源文 | 不改 |
| `译文/*.zh-CN.md` | 译文产出（块对照双语） | 翻译 agent 产出 |

执行步骤按 `prompts/翻译计划模板.md`（9 步：读配置→取 todo→doing→读源文→翻译→自检→check_bilingual→双写 done→日志）。

## 篇目清单

共 18 篇，见 `translation_queue.csv`（合计 482KB）。

## 运行日志

| 日期 | 篇目 | 结果 | 备注 |
|------|------|------|------|
| 2026-10-02 | 01-chapter-1.md | 完成 | 首译定名并回填术语表（系列专名沿用《迷宫谋杀案》既定译名） |

- 2026-10-02 07:20｜批次3直启子代理｜01-chapter-1.md 完成，check_bilingual 通过
- 2026-10-02 07:33｜批次3直启子代理｜02-chapter-2.md 完成，check_bilingual 通过
- 2026-10-02 07:42｜批次3直启子代理｜03-chapter-3.md 完成，check_bilingual 通过

- 2026-10-02 11:20｜批次3直启子代理｜04-chapter-4.md 完成，check_bilingual 通过

- 2026-10-02 11:28｜批次3直启子代理｜05-chapter-5.md 完成，check_bilingual 通过
- 2026-10-02 11:38｜批次3直启子代理｜06-chapter-6.md 完成，check_bilingual 通过
- 2026-10-02 11:48｜批次3直启子代理｜07-chapter-7.md 完成，check_bilingual 通过
- 2026-10-02 12:05｜批次3直启子代理｜08-chapter-8.md 完成，check_bilingual 通过
- 2026-10-02 12:25｜批次3直启子代理｜09-chapter-9.md 完成，check_bilingual 通过

- 2026-10-02 12:22｜批次3直启子代理｜10-chapter-10.md 完成，check_bilingual 通过（[1308]中断后分支①回填：107 对块、覆盖率 0 缺失、103 锚点实存属误报）
- 2026-10-02 14:05｜批次3直启子代理｜11-chapter-11.md 完成，check_bilingual 通过
- 2026-10-03 06:33｜批次3直启子代理｜12-chapter-12.md 完成，check_bilingual 通过
- 2026-10-03 06:45｜批次3直启子代理｜13-chapter-13.md 完成，check_bilingual 通过
- 2026-10-03 07:03｜批次3直启子代理｜14-chapter-14.md 完成，check_bilingual 通过
- 2026-10-03 07:12｜批次3直启子代理｜15-chapter-15.md 完成，check_bilingual 通过
- 2026-10-03 07:20｜批次3直启子代理｜16-chapter-16.md 完成，check_bilingual 通过
- 2026-10-03 23:17｜批次3直启｜18-endnotes.md 完成，check_bilingual 通过

- 2026-10-03 23:31｜批次3直启子代理｜17-chapter-17.md 完成，check_bilingual 通过

## 完书纪要
- 2026-10-03 23:33｜批次3直启｜全书 18/18 项完成（17 章＋尾注），check_bilingual 全部通过，锁已删除。第十九本完工。

