"""Import pipeline: land the original, parse, mask secrets, tag, store."""
from __future__ import annotations

import errno
from collections import Counter
from contextlib import nullcontext
from pathlib import Path

from . import db, landing
from .importers import IMPORTERS
from .secrets import mask
from .tags import load_rules, tag_conversation


def run(conn, source: str, path: Path, landing_root: Path, *, force: bool = False, skip_unreadable: bool = False,
        log=print) -> Counter:
    """skip_unreadable: count and skip a file that raises OSError instead of stopping (source folders, not uploads)."""
    imp = IMPORTERS[source]
    rules = load_rules()
    totals: Counter = Counter()
    snapshot = getattr(imp, "snapshot", None)  # live databases: land and parse a consistent copy, never the original
    for f in imp.files(path):
        try:
            with (snapshot(f) if snapshot else nullcontext(f)) as content:
                _ingest_file(conn, imp, source, path, f, content, landing_root, rules, totals, force)
        except OSError as e:
            if not skip_unreadable:
                raise
            # One unreadable file (a live transcript replaced while it is read over a network share, a permission
            # error) must not cost the rest of the source this round. Drop its partial work and retry it next run.
            conn.rollback()
            totals[SKIPPED] += 1
            log(f"skipped {source} file {f.name}: {errno.errorcode.get(e.errno, type(e).__name__)}, retried next run")
    return totals


SKIPPED = "files skipped (unreadable)"


def _ingest_file(conn, imp, source, path, f, content, landing_root, rules, totals, force) -> None:
    live_key = str(f.relative_to(path)) if imp.LANDING_MODE == "latest" and path.is_dir() else (f.name if imp.LANDING_MODE == "latest" else None)
    if live_key and not force:
        digest = landing.sha256_of(content)
        if db.file_unchanged(conn, source, live_key, digest):
            totals["files unchanged"] += 1
            return
    landed = landing.store(content, source, imp.LANDING_MODE, landing_root, live_key=live_key)
    file_id = db.record_file(conn, source, f.name, live_key, landed, imp.LANDING_MODE)
    totals["files landed" if landed.stored else "files already landed"] += 1
    convs = imp.parse(f, content) if content is not f else imp.parse(f)
    for conv in convs:
        found: list[str] = []
        for m in conv.messages:
            m.text, kinds = mask(m.text)
            found += kinds
        if conv.title:
            conv.title, kinds = mask(conv.title)
            found += kinds
        tags = tag_conversation(conv, rules)
        status = db.upsert(conn, conv, file_id, tags, len(found))
        totals[f"conversations {status}"] += 1
        totals["messages"] += len(conv.messages) if status != "same" else 0
        totals["secrets masked"] += len(found) if status != "same" else 0
        for t in tags:
            totals[f"tagged {t}"] += 1
    conn.commit()
