#!/usr/bin/env python3
"""Fast read-only cross-document text shingle overlap, numeric table-row fingerprinting,
and dual-track reference parsing with a strict denominator coverage gate.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from forensic import ooxml_safe

MAX_FILE_BYTES = 128 * 1024 * 1024
MAX_FILES = 1000
MAX_SHINGLE_POSTINGS = 24
MAX_TUPLE_POSTINGS = 16
MAX_UNIQUE_SHINGLES = 2_000_000
MAX_UNIQUE_TUPLES = 500_000
MAX_DOC_SHINGLES = 100_000
MAX_DOC_TUPLES = 50_000
SUPPORTED_EXTS = {".pdf", ".docx", ".txt", ".md"}

WORD_RX = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]")
# Conservative whole-cell numeric tokenization (preserving single-digit cells so tuples never bridge across omitted cells,
# preserving signs including normalized Unicode minus, and never splitting comma-grouped numbers like '1,125').
ROW_NUM_RX = re.compile(r"(?<![A-Za-z0-9_.])(?<!\d,)[+-]?(?:\d+\.\d+|\d+)(?!,\d)(?![A-Za-z0-9_]|\.\d)")
ANY_NUM_RX = re.compile(r"(?<![A-Za-z0-9_])\d+(?:\.\d+)?(?![A-Za-z0-9_])")
REF_HEADING_RX = re.compile(
    r"^\s*(?:\d+\.?\s*)?(?:references|bibliography|literature\s+cited|works\s+cited|参考文献)\s*$",
    re.I,
)
INLINE_BRACKET_RX = re.compile(r"\[(\d+(?:\s*(?:[-–—]|[,;])\s*\d+)*)\]")
INLINE_AUTHORYEAR_RX = re.compile(r"\([A-Z][A-Za-z\-]+(?:\s+et\s+al\.?)?,?\s*(?:19|20)\d{2}[a-z]?\)")
NUMBERED_REF_RX = re.compile(r"^\s*(?:\[(\d{1,3})\]|(\d{1,3})\.)\s+\S")
AUTHOR_YEAR_ENTRY_RX = re.compile(
    r"^\s*[A-Z][A-Za-z'\-]+,\s*(?:[A-Z]\.|\w+).*(?:19|20)\d{2}[a-z]?\b"
)
W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def extract_pages(path: Path) -> tuple[list[str], list[str]]:
    """Return per-page text strings and warnings. Uses bounded OOXML reader and optional pypdfium2."""
    ext = path.suffix.lower()
    warnings = []
    if ext in (".txt", ".md"):
        return [path.read_text(encoding="utf-8-sig", errors="replace")], warnings
    if ext == ".docx":
        with ZipFile(path) as z:
            entries = ooxml_safe.check_zip_safe(z)
            names = [e.filename for e in entries]
            if any(n.lower().endswith("vbaproject.bin") for n in names):
                raise ValueError("macro-enabled .docx refused")
            if "word/document.xml" not in names:
                raise ValueError("missing word/document.xml in .docx")
            root = ET.fromstring(ooxml_safe.read_safe_xml(z, "word/document.xml"))
            body = root.find(f"{W_NS}body")
            lines = []
            if body is not None:
                for child in body:
                    if child.tag == f"{W_NS}p":
                        txt = "".join(t.text or "" for t in child.findall(f".//{W_NS}t")).strip()
                        if txt:
                            lines.append(txt)
                    elif child.tag == f"{W_NS}tbl":
                        # Emit each Word table row as one tab-joined line so numeric 4-tuples work.
                        for tr in child.findall(f"{W_NS}tr"):
                            cells = []
                            for tc in tr.findall(f"{W_NS}tc"):
                                cell_txt = " ".join(
                                    "".join(t.text or "" for t in p.findall(f".//{W_NS}t")).strip()
                                    for p in tc.findall(f".//{W_NS}p")
                                ).strip()
                                cells.append(cell_txt)
                            row_line = "\t".join(cells).strip()
                            if row_line:
                                lines.append(row_line)
            return ["\n".join(lines)], warnings
    if ext == ".pdf":
        try:
            import pypdfium2 as pdf
        except ImportError:
            raise ValueError("pypdfium2 not installed; run inside forensic environment for PDFs")
        pages = []
        with pdf.PdfDocument(path) as doc:
            if len(doc) > 500:
                raise ValueError("PDF exceeds 500 pages")
            for idx in range(len(doc)):
                page = doc[idx]
                try:
                    tp = page.get_textpage()
                    pages.append(tp.get_text_range() or "")
                finally:
                    page.close()
        if not any(p.strip() for p in pages):
            warnings.append("no extractable text (possible scanned PDF)")
        return pages, warnings
    raise ValueError(f"unsupported extension: {ext}")


def strip_running_headers(pages: list[str]) -> list[str]:
    """Strip repeating top/bottom edge lines (>=40% of pages) only inside header/footer margins.

    Never strips interior body lines or numeric table rows.
    """
    if len(pages) < 3:
        return pages
    freq = Counter()
    split_pages = [p.splitlines() for p in pages]
    for lines in split_pages:
        nonempty = [ln.strip() for ln in lines if ln.strip()]
        edge_lines = nonempty[:3] + nonempty[-3:]
        # Count each normalized signature at most once per page; protect numeric rows independently of tuple rules.
        page_sigs = {
            re.sub(r"\d+", "#", ln)
            for ln in edge_lines
            if len(ln) <= 160 and len(ANY_NUM_RX.findall(ln)) < 3
        }
        for sig in page_sigs:
            freq[sig] += 1
    cutoff = max(3, int(len(pages) * 0.40))
    repeated = {k for k, v in freq.items() if v >= cutoff}
    if not repeated:
        return pages
    cleaned = []
    for lines in split_pages:
        nonempty_idx = [i for i, ln in enumerate(lines) if ln.strip()]
        margin_idx = set(nonempty_idx[:3] + nonempty_idx[-3:])
        kept = []
        for idx, ln in enumerate(lines):
            if idx in margin_idx and len(ANY_NUM_RX.findall(ln)) < 3:
                if re.sub(r"\d+", "#", ln.strip()) in repeated:
                    continue
            kept.append(ln)
        cleaned.append("\n".join(kept))
    return cleaned


def split_body_and_refs(pages: list[str]) -> tuple[list[str], str]:
    """Locate the final References/Bibliography heading and separate main body from reference text."""
    ref_page = None
    ref_line_idx = None
    for pi in range(len(pages) - 1, -1, -1):
        lines = pages[pi].splitlines()
        for li, ln in enumerate(lines):
            if REF_HEADING_RX.match(ln):
                ref_page, ref_line_idx = pi, li
                break
        if ref_page is not None:
            break
    if ref_page is None:
        return pages, ""
    body_pages = list(pages[:ref_page])
    head_lines = pages[ref_page].splitlines()
    body_pages.append("\n".join(head_lines[:ref_line_idx]))
    ref_text = "\n".join(head_lines[ref_line_idx + 1 :])
    if ref_page + 1 < len(pages):
        ref_text += "\n" + "\n".join(pages[ref_page + 1 :])
    return body_pages, ref_text.strip()


def parse_references(body_text: str, ref_text: str, authors: list[str] | None = None) -> dict:
    """Dual-track reference parser with a strict denominator coverage gate.

    - Numbered references require an independent body citation denominator (>=5), exact/near-exact
      ID reconciliation (missing <=5%, ratio in [0.95, 1.05], zero duplicate IDs).
    - Author-year references always keep percentages blocked pending manual denominator verification
      while reporting raw parsed counts and candidate author-match counts.
    """
    cited_ids: set[int] = set()
    unresolved_ranges = 0
    unresolved_citations: list[int] = []
    for m in INLINE_BRACKET_RX.finditer(body_text):
        inner = m.group(1)
        parts = [p.strip() for p in re.split(r"[,;]", inner) if p.strip()]
        is_solo = len(parts) == 1 and not re.search(r"[-–—]", parts[0])
        for part in parts:
            range_parts = re.split(r"[-–—]", part)
            if len(range_parts) == 2:
                a, b = int(range_parts[0].strip()), int(range_parts[1].strip())
                if 1 <= a <= b <= 400 and (b - a) <= 200:
                    cited_ids.update(range(a, b + 1))
                else:
                    unresolved_ranges += 1
            elif len(range_parts) == 1:
                val = int(range_parts[0])
                if 1 <= val <= 400:
                    cited_ids.add(val)
                elif is_solo and 1900 <= val <= 2100:
                    # Standalone 4-digit year bracket like [2021] is not a reference number.
                    continue
                else:
                    unresolved_citations.append(val)
            else:
                unresolved_ranges += 1
    max_inline_num = max(cited_ids) if cited_ids else 0
    inline_ay_count = len(INLINE_AUTHORYEAR_RX.findall(body_text))

    if not ref_text:
        return dict(
            style="missing",
            parsed_count=0,
            max_inline_number=max_inline_num,
            inline_author_year_mentions=inline_ay_count,
            coverage_ok=False,
            self_citation_rate_blocked=True,
            reason="no reference section detected",
        )

    lines = [ln.strip() for ln in ref_text.splitlines() if ln.strip()]
    num_entries = []
    num_ids = []
    cur = []
    for ln in lines:
        m = NUMBERED_REF_RX.match(ln)
        if m:
            if cur:
                num_entries.append(" ".join(cur))
            num_ids.append(int(m.group(1) or m.group(2)))
            cur = [ln]
        elif cur:
            cur.append(ln)
    if cur:
        num_entries.append(" ".join(cur))

    ay_entries = []
    cur_ay = []
    for ln in lines:
        if AUTHOR_YEAR_ENTRY_RX.match(ln):
            if cur_ay:
                ay_entries.append(" ".join(cur_ay))
            cur_ay = [ln]
        elif cur_ay:
            cur_ay.append(ln)
    if cur_ay:
        ay_entries.append(" ".join(cur_ay))

    extra = {}
    if len(num_entries) >= max(5, len(ay_entries)):
        style = "numbered"
        entries = num_entries
        unique_ids = set(num_ids)
        dup_ids = len(num_ids) - len(unique_ids)
        if max_inline_num < 5 or len(cited_ids) < 5:
            cov = None
            coverage_ok = False
            reason = "no reliable inline numbered citations (>=5) in body to verify denominator"
        else:
            expected_ids = set(range(1, max_inline_num + 1))
            missing = len(expected_ids - unique_ids)
            missing_cited = sorted(cited_ids - unique_ids)
            cov = round(len(unique_ids) / max_inline_num, 4)
            coverage_ok = (
                unresolved_ranges == 0
                and not unresolved_citations
                and dup_ids == 0
                and not missing_cited
                and 0.95 <= cov <= 1.05
                and (missing / max_inline_num) <= 0.05
            )
            extra["missing_ref_ids"] = missing
            extra["missing_cited_ids"] = missing_cited[:20]
            extra["duplicate_ref_ids"] = dup_ids
            extra["unresolved_citation_ranges"] = unresolved_ranges
            extra["unresolved_citation_ids"] = sorted(set(unresolved_citations))[:20]
            reason = (
                ""
                if coverage_ok
                else f"numbered parse reconciliation failed (parsed={len(entries)}, unique={len(unique_ids)}, dup={dup_ids}, max_inline={max_inline_num}, missing={missing}, missing_cited={len(missing_cited)}, unresolved_ranges={unresolved_ranges}, unresolved_ids={len(unresolved_citations)})"
            )
    elif len(ay_entries) >= 5:
        style = "author_year"
        entries = ay_entries
        cov = None
        # Author-year lists lack sequential IDs; keep exact percentages blocked until verified.
        coverage_ok = False
        reason = "author-year reference denominator requires manual verification before reporting exact percentages"
    else:
        style = "unparsed"
        entries = []
        cov = 0.0
        coverage_ok = False
        reason = "fewer than 5 reference entries segmented reliably"

    result = dict(
        style=style,
        parsed_count=len(entries),
        max_inline_number=max_inline_num,
        inline_author_year_mentions=inline_ay_count,
        coverage_ratio=cov,
        coverage_ok=coverage_ok,
        self_citation_rate_blocked=not coverage_ok,
        **extra,
    )
    if reason:
        result["reason"] = reason
    if authors:
        pats = [re.compile(r"\b" + re.escape(a.strip()) + r"\b", re.I) for a in authors if a.strip()]
        hits = sum(1 for e in entries if any(p.search(e) for p in pats))
        result["author_matches"] = hits
        result["author_match_share"] = round(hits / len(entries), 4) if (coverage_ok and entries) else None
    return result


def _is_nontrivial_tuple(nums: list[str]) -> bool:
    vals = [float(x) for x in nums]
    if len(set(vals)) < 3:
        return False
    if all(1900 <= v <= 2100 and v == int(v) for v in vals):
        return False
    if sum("." in s for s in nums) < 2 and max(abs(v) for v in vals) < 100:
        return False
    return True


def screen_corpus(
    root: Path,
    out: Path,
    shingle_size: int = 12,
    min_hits: int = 3,
    authors: list[str] | None = None,
) -> dict:
    root = root.resolve(strict=True)
    out = out.resolve()
    if out.exists() or (root.is_dir() and out.is_relative_to(root)):
        raise ValueError("choose a new output directory outside inputs")
    out.mkdir(mode=0o700, parents=True)

    manifest = root / "papers.json" if root.is_dir() else None
    sources = []
    skipped = []
    if root.is_file():
        if root.is_symlink():
            raise ValueError("symlink input refused")
        sources.append((root, root.name, root.name))
    elif manifest and manifest.is_file():
        doc = json.loads(manifest.read_text(encoding="utf-8-sig"))
        for row in doc.get("files", []):
            rel = Path(row["path"])
            p = root / rel
            if (
                rel.is_absolute()
                or ".." in rel.parts
                or p.is_symlink()
                or not p.resolve().is_relative_to(root)
                or not p.is_file()
            ):
                continue
            if p.suffix.lower() in SUPPORTED_EXTS:
                sources.append((p, rel.as_posix(), row.get("paper", rel.as_posix())))
    else:
        for p in sorted(root.rglob("*")):
            rel = p.relative_to(root)
            if any(part.startswith(".") for part in rel.parts):
                continue
            if p.is_symlink():
                skipped.append(dict(path=rel.as_posix(), reason="symlink skipped"))
                continue
            if p.is_file() and p.suffix.lower() in SUPPORTED_EXTS:
                # Default paper ID is unique relative path (consistent with forensics.py).
                sources.append((p, rel.as_posix(), rel.as_posix()))
    if len(sources) > MAX_FILES:
        raise ValueError(f"too many files ({len(sources)} > {MAX_FILES})")

    shingle_postings: dict[bytes, list[tuple[int, int]]] = {}
    shingle_snippets: dict[bytes, str] = {}
    tuple_postings: dict[tuple[str, ...], list[tuple[int, int, str]]] = {}
    shingle_capped = False
    tuple_capped = False
    doc_shingle_counts = {}
    doc_meta = []

    doc_shingle_cap = min(MAX_DOC_SHINGLES, MAX_UNIQUE_SHINGLES)
    doc_tuple_cap = min(MAX_DOC_TUPLES, MAX_UNIQUE_TUPLES)

    for doc_id, (path, rel, paper) in enumerate(sources):
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                skipped.append(dict(path=rel, reason="exceeds 128 MiB"))
                continue
            # Complete all fallible I/O and parsing BEFORE mutating shared posting tables.
            digest_hex = sha256_file(path)
            pages, warns = extract_pages(path)
            cleaned = strip_running_headers(pages)
            body_pages, ref_text = split_body_and_refs(cleaned)
            body_text = "\n".join(body_pages)
            ref_info = parse_references(body_text, ref_text, authors=authors)

            local_shingles: dict[bytes, tuple[int, str]] = {}
            local_tuples: dict[tuple[str, ...], tuple[int, str]] = {}
            doc_shingle_capped = False
            doc_tuple_capped = False
            for pno, ptext in enumerate(body_pages, 1):
                tokens = WORD_RX.findall(ptext.lower())
                for i in range(0, max(0, len(tokens) - shingle_size + 1)):
                    key = " ".join(tokens[i : i + shingle_size])
                    digest = hashlib.blake2b(key.encode("utf8"), digest_size=8).digest()
                    if digest not in local_shingles:
                        if len(local_shingles) >= doc_shingle_cap:
                            doc_shingle_capped = True
                            break
                        local_shingles[digest] = (pno, key[:140])
                for line in ptext.splitlines():
                    norm_line = line.replace("\u2212", "-")
                    nums = ROW_NUM_RX.findall(norm_line)
                    if len(nums) < 4:
                        continue
                    for i in range(0, len(nums) - 3):
                        quad = nums[i : i + 4]
                        # Reject tuples composed of bare single-digit indices/counts while never bridging over them.
                        if any(not ("." in s or len(s.lstrip("+-")) >= 2) for s in quad):
                            continue
                        if not _is_nontrivial_tuple(quad):
                            continue
                        tkey = tuple(quad)
                        if tkey not in local_tuples:
                            if len(local_tuples) >= doc_tuple_cap:
                                doc_tuple_capped = True
                                break
                            local_tuples[tkey] = (pno, line.strip()[:160])

            # Atomic commit into shared postings only after all fallible steps succeed.
            for digest, (pno, snip) in local_shingles.items():
                bucket = shingle_postings.get(digest)
                if bucket is None:
                    if len(shingle_postings) >= MAX_UNIQUE_SHINGLES:
                        shingle_capped = True
                        continue
                    shingle_postings[digest] = [(doc_id, pno)]
                    shingle_snippets[digest] = snip
                elif len(bucket) <= MAX_SHINGLE_POSTINGS:
                    bucket.append((doc_id, pno))
            for tkey, (pno, line_snip) in local_tuples.items():
                tbucket = tuple_postings.get(tkey)
                if tbucket is None:
                    if len(tuple_postings) >= MAX_UNIQUE_TUPLES:
                        tuple_capped = True
                        continue
                    tuple_postings[tkey] = [(doc_id, pno, line_snip)]
                elif len(tbucket) <= MAX_TUPLE_POSTINGS:
                    tbucket.append((doc_id, pno, line_snip))

            doc_shingle_counts[doc_id] = len(local_shingles)
            doc_meta.append(
                dict(
                    id=doc_id,
                    path=rel,
                    paper=paper,
                    sha256=digest_hex,
                    pages=len(pages),
                    shingles=len(local_shingles),
                    shingle_denominator_incomplete=doc_shingle_capped,
                    tuple_index_incomplete=doc_tuple_capped,
                    warnings=warns,
                    references=ref_info,
                )
            )
        except (OSError, ValueError, KeyError, LookupError, RuntimeError, BadZipFile, ET.ParseError) as exc:
            skipped.append(dict(path=rel, reason=str(exc)[:200]))

    by_id = {d["id"]: d for d in doc_meta}
    # Bounded memory: aggregate pair counts + capped examples (never materialize all pair hits).
    pair_shingle_counts = Counter()
    pair_shingle_examples = defaultdict(list)
    common_shingles_skipped = 0
    for digest, bucket in shingle_postings.items():
        if len(bucket) > MAX_SHINGLE_POSTINGS:
            common_shingles_skipped += 1
            continue
        if len(bucket) < 2:
            continue
        snip = shingle_snippets[digest]
        for (i, pi), (j, pj) in combinations(bucket, 2):
            if by_id[i]["paper"] == by_id[j]["paper"]:
                continue
            a, b = (i, j) if i < j else (j, i)
            pa, pb = (pi, pj) if i < j else (pj, pi)
            pair_shingle_counts[a, b] += 1
            if len(pair_shingle_examples[a, b]) < 5:
                pair_shingle_examples[a, b].append(dict(page_a=pa, page_b=pb, text=snip))

    text_pairs = []
    for (a, b), cnt in pair_shingle_counts.most_common():
        if cnt < min_hits:
            continue
        denom = max(1, min(doc_shingle_counts[a], doc_shingle_counts[b]))
        text_pairs.append(
            dict(
                paper_a=by_id[a]["paper"],
                path_a=by_id[a]["path"],
                paper_b=by_id[b]["paper"],
                path_b=by_id[b]["path"],
                shared_shingles=cnt,
                min_containment=round(cnt / denom, 4),
                incomplete_denominator=bool(
                    by_id[a]["shingle_denominator_incomplete"]
                    or by_id[b]["shingle_denominator_incomplete"]
                ),
                examples=pair_shingle_examples[a, b],
            )
        )

    pair_tuple_counts = Counter()
    pair_tuple_examples = defaultdict(list)
    common_tuples_skipped = 0
    for tkey, bucket in tuple_postings.items():
        if len(bucket) > MAX_TUPLE_POSTINGS:
            common_tuples_skipped += 1
            continue
        if len(bucket) < 2:
            continue
        for (i, pi, la), (j, pj, lb) in combinations(bucket, 2):
            if by_id[i]["paper"] == by_id[j]["paper"]:
                continue
            a, b = (i, j) if i < j else (j, i)
            pa, pb, s1, s2 = (pi, pj, la, lb) if i < j else (pj, pi, lb, la)
            pair_tuple_counts[a, b] += 1
            if len(pair_tuple_examples[a, b]) < 6:
                pair_tuple_examples[a, b].append(
                    dict(tuple=list(tkey), page_a=pa, page_b=pb, line_a=s1, line_b=s2)
                )

    table_pairs = [
        dict(
            paper_a=by_id[a]["paper"],
            path_a=by_id[a]["path"],
            paper_b=by_id[b]["paper"],
            path_b=by_id[b]["path"],
            shared_tuples=cnt,
            examples=pair_tuple_examples[a, b],
        )
        for (a, b), cnt in pair_tuple_counts.most_common()
    ]

    cov_ok = sum(1 for d in doc_meta if d["references"]["coverage_ok"])
    cov_blocked = len(doc_meta) - cov_ok
    report = dict(
        schema=2,
        shingle_size=shingle_size,
        min_hits=min_hits,
        documents_screened=len(doc_meta),
        skipped=skipped,
        common_shingles_skipped=common_shingles_skipped,
        common_tuples_skipped=common_tuples_skipped,
        shingle_index_capped=shingle_capped,
        tuple_index_capped=tuple_capped,
        reference_coverage=dict(complete=cov_ok, blocked=cov_blocked),
        text_overlap_pairs=text_pairs,
        numeric_row_pairs=table_pairs,
        documents=doc_meta,
    )
    (out / "overlap_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8"
    )
    md = [
        "# 跨文档文本重合、表格数值行指纹与引文覆盖摘要",
        f"共扫描 {len(doc_meta)} 份文档（跳过 {len(skipped)} 项）。"
        f"跨作品 {shingle_size}-词重叠对 {len(text_pairs)} 组，跨作品数值 4-元组表格行对 {len(table_pairs)} 组。",
        f"参考文献解析完整度通过 {cov_ok} 篇、被门禁拦截 {cov_blocked} 篇（未通过门禁者禁止输出精确自引率百分比）。",
    ]
    for p in text_pairs[:20]:
        md.append(
            f"- **文本重叠** `{p['paper_a']}` — `{p['paper_b']}`：共享 {p['shared_shingles']} 组 "
            f"(containment={p['min_containment']})"
        )
    for p in table_pairs[:20]:
        md.append(
            f"- **数值表行** `{p['paper_a']}` — `{p['paper_b']}`：共享 {p['shared_tuples']} 个 4-元组"
        )
    (out / "summary.md").write_text("\n\n".join(md) + "\n", encoding="utf8")
    return report


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("input", type=Path, help="local file or corpus directory (read-only)")
    cli.add_argument("--out", type=Path, required=True, help="new output directory outside input")
    cli.add_argument("--shingle", type=int, default=12)
    cli.add_argument("--min-hits", type=int, default=3)
    cli.add_argument("--authors", type=str, help="optional comma-separated target surnames for reference count")
    args = cli.parse_args()
    try:
        if not 5 <= args.shingle <= 32 or args.min_hits < 1:
            raise ValueError("invalid shingle or min-hits bounds")
        authors = [a.strip() for a in args.authors.split(",") if a.strip()] if args.authors else None
        res = screen_corpus(args.input, args.out, args.shingle, args.min_hits, authors)
        print(
            json.dumps(
                dict(
                    documents_screened=res["documents_screened"],
                    text_overlap_pairs=len(res["text_overlap_pairs"]),
                    numeric_row_pairs=len(res["numeric_row_pairs"]),
                    reference_coverage=res["reference_coverage"],
                    skipped=len(res["skipped"]),
                )
            )
        )
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()
