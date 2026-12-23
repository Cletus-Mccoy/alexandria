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
        live_key = _live_key(imp, path, f)
        try:
            # A live file (Claude Code, Codex transcripts on a network share) with the size and mtime of its last
            # successful import is skipped without being opened: a stat is cheap, reading gigabytes every run is not.
            # Snapshotted databases are left out: their WAL can change while the main file's size and mtime do not.
            stat = None
            if live_key and not snapshot:
                st = f.stat()
                stat = (st.st_size, st.st_mtime_ns)
                if not force and db.file_stat_unchanged(conn, source, live_key, *stat):
                    totals[UNCHANGED] += 1
                    continue
            with (snapshot(f) if snapshot else nullcontext(f)) as content:
                _ingest_file(conn, imp, source, f, content, landing_root, rules, totals, force, live_key, stat)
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
UNCHANGED = "files unchanged"


def _live_key(imp, path: Path, f: Path) -> str | None:
    if imp.LANDING_MODE != "latest":
        return None
    return str(f.relative_to(path)) if path.is_dir() else f.name


def _ingest_file(conn, imp, source, f, content, landing_root, rules, totals, force, live_key, stat) -> None:
    """stat: (size, mtime_ns) of a live file taken before it was read; stored so the next run can skip it.

    Taken before reading, so a file that grows while it is read has a different stat next run and is read again.
    A changed file is always read whole: a transcript's conversations are rebuilt from the full file and replace
    the stored ones, so new lines are imported exactly once."""
    digest = None
    if live_key and not force:
        digest = landing.sha256_of(content)
        if db.file_unchanged(conn, source, live_key, digest):
            if stat:
                db.record_stat(conn, source, live_key, *stat)  # touched but identical: skip it by stat next time
                conn.commit()
            totals[UNCHANGED] += 1
            return
    landed = landing.store(content, source, imp.LANDING_MODE, landing_root, live_key=live_key, digest=digest)
    file_id = db.record_file(conn, source, f.name, live_key, landed, imp.LANDING_MODE)
    if live_key and stat:
        db.record_stat(conn, source, live_key, *stat)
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
