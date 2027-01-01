"""Build the local InquiryOS app distributable zip from this repository checkout.

    python packaging/build_app_package.py --out /path/to/output-dir

The zip contains the existing Jev engine, the Inquiry Intelligence app, the human feedback loop,
consented export and consented label return, plus install/start/stop scripts, the license and
third-party notices. It leaves out tests, local databases, virtualenvs, .env files, caches, logs
and reports. It does not upload or publish anything.
"""

from __future__ import annotations

import argparse
import hashlib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION = "0.1.0"
TOP = "inquiryos-app-" + VERSION

INCLUDE_DIRS = ["app", "jev", "docs", "examples", "third_party"]
INCLUDE_FILES = [
    "LICENSE",
    "README.md",
    "README.en.md",
    "CHANGELOG.md",
    "APP_README.md",
    "THIRD_PARTY_NOTICES.md",
    "requirements.lock.txt",
    "pyproject.toml",
    ".env.example",
    "install.sh",
    "start.sh",
    "stop.sh",
    "status.sh",
]
EXCLUDE_PARTS = {"__pycache__", ".pytest_cache", ".venv", "data", "backups", "logs"}
EXCLUDE_SUFFIXES = {".pyc", ".pyo", ".db", ".sqlite", ".sqlite3", ".log"}


def _skip(rel: Path) -> bool:
    if any(part in EXCLUDE_PARTS for part in rel.parts):
        return True
    if rel.suffix in EXCLUDE_SUFFIXES:
        return True
    if rel.name == ".env" or rel.name.startswith(".env.") and rel.name != ".env.example":
        return True
    if rel.name.endswith(("-wal", "-shm")) or ".label-return-consent" in rel.name or ".export-consent" in rel.name:
        return True
    if ".connections." in rel.name or rel.name.endswith(".mailbox-fetch.json"):
        return True
    return False


def collect() -> list[Path]:
    files: list[Path] = []
    for name in INCLUDE_FILES:
        p = ROOT / name
        if not p.is_file():
            raise SystemExit("missing required file: " + name)
        files.append(p)
    for d in INCLUDE_DIRS:
        base = ROOT / d
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            if p.is_file() and not _skip(p.relative_to(ROOT)):
                files.append(p)
    return files


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = out_dir / (TOP + ".zip")
    files = collect()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in files:
            rel = p.relative_to(ROOT)
            info = zipfile.ZipInfo.from_file(p, TOP + "/" + rel.as_posix())
            info.external_attr = (0o755 if rel.suffix == ".sh" else 0o644) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, p.read_bytes())
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    (out_dir / (TOP + ".zip.sha256")).write_text(digest + "  " + zip_path.name + "\n", encoding="utf-8")
    print(zip_path, "files=" + str(len(files)), "bytes=" + str(zip_path.stat().st_size), "sha256=" + digest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
