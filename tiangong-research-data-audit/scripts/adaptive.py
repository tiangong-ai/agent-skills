#!/usr/bin/env python3
"""Local C → targeted D → independent E handoffs. No implicit model or network calls."""

import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict, deque
from copy import deepcopy
from decimal import Decimal, InvalidOperation
from pathlib import Path

from native_review import dump, output, sha

# Common oxide-to-element molar mass ratios (oxide mass / element mass) for stoichiometric pre-checks.
# Each entry separates oxide formula/name from bare element token so complementary species are required.
OXIDE_FACTORS = (
    ("Al2O3/Al", 1.8895, r"(?<![A-Za-z0-9])(?:al2o3|al₂o₃|alumina)(?![A-Za-z0-9])", r"(?<![A-Za-z0-9])(?:al|aluminum|aluminium)(?![A-Za-z0-9])"),
    ("SiO2/Si", 2.1393, r"(?<![A-Za-z0-9])(?:sio2|sio₂|silica)(?![A-Za-z0-9])", r"(?<![A-Za-z0-9])(?:si|silicon)(?![A-Za-z0-9])"),
    ("Fe2O3/Fe", 1.4297, r"(?<![A-Za-z0-9])(?:fe2o3|fe₂o₃|hematite)(?![A-Za-z0-9])", r"(?<![A-Za-z0-9])(?:fe|iron)(?![A-Za-z0-9])"),
    ("Fe3O4/Fe", 1.3819, r"(?<![A-Za-z0-9])(?:fe3o4|fe₃o₄|magnetite)(?![A-Za-z0-9])", r"(?<![A-Za-z0-9])(?:fe|iron)(?![A-Za-z0-9])"),
    ("CaO/Ca", 1.3992, r"(?<![A-Za-z0-9])(?:cao|lime)(?![A-Za-z0-9])", r"(?<![A-Za-z0-9])(?:ca|calcium)(?![A-Za-z0-9])"),
    ("MgO/Mg", 1.6583, r"(?<![A-Za-z0-9])(?:mgo|magnesia)(?![A-Za-z0-9])", r"(?<![A-Za-z0-9])(?:mg|magnesium)(?![A-Za-z0-9])"),
    ("K2O/K", 1.2046, r"(?<![A-Za-z0-9])(?:k2o|k₂o|potash)(?![A-Za-z0-9])", r"(?<![A-Za-z0-9])(?:k|potassium)(?![A-Za-z0-9])"),
    ("Na2O/Na", 1.3480, r"(?<![A-Za-z0-9])(?:na2o|na₂o)(?![A-Za-z0-9])", r"(?<![A-Za-z0-9])(?:na|sodium)(?![A-Za-z0-9])"),
    ("TiO2/Ti", 1.6681, r"(?<![A-Za-z0-9])(?:tio2|tio₂|titania)(?![A-Za-z0-9])", r"(?<![A-Za-z0-9])(?:ti|titanium)(?![A-Za-z0-9])"),
    ("WO3/W", 1.2611, r"(?<![A-Za-z0-9])(?:wo3|wo₃)(?![A-Za-z0-9])", r"(?<![A-Za-z0-9])(?:w|tungsten)(?![A-Za-z0-9])"),
    ("P2O5/P", 2.2914, r"(?<![A-Za-z0-9])(?:p2o5|p₂o₅)(?![A-Za-z0-9])", r"(?<![A-Za-z0-9])(?:p|phosphorus)(?![A-Za-z0-9])"),
    ("SO3/S", 2.4972, r"(?<![A-Za-z0-9])(?:so3|so₃)(?![A-Za-z0-9])", r"(?<![A-Za-z0-9])(?:s|sulfur|sulphur)(?![A-Za-z0-9])"),
    ("CO2/C", 3.6641, r"(?<![A-Za-z0-9])(?:co2|co₂)(?![A-Za-z0-9])", r"(?<![A-Za-z0-9])(?:c|carbon)(?![A-Za-z0-9])"),
    ("CuO/Cu", 1.2518, r"(?<![A-Za-z0-9])cuo(?![A-Za-z0-9])", r"(?<![A-Za-z0-9])(?:cu|copper)(?![A-Za-z0-9])"),
    ("ZnO/Zn", 1.2447, r"(?<![A-Za-z0-9])zno(?![A-Za-z0-9])", r"(?<![A-Za-z0-9])(?:zn|zinc)(?![A-Za-z0-9])"),
    ("MnO/Mn", 1.2912, r"(?<![A-Za-z0-9])mno(?![A-Za-z0-9])", r"(?<![A-Za-z0-9])(?:mn|manganese)(?![A-Za-z0-9])"),
    ("Cr2O3/Cr", 1.4616, r"(?<![A-Za-z0-9])(?:cr2o3|cr₂o₃)(?![A-Za-z0-9])", r"(?<![A-Za-z0-9])(?:cr|chromium)(?![A-Za-z0-9])"),
)
UNIT_STRIP_RX = re.compile(
    r"(?:\(\s*(?:mg|ug|µg|ng|kg|g|ml|l|ppm|ppb|mmol|mol)(?:\s*/[^)]*)?\s*\)|"
    r"(?<![A-Za-z0-9])(?:mg|ug|µg|ng|kg|g)/(?:l|ml|kg|g|m3|m2|cm2)(?![A-Za-z0-9]))",
    re.I,
)
NON_MASS_FRAC_RX = re.compile(r"(?<![A-Za-z0-9])(?:at|atom(?:ic)?|mol(?:ar|e)?|vol(?:ume)?)\.?\s*%", re.I)
MASS_FRAC_RX = re.compile(
    r"(?:(?<![A-Za-z0-9])(?:wt|weight|mass)\.?\s*%|(?<![A-Za-z0-9])(?:xrf|eds|edx|oxide)(?![A-Za-z0-9])|质量分数|重量分数|氧化物)",
    re.I,
)
REPORT_JARGON = (
    ("stage_label", re.compile(r"(?<![A-Za-z0-9_])Stage\s*[CDE](?![A-Za-z0-9_])|(?<![A-Za-z0-9_])[CDE]\s*阶段|(?<![A-Za-z0-9_])D/E\s*阶段", re.I)),
    (
        "blind_workflow",
        re.compile(r"盲态(?:初读|诱饵|对照|视图|包)?|预设阴性对照|阴性对照校准|对照诱饵|诱饵条目|诱饵(?!蛋白|受体|分子|载体)"),
    ),
    (
        "internal_tool",
        re.compile(
            r"(?<![A-Za-z0-9_])(?:forensics|adaptive|native_review|stage_corpus|static_code_audit|text_overlap)\.py(?![A-Za-z0-9_])"
        ),
    ),
    (
        "internal_artifact",
        re.compile(
            r"(?<![A-Za-z0-9_])(?:master_ledger|ledger\.json|fact_lock\.json|handoff\.json|source-key\.json|brief\.jsonl|focus\.json|queue\.json|adjudication\.json)(?![A-Za-z0-9_])"
        ),
    ),
    (
        "internal_schema_or_tag",
        re.compile(r"(?<![A-Za-z0-9_])Schema\s*\d+(?:\.\d+)?(?![A-Za-z0-9_])|(?<![A-Za-z0-9_])P[012]-\d+(?![A-Za-z0-9_])"),
    ),
    ("blind_file_id", re.compile(r"(?<![A-Za-z0-9_])F\d{4}(?![A-Za-z0-9_])")),
    ("reviewer_process", re.compile(r"(?<![A-Za-z0-9_])(?:Codex|Claude|Gemini)\s*(?:校准|终审|反证|初审|复核)", re.I)),
)
EXACT_BOUND_PHRASE = re.compile(
    r"精确(?:舍入)?区间|严格(?:最坏)?(?:上界|下界|边界|界)|exact\s+(?:rounding\s+)?(?:bound|interval)", re.I
)
NEGATION_PREFIX = re.compile(r"(?:非|不是|并非|不可称为|不得称为|不是严格|not\s+(?:an?\s+)?)\s*$", re.I)
SIGNED_NUM_RX = re.compile(
    r"(?<![A-Za-z0-9_.,])([+\-\u2212]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?)(?![A-Za-z0-9_]|\.\d)"
)
CONTINUATION_START_RX = re.compile(
    r"^(?:it|its|this|these|that|those|the|however|specifically|note|for\s+this|in\s+this|该|其|此|其中|并且|且|但|注|同时)\b",
    re.I,
)
PRINTED_ROLE_RX = re.compile(
    r"(?:(?<![A-Za-z0-9_])(?:printed|reported|published|original\s+(?:value|number|printed))(?![A-Za-z0-9_])|原文(?:印刷)?|原刊(?:印刷)?|印刷值?)",
    re.I,
)
RECOMPUTED_ROLE_RX = re.compile(
    r"(?:(?<![A-Za-z0-9_])(?:recomputed|recalculated|corrected|derived)(?![A-Za-z0-9_])|复算(?:值|结果)?|重算(?:值|结果)?|修正值?|推算值?)",
    re.I,
)
RAW_ROLE_RX = re.compile(
    r"(?:(?<![A-Za-z0-9_])(?:raw|unfiltered|before\s+filter(?:ing)?|initial)(?![A-Za-z0-9_])|原始(?:全量|样本量?|共)?|过滤前|筛选前|清洗前)",
    re.I,
)
FILTERED_ROLE_RX = re.compile(
    r"(?:(?<![A-Za-z0-9_])(?:filtered|post[- ]?filter(?:ing)?|after\s+filter(?:ing)?|retained)(?![A-Za-z0-9_])|过滤后|筛选后|清洗后|实算(?:量|样本)?)",
    re.I,
)


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _mechanism(record):
    if not isinstance(record, dict):
        return ""
    raw = record.get("mechanism") if "mechanism" in record else record.get("mechanism_tag")
    return raw.strip() if isinstance(raw, str) else ""


def validate(r, keys, bound_files=None):
    if not isinstance(r, dict) or not all(isinstance(r.get(k), str) and r[k].strip() for k in keys):
        raise ValueError("missing review fields")
    if r["status"] not in ("retain", "exclude", "unresolved"):
        raise ValueError("invalid status")
    for mk in ("mechanism", "mechanism_tag"):
        if mk in r and (not isinstance(r[mk], str) or not r[mk].strip()):
            raise ValueError(f"{mk} must be a nonempty string")
    if "facts" in r:
        facts = r["facts"]
        if not isinstance(facts, dict):
            raise ValueError("facts must be a JSON object")
        allowed_facts = {
            "file_id",
            "page",
            "locator",
            "printed",
            "recomputed",
            "sample_scope",
            "interval_kind",
            "assumptions",
            "mechanism_labels",
        }
        if set(facts) - allowed_facts:
            raise ValueError("unknown keys in facts")
        if "file_id" in facts:
            if not isinstance(facts["file_id"], str) or not facts["file_id"].strip():
                raise ValueError("facts.file_id must be a nonempty string")
            if bound_files is not None and facts["file_id"] not in bound_files:
                raise ValueError("facts.file_id is not in claim's bound files")
        if "interval_kind" in facts and facts["interval_kind"] not in (
            "exact_bound",
            "monte_carlo_sample",
            "point_estimate",
        ):
            raise ValueError("invalid facts.interval_kind")
        if "sample_scope" in facts and not isinstance(facts["sample_scope"], dict):
            raise ValueError("facts.sample_scope must be an object")
        for fkey in ("printed", "recomputed"):
            if fkey in facts:
                fval = facts[fkey]
                if isinstance(fval, dict):
                    for vk, vv in fval.items():
                        if not isinstance(vk, str) or isinstance(vv, bool) or not isinstance(vv, (int, float, str)):
                            raise ValueError(f"facts.{fkey} values must be numbers or strings")
                elif isinstance(fval, bool) or not isinstance(fval, (int, float, str)):
                    raise ValueError(f"facts.{fkey} must be a number, string, or flat mapping")


def route(first, files, binding):
    if not isinstance(first, list):
        raise ValueError("expected a review array")
    pending = []
    ledger = []
    seen = set()
    for r in first:
        if not isinstance(r, dict):
            raise ValueError("missing review fields")
        claim_files = r.get("files")
        if not isinstance(claim_files, list) or not claim_files or not set(claim_files) <= files:
            raise ValueError("unbound source id")
        validate(r, ["id", "paper", "location", "observation", "status", "risk"], set(claim_files))
        if r["id"] in seen:
            raise ValueError("duplicate id")
        seen.add(r["id"])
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
    if state.get("schema", 1) >= 2:
        addition["schema"] = state["schema"]
    if "bindings" in state:
        addition["bindings"] = deepcopy(state["bindings"])
    return addition


def advance(state, stage, rows):
    if stage != state["next"] or stage not in ("D", "E") or not isinstance(rows, list):
        raise ValueError("unexpected review stage")
    revised = deepcopy(state)
    by_id = {item["id"]: item for item in revised["ledger"]}
    ids = {}
    for r in rows:
        claim_files = set(by_id[r["id"]]["history"][0]["files"]) if isinstance(r, dict) and r.get("id") in by_id else None
        validate(r, ["id", "test", "evidence", "status"], claim_files)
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
        prev = item["history"][-1]
        d_step = next((h for h in reversed(item["history"]) if h.get("stage") == "D"), None)
        ref_step = d_step if stage == "E" and d_step is not None else prev
        prev_mech, new_mech = _mechanism(ref_step), _mechanism(new)
        mech_conflict = (
            ref_step["status"] == "retain"
            and new["status"] == "retain"
            and bool(prev_mech)
            and bool(new_mech)
            and prev_mech.casefold() != new_mech.casefold()
        )
        conflict = item["status"] != new["status"] and "unresolved" not in (
            item["status"],
            new["status"],
        )
        if stage == "D":
            if (
                conflict
                or mech_conflict
                or initial["risk"] in ("material", "conflict", "cross")
                or new.get("critical") is True
            ):
                pending.append(item["id"])
            item["status"] = "disputed" if conflict else new["status"]
        else:
            if mech_conflict:
                item["competing_mechanisms"] = [prev_mech, new_mech]
                item["mechanism_conflict"] = True
                if item["status"] != new["status"]:
                    item["prior_stage_conflict"] = True
                item["status"] = "retain_disputed_mechanism"
            elif item["status"] != new["status"]:
                item["status"] = "disputed"
        item["history"].append(dict(new, stage=stage))
    revised.update(parent=fingerprint(state), pending=pending, next="E" if pending else "review")
    return revised


def _remap_fid(fid, ns_remap, need_namespace):
    if not need_namespace:
        return fid
    if ":" in fid:
        old_ns, raw_fid = fid.split(":", 1)
        new_ns = ns_remap.get(old_ns, old_ns)
        return f"{new_ns}:{raw_fid}"
    return f"{ns_remap[None]}:{fid}"


def _remap_item(item, ns_remap, need_namespace):
    out = deepcopy(item)
    if not need_namespace:
        return out
    for step in out["history"]:
        if isinstance(step.get("files"), list):
            step["files"] = [_remap_fid(fid, ns_remap, True) for fid in step["files"]]
        facts = step.get("facts")
        if isinstance(facts, dict) and isinstance(facts.get("file_id"), str):
            facts["file_id"] = _remap_fid(facts["file_id"], ns_remap, True)
    return out


def merge(states, digests):
    """Merge multi-domain ledgers without truncating history, losing nested bindings, or colliding namespaces."""
    if len(states) < 2:
        raise ValueError("merge requires at least two ledgers")
    stages = {s["next"] for s in states}
    active = stages - {"review"}
    if len(active) > 1:
        raise ValueError("cannot merge active D and E stages; align stage before merging")

    # Flatten leaf bindings so nested merges merge(merge(A, B), C) preserve full provenance.
    state_leaves = []
    for state, digest in zip(states, digests):
        existing = state.get("bindings")
        if isinstance(existing, list) and existing:
            leaves = [
                dict(
                    binding=b.get("binding"),
                    ledger_sha256=b.get("ledger_sha256", digest),
                    old_ns=b.get("namespace"),
                )
                for b in existing
            ]
        else:
            leaves = [dict(binding=state.get("binding"), ledger_sha256=digest, old_ns=None)]
        state_leaves.append(leaves)

    all_distinct_bindings = {leaf["binding"] for leaves in state_leaves for leaf in leaves}
    need_namespace = len(all_distinct_bindings) > 1

    binding_to_ns = {}
    used_ns = set()
    if need_namespace:
        for leaves in state_leaves:
            for leaf in leaves:
                bval = leaf["binding"]
                if bval in binding_to_ns:
                    continue
                base = re.sub(r"[^A-Za-z0-9_-]+", "_", str(bval or "branch"))[:8] or "branch"
                cand = base
                n = 2
                while cand in used_ns:
                    cand = f"{base}_{n}"
                    n += 1
                binding_to_ns[bval] = cand
                used_ns.add(cand)

    merged_ledger = []
    merged_pending = []
    merged_files = set()
    seen_ids = set()
    bindings = []
    for state, leaves in zip(states, state_leaves):
        ns_remap = {}
        for leaf in leaves:
            new_ns = binding_to_ns.get(leaf["binding"]) if need_namespace else None
            if leaf["old_ns"] is not None:
                ns_remap[leaf["old_ns"]] = new_ns
            else:
                ns_remap[None] = new_ns
            b_rec = dict(binding=leaf["binding"], ledger_sha256=leaf["ledger_sha256"])
            if need_namespace:
                b_rec["namespace"] = new_ns
            bindings.append(b_rec)
        for fid in state.get("files", []):
            merged_files.add(_remap_fid(fid, ns_remap, need_namespace))
        for item in state["ledger"]:
            if item["id"] in seen_ids:
                raise ValueError(f"duplicate id across merged ledgers: {item['id']}")
            seen_ids.add(item["id"])
            merged_ledger.append(_remap_item(item, ns_remap, need_namespace))
        for pid in state.get("pending", []):
            if pid not in merged_pending:
                merged_pending.append(pid)
    nxt = next(iter(active)) if active else "review"
    return dict(
        schema=2,
        binding=fingerprint(bindings),
        bindings=bindings,
        files=sorted(merged_files),
        ledger=merged_ledger,
        pending=merged_pending,
        next=nxt,
    )


def fact_lock(state):
    """Extract untruncated stage-preserved numerical/mapping locks for pre-publication checks."""
    rows = []
    for item in state["ledger"]:
        if item["status"] not in ("retain", "disputed", "retain_disputed_mechanism"):
            continue
        initial = item["history"][0]
        stage_facts = []
        mechanisms = []
        merged_scope = {}
        disagreement = False
        seen_vals = {}
        for step in item["history"]:
            m = _mechanism(step)
            if m and m not in mechanisms:
                mechanisms.append(m)
            f = step.get("facts")
            if isinstance(f, dict) and f:
                stage_facts.append(
                    dict(
                        stage=step.get("stage", "?"),
                        status=step.get("status", "?"),
                        mechanism=m,
                        facts=deepcopy(f),
                    )
                )
                for key in ("printed", "recomputed", "interval_kind"):
                    if key in f:
                        if key in seen_vals and seen_vals[key] != f[key]:
                            disagreement = True
                        seen_vals[key] = f[key]
                if isinstance(f.get("sample_scope"), dict):
                    for sk, sv in f["sample_scope"].items():
                        if sk in merged_scope and merged_scope[sk] != sv:
                            disagreement = True
                        else:
                            merged_scope[sk] = sv
        rows.append(
            dict(
                id=item["id"],
                status=item["status"],
                paper=initial["paper"],
                files=initial["files"],
                location=initial["location"],
                mechanisms=mechanisms,
                competing_mechanisms=item.get("competing_mechanisms", []),
                numerical_disagreement=disagreement,
                sample_scope=merged_scope,
                stage_facts=stage_facts,
            )
        )
    return rows


def _is_negated(text, start_pos):
    window = text[max(0, start_pos - 16) : start_pos]
    return bool(NEGATION_PREFIX.search(window))


def _token_rx(token):
    s = str(token).strip()
    if not s:
        return None
    left = r"(?<![A-Za-z0-9_])" if re.match(r"^[A-Za-z0-9_]", s) else ""
    right = r"(?![A-Za-z0-9_])" if re.search(r"[A-Za-z0-9_]$", s) else ""
    return re.compile(left + re.escape(s) + right, re.I)


def _token_in_text(token, text):
    rx = _token_rx(token)
    return bool(rx and rx.search(text))


def _signed_decimals(text):
    vals = set()
    for m in SIGNED_NUM_RX.finditer(text):
        raw = m.group(1).replace(",", "").replace("\u2212", "-")
        try:
            vals.add(Decimal(raw))
        except InvalidOperation:
            pass
    return vals


def _num_in_text(val, text, parsed_decimals=None):
    if isinstance(val, bool) or not isinstance(val, (int, float, str)):
        return True
    s = str(val).strip()
    if not s:
        return True
    try:
        target = Decimal(s.replace(",", "").replace("\u2212", "-"))
    except InvalidOperation:
        return _token_in_text(s, text)
    nums = parsed_decimals if parsed_decimals is not None else _signed_decimals(text)
    return target in nums


def _extract_fact_values(raw_val):
    """Collect normalized numeric/string values from scalar or flat-dict fact entries."""
    out = []
    if isinstance(raw_val, dict):
        for v in raw_val.values():
            if not isinstance(v, bool) and isinstance(v, (int, float, str)) and str(v).strip():
                out.append(v)
    elif not isinstance(raw_val, bool) and isinstance(raw_val, (int, float, str)) and str(raw_val).strip():
        out.append(raw_val)
    return out


def _role_anchored_decimals(text, role_rx):
    """Extract signed decimals appearing immediately after a semantic role anchor in the same clause."""
    anchored = set()
    for m in role_rx.finditer(text):
        tail = text[m.end() : m.end() + 48]
        # Stop at clause boundary (preserving decimal points inside numbers like 3.5).
        clause = re.split(r"[,，;；。!！?？\n()（）|]|\.(?=\s|$)", tail, maxsplit=1)[0]
        # Only inspect before any different role cue inside the same short clause.
        for other_rx in (PRINTED_ROLE_RX, RECOMPUTED_ROLE_RX, RAW_ROLE_RX, FILTERED_ROLE_RX):
            if other_rx is role_rx:
                continue
            om = other_rx.search(clause)
            if om:
                clause = clause[: om.start()]
        for nm in SIGNED_NUM_RX.finditer(clause):
            raw = nm.group(1).replace(",", "").replace("\u2212", "-")
            try:
                anchored.add(Decimal(raw))
            except InvalidOperation:
                pass
    return anchored


def _to_decimal(val):
    if isinstance(val, bool) or not isinstance(val, (int, float, str)):
        return None
    s = str(val).strip().replace(",", "").replace("\u2212", "-")
    if not s:
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def _split_report_units(text):
    """Split a Markdown/text report into (ancestor_headings, unit_text) blocks preserving heading hierarchy."""
    sections = []
    heading_stack = []  # list[(level, heading_line)]
    cur_lines = []

    def flush():
        full_heading = "\n".join(h for _, h in heading_stack)
        if full_heading or cur_lines:
            sections.append((full_heading, list(cur_lines)))
        cur_lines.clear()

    for line in text.splitlines():
        hm = re.match(r"^\s*(#{1,6})\s+(.+?)\s*$", line)
        if hm:
            flush()
            lvl = len(hm.group(1))
            while heading_stack and heading_stack[-1][0] >= lvl:
                heading_stack.pop()
            heading_stack.append((lvl, line.strip()))
        else:
            cur_lines.append(line)
    flush()

    units = []
    for heading, body_lines in sections:
        para = []
        for ln in body_lines:
            if not ln.strip():
                if para:
                    units.append((heading, para))
                    para = []
            else:
                para.append(ln)
        if para:
            units.append((heading, para))
        elif heading:
            units.append((heading, []))

    # Split multi-line paragraphs that pack independent item lines (table rows, bullets,
    # or consecutive complete sentences like "Alpha ... .\nBeta ... .").
    refined = []
    for heading, lines in units:
        if len(lines) <= 1:
            refined.append((heading, "\n".join(lines)))
            continue
        group = [lines[0]]
        for ln in lines[1:]:
            prev = group[-1].strip()
            cur = ln.strip()
            is_item_boundary = (
                cur.startswith(("|", "- ", "* ", "+ "))
                or bool(re.match(r"^\d+[.)]\s+", cur))
                or (
                    bool(re.search(r"[.。!！?？;；]$", prev))
                    and not CONTINUATION_START_RX.match(cur)
                )
            )
            if is_item_boundary:
                refined.append((heading, "\n".join(group)))
                group = [ln]
            else:
                group.append(ln)
        refined.append((heading, "\n".join(group)))
    return refined


def _narrow_sentences(body, keep_rx, exclude_rxs):
    """Split a paragraph or table row into independent sentences/cells matching keep_rx without exclude_rxs."""
    if body.strip().startswith("|") and "|" in body.strip()[1:]:
        parts = [c.strip() for c in body.strip().strip("|").split("|") if c.strip()]
    else:
        parts = re.split(r"(?<=[.。!！?？;；])\s+|(?<=[。！？；])", body)
    return [
        s.strip()
        for s in parts
        if s.strip() and keep_rx.search(s) and not any(rx and rx.search(s) for rx in exclude_rxs)
    ]


def _claim_scoped_text(row, rows, units):
    """Return (mentioned_bool, scoped_text) associating report segments strictly to one claim."""
    paper = row["paper"]
    loc = row["location"]
    p_rx = _token_rx(paper)
    l_rx = _token_rx(loc)
    other_paper_rxs = [
        _token_rx(r["paper"])
        for r in rows
        if r["paper"] and r["paper"].casefold() != paper.casefold()
    ]
    same_paper_other_loc_rxs = [
        _token_rx(r["location"])
        for r in rows
        if r["id"] != row["id"]
        and r["paper"].casefold() == paper.casefold()
        and r["location"]
        and r["location"].casefold() != loc.casefold()
    ]

    paper_named_anywhere = bool(
        p_rx and any(p_rx.search(h) or p_rx.search(b) for h, b in units)
    )
    chunks = []
    for heading, body in units:
        h_has_self = bool(p_rx and p_rx.search(heading))
        h_has_other = any(rx and rx.search(heading) for rx in other_paper_rxs)
        b_has_self = bool(p_rx and p_rx.search(body))
        b_has_other = any(rx and rx.search(body) for rx in other_paper_rxs)
        h_has_loc = bool(l_rx and l_rx.search(heading))
        b_has_loc = bool(l_rx and l_rx.search(body))
        h_has_other_loc = any(rx and rx.search(heading) for rx in same_paper_other_loc_rxs)
        b_has_other_loc = any(rx and rx.search(body) for rx in same_paper_other_loc_rxs)

        if b_has_self and b_has_other:
            picked = _narrow_sentences(body, p_rx, other_paper_rxs)
            if picked and b_has_other_loc and l_rx:
                picked = [
                    s
                    for s in picked
                    if l_rx.search(s) and not any(rx and rx.search(s) for rx in same_paper_other_loc_rxs)
                ]
            if picked:
                chunks.append(" ".join(picked))
            continue

        # Multi-location paragraph under the same paper: split by sentence/cell so Table A and Table B never share values!
        if (b_has_self or (h_has_self and not h_has_other)) and not b_has_other and b_has_loc and b_has_other_loc and l_rx:
            picked = _narrow_sentences(body, l_rx, same_paper_other_loc_rxs)
            if picked:
                chunks.append(" ".join(picked))
            continue

        belongs = False
        if b_has_self and not b_has_other:
            belongs = not ((b_has_other_loc and not b_has_loc) or (h_has_other_loc and not h_has_loc and not b_has_loc))
        elif h_has_self and not h_has_other and not b_has_other:
            if h_has_other_loc and not h_has_loc:
                belongs = False
            elif b_has_other_loc and not b_has_loc:
                belongs = False
            elif same_paper_other_loc_rxs and not (h_has_loc or b_has_loc):
                # Multiple claims under same paper: only absorb body lines without any location if heading is not another loc.
                belongs = True
            else:
                belongs = True
        elif not paper_named_anywhere and not h_has_other and not b_has_other and (b_has_loc or h_has_loc):
            if b_has_loc and b_has_other_loc and l_rx:
                picked = _narrow_sentences(body, l_rx, same_paper_other_loc_rxs)
                if picked:
                    chunks.append(" ".join(picked))
                continue
            if not any(r["paper"] != paper for r in rows if r["location"].casefold() == loc.casefold()):
                belongs = True
        if belongs:
            # Prefer body text so unrelated heading numbers cannot satisfy body locks, keeping heading only when body is empty.
            part = body.strip() if body.strip() else heading.strip()
            if part:
                chunks.append(part)
    if chunks:
        return True, "\n".join(chunks)
    return False, ""


def lint_report(text, state=None):
    """Gate a UTF-8 human-facing report on internal jargon, mechanism omissions, and locked facts."""
    hits = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for rule, rx in REPORT_JARGON:
            for m in rx.finditer(line):
                hits.append(dict(line=lineno, rule=rule, match=m.group(0), snippet=line.strip()[:160]))
    blocking_ledger = []
    advisory_ledger = []
    if state is not None:
        rows = fact_lock(state)
        units = _split_report_units(text)
        for row in rows:
            cid = row["id"]
            mentioned, scoped = _claim_scoped_text(row, rows, units)
            scoped_decimals = _signed_decimals(scoped) if mentioned else set()
            # 1. Competing mechanisms must both appear in the claim's scoped text (whole-token match).
            comp = row.get("competing_mechanisms") or []
            if comp:
                labels = {}
                for sf in row["stage_facts"]:
                    ml = sf["facts"].get("mechanism_labels")
                    if isinstance(ml, dict):
                        labels.update(ml)
                check_scope = scoped if mentioned else ""
                missing_mechs = [
                    m
                    for m in comp
                    if not _token_in_text(m, check_scope)
                    and (not labels.get(m) or not _token_in_text(str(labels[m]), check_scope))
                ]
                if missing_mechs:
                    blocking_ledger.append(
                        dict(
                            id=cid,
                            kind="omitted_competing_mechanism",
                            missing=missing_mechs,
                            competing_mechanisms=comp,
                            note="report must present all competing mechanisms side by side for this claim",
                        )
                    )
                else:
                    advisory_ledger.append(
                        dict(
                            id=cid,
                            kind="competing_mechanisms_present",
                            competing_mechanisms=comp,
                        )
                    )
            # 2. Monte Carlo interval must not use un-negated exact-bound wording in this claim's scope.
            is_mc = any(sf["facts"].get("interval_kind") == "monte_carlo_sample" for sf in row["stage_facts"])
            if is_mc and mentioned:
                bad_exact = [
                    m.group(0)
                    for m in EXACT_BOUND_PHRASE.finditer(scoped)
                    if not _is_negated(scoped, m.start())
                ]
                if bad_exact:
                    blocking_ledger.append(
                        dict(
                            id=cid,
                            kind="monte_carlo_mislabeled_exact",
                            matches=bad_exact[:5],
                            note="claim scope uses un-negated exact-bound wording for a monte_carlo_sample claim",
                        )
                    )
            # 3. Sample scope: raw/filtered presence AND semantic role binding (preventing swapped raw/filtered).
            scope = row.get("sample_scope") or {}
            if mentioned and "raw" in scope and "filtered" in scope and scope["raw"] != scope["filtered"]:
                has_raw = _num_in_text(scope["raw"], scoped, scoped_decimals)
                has_filt = _num_in_text(scope["filtered"], scoped, scoped_decimals)
                if has_raw and not has_filt:
                    blocking_ledger.append(
                        dict(
                            id=cid,
                            kind="sample_scope_filtered_omitted",
                            sample_scope=scope,
                            note="claim scope cites raw sample count without the post-filter count",
                        )
                    )
                raw_dec = _to_decimal(scope["raw"])
                filt_dec = _to_decimal(scope["filtered"])
                raw_anchored = _role_anchored_decimals(scoped, RAW_ROLE_RX)
                filt_anchored = _role_anchored_decimals(scoped, FILTERED_ROLE_RX)
                if (raw_anchored and raw_dec is not None and raw_dec not in raw_anchored) or (
                    filt_anchored and filt_dec is not None and filt_dec not in filt_anchored
                ):
                    blocking_ledger.append(
                        dict(
                            id=cid,
                            kind="sample_scope_role_mismatch",
                            sample_scope=scope,
                            note="claim scope assigns wrong or reversed numbers to raw/filtered sample roles",
                        )
                    )
            # 4. Locked printed values (numeric + numeric-string) AND semantic role verification (preventing printed/recomputed swap).
            printed_vals = []
            recomputed_vals = []
            for sf in row["stage_facts"]:
                printed_vals.extend(_extract_fact_values(sf["facts"].get("printed")))
                recomputed_vals.extend(_extract_fact_values(sf["facts"].get("recomputed")))
            if printed_vals and mentioned:
                missing_printed = [
                    v for v in printed_vals if not _num_in_text(v, scoped, scoped_decimals)
                ]
                printed_anchored = _role_anchored_decimals(scoped, PRINTED_ROLE_RX)
                role_mismatched = []
                if printed_anchored:
                    for v in printed_vals:
                        dv = _to_decimal(v)
                        if dv is not None and dv not in printed_anchored:
                            role_mismatched.append(v)
                recomp_anchored = _role_anchored_decimals(scoped, RECOMPUTED_ROLE_RX)
                if recomp_anchored and recomputed_vals and not row["numerical_disagreement"]:
                    for v in recomputed_vals:
                        dv = _to_decimal(v)
                        if dv is not None and dv not in recomp_anchored:
                            role_mismatched.append(v)
                if missing_printed:
                    blocking_ledger.append(
                        dict(
                            id=cid,
                            kind="locked_printed_value_missing",
                            missing_printed=missing_printed,
                            note="claim is cited in report but locked printed value(s) are absent or altered in its section",
                        )
                    )
                elif role_mismatched:
                    blocking_ledger.append(
                        dict(
                            id=cid,
                            kind="printed_recomputed_role_mismatch",
                            mismatched_values=role_mismatched,
                            note="claim scope assigns wrong or swapped numbers to printed/recomputed roles",
                        )
                    )
            if row["numerical_disagreement"]:
                advisory_ledger.append(
                    dict(
                        id=cid,
                        kind="stage_numerical_disagreement",
                        note="stages recorded differing numerical values; verify both are reconciled in report",
                    )
                )
    return dict(
        passed=(not hits) and (not blocking_ledger),
        hits=hits,
        blocking_ledger_issues=blocking_ledger,
        ledger_checks=advisory_ledger,
    )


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
    if state["next"] == "review" or state.get("schema", 1) >= 2:
        dump(dest / "fact_lock.json", fact_lock(state))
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
    if t.get("quantization_step"):
        return f"check ADC/instrument quantization step ({t['quantization_step']:g})"
    a, b = t.get("gain"), t.get("offset")
    if a is None or b is None:
        return ""
    la = " ".join(c["a"].get("labels", [])).lower()
    lb = " ".join(c["b"].get("labels", [])).lower()
    both = f"{la} {lb}"
    if abs(a - 1) < 1e-6 and abs(abs(b) - 273.15) < 1e-5 and "temp" in both:
        return "check C/K"
    if abs(a + 1) < 1e-7 and any(abs(b - u) < 1e-6 for u in [1, 100]):
        return "check complementary fractions"
    if a > 0 and abs(b) < 1e-7 and "sd" in both and "sem" in both:
        n = max(a, 1 / a) ** 2
        if 2 <= round(n) <= 10000 and abs(n - round(n)) < 1e-5:
            return f"check SD/SEM n={round(n)}"
    if a > 0 and abs(b) < 1e-6 and not NON_MASS_FRAC_RX.search(la) and not NON_MASS_FRAC_RX.search(lb):
        # Strip measurement unit phrases (e.g. "(mg)", "mg/L") before matching element symbols.
        clean_a = UNIT_STRIP_RX.sub(" ", la)
        clean_b = UNIT_STRIP_RX.sub(" ", lb)
        mass_context = (
            (MASS_FRAC_RX.search(la) and MASS_FRAC_RX.search(lb))
            or ("%" in la and "%" in lb)
        )
        if mass_context:
            for pair, ratio, ox_pat, el_pat in OXIDE_FACTORS:
                a_ox, b_ox = bool(re.search(ox_pat, clean_a, re.I)), bool(re.search(ox_pat, clean_b, re.I))
                a_el, b_el = bool(re.search(el_pat, clean_a, re.I)), bool(re.search(el_pat, clean_b, re.I))
                # gain maps a -> b (b ≈ gain * a + offset):
                # element(a) -> oxide(b) requires gain ≈ ratio; oxide(a) -> element(b) requires gain ≈ 1/ratio.
                if b_ox and a_el and not a_ox:
                    if abs(a - ratio) / ratio < 4e-3:
                        return f"check oxide/element conversion ({pair})"
                elif a_ox and b_el and not b_ox:
                    inv = 1.0 / ratio
                    if abs(a - inv) / inv < 4e-3:
                        return f"check oxide/element conversion ({pair})"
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


LOCAL_GLOBAL_CAP = 30000
LOCAL_FILE_CAP = 1800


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
    cell_files = []
    for f in files:
        ident = f["id"]
        warns = f.get("warnings", [])
        if not f["usable"] or warns:
            gaps.append(dict(file=ident, kind="coverage", reasons=warns[:4] or ["unreadable"]))
        if f.get("cells"):
            cell_files.append(f)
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

    # Bounded multipass extraction keeps <=30,000 vectors in memory at all times while
    # fairly redistributing unused capacity across files and interleaving for pair-cap fairness.
    GLOBAL_CAP = LOCAL_GLOBAL_CAP
    FILE_CAP = LOCAL_FILE_CAP
    if cell_files:
        per_file = {}
        overflow = []
        total_kept = 0
        base_cap = min(FILE_CAP, max(1, GLOBAL_CAP // len(cell_files)))
        for f in cell_files:
            ident = f["id"]
            if total_kept >= GLOBAL_CAP:
                gaps.append(dict(file=ident, kind="vector-limit", kept=0))
                continue
            lim = min(base_cap, GLOBAL_CAP - total_kept)
            with (packet / f["cells"]).open(encoding="utf8") as stream:
                rows = list(focus.blocks(stream, ident, limit=lim + 1))
            more = len(rows) > lim
            kept = rows[:lim]
            if kept:
                per_file[ident] = deque(kept)
                total_kept += len(kept)
            if more:
                if lim >= FILE_CAP:
                    gaps.append(dict(file=ident, kind="run-limit", cap=FILE_CAP))
                else:
                    overflow.append(f)
        while overflow and total_kept < GLOBAL_CAP:
            remaining = GLOBAL_CAP - total_kept
            extra_each = max(1, remaining // len(overflow))
            next_overflow = []
            for f in overflow:
                ident = f["id"]
                if total_kept >= GLOBAL_CAP:
                    next_overflow.append(f)
                    continue
                cur_n = len(per_file.get(ident, ()))
                add_lim = min(extra_each, FILE_CAP - cur_n, GLOBAL_CAP - total_kept)
                if add_lim <= 0:
                    continue
                target = cur_n + add_lim
                with (packet / f["cells"]).open(encoding="utf8") as stream:
                    rows = list(focus.blocks(stream, ident, limit=target + 1))
                more = len(rows) > target
                extra_rows = rows[cur_n:target]
                if extra_rows:
                    per_file.setdefault(ident, deque()).extend(extra_rows)
                    total_kept += len(extra_rows)
                if more:
                    if target >= FILE_CAP:
                        gaps.append(dict(file=ident, kind="run-limit", cap=FILE_CAP))
                    else:
                        next_overflow.append(f)
            if len(next_overflow) == len(overflow) and total_kept >= GLOBAL_CAP:
                overflow = next_overflow
                break
            overflow = next_overflow
        for f in overflow:
            ident = f["id"]
            gaps.append(dict(file=ident, kind="vector-limit", kept=len(per_file.get(ident, ()))))
        active = deque(per_file.values())
        per_file.clear()
        while active:
            q = active.popleft()
            vectors.append(q.popleft())
            if q:
                active.append(q)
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
    join = commands.add_parser("merge")
    join.add_argument("ledgers", type=Path, nargs="+")
    lint = commands.add_parser("lint-report")
    lint.add_argument("report", type=Path)
    lint.add_argument("--ledger", type=Path)
    for cmd in [screen, start, step, more, join]:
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
        elif args.action == "merge":
            states, digests = [], []
            for p in args.ledgers:
                d = sha(p)
                if d != read(p.parent / "digest.json")["sha256"]:
                    raise ValueError(f"ledger changed: {p}")
                states.append(read(p))
                digests.append(d)
            state = merge(states, digests)
            save(state, output(args.out, args.ledgers))
        elif args.action == "lint-report":
            state = None
            if args.ledger:
                if sha(args.ledger) != read(args.ledger.parent / "digest.json")["sha256"]:
                    raise ValueError("ledger changed")
                state = read(args.ledger)
            res = lint_report(args.report.read_text(encoding="utf8"), state)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            if not res["passed"]:
                raise SystemExit(1)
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
