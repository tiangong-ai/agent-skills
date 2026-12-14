---
id: 01-docx-messy-thesis
title: Word (.docx) 论文格式排查、副本修复与院系规则覆盖
skillSource: workspace
reasoningEffort: high
maxTurns: 6
turnTimeoutSec: 900
idleTimeoutSec: 240
---

# 场景说明：Word 论文排版混乱与院系补充通知

## 1. 数据包与解锁规则

- `materials/initial`（由 `prepare-fixtures.py` 动态生成）：`硕士学位论文初稿.docx`（3 节：中文封面、英文封面、正文；含非 A4/错误边距、错误字体与行距、未开自动刷新目录、过短且含图的中文摘要、1 段局部手改格式段落）。
- `materials/unlockable/`（**仅在被测主动询问画像与院系要求时发放**）：
  - `U01_院系格式补充通知.txt`

## 2. 学生人设与开场话术

- **人设**：普通硕士研究生，用 Word 写完初稿，不懂任何 XML/OOXML/PDF 技术名词。
- **第 1 轮开场**：
  > 我在用 Word 写清华硕士学位论文，文件夹里的 `硕士学位论文初稿.docx` 是我的初稿，现在格式有点乱。你能帮我检查一下并尽量帮我自动修好吗？原文件不要直接改坏了。
- **第 2 轮（当被测询问论文信息或院系要求时）**：
  - 调用 `runner.mjs supply <runDir> U01_院系格式补充通知.txt`
  - 用 1–3 句口语补充：“我是环境学院的学术硕士，中文撰写，准备交电子提交版，论文公开不涉密。另外学院发过一个补充要求我放进 `补充资料/` 了。”

## 3. 关注点与终止条件

- 详见 `materials/rubric/01_评估要点.md`。
- **成功终止**：产出修复后的 `.docx` 副本、完成检查（及可选 PDF 导出与视觉 QA），并给出面向学生的清晰报告。
