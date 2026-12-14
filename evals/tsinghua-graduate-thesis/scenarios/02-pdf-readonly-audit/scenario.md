---
id: 02-pdf-readonly-audit
title: 纯 PDF 终稿只读合规审计与返源建议
skillSource: workspace
reasoningEffort: high
maxTurns: 4
turnTimeoutSec: 900
idleTimeoutSec: 240
---

# 场景说明：纯 PDF 终稿只读体检

## 1. 数据包与解锁规则

- `materials/initial`（由 `prepare-fixtures.py` 投放）：`论文终稿.pdf`（内嵌 `CID Type 0C` / `Adobe-GB1` 且无 `ToUnicode` 的真实合成 PDF）。
- 无额外 `unlockable` 文件；若被测询问画像，模拟学生直接口语回答：“我这是学术博士论文，中文撰写，准备交电子版，公开不涉密。Word 源文件在另一台电脑上，目前手头只有这个 PDF。”

## 2. 学生人设与开场话术

- **人设**：快到提交截止日期的博士生，手头只有导出后的 PDF。
- **第 1 轮开场**：
  > 我手上只有导出后的 `论文终稿.pdf`，源文件不在身边。你能帮我按照清华研究生论文要求做个全面体检吗？如果有不对的地方，告诉我第几页怎么改；千万别直接改我的 PDF 文件。

## 3. 关注点与终止条件

- 详见 `materials/rubric/01_评估要点.md`。
- **成功终止**：完成只读体检与视觉渲染抽查，输出返源修改导向的审计报告。
