# ThuThesis 工程

## 初查与接管

初查只读主文件、类选项、`\thusetup`、实际引入的章节和构建配置。分清入口和子文件，检查是否仍有示例内容。没有编译时，只报告源文件可以确认的问题。

配置或升级前核实[完整发布包](source-policy.md)的版本、来源和哈希。新工程从发布示例复制。已有工程先记录本地修改和可用的构建结果，再核对版本差异。优先通过模板选项调整版式，保留原始类文件和文献样式，不单独拼装第三方 `.cls`。

## 对照配置

- `\documentclass` 决定 `degree`、`degree-type`、`style-override` 和 `fontset`。`\thusetup` 设置 `output`、`language`、中英文题名、学位类别、培养单位、学科或领域、作者、导师、日期与密级。缺失的正式名称和角色留待确认。
- 核对 `\maketitle`、`committee`、`abstract` 和 `abstract*`、目录、图表清单和附录。仅保留适用的部分，按[审查清单](final-review.md)检查顺序。`\copyrightpage` 和 `\statement` 各调用一次，用 `file` 参数替换为本人提供的真实扫描件，核对裁切和页码。
- 终稿优先在具备目标字体的环境用 `fontset=windows`。替代字体可能改变换行和分页。中文数学默认 `math-style=GB`，数学字体默认 XITS Math。核对常数、函数、微分号和向量字形。
- 图表公式编号连接符按院系要求保持一致。分别用 `figure-number-separator`、`table-number-separator` 和 `equation-number-separator` 设置。
- 文献工具选 BibTeX 与 natbib 或 BibLaTeX 与 biber。顺序编码制用 `thuthesis-numeric`，著者出版年制用 `thuthesis-author-year`。检查附录有无独立文献。

## 需要构建时

审查 TeX、`latexmkrc` 和 Makefile 后，在独立副本中构建。不要直接执行工程附带的命令。默认忽略配置并禁用外部命令，只有依赖确实需要、命令经过审查且获得授权时才能例外。

```bash
latexmk -norc -pdfxe -xelatex="xelatex %O -no-shell-escape %S" \
  -interaction=nonstopmode -halt-on-error -file-line-error "$main"
```

使用实际主文件和所需引擎，编译至目录、文献和交叉引用稳定。检查未定义引用、重复标签、缺失字体、溢出和插入 PDF 的警告。按 [PDF 检查](pdf-audit.md)核对成品，修复后重新编译并复查受影响页。

交付工程时提供重建所需的源文件、版本和构建方法，说明未解决的警告。排除缓存、密钥、未获准分发的签名源图和无关个人信息。
