#!/usr/bin/env python3
"""Download, verify SHA-256, and safely extract official ThuThesis v7.7.1 into .runs/cache."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

RELEASE_URL = "https://github.com/tuna/thuthesis/releases/download/v7.7.1/thuthesis-v7.7.1.zip"
EXPECTED_SHA256 = "ca8b0de4f7e770d8ab8d50870f7d3a800b5f8c0c5d049c83cf9cafc70142a26d"
EVALS_DIR = Path(__file__).resolve().parent
DEFAULT_CACHE_DIR = EVALS_DIR / ".runs" / "cache"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def download_verified_zip(zip_path: Path) -> str:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    if zip_path.exists():
        digest = sha256_file(zip_path)
        if digest != EXPECTED_SHA256:
            raise RuntimeError(
                f"Existing zip SHA-256 mismatch: expected {EXPECTED_SHA256}, got {digest}"
            )
        return digest

    fd, tmp_name = tempfile.mkstemp(prefix="thuthesis-v7.7.1-", suffix=".zip", dir=str(zip_path.parent))
    tmp_path = Path(tmp_name)
    try:
        os.close(fd)
        req = urllib.request.Request(
            RELEASE_URL,
            headers={"User-Agent": "tsinghua-graduate-thesis-eval/1.0"},
        )
        with urllib.request.urlopen(req, timeout=60) as resp, tmp_path.open("wb") as out:
            shutil.copyfileobj(resp, out)
        digest = sha256_file(tmp_path)
        if digest != EXPECTED_SHA256:
            raise RuntimeError(
                f"Downloaded ThuThesis v7.7.1 SHA-256 mismatch: expected {EXPECTED_SHA256}, got {digest}"
            )
        tmp_path.replace(zip_path)
        return digest
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def safe_extract_zip(zip_path: Path, extract_dir: Path) -> None:
    if extract_dir.exists() and any(extract_dir.iterdir()):
        return

    extract_dir.mkdir(parents=True, exist_ok=True)
    extract_root = extract_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            name = info.filename
            if (
                not name
                or name.startswith("/")
                or "\\" in name
                or ".." in name.split("/")
                or (len(name) >= 2 and name[1] == ":" and name[0].isalpha())
            ):
                raise RuntimeError(f"Unsafe ZIP entry path rejected: {name!r}")
            mode = (info.external_attr >> 16) & 0o170000
            if mode == stat.S_IFLNK:
                raise RuntimeError(f"Symlink ZIP entry rejected: {name!r}")

        for info in zf.infolist():
            target = (extract_root / info.filename).resolve()
            if target != extract_root and extract_root not in target.parents:
                raise RuntimeError(f"Resolved path escaped extract dir: {info.filename!r}")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)


def find_sample_files(extract_dir: Path) -> tuple[list[str], str | None, str | None]:
    pdfs = sorted(str(p.relative_to(extract_dir)) for p in extract_dir.rglob("*.pdf"))
    texs = sorted(str(p.relative_to(extract_dir)) for p in extract_dir.rglob("*.tex"))

    example_pdf = next((p for p in pdfs if Path(p).name == "thuthesis-example.pdf"), None)
    if example_pdf is None:
        raise RuntimeError("Missing thuthesis-example.pdf in release cache")

    example_tex = next((t for t in texs if Path(t).name == "thuthesis-example.tex"), None)
    return pdfs, example_pdf, example_tex


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch and verify ThuThesis v7.7.1 sample archive.")
    parser.add_argument("--cache-dir", default=str(DEFAULT_CACHE_DIR))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    cache_dir = Path(args.cache_dir).resolve()
    zip_path = cache_dir / "thuthesis-v7.7.1.zip"
    extract_dir = cache_dir / "thuthesis-v7.7.1"

    digest = download_verified_zip(zip_path)
    safe_extract_zip(zip_path, extract_dir)
    pdfs, example_pdf, example_tex = find_sample_files(extract_dir)

    payload = {
        "schemaVersion": 1,
        "status": "ok",
        "releaseUrl": RELEASE_URL,
        "sha256": digest,
        "zipPath": str(zip_path),
        "extractDir": str(extract_dir),
        "examplePdf": str(extract_dir / example_pdf) if example_pdf else None,
        "exampleTex": str(extract_dir / example_tex) if example_tex else None,
        "pdfs": pdfs,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"ThuThesis v7.7.1 ready at {extract_dir} (sha256={digest})")
        print(f"examplePdf: {payload['examplePdf']}")
        print(f"exampleTex: {payload['exampleTex']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
