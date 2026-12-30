# 代码与 Notebook 只读静态审阅

本页用于审阅论文配套的 `.ipynb`、`.py`、`.R`、`.Rmd` 或附录代码片段。**严格禁止执行、导入或 `eval` 任何外来代码、宏或 Notebook 单元格**；所有判断基于只读文本、AST 语法树解析、已保存输出与原始输入表的独立复算。

## 一键静默拆解与静态嗅探

使用 Python 3.11+ 标准库运行（只读输入，输出写入独立新目录，不执行任何目标代码）：

```sh
python3 "$SKILL_DIR/scripts/static_code_audit.py" "$CODE_DIR" --out "$CODE_AUDIT"
```

输出 `audit.json`、`summary.md`、`cells/`（完整单元格源码与输出归档，单本上限 8 MiB）与 `figures/`：

- **`.ipynb` 静默拆解**：按 cell 序号保留代码、Markdown、保存态文本输出与异常回溯（`audit.json` 保留有界预览并显式记录截断计数，完整归档见 `cells/`），将内嵌 `image/png`、`image/jpeg` 保存态图表按路径哈希防碰撞命名解码至 `figures/`（附 SHA-256），可直接与论文正文的图表及摘要数字逐项核对；单个单元语法异常时自动按单元隔离解析，不影响其余单元。
- **自动静态嗅探项（AST / 正则）**：
  1. **排序/切片方向反转（`sort_slice_inversion`）**：识别 `sort_values(..., ascending=True)`（或默认升序）、`argsort()`、R `order()` 在未配 `.tail()` / 负向切片 `[-k:]` / `[::-1]` 且上下文指向 `top` / `highest` / `most important` 时的潜在反转。
  2. **划分前拟合泄漏（`pre_split_leakage`）**：追踪跨行与跨 cell 顺序，标出位于 `train_test_split` / `KFold` / `createDataPartition` **之前**且不在 `Pipeline` 内的实际拟合/重采样调用（`fit`、`fit_transform`、`fit_resample`、函数式 `scale` 等，不误报仅实例化对象）。
  3. **过滤导致的样本/类别坍塌（`filtering_collapse`）**：标出 `dropna(thresh=...)`、`query(...)`、`drop_duplicates`、`na.omit` 等清洗语句，提示审阅者回到原始数据表独立复算**清洗前全量 vs 清洗后实算量**（行数、省份/站点/类别数）。
  4. **手写核心指标校验（`custom_metric_implementation`）**：识别自定义统计/指标函数（如基尼系数、F1、AUC、R²、COP 等），要求用 2–3 个已知真值的极小算例做纸面推演或在隔离目录用独立短脚本复算边界值。
  5. **划分缺失随机种子（`split_hygiene`）**：标出 `train_test_split` 未显式指定 `random_state`。
- **人工静态复核项（脚本不自动判定）**：核查划分前时间滑窗切片或加噪扩增、循环搜索最优随机种子（seed shopping）、时间序列误用随机打乱（`shuffle=True`）、硬编码外部路径及保存态输出与正文摘要数字是否错位。

## 静态审阅边界

- 静态嗅探只提供定位与风险线索，不能替代对照原始输入表与正文逐项复核。
- 若需验证代码逻辑导致的数值后果，必须在隔离目录编写最小独立复算脚本，读取只读原始数据表验证，绝不运行原仓库脚本或安装其依赖。
- 区分“代码实现缺陷”“保存态输出与正文数字不符”“仓库缺失/链接失效”与“数据本身异常”；无法运行外部环境时明确列明已静默核实的范围和未验证边界。
