# 翻译计划（freeman-wills-crofts_the-sea-mystery）

## 本计划信息

- **项目名称**：freeman-wills-crofts_the-sea-mystery（The Sea Mystery）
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

共 20 篇，见 `translation_queue.csv`（合计 421KB）。

## 运行日志

| 日期 | 篇目 | 结果 | 备注 |
|------|------|------|------|
| - | - | - | （尚未运行） |

- 2026-09-29 07:22｜批次3直启子代理｜01-chapter-1.md 完成，check_bilingual 通过
- 2026-09-29 12:38｜批次3直启子代理｜02-chapter-2.md 完成，check_bilingual 通过
- 2026-09-29 12:46｜批次3直启子代理｜03-chapter-3.md 完成，check_bilingual 通过
- 2026-09-29 12:53｜批次3直启子代理｜04-chapter-4.md 完成，check_bilingual 通过
- 2026-09-29 12:59｜批次3直启子代理｜05-chapter-5.md 完成，check_bilingual 通过
- 2026-09-29 13:07｜批次3直启子代理｜06-chapter-6.md 完成，check_bilingual 通过
- 2026-09-29 13:17｜批次3直启子代理｜07-chapter-7.md 完成，check_bilingual 通过
- 2026-09-29 13:24｜批次3直启子代理｜08-chapter-8.md 完成，check_bilingual 通过
- 2026-09-29 13:35｜批次3直启子代理｜09-chapter-9.md 完成，check_bilingual 通过
- 2026-09-30 06:15｜批次3直启子代理｜10-chapter-10.md 完成，check_bilingual 通过
- 2026-09-30 06:23｜批次3直启子代理｜11-chapter-11.md 完成，check_bilingual 通过
- 2026-09-30 06:31｜批次3直启子代理｜12-chapter-12.md 完成，check_bilingual 通过
- 2026-09-30 06:40｜批次3直启子代理｜13-chapter-13.md 完成，check_bilingual 通过
- 2026-09-30 06:49｜批次3直启子代理｜14-chapter-14.md 完成，check_bilingual 通过
- 2026-09-30 06:54｜批次3直启子代理｜15-chapter-15.md 完成，check_bilingual 通过
- 2026-09-30 06:59｜批次3直启子代理｜16-chapter-16.md 完成，check_bilingual 通过
- 2026-09-30 07:05｜批次3直启子代理｜17-chapter-17.md 完成，check_bilingual 通过
- 2026-09-30 07:17｜批次3直启子代理｜18-chapter-18.md 完成，check_bilingual 通过
- 2026-09-30 07:22｜批次3直启子代理｜19-chapter-19.md 完成，check_bilingual 通过
- 2026-09-30 07:35｜批次3直启子代理｜20-chapter-20.md 完成，check_bilingual 通过

## 完书纪要
- 2026-09-30 07:42｜批次3直启｜全书 20/20 章完成，check_bilingual 全部通过，锁已删除。第十三本完工。
