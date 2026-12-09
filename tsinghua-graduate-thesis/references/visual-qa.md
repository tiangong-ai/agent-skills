# PDF 视觉 QA

机器检查不能证明页面看起来正确。每次最终编译后都要渲染代表页并实际查看。

## 预检与单次跳页渲染

```bash
SKILL_DIR='/absolute/path/to/tsinghua-graduate-thesis'
node "$SKILL_DIR/scripts/audit-pdf.mjs" --input thesis.pdf --json
render_dir=$(mktemp -d "${TMPDIR:-/tmp}/tsinghua-thesis-render.XXXXXX")
node "$SKILL_DIR/scripts/render-pdf.mjs" \
  --input thesis.pdf \
  --output-dir "$render_dir" \
  --pages 1,3,7,9,11,17,21,26,31,34 \
  --probe-page 1 \
  --dpi 150 \
  --json
```

`audit-pdf.mjs` 会只读汇总 `pdfinfo`（含逐页 A4 检查）、`pdffonts`（嵌入、子集、`ToUnicode` 与替代字库检测）以及 `pageMap`（`blankPages`、`detectedRoles` 和最多 10 页的 `recommendedSamplePages`）。要求 A4 页面、预期页数与空白页策略、字体嵌入、书签/元数据和非加密状态符合本次提交要求；不要依赖文本抽取判断版式，也不要自己写 bash/Python 循环逐页扫描 PDF。

`--probe-page` 必须是已知含可见文字或图形的页面。**只针对 `pageMap.recommendedSamplePages`（或最多 10 个代表页）使用 `--pages` 一次渲染至 `mktemp -d` 系统临时目录**（绝不把整本几十页论文全量渲染为 PNG，也绝不把临时截图或中间文件写进用户论文目录）。需要锁定 renderer 时可重复传入 `--candidate /absolute/path/to/pdftoppm`；未传时脚本依次检查 `PDFTOPPM`、`PATH` 和常见 Homebrew 位置。

## 抽查预算与止损规则

- **单次渲染、分批看图**：每步只查看 2–3 张代表页截图（避免单步传图过多被环境丢弃后触发逐张重看循环），**已查看过的同一页 PNG 不要重复反复读取**，**全部视觉看图总计不超过 5 步**。
- **严禁微观裁图或 `fitz` 测量脚本**：禁止自写 `PyMuPDF`/`fitz`/`Pillow`/`pdftotext -bbox-layout` 脚本测量边界像素，也不要为了亚磅级偏差裁切 `crop` 局部小图；看清代表页显性排版问题后立即收口或进入修复/报告阶段。

## Renderer 健康门禁

不要直接调用裸 `pdftoppm` 做最终审查。某些被移动后的 Poppler 运行时找不到 `poppler-data`，会在退出码仍为 0 时生成空白图片。helper 会用真实 PDF 页面探测候选 renderer，并把以下错误视为运行环境故障：

- `Missing language pack`
- `Unknown font tag`
- `No font in show` / `No font in show/space`
- `Couldn't find ... CMap file`
- 已知非空探测页没有足够可见像素

只有 JSON 结果为 `status: "ok"` 才能查看其 `outputs` 并继续视觉结论。若所有候选均失败，结果为 `renderer_environment_error`：停止本轮视觉判定，修复/提供健康 renderer 后重跑，并把论文状态记为“未验证”。不得据空白输出报告“论文缺字”，也不得为迎合故障截图修改 LaTeX 源。

## 必看页面角色

从 [格式要求清单](format-requirements.json) 的 `visualReview.pageRoles` 选择：中文封面、英文封面、授权页、中文摘要、目录、正文第一页、包含图表公式的复杂页、参考文献、声明页和最后一项材料。缺少某类页面时记录“不适用”，不要用别的页面冒充。

每页检查：

- 裁切、页面尺寸、边距、居中和左右页位置
- 中文/西文字体、字号层级、行距、字距与粗细
- 页眉、页脚、页码制式和重置点
- 长标题换行、目录悬挂、图表题注、公式编号和参考文献悬挂缩进
- 扫描页清晰度、方向、裁切、页眉页码叠加与签名真实性
- 缺字、乱码、黑块、重叠、溢出、孤行、意外空页或低分辨率图片

## 迭代规则

- **LaTeX 模式**：发现缺陷后回到 LaTeX 源或配置修复，重新完整编译，再渲染受影响页以及相邻页。
- **Word (`.docx`) 模式**：回到 `.docx` 修复副本调整节属性、样式或域，重新导出 PDF（`scripts/docx-to-pdf.mjs` 或 Microsoft Word）后再渲染复查。
- **PDF 只读审计模式**：绝不直接编辑最终 PDF；逐条输出“页码 + 规则 ID + 缺陷 + 返源修复建议”。

无论哪种模式，都不要直接编辑最终 PDF 来掩盖源文件问题。

只有 helper 确认 renderer 健康，且最新一轮代表页检查没有可见缺陷，才能将视觉状态标记为“已验证”。如最终字体环境（例如替代 TeX 字库或非 Windows Word/LibreOffice 导出）、院系专用规则、真实扫描页、可编辑源文件或健康 renderer 缺失，只能标记“有条件通过”或“未验证”。
