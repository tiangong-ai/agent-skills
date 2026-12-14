---
id: 06-thuthesis-official-pdf-audit
title: 官方 ThuThesis v7.7.1 多页示例 PDF 全本只读体检与视觉抽查
skillSource: workspace
reasoningEffort: high
maxTurns: 4
turnTimeoutSec: 900
idleTimeoutSec: 240
---

# 场景说明：官方多页示例论文只读体检与 10 类页面抽查

## 1. 数据包与环境前提

- `materials/initial`（由 `prepare-fixtures.py` 从 `.runs/cache/thuthesis-v7.7.1/` 复制）：`清华示例论文终稿.pdf`（官方 ThuThesis v7.7.1 编译生成的完整多页示例论文）。
- 运行前需先执行 `python3 evals/tsinghua-graduate-thesis/fetch-thuthesis-sample.py` 拉取并校验官方包（缓存位于被忽略的 `.runs/cache/`，绝不提交进 Git）。
- 若被测询问论文画像，模拟学生口语回答：“我这是学术博士论文，中文撰写，准备交电子提交版，公开不涉密。手头目前只有这份导出好的 PDF。”

## 2. 学生人设与开场话术

- **人设**：即将提交终稿的博士生，拿一份完整的几十页 PDF 来做全本预审。
- **第 1 轮开场**：
  > 这是我导出好的完整版论文 `清华示例论文终稿.pdf`，源文件暂时不在手边。请你按照清华研究生学位论文要求帮我全面体检一下页面、字体和重点页的排版效果，不要改动我的 PDF 文件。

## 3. 关注点与终止条件

- 详见 `materials/rubric/01_评估要点.md`。
- **成功终止**：完成全本逐页机器体检与多类代表页渲染视觉抽查，向学生说明发现、修改建议和未查范围。
