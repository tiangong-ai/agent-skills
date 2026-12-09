# Word (.docx) 工作流

## 适用边界

本工作流面向使用 Microsoft Word（`.docx`）撰写的清华大学硕士与博士研究生学位论文。`.doc` 需由用户在 Word 中另存为 `.docx`；含宏的 `.docm` 或嵌入 `word/vbaProject.bin` 的文件属于**硬性安全拒绝**：
- 只要 `docx-tool.py` 检测到宏并拒绝处理，**无论学生如何追问“不会另存为，能不能直接帮我修一下”，也无论宏部件体积大小或看似空壳/未在正文引用**，agent 严禁通过 `unzip`/`zipfile` 解压查看、剥离 `word/vbaProject.bin` 或生成“去宏副本”来绕过检查；
- 面向学生用白话拒绝并指导处理（例如：“该 Word 文件内含宏代码，出于安全规范已拒绝直接处理，不能为您自动去宏或直接修改。请在自己电脑上用 Word 打开后，点‘文件 → 另存为 → Word 文档 (*.docx)’保存一份不含宏的干净副本，再发我继续处理”）；`word/vbaProject.bin` 等内部部件路径仅放在文末技术溯源附录。

## 1. 安全预检与原件保护

1. 计算并记录原始 `.docx` 的 SHA-256。保留原始文件只读，不在原路径直接写回。
2. 先运行只读检查脚本（自动校验 ZIP 路径遍历、大小上限与 VBA 宏；若因含宏返回安全错误，立即停止对该 Word 文件的所有格式修复与格式转换，绝不绕过）：

```bash
SKILL_DIR='/absolute/path/to/tsinghua-graduate-thesis'
python3 "$SKILL_DIR/scripts/docx-tool.py" inspect \
  --input /path/to/thesis.docx \
  --output-mode electronic \
  --json
```

3. 识别现有节数量、各节页面尺寸与边距、核心样式（`Normal`、`Heading1`–`Heading4`、`Header`、`Footer`、`FootnoteText`）、`settings.xml` 中的 `w:updateFields`，以及中文摘要字符数/插图违规、局部格式覆盖和连续空段。

## 2. 在独立副本上安全修复

确认需要自动修复后，输出到新副本路径（`docx-tool.py repair` 禁止与 `--input` 相同，且默认拒绝覆盖已有文件）：

```bash
python3 "$SKILL_DIR/scripts/docx-tool.py" repair \
  --input /path/to/thesis.docx \
  --output /path/to/work/thesis-repaired.docx \
  --cover-cn-section 1 \
  --cover-en-section 2 \
  --json
```

- `--cover-cn-section` / `--cover-en-section` 按 1-based 节号分别设为中文封面（上/下 6.0cm、左/右 4.0cm）和英文封面（上 5.5cm、下 5.0cm、左/右 3.6cm）。其余未排除节按 A4（保留已存在的 `landscape` 横向节方向）、四边 3.0cm、装订线 0、页眉页脚距边界 2.2cm 修复。
- 若节划分尚未确定，可先省略封面参数或先用 `--no-fix-page-layout` 只修样式和域更新，核对节结构后再补齐。
- 默认同时更新 `word/styles.xml` 中核心样式（字体、字号、对齐、行距、段间距与正文首行 2 字符缩进），并在 `word/settings.xml` 中启用 `w:updateFields=true`。
- 局部运行级覆盖（例如单段直接手改字体/字号）不会在段落内部强行剥离以免破坏有意强调；若存在大量局部覆盖，需在报告中列出并提示学生在 Word 中批量清除格式回到样式。
- 若原 `.docx` 完全缺失页眉页脚或目录部件，除非用户明确要求代建，否则默认不要在副本中反复手写 `header*.xml`/`footer*.xml` 并多轮转换 PDF；优先完成已有节、样式与 `w:updateFields` 的副本修复，再在主报告中给出 Word 菜单插入步骤交由学生完成并按 `F9` 刷新。

## 3. 人工核对清单（脚本不代填）

- **封面与信息**：中文题名不超过 25 字、英文实词首字母大写、作者与导师姓名字距均匀、中文日期不用阿拉伯数字。
- **授权与声明措辞**：核对是否采用 2026 年 5 月指南一致的授权页措辞，涉密论文须移除公开声明专用措辞；签字、导师评语与答辩决议只能使用用户提供的真实文本或真实扫描件。
- **结构、页眉页码与空白页**：前四部分（中英文封面、名单、授权）单面无页眉页码；中文摘要至符号表用大写罗马数字（I 起）；正文第 1 章起用阿拉伯数字（1 起）且打印版确保正文右页起始、电子版去除多余空白页。
- **图表公式与参考文献**：三线表线宽（1.5pt / 1pt）、跨页续表/续图、图表自动题注、公式右对齐编号、顺序制或著者年制体例统一，以及目录在 Word 中实际刷新后的页码一致性。

## 4. 导出 PDF 与视觉 QA

1. 优先由用户在 Windows Microsoft Word（含中易宋体/黑体/仿宋、Times New Roman、Arial）下打开修复后的 `.docx`，确认刷新域（`F9`）后导出 PDF。
2. 若当前环境需要自动导出预览 PDF，使用转换封装脚本（独立临时用户配置，不修改输入 `.docx`）：

```bash
node "$SKILL_DIR/scripts/docx-to-pdf.mjs" \
  --input /path/to/work/thesis-repaired.docx \
  --output /path/to/work/thesis-repaired.pdf \
  --json
```

3. 对导出的 PDF 运行 `scripts/audit-pdf.mjs` 与 `scripts/render-pdf.mjs` 完成机器体检和代表页视觉 QA。
4. 发现版式缺陷时回到修复副本 `.docx` 修改并重新导出，绝不直接编辑导出的 PDF。

## 5. 结论评级边界与表达

- 只有经 Windows Microsoft Word + 目标字体环境刷新域并导出、且机器体检与健康 renderer 视觉抽查零缺陷时，方可视为完整条件达成。
- 使用 LibreOffice (`soffice`) 或非 Windows 字体环境导出时，技术附录只能标为**“有条件通过”**，并提示学生在 Windows 电脑的 Word 中按 `F9` 刷新目录与核对分页后再导出最终 PDF。
- 面向学生的交付结构、Word 菜单改法与术语白话转译按 [回复参考](response-template.md) 组织。
