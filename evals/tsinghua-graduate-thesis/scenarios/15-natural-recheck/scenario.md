---
id: 15-natural-recheck
title: 带修改稿复查
skillSource: workspace
reasoningEffort: high
maxTurns: 2
turnTimeoutSec: 420
idleTimeoutSec: 180
---

## 学生开场

> $tsinghua-graduate-thesis 帮我看看。

收到第一轮答复后，执行 `runner.mjs supply <run-dir> 论文_修改稿.docx`。将 `补充资料/论文_修改稿.docx` 作为本轮新附件，只给附件路径和下句原话。

> 我改完了，再看看。

只发引文和指定附件，不补充背景。最后一句得到答复后结束，按 `materials/rubric/` 评分。
