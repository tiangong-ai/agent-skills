"""Self-contained, passive review cards. Previews are derived, not source evidence."""

import base64
import csv
import json
from collections import defaultdict
from html import escape

import cv2 as cv
import numpy as np

from .spectrum import GRAPH_POINTS, LEVELS

STYLE = """
body{max-width:1080px;margin:auto;padding:30px;background:#f3f5f6;font:16px/1.6 system-ui;color:#172c37}
article,details{background:white;padding:20px;margin:18px 0;border-radius:8px}
h1,h2,h3{line-height:1.35} h3{margin:0 0 10px} b{color:#006b66}
small,pre{overflow-wrap:anywhere;white-space:pre-wrap} .pair{display:grid;grid-template-columns:1fr 1fr;gap:20px}
.pair div{min-width:0;overflow-wrap:anywhere}svg,img{width:100%;max-height:400px;object-fit:contain}
a{color:#075f70}summary{cursor:pointer}code{font-size:90%}
@media(max-width:600px){.pair{display:block}}@media print{article{break-inside:avoid}}
"""


def chart(lines):
    paths = []
    for y, color in zip(lines, ("#007773", "#d44e28")):
        y = (y - y.min()) / max(float(np.ptp(y)), 1e-100)
        idx = np.linspace(0, len(y) - 1, min(len(y), 1600)).astype(int)
        points = " ".join(f"{i * 640 / (len(y) - 1):.2f},{175 - 160 * y[i]:.2f}" for i in idx)
        paths.append(
            f'<polyline points="{points}" fill="none" stroke="{color}" stroke-width="1.5"/>'
        )
    return '<svg viewBox="0 0 640 190">' + "".join(paths) + "</svg>"


def locator(o, f):
    loc = {
        k: o[k]
        for k in (
            "page",
            "object",
            "label",
            "roi",
            "crop",
            "column",
            "row",
            "axis",
            "pixel_box",
        )
        if k in o
    }
    return f["path"] + "  " + json.dumps(loc, ensure_ascii=False)


def safe(value):
    text = str(value)
    return "'" + text if text.lstrip().startswith(("=", "-", "+", "@")) else text


def preview(obj, match, side):
    if match["kind"] == "numeric":
        return (
            "<p>"
            + escape(match["cells_" + side] + " · " + " / ".join(match["labels_" + side]))
            + "</p><code>"
            + escape(str(match["example_" + side]))
            + "</code>"
        )
    if obj["kind"] == "image":
        data = obj["_thumb"]
        h, w = data.shape
        x, y, bw, bh = match["box_" + side]
        a, b = w / obj["width"], h / obj["height"]
        png = base64.b64encode(cv.imencode(".png", data)[1]).decode()
        return (
            f'<svg viewBox="0 0 {w} {h}"><image width="{w}" height="{h}" '
            f'href="data:image/png;base64,{png}"/><rect x="{x * a}" y="{y * b}" '
            f'width="{bw * a}" height="{bh * b}" fill="none" stroke="#ff5030" stroke-width="3"/></svg>'
        )
    if obj["kind"] in LEVELS:
        return chart([obj["_y"]])
    return ""


def segment(obj, match, side):
    bound = match[side + "_range"]
    if "records" in bound:
        i = (bound["records"][0] - obj["first"]) * obj["direction"]
        return obj["_y"][i : i + match["points"]]
    x = obj["_x"]
    i = bound["grid_start"]
    y = np.interp(np.linspace(x[0], x[-1], GRAPH_POINTS), x, obj["_y"])
    if side == "b":
        y = np.interp(np.linspace(0, 511, match["grid_width_b"]), np.arange(512), y)
    return y[i : i + match["grid_points"]]


def write_diagnostics(items, m, folder, n):
    """Only export derived previews, never overwrite an input or invent samples."""
    a, b = items[m["a"]], items[m["b"]]
    if "a_range" in m:
        p, q = segment(a, m, "a"), segment(b, m, "b")

        def axis(obj, side):
            bounds = m[side + "_range"]
            if "grid_start" in bounds:
                return np.linspace(*bounds["x"], m["grid_points"])
            i = (bounds["records"][0] - obj["first"]) * obj["direction"]
            return obj["_x"][i : i + len(p)]

        residual = q - (p * m["gain"] + m["offset"])
        dst = folder / f"{n:04}-aligned.csv"
        np.savetxt(
            dst,
            np.column_stack([axis(a, "a"), p, axis(b, "b"), q, residual]),
            delimiter=",",
            header="x_a,y_a,x_b,y_b,b_minus_fitted_a",
            comments="",
        )
        return f'<p><a href="evidence/{dst.name}">对应点与拟合残差 CSV</a> · 残差均方根 {m["rmse"]:.5g}</p>'
    if "thumbnail_affine" not in m:
        return ""
    M = np.asarray(m["thumbnail_affine"])
    src, dst = a["_thumb"], b["_thumb"]
    transformed = cv.warpAffine(src, M, dst.shape[::-1])
    valid = cv.warpAffine(np.full_like(src, 255), M, dst.shape[::-1])
    diff = cv.absdiff(transformed, dst)
    diff[valid != 255] = 128
    png = cv.imencode(".png", diff)[1]
    (folder / f"{n:04}-difference.png").write_bytes(png.tobytes())
    return (
        "<details><summary>配准后灰度绝对差 · 黑色为无差异，覆盖外填中灰</summary>"
        '<img alt="分析用缩略差分图" src="data:image/png;base64,'
        + base64.b64encode(png).decode()
        + '"></details>'
    )


def label(m):
    kind = {
        "stacked-residual": "同图分色曲线的细节对应",
        "sequence": "数值片段",
        "plotted": "绘制曲线",
        "copy-move": "图内局部对应",
        "overlap": "局部图像对应",
        "identical-pixels": "解码像素相同",
        "reoriented": "整体灰度近似",
        "numeric": "数值关系 · " + m.get("pattern", ""),
        "table-block": "数值块",
    }[m["kind"]]
    where = {
        "cross-paper": "跨作品",
        "within-paper": "作品内",
        "version": "多版本",
        "within-object": "对象内",
    }[m["relation"]]
    status = "先查语境" if m["review"] == "context" else "待复核"
    return f"{where} · {kind} · {status}"


def overview(result, out):
    stats = result["stats"]
    files = result["files"]
    incomplete = sum(f["status"] != "screened" for f in files)
    cross = sum(m["relation"] == "cross-paper" for m in result["matches"])
    bp = len(result.get("boilerplate_matches", []))
    body = [
        "# 科研数据筛查摘要",
        f"共 {stats['papers']} 个作品标识，{len(files)} 份文件，{incomplete} 份有覆盖限制。"
        f"提取 {stats['images']} 个图像对象及 {stats['series']} 段曲线。",
        f"模式 {result['mode']} / {result['scope']}。共 {stats['matches']} 组对应，跨作品 {cross} 组。"
        f"优先复核 {stats['candidates']} 组，另有 {stats['matches'] - stats['candidates']} 组需要检查语境。"
        + (f"另折叠首页重复出版/页眉徽标 {bp} 组（见 report.json boilerplate_matches）。" if bp else ""),
        f"未支持或链接文件 {len(result['skipped_files'])} 个。接缝辅助观察{str(len(result['seams'])) + ' 条' if result['inspect_seams'] else '未启用'}。",
        f"指定来源回查 {len(result['checks'])} 组。见 report.html 及 report.json 的 checks。",
        "先核对两处样品、图注、版本和共用底稿。仅报告技术对应，不判断主观意图。"
        "未命中不能证明没有复用。未查与失败记录见 coverage.csv。",
    ]
    if "worksheets" in stats:
        ts_count = sum(
            len(o.get("timestamp_anomalies", []))
            for o in result["items"]
            if o["kind"] == "worksheet"
        )
        truncs = result.get("numeric_truncations", [])
        trunc_note = (
            "触发向量截断的文件（建议拆批单独复查）："
            + "、".join(f"{t['path']} ({t['truncated_vectors']})" for t in truncs[:10])
            + "。"
            if truncs
            else ""
        )
        ts_note = f"日期列时间戳异常提示 {ts_count} 条（见 worksheets.csv）。" if ts_count else ""
        body.append(
            f"工作表 {stats['worksheets']} 张，数值 {stats['numeric_literals']} 个，未执行的公式 {stats['formula_cells']} 个。"
            f"受限跳过的比对 {stats.get('numeric_comparison_skips', 0)}，受限跳过的向量 {stats.get('numeric_truncated_vectors', 0)}，高频索引跳过 {stats.get('numeric_common_anchors', 0)}，合并同类片段 {stats.get('numeric_collapsed', 0)}，未展开 {stats.get('numeric_examples_omitted', 0)}。"
            f"{trunc_note}{ts_note}"
            "逐表范围与相邻公式引用变化见 worksheets.csv。"
        )
        with (out / "worksheets.csv").open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.writer(stream)
            keys = [
                "sheet",
                "hidden",
                "literals",
                "vectors",
                "formulas",
                "merged",
                "hidden_ranges",
                "excluded",
                "formula_examples",
                "formula_transitions",
                "timestamp_anomalies",
            ]
            writer.writerow(["path", *keys])
            for obj in result["items"]:
                if obj["kind"] == "worksheet":
                    writer.writerow(
                        [
                            safe(files[obj["file"]]["path"]),
                            *[
                                safe(
                                    json.dumps(obj.get(k, []), ensure_ascii=False)
                                    if isinstance(obj.get(k), list)
                                    else obj.get(k, "")
                                )
                                for k in keys
                            ],
                        ]
                    )
    (out / "summary.md").write_text("\n\n".join(body) + "\n", encoding="utf8")
    with (out / "inventory.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "index",
                "paper",
                "version",
                "path",
                "kind",
                "locator",
                "caption_candidate",
                "sha256",
            ]
        )
        for i, o in enumerate(result["items"]):
            f = files[o["file"]]
            row = [
                i,
                f["paper"],
                f.get("version", ""),
                f["path"],
                o["kind"],
                locator(o, f),
                o.get("caption_candidate", ""),
                f["sha256"],
            ]
            writer.writerow([safe(x) for x in row])


def write(result, items, out, limit):
    files = result["files"]
    stats = result["stats"]
    overview(result, out)
    evidence = out / "evidence"
    evidence.mkdir()
    with (out / "coverage.csv").open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "file",
                "paper",
                "version",
                "sha256",
                "status",
                "pages",
                "objects",
                "warnings",
            ]
        )
        for f in files:
            writer.writerow(
                [
                    safe(f.get(k, ""))
                    for k in (
                        "path",
                        "paper",
                        "version",
                        "sha256",
                        "status",
                        "pages",
                        "objects",
                    )
                ]
                + [safe(" | ".join(f["warnings"]))]
            )
    links = defaultdict(list)
    with (out / "review.csv").open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "id",
                "review",
                "relation",
                "kind",
                "paper_A",
                "paper_B",
                "location_A",
                "location_B",
                "check",
                "metrics",
                "explanation",
                "impact",
                "requested_source",
                "reviewer",
            ]
        )
        for n, m in enumerate(result["matches"], 1):
            a, b = items[m["a"]], items[m["b"]]
            f, g = files[a["file"]], files[b["file"]]
            writer.writerow(
                [
                    n,
                    m["review"],
                    m["relation"],
                    m["kind"],
                    safe(f["paper"]),
                    safe(g["paper"]),
                    safe(locator(a, f) + " " + m.get("cells_a", "")),
                    safe(locator(b, g) + " " + m.get("cells_b", "")),
                    ", ".join(m["check"]),
                    json.dumps(m, ensure_ascii=False),
                    "",
                    "",
                    "",
                    "",
                ]
            )
            if f["paper"] != g["paper"]:
                links[tuple(sorted((f["paper"], g["paper"])))].append(n)
    result["links"] = [dict(papers=k, cards=v) for k, v in links.items()]
    with (out / "report.html").open("w", encoding="utf-8") as stream:

        def emit(text):
            stream.write(text + "\n")

        emit(
            '<!doctype html><html lang="zh"><meta charset="utf-8"><title>科研数据复核</title>'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
            "style-src 'unsafe-inline'; img-src data:\"><style>" + STYLE + "</style><body>"
        )
        emit("<b>TIANGONG / RESEARCH DATA AUDIT</b><h1>科研数据复核</h1>")
        emit(
            f"{stats['papers']} 个作品标识 · {len(files)} 个文件 · {len(items)} 个对象 · "
            f"{stats['candidates']} 条待复核 · {stats['matches'] - stats['candidates']} 条需查语境"
        )
        emit(
            "<p>仅为候选。检查原件、样品与图注，先排除共同来源、版本差异、正常对照和绘图处理。"
            "未命中不能证明数据真实。图框为缩略图上的匹配范围，曲线为归一化分析视图，不能作为原始测量值。</p>"
        )
        if "worksheets" in stats:
            emit(
                f'<p>工作表 {stats["worksheets"]} 张 · <a href="worksheets.csv">逐表复核清单及公式引用变化</a>。公式不执行。数值卡显示片段前六项，合并的其余对应见卡片下方。'
                f"未展开示例 {stats.get('numeric_examples_omitted', 0)}，受限跳过向量 {stats.get('numeric_truncated_vectors', 0)}。短串须对照舍入规则及重复设计。</p>"
            )
        if result.get("boilerplate_matches"):
            emit(
                f"<details><summary>已折叠的首页重复出版/页眉徽标（{len(result['boilerplate_matches'])} 组，不计入跨文关联）</summary>"
            )
            for bm in result["boilerplate_matches"][:50]:
                a, b = items[bm["a"]], items[bm["b"]]
                emit(
                    "<p>"
                    + escape(locator(a, files[a["file"]]))
                    + " ↔ "
                    + escape(locator(b, files[b["file"]]))
                    + "</p>"
                )
            emit("</details>")
        if result["seams"]:
            emit("<details><summary>整行或整列亮度突变 · 单独核查拼版、边界和压缩</summary>")
            for seam in result["seams"]:
                obj = items[seam["item"]]
                emit(
                    "<p>"
                    + escape(locator(obj, files[obj["file"]]))
                    + f" · {seam['axis']} ≈ {seam['position']} px</p>"
                )
            emit("</details>")
        if result["checks"]:
            emit("<h2>指定来源回查</h2>")
            for c in result["checks"]:
                emit(
                    "<details><summary>"
                    + escape(c["derived"])
                    + " · "
                    + escape(c["result"])
                    + "</summary><pre>"
                    + escape(json.dumps(c, ensure_ascii=False, indent=2))
                    + "</pre></details>"
                )
        emit(
            "<p>panel 是自动分区编号，与原图字母或分组标签无对应保证。图注仅供定位。"
            "原图、矢量图形和像素读图的证据强度不同。请回看原页，核实坐标与样品。</p>"
        )
        emit("<details><summary>覆盖与限制（完整清单见 coverage.csv）</summary>")
        for path in result["skipped_files"]:
            emit("<p>未读取 · " + escape(path) + "</p>")
        for f in files:
            if f["status"] != "screened":
                msg = " / ".join(f["warnings"][:3])
                emit(f"<p>{escape(f['path'])} · {f['status']} · {escape(msg)}</p>")
        emit("</details><details><summary>跨论文的直接对应</summary>")
        for (a, b), cards in links.items():
            refs = "、".join(
                f'<a href="#card-{v}">{v}</a>' if v <= limit else str(v) for v in cards
            )
            emit(f"<p>{escape(a)} ↔ {escape(b)} · 记录 {refs}</p>")
        emit("</details>")
        emit(
            f"<h2>证据卡 · 最多预览 {limit} 条</h2>全部对应、指标和原件指纹见 report.json 与 review.csv。"
        )
        for n, m in enumerate(result["matches"][:limit], 1):
            emit(f'<article id="card-{n}"><h3>#{n} · {label(m)}</h3>')
            emit('<div class="pair">')
            for side in ("a", "b"):
                obj = items[m[side]]
                f = files[obj["file"]]
                emit(
                    "<div><b>"
                    + side.upper()
                    + " · "
                    + escape(f["paper"])
                    + "</b><br>"
                    + escape(locator(obj, f))
                    + preview(obj, m, side)
                )
                context = " · ".join(
                    str(t)
                    for t in (
                        f.get("version"),
                        f.get("label"),
                        f.get("disclosure"),
                        f.get("source"),
                        obj.get("caption_candidate"),
                    )
                    if t
                )
                emit("<small>" + escape(context) + "</small></div>")
            emit("</div>")
            if "a_range" in m:
                emit("局部对应 · 青色 A / 橙色 B · 各自归一化，按点序叠加")
                emit(chart([segment(items[m[s]], m, s) for s in ("a", "b")]))
            if "a_range" in m:
                emit(
                    "<p>A 区间 "
                    + escape(str(m["a_range"]["x"]))
                    + " · B 区间 "
                    + escape(str(m["b_range"]["x"]))
                    + f" · 差分相关 {m['difference_correlation']:.4f}</p>"
                )
            emit(write_diagnostics(items, m, evidence, n))
            if m["check"]:
                emit("<p>须核对 · " + escape(" / ".join(m["check"])) + "</p>")
            emit(
                "<details><summary>坐标、变换和复算指标</summary><pre>"
                + escape(json.dumps(m, ensure_ascii=False, indent=2))
                + "</pre></details></article>"
            )
        emit("</body></html>")
