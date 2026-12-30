#!/usr/bin/env python3
"""Zero-execution read-only static auditor for .ipynb, .py, and .R/.Rmd research scripts.

Uses JSON + Python ast.parse + regex only. Never executes, imports, or evaluates target code.
"""

from __future__ import annotations

import argparse
import ast
import base64
import hashlib
import json
import re
from pathlib import Path

MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_FILES = 500
MAX_IMAGES = 200
MAX_IMAGE_BYTES = 64 * 1024 * 1024
MAX_CELL_DUMP_BYTES = 8 * 1024 * 1024

CODE_EXTS = {".ipynb", ".py", ".r", ".rmd"}
TOP_HINTS = re.compile(r"top|high|most|important|best|rank|lead|max|largest|前\d|最高|重要", re.I)
LOW_HINTS = re.compile(r"bottom|low|least|worst|min|smallest|最低", re.I)
FIT_METHODS = {"fit", "fit_transform", "fit_resample"}
DIRECT_PREPROC_FUNCS = {"scale", "normalize", "minmax_scale", "robust_scale", "maxabs_scale", "quantile_transform", "power_transform"}
SPLIT_NAMES = {
    "train_test_split",
    "KFold",
    "StratifiedKFold",
    "GroupKFold",
    "StratifiedGroupKFold",
    "TimeSeriesSplit",
    "LeaveOneOut",
    "ShuffleSplit",
}
PIPELINE_NAMES = {"Pipeline", "make_pipeline", "ColumnTransformer", "make_column_transformer"}
METRIC_DEF_RX = re.compile(
    r"(?:^|_)(?:gini|f1|auc|roc|r2|rmse|mae|mape|mse|precision|recall|sensitivity|specificity|tpr|fpr|accuracy|entropy|shannon|cop|lca|ci|sem)(?:$|_)",
    re.I,
)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _const_bool(node: ast.AST | None):
    if isinstance(node, ast.Constant) and isinstance(node.value, bool):
        return node.value
    return None


def _in_pipeline(parents: list[ast.AST]) -> bool:
    for p in parents:
        if isinstance(p, ast.Call) and _call_name(p.func) in PIPELINE_NAMES:
            return True
    return False


def _is_tail_or_reverse_slice(sl: ast.AST) -> bool:
    if isinstance(sl, ast.Slice):
        if isinstance(sl.lower, ast.UnaryOp) and isinstance(sl.lower.op, ast.USub):
            return True
        if isinstance(sl.step, ast.UnaryOp) and isinstance(sl.step.op, ast.USub):
            return True
    return False


def _takes_tail_or_negative_slice(node: ast.AST, parents: list[ast.AST]) -> bool:
    """Return True when a call's output is immediately sliced from the tail (e.g. .tail(), [-k:], .iloc[-k:])."""
    if not parents:
        return False
    parent = parents[-1]
    if isinstance(parent, ast.Attribute) and parent.value is node and parent.attr == "tail":
        return True
    if isinstance(parent, ast.Subscript) and parent.value is node:
        return _is_tail_or_reverse_slice(parent.slice)
    if (
        len(parents) >= 2
        and isinstance(parent, ast.Attribute)
        and parent.value is node
        and parent.attr in ("iloc", "loc", "values", "index")
        and isinstance(parents[-2], ast.Subscript)
        and parents[-2].value is parent
    ):
        sl = parents[-2].slice
        if isinstance(sl, ast.Tuple) and sl.elts:
            return _is_tail_or_reverse_slice(sl.elts[0])
        return _is_tail_or_reverse_slice(sl)
    return False


MAX_AST_DEPTH = 256


ANSI_RX = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
MAX_TRACEBACK_CHARS = 4000


def _enclosing_scope(parents: list[ast.AST]) -> int:
    """Return 0 for top-level execution scope, or the enclosing function/lambda scope id."""
    for p in reversed(parents):
        if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            return id(p)
    return 0


def _extract_preproc_and_split_events(
    tree: ast.AST, lines: list[str], loc, findings: list[dict], order_counter: list[int]
):
    """Iterative post-order AST traversal capturing true call evaluation order per execution scope."""
    preproc_events = []
    split_events = []
    depth_warned = False
    # Explicit stack entries: (node, parents, visited_children_bool)
    stack: list[tuple[ast.AST, list[ast.AST], bool]] = [(tree, [], False)]
    while stack:
        node, parents, done = stack.pop()
        if not done:
            if len(parents) >= MAX_AST_DEPTH:
                if not depth_warned:
                    depth_warned = True
                    findings.append(
                        dict(
                            kind="parse_warning",
                            severity="info",
                            **loc(getattr(node, "lineno", 1)),
                            detail=f"AST depth exceeded {MAX_AST_DEPTH}; deeply nested expression truncated safely.",
                        )
                    )
                continue
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and METRIC_DEF_RX.search(node.name):
                findings.append(
                    dict(
                        kind="custom_metric_implementation",
                        severity="medium",
                        **loc(node.lineno),
                        symbol=node.name,
                        detail=f"Custom metric/statistic '{node.name}' defined; verify formula on a 2–3 point analytical toy example.",
                    )
                )
            # Push post-order exit frame, then children in reverse so left-to-right evaluation holds.
            stack.append((node, parents, True))
            child_parents = [*parents, node]
            children = list(ast.iter_child_nodes(node))
            for child in reversed(children):
                stack.append((child, child_parents, False))
            continue

        # Post-order visit: inner argument calls (e.g. fit_transform inside train_test_split)
        # have already emitted smaller evaluation order indices than the enclosing Call.
        if isinstance(node, ast.Call):
            name = _call_name(node.func)
            kw = {k.arg: k.value for k in node.keywords if k.arg}
            ln = node.lineno
            line_txt = lines[ln - 1].strip()[:180] if 1 <= ln <= len(lines) else ""
            ctx = " ".join(lines[max(0, ln - 3) : min(len(lines), ln + 2)])
            # 1. Sort / slice direction check (aware of .tail(), [-k:], .iloc[-k:] / [::-1])
            if name == "sort_values":
                asc = _const_bool(kw.get("ascending"))
                is_ascending = True if asc is None else asc
                if is_ascending and TOP_HINTS.search(ctx) and not _takes_tail_or_negative_slice(node, parents):
                    findings.append(
                        dict(
                            kind="sort_slice_inversion",
                            severity="high",
                            **loc(ln),
                            detail="sort_values uses ascending=True (or default) near top/highest/important context without .tail()/negative slice; verify sort direction.",
                            snippet=line_txt,
                        )
                    )
                elif asc is False and LOW_HINTS.search(ctx) and not _takes_tail_or_negative_slice(node, parents):
                    findings.append(
                        dict(
                            kind="sort_slice_inversion",
                            severity="high",
                            **loc(ln),
                            detail="sort_values uses ascending=False near bottom/lowest context; verify sort direction.",
                            snippet=line_txt,
                        )
                    )
            if name == "argsort":
                if (
                    TOP_HINTS.search(ctx)
                    and not _takes_tail_or_negative_slice(node, parents)
                    and "[::-1]" not in ctx
                    and "(-" not in ctx
                    and "[-" not in line_txt
                ):
                    findings.append(
                        dict(
                            kind="sort_slice_inversion",
                            severity="high",
                            **loc(ln),
                            detail="argsort() defaults to ascending order near top/most-important context without negative slice or reversal; verify slice direction.",
                            snippet=line_txt,
                        )
                    )
            # 2. Filtering / class collapse tracking
            if name in ("dropna", "query", "drop_duplicates"):
                extra = " (thresh specified)" if "thresh" in kw else ""
                findings.append(
                    dict(
                        kind="filtering_collapse",
                        severity="medium" if ("thresh" in kw or name == "dropna") else "low",
                        **loc(ln),
                        detail=f"Row/column filter '{name}'{extra}; recompute raw vs post-filter row and class/entity counts on the original table.",
                        snippet=line_txt,
                    )
                )
            # 3. Leakage order tracking scoped by execution block (top-level vs inside each function)
            # so helper functions defined before a split do not trigger false leakage or mask top-level leakage.
            if not _in_pipeline(parents):
                scope_id = _enclosing_scope(parents)
                if name in FIT_METHODS or name in DIRECT_PREPROC_FUNCS:
                    order_counter[0] += 1
                    preproc_events.append((scope_id, order_counter[0], loc(ln), name, line_txt))
                if name in SPLIT_NAMES:
                    order_counter[0] += 1
                    split_events.append((scope_id, order_counter[0], loc(ln), name))
                    if name == "train_test_split" and "random_state" not in kw:
                        findings.append(
                            dict(
                                kind="split_hygiene",
                                severity="low",
                                **loc(ln),
                                detail="train_test_split has no explicit random_state; results may vary across runs.",
                                snippet=line_txt,
                            )
                        )
    return preproc_events, split_events


def audit_python_source(
    source: str,
    rel_path: str,
    cell_map: list[tuple[int, int]] | None = None,
    cell_sources: list[tuple[int, str]] | None = None,
) -> list[dict]:
    """Static AST scan of Python code; parses notebook cells independently by default."""
    findings = []
    order_counter = [0]
    preproc_events = []
    split_events = []

    if cell_sources is not None:
        for (c_idx, c_src), (_, start_ln) in zip(cell_sources, cell_map or []):
            c_lines = c_src.split("\n")

            def c_loc(ln: int, _ci=c_idx, _sl=start_ln) -> dict:
                return dict(file=rel_path, line=_sl + ln - 1, cell=_ci, cell_line=ln)

            try:
                ctree = ast.parse(c_src)
            except (SyntaxError, RecursionError) as cexc:
                msg = getattr(cexc, "msg", str(cexc))
                findings.append(
                    dict(
                        kind="parse_warning",
                        severity="info",
                        **c_loc(getattr(cexc, "lineno", None) or 1),
                        detail=f"Cell {c_idx} AST parse error (isolated; remaining cells audited): {msg}",
                    )
                )
                continue
            pe, se = _extract_preproc_and_split_events(ctree, c_lines, c_loc, findings, order_counter)
            preproc_events.extend(pe)
            split_events.extend(se)
    else:
        lines = source.split("\n")

        def loc(lineno: int) -> dict:
            return dict(file=rel_path, line=lineno)

        try:
            tree = ast.parse(source)
        except (SyntaxError, RecursionError) as exc:
            msg = getattr(exc, "msg", str(exc))
            findings.append(
                dict(
                    kind="parse_warning",
                    severity="info",
                    **loc(getattr(exc, "lineno", None) or 1),
                    detail=f"Python AST parse error: {msg}",
                )
            )
            return findings
        preproc_events, split_events = _extract_preproc_and_split_events(
            tree, lines, loc, findings, order_counter
        )

    if preproc_events and split_events:
        first_split_by_scope = {}
        for s_scope, s_order, s_loc, s_name in split_events:
            prev_s = first_split_by_scope.get(s_scope)
            if prev_s is None or s_order < prev_s[0]:
                first_split_by_scope[s_scope] = (s_order, s_loc, s_name)
        for p_scope, porder, ploc, pname, snippet in preproc_events:
            split_info = first_split_by_scope.get(p_scope)
            if split_info is None:
                continue
            first_order, first_split_loc, first_split_name = split_info
            if porder < first_order:
                findings.append(
                    dict(
                        kind="pre_split_leakage",
                        severity="high",
                        **ploc,
                        detail=(
                            f"Preprocessing/fitting '{pname}' (line {ploc['line']}) precedes "
                            f"'{first_split_name}' (line {first_split_loc['line']}) in the same execution scope outside a Pipeline; verify no train/test leakage."
                        ),
                        snippet=snippet,
                    )
                )
    return findings


def audit_r_source(source: str, rel_path: str) -> list[dict]:
    """Static regex scan for R / Rmd scripts (zero execution)."""
    findings = []
    lines = source.splitlines()
    split_line = None
    preproc_lines = []
    for idx, line in enumerate(lines, 1):
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if re.search(r"\b(?:createDataPartition|initial_split|sample\.split)\s*\(", line):
            split_line = split_line or idx
        if re.search(r"\b(?:scale|preProcess|SMOTE|rose)\s*\(", line):
            preproc_lines.append((idx, stripped[:160]))
        if re.search(r"\border\s*\(", line) and not re.search(r"decreasing\s*=\s*T", line):
            ctx = " ".join(lines[max(0, idx - 2) : min(len(lines), idx + 2)])
            if TOP_HINTS.search(ctx) and not re.search(r"\btail\s*\(", ctx):
                findings.append(
                    dict(
                        kind="sort_slice_inversion",
                        severity="high",
                        file=rel_path,
                        line=idx,
                        detail="R order() defaults to ascending near top/highest context; check decreasing=TRUE.",
                        snippet=stripped[:180],
                    )
                )
        if re.search(r"\b(?:na\.omit|complete\.cases|drop_na)\s*\(", line):
            findings.append(
                dict(
                    kind="filtering_collapse",
                    severity="medium",
                    file=rel_path,
                    line=idx,
                    detail="Missing-value filter in R; compare raw vs filtered row and group counts.",
                    snippet=stripped[:180],
                )
            )
        m = re.search(r"([A-Za-z0-9_.]+)\s*(?:<-|=)\s*function\s*\(", line)
        if m and METRIC_DEF_RX.search(m.group(1)):
            findings.append(
                dict(
                    kind="custom_metric_implementation",
                    severity="medium",
                    file=rel_path,
                    line=idx,
                    symbol=m.group(1),
                    detail=f"Custom R function '{m.group(1)}' matches metric/statistic name; verify on a small toy vector.",
                )
            )
    if split_line is not None:
        for pline, snip in preproc_lines:
            if pline < split_line:
                findings.append(
                    dict(
                        kind="pre_split_leakage",
                        severity="high",
                        file=rel_path,
                        line=pline,
                        detail=f"Preprocessing at line {pline} precedes split at line {split_line}; verify no train/test leakage.",
                        snippet=snip,
                    )
                )
    return findings


def _strip_magics(code: str) -> str:
    cleaned = []
    # Preserve trailing blank lines identically to split("\n") so line offsets never drift.
    for line in code.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        s = line.lstrip()
        if s.startswith(("%", "!")):
            cleaned.append("# " + line)
        else:
            cleaned.append(line)
    return "\n".join(cleaned)


def _as_text(val) -> str:
    if isinstance(val, list):
        return "".join(str(x) for x in val)
    return str(val) if val is not None else ""


def audit_notebook(path: Path, rel_path: str, fig_dir: Path, cells_dir: Path, fig_budget: list[int]) -> dict:
    raw = path.read_bytes()
    nb = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(nb, dict) or not isinstance(nb.get("cells"), list):
        raise ValueError("invalid .ipynb structure")
    path_tag = hashlib.sha256(rel_path.encode("utf8")).hexdigest()[:8]
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", path.stem)[:32] or "nb"
    cells_meta = []
    full_cells = []
    py_chunks = []
    cell_map = []
    cell_sources = []
    cur_line = 1
    extracted_figs = []
    truncation = dict(outputs_omitted=0, errors_omitted=0, text_truncated=0, figures_omitted=0)

    for idx, cell in enumerate(nb["cells"]):
        if not isinstance(cell, dict):
            continue
        ctype = str(cell.get("cell_type", "unknown"))
        src_text = _as_text(cell.get("source", ""))
        text_outputs = []
        full_outputs = []
        errors = []
        raw_outputs = cell.get("outputs")
        if not isinstance(raw_outputs, list):
            raw_outputs = []
        for oidx, out in enumerate(raw_outputs):
            if not isinstance(out, dict):
                continue
            otype = out.get("output_type")
            if otype == "stream":
                t = _as_text(out.get("text", ""))
                full_outputs.append(t)
                if len(t) > 600:
                    truncation["text_truncated"] += 1
                if len(text_outputs) < 5:
                    text_outputs.append(t[:600])
                else:
                    truncation["outputs_omitted"] += 1
            elif otype == "error":
                err = f"{out.get('ename', '')}: {out.get('evalue', '')}"
                tb_raw = out.get("traceback")
                tb_clean = ""
                if isinstance(tb_raw, list) and tb_raw:
                    tb_joined = ANSI_RX.sub("", "\n".join(str(x) for x in tb_raw))
                    if len(tb_joined) > MAX_TRACEBACK_CHARS:
                        truncation["text_truncated"] += 1
                        tb_clean = tb_joined[:MAX_TRACEBACK_CHARS] + "\n... [traceback truncated]"
                    else:
                        tb_clean = tb_joined
                full_err = f"{err}\n{tb_clean}".strip() if tb_clean else err
                full_outputs.append(full_err)
                if len(full_err) > 300:
                    truncation["text_truncated"] += 1
                if len(errors) < 3:
                    errors.append(full_err[:300])
                else:
                    truncation["errors_omitted"] += 1
            elif otype in ("execute_result", "display_data"):
                data = out.get("data")
                if not isinstance(data, dict):
                    continue
                if "text/plain" in data:
                    t = _as_text(data["text/plain"])
                    full_outputs.append(t)
                    if len(t) > 600:
                        truncation["text_truncated"] += 1
                    if len(text_outputs) < 5:
                        text_outputs.append(t[:600])
                    else:
                        truncation["outputs_omitted"] += 1
                for mime, ext in (("image/png", ".png"), ("image/jpeg", ".jpg")):
                    if mime not in data:
                        continue
                    if fig_budget[0] <= 0 or fig_budget[1] <= 0:
                        truncation["figures_omitted"] += 1
                        continue
                    b64_str = _as_text(data[mime])
                    try:
                        img_bytes = base64.b64decode(b64_str)
                    except ValueError:
                        continue
                    if len(img_bytes) > fig_budget[1]:
                        truncation["figures_omitted"] += 1
                        continue
                    fname = f"{path_tag}_{stem}_cell{idx:03d}_out{oidx}{ext}"
                    (fig_dir / fname).write_bytes(img_bytes)
                    fig_budget[0] -= 1
                    fig_budget[1] -= len(img_bytes)
                    extracted_figs.append(
                        dict(
                            cell=idx,
                            output=oidx,
                            path=f"figures/{fname}",
                            sha256=sha256_bytes(img_bytes),
                            bytes=len(img_bytes),
                        )
                    )
        cells_meta.append(
            dict(
                index=idx,
                type=ctype,
                lines=len(src_text.splitlines()),
                saved_outputs_preview=text_outputs,
                errors_preview=errors,
            )
        )
        full_cells.append(dict(index=idx, type=ctype, source=src_text, outputs=full_outputs))
        if ctype == "code" and src_text.strip():
            cleaned = _strip_magics(src_text)
            cell_map.append((idx, cur_line))
            cell_sources.append((idx, cleaned))
            py_chunks.append(cleaned)
            # Match exact newline count of "\n".join(py_chunks) including trailing blank lines.
            cur_line += cleaned.count("\n") + 1

    cells_blob = json.dumps(full_cells, ensure_ascii=False, indent=2).encode("utf8")
    cells_archive = None
    if len(cells_blob) <= MAX_CELL_DUMP_BYTES:
        cname = f"{path_tag}_{stem}_cells.json"
        (cells_dir / cname).write_bytes(cells_blob)
        cells_archive = f"cells/{cname}"
    else:
        truncation["cells_archive_omitted"] = True

    combined = "\n".join(py_chunks)
    findings = (
        audit_python_source(combined, rel_path, cell_map=cell_map, cell_sources=cell_sources)
        if combined.strip()
        else []
    )
    return dict(
        path=rel_path,
        kind="ipynb",
        sha256=sha256_bytes(raw),
        cells=len(nb["cells"]),
        code_cells=sum(c["type"] == "code" for c in cells_meta),
        cells_archive=cells_archive,
        truncation=truncation,
        extracted_figures=extracted_figs,
        cell_summary=cells_meta,
        findings=findings,
    )


def run_audit(root: Path, out: Path) -> dict:
    root = root.resolve(strict=True)
    out = out.resolve()
    if out.exists() or (root.is_dir() and out.is_relative_to(root)):
        raise ValueError("choose a new output directory outside inputs")
    out.mkdir(mode=0o700, parents=True)
    fig_dir = out / "figures"
    fig_dir.mkdir(mode=0o700)
    cells_dir = out / "cells"
    cells_dir.mkdir(mode=0o700)
    fig_budget = [MAX_IMAGES, MAX_IMAGE_BYTES]

    targets = []
    skipped = []
    if root.is_file():
        if root.is_symlink():
            raise ValueError("symlink input refused")
        targets.append((root, root.name))
    else:
        for p in sorted(root.rglob("*")):
            rel = p.relative_to(root)
            if any(part.startswith(".") for part in rel.parts):
                continue
            if p.is_symlink():
                skipped.append(dict(path=rel.as_posix(), reason="symlink skipped"))
                continue
            if p.is_file() and p.suffix.lower() in CODE_EXTS:
                targets.append((p, rel.as_posix()))
    if len(targets) > MAX_FILES:
        raise ValueError(f"too many code files ({len(targets)} > {MAX_FILES}); partition input")

    records = []
    all_findings = []
    for path, rel in targets:
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                skipped.append(dict(path=rel, reason="exceeds 32 MiB"))
                continue
            ext = path.suffix.lower()
            if ext == ".ipynb":
                rec = audit_notebook(path, rel, fig_dir, cells_dir, fig_budget)
            else:
                raw = path.read_bytes()
                text = raw.decode("utf-8-sig", "replace")
                findings = audit_python_source(text, rel) if ext == ".py" else audit_r_source(text, rel)
                rec = dict(
                    path=rel,
                    kind=ext.lstrip("."),
                    sha256=sha256_bytes(raw),
                    lines=len(text.splitlines()),
                    extracted_figures=[],
                    findings=findings,
                )
            records.append(rec)
            all_findings.extend(rec["findings"])
        except (OSError, ValueError, TypeError, KeyError, RecursionError, json.JSONDecodeError) as exc:
            skipped.append(dict(path=rel, reason=str(exc)[:200]))

    report = dict(
        schema=2,
        execution_performed=False,
        files_audited=len(records),
        skipped=skipped,
        total_findings=len(all_findings),
        extracted_figures=sum(len(r["extracted_figures"]) for r in records),
        files=records,
        findings=all_findings,
    )
    (out / "audit.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    md = [
        "# 静态只读代码审阅摘要",
        f"共静默解析 {len(records)} 份代码/Notebook（零执行），提取保存态图表 {report['extracted_figures']} 张，"
        f"静态风险提示 {len(all_findings)} 条，跳过 {len(skipped)} 项。",
        "静态提示仅为复核起点，须结合原始输入数据表、运行日志与论文正文逐条核实。",
    ]
    for f in all_findings[:50]:
        loc = f"{f['file']}:L{f['line']}" + (f" (cell {f['cell']}:L{f['cell_line']})" if "cell" in f else "")
        md.append(f"- **[{f['severity']}] {f['kind']}** `{loc}` — {f['detail']}")
    (out / "summary.md").write_text("\n\n".join(md) + "\n", encoding="utf8")
    return report


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("input", type=Path, help="local code file or directory (read-only)")
    cli.add_argument("--out", type=Path, required=True, help="new output directory outside input")
    args = cli.parse_args()
    try:
        res = run_audit(args.input, args.out)
        print(
            json.dumps(
                dict(
                    files_audited=res["files_audited"],
                    total_findings=res["total_findings"],
                    extracted_figures=res["extracted_figures"],
                    skipped=len(res["skipped"]),
                )
            )
        )
    except (ValueError, OSError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()
