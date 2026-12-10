"""End to end against a real Postgres. Set CHAT_ARCHIVE_TEST_DSN to run; skipped otherwise."""
import gzip
import os

import pytest

from chat_archive import db, ingest

from .test_importers import chatgpt_export

DSN = os.environ.get("CHAT_ARCHIVE_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="CHAT_ARCHIVE_TEST_DSN not set")


@pytest.fixture()
def conn():
    with db.connect(DSN) as c:
        with c.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS messages, conversations, files CASCADE")
        c.commit()
        db.migrate(c)
        yield c


def test_import_search_and_reimport(conn, tmp_path, monkeypatch):
    rules = tmp_path / "rules.yml"
    rules.write_text("client:acme:\n  any: [docker]\n")
    monkeypatch.setenv("CHAT_ARCHIVE_TAG_RULES", str(rules))
    export = chatgpt_export(tmp_path)
    landing = tmp_path / "landing"

    totals = ingest.run(conn, "chatgpt", export, landing, log=lambda *a: None)
    assert totals["conversations new"] == 1 and totals["secrets masked"] == 1 and totals["tagged client:acme"] == 1

    # The original landed unchanged, compressed, under its hash.
    [landed] = list(landing.rglob("*.gz"))
    assert gzip.decompress(landed.read_bytes()) == export.read_bytes()

    # The database holds only masked text.
    with conn.cursor() as cur:
        cur.execute("SELECT string_agg(text, ' ') AS t FROM messages")
        assert "sk-proj-" not in cur.fetchone()["t"]

    # Client conversations are hidden unless asked for by tag.
    assert db.search(conn, "dockerfile", hide_prefixes=["client:"]) == []
    hits = db.search(conn, "dockerfile", hide_prefixes=["client:"], include_tags=["client:acme"])
    assert len(hits) == 1 and hits[0]["title"] == "Agent Zero in Docker"

    # Re-importing the same export changes nothing.
    again = ingest.run(conn, "chatgpt", export, landing, log=lambda *a: None)
    assert again["conversations same"] == 1 and again["files already landed"] == 1

    conv = db.get_conversation(conn, hits[0]["id"], include_tags=["client:acme"], hide_prefixes=["client:"])
    assert [m["seq"] for m in conv["messages"]] == [0, 1, 2, 3, 4]
    assert db.get_conversation(conn, hits[0]["id"], hide_prefixes=["client:"]) is None
