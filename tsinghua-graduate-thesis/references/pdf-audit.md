# PDF 只读审计

原件只读。检查前后核对 SHA-256。对仅有的 PDF 不重打包、裁剪或直接修补。需要修改时告诉用户如何返回 Word 或 LaTeX 操作。

## 初查

用 `node "$SKILL_DIR/scripts/audit-pdf.mjs" --input "$pdf" --initial --json`。核对实际检查页数、纸张、加密和字体表。此命令不抽取正文、不渲染，不能判断页码、空白页或整体版式。若没有可解析字体，说明无法判断字体，按[视觉 QA](visual-qa.md)抽看少量页面再描述可见内容。只报告亲眼查看过的页，未明确用途时不建议直接删页。

## 专项检查

仅查纸张尺寸时用 `audit-pdf.mjs --input "$pdf" --sizes-only --json`。核对 `perPageChecked/pages`、`sizesComplete`、`nonA4Pages` 和 `landscapePages`，不读取页面文字或渲染。

仅核查字体使用 `--fonts-only`。只报告字体清单、嵌入、替代候选和文字映射情况。没有可解析字体时说明无法判断，缺少 ToUnicode 不等于缺字。此模式不会读取页面文字或检查版式，不能用于全篇结论。

## 完整审计

按 [Skill 入口](../SKILL.md) 确认完整画像与院系例外，生成规则清单。将下方用途改为实际的 `print` 或 `electronic`。需要 `pdfinfo`、`pdffonts`，页面定位需 `pdftotext`，图像判断需健康的 `pdftoppm`。

```bash
node "$SKILL_DIR/scripts/audit-pdf.mjs" --input "$pdf" \
  --output-mode electronic --json > "$work/audit.json"
```

1. 查 `pdfInfo.sizesComplete` 和 `perPageChecked/pages`。未查全须披露缺口。核对 `nonA4Pages`、横向页与审批例外，记录加密状态。逐页尺寸独立分批读取，超过 500 页仅停止全文定位。
2. 查 `fonts.parseComplete`、嵌入状态、替代候选和缺少文字映射的字体。字体表是全篇信息，未定位到具体页的发现标为“全文”，不要猜页码。核对元数据，避免泄露无关个人信息。`bookmarksChecked: false` 保留原值，另行核对的书签单独列证据。
3. 查 `pageMap` 并完成[视觉 QA](visual-qa.md)。`blankPages` 仅收录同一渲染器有非空对照且未检出可见像素的页。`visibleNonTextPages` 有可见内容，可能是扫描页。`unverifiedPages` 尚不能判断。未检查、文字映射不可靠或有 `reason` 时，空列表不能证明没有空白页。打印版右页起始和院系要求优先，未经核对不得建议删页。
4. 依[最终审查清单](final-review.md)汇总证据，依[回复参考](response-template.md)交付。源配置、模板版本和可复现性无法由 PDF 验证。存在明确不符合项时先列必改项，即使只读审计也要给出具体返源步骤。
