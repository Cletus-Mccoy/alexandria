"""An unreadable file is skipped and retried next run instead of stopping the whole source. No database needed."""
import errno
import gzip
import types

import pytest

from chat_archive import ingest, landing


class FakeConn:
    def __init__(self):
        self.rollbacks = 0

    def rollback(self):
        self.rollbacks += 1


@pytest.fixture()
def fake_source(tmp_path, monkeypatch):
    files = [tmp_path / name for name in ("a.jsonl", "b.jsonl", "c.jsonl")]
    for f in files:
        f.write_text("{}\n")
    imp = types.SimpleNamespace(files=lambda path: files, LANDING_MODE="latest")
    monkeypatch.setitem(ingest.IMPORTERS, "fake", imp)
    monkeypatch.setattr(ingest, "load_rules", lambda: [])
    monkeypatch.setattr(ingest.db, "file_stat_unchanged", lambda *a: False)
    seen = []

    def fake_ingest(conn, imp, source, f, content, landing_root, rules, totals, force, live_key, stat):
        if f.name == "b.jsonl":
            raise OSError(errno.ESTALE, "Stale file handle")
        seen.append(f.name)
        totals["files landed"] += 1

    monkeypatch.setattr(ingest, "_ingest_file", fake_ingest)
    return tmp_path, seen


def test_unreadable_file_is_skipped_and_the_rest_imported(fake_source):
    path, seen = fake_source
    conn, lines = FakeConn(), []
    totals = ingest.run(conn, "fake", path, path / "landing", skip_unreadable=True, log=lines.append)
    assert seen == ["a.jsonl", "c.jsonl"]
    assert totals["files landed"] == 2 and totals[ingest.SKIPPED] == 1
    assert conn.rollbacks == 1  # the skipped file's partial work is dropped
    assert lines == ["skipped fake file b.jsonl: ESTALE, retried next run"]  # names and error codes only


def test_without_the_flag_an_unreadable_file_still_raises(fake_source):
    # The upload inbox relies on this: an unreadable export must fail and stay queued, not count as imported.
    path, _ = fake_source
    with pytest.raises(OSError):
        ingest.run(FakeConn(), "fake", path, path / "landing", log=lambda *a: None)


def test_a_failed_copy_leaves_no_partial_file_and_keeps_the_landed_one(tmp_path, monkeypatch):
    src = tmp_path / "live.jsonl"
    src.write_text("first\n")
    root = tmp_path / "landing"
    first = landing.store(src, "fake", "latest", root, live_key="live.jsonl")
    src.write_text("second\n")

    def broken_copy(fin, fout, length=0):
        fout.write(b"part")
        raise OSError(errno.ESTALE, "Stale file handle")

    monkeypatch.setattr(landing.shutil, "copyfileobj", broken_copy)
    with pytest.raises(OSError):
        landing.store(src, "fake", "latest", root, live_key="live.jsonl")
    assert not list(root.rglob("*.tmp"))
    assert gzip.decompress((root / first.landing_path).read_bytes()) == b"first\n"
