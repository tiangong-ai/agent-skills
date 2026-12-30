#!/usr/bin/env python3
"""Local evidence preparation. Never calls a model, executes manuscript code or opens a network connection."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys


def sha(p):
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def dump(path, obj):
    with path.open("x", encoding="utf8") as stream:
        json.dump(obj, stream, ensure_ascii=False, indent=2, allow_nan=False)


def output(path, inputs):
    dest = path.resolve()
    if dest.exists() or any(dest.is_relative_to(p.resolve()) for p in inputs):
        raise ValueError("choose a new output directory outside inputs")
    dest.mkdir(mode=0o700, parents=True)
    return dest


def prepare(args):
    import forensics as scan
    import cv2 as cv
    import numpy as np
    import pypdfium2 as pdf
    from forensic import workbook, vision, ingest
    from xml.parsers.expat import ExpatError
    from zlib import error as ZlibError

    root = args.input.resolve(strict=True)
    missing = []
    paths = scan.sources(root, missing)
    dest = output(args.out, [root])
    records = []
    key = []
    totals = {"pages": 0, "cells": 0, "written_bytes": 0}
    budget = args.max_mib * 1024**2
    digests = {}

    def put(name, blob):
        if totals["written_bytes"] + len(blob) > budget:
            raise ValueError("output limit reached; split the material")
        with (dest / name).open("xb") as f:
            f.write(blob)
        digests[name] = hashlib.sha256(blob).hexdigest()
        totals["written_bytes"] += len(blob)
        return name

    def render(image, ix, meta):
        if image is None or image.size == 0:
            raise ValueError("empty visual")
        # cv.imencode is used for decoded, lossless views only. Resizing is recorded.
        h, w = image.shape[:2]
        if h * w > 32000000:
            raise ValueError("image pixel limit")
        view = vision.fit(image, args.side)
        label = f"{record['id']}-p{ix:03}"
        success, buf = cv.imencode(".png", view)
        if not success:
            raise ValueError("PNG conversion failed")
        name = put(label + "-view.png", buf.tobytes())
        record["views"].append(
            dict(page=ix, path=name, decoded_wh=[w, h], view_wh=list(view.shape[1::-1]), **meta)
        )
        totals["pages"] += 1

    for k, (path, cfg) in enumerate(paths, 1):
        ident = f"F{k:04}"
        record = dict(id=ident, paper=cfg["paper"], views=[], warnings=[])
        records.append(record)
        key.append(dict(id=ident, path=cfg["path"], paper=cfg["paper"]))
        suffix = path.suffix.lower()
        try:
            if not path.is_file() or path.stat().st_size > scan.MAX_SIZE:
                raise ValueError("missing or too large")
            record["sha256"] = sha(path)
            if cfg.get("regions"):
                raise ValueError("region-limited manifest: prepare approved crops separately")
            if suffix == ".xlsx":
                buffer = []
                size = 0
                skipped = 0

                def keep(sheet, addr, kind, value):
                    nonlocal size, skipped
                    if len(buffer) >= args.cells or size >= 16 * 1024**2:
                        skipped += 1
                        return
                    # JSON strings keep formulas inert. Never substitute formula cache values.
                    line = (
                        json.dumps([sheet, addr, kind, value[:512]], ensure_ascii=False) + "\n"
                    ).encode()
                    buffer.append(line)
                    size += len(line)

                tabs = workbook.read(path, cfg.get("sheet"), record["warnings"], capture=keep)
                record["sheets"] = [
                    {
                        a: v
                        for a, v in t.items()
                        if a
                        in (
                            "sheet",
                            "hidden",
                            "hidden_ranges",
                            "merged",
                            "literals",
                            "formulas",
                            "excluded",
                        )
                    }
                    for t in tabs
                ]
                if skipped:
                    record["warnings"].append(f"cell extract capped, {skipped} omitted")
                # Only export successful sheets, even when a later cell invalidated a sheet.
                covered = {t["sheet"] for t in tabs}
                emitted = [s for s in buffer if json.loads(s)[0] in covered]
                record["cells"] = put(ident + "-cells.jsonl", b"".join(emitted))
                record["exported_cells"] = len(emitted)
                totals["cells"] += len(emitted)
            elif suffix == ".pdf":
                with pdf.PdfDocument(path) as doc:
                    if len(doc) > 500:
                        raise ValueError("PDF page limit")
                    record["page_count"] = len(doc)
                    for n in range(1, len(doc) + 1):
                        if args.pages and n not in args.pages:
                            continue
                        if totals["pages"] >= args.max_views:
                            raise ValueError("view limit reached")
                        page = doc[n - 1]
                        try:
                            size = max(page.get_width(), page.get_height())
                            if not 0 < size < 1e5:
                                raise ValueError("bad PDF dimensions")
                            scale = min(args.side / size, 4.0)
                            bitmap = page.render(scale=scale)
                            try:
                                render(bitmap.to_numpy(), n, dict(render_scale=scale))
                            finally:
                                bitmap.close()
                        finally:
                            page.close()
                    if len(record["views"]) != len(doc):
                        record["warnings"].append("selected pages only")
            elif suffix in ingest.IMAGE:
                if totals["pages"] >= args.max_views:
                    raise ValueError("view limit reached")
                if suffix in (".tif", ".tiff") and cv.imcount(str(path)) != 1:
                    raise ValueError("export individual frames")
                render(
                    cv.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv.IMREAD_UNCHANGED),
                    1,
                    {},
                )
            elif suffix in (".csv", ".tsv", ".xy", ".dat", ".txt"):
                with path.open("rb") as stream:
                    data = stream.read(1024**2 + 1)
                if len(data) > 1024**2:
                    record["warnings"].append("first MiB only")
                record["text"] = put(
                    ident + "-text.txt", data[: 1024**2].decode("utf-8-sig", "replace").encode()
                )
            else:
                raise ValueError("no native view for this type; inspect original separately")
        except (
            OSError,
            ValueError,
            TypeError,
            RuntimeError,
            ArithmeticError,
            IndexError,
            KeyError,
            scan.BadZipFile,
            scan.ParseError,
            ExpatError,
            ZlibError,
            cv.error,
        ) as exc:
            record["warnings"].append(str(exc)[:260])
        record["usable"] = bool(
            record["views"]
            or record.get("text")
            or (record.get("cells") and record.get("exported_cells"))
        )
    dump(dest / "source-key.json", dict(files=key, unlisted=missing))
    dump(dest / "inventory.json", dict(files=records, digests=digests, **totals))
    print(json.dumps(totals))
    return 0 if any(r["usable"] for r in records) else 3


def queue(args):
    """Only run after first-look notes are saved. Preserve both priority and context."""
    base = args.packet
    inventory = json.loads((base / "inventory.json").read_text(encoding="utf8"))
    files = inventory["files"]
    artifacts = [
        name
        for f in files
        for name in [f.get("cells"), f.get("text"), *[v["path"] for v in f["views"]]]
        if name
    ]
    if set(artifacts) != set(inventory["digests"]):
        raise ValueError("missing view digest")
    for name in artifacts:
        source = base / name
        if (
            Path(name).name != name
            or source.is_symlink()
            or not source.is_file()
            or sha(source) != inventory["digests"][name]
        ):
            raise ValueError("view changed; recreate from the original")
    key = json.loads((base / "source-key.json").read_text(encoding="utf8"))["files"]
    data = json.loads(args.report.read_text(encoding="utf8"))
    if not len(key) == len(files) == len(data["files"]):
        raise ValueError("input set changed")
    for src, ref, f in zip(files, key, data["files"]):
        if (
            not src.get("sha256")
            or src["sha256"] != f.get("sha256")
            or src["id"] != ref["id"]
            or src["paper"] != f["paper"]
            or ref["path"] != f["path"]
        ):
            raise ValueError("mismatched source, paper or version")
    used = set()
    cards = []
    for i, m in enumerate(data["matches"], 1):
        card = dict(
            id=i, kind=m["kind"], review=m["review"], check=m["check"], relation=m["relation"]
        )
        for s in ["a", "b"]:
            o = data["items"][m[s]]
            f = files[o["file"]]
            endpoint = {
                k: o[k]
                for k in ("label", "page", "crop", "sheet", "object", "pixel_box", "roi")
                if k in o
            }
            endpoint.update(file=f["id"], paper=f["paper"])
            for tag, raw in [
                ("range", s + "_range"),
                ("box", "box_" + s),
                ("cells", "cells_" + s),
                ("labels", "labels_" + s),
            ]:
                if raw in m:
                    endpoint[tag] = m[raw]
            card[s] = endpoint
            used.add(f["id"])
        card["test"] = {
            k: m[k]
            for k in (
                "pattern",
                "points",
                "gain",
                "offset",
                "inliers",
                "detail_correlation",
                "quarter_correlations",
                "pixel_interval",
                "off_peak_correlation",
                "a_rows",
                "b_rows",
                "axis_gain",
                "quantization_step",
                "stretch_ratio",
            )
            if k in m
        }
        card["other_examples"] = len(m.get("related", []))
        card["local_overlap"] = (
            m["review"] == "context"
            and m["kind"] in ("copy-move", "overlap")
            and m.get("inliers", 0) >= 12
        )
        cards.append(card)
    dest = output(args.out, [base, args.report])
    dump(
        dest / "queue.json",
        dict(
            cards=cards,
            unmatched=[f["id"] for f in files if f["id"] not in used],
            source_report=sha(args.report),
            inventory=sha(base / "inventory.json"),
        ),
    )
    print(json.dumps(dict(cards=len(cards), local_overlap=sum(c["local_overlap"] for c in cards))))
    return 0


def usage(args):
    fields = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens")
    counts = dict.fromkeys(fields, 0)
    turns = 0
    if len({p.resolve() for p in args.log}) != len(args.log):
        raise ValueError("duplicate usage log")
    for path in args.log:
        started = completed = 0
        with path.open(encoding="utf8") as stream:
            for line in stream:
                event = json.loads(line)
                if event.get("type") == "turn.failed":
                    raise ValueError("failed turn, retain as incomplete")
                if event.get("type") == "turn.started":
                    started += 1
                if event.get("type") != "turn.completed":
                    continue
                row = event["usage"]
                for k in fields:
                    v = row.get(k)
                    if v is None and k in (fields[1], fields[3]):
                        counts[k] = None
                    elif type(v) is not int or v < 0:
                        raise ValueError("bad token counter")
                    elif counts[k] is not None:
                        counts[k] += v
                if (row.get("cached_input_tokens") or 0) > row["input_tokens"]:
                    raise ValueError("bad cache counter")
                completed += 1
        if not completed or (started and started != completed):
            raise ValueError("usage missing or incomplete")
        turns += completed
    counts.update(
        total=counts["input_tokens"] + counts["output_tokens"],
        turns=turns,
        uncached_input=None
        if counts[fields[1]] is None
        else counts["input_tokens"] - counts[fields[1]],
    )
    print(json.dumps(counts))
    return 0


def reconcile(args):
    def load(path, keys):
        rows = json.loads(path.read_text(encoding="utf8"))
        if not isinstance(rows, list):
            raise ValueError("expected a JSON array")
        index = {}
        for r in rows:
            if not all(isinstance(r[k], str) and r[k].strip() for k in keys):
                raise ValueError("missing review evidence")
            if r["id"] in index or r["status"] not in ("retain", "exclude", "unresolved"):
                raise ValueError("bad decision or duplicate id")
            index[r["id"]] = r
        return index

    first = load(args.first, ("id", "paper", "location", "observation", "status"))
    second = load(args.second, ("id", "test", "evidence", "status"))
    if first.keys() != second.keys():
        raise ValueError("every claim needs an explicit challenge; separate new claims")
    out = output(args.out, [args.first, args.second])
    rows = []
    for k, a in first.items():
        b = second[k]
        rows.append(
            dict(
                id=k,
                first=a,
                challenge=b,
                status=a["status"] if a["status"] == b["status"] else "disputed",
            )
        )
    dump(
        out / "adjudication.json",
        dict(
            utc=datetime.now(timezone.utc).isoformat(),
            first_sha256=sha(args.first),
            second_sha256=sha(args.second),
            rows=rows,
        ),
    )
    return 0


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(required=True)
    for f, fields in (
        (prepare, ("input",)),
        (queue, ("packet", "report")),
        (reconcile, ("first", "second")),
        (usage, ()),
    ):
        cmd = sub.add_parser(f.__name__)
        cmd.set_defaults(handler=f)
        for k in fields:
            cmd.add_argument(k, type=Path)
        if f == usage:
            cmd.add_argument("log", type=Path, nargs="+")
        else:
            cmd.add_argument("--out", type=Path, required=True)
        if f == prepare:
            cmd.add_argument("--side", type=int, default=1440)
            cmd.add_argument("--max-views", type=int, default=120)
            cmd.add_argument("--max-mib", type=int, default=384)
            cmd.add_argument("--cells", type=int, default=50000)
            cmd.add_argument("--pages", type=int, nargs="+")
    args = cli.parse_args()
    if args.handler == prepare and not (
        384 <= args.side <= 4096
        and 0 < args.max_views <= 1000
        and 1 <= args.max_mib <= 2048
        and 0 < args.cells <= 250000
        and all(v > 0 for v in args.pages or [])
    ):
        cli.error("check view, page and cell limits")
    try:
        return args.handler(args)
    except (ValueError, TypeError, KeyError, IndexError, OSError, AttributeError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
