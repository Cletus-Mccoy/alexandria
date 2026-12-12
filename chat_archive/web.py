"""Web UI: browse and search the archive in a browser. Server-rendered, no JavaScript.

Reading is all it does with the database. The one write is the upload page: an export zip (ChatGPT or claude.ai)
is stored in the inbox (see inbox.py) and the importer ingests it; the web UI never parses an export itself.

It shows what the database holds, which is masked text only, so a pasted key never reaches a page.
Login: HTTP basic auth when CHAT_ARCHIVE_WEB_USER and CHAT_ARCHIVE_WEB_PASSWORD_FILE are set (the password is read
from a file, never from the environment). Without them the UI refuses to start on anything but loopback.
Conversations with a hidden tag prefix (default client:) stay out of lists until "show hidden" is ticked.
"""
from __future__ import annotations

import base64
import datetime as dt
import hmac
import os
from urllib.parse import urlencode

import uvicorn
from jinja2 import DictLoader, Environment, select_autoescape
from markdown_it import MarkdownIt
from markupsafe import Markup, escape
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import HTMLResponse, PlainTextResponse, Response
from starlette.routing import Route

from . import db, inbox
from .model import KINDS, TEXT
from .tags import hidden_prefixes

DSN = os.environ.get("CHAT_ARCHIVE_DSN", "")
PAGE = 50
MESSAGES_PAGE = 200
MARKS = ("", "")  # private-use characters: cannot come from ts_headline input as markup
_md = MarkdownIt("commonmark", {"html": False, "linkify": False, "breaks": True})

CSS = """
:root{--fg:#1d1d1f;--mute:#6e6e73;--line:#e5e5ea;--bg:#fff;--soft:#f5f5f7;--acc:#0a66c2;--hl:#fff3b0}
@media(prefers-color-scheme:dark){:root{--fg:#f2f2f7;--mute:#a1a1a6;--line:#3a3a3c;--bg:#1c1c1e;--soft:#2c2c2e;--acc:#64a8ff;--hl:#5c4d00}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.55 system-ui,sans-serif}
main{max-width:1100px;margin:0 auto;padding:1.5rem 2rem 4rem}a{color:var(--acc);text-decoration:none}a:hover{text-decoration:underline}
header{display:flex;align-items:baseline;gap:1.5rem;border-bottom:1px solid var(--line);padding-bottom:.8rem;margin-bottom:1rem}
header h1{font-size:1.3rem;margin:0}header .stats{color:var(--mute);font-size:.85rem;flex:1}header nav a{font-size:.9rem}
form.filters{display:flex;flex-wrap:wrap;gap:.6rem;align-items:center;margin-bottom:1rem}
form.filters input[type=search]{flex:1 1 22rem;padding:.5rem .7rem;font-size:1rem;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--fg)}
form.filters select,form.filters input[type=date]{padding:.4rem;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--fg)}
form.filters label{color:var(--mute);font-size:.85rem}button{padding:.45rem 1rem;border:0;border-radius:6px;background:var(--acc);color:#fff;font-size:.95rem;cursor:pointer}
table{width:100%;border-collapse:collapse}td,th{text-align:left;padding:.45rem .5rem;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--mute);font-weight:500;font-size:.8rem}td.date{white-space:nowrap;color:var(--mute);font-size:.85rem;width:7.5rem}
td.src{width:7rem}.src span{font-size:.75rem;padding:.1rem .45rem;border-radius:4px;background:var(--soft)}
.snippet{color:var(--mute);font-size:.88rem;margin-top:.2rem}mark{background:var(--hl);color:inherit;padding:0 .1rem}
.tag{font-size:.72rem;color:var(--mute);border:1px solid var(--line);border-radius:4px;padding:0 .35rem;margin-left:.3rem}
.pager{display:flex;gap:1rem;justify-content:center;margin-top:1.2rem}.empty{color:var(--mute);text-align:center;padding:3rem}
.meta{color:var(--mute);font-size:.85rem;margin:-.4rem 0 1rem}.msg{border-left:3px solid var(--line);padding:.3rem 0 .3rem 1rem;margin:0 0 1.1rem}
.msg.user{border-color:var(--acc)}.msg .who{font-size:.78rem;color:var(--mute);margin-bottom:.2rem}
.msg .body p{margin:.35rem 0}.msg pre{background:var(--soft);padding:.7rem;border-radius:6px;overflow-x:auto;font-size:.85rem}
.msg code{font-size:.88em}details.msg summary{cursor:pointer;color:var(--mute);font-size:.85rem}details.msg[open] summary{margin-bottom:.3rem}
form.upload{display:flex;gap:.8rem;align-items:center;margin:1rem 0 1.5rem}.note{color:var(--mute);font-size:.88rem}
.result{padding:.6rem .9rem;border-radius:6px;background:var(--soft);margin-bottom:1rem}.state-failed,.state-rejected{color:#c0392b}
"""

# Tab icon: a temple pediment with columns around an A, blue to purple on navy (the Alexandria logo motif), drawn inline so it
# needs no file or dependency.
FAVICON = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
    '<stop offset="0" stop-color="#22d3ee"/><stop offset="1" stop-color="#a855f7"/></linearGradient></defs>'
    '<rect width="32" height="32" rx="7" fill="#0d1226"/>'
    '<g fill="none" stroke="url(#g)" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">'
    '<path d="M4 12L16 4.5 28 12z"/><path d="M8 15v9.5M24 15v9.5M11.5 24.5L16 14l4.5 10.5M13.3 20.5h5.4M5 27.5h22"/></g></svg>'
)

TEMPLATES = {
    "base.html": """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{% block title %}Chat archive{% endblock %}</title>
<link rel="icon" href="/favicon.svg" type="image/svg+xml"><link rel="stylesheet" href="/app.css"></head><body><main>
<header><h1><a href="/">Chat archive</a></h1><span class="stats">{% for s in stats %}{{ s.source }} {{ s.conversations }}{% if not loop.last %} · {% endif %}{% endfor %}</span><nav><a href="/upload">Upload export</a></nav></header>
{% block body %}{% endblock %}</main></body></html>""",
    "index.html": """{% extends "base.html" %}{% block body %}
<form class="filters" method="get" action="/">
  <input type="search" name="q" value="{{ f.q }}" placeholder="Search: words, &quot;a phrase&quot;, -exclude, or" autofocus>
  <select name="source"><option value="">all sources</option>{% for s in stats %}<option{% if s.source == f.source %} selected{% endif %}>{{ s.source }}</option>{% endfor %}</select>
  <select name="tag"><option value="">any tag</option>{% for t in tags %}<option{% if t == f.tag %} selected{% endif %}>{{ t }}</option>{% endfor %}</select>
  <label>from <input type="date" name="since" value="{{ f.since }}"></label><label>to <input type="date" name="until" value="{{ f.until }}"></label>
  <label><input type="checkbox" name="tools" value="1"{% if f.tools %} checked{% endif %}> tool output</label>
  <label><input type="checkbox" name="hidden" value="1"{% if f.hidden %} checked{% endif %}> show hidden</label>
  <button>{% if f.q %}Search{% else %}Filter{% endif %}</button>
</form>
{% if rows %}<table><tr><th>Date</th><th>Source</th><th>Conversation</th><th>{% if f.q %}Hits{% else %}Messages{% endif %}</th></tr>
{% for r in rows %}<tr><td class="date">{{ r.created_at|day }}</td><td class="src"><span>{{ r.source }}</span></td>
<td><a href="/c/{{ r.id }}{{ convq }}">{{ r.title or "(untitled)" }}</a>{% for t in r.tags %}<span class="tag">{{ t }}</span>{% endfor %}
{% if r.snippet %}<div class="snippet">{{ r.snippet|snippet }}</div>{% endif %}</td>
<td>{{ r.hits if f.q else r.message_count }}</td></tr>{% endfor %}</table>
<div class="pager">{% if prev %}<a href="{{ prev }}">← newer</a>{% endif %}{% if next %}<a href="{{ next }}">more →</a>{% endif %}</div>
{% else %}<p class="empty">Nothing found.</p>{% endif %}
{% endblock %}""",
    "conversation.html": """{% extends "base.html" %}{% block title %}{{ c.title or "Conversation" }}{% endblock %}{% block body %}
<h2>{{ c.title or "(untitled)" }}</h2>
<p class="meta">{{ c.source }} · {{ c.created_at|day }}{% if c.model %} · {{ c.model }}{% endif %}{% if c.project %} · {{ c.project }}{% endif %}
 · {{ c.message_count }} messages{% if c.secrets_masked %} · {{ c.secrets_masked }} secrets masked{% endif %}{% for t in c.tags %}<span class="tag">{{ t }}</span>{% endfor %}
 · {% if f.tools %}<a href="{{ toggle }}">hide tool output</a>{% else %}<a href="{{ toggle }}">show tool output</a>{% endif %}</p>
{% for m in c.messages %}{% if m.kind == "text" %}
<div class="msg {{ m.role }}"><div class="who">{{ m.role }}{% if m.name %} · {{ m.name }}{% endif %}{% if m.created_at %} · {{ m.created_at|minute }}{% endif %}</div><div class="body">{{ m.text|md }}</div></div>
{% else %}<details class="msg {{ m.role }}"><summary>{{ m.kind|replace("_", " ") }}{% if m.name %} · {{ m.name }}{% endif %}{% if m.created_at %} · {{ m.created_at|minute }}{% endif %}</summary><div class="body">{{ m.text|md }}</div></details>{% endif %}
{% endfor %}
<div class="pager">{% if prev %}<a href="{{ prev }}">← earlier</a>{% endif %}{% if next %}<a href="{{ next }}">later →</a>{% endif %}</div>
{% endblock %}""",
    "upload.html": """{% extends "base.html" %}{% block title %}Upload export{% endblock %}{% block body %}
<h2>Upload an export</h2>
<p class="note">A ChatGPT export (Settings, Data controls, Export) or a claude.ai export (Settings, Privacy, Export data),
the zip as it came. The source is recognised from the file. An export that is already in the archive is refused, and
from a newer export of the same account only new and changed conversations are added.</p>
{% if result %}<p class="result state-{{ result.state }}">{{ result.state }}{% if result.source %} · {{ result.source }}{% endif %}: {{ result.detail }}</p>{% endif %}
<form class="upload" method="post" action="/upload" enctype="multipart/form-data">
  <input type="file" name="export" accept=".zip,.json" required><button>Upload</button>
</form>
{% if rows %}<table><tr><th>When</th><th>Source</th><th>File</th><th>State</th><th>Conversations</th></tr>
{% for r in rows %}<tr><td class="date">{{ r.at[:16]|replace("T", " ") }}</td><td class="src"><span>{{ r.source }}</span></td><td>{{ r.name }}</td>
<td class="state-{{ r.state }}">{{ r.state }}</td><td class="note">{% if r.totals %}{% for k, v in r.totals|dictsort %}{% if k.startswith("conversations ") %}{{ k[14:] }} {{ v }} {% endif %}{% endfor %}{% elif r.error %}{{ r.error }}{% endif %}</td></tr>{% endfor %}</table>
<p class="note">Queued uploads are imported within a minute; reload to see the result.</p>{% endif %}
{% endblock %}""",
}


def _day(v) -> str:
    return v.strftime("%Y-%m-%d") if isinstance(v, dt.datetime) else ""


def _minute(v) -> str:
    return v.strftime("%Y-%m-%d %H:%M") if isinstance(v, dt.datetime) else ""


def _snippet(text: str) -> Markup:
    """Escape the stored text, then turn only our own markers into <mark>."""
    safe = str(escape(text or "")).replace("\n", " ")
    return Markup(safe.replace(MARKS[0], "<mark>").replace(MARKS[1], "</mark>"))


def _md_render(text: str) -> Markup:
    return Markup(_md.render(text or ""))  # html disabled: raw tags in a message render as text


env = Environment(loader=DictLoader(TEMPLATES), autoescape=select_autoescape(default=True))
env.filters.update(day=_day, minute=_minute, snippet=_snippet, md=_md_render)

HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'self'; img-src 'self' data:; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def _page(name: str, status: int = 200, **ctx) -> HTMLResponse:
    return HTMLResponse(env.get_template(name).render(**ctx), status_code=status, headers=HEADERS)


def _date(value: str):
    try:
        return dt.datetime.fromisoformat(value).replace(tzinfo=dt.timezone.utc) if value else None
    except ValueError:
        return None


def _filters(request: Request) -> dict:
    q = request.query_params
    return {"q": q.get("q", "").strip()[:500], "source": q.get("source", ""), "tag": q.get("tag", ""),
            "since": q.get("since", ""), "until": q.get("until", ""), "tools": q.get("tools") == "1",
            "hidden": q.get("hidden") == "1"}


def _int(value: str | None, default: int = 0) -> int:
    try:
        return max(0, int(value or default))
    except ValueError:
        return default


def _qs(f: dict, **extra) -> str:
    params = {k: ("1" if v is True else v) for k, v in {**f, **extra}.items() if v not in ("", False, None, 0)}
    return "?" + urlencode(params) if params else ""


async def index(request: Request) -> Response:
    f = _filters(request)
    page = _int(request.query_params.get("page"))
    hide = () if f["hidden"] else hidden_prefixes()
    until = _date(f["until"])
    if until:
        until += dt.timedelta(days=1)  # the "to" date is inclusive
    with db.connect(DSN) as conn:
        common = dict(source=f["source"] or None, tag=f["tag"] or None, since=_date(f["since"]), until=until,
                      hide_prefixes=hide, offset=page * PAGE, limit=PAGE + 1)
        if f["q"]:
            rows = db.search(conn, f["q"], kinds=KINDS if f["tools"] else (TEXT,), marks=MARKS, **common)
        else:
            rows = db.list_conversations(conn, **common)
        stats, tags = db.stats(conn), db.tags_in_use(conn)
    more = len(rows) > PAGE
    keep = {k: f[k] for k in ("tools", "hidden")}
    return _page("index.html", f=f, rows=rows[:PAGE], stats=stats, tags=tags, convq=_qs(keep),
                 prev=_qs(f, page=page - 1) or "/" if page else None, next=_qs(f, page=page + 1) if more else None)


async def conversation(request: Request) -> Response:
    f = _filters(request)
    cid = _int(request.path_params["cid"])
    page = _int(request.query_params.get("page"))
    with db.connect(DSN) as conn:
        c = db.get_conversation(conn, cid, offset=page * MESSAGES_PAGE, limit=MESSAGES_PAGE + 1,
                                kinds=None if f["tools"] else (TEXT,),
                                hide_prefixes=() if f["hidden"] else hidden_prefixes())
        stats = db.stats(conn)
    if not c:
        return _page("index.html", f=f, rows=[], stats=stats, tags=[], convq="", prev=None, next=None)
    more = len(c["messages"]) > MESSAGES_PAGE
    c["messages"] = c["messages"][:MESSAGES_PAGE]
    keep = {"tools": f["tools"], "hidden": f["hidden"]}
    base = f"/c/{cid}"
    return _page("conversation.html", c=c, f=f, stats=stats,
                 toggle=base + _qs({**keep, "tools": not f["tools"]}),
                 prev=base + _qs(keep, page=page - 1) if page else None,
                 next=base + _qs(keep, page=page + 1) if more else None)


def _same_origin(request: Request) -> bool:
    """Refuse cross-site form posts: the browser sends basic-auth credentials along with them."""
    if request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
        return False
    origin = request.headers.get("origin")
    return origin is None or origin.split("://", 1)[-1] == request.headers.get("host", "")


def _chunks(fileobj, size: int = 1 << 20):
    while chunk := fileobj.read(size):
        yield chunk


async def upload(request: Request) -> Response:
    result = None
    if request.method == "POST":
        if not _same_origin(request):
            return PlainTextResponse("cross-site upload refused", status_code=403)
        form = await request.form(max_files=1, max_fields=2)
        try:
            f = form.get("export")
            if f is None or isinstance(f, str):
                result = inbox.Received("rejected", "no file chosen")
            else:
                result = await run_in_threadpool(inbox.receive, _chunks(f.file), f.filename or "", DSN)
        finally:
            await form.close()
    with db.connect(DSN) as conn:
        stats = db.stats(conn)
    rows = await run_in_threadpool(inbox.recent)
    status = 200 if result is None or result.state != "rejected" else 400
    return _page("upload.html", stats=stats, result=result, rows=rows, status=status)


async def css(request: Request) -> Response:
    return Response(CSS, media_type="text/css", headers={"Cache-Control": "max-age=3600"})


async def favicon(request: Request) -> Response:
    return Response(FAVICON, media_type="image/svg+xml", headers={"Cache-Control": "max-age=86400"})


async def healthz(request: Request) -> Response:
    return PlainTextResponse("ok")


def load_credentials() -> tuple[str, str] | None:
    user = os.environ.get("CHAT_ARCHIVE_WEB_USER", "")
    path = os.environ.get("CHAT_ARCHIVE_WEB_PASSWORD_FILE", "")
    if not (user and path):
        return None
    with open(path, encoding="utf-8") as f:
        password = f.read().strip()
    if not password:
        raise SystemExit("chat-archive web: the password file is empty")
    return user, password


class BasicAuth(BaseHTTPMiddleware):
    """Every route except /healthz needs the user and password. Compared in constant time."""

    def __init__(self, app, credentials: tuple[str, str] | None):
        super().__init__(app)
        self.expected = None
        if credentials:
            self.expected = base64.b64encode(f"{credentials[0]}:{credentials[1]}".encode()).decode()

    async def dispatch(self, request: Request, call_next):
        if self.expected is None or request.url.path == "/healthz":
            return await call_next(request)
        header = request.headers.get("authorization", "")
        scheme, _, token = header.partition(" ")
        if scheme.lower() == "basic" and hmac.compare_digest(token.strip().encode(), self.expected.encode()):
            return await call_next(request)
        return PlainTextResponse("login required", status_code=401,
                                 headers={"WWW-Authenticate": 'Basic realm="chat-archive", charset="UTF-8"'})


ROUTES = [Route("/", index), Route("/c/{cid:int}", conversation), Route("/upload", upload, methods=["GET", "POST"]), Route("/app.css", css),
          Route("/favicon.svg", favicon), Route("/favicon.ico", favicon), Route("/healthz", healthz)]


def make_app(credentials: tuple[str, str] | None = None) -> Starlette:
    return Starlette(routes=ROUTES, middleware=[Middleware(BasicAuth, credentials=credentials)])


app = make_app()  # no login: tests and loopback use


def serve(host: str = "0.0.0.0", port: int = 8080) -> None:
    credentials = load_credentials()
    if credentials is None and host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("chat-archive web: set CHAT_ARCHIVE_WEB_USER and CHAT_ARCHIVE_WEB_PASSWORD_FILE, "
                         "or listen on 127.0.0.1 only")
    uvicorn.run(make_app(credentials), host=host, port=port, log_level="warning", proxy_headers=True,
                server_header=False)
