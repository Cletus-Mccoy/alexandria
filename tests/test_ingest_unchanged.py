"""Live transcripts whose size and mtime did not change are skipped without being opened (card 1613).

Runs against an in-memory stand-in for the database, and against a real Postgres when CHAT_ARCHIVE_TEST_DSN is set.
"""
import builtins
import json
import os
from collections import Counter
from pathlib import Path

import pytest

from chat_archive import db, ingest

DSN = os.environ.get("CHAT_ARCHIVE_TEST_DSN")


class FakeDb:
    """The parts of chat_archive.db the pipeline uses, with the same semantics, kept in dicts."""

    def __init__(self):
        self.files: dict[tuple, dict] = {}
        self.convs: dict[tuple, dict] = {}

    def commit(self):
        pass

    def rollback(self):
        pass

    def file_unchanged(self, conn, source, live_key, sha256):
        return self.files.get((source, live_key), {}).get("sha256") == sha256

    def file_stat_unchanged(self, conn, source, live_key, size, mtime_ns):
        row = self.files.get((source, live_key), {})
        return row.get("src_size") == size and row.get("src_mtime_ns") == mtime_ns

    def record_stat(self, conn, source, live_key, size, mtime_ns):
        if (source, live_key) in self.files:
            self.files[(source, live_key)].update(src_size=size, src_mtime_ns=mtime_ns)

    def record_file(self, conn, source, original_name, live_key, landed, mode):
        row = self.files.setdefault((source, live_key), {"id": len(self.files) + 1})
        row["sha256"] = landed.sha256
        return row["id"]

    def upsert(self, conn, conv, file_id, tags, secrets_masked):
        key = (conv.source, conv.external_id)
        row = self.convs.get(key)
        if row and len(row["messages"]) == len(conv.messages) and row["updated_at"] == conv.updated_at:
            return "same"
        self.convs[key] = {"updated_at": conv.updated_at, "messages": [m.external_id for m in conv.messages]}
        return "updated" if row else "new"

    def messages(self):
        return [(k[1], m) for k, row in self.convs.items() for m in row["messages"]]


@pytest.fixture(params=["fake", pytest.param("postgres", marks=pytest.mark.skipif(not DSN, reason="CHAT_ARCHIVE_TEST_DSN not set"))])
def store(request, monkeypatch):
    if request.param == "fake":
        fake = FakeDb()
        for name in ("file_unchanged", "file_stat_unchanged", "record_stat", "record_file", "upsert"):
            monkeypatch.setattr(db, name, getattr(fake, name))
        yield fake, fake.messages
        return
    with db.connect(DSN) as c:
        with c.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS messages, conversations, files CASCADE")
        c.commit()
        db.migrate(c)

        def messages():
            with c.cursor() as cur:
                cur.execute("SELECT c.external_id AS conv, m.external_id AS msg FROM messages m "
                            "JOIN conversations c ON c.id = m.conversation_id")
                return [(r["conv"], r["msg"]) for r in cur.fetchall()]
        yield c, messages


def _line(session, i):
    return json.dumps({"type": "user", "sessionId": session, "uuid": f"{session}-u{i}",
                       "timestamp": f"2026-12-01T10:00:{i:02d}Z", "message": {"role": "user", "content": f"synthetic {i}"}})


@pytest.fixture()
def transcripts(tmp_path, monkeypatch):
    monkeypatch.delenv("CHAT_ARCHIVE_TAG_RULES", raising=False)
    src = tmp_path / "projects"
    (src / "proj").mkdir(parents=True)
    for s in ("s1", "s2", "s3"):
        (src / "proj" / f"{s}.jsonl").write_text("\n".join(_line(s, i) for i in range(2)) + "\n")
    opened: Counter = Counter()
    real_open = builtins.open

    def counting_open(file, *a, **kw):
        if isinstance(file, (str, os.PathLike)) and Path(file).is_relative_to(src):
            opened[Path(file).name] += 1
        return real_open(file, *a, **kw)

    monkeypatch.setattr(builtins, "open", counting_open)
    return src, tmp_path / "landing", opened


def _run(conn, src, landing_root, opened):
    opened.clear()
    return ingest.run(conn, "claude-code", src, landing_root, skip_unreadable=True, log=lambda *a: None)


def test_unchanged_files_are_not_opened(store, transcripts):
    conn, messages = store
    src, landing_root, opened = transcripts

    first = _run(conn, src, landing_root, opened)
    assert first["conversations new"] == 3 and first["messages"] == 6
    assert set(opened) == {"s1.jsonl", "s2.jsonl", "s3.jsonl"}

    second = _run(conn, src, landing_root, opened)
    assert not opened  # nothing read: size and mtime match the last import
    assert second[ingest.UNCHANGED] == 3 and second["messages"] == 0

    # A touched file (new mtime, same size and content) is read once, found identical, then skipped again.
    f2 = src / "proj" / "s2.jsonl"
    st = f2.stat()
    os.utime(f2, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    touched = _run(conn, src, landing_root, opened)
    assert set(opened) == {"s2.jsonl"} and touched[ingest.UNCHANGED] == 3 and touched["messages"] == 0
    _run(conn, src, landing_root, opened)
    assert not opened

    # An appended file is read and its new line imported exactly once.
    f3 = src / "proj" / "s3.jsonl"
    with f3.open("a") as fh:
        fh.write(_line("s3", 2) + "\n")
    grown = _run(conn, src, landing_root, opened)
    assert set(opened) == {"s3.jsonl"}
    assert grown["conversations updated"] == 1 and grown[ingest.UNCHANGED] == 2
    _run(conn, src, landing_root, opened)
    assert not opened

    msgs = messages()
    assert len(msgs) == len(set(msgs)) == 7  # no duplicates
    assert sorted(m for c, m in msgs if c == "s3") == ["s3-u0:0", "s3-u1:0", "s3-u2:0"]


def _forget_stats(conn):
    if isinstance(conn, FakeDb):
        for row in conn.files.values():
            row.pop("src_size", None)
            row.pop("src_mtime_ns", None)
        return
    with conn.cursor() as cur:
        cur.execute("UPDATE files SET src_size = NULL, src_mtime_ns = NULL")
    conn.commit()


def test_force_and_missing_state_read_everything(store, transcripts):
    conn, _ = store
    src, landing_root, opened = transcripts
    _run(conn, src, landing_root, opened)
    _forget_stats(conn)  # rows imported before the migration have no size and mtime: those files are read
    old_rows = _run(conn, src, landing_root, opened)
    assert len(opened) == 3 and old_rows[ingest.UNCHANGED] == 3 and old_rows["messages"] == 0
    _run(conn, src, landing_root, opened)
    assert not opened
    opened.clear()
    ingest.run(conn, "claude-code", src, landing_root, force=True, log=lambda *a: None)
    assert len(opened) == 3
    # Same size, mtime changed and content changed (a rewrite in place) must be read and imported.
    f1 = src / "proj" / "s1.jsonl"
    st = f1.stat()
    f1.write_text(f1.read_text().replace("synthetic 1", "synthetic X"))
    os.utime(f1, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    assert f1.stat().st_size == st.st_size
    changed = _run(conn, src, landing_root, opened)
    assert set(opened) == {"s1.jsonl"} and changed["files landed"] == 1
