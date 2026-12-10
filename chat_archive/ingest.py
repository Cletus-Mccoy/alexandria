"""Import pipeline: land the original, parse, mask secrets, tag, store."""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from . import db, landing
from .importers import IMPORTERS
from .secrets import mask
from .tags import load_rules, tag_conversation


def run(conn, source: str, path: Path, landing_root: Path, *, force: bool = False, log=print) -> Counter:
    imp = IMPORTERS[source]
    rules = load_rules()
    totals: Counter = Counter()
    for f in imp.files(path):
        live_key = str(f.relative_to(path)) if imp.LANDING_MODE == "latest" and path.is_dir() else (f.name if imp.LANDING_MODE == "latest" else None)
        if live_key and not force:
            digest = landing.sha256_of(f)
            if db.file_unchanged(conn, source, live_key, digest):
                totals["files unchanged"] += 1
                continue
        landed = landing.store(f, source, imp.LANDING_MODE, landing_root, live_key=live_key)
        file_id = db.record_file(conn, source, f.name, live_key, landed, imp.LANDING_MODE)
        totals["files landed" if landed.stored else "files already landed"] += 1
        for conv in imp.parse(f):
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
    return totals
