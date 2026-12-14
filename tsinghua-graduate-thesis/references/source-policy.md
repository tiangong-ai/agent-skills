# 来源与版本

## 如何确定适用要求

1. 优先采用当前院系、项目或学位评定分委员会适用于该生的专门文件。
2. 其余按研究生院《清华大学研究生学位论文写作指南》核对。文字与官方附件不同，以指南文字为准。
3. 用对应版本的模板说明和实现解释如何设置。往届论文、截图只能辅助定位问题。

[清单](format-requirements.json)的 `sources[].kind` 区分学校或院系文件（`institution`）、模板依据（`template`）和工具流程（`workflow`）。`department-current` 仅指本次确认的院系文件。内部检查要求如渲染分辨率、文件校验不作为学生违规依据。条件性条目只在适用时检查，建议项不作硬性要求。

## 何时核对版本

快问和初查可直接使用随附清单，答复中按需说明依据。涉及近期变化、来源冲突或完整审查时，核对[研究生院入口](https://info.tsinghua.edu.cn/f/info/xxfb_fg/xnzx/template/detail?xxid=fa880bdf60102a29fbe3c31f36b76c7e)和相关院系文件。无法取得原文时说明限制，继续检查其余项目。仅当差异影响判断时请学生补充通知或模板。

完整审查内部记录发布者、版本、日期、来源链接或文件名、获取日期、可用的文件哈希与适用范围。说明冲突对本稿的影响。离线版本不称为最新版。

## 随附资料

清单整理于 2026-08-19。通用细则依据 2025 年 3 月指南。ThuThesis v7.7.1 的更新说明记录了 2026 年 5 月授权页措辞变化。模板属于间接依据，只有模板时不要声称已对照学校原文。

ThuThesis 从 [GitHub Releases](https://github.com/tuna/thuthesis/releases)、[TUNA 镜像](https://mirrors.tuna.tsinghua.edu.cn/github-release/tuna/thuthesis/) 或 CTAN 获取正式发布包。已核对的 v7.7.1 包 SHA-256 为 `ca8b0de4f7e770d8ab8d50870f7d3a800b5f8c0c5d049c83cf9cafc70142a26d`。

解压前拒绝绝对路径、上级路径和符号链接，使用独立目录。遵守 LPPL 1.3c 的完整分发和修改声明要求，保留获取原版的方式。校徽和校名图形限论文用途。
