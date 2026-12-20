"""Opt-in collection of public Nature portfolio and PLOS ONE paper files, prior to offline review."""

import argparse
import hashlib
import json
import re
from html.parser import HTMLParser
from http.client import HTTPException
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import BadZipFile, ZipFile

MB = 1024**2
HOSTS = {
    "www.nature.com",
    "static-content.springer.com",
    "journals.plos.org",
    "plos-corpus-prod.storage.googleapis.com",
}
DOI = re.compile(r"10\.1038/s[0-9]{5}-[0-9]{3}-[0-9]{4,6}-[0-9x]|10\.1371/journal\.pone\.[0-9]{7}")
SKIP = re.compile(
    "peer.review|reporting.summary|reviewer|author.response|editorial|retraction|correction",
    re.I,
)


def allowed(url):
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.netloc in HOSTS and not any(c in url for c in "\r\n\\")


class Redirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, hdrs, newurl):
        if not allowed(newurl):
            raise ValueError("off-publisher redirect refused")
        return super().redirect_request(req, fp, code, msg, hdrs, newurl)


def download(url, limit):
    if not allowed(url):
        raise ValueError("unapproved origin")
    req = Request(
        url,
        headers={
            "User-Agent": "Tiangong-Research-Data-Audit/1.0 (+https://github.com/tiangong-ai/agent-skills)"
        },
    )
    with build_opener(Redirect()).open(req, timeout=25) as f:
        data = f.read(limit + 1)
        if len(data) > limit:
            raise ValueError("response size limit")
        return data


class Attachments(HTMLParser):
    def __init__(self, doi):
        super().__init__()
        self.doi = doi
        self.links = {}
        self.skipped = []

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        attrs = dict(attrs)
        url = attrs.get("href") or ""
        if self.doi.startswith("10.1371"):
            # Reconstruct a fixed publisher endpoint, never request an arbitrary href.
            m = re.fullmatch(
                r"(?:.*/)?article/file\?type=supplementary&id="
                + re.escape(self.doi)
                + r"\.(s\d{3})",
                url,
            )
            if m:
                self.links[
                    "https://journals.plos.org/plosone/article/file?type=supplementary&id="
                    + self.doi
                    + "."
                    + m[1]
                ] = m[1]
        else:
            if not allowed(url) or urlsplit(url).netloc != "static-content.springer.com":
                return
            if not re.fullmatch(
                r"/esm/art:" + re.escape(self.doi) + r"/MediaObjects/[\w.-]+",
                unquote(urlsplit(url).path),
                re.I,
            ):
                return
            if urlsplit(url).query or urlsplit(url).fragment:
                return
            label = (attrs.get("data-track-label") or attrs.get("title") or "supplement")[:160]
            if SKIP.search(label) or not url.lower().endswith(
                (".pdf", ".tif", ".tiff", ".png", ".jpg", ".jpeg", ".xlsx", ".zip")
            ):
                self.skipped.append([url, label])
            else:
                self.links[url] = label


def filetype(data):
    for sig, ext in [
        (b"%PDF-", ".pdf"),
        (b"II*\0", ".tif"),
        (b"MM\0*", ".tif"),
        (b"\x89PNG\r\n", ".png"),
        (b"\xff\xd8\xff", ".jpg"),
    ]:
        if data.startswith(sig):
            return ext
    if data.startswith(b"PK\x03\x04"):
        with ZipFile(BytesIO(data)) as z:
            if "xl/workbook.xml" in z.namelist():
                return ".xlsx"
            if "[Content_Types].xml" not in z.namelist():
                return ".zip"
    return ""


def members(data, archive, remaining):
    if not archive:
        yield "", data
        return
    with ZipFile(BytesIO(data)) as z:
        if len(z.infolist()) > 2000 or sum(p.file_size for p in z.infolist()) > min(
            256 * MB, remaining
        ):
            raise ValueError("archive expansion limit")
        for entry in z.infolist():
            # Flat generated destination names. Never expose archive paths to the filesystem.
            if entry.is_dir():
                continue
            label = entry.filename
            if (
                entry.flag_bits & 1
                or entry.file_size > 64 * MB
                or SKIP.search(label)
                or any(s.startswith((".", "__MACOSX")) for s in label.replace("\\", "/").split("/"))
            ):
                yield label, b""
            else:
                yield label, z.read(entry)


def collect(dois, out, fetch=download, pages=None):
    if (
        not 1 <= len(dois) <= 40
        or len(set(dois)) != len(dois)
        or not all(DOI.fullmatch(d) for d in dois)
    ):
        raise ValueError("provide 1–40 distinct supported DOIs")
    out.mkdir(mode=0o700)
    dest = out / "papers"
    dest.mkdir(mode=0o700)
    files = []
    log = []
    available = 1024 * MB
    requests = 0
    for n, doi in enumerate(dois, 1):
        paper = f"P{n:03}"
        nature = doi.startswith("10.1038")
        base = (
            "https://www.nature.com/articles/" + doi.split("/")[-1]
            if nature
            else "https://journals.plos.org/plosone/article?id=" + doi
        )
        pdf = (
            base + ".pdf"
            if nature
            else "https://journals.plos.org/plosone/article/file?type=printable&id=" + doi
        )
        parser = Attachments(doi)
        info = dict(doi=doi, paper=paper, article=base, files=[], skipped=parser.skipped)
        log.append(info)
        try:
            local = pages / (doi.split("/")[-1] + ".html") if pages else None
            if local and local.is_file():
                if local.is_symlink() or local.stat().st_size > 8 * MB:
                    raise ValueError("unsafe local page")
                page = local.read_bytes()
                info["local_page_sha256"] = hashlib.sha256(page).hexdigest()
            else:
                page = fetch(base, 8 * MB)
            parser.feed(page.decode("utf-8", "replace"))
            if not parser.links:
                parser.skipped.append(
                    [
                        base,
                        "no verified supplement links; check article and access manually",
                    ]
                )
        except (HTTPException, OSError, ValueError) as exc:
            parser.skipped.append([base, type(exc).__name__])
        for idx, (url, label) in enumerate([(pdf, "main"), *parser.links.items()]):
            if idx >= 80 or requests >= 300 or available < MB or len(files) >= 3000:
                info["limit_reached"] = True
                break
            try:
                requests += 1
                data = fetch(url, min(available, 64 * MB))
                typ = filetype(data)
                if not typ or (idx == 0 and typ != ".pdf"):
                    raise ValueError("unsupported response")
                is_source = bool(re.search(r"source data|unmodified|uncropped", label, re.I))
                for j, (member, blob) in enumerate(members(data, typ == ".zip", available), 1):
                    ext = filetype(blob)
                    if ext in ("", ".zip"):
                        parser.skipped.append([url, member[:200] or "unsupported"])
                        continue
                    if len(files) >= 3000 or len(blob) > available:
                        info["limit_reached"] = True
                        break
                    path = f"{paper}-{idx:03}-{j:04}" + ext
                    with (dest / path).open("xb") as stream:
                        stream.write(blob)
                    available -= len(blob)
                    meta = dict(
                        path=path,
                        paper=paper,
                        label=label,
                        asset="main" if idx == 0 else "source" if is_source else "supplement",
                    )
                    if ext == ".xlsx":
                        meta["kind"] = "workbook"
                    files.append(meta)
                    info["files"].append(
                        dict(
                            **meta,
                            url=url,
                            member=member[:300],
                            sha256=hashlib.sha256(blob).hexdigest(),
                        )
                    )
            except (
                HTTPException,
                OSError,
                ValueError,
                BadZipFile,
                RuntimeError,
                NotImplementedError,
            ) as exc:
                parser.skipped.append(
                    [url, str(exc.code) if hasattr(exc, "code") else type(exc).__name__]
                )
        (out / "collection.json").write_text(
            json.dumps(log, ensure_ascii=False, indent=2), encoding="utf8"
        )
        (dest / "papers.json").write_text(
            json.dumps(dict(files=files), ensure_ascii=False, indent=2), encoding="utf8"
        )
    return len(files)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("doi", nargs="+")
    cli.add_argument(
        "--pages",
        type=Path,
        help="optional saved publisher pages named DOI-suffix.html",
    )
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument(
        "--fetch-public",
        required=True,
        action="store_true",
        help="send listed DOIs to supported publishers",
    )
    args = cli.parse_args()
    try:
        count = collect([x.lower() for x in args.doi], args.out, pages=args.pages)
        print(
            f"{count} inputs. Check collection.json and approve the manifest before local screening."
        )
        if not count:
            raise SystemExit(3)
    except (ValueError, OSError, HTTPException) as exc:
        cli.error(str(exc))
