"""The landing zone: originals, unchanged, compressed, named by content hash.

versioned (exports): every distinct file is kept, <source>/<yyyy>/<mm>/<sha256[:16]>-<name>.gz.
  A file is never rewritten, so its hash can be cited as evidence of what existed when.
latest (live transcripts that keep growing): one copy per original path, replaced when it changes,
  <source>/live/<path>.gz. The hash history lives in the database.
"""
from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Landed:
    sha256: str
    size: int
    landing_path: str
    stored: bool    # False when an identical file was already there


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._\-]+", "_", name).strip("_")[:150] or "file"


def store(src: Path, source: str, mode: str, root: Path, live_key: str | None = None, digest: str | None = None) -> Landed:
    """digest: the file's SHA-256 when the caller already computed it (saves reading the file once more)."""
    digest = digest or sha256_of(src)
    size = src.stat().st_size
    if mode == "versioned":
        now = dt.datetime.now(dt.timezone.utc)
        rel = Path(source) / f"{now:%Y}" / f"{now:%m}" / f"{digest[:16]}-{_safe(src.name)}.gz"
        existing = list((root / source).glob(f"*/*/{digest[:16]}-*.gz")) if (root / source).exists() else []
        if existing:
            return Landed(digest, size, str(existing[0].relative_to(root)), False)
    else:
        rel = Path(source) / "live" / f"{_safe(live_key or src.name)}.gz"
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = target.with_suffix(".tmp")
    try:
        with open(src, "rb") as fin, gzip.open(tmp, "wb", compresslevel=6) as fout:
            shutil.copyfileobj(fin, fout, 1 << 20)
    except BaseException:
        tmp.unlink(missing_ok=True)  # never leave a partial copy behind; the landed file stays as it was
        raise
    os.chmod(tmp, 0o600)
    os.replace(tmp, target)
    return Landed(digest, size, str(rel), True)
