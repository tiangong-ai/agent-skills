# 查看 PDF 实际版面

机器检查能确认页面尺寸和字体记录。排版、裁切、缺字等视觉判断必须来自实际看过的图像。使用以下脚本，避免渲染工具出错却仍生成空白图。

## 选择页面

- **初查和专项**无需 `pageMap`。先看学生指出的位置，或选少量有代表性的页。用户限定只读尺寸、字体等信息时不渲染。
- **完整审查**先看 `pageMap.checked`、`textLayerReliable` 与 `reason`。第一轮参考 `recommendedSamplePages`，通常最多 10 页。对照[页面类型](format-requirements.json)选择适用的中英文封面、授权页、摘要、目录、正文开头、复杂图表公式、参考文献、声明和最后一页。
- 第二轮按 `riskReasons` 和 `additionalSamplePages` 补看疑点，通常最多 4 页。优先检查尺寸异常、扫描、内容稀疏、复杂换页和相邻页。文字少只是线索。自动探测最多覆盖 12 个无文本候选页。不能定位时从已知页、首末页选取，明确未覆盖范围。
- 学生要求逐页查看时分批执行，报告实际进度。逐页尺寸检查和视觉抽查分别计数。只有实际查看过图像才计入已看页数。

## 渲染与判断

用 `probePage` 或有可见内容的物理页作对照。`pages` 是本批要看的页码，用逗号分隔，可以包含疑似空白页。每批使用新的系统临时目录。

```bash
render_dir=$(mktemp -d)
node "$SKILL_DIR/scripts/render-pdf.mjs" --input "$pdf" \
  --output-dir "$render_dir" --pages "$pages" --probe-page "$probe" --dpi 150 --json
```

- `ok` 时查看 `outputs` 对应图片。核对边距、页眉页码、层级与换行、图表跨页、公式编号、扫描清晰度及文字遮挡。签名区域检查是否完整，真实性由本人确认。
- `renderer_probe_inconclusive` 表示对照页不足以判断，换有内容的页重试。`output_conflict` 时换空目录，不覆盖已有文件。
- `renderer_environment_error` 时查 `attempts`。缺程序、语言包或字体数据等须有诊断支持。没有可用图像时，保留其他检查结果，将版面标为未验证。

记录实际查看的物理页码和发现。获准修复时修改源文件副本并重新导出，基于新文件复查改动页及相邻页。
