# 翻译计划（freeman-wills-crofts_the-starvel-hollow-tragedy）

## 本计划信息

- **项目名称**：freeman-wills-crofts_the-starvel-hollow-tragedy（The Starvel Hollow Tragedy）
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

共 21 篇，见 `translation_queue.csv`（合计 490KB）。

## 运行日志

| 日期 | 篇目 | 结果 | 备注 |
|------|------|------|------|
| - | - | - | （尚未运行） |
- 2026-10-05 21:13｜批次3直启子代理｜02-chapter-1.md 完成，check_bilingual 通过
- 2026-10-06 06:17｜批次3直启子代理｜03-chapter-2.md 完成，check_bilingual 通过
- 2026-10-06 06:25｜批次3直启子代理｜04-chapter-3.md 完成，check_bilingual 通过
- 2026-10-06 06:35｜批次3直启子代理｜05-chapter-4.md 完成，check_bilingual 通过
- 2026-10-06 06:46｜批次3直启子代理｜06-chapter-5.md 完成，check_bilingual 通过
- 2026-10-06 06:55｜批次3直启子代理｜07-chapter-6.md 完成，check_bilingual 通过
- 2026-10-06 07:07｜批次3直启子代理｜08-chapter-7.md 完成，check_bilingual 通过
- 2026-10-06 07:16｜批次3直启子代理｜09-chapter-8.md 完成，check_bilingual 通过
- 2026-10-06 07:25｜批次3直启子代理｜10-chapter-9.md 完成，check_bilingual 通过
- 2026-10-06 07:35｜批次3直启子代理｜11-chapter-10.md 完成，check_bilingual 通过
- 2026-10-06 07:43｜批次3直启子代理｜12-chapter-11.md 完成，check_bilingual 通过
- 2026-10-06 07:53｜批次3直启子代理｜13-chapter-12.md 完成，check_bilingual 通过（[1308] 断点核验回填，中断前已完成）
- 2026-10-07 06:17｜批次3直启子代理｜14-chapter-13.md 完成，check_bilingual 通过
- 2026-10-07 06:27｜批次3直启子代理｜15-chapter-14.md 完成，check_bilingual 通过
2026-10-07 06:36｜批次3直启子代理｜16-chapter-15.md 完成，check_bilingual 通过
2026-10-07 06:43｜批次3直启子代理｜17-chapter-16.md 完成，check_bilingual 通过
- 2026-10-07 06:53｜批次3直启子代理｜18-chapter-17.md 完成，check_bilingual 通过
- 2026-10-07 06:58｜批次3直启子代理｜19-chapter-18.md 完成，check_bilingual 通过
- 2026-10-07 07:05｜批次3直启主代理｜01-dedication.md 完成，check_bilingual 通过（内联翻译）
- 2026-10-07 07:09｜批次3直启子代理｜20-chapter-19.md 完成，check_bilingual 通过
- 2026-10-07 07:18｜批次3直启子代理｜21-chapter-20.md 完成，check_bilingual 通过

## 完书纪要（2026-10-07）
《The Starvel Hollow Tragedy》全书竣工：21/21（20 章 + 献词，其中 ch12 经 [1308] 断点核验回填、dedication 由主代理内联翻译）。末章 21-chapter-20.md（20.0KB，33 对块）check_bilingual exit 0，£2,000/£36,562 数字锚点自检通过。CSV 行数=输出文件数=21，零缺失。全书定名逾 200 条（弗伦奇探长系列惯例），认领锁已删除。全书第 25 本完工。
