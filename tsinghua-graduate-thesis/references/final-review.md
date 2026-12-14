# 完整审查

## 确认适用要求

根据学生已确认的信息选择规则。学位用 `master|doctor`，类别用 `academic|professional`，语言用 `chinese|english`，用途用 `print|electronic`，保密状态用 `public|secret`，文件类型用 `latex|docx|pdf`。打印版和电子版分别检查。按[来源与版本](source-policy.md)处理院系例外，说明影响。

```bash
work=$(mktemp -d)
node "$SKILL_DIR/scripts/requirements.mjs" --degree "$degree" --degree-type "$degree_type" \
  --language "$language" --output "$mode" --secrecy "$secrecy" \
  --source-format "$format" --format json > "$work/rules.json"
```

已知引用体例时可加 `--citation-style numeric` 或 `--citation-style author-year`。未知时两套规则以条件项列出，根据文稿实际体例选择。按需用 `--categories` 限定类别。单条查询用 `--id` 即可，留意返回的适用条件。

## 逐项核实

- **身份和结构**。核对中英文封面、培养单位、专业领域、导师与评阅方式。按适用条件检查名单、授权、中英文摘要、目录、清单、符号表、正文、文献、附录、致谢、声明、简历与成果、评语和决议的顺序。查找示例文字、缺项和重复页。
- **页面和样式**。分别检查封面和正文边距、纸张与方向、字体字号、段落和多级标题。核对前置部分、正文的页眉页码切换与打印留白。目录和引用更新后检查目标与页码。
- **图表和文献**。核对题注、跨页、公式与附录编号、脚注、文内引用和文献表的一致性。检查未定义引用、失效链接、书签顺序、附件和元数据。
- **真实性和隐私**。签名和审批材料须有真实来源。检查涉密信息出现的位置和交付范围。
- **生成与版面**。需要交付源文件时核对构建或转换记录。对最终 PDF 分别核对[机器检查](pdf-audit.md)的覆盖范围和[实际查看的页面](visual-qa.md)。仅有 PDF 时源设置和重建过程未验证。预览不能证明最终输出效果。

## 内部记录与汇总

按同一版本和用途合并证据。可用 `--audit` 和 `--docx`（只读检查或实际修复 JSON）之一或两者。合并前核实 PDF 确由对应源稿导出。`--requirements` 和 `--observations` 可选。

```bash
node "$SKILL_DIR/scripts/review-report.mjs" --audit "$work/audit.json" \
  --requirements "$work/rules.json" --observations "$work/notes.json" --json
```

观察文件包含 `inputSha256` 和 `items` 数组。哈希取受检 PDF 的 `inputSha256`，仅有 Word 时取副本的 `outputSha256` 或受检原件的 `sha256`。每条记录包含以下字段。

| 字段 | 取值与含义 |
| --- | --- |
| `ruleId`、`message` | 清单中的规则编号和本稿的实际发现 |
| `result` | `pass` 符合、`fail` 不符合、`unknown` 未验证、`not_applicable` 不适用 |
| `evidence` | `source` 源文档、`visual` 看图、`human` 人工确认、`assessment` 依据机器结果作出的判断。`machine` 留给脚本 |
| `pages` | 看图时必填实际查看的 PDF 物理页码数组。全篇信息省略 |
| `repairStatus` | `not_needed` 无需修复、`pending` 待修复、`confirm` 待确认、`fixed` 已修复并复检。不符合项用 `pending` |

`assessment` 可引用已确认的电子版空白页、非 A4 页、字体表或元数据，不能代替看图、书签核对或复检。仅使用成功的汇总。`summary` 统计观察项，同一规则可有多条，不能直接当作缺陷数或整篇结论。核对 `coverage` 的缺口，按[回复建议](response-template.md)交付。
