# PDF 只读检查

检查前后比对原件 SHA-256。只读 PDF。用物理页码和实测结果回答。生成软件和版本不能证明是哪处源文件设置造成的，通常不必提。学生问怎么改时，再说明该回到原稿的什么位置核对。

## 按范围选择

```bash
node "$SKILL_DIR/scripts/audit-pdf.mjs" --input "$pdf" --initial --summary --json
```

`--summary` 输出简报，位置使用 PDF 物理页码。没有提取文字或无法解析字体都不能证明页面空白。

- **初查**用 `--initial` 检查纸张、加密、元数据和字体。不抽取正文或生成页面图像，`pageMap` 为空。需要判断显示效果或文件没有可解析字体时，在用户允许的范围内[抽看页面](visual-qa.md)。
- **专项**将上述参数换成 `--sizes-only` 或 `--fonts-only`。前者只核对逐页尺寸，后者只读字体表。两者均不提取正文或渲染。核对空白页时按[实际版面检查](visual-qa.md)用 `render-pdf.mjs --check-ink` 对照页码、像素和图像。其他专项只取判断所需的证据。
- **完整审查**去掉 `--summary` 和范围参数，按已知用途加 `--output-mode print` 或 `--output-mode electronic`，将 JSON 保存至 `"$work/audit.json"`。依赖 `pdfinfo`、`pdffonts`，全文定位用 `pdftotext`，图像检查用 `pdftoppm`。

## 解读详细结果

需要查看下列详细字段时去掉 `--summary`。

- 以 `perPageChecked/pages` 和 `sizesComplete` 说明尺寸覆盖。核对 `nonA4Pages`、横向页与例外。超过 500 页会停止全文定位，尺寸仍独立分批检查。
- 核对 `fonts.parseComplete` 和嵌入情况。无字体记录时无法判断嵌入。缺少文字映射可能影响复制与搜索，不能据此认定缺字。全篇字体表和元数据不对应特定页码。书签树需单独核实。
- 完整审查结合 `pageMap` 做[视觉检查](visual-qa.md)。`visibleNonTextPages` 有可见内容，`blankPages` 经非空对照后未检出可见像素，`unverifiedPages` 仍待确认。抽样不全时空列表不代表全书无空白页。页面空白只能证明没有可见内容。先核实印刷留白用途和院系例外，再判断是否多余。

按[最终审查清单](final-review.md)汇总，区分可见问题与无法由 PDF 核实的源文件设置和重新生成过程。
