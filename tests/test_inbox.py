"""Upload inbox: source detection, dedup and the importer hand-off. Synthetic exports only."""
import json
import zipfile

import pytest
from starlette.testclient import TestClient

from chat_archive import inbox, web

from .test_db import DSN, conn  # noqa: F401  (fixture)
from .test_importers import chatgpt_export

needs_db = pytest.mark.skipif(not DSN, reason="CHAT_ARCHIVE_TEST_DSN not set")


def claude_ai_export(tmp_path):
    data = [{"uuid": "ca-1", "name": "Planning", "created_at": "2024-10-01T10:00:00Z", "updated_at": "2024-10-01T11:00:00Z",
             "chat_messages": [{"uuid": "m1", "sender": "human", "content": [{"type": "text", "text": "hello inbox"}],
                                "created_at": "2024-10-01T10:00:00Z"}]}]
    z = tmp_path / "claude-export.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("conversations.json", json.dumps(data))
        f.writestr("projects.json", "[]")
    return z


def _chunks(path):
    return [path.read_bytes()]


def test_detects_the_source_from_the_zip(tmp_path):
    assert inbox.detect_source(chatgpt_export(tmp_path)) == "chatgpt"
    assert inbox.detect_source(claude_ai_export(tmp_path)) == "claude-ai"
    other = tmp_path / "other.zip"
    with zipfile.ZipFile(other, "w") as f:
        f.writestr("notes.txt", "nothing here")
    assert inbox.detect_source(other) is None
    junk = tmp_path / "junk.zip"
    junk.write_bytes(b"not a zip")
    assert inbox.detect_source(junk) is None


def test_receive_queues_once_and_refuses_a_second_copy(tmp_path):
    box = tmp_path / "inbox"
    export = chatgpt_export(tmp_path)
    first = inbox.receive(_chunks(export), "../../evil name.zip", None, box)
    assert first.state == "queued" and first.source == "chatgpt"
    [queued] = list((box / "chatgpt" / first.sha16).iterdir())
    assert queued.name == "evil_name.zip"  # no path from the client survives
    assert inbox.receive(_chunks(export), "again.zip", None, box).state == "duplicate"
    assert inbox.pending(box)
    assert not list((box / ".tmp").iterdir())


def test_receive_rejects_unknown_empty_and_oversized_files(tmp_path, monkeypatch):
    box = tmp_path / "inbox"
    assert inbox.receive([b"hello"], "x.zip", None, box).state == "rejected"
    assert inbox.receive([], "x.zip", None, box).state == "rejected"
    monkeypatch.setenv("CHAT_ARCHIVE_UPLOAD_MAX_MB", "1")
    assert inbox.receive([b"x" * (1 << 20), b"x"], "big.zip", None, box).state == "rejected"
    assert not inbox.pending(box) and not list((box / ".tmp").iterdir())


@needs_db
def test_process_imports_then_refuses_the_same_export(conn, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CHAT_ARCHIVE_TAG_RULES", str(tmp_path / "none.yml"))
    box, landing = tmp_path / "inbox", tmp_path / "landing"
    export = claude_ai_export(tmp_path)
    got = inbox.receive(_chunks(export), export.name, DSN, box)
    assert got.state == "queued"
    assert inbox.process(conn, landing, box, log=lambda *a: None) == 1
    assert not inbox.pending(box)
    [row] = inbox.recent(box)
    assert row["state"] == "imported" and row["totals"]["conversations new"] == 1
    assert inbox.receive(_chunks(export), export.name, DSN, box).state == "duplicate"


@needs_db
def test_upload_page_queues_an_export_and_refuses_cross_site_posts(conn, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CHAT_ARCHIVE_INBOX", str(tmp_path / "inbox"))
    monkeypatch.setattr(web, "DSN", DSN)
    client = TestClient(web.app)
    assert "Upload an export" in client.get("/upload").text
    export = chatgpt_export(tmp_path)
    files = {"export": ("export.zip", export.read_bytes(), "application/zip")}
    r = client.post("/upload", files=files)
    assert r.status_code == 200 and "queued" in r.text and "chatgpt" in r.text
    assert client.post("/upload", files=files, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.post("/upload", files=files, headers={"Origin": "https://evil.example"}).status_code == 403
    bad = {"export": ("x.zip", b"nope", "application/zip")}
    assert client.post("/upload", files=bad).status_code == 400
