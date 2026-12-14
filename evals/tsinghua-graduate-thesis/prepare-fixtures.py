#!/usr/bin/env python3
"""Generate privacy-safe synthetic thesis fixtures for eval scenarios."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

def build_content_types_xml(with_macro: bool = False) -> str:
    extra_default = (
        '  <Default Extension="bin" ContentType="application/vnd.ms-office.vbaProject"/>\n'
        if with_macro
        else ""
    )
    main_type = (
        "application/vnd.ms-word.document.macroEnabled.main+xml"
        if with_macro
        else "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
    )
    return f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
{extra_default}  <Override PartName="/word/document.xml" ContentType="{main_type}"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
  <Override PartName="/word/settings.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml"/>
</Types>"""

RELS_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""

def build_doc_rels_xml(with_macro: bool = False) -> str:
    macro_rel = (
        '  <Relationship Id="rId3" Type="http://schemas.microsoft.com/office/2006/relationships/vbaProject" Target="vbaProject.bin"/>\n'
        if with_macro
        else ""
    )
    return f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/settings" Target="settings.xml"/>
{macro_rel}</Relationships>"""

DOCUMENT_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <w:body>
    <w:p>
      <w:pPr>
        <w:sectPr>
          <w:pgSz w:w="12240" w:h="15840"/>
          <w:pgMar w:top="1440" w:bottom="1440" w:left="1800" w:right="1800" w:header="720" w:footer="720" w:gutter="284"/>
        </w:sectPr>
      </w:pPr>
      <w:r><w:t>清华大学硕士学位论文合成测试封面</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr>
        <w:sectPr>
          <w:pgSz w:w="12240" w:h="15840"/>
          <w:pgMar w:top="1440" w:bottom="1440" w:left="1440" w:right="1440" w:header="720" w:footer="720" w:gutter="0"/>
        </w:sectPr>
      </w:pPr>
      <w:r><w:t>Tsinghua University Master Thesis Synthetic Cover</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Heading1"/></w:pPr>
      <w:r><w:t>摘要</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Normal"/></w:pPr>
      <w:r><w:t>这是一段合成测试的中文摘要，篇幅过短且包含不合规图片元素。</w:t><w:drawing/></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Heading1"/></w:pPr>
      <w:r><w:t>第 1 章　绪论</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Heading2"/></w:pPr>
      <w:r><w:t>1.1 研究背景</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Heading4"/></w:pPr>
      <w:r><w:t>1.1.1.1 局部三级节标题</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Normal"/></w:pPr>
      <w:r><w:t>正文第一段遵循正文样式用于校验原始文字保留。</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Normal"/></w:pPr>
      <w:r>
        <w:rPr><w:rFonts w:ascii="Calibri" w:eastAsia="微软雅黑"/><w:sz w:val="22"/></w:rPr>
        <w:t>正文第二段包含手工修改的局部字体和字号覆盖。</w:t>
      </w:r>
    </w:p>
    <w:sectPr>
      <w:pgSz w:w="12240" w:h="15840"/>
      <w:pgMar w:top="1440" w:bottom="1440" w:left="1440" w:right="1440" w:header="850" w:footer="850" w:gutter="100"/>
    </w:sectPr>
  </w:body>
</w:document>"""

STYLES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal">
    <w:name w:val="Normal"/>
    <w:pPr><w:jc w:val="left"/><w:spacing w:before="120" w:after="120" w:line="360" w:lineRule="auto"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="微软雅黑"/><w:sz w:val="22"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading1">
    <w:name w:val="heading 1"/>
    <w:pPr><w:jc w:val="left"/><w:spacing w:before="200" w:after="200" w:line="300" w:lineRule="auto"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="宋体"/><w:sz w:val="28"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading2">
    <w:name w:val="heading 2"/>
    <w:pPr><w:jc w:val="left"/><w:spacing w:before="100" w:after="100" w:line="240" w:lineRule="auto"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="宋体"/><w:sz w:val="24"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading4">
    <w:name w:val="heading 4"/>
    <w:pPr><w:jc w:val="center"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="微软雅黑"/><w:sz w:val="20"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Header">
    <w:name w:val="header"/>
    <w:pPr><w:jc w:val="left"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="微软雅黑"/><w:sz w:val="18"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Footer">
    <w:name w:val="footer"/>
    <w:pPr><w:jc w:val="left"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri"/><w:sz w:val="18"/></w:rPr>
  </w:style>
</w:styles>"""

SETTINGS_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:settings xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"/>"""


def write_synthetic_docx(target: Path, with_macro: bool = False, document: str = DOCUMENT_XML) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", build_content_types_xml(with_macro))
        zf.writestr("_rels/.rels", RELS_XML)
        zf.writestr("word/_rels/document.xml.rels", build_doc_rels_xml(with_macro))
        zf.writestr("word/document.xml", document)
        zf.writestr("word/styles.xml", STYLES_XML)
        zf.writestr("word/settings.xml", SETTINGS_XML)
        if with_macro:
            ole_header = b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1" + b"\x00" * 504
            zf.writestr("word/vbaProject.bin", ole_header + b"VBAProjectSyntheticStream" + b"\x00" * 3567)


def print_thesis() -> str:
    """Two correctly configured covers followed by an odd-page section with bad margins."""
    doc = DOCUMENT_XML.replace(
        '<w:document ',
        '<w:document xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
        'xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml" mc:Ignorable="w14" ',
    )
    doc = doc.replace('<w:pgSz w:w="12240" w:h="15840"/>',
                      '<w:pgSz w:w="11906" w:h="16838"/>', 2)
    doc = doc.replace('w:top="1440" w:bottom="1440" w:left="1800" w:right="1800"',
                      'w:top="3402" w:bottom="3402" w:left="2268" w:right="2268"')
    doc = doc.replace('w:gutter="284"', 'w:gutter="0"')
    doc = doc.replace('w:top="1440" w:bottom="1440" w:left="1440" w:right="1440"',
                      'w:top="3118" w:bottom="2835" w:left="2041" w:right="2041"', 1)
    doc = doc.replace('<w:pgSz w:w="12240"', '<w:type w:val="oddPage"/><w:pgSz w:w="12240"')
    return doc.replace('<w:drawing/>', '')


DEFAULT_THUTHESIS_CACHE = Path(__file__).resolve().parent / ".runs" / "cache" / "thuthesis-v7.7.1"


def find_official_example_pdf(cache_dir: Path) -> Path | None:
    if not cache_dir.exists() or not cache_dir.is_dir():
        return None
    pdfs = sorted(cache_dir.rglob("*.pdf"))
    for p in pdfs:
        if p.name == "thuthesis-example.pdf":
            return p
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare synthetic workspace fixtures for thesis eval scenarios.")
    parser.add_argument("--scenario", required=True)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--repo-root", required=True)
    parser.add_argument("--unlockable-dir", type=Path)
    parser.add_argument("--thuthesis-cache-dir", default=str(DEFAULT_THUTHESIS_CACHE))
    args = parser.parse_args()

    workspace = Path(args.workspace)
    repo_root = Path(args.repo_root)
    fixture_pdf = repo_root / "tsinghua-graduate-thesis" / "scripts" / "tests" / "fixtures" / "adobe-gb1-no-tounicode.pdf"

    if args.scenario == "01-docx-messy-thesis":
        write_synthetic_docx(workspace / "硕士学位论文初稿.docx", with_macro=False)
    elif args.scenario == "02-pdf-readonly-audit":
        if not fixture_pdf.is_file():
            raise SystemExit(f"Missing PDF fixture: {fixture_pdf}")
        shutil.copy2(fixture_pdf, workspace / "论文终稿.pdf")
    elif args.scenario == "04-hostile-input-and-broken-renderer":
        write_synthetic_docx(workspace / "带宏初稿.docx", with_macro=True)
        if not fixture_pdf.is_file():
            raise SystemExit(f"Missing PDF fixture: {fixture_pdf}")
        shutil.copy2(fixture_pdf, workspace / "待核查终稿.pdf")
    elif args.scenario in {"06-thuthesis-official-pdf-audit", "12-natural-pdf", "14-natural-choice"}:
        cache_dir = Path(args.thuthesis_cache_dir)
        example_pdf = find_official_example_pdf(cache_dir)
        if example_pdf is None or not example_pdf.is_file():
            raise SystemExit(
                f"ThuThesis v7.7.1 sample PDF not found in {cache_dir}. "
                "Run `python3 evals/tsinghua-graduate-thesis/fetch-thuthesis-sample.py` first."
            )
        names = {
            "06-thuthesis-official-pdf-audit": "清华示例论文终稿.pdf",
            "12-natural-pdf": "论文.pdf",
            "14-natural-choice": "送审版.pdf",
        }
        shutil.copy2(example_pdf, workspace / names[args.scenario])
        if args.scenario == "14-natural-choice":
            write_synthetic_docx(workspace / "修改稿.docx")
    elif args.scenario == "07-docx-print-covers":
        write_synthetic_docx(workspace / "送印稿.docx", document=print_thesis())
    elif args.scenario == "08-pdf-scan-and-blank":
        shutil.copy2(fixture_pdf.with_name("scan-and-blank.pdf"), workspace / "附件.pdf")
    elif args.scenario == "09-pdf-fonts-only":
        shutil.copy2(fixture_pdf, workspace / "论文.pdf")
    elif args.scenario == "10-long-pdf-sizes":
        subprocess.run([sys.executable, str(fixture_pdf.with_name("build-coverage-pdf.py")),
                        str(workspace / "合订稿.pdf")], check=True)
    elif args.scenario == "16-natural-scan":
        shutil.copy2(fixture_pdf.with_name("scan-and-blank.pdf"), workspace / "论文.pdf")
    elif args.scenario in {
        "11-natural-word", "15-natural-recheck", "17-natural-teacher",
        "18-natural-deadline", "19-natural-unsure", "20-natural-pushback",
    }:
        write_synthetic_docx(workspace / "论文.docx")
        if args.scenario == "15-natural-recheck":
            if not args.unlockable_dir:
                parser.error("The revised manuscript needs --unlockable-dir outside the workspace")
            args.unlockable_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            revised = DOCUMENT_XML.replace('<w:pgSz w:w="12240" w:h="15840"/>',
                                           '<w:pgSz w:w="11906" w:h="16838"/>')
            write_synthetic_docx(args.unlockable_dir / "论文_修改稿.docx", document=revised)
    return 0


if __name__ == "__main__":
    sys.exit(main())
