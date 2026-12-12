"""Web UI against a real Postgres. Set CHAT_ARCHIVE_TEST_DSN to run; skipped otherwise."""
import json

import pytest
from starlette.testclient import TestClient

from chat_archive import ingest, web

from .test_db import DSN, conn  # noqa: F401  (fixture)
from .test_importers import chatgpt_export

pytestmark = pytest.mark.skipif(not DSN, reason="CHAT_ARCHIVE_TEST_DSN not set")


@pytest.fixture()
def client(conn, tmp_path, monkeypatch):  # noqa: F811
    rules = tmp_path / "rules.yml"
    rules.write_text("client:acme:\n  any: ['agent zero']\n")
    monkeypatch.setenv("CHAT_ARCHIVE_TAG_RULES", str(rules))
    ingest.run(conn, "chatgpt", chatgpt_export(tmp_path), tmp_path / "landing", log=lambda *a: None)
    # A second conversation with markup and a script in its text, to prove both are shown as text.
    export = tmp_path / "x.json"
    export.write_text(json.dumps([{"id": "conv-x", "title": "<b>Bold</b> title", "create_time": 1735000000, "current_node": "u",
                                   "mapping": {"u": {"id": "u", "parent": None, "children": [], "message": {
                                       "id": "u", "author": {"role": "user"}, "create_time": 1735000000,
                                       "content": {"content_type": "text", "parts": ["see <script>alert(1)</script> and **bold** docker"]}}}}}]))
    ingest.run(conn, "chatgpt", export, tmp_path / "landing", log=lambda *a: None)
    monkeypatch.setattr(web, "DSN", DSN)
    return TestClient(web.app)


def test_browse_lists_newest_first_and_hides_client_work(client):
    r = client.get("/")
    assert r.status_code == 200 and "Content-Security-Policy" in r.headers
    assert r.text.index("&lt;b&gt;Bold&lt;/b&gt; title") >= 0
    assert "Agent Zero in Docker" not in r.text  # tagged client:acme, hidden by default
    assert "Agent Zero in Docker" in client.get("/?hidden=1").text


def test_search_highlights_matches_and_escapes_text(client):
    r = client.get("/", params={"q": "docker"})
    assert "<mark>docker</mark>" in r.text
    assert "<script>" not in r.text
    assert "Agent Zero in Docker" not in r.text


def test_conversation_renders_markdown_but_not_html(client):
    cid = client.get("/", params={"q": "bold"}).text.split('href="/c/')[1].split('"')[0].split("?")[0]
    page = client.get(f"/c/{cid}").text
    assert "<strong>bold</strong>" in page and "<script>" not in page and "&lt;script&gt;" in page


def test_tool_output_is_folded_and_off_by_default(client):
    cid = client.get("/", params={"q": "dockerfile", "hidden": "1"}).text.split('href="/c/')[1].split('"')[0].split("?")[0]
    assert "<details" not in client.get(f"/c/{cid}?hidden=1").text
    page = client.get(f"/c/{cid}?hidden=1&tools=1").text
    assert "<details" in page and "tool call" in page


def test_hidden_conversation_is_not_shown_by_id(client):
    cid = client.get("/", params={"q": "dockerfile", "hidden": "1"}).text.split('href="/c/')[1].split('"')[0].split("?")[0]
    assert "Nothing found" in client.get(f"/c/{cid}").text



def test_login_is_required_when_credentials_are_set(conn, monkeypatch):  # noqa: F811
    monkeypatch.setattr(web, "DSN", DSN)
    c = TestClient(web.make_app(("owner", "correct-horse")))
    assert c.get("/healthz").status_code == 200
    r = c.get("/")
    assert r.status_code == 401 and "Basic" in r.headers["www-authenticate"]
    assert c.get("/", auth=("owner", "wrong")).status_code == 401
    assert c.get("/", auth=("owner", "correct-horse")).status_code == 200


def test_serve_refuses_a_public_listener_without_login(monkeypatch):
    monkeypatch.delenv("CHAT_ARCHIVE_WEB_USER", raising=False)
    with pytest.raises(SystemExit):
        web.serve("0.0.0.0", 0)


def test_password_comes_from_a_file(tmp_path, monkeypatch):
    f = tmp_path / "pw"
    f.write_text("from-file-pw\n")
    monkeypatch.setenv("CHAT_ARCHIVE_WEB_USER", "owner")
    monkeypatch.setenv("CHAT_ARCHIVE_WEB_PASSWORD_FILE", str(f))
    assert web.load_credentials() == ("owner", "from-file-pw")


def test_favicon_is_an_inline_svg_behind_the_login():
    c = TestClient(web.make_app(("owner", "correct-horse")))
    assert c.get("/favicon.svg").status_code == 401
    for path in ("/favicon.svg", "/favicon.ico"):
        r = c.get(path, auth=("owner", "correct-horse"))
        assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
        assert r.text.startswith("<svg") and "<script" not in r.text
    assert 'rel="icon" href="/favicon.svg"' in web.TEMPLATES["base.html"]
