#!/usr/bin/env python3
"""Screen local tables. Results are conditional checks, not scientific approval."""
import argparse
import csv
from fractions import Fraction
import json
from math import ceil, floor
import re
import sys
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

import checks
from audit_tables import read_table


CONTEXT = ("dataset", "run", "group", "metric", "unit", "aggregation")
FIELDS = {
    "trace": ("id", "locator", "kind", *CONTEXT, "value", "precision"),
    "grim": ("id", "locator", "kind", "value", "n", "items"),
}
UNKNOWN = {"", "?", "unknown", "na", "n/a", "null", "none", "-", "未知", "不详"}


def unknown(text):
    return text.casefold() in UNKNOWN


def interval(raw, precision):
    """Closed endpoints admit either tie direction. Never round through float."""
    if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)", raw):
        raise ValueError("expected a plain decimal, preserving printed zeros")
    if precision not in {"exact", "rounded"}:
        raise ValueError("precision must be exact or rounded")
    value = Fraction(raw)
    places = len(raw.partition(".")[2])
    margin = Fraction(1, 2 * 10**places) if precision == "rounded" else 0
    return value - margin, value + margin


def positive(raw):
    if not re.fullmatch(r"[0-9]+", raw) or int(raw) < 1:
        raise ValueError("expected a positive integer")
    return int(raw)


def grim(row):
    """Test existence of an integer sum, without reconstructing observations."""
    if row["kind"] not in {"integer_mean", "percent"}:
        raise ValueError("kind must be integer_mean or percent")
    if any(unknown(row[field]) for field in ("n", "items", "value")):
        return {"result": "incomplete"}
    n, items = positive(row["n"]), positive(row["items"])
    low, high = interval(row["value"], "rounded")
    if row["kind"] == "percent":
        if items != 1 or not 0 <= Fraction(row["value"]) <= 100:
            raise ValueError("percent requires items=1 and value in [0,100]")
        low, high = low * n / 100, high * n / 100
    else:
        low, high = low * n * items, high * n * items
    first, last = ceil(low), floor(high)
    if row["kind"] == "percent":
        # Clip feasible counts, not the rounding boundaries used to detect ties.
        first, last = max(0, first), min(n, last)
    if first > last:
        result = "incompatible"
    elif floor(low) + 1 >= high:  # No integer strictly inside the interval.
        result = "tie_only"
    else:
        result = "compatible"
    return {"result": result, "sum_interval": [str(low), str(high)],
            "integer_range": [first, last] if first <= last else None}


def context(row):
    return tuple(row[field] for field in CONTEXT)


def trace(rows):
    """Only compare like with like. Never choose a run by its value."""
    claims, index, incomplete = [], {}, []
    for row in rows:
        if row["kind"] not in {"claim", "evidence"}:
            raise ValueError(f"{row['id']}: kind must be claim or evidence")
        if not unknown(row["value"]) and not unknown(row["precision"]):
            try:
                interval(row["value"], row["precision"])
            except ValueError as exc:
                raise ValueError(f"{row['id']}: {exc}") from exc
        if row["kind"] == "claim":
            claims.append(row)
        elif any(unknown(item) for item in context(row)):
            incomplete.append(row)
        else:
            index.setdefault(context(row), []).append(row)
    if not claims:
        raise ValueError("trace requires at least one claim")

    # Each partial row constrains a subset of the six fields. Look up each
    # distinct subset once per claim instead of rescanning the entire log.
    partial = {}
    for pos, row in enumerate(incomplete):
        fields = tuple(k for k in CONTEXT if not unknown(row[k]))
        projection = tuple(row[k] for k in fields)
        partial.setdefault(fields, {}).setdefault(projection, []).append(pos)

    results = []
    remaining = 100_000
    for claim in claims:
        key = context(claim)
        matches = index.get(key, [])
        remaining -= len(matches)
        if remaining < 0:
            raise ValueError("too many trace matches: split by context")
        entry = {"claim": claim, "evidence": matches}
        if any(unknown(item) for item in key):
            result = "incomplete"
        elif len(matches) > 1:
            result = "ambiguous"
        elif any(unknown(claim[field]) for field in ("value", "precision")):
            result = "incomplete"
        else:
            # A partial log might be another candidate for this very claim.
            positions = [pos for fields, lookup in partial.items()
                         for pos in lookup.get(tuple(claim[k] for k in fields), ())]
            remaining -= len(positions)
            if remaining < 0:
                raise ValueError("too many partial matches: narrow context first")
            possible = [incomplete[pos]["id"] for pos in sorted(positions)]
            if possible:
                entry["possible_evidence_ids"] = possible
                result = "incomplete"
            elif not matches:
                result = "missing_key"
            elif any(unknown(matches[0][k]) for k in ("value", "precision")):
                result = "incomplete"
            else:
                result, entry["intervals"] = compare(claim, matches[0])
        results.append({**entry, "result": result})
    return {"results": results, "unkeyed_evidence": incomplete}


def compare(claim, evidence):
    left, right = [interval(r["value"], r["precision"]) for r in (claim, evidence)]
    intervals = [[str(a), str(b)] for a, b in (left, right)]
    lo, hi = max(left[0], right[0]), min(left[1], right[1])
    if lo > hi:
        return "incompatible", intervals
    if lo == hi and any(a != b and lo in (a, b) for a, b in (left, right)):
        return "tie_only", intervals
    return "compatible", intervals


def screen(rows, args):
    mode = args.mode
    if mode == "profile":
        return checks.profile(rows, args.key, args.missing)
    if mode == "recalculate":
        return checks.recalculate(rows, args)
    columns = FIELDS[mode] if mode in FIELDS else checks.FIELDS[mode].split()
    if set(rows[0]) != set(columns):
        raise ValueError("expected columns: " + ",".join(columns))
    ids = set()
    for line, row in enumerate(rows, 2):
        if any(v.strip() != v for v in row.values()):
            raise ValueError(f"record {line}: trim surrounding whitespace explicitly")
        if unknown(row["id"]) or row["id"] in ids or unknown(row["locator"]):
            raise ValueError(f"record {line}: require unique id and locator")
        if mode in FIELDS and any(len(row[k]) > 100 for k in ("value", "n", "items") if k in row):
            raise ValueError("numeric field too long")
        ids.add(row["id"])
    if mode == "trace":
        return trace(rows)
    if mode == "balance":
        return checks.balance(rows, args.tolerance)
    if mode == "mapping":
        return checks.mapping(rows)
    check = {"grim": grim, "sensitivity": checks.sensitivity, "units": checks.units,
             "qc": checks.qc}[mode]
    results = []
    for line, row in enumerate(rows, 2):
        try:
            results.append({"input": row, **check(row)})
        except ValueError as exc:
            raise ValueError(f"record {line}: {exc}") from exc
    return {"results": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    for mode in ("profile", "recalculate", *FIELDS, *checks.FIELDS):
        columns = ", ".join(FIELDS[mode]) if mode in FIELDS else checks.FIELDS.get(mode, "user table")
        command = modes.add_parser(mode, description="Columns: " + columns)
        command.add_argument("file", help="UTF-8 CSV, JSON array or simple .xlsx sheet")
        command.add_argument("--sheet", help="exact visible Excel sheet name")
        if mode == "profile":
            command.add_argument("--key", action="append", default=[], help="repeat for a composite key")
            command.add_argument("--missing", action="append", default=[], help="additional missing token")
        if mode == "recalculate":
            command.add_argument("--value", default="value")
            command.add_argument("--group", action="append", default=[])
            option = command.add_mutually_exclusive_group()
            option.add_argument("--replicate", help="independent unit ID, average readings within unit")
            option.add_argument("--weight", help="nonnegative weight column")
        if mode == "balance":
            command.add_argument("--tolerance", required=True, help="absolute residual limit in flow units")
    args = parser.parse_args()
    try:
        rows, digest = read_table(args.file, args.sheet)
        report = screen(rows, args)
    except (OSError, ValueError, csv.Error, KeyError, ParseError, BadZipFile,
            RuntimeError, LookupError, OverflowError) as exc:
        parser.error(str(exc))
    settings = {k: v for k, v in vars(args).items() if k not in ("mode", "file")}
    json.dump({"mode": args.mode, "sha256": digest, "records": len(rows),
               "settings": settings, **report}, sys.stdout, ensure_ascii=False, indent=2)
    print()


if __name__ == "__main__":
    main()
