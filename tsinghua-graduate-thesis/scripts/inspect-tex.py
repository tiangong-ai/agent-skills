#!/usr/bin/env python3
"""Static first pass over literal layout declarations in a user-selected TeX tree."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

MAX_FILES = 160
MAX_BYTES = 5 * 1024 * 1024
MAX_DEPTH = 24
DOCX = json.loads((Path(__file__).resolve().parents[1] / "references" /
                   "format-requirements.json").read_text(encoding="utf-8"))["parameters"]["docx"]
SIDES = {"left": "左", "right": "右", "top": "上", "bottom": "下"}
UNITS = {"mm": 0.1, "cm": 1, "in": 2.54, "pt": 2.54 / 72.27, "bp": 2.54 / 72}
ZIHAO = dict(zip(("0", "-0", "1", "-1", "2", "-2", "3", "-3", "4", "-4", "5", "-5", "6", "-6", "7", "8"),
                 (42, 36, 26, 24, 22, 18, 16, 15, 14, 12, 10.5, 9, 7.5, 6.5, 5.5, 5)))
# Never expand macros or evaluate branches. Suppress literal examples and
# definitions, preserving newlines so file:line continues to refer to the source.
IGNORED = re.compile(
    r"\\begin\{(verbatim\*?|lstlisting|minted|comment)\}.*?\\end\{\1\}"
    r"|\\verb\*?([^\w\s])[^\n]*?\2"
    r"|\\(?:re)?newcommand\b[^\n]*|\\(?:providecommand|def|edef|gdef)\b[^\n]*"
    r"|\\if[a-zA-Z]*\b.*?\\fi\b", re.S)
TOKEN = re.compile(
    r"\\(?P<key>input|include|geometry|newgeometry|begin|end|zihao|special)\s*\{(?P<arg>[^{}]*)\}"
    r"|\\(?P<pkg>usepackage|documentclass)\s*\[(?P<opts>[^\]]*)\]\s*\{(?P<name>[^{}]*)\}"
    r"|\\(?P<reset>endinput)\b")
NONBODY = {"table", "table*", "figure", "figure*", "tabular", "longtable", "abstract",
           "abstract*", "equation", "align", "thebibliography", "minipage"}


def cm(text):
    number = re.fullmatch(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*(mm|cm|in|pt|bp)", text.strip())
    if number and len(number[1]) < 24:
        return float(number[1]) * UNITS[number[2]]
    return None


class Scan:
    def __init__(self, entry):
        self.root = entry.parent
        self.sources = {}
        self.active = set()
        self.visits = self.bytes = 0
        self.findings = []
        self.total = 0
        self.limits = ["仅核对显式设置，宏展开、实际分页和字体显示需看同版 PDF"]
        self.base = {}
        self.body = False
        self.skipped = []
        self.done = False

    def limit(self, reason):
        if reason not in self.limits:
            self.limits.append(reason)

    def issue(self, loc, item, actual, expected, action):
        self.total += 1
        if len(self.findings) < 10:
            self.findings.append(dict(location=loc, item=item, actual=actual, expected=expected, action=action))

    def geometry(self, loc, options, local=False):
        state = {} if local else self.base
        for pair in options.split(","):
            key, _, value = pair.strip().partition("=")
            key = key.strip()
            sides = {"margin": tuple(SIDES), "hmargin": ("left", "right"), "vmargin": ("top", "bottom")}
            for side in sides.get(key, (key,)):
                if side in SIDES:
                    state[side] = (cm(value), loc)
                elif side in ("a4paper", "a5paper", "letterpaper", "legalpaper") and not local:
                    state["paper"] = (key, loc)
        if local:
            self.report_layout(state)

    def report_layout(self, state):
        for side, (actual, loc) in state.items():
            if side == "paper":
                if actual != "a4paper":
                    self.issue(loc, "纸张", actual, "A4", "核对纸张选项及导出尺寸。")
                continue
            target = round(DOCX["marginsTwips"]["content-a4"][side] * 2.54 / 1440, 2)
            if actual is None:
                self.limit("含有不能直接换算的尺寸")
            elif abs(actual - target) > 0.12:
                self.issue(loc, SIDES[side] + "边距", f"{actual:g} cm", f"{target:g} cm",
                           "核对该设置的作用范围，正文按通用边距调整，封面另查。")

    def include(self, name):
        path = Path(name)
        if not path.name or "\x00" in name:
            self.limit("无法解析引用路径")
            return
        if not path.suffix:
            path = path.with_suffix(".tex")
        if path.suffix != ".tex" or path.is_absolute() or ".." in path.parts or "\\" in name:
            self.limit("未跟随动态或项目范围外的引用")
            return
        path = self.root / path
        if any(part.is_symlink() for part in (path, *path.parents) if part.is_relative_to(self.root)):
            self.limit("已跳过符号链接")
            return
        if not path.is_file():
            self.limit("部分引用文件未提供")
            return
        self.read(path)

    def read(self, path):
        if path in self.active or len(self.active) >= MAX_DEPTH or self.visits >= MAX_FILES:
            self.limit("存在循环引用或超过扫描范围")
            return
        self.visits += 1
        if path.stat().st_size + self.bytes > MAX_BYTES:
            self.limit("源文件总量超过初查范围")
            return
        data = path.read_bytes()
        self.bytes += len(data)
        rel = path.relative_to(self.root).as_posix()
        self.sources[rel] = hashlib.sha256(data).hexdigest()
        text = data.decode("utf-8-sig")
        text = re.sub(r"(?<!\\)%[^\n]*", "", text)
        text = IGNORED.sub(lambda m: "\n" * m[0].count("\n"), text)
        self.active.add(path)
        line, offset = 1, 0
        for m in TOKEN.finditer(text):
            if self.done or m["reset"] == "endinput":
                break
            line += text.count("\n", offset, m.start())
            offset = m.start()
            loc = f"{rel}:{line}"
            key, arg = m["key"], (m["arg"] or "").strip()
            if key in ("begin", "end") and arg in NONBODY:
                if key == "begin":
                    self.skipped.append(arg)
                elif self.skipped and self.skipped[-1] == arg:
                    self.skipped.pop()
            elif self.skipped:
                continue
            elif key == "begin" and arg == "document":
                self.body = True
                self.report_layout(self.base)
            elif key == "end" and arg == "document":
                self.done = True
            elif key in ("input", "include"):
                if arg and arg != ".":
                    self.include(arg)
                else:
                    self.limit("无法解析空引用")
            elif m["name"] == "geometry" or m["pkg"] == "documentclass":
                self.geometry(loc, m["opts"])
            elif key in ("geometry", "newgeometry"):
                self.geometry(loc, arg, local=key == "newgeometry" or self.body)
            elif key == "special" and arg.startswith("papersize="):
                dims = [cm(v) for v in arg.partition("=")[2].split(",")]
                if len(dims) == 2 and None not in dims:
                    if any(abs(a - b) > 0.2 for a, b in zip(sorted(dims), (21, 29.7))):
                        self.issue(loc, "纸张", f"{dims[0]:g} × {dims[1]:g} cm", "A4",
                                   "核对此处独立纸张设置和后续恢复位置。")
            elif key == "zihao" and self.body and arg in ZIHAO:
                tail = text[m.end():m.end()+80].strip()
                target = DOCX["styles"]["Normal"]["sz"] / 2
                if ZIHAO[arg] != target and re.match(r"[\w\u4e00-\u9fff]", tail):
                    self.issue(loc, "局部字号", f"{ZIHAO[arg]:g} 磅", f"若为正文，应为 {target:g} 磅",
                               "先确认是否为普通正文，再调整局部字号。")
        self.active.remove(path)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--input", type=Path, required=True, help="Root .tex document")
    cli.add_argument("--json", action="store_true", help="Emit JSON")
    args = cli.parse_args()
    entry = args.input
    try:
        if entry.is_symlink() or not entry.is_file() or entry.suffix != ".tex":
            raise ValueError("请选择工程目录中的 .tex 入口文件")
        entry = entry.resolve()
        scan = Scan(entry)
        scan.read(entry)
        if not scan.body:
            scan.limit("未找到正文入口，未能确认全局设置")
        if not scan.sources:
            raise ValueError("入口文件超出初查范围")
        report = dict(schemaVersion=1, status="ok", format="latex", scope="initial",
                      inputSha256=scan.sources[entry.name], checked=[f"沿引用读取 {len(scan.sources)} 个源文件"],
                      findings=scan.findings, omitted=scan.total - len(scan.findings), limits=scan.limits)
        if args.json:
            print(json.dumps(report, ensure_ascii=False))
        else:
            print(*report["checked"], *report["findings"], *scan.limits, sep="\n")
        return 0
    except (ValueError, OSError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    sys.exit(main())
