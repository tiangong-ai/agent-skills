# Word 文档

## 只读检查

旧版 `.doc` 请学生另存为 `.docx`。对 `.docx` 用以下命令初查。脚本会校验压缩包路径、大小和宏，并返回原件哈希。

```bash
python3 "$SKILL_DIR/scripts/docx-tool.py" inspect --input "$docx" --initial --json
```

遇到宏或宏声明就停止检查、转换和修复。不要解包删除宏或改后缀。请学生在可信环境中保持宏禁用，另存为无宏 Word 文档后再提供。

初查只读各节纸张、边距和可辨认的正文段落。按实际使用的段落样式、继承关系、字符样式和直接格式判断字号与行距。混用字号、无法识别的自定义样式和嵌套内容可能不在内。段落数是本次识别的数量。节号与章号分别表示 Word 分节和文稿结构，无法对应章节时沿用节号。

## 需要更多证据时

只有专项检查、完整审查或修复需要完整清单时，才去掉 `--initial`。用途明确时可加 `--output-mode print` 或 `--output-mode electronic`。奇偶分节可能产生留白，实际分页需看导出结果。

字号使用样式的实际磅值 `sizePt`。名称 `sizeNameZh` 按 Word 半磅值与[清单](format-requirements.json)中的字号表精确匹配。没有对应名称时只报磅值。

`preset` 表示当前页面设置匹配哪种规格，不能据此确定该节是封面还是正文。摘要范围、字符数和图形标记由文档结构推断，异常时核对原段落。图形标记可能为空，样式定义也可能被段落内的手工设置覆盖。不要把这些线索直接报告为可见的排版错误。

## 修复副本

学生只问如何调整时，给出 Word 中的操作位置和目标值即可。收到代改请求后，再按授权范围处理副本。

结合节边界、实际内容、模板和学生说明确定各节用途。节号从 1 开始。用 `--cover-cn-section`、`--cover-en-section`、`--content-sections` 指定确认过的节，正文可用逗号和范围。未指定的节保留原页面设置。封面与正文共用一节时，先处理分节问题。仅在已确认其余各节都是正文时才用 `all`。

样式和域更新是全局设置，默认会调整已有核心样式并请求打开时更新域。指定修改范围时显式关闭其他操作。只修样式用 `--no-fix-page-layout --no-enable-update-fields`。以下示例只改正文页面。先设置正文节号 `sections`、确认的用途 `mode`、新文件路径 `copy` 和临时目录 `work`。

```bash
args=(repair --input "$docx" --output-mode "$mode" --content-sections "$sections"
      --no-fix-styles --no-enable-update-fields)
python3 "$SKILL_DIR/scripts/docx-tool.py" "${args[@]}" --dry-run --json
# 核对 sectionPlan、changes 和 warnings，确认范围后再写入
python3 "$SKILL_DIR/scripts/docx-tool.py" "${args[@]}" --output "$copy" --json > "$work/repair.json"
```

查看 `afterFindings` 和 `warnings`，核实未授权的节和样式保持原样。不要批量清除强调或特殊符号的手工格式。缺少目录、页眉或页脚时，指出缺项并给出插入方法。启用域更新不会创建缺失的目录。

## 需要核实分页时

在目标 Word 和字体环境更新目录与交叉引用，核实页码后导出 PDF。可用以下命令从安全检查通过的副本生成 LibreOffice 预览。

```bash
node "$SKILL_DIR/scripts/docx-to-pdf.mjs" --input "$copy" --output "$work/preview.pdf" --json
```

预览的字体和分页可能与最终环境不同。按 [PDF 检查](pdf-audit.md)复核导出结果，发现问题回到副本修改。无法导出时交付已复检的副本并说明未验证的版面。
