"""Retagging stored conversations and the MCP limit on hidden tags. Needs CHAT_ARCHIVE_TEST_DSN."""
import pyrage
import pytest

from chat_archive import cli, ingest, mcp_server

from .test_db import DSN, conn  # noqa: F401
from .test_importers import chatgpt_export

pytestmark = pytest.mark.skipif(not DSN, reason="CHAT_ARCHIVE_TEST_DSN not set")


@pytest.fixture()
def archive(conn, tmp_path, monkeypatch):  # noqa: F811
    """One conversation, imported before any rule existed."""
    rules = tmp_path / "rules.yml"
    rules.write_text("{}\n")
    monkeypatch.setenv("CHAT_ARCHIVE_TAG_RULES", str(rules))
    monkeypatch.delenv("CHAT_ARCHIVE_LANDING_RECIPIENTS", raising=False)
    monkeypatch.setattr(mcp_server, "DSN", DSN)
    ingest.run(conn, "chatgpt", chatgpt_export(tmp_path), tmp_path / "landing", log=lambda *a: None)
    return rules


def _hits(**kw):
    return mcp_server.search_conversations("dockerfile", **kw)["results"]


def test_retag_applies_new_rules_to_stored_conversations(archive, capsys):
    assert len(_hits()) == 1
    archive.write_text("client:acme:\n  any: [docker]\n")
    assert cli.main(["--dsn", DSN, "retag"]) == 0
    assert capsys.readouterr().out.split() == ["conversations", "checked", "1", "conversations", "retagged", "1"]
    assert _hits() == []
    cli.main(["--dsn", DSN, "retag"])
    assert capsys.readouterr().out.split()[-1] == "0"


def test_retag_refuses_a_missing_rules_file(archive):
    archive.unlink()
    assert cli.main(["--dsn", DSN, "retag"]) == 2


def test_mcp_callers_only_reach_the_hidden_tags_they_may_name(archive, monkeypatch):
    archive.write_text("client:acme:\n  any: [docker]\ntopic:containers:\n  any: [docker]\n")
    cli.main(["--dsn", DSN, "retag"])
    monkeypatch.delenv("CHAT_ARCHIVE_MCP_HIDDEN_TAGS", raising=False)
    [hit] = _hits(include_tags=["client:acme"])

    def reachable():
        found = [_hits(include_tags=["client:acme"]), _hits(tag="client:acme"),
                 "messages" in mcp_server.get_conversation(hit["id"], include_tags=["client:acme"])]
        assert len({bool(f) for f in found}) == 1
        return bool(found[0])

    assert reachable()
    for allowed, expected in (("client:acme", True), ("client:other, client:acme", True), ("client:other", False), ("", False)):
        monkeypatch.setenv("CHAT_ARCHIVE_MCP_HIDDEN_TAGS", allowed)
        assert reachable() is expected, allowed
    assert _hits(tag="topic:containers") == []


def test_encrypt_landing_updates_the_recorded_path(archive, conn, tmp_path, monkeypatch, capsys):  # noqa: F811
    identity = pyrage.x25519.Identity.generate()
    key = tmp_path / "key.txt"
    key.write_text(f"{identity}\n")
    args = ["--dsn", DSN, "encrypt-landing", "--identity", str(key), "--landing", str(tmp_path / "landing")]
    assert cli.main(args) == 2  # no recipients configured
    monkeypatch.setenv("CHAT_ARCHIVE_LANDING_RECIPIENTS", str(identity.to_public()))
    assert cli.main(args) == 0
    with conn.cursor() as cur:
        cur.execute("SELECT landing_path FROM files")
        [row] = cur.fetchall()
    assert row["landing_path"].endswith(".gz.age") and (tmp_path / "landing" / row["landing_path"]).is_file()
    assert str(identity) not in capsys.readouterr().out
