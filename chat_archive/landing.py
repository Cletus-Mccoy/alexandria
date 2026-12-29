"""The landing zone: originals, unchanged, compressed, named by content hash.

versioned (exports): every distinct file is kept, <source>/<yyyy>/<mm>/<sha256[:16]>-<name>.gz.
  A file is never rewritten, so its hash can be cited as evidence of what existed when.
latest (live transcripts that keep growing): one copy per original path, replaced when it changes,
  <source>/live/<path>.gz. The hash history lives in the database.

With CHAT_ARCHIVE_LANDING_RECIPIENTS set, files are written age-encrypted as .gz.age (see crypt.py).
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

from . import crypt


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
    keys = crypt.recipients()
    ext = ".gz.age" if keys else ".gz"
    if mode == "versioned":
        now = dt.datetime.now(dt.timezone.utc)
        rel = Path(source) / f"{now:%Y}" / f"{now:%m}" / f"{digest[:16]}-{_safe(src.name)}{ext}"
        base = root / source
        existing = [p for e in (".gz.age", ".gz") for p in base.glob(f"*/*/{digest[:16]}-*{e}")] if base.exists() else []
        if existing:
            return Landed(digest, size, str(existing[0].relative_to(root)), False)
    else:
        rel = Path(source) / "live" / f"{_safe(live_key or src.name)}{ext}"
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = target.with_suffix(".tmp")
    try:
        if keys:
            crypt.encrypt(src, tmp, keys, compress=True)
        else:
            with open(src, "rb") as fin, gzip.open(tmp, "wb", compresslevel=6) as fout:
                shutil.copyfileobj(fin, fout, 1 << 20)
    except BaseException:
        tmp.unlink(missing_ok=True)  # never leave a partial copy behind; the landed file stays as it was
        raise
    os.chmod(tmp, 0o600)
    os.replace(tmp, target)
    if mode != "versioned":
        # The copy from before encryption was switched on (or off) is superseded, like any older live copy.
        (target.with_suffix("") if keys else target.with_name(target.name + ".age")).unlink(missing_ok=True)
    return Landed(digest, size, str(rel), True)


def encrypt_existing(root: Path, keys: list, identities: list, moved, log=print) -> dict[str, int]:
    """Encrypt every plaintext original. Each is removed only after its encrypted copy decrypts to the same
    SHA-256 and moved(old, new) has recorded the new path. Safe to run again after an interruption."""
    totals = {"encrypted": 0, "failed": 0}
    for old in sorted(root.rglob("*.gz")):
        new = old.with_name(old.name + ".age")
        tmp = new.with_suffix(".tmp")
        try:
            digest = crypt.original_sha256(old)
            if not new.exists():
                crypt.encrypt(old, tmp, keys, compress=False)
                os.chmod(tmp, 0o600)
                if crypt.original_sha256(tmp, identities) != digest:
                    raise ValueError("the encrypted copy differs from the original")
                os.replace(tmp, new)
            elif crypt.original_sha256(new, identities) != digest:
                raise ValueError("an encrypted file with other content exists")
            moved(str(old.relative_to(root)), str(new.relative_to(root)))
            old.unlink()
            totals["encrypted"] += 1
        except Exception as e:  # noqa: BLE001  (count it, keep the original, go on with the next file)
            log(f"not encrypted: {old.relative_to(root)} ({type(e).__name__})")
            totals["failed"] += 1
        finally:
            tmp.unlink(missing_ok=True)
    return totals
