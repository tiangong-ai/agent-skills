"""Reproducible, offline retrieval comparison. External papers never enter the test image."""

import argparse
import json
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

import numpy as np

SCRIPT = Path(__file__).resolve().parents[1] / "forensics.py"


def run(root, paths, tag, *args):
    dest = root / tag
    started = time.perf_counter()
    command = [
        sys.executable,
        "-B",
        str(SCRIPT),
        str(paths),
        "--out",
        str(dest),
        "--cache",
        str(root / "cache"),
        "--preview-limit",
        "0",
        *args,
    ]
    subprocess.run(command, check=True, capture_output=True)
    elapsed = time.perf_counter() - started
    result = json.loads((dest / "report.json").read_text(encoding="utf-8"))
    print(
        json.dumps(
            {
                "run": tag,
                "wall_s": round(elapsed, 4),
                **result["stats"],
                "status": Counter(f["status"] for f in result["files"]),
            }
        )
    )
    return result


def planted(root, size, seed):
    # All pairs share peaks. Only half also share a nonstationary observation.
    rng = np.random.default_rng(seed)
    paths = root / "challenge"
    paths.mkdir()
    x = np.arange(512, dtype=np.float64)
    common = sum(40 * np.exp(-(((x - k) / 4) ** 2)) for k in (52, 148, 353, 417))
    truth = {}
    for n in range(size):
        a = common + rng.normal(size=len(x))
        b = common + rng.normal(size=len(x))
        names = f"{n:04}-a.csv", f"{n:04}-b.csv"
        if n % 2 == 0:
            u, v = map(int, rng.integers(10, 204, size=2))
            length = int(rng.integers(96, 255))
            gain = float(rng.uniform(0.4, 3))
            b[v : v + length] = a[u : u + length] * gain + rng.uniform(-30, 30)
            if n % 4 == 0:
                b[v : v + length] += rng.normal(size=length) * gain * 0.0007
            truth[names] = (u, v, length)
        for name, y in zip(names, [a, b]):
            np.savetxt(
                paths / name,
                np.column_stack((x, y)),
                fmt="%.9f",
                delimiter=",",
                header="x,I",
                comments="",
            )
    return paths, truth


def measure(result, truth):
    found, unexpected = set(), set()
    for match in result["matches"]:
        names = tuple(
            result["files"][result["items"][match[k]]["file"]]["path"] for k in ("a", "b")
        )
        if names in truth:
            u, v, n = truth[names]
            a, b = match["a_range"]["x"], match["b_range"]["x"]
            if a[0] - b[0] == u - v and min(a[1] + 1, u + n) - max(a[0], u) >= n * 0.75:
                found.add(names)
                continue
        unexpected.add(names)
    print(
        json.dumps(
            {
                "located": len(found),
                "planted": len(truth),
                "other_pairs": len(unexpected),
                "missed": sorted(truth.keys() - found),
            }
        )
    )
    return found, unexpected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=9092)
    parser.add_argument("--pairs", type=int, default=32)
    parser.add_argument("--corpus", type=Path, help="separate authorized local corpus")
    parser.add_argument("--jobs", type=int, default=1)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        if args.corpus:
            paths = args.corpus
        else:
            paths, truth = planted(root, args.pairs, args.seed)
        flags = ["--jobs", str(args.jobs)]
        cold = run(root, paths, "cold", *flags)
        warm = run(root, paths, "repeat", *flags)
        if cold["matches"] != warm["matches"]:
            raise SystemExit("cache changed evidence")
        if not args.corpus:
            indexed, unexpected = measure(cold, truth)
            if args.pairs <= 48:
                full, other = measure(run(root, paths, "all_pairs", "--exhaustive"), truth)
                if indexed != full or unexpected != other:
                    raise SystemExit("pair selection changed on the control")
            if unexpected or len(indexed) < 0.9 * len(truth):
                raise SystemExit("retrieval control failed")


if __name__ == "__main__":
    main()
