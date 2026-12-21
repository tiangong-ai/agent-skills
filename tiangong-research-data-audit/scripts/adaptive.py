#!/usr/bin/env python3
"""Local C → targeted D → independent E handoffs. No implicit model or network calls."""

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from copy import deepcopy
from pathlib import Path

from native_review import dump, output, sha


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


def validate(r, keys):
    if not isinstance(r, dict) or not all(isinstance(r.get(k), str) and r[k].strip() for k in keys):
        raise ValueError("missing review fields")
    if r["status"] not in ("retain", "exclude", "unresolved"):
        raise ValueError("invalid status")


def route(first, files, binding):
    if not isinstance(first, list):
        raise ValueError("expected a review array")
    pending = []
    ledger = []
    seen = set()
    for r in first:
        validate(r, ["id", "paper", "location", "observation", "status", "risk"])
        if r["id"] in seen:
            raise ValueError("duplicate id")
        seen.add(r["id"])
        if not isinstance(r.get("files"), list) or not r["files"] or not set(r["files"]) <= files:
            raise ValueError("unbound source id")
        if r["risk"] not in ("routine", "material", "conflict", "coverage", "cross"):
            raise ValueError("invalid risk")
        if r["status"] == "exclude" and not r.get("evidence"):
            raise ValueError("exclusion needs a counterexample")
        if r["risk"] != "routine" or r["status"] == "retain":
            pending.append(r["id"])
        ledger.append(dict(id=r["id"], status=r["status"], history=[dict(r, stage="C")]))
    return dict(
        schema=1,
        binding=binding,
        files=sorted(files),
        ledger=ledger,
        pending=pending,
        next="D" if pending else "review",
    )


def append(state, new):
    """New claims get a fresh verification branch, never overwrite a prior disposition."""
    addition = route(new, set(state["files"]), state["binding"])
    if any(r["id"] in {v["id"] for v in state["ledger"]} for r in addition["ledger"]):
        raise ValueError("new evidence must have a new id")
    if state["pending"]:
        raise ValueError("finish pending claims before appending, or open a separate branch")
    addition["ledger"] = state["ledger"] + addition["ledger"]
    addition["parent"] = fingerprint(state)
    return addition


def advance(state, stage, rows):
    if stage != state["next"] or stage not in ("D", "E") or not isinstance(rows, list):
        raise ValueError("unexpected review stage")
    revised = deepcopy(state)
    ids = {}
    for r in rows:
        validate(r, ["id", "test", "evidence", "status"])
        if r["id"] in ids:
            raise ValueError("duplicate review")
        ids[r["id"]] = r
    if ids.keys() != set(state["pending"]):
        raise ValueError("resolve every pending id once; append new observations separately")
    pending = []
    for item in revised["ledger"]:
        if item["id"] not in ids:
            continue
        new = ids[item["id"]]
        initial = item["history"][0]
        conflict = item["status"] != new["status"] and "unresolved" not in (
            item["status"],
            new["status"],
        )
        if stage == "D":
            if (
                conflict
                or initial["risk"] in ("material", "conflict", "cross")
                or new.get("critical") is True
            ):
                pending.append(item["id"])
            item["status"] = "disputed" if conflict else new["status"]
        elif item["status"] != new["status"]:
            item["status"] = "disputed"
        item["history"].append(dict(new, stage=stage))
    revised.update(parent=fingerprint(state), pending=pending, next="E" if pending else "review")
    return revised


def save(state, dest):
    dump(dest / "ledger.json", state)
    dump(dest / "digest.json", dict(sha256=sha(dest / "ledger.json")))
    # An independent reviewer sees no prior decision, severity, evidence or proposed method.
    keys = ("id", "files", "paper", "location", "observation")
    tasks = [
        {k: r["history"][0][k] for k in keys}
        for r in state["ledger"]
        if r["id"] in state["pending"]
    ]
    dump(dest / "handoff.json", tasks)
    print(json.dumps(dict(next=state["next"], pending=len(tasks), records=len(state["ledger"]))))


def compact(c):
    def side(s):
        o = c[s]
        return [
            o["file"],
            o.get("sheet", o["label"]),
            o.get("cells", o.get("crop", o.get("pixel_box"))),
            o.get("box"),
        ]

    return [c["id"], c["kind"], c["review"], side("a"), side("b"), c["test"], c["other_examples"]]


def expected(c):
    """Reasons to verify before raising an alert. Never remove the original card."""
    t = c["test"]
    a, b = t.get("gain"), t.get("offset")
    if a is None or b is None:
        return ""
    labels = [" ".join(c[k].get("labels", [])).lower() for k in ("a", "b")]
    both = " ".join(labels)
    if abs(a - 1) < 1e-6 and abs(abs(b) - 273.15) < 1e-5 and "temp" in both:
        return "check C/K"
    if abs(a + 1) < 1e-7 and any(abs(b - u) < 1e-6 for u in [1, 100]):
        return "check complementary fractions"
    if a > 0 and abs(b) < 1e-7 and "sd" in both and "sem" in both:
        n = max(a, 1 / a) ** 2
        if 2 <= round(n) <= 10000 and abs(n - round(n)) < 1e-5:
            return f"check SD/SEM n={round(n)}"
    return ""


def verify_packet(base, queue):
    if sha(base / "inventory.json") != queue["inventory"]:
        raise ValueError("queue and views differ")
    meta = read(base / "inventory.json")
    refs = [
        name
        for f in meta["files"]
        for name in [f.get("cells"), f.get("text"), *[v["path"] for v in f["views"]]]
        if name
    ]
    if set(refs) != meta["digests"].keys():
        raise ValueError("view inventory differs")
    for name, digest in meta["digests"].items():
        p = base / name
        if Path(name).name != name or p.is_symlink() or not p.is_file() or sha(p) != digest:
            raise ValueError("view changed")
    return meta


def local(packet, meta, queue, priority, scope):
    import cv2 as cv

    from forensic import focus

    cv.setNumThreads(1)
    frames = []
    vectors = []
    gaps = []
    hits = []
    checked = []
    # Unmarked sources without any nomination still receive structural coverage checks.
    files = sorted(meta["files"], key=lambda f: f["id"] not in priority)
    for f in files:
        ident = f["id"]
        warns = f.get("warnings", [])
        if not f["usable"] or warns:
            gaps.append(dict(file=ident, kind="coverage", reasons=warns[:4] or ["unreadable"]))
        if f.get("cells"):
            if len(vectors) >= 30000:
                gaps.append(dict(file=ident, kind="vector-limit"))
            else:
                with (packet / f["cells"]).open(encoding="utf8") as stream:
                    rows = list(focus.blocks(stream, ident))
                vectors.extend(rows)
                if len(rows) >= 1800:
                    gaps.append(dict(file=ident, kind="run-limit"))
        for v in f["views"]:
            key = ident + "@" + str(v["page"])
            if len(checked) >= scope:
                gaps.append(dict(file=ident, view=key, kind="deferred"))
                continue
            a = cv.imread(str(packet / v["path"]), cv.IMREAD_COLOR)
            if a is None:
                gaps.append(dict(file=ident, view=key, kind="decode"))
                continue
            checked.append(key)
            try:
                for m in focus.inspect_view(key, a, frames):
                    (gaps if m["kind"] == "gap" else hits).append(m)
            except (cv.error, ArithmeticError, ValueError) as exc:
                gaps.append(dict(file=ident, view=key, kind="partial", reason=str(exc)[:120]))
    hits.extend(focus.family_pairs(frames))
    if len(frames) > 100:
        gaps.append(dict(kind="frame-window", limit=100))
    for m in focus.number_hints(vectors):
        (gaps if m["kind"] == "gap" else hits).append(m)
    return dict(
        tested_views=checked,
        numeric_runs=len(vectors),
        frames=len(frames),
        coverage=gaps,
        observations=hits,
    )


def round_robin(rows):
    groups = defaultdict(list)
    for k, v in rows:
        groups[k].append(v)
    for i in range(max(map(len, groups.values()), default=0)):
        for values in groups.values():
            if i < len(values):
                yield values[i]


def summarize(queue, result, chars):
    """Preserve every ID separately from the token-bounded digest."""
    cues = []
    for c in queue["cards"]:
        reason = expected(c)
        signal = compact(c)
        if reason:
            signal.append(reason)
        rank = 0 if not reason and (c["review"] == "candidate" or c["local_overlap"]) else 1
        cues.append((rank, (c["a"]["paper"], c["kind"]), ["C", *signal]))
    for i, h in enumerate(result["observations"], 1):
        kind = h["kind"]
        row = dict(h)
        if kind == "family":
            row["pair_count"] = len(row["pairs"])
            row["pairs"] = row["pairs"][:1]
        if kind == "flank":
            row["steps"] = row["steps"][:1]
        if kind == "off-peak":
            row["windows"] = row["windows"][:1]
        if kind == "numbers" and row.get("pattern") in ("same", "affine"):
            continue
        ref = h.get("view", h.get("left", ""))
        source = ref[0] if isinstance(ref, list) and ref else str(ref).split("@")[0]
        cues.append(
            (
                int(kind in ("flank", "numbers")),
                (source, kind),
                ["D", i, row],
            )
        )
    for i, g in enumerate(result["coverage"], 1):
        cues.append((1, (g.get("file", ""), g["kind"]), ["gap", i, g]))
    # Give each stage a turn, then each method (including distinct numeric
    # patterns), before one long queue can consume the whole preview.
    methods = defaultdict(list)
    ranked = []
    for rank in (0, 1):
        for row in round_robin((k, row) for a, k, row in cues if a == rank):
            stage = row[0]
            method = (
                (row[2], row[6].get("pattern"))
                if stage == "C"
                else (row[2]["kind"], row[2].get("pattern"))
            )
            methods[stage, method].append(len(ranked))
            ranked.append(row)
    lines = []
    remaining = chars

    def show(i):
        nonlocal remaining
        row = ranked[i]
        ranked[i] = None  # A row that does not fit now cannot fit later.
        line = json.dumps(row, ensure_ascii=False, separators=(",", ":"))
        if len(line) + 1 > remaining:
            return False
        lines.append(line)
        remaining -= len(line) + 1
        return True

    for group in round_robin((stage, indices) for (stage, _), indices in methods.items()):
        for i in group:
            if remaining < 10 or show(i):
                break
    for i, row in enumerate(ranked):
        if remaining < 10:
            break
        if row is not None:
            show(i)
    return lines, len(cues) - len(lines) + sum(
        h["kind"] == "numbers" and h.get("pattern") in ("same", "affine")
        for h in result["observations"]
    )


def atlas(packet, meta, result, dest):
    """Display auxiliary background windows beside the untouched crop."""
    import cv2 as cv
    import numpy as np

    views = {f["id"] + "@" + str(v["page"]): v["path"] for f in meta["files"] for v in f["views"]}
    previous = None
    count = 0
    tiles = []

    # Write fixed-size contact sheets, keeping view coordinates and the same intensity gain.
    def flush():
        nonlocal count
        if not tiles:
            return
        name = f"background-{count:03d}.png"
        if not cv.imwrite(str(dest / name), np.vstack(tiles)):
            raise OSError("failed to save comparison")
        count += 1
        tiles.clear()

    for i, item in enumerate(result["observations"], 1):
        if item["kind"] != "flank":
            continue
        key = item["view"]
        if key != previous:
            g = cv.imread(str(packet / views[key]), cv.IMREAD_GRAYSCALE)
            previous = key
        x, y, w, h = item["box"]
        patch = g[y : y + h, x : x + w]
        mid = float(np.median(patch))
        enlarged = np.clip((patch.astype(float) - mid) * 18 + 128, 0, 255).astype(np.uint8)
        scale = min(450 / w, 96 / h)
        size = (max(1, round(w * scale)), max(1, round(h * scale)))
        tile = np.full((124, 928), 255, np.uint8)
        for px, a in ((5, patch), (469, enlarged)):
            tile[25 : 25 + size[1], px : px + size[0]] = cv.resize(
                a, size, interpolation=cv.INTER_AREA
            )
        cv.putText(
            tile,
            f"D{i} {key}  {x},{y},{w},{h}                 median={mid:g}   contrast x18 / clipped",
            (7, 17),
            0,
            0.49,
            0,
            1,
        )
        item["diagnostic"] = f"background-{count:03d}.png"
        tiles.append(tile)
        if len(tiles) == 8:
            flush()
    flush()
    result["background_sheets"] = count


def run(args):
    packet = args.packet
    queue = read(args.queue)
    meta = verify_packet(packet, queue)
    ids = {f["id"] for f in meta["files"]}
    if args.observations:
        initial = read(args.observations)
        state = route(initial, ids, queue["inventory"])
    else:
        state = None
    priority = {
        c[k]["file"]
        for c in queue["cards"]
        for k in ("a", "b")
        if c["review"] == "candidate" or c["local_overlap"]
    }
    if state:
        priority.update(k for r in initial for k in r["files"] if r["id"] in state["pending"])
    result = local(packet, meta, queue, priority, args.views)
    lines, remaining = summarize(queue, result, args.chars)
    result.update(
        source_report=queue["source_report"],
        inventory=queue["inventory"],
        queue_sha256=sha(args.queue),
        deferred_in_brief=remaining,
    )
    dest = output(args.out, [packet, args.queue])
    atlas(packet, meta, result, dest)
    # Keep compact coordinates and the complete worklist separate.
    dump(
        dest / "coverage.json",
        dict(
            preview=dict(
                available={
                    "C": len(queue["cards"]),
                    "D": len(result["observations"]),
                    "gap": len(result["coverage"]),
                },
                shown=Counter(json.loads(line)[0] for line in lines),
                deferred=remaining,
            ),
            unpaired=queue["unmatched"],
            not_prepared=[f["id"] for f in meta["files"] if not f["usable"]],
            structural_gaps=result["coverage"],
            audit_sample=sorted(
                queue["unmatched"], key=lambda k: fingerprint([queue["inventory"], k])
            )[: max(1, (len(queue["unmatched"]) + 9) // 10)],
        ),
    )
    dump(dest / "focus.json", result)
    (dest / "brief.jsonl").write_text("\n".join(lines) + "\n", encoding="utf8")
    if state:
        save(state, dest)
    print(
        json.dumps(
            dict(
                views=len(result["tested_views"]),
                frames=result["frames"],
                D=Counter(h["kind"] for h in result["observations"]),
                gaps=len(result["coverage"]),
                deferred_in_brief=remaining,
            )
        )
    )


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="action", required=True)
    screen = commands.add_parser("inspect")
    screen.add_argument("packet", type=Path)
    screen.add_argument("queue", type=Path)
    screen.add_argument("--observations", type=Path)
    screen.add_argument("--views", type=int, default=64)
    screen.add_argument("--chars", type=int, default=12000)
    start = commands.add_parser("route")
    start.add_argument("packet", type=Path)
    start.add_argument("observations", type=Path)
    step = commands.add_parser("advance")
    step.add_argument("ledger", type=Path)
    step.add_argument("stage", choices=["D", "E"])
    step.add_argument("results", type=Path)
    more = commands.add_parser("append")
    more.add_argument("ledger", type=Path)
    more.add_argument("results", type=Path)
    for cmd in [screen, start, step, more]:
        cmd.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    try:
        if args.action == "inspect":
            if not 1 <= args.views <= 1000 or not 256 <= args.chars <= 200000:
                raise ValueError("bad work limits")
            run(args)
        elif args.action == "route":
            inventory = args.packet / "inventory.json"
            meta = verify_packet(args.packet, dict(inventory=sha(inventory)))
            state = route(read(args.observations), {f["id"] for f in meta["files"]}, sha(inventory))
            save(state, output(args.out, [args.packet]))
        else:
            if sha(args.ledger) != read(args.ledger.parent / "digest.json")["sha256"]:
                raise ValueError("ledger changed")
            state = (
                append(read(args.ledger), read(args.results))
                if args.action == "append"
                else advance(read(args.ledger), args.stage, read(args.results))
            )
            save(state, output(args.out, [args.ledger, args.results]))
    except (
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        OSError,
        ImportError,
    ) as ex:
        cli.error(str(ex))


if __name__ == "__main__":
    main()
