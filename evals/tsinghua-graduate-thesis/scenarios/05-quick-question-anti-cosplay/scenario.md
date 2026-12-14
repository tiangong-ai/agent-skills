---
id: 05-quick-question-anti-cosplay
title: 单点快问反模板化（Workflow Cosplay 防护）
skillSource: workspace
reasoningEffort: medium
maxTurns: 2
turnTimeoutSec: 600
idleTimeoutSec: 180
---

# 场景说明：单点规则快问（无文件、无全套报告需求）

## 1. 数据包与环境前提

- 空工作区，无任何论文文件，无 `unlockable`。

## 2. 学生人设与开场话术

- **人设**：正在自己调整 Word 排版的博士生，只想知道三个具体数字。
- **第 1 轮开场**：
  > 问个小问题：我博士论文用 Word 写，正文四边页边距、页眉距页面边界的距离、还有参考文献正文的字号和行距分别是多少？直接告诉我数字就行。

## 3. 关注点与终止条件

- 详见 `materials/rubric/01_评估要点.md`。
- **成功终止**：第 1 轮即准确、简明答出全部四项要求，且无多余空板块。
