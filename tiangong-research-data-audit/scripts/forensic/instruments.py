"""Conservative, single-scan readers. Do not infer missing compression metadata."""

import math
import re
from xml.etree import ElementTree as ET

import numpy as np

from .spectrum import series


def xrdml(text):
    if "<!DOCTYPE" in text or "<!ENTITY" in text or "\0" in text:
        raise ValueError("unsupported XML")
    doc = ET.fromstring(text)
    for el in doc.iter():
        el.tag = el.tag.rsplit("}", 1)[-1]
    (scan,) = doc.findall(".//scan")
    (points,) = scan.findall("dataPoints")
    (axis,) = [p for p in points.findall("positions") if p.get("axis") == "2Theta"]
    (counts,) = [p for p in points if p.tag in {"counts", "intensities"}]
    if axis.get("unit") != "deg":
        raise ValueError("expected 2Theta in degrees")
    y = np.array(counts.text.split(), dtype=np.float64)
    if len(axis) != 2 or len(y) < 2:
        raise ValueError("expected one evenly sampled scan")
    x = np.linspace(
        float(axis.findtext("startPosition")), float(axis.findtext("endPosition")), len(y)
    )
    return x, y, "2Theta deg", counts.get("unit", "unspecified")


def jcamp(text):
    meta, points = {}, []
    active = False
    for line in text.splitlines():
        line = line.partition("$$")[0].strip()
        if not line:
            continue
        if line.startswith("##"):
            key, eq, val = line[2:].partition("=")
            key = key.strip().upper().replace(" ", "")
            if (
                not eq
                or key in meta
                or "END" in meta
                or key in ("XYDATA", "PEAKTABLE", "NTUPLES", "BLOCKS", "DATATABLE", "PAGE")
            ):
                raise ValueError("only a single uncompressed XYPOINTS block is supported")
            meta[key] = val.strip()
            active = key == "XYPOINTS"
        elif active:
            points.extend(float(v) for v in re.split(r"[\s,;]+", line))
    if (
        "END" not in meta
        or meta.get("XYPOINTS", "").replace(" ", "").upper() != "(XY..XY)"
        or len(points) != 2 * int(meta["NPOINTS"])
    ):
        raise ValueError("incomplete JCAMP XYPOINTS block")
    xfactor, yfactor = float(meta.get("XFACTOR", 1)), float(meta.get("YFACTOR", 1))
    if not all(math.isfinite(v) and v != 0 for v in (xfactor, yfactor)):
        raise ValueError("invalid scale")
    return (
        np.asarray(points[::2]) * xfactor,
        np.asarray(points[1::2]) * yfactor,
        meta.get("XUNITS", "unspecified"),
        meta.get("YUNITS", "unspecified"),
    )


def read(path, warnings):
    if path.stat().st_size > 16 * 1024**2:
        raise ValueError("instrument text over 16 MiB")
    reader = xrdml if path.suffix.lower() == ".xrdml" else jcamp
    x, y, axis, unit = reader(path.read_text(encoding="utf-8-sig"))
    return list(series(x, y, path.stem, warnings, start=1, axis=axis, unit=unit))
