"""Arithmetic screens on explicit values, with no inferred scientific acceptance limits."""
from collections import defaultdict
from decimal import Decimal, localcontext
from fractions import Fraction
import re

FIELDS = {
    "units": "id locator value unit target",
    "balance": "id locator group kind value unit",
    "mapping": "id locator kind source target share",
    "sensitivity": "id locator low high a0 a1 b0 b1",
    "qc": "id locator kind x y reference lower upper unit",
}
NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee]([+-]?\d{1,3}))?", re.ASCII)


def number(text):
    m = NUMBER.fullmatch(text.strip()) if len(text) <= 100 else None
    if not m or abs(int(m[1] or 0)) > 100:
        raise ValueError("expected a finite decimal (max 100 characters, exponent ±100)")
    return Fraction(text.strip())


def decimal(value, *, sqrt=False):
    with localcontext() as ctx:
        ctx.prec = 24
        x = Decimal(value.numerator) / Decimal(value.denominator)
        return format((x.sqrt() if sqrt else x).normalize(), "f")


def required(value):
    if value != value.strip() or value.casefold() in {
            "", "-", "?", "null", "none", "n/a", "unknown", "未知", "不详"}:
        raise ValueError("missing required key or unit")
    return value


def check_columns(row, names):
    if any(k not in row for k in names) or len(set(names)) != len(names):
        raise ValueError("choose distinct existing columns for each role")


def groups(rows, keys):
    result = defaultdict(list)
    for i, row in enumerate(rows, 2):
        result[tuple(required(row[k]) for k in keys)].append((i, row))
    return result


def duplicates(items):
    index = defaultdict(list)
    for i, key in items:
        index[key].append(i)
    return [lines for lines in index.values() if len(lines) > 1]


def profile(rows, keys, missing):
    check_columns(rows[0], keys)
    missing = {"", *(t.strip() for t in missing)}
    columns = {}
    for name in rows[0]:
        empty, other, values = [], [], []
        for i, row in enumerate(rows, 2):
            raw = row[name].strip()
            if raw in missing:
                empty.append(i)
                continue
            try:
                values.append(number(raw))
            except ValueError:
                other.append(i)
        col = {"missing": empty, "non_numeric": other, "numeric_count": len(values)}
        if values:
            values.sort()
            mid = len(values) // 2
            median = (values[mid] + values[(len(values) - 1) // 2]) / 2
            col.update(min=decimal(values[0]), median=decimal(median), max=decimal(values[-1]))
        columns[name] = col
    result = {"columns": columns, "duplicate_rows": duplicates(
        (i, tuple(row.values())) for i, row in enumerate(rows, 2))}
    if keys:
        identifiers = [(i, tuple(row[k] for k in keys)) for i, row in enumerate(rows, 2)]
        result["missing_keys"] = [i for i, key in identifiers if any(k.strip() in missing for k in key)]
        result["duplicate_keys"] = duplicates(
            (i, key) for i, key in identifiers if all(k.strip() not in missing for k in key))
    return result


def recalculate(rows, args):
    roles = [args.value, *args.group]
    roles.extend(key for key in (args.weight, args.replicate) if key is not None)
    check_columns(rows[0], roles)
    reports = []
    for key, records in groups(rows, args.group).items():
        report = {"group": dict(zip(args.group, key)), "count": len(records),
                  "rows": [i for i, _ in records]}
        reports.append(report)
        if "unit" in rows[0]:
            units = {required(row["unit"]) for _, row in records}
            if len(units) != 1:
                raise ValueError("mixed units within group")
            report["unit"] = units.pop()
        readings, weights, missing = defaultdict(list), [], []
        for i, row in records:
            try:
                unit = required(row[args.replicate]) if args.replicate else i
                value = number(row[args.value])
                if args.weight:
                    weights.append(number(row[args.weight]))
                readings[unit].append(value)
            except ValueError:
                missing.append(i)
        if missing:
            report["incomplete_rows"] = missing
            continue
        values = [sum(v) / len(v) for v in readings.values()]
        n = len(values)
        mean = sum(values) / n
        report.update(mean=decimal(mean), sum=decimal(sum(values)), sample_sd=None)
        if n > 1:
            variance = sum((x - mean)**2 for x in values) / (n - 1)
            report["sample_sd"] = decimal(variance, sqrt=True)
        if args.replicate:
            report.update(n_units=n, readings_per_unit={k: len(v) for k, v in readings.items()},
                          unit_means={k: decimal(v) for k, v in zip(readings, values)})
        if weights:
            if min(weights) < 0 or not sum(weights):
                raise ValueError("weights must be nonnegative with positive sum")
            report.update(weighted_mean=decimal(sum(x*w for x, w in zip(values, weights)) / sum(weights)),
                          weight_sum=decimal(sum(weights)))
    return {"results": reports}


UNITS = {
    "mg": ("mass", "0.000001"), "g": ("mass", "0.001"), "kg": ("mass", "1"),
    "t": ("mass", "1000"), "lb": ("mass", "0.45359237"),
    "mL": ("volume", "0.000001"), "L": ("volume", "0.001"), "m3": ("volume", "1"),
    "J": ("energy", "1"), "kJ": ("energy", "1000"), "MJ": ("energy", "1e6"),
    "GJ": ("energy", "1e9"), "Wh": ("energy", "3600"), "kWh": ("energy", "36e5"),
    "MWh": ("energy", "36e8"),
}


def atom(symbol):
    for suffix in ("CO2e", "CO2"):
        if symbol.endswith(suffix):
            base = symbol.removesuffix(suffix)
            if base in UNITS and UNITS[base][0] == "mass":
                return suffix, Fraction(UNITS[base][1])
    if symbol not in UNITS:
        raise ValueError("unknown unit")
    dimension, factor = UNITS[symbol]
    return dimension, Fraction(factor)


def scale(symbol):
    numerator, _, denominator = symbol.partition("/")
    dim, factor = atom(numerator)
    if denominator:
        denom, divisor = atom(denominator)
        return (dim, denom), factor / divisor
    if "/" in symbol:
        raise ValueError("missing denominator")
    return (dim,), factor


def units(row):
    source, a = scale(row["unit"])
    target, b = scale(row["target"])
    if source != target:
        raise ValueError("incompatible quantities")
    return {"converted": decimal(number(row["value"]) * a / b), "factor": decimal(a / b)}


def balance(rows, tolerance):
    tol = number(tolerance)
    if tol < 0:
        raise ValueError("negative tolerance")
    results = []
    for (key,), items in groups(rows, ["group"]).items():
        units_seen = {required(r["unit"]) for _, r in items}
        if len(units_seen) != 1 or {r["kind"] for _, r in items} != {"in", "out", "stock_change"}:
            raise ValueError("each group needs one unit and explicit in, out, stock_change")
        sums = defaultdict(Fraction)
        for _, row in items:
            value = number(row["value"])
            if value < 0 and row["kind"] != "stock_change":
                raise ValueError("use nonnegative directional flows")
            sums[row["kind"]] += value
        residual = sums["in"] - sums["out"] - sums["stock_change"]
        results.append({"group": key, "unit": units_seen.pop(), "ids": [r["id"] for _, r in items],
                        "totals": {k: decimal(v) for k, v in sums.items()}, "residual": decimal(residual),
                        "within_tolerance": abs(residual) <= tol})
    return {"results": results, "tolerance": tolerance}


def mapping(rows):
    declared = {"source": set(), "target": set()}
    links, totals, used = [], defaultdict(Fraction), set()
    for i, row in enumerate(rows, 2):
        kind, s, t, w = (row[k] for k in ("kind", "source", "target", "share"))
        if kind == "link":
            share = number(w)
            if not 0 < share <= 1:
                raise ValueError("share outside (0,1]")
            links.append((i, (required(s), required(t))))
            totals[s] += share
            used.add(t)
        elif kind in declared:
            label = required(row[kind])
            if w or (t if kind == "source" else s) or label in declared[kind]:
                raise ValueError("duplicate or malformed inventory entry")
            declared[kind].add(label)
        else:
            raise ValueError("expected source, target or link")
    if not all(declared.values()) or totals.keys() - declared["source"] or used - declared["target"]:
        raise ValueError("missing inventory or undeclared mapping key")
    return {"unmapped": sorted(declared["source"] - totals.keys()),
            "unused_targets": sorted(declared["target"] - used), "duplicate_links": duplicates(links),
            "unbalanced": {k: decimal(v) for k, v in totals.items() if v != 1}}


def sensitivity(row):
    lo, hi, a, m, b, n = (number(row[k]) for k in ("low", "high", "a0", "a1", "b0", "b1"))
    if lo >= hi:
        raise ValueError("need low < high")
    def outcome(x):
        return {"A": decimal(a + m*x), "B": decimal(b + n*x), "A-B": decimal((a-b) + (m-n)*x)}
    crossing = None if m == n else (b-a)/(m-n)
    if crossing is None:
        result = "always_tied" if a == b else "stable"
    elif lo < crossing < hi:
        result = "reversal"
    elif crossing in (lo, hi):
        result = "endpoint_tie"
    else:
        result = "stable"
    return {"low": outcome(lo), "high": outcome(hi), "result": result,
            "crossing": None if crossing is None else decimal(crossing)}


def qc(row):
    required(row["unit"])
    lo, hi, x = (number(row[k]) for k in ("lower", "upper", "x"))
    if lo > hi:
        raise ValueError("inverted acceptance interval")
    kind = row["kind"]
    if kind == "blank" and not (row["y"] or row["reference"]):
        value = x
    elif kind == "recovery":
        spike = number(row["reference"])
        if spike <= 0:
            raise ValueError("spike increment must be positive")
        value = 100 * (x - number(row["y"])) / spike
    elif kind == "rpd" and not row["reference"]:
        y = number(row["y"])
        if min(x, y) < 0 or x+y == 0:
            return {"result": "undefined"}
        value = 200 * abs(x-y) / (x+y)
    else:
        raise ValueError("expected blank, recovery or rpd with the specified fields")
    return {"observed": decimal(value), "result": "within" if lo <= value <= hi else "outside",
            "observed_unit": row["unit"] if kind == "blank" else "%"}
