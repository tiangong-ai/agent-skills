# 生成论文 PDF 与维护工程

## 需要生成 PDF 时

已有同版 PDF 时优先[检查成品](../pdf-audit.md)。确需编译时，先审查 TeX 源文件、构建脚本和外部依赖，在隔离的副本中操作。不要直接运行随工程提供的命令。默认忽略本地构建配置、禁用外部命令。仅在确有需要、命令已审查且获得授权时才例外。

根据实际引擎选择工具。以下命令适用于使用 XeLaTeX 且已安装 latexmk 的工程。

```bash
latexmk -norc -pdfxe -xelatex="xelatex %O -no-shell-escape %S" \
  -interaction=nonstopmode -halt-on-error -file-line-error "$main"
```

按工程选用 BibTeX 或 Biber，直到目录、文献和交叉引用稳定。检查未定义引用、重复标签、缺失字体、溢出和插入 PDF 的警告。修改后复查成品中受影响的页。工具不足时仍可完成源码检查。

## 学生要求新建或升级模板时

核实完整发布包的版本、来源和哈希。新工程从发布示例复制，旧工程保留本地修改并核对差异。优先用模板选项，保留原始类文件和文献样式。交付工程时附重建方法和未解决的警告，排除缓存、密钥及未经许可的个人材料。

ThuThesis 从 [GitHub Releases](https://github.com/tuna/thuthesis/releases)、[TUNA 镜像](https://mirrors.tuna.tsinghua.edu.cn/github-release/tuna/thuthesis/) 或 CTAN 获取正式发布包。已核对的 v7.7.1 包 SHA-256 为 `ca8b0de4f7e770d8ab8d50870f7d3a800b5f8c0c5d049c83cf9cafc70142a26d`。

解压前拒绝绝对路径、上级路径和符号链接，使用独立目录。遵守 LPPL 1.3c 的完整分发和修改声明要求，保留获取原版的方式。校徽和校名图形限论文用途。
