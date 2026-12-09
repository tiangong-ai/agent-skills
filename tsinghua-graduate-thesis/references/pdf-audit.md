# PDF 终稿只读审计工作流

## 适用边界与红线

当学生仅能提供 `.pdf` 终稿（无论是 Word 导出还是 LaTeX 编译产物）而缺少可编辑源文件时，使用本只读审计工作流。

**硬性前置门禁**：进入步骤 1–3 前，必须确认用户已明确提供 `degree`、`degree-type`、`output` 和 `secrecy`。若有缺项，本轮不得运行 `requirements.mjs`、`render-pdf.mjs` 或多页内容扫描，更不要从 PDF 封面自猜画像；先按 [回复参考](response-template.md) 简短中文一次问清并立即结束本轮等待回复。

1. **严格只读**：记录输入 PDF 的文件路径、字节大小和 SHA-256；绝不直接修改、重打包、裁剪或覆盖用户 PDF 来掩盖格式缺陷。
2. **明确结论上限**：由于无法核对源配置、模板版本、域更新与干净重建可复现性，所有依赖源文档的条目必须标记为**“未验证”**，整体审计结论最高为**“有条件通过”**（若存在非 A4 页面、未嵌入字体、加密或健康渲染下可见版式缺陷，则按实测列出不通过项）。

## 1. 运行只读清单筛选

```bash
SKILL_DIR='/absolute/path/to/tsinghua-graduate-thesis'
node "$SKILL_DIR/scripts/requirements.mjs" \
  --degree master \
  --degree-type academic \
  --language chinese \
  --output electronic \
  --secrecy public \
  --source-format pdf \
  --format markdown
```

## 2. 机器体检（A4、字体、元数据）

运行只读体检脚本：

```bash
node "$SKILL_DIR/scripts/audit-pdf.mjs" \
  --input /path/to/thesis.pdf \
  --json
```

重点核对（一次调用 `audit-pdf.mjs --json` 即可全部获取；**严禁**自己写 `for i in ... pdftotext` / `pdffonts -f` / `pdfimages` 循环或 `python3 import fitz` 脚本扫描全本）：
- **页面尺寸与一致性**：是否全篇均为 A4（`595.28 x 841.89 pts` 纵向或获批准的横向页），逐页检查是否有混入 Letter 等非 A4 页。
- **空白页与代表页定位（`pageMap`）**：直接读取输出中的 `pageMap.blankPages`、`pageMap.detectedRoles` 与 `pageMap.recommendedSamplePages`，确定双面/电子空白页及后续抽查页码。
- **字体嵌入与替代**：是否存在 `embedded: false` 的未嵌入字体、非目标替代字库（如 `Fandol`、`Noto`、`Liberation`、`DejaVu` 等）或缺失 `ToUnicode` CMap 的字体。
- **加密与元数据**：是否处于未加密状态；`Title`、`Author` 等元数据是否齐全且未泄露无关个人或临时文件信息。
- **书签与目录定位**：`pdfinfo` 不会解析书签大纲树（`bookmarksChecked: false`），报告中明确说明并提示学生人工核对 PDF 书签顺序（中文封面 → 英文封面 → 名单 → 授权 → 中英文摘要 → 目录 → 清单/符号表 → 正文各章 → 参考文献 → 附录 → 致谢 → 声明 → 简历成果 → 评语 → 决议）。

## 3. 健康门禁渲染与代表页抽查

遵循 [PDF 视觉 QA](visual-qa.md)，直接用上一步 `pageMap.recommendedSamplePages`（最多 10 页）通过 `scripts/render-pdf.mjs` 的 `--pages` 一次性渲染至 `mktemp -d` 系统临时目录（禁止裸用 `pdftoppm`，也不写入用户论文目录）：

```bash
render_dir=$(mktemp -d "${TMPDIR:-/tmp}/tsinghua-thesis-render.XXXXXX")
node "$SKILL_DIR/scripts/render-pdf.mjs" \
  --input /path/to/thesis.pdf \
  --output-dir "$render_dir" \
  --pages 1,3,7,9,11,17,21,26,31,34 \
  --probe-page 1 \
  --dpi 150 \
  --json
```

硬性抽查预算与止损规则：
- **不超页、不超步**：只看 `recommendedSamplePages`（不超过 10 页），每次看图控制在 2–3 张（避免触发单步图片上限被丢弃），**全部视觉看图总计不超过 5 步**。
- **严禁微观裁图与边缘测量脚本**：禁止自写 `PyMuPDF`/`fitz`/`Pillow`/`pdftotext -bbox-layout` 脚本测量边距、字距，或裁切局部小图（如 `crop`）纠结 `<1pt` 误差；看完代表页后立即收口输出双层审计报告。

## 4. 审计报告格式（面向学生的返源修复导向）

遵循 [最终审查清单](final-review.md) 与 [回复参考](response-template.md) 的双层呈现规范：

1. **主报告按学生可读的顺序组织**：说明本轮严格只读且未修改原 PDF，按页码列出“页码与角色 → 问题白话描述（括号附 `ruleId`） → 回 Word/LaTeX 怎么改”（必要时引导其改提供 `.docx` 或 LaTeX 源码走对应工作流）。
2. **技术溯源附录放在文末**：集中放置输入 PDF 的 `SHA-256`、`audit-pdf.mjs` 的页面尺寸与字体明细（**必须如实保留 `audit-pdf.mjs` 的原始字段值如 `bookmarksChecked: false`，若另行核查了书签大纲须单独列明，不得把脚本原值改写为 `true`**）、视觉抽查页码清单，以及“已验证 / 有条件通过 / 未验证”三分级结论。
