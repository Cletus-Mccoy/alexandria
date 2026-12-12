"""Export inbox: the web UI drops uploaded exports here, the importer ingests them.

The web container only writes files into the inbox; it never parses an export or writes to the database.
The importer (which already has the landing zone and write access) picks the files up, runs the normal
pipeline (ingest.run: land, mask, tag, upsert) and leaves a status file with counts only.

Layout under the inbox root:
    .tmp/                       uploads being received
    <source>/<sha16>/<name>     queued exports (source = chatgpt or claude-ai)
    status/<sha16>.json         result per export: imported or failed, counts, never content
    failed/<sha16>/<name>       exports that failed to import, kept for a retry

Duplicates are refused at upload: an export whose SHA-256 is already in the archive (files table) or
already queued is not stored again. Re-uploading a newer export of the same account is fine: its hash
differs, and conversations that did not change come back as "same" from the upsert.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path

from . import db, ingest

SOURCES = ("chatgpt", "claude-ai")
PROBE_BYTES = 4 << 20  # look at most this far into conversations.json to tell the sources apart


def root() -> Path:
    return Path(os.environ.get("CHAT_ARCHIVE_INBOX", "/inbox"))


def max_bytes() -> int:
    return int(os.environ.get("CHAT_ARCHIVE_UPLOAD_MAX_MB", "4096")) << 20


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._\-]+", "_", Path(name or "").name).strip("_.")[:120] or "export.zip"


def _probe(head: bytes) -> str | None:
    """Tell ChatGPT and claude.ai apart by the keys of the first conversation."""
    mapping, chat_messages = head.find(b'"mapping"'), head.find(b'"chat_messages"')
    if mapping >= 0 and (chat_messages < 0 or mapping < chat_messages):
        return "chatgpt"
    if chat_messages >= 0:
        return "claude-ai"
    return None


def detect_source(path: Path) -> str | None:
    """chatgpt, claude-ai, or None when the file is not an export we know. Reads structure only."""
    try:
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as z:
                names = [n for n in z.namelist() if Path(n).name == "conversations.json"]
                if not names:
                    return None
                with z.open(min(names, key=len)) as f:
                    return _probe(f.read(PROBE_BYTES))
        with open(path, "rb") as f:
            return _probe(f.read(PROBE_BYTES))
    except (OSError, zipfile.BadZipFile):
        return None


@dataclass
class Received:
    state: str          # queued, duplicate, rejected
    detail: str
    source: str | None = None
    sha16: str | None = None


def receive(chunks, filename: str, dsn: str | None, inbox: Path | None = None) -> Received:
    """Store an upload from an iterator of byte chunks. Synchronous; the web UI runs it in a thread."""
    inbox = inbox or root()
    tmp_dir = inbox / ".tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp = tmp_dir / uuid.uuid4().hex
    h, size, limit = hashlib.sha256(), 0, max_bytes()
    try:
        with open(tmp, "wb") as out:
            for chunk in chunks:
                size += len(chunk)
                if size > limit:
                    return Received("rejected", f"larger than {limit >> 20} MB")
                h.update(chunk)
                out.write(chunk)
        if size == 0:
            return Received("rejected", "empty file")
        digest = h.hexdigest()
        sha16 = digest[:16]
        source = detect_source(tmp)
        if source is None:
            return Received("rejected", "not a ChatGPT or claude.ai export (no conversations.json found)")
        if dsn:
            with db.connect(dsn) as conn, conn.cursor() as cur:
                cur.execute("SELECT received_at FROM files WHERE sha256 = %s AND landing_mode = 'versioned'", (digest,))
                row = cur.fetchone()
            if row:
                return Received("duplicate", f"already in the archive since {row['received_at']:%Y-%m-%d}", source, sha16)
        if any((inbox / s / sha16).exists() for s in SOURCES):
            return Received("duplicate", "already queued for import", source, sha16)
        target = inbox / source / sha16
        target.mkdir(parents=True, exist_ok=True)
        os.replace(tmp, target / _safe(filename))
        (inbox / "status" / f"{sha16}.json").unlink(missing_ok=True)  # a retry after a failure starts clean
        return Received("queued", "queued, imported within a minute", source, sha16)
    finally:
        tmp.unlink(missing_ok=True)


def _write_status(inbox: Path, sha16: str, **fields) -> None:
    d = inbox / "status"
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f".{sha16}.tmp"
    tmp.write_text(json.dumps({"sha16": sha16, "at": dt.datetime.now(dt.timezone.utc).isoformat(), **fields}))
    os.replace(tmp, d / f"{sha16}.json")


def pending(inbox: Path | None = None) -> bool:
    inbox = inbox or root()
    return any(any(d.iterdir()) for s in SOURCES if (inbox / s).is_dir() for d in [inbox / s])


def process(conn, landing_root: Path, inbox: Path | None = None, log=print) -> int:
    """Import every queued export. Returns how many were handled."""
    inbox = inbox or root()
    done = 0
    for source in SOURCES:
        base = inbox / source
        for folder in sorted(base.iterdir()) if base.is_dir() else []:
            files = [f for f in folder.iterdir() if f.is_file()] if folder.is_dir() else []
            if not files:
                shutil.rmtree(folder, ignore_errors=True)
                continue
            f, sha16 = files[0], folder.name
            try:
                totals = ingest.run(conn, source, f, landing_root, log=lambda *a: None)
            except Exception as e:  # noqa: BLE001  (one bad export must not stop the queue)
                conn.rollback()
                failed = inbox / "failed" / sha16
                failed.parent.mkdir(parents=True, exist_ok=True)
                shutil.rmtree(failed, ignore_errors=True)
                os.replace(folder, failed)
                _write_status(inbox, sha16, name=f.name, source=source, state="failed", error=type(e).__name__)
                log(f"inbox {source} {sha16}: failed ({type(e).__name__})")
            else:
                shutil.rmtree(folder)  # the original is in the landing zone now
                _write_status(inbox, sha16, name=f.name, source=source, state="imported", totals=dict(totals))
                log(f"inbox {source} {sha16}: imported")
            done += 1
    return done


def recent(inbox: Path | None = None, limit: int = 20) -> list[dict]:
    """Queued and finished uploads, newest first, for the upload page."""
    inbox = inbox or root()
    rows = []
    for source in SOURCES:
        base = inbox / source
        for folder in base.iterdir() if base.is_dir() else []:
            for f in folder.iterdir():
                rows.append({"sha16": folder.name, "name": f.name, "source": source, "state": "queued",
                             "at": dt.datetime.fromtimestamp(f.stat().st_mtime, dt.timezone.utc).isoformat()})
    status = inbox / "status"
    for s in status.glob("*.json") if status.is_dir() else []:
        try:
            rows.append(json.loads(s.read_text()))
        except (OSError, ValueError):
            continue
    rows.sort(key=lambda r: r.get("at", ""), reverse=True)
    return rows[:limit]
