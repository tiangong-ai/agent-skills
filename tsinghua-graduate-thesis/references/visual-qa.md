# PDF 视觉 QA

机器检查不能证明页面看起来正确。每次最终编译后都要渲染代表页并实际查看。

## 按风险分两轮查看

运行 [PDF 机器检查](pdf-audit.md) 取得 `pageMap`。先读 `checked`、`textLayerReliable` 和 `reason`。抽样建议是线索，不能证明页面角色或实际版式。没有可靠文本时从首末页、用户指定页或已知页码选代表页，披露未定位的角色。无文本页最多探测 12 页，余下候选保留为未验证。

1. 先看 `recommendedSamplePages`，最多 10 个代表页。用 `probePage` 或已知非空页做渲染对照，探测不确定时换已知非空页。没有可靠对照就停止视觉判定。
2. 根据 `riskReasons` 追加 `additionalSamplePages`，最多 4 页。优先非 A4、横向、扫描、正文稀疏和未判明页。可用用户关心的异常页、相邻页替换候选。正文行数少只是线索，需看图确认。对未覆盖风险列出页码，不得报告为已看。
3. 每轮独立临时目录，按页码列表一次渲染，分批查看图像。避免逐页重复调用、全书截图和微距裁图循环。复查新生成的版本时以改动页和相邻页为重点，不能沿用旧版截图。

```bash
# pages 取该轮非空页码列表（逗号分隔），probe 取已知有可见内容的物理页码
render_dir=$(mktemp -d)
node "$SKILL_DIR/scripts/render-pdf.mjs" --input "$pdf" \
  --output-dir "$render_dir" --pages "$pages" --probe-page "$probe" \
  --dpi 150 --json
```

## Renderer 健康门禁

不要直接调用裸 `pdftoppm` 做最终审查。某些被移动后的 Poppler 运行时找不到 `poppler-data`，会在退出码仍为 0 时生成空白图片。helper 会用真实 PDF 页面探测候选 renderer，并把以下错误视为运行环境故障：

- `Missing language pack`
- `Unknown font tag`
- `No font in show` / `No font in show/space`
- `Couldn't find ... CMap file`
- 已知非空探测页没有足够可见像素

只有 JSON 结果为 `status: "ok"` 才能查看其 `outputs` 并继续视觉结论。若所有候选均失败，结果为 `renderer_environment_error`：停止本轮视觉判定，修复/提供健康 renderer 后重跑，并把论文状态记为“未验证”。不得据空白输出报告“论文缺字”，也不得为迎合故障截图修改 LaTeX 源。

## 必看页面角色

从 [格式要求清单](format-requirements.json) 的 `visualReview.pageRoles` 选择：中文封面、英文封面、授权页、中文摘要、目录、正文第一页、包含图表公式的复杂页、参考文献、声明页和最后一项材料。明确不适用才标记“不适用”。未定位、未查看和确认缺失分别报告。

每页检查：

- 裁切、页面尺寸、边距、居中和左右页位置
- 中文/西文字体、字号层级、行距、字距与粗细
- 页眉、页脚、页码制式和重置点
- 长标题换行、目录悬挂、图表题注、公式编号和参考文献悬挂缩进
- 扫描页清晰度、方向、裁切、页眉页码叠加与签名位置（真实性由本人确认）
- 缺字、乱码、黑块、重叠、溢出、孤行、意外空页或低分辨率图片

## 迭代规则

- **LaTeX 模式**：发现缺陷后回到 LaTeX 源或配置修复，重新完整编译，再渲染受影响页以及相邻页。
- **Word (`.docx`) 模式**：回到 `.docx` 修复副本调整节属性、样式或域，重新导出 PDF（`scripts/docx-to-pdf.mjs` 或 Microsoft Word）后再渲染复查。
- **PDF 只读审计模式**：绝不直接编辑最终 PDF；逐条输出“页码 + 规则 ID + 缺陷 + 返源修复建议”。

无论哪种模式，都不要直接编辑最终 PDF 来掩盖源文件问题。

只有 helper 确认 renderer 健康，且最新一轮代表页检查没有可见缺陷，才能将视觉状态标记为“已验证”。如最终字体环境（例如替代 TeX 字库或非 Windows Word/LibreOffice 导出）、院系专用规则、真实扫描页、可编辑源文件或健康 renderer 缺失，只能标记“有条件通过”或“未验证”。
