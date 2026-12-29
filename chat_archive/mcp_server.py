"""MCP server: search and read the archive. Read-only.

Register it in an owner-only tool group at the gateway: the archive holds a person's whole chat history.
Conversations with a hidden tag prefix (default client:) stay out of results unless the caller asks
for that tag by name, so client work does not drift into unrelated contexts.
"""
from __future__ import annotations

import datetime as dt
import os

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from . import db
from .model import KINDS, TEXT
from .tags import hidden_prefixes, is_hidden, mcp_may_ask

DSN = os.environ.get("CHAT_ARCHIVE_DSN", "")
MAX_LIMIT = 50

server = MCPServer(
    name="alexandria",
    instructions=(
        "Search the owner's archive of AI conversations; archive_stats lists the sources it holds and their date ranges. "
        "Use search_conversations with a few distinctive words (web-search syntax: quotes for phrases, - to exclude, or). "
        "Then read a hit with get_conversation. Secrets in the archive are masked. "
        "Client conversations are hidden unless you pass their tag in include_tags."
    ),
)


def _date(value: str | None):
    if not value:
        return None
    return dt.datetime.fromisoformat(value).replace(tzinfo=dt.timezone.utc) if len(value) == 10 else dt.datetime.fromisoformat(value)


def _askable(tags: list[str] | None) -> list[str]:
    return [t for t in tags or [] if mcp_may_ask(t)]


def _plain(row: dict) -> dict:
    return {k: (v.isoformat() if isinstance(v, dt.datetime) else (float(v) if k == "rank" else v)) for k, v in row.items()}


@server.tool(description="Full-text search over all archived conversations. Returns the best matching conversations, "
                         "each with its best snippet. Dates as YYYY-MM-DD.")
def search_conversations(query: str, source: str | None = None, since: str | None = None, until: str | None = None,
                         include_tool_output: bool = False, tag: str | None = None,
                         include_tags: list[str] | None = None, limit: int = 10) -> dict:
    if tag and is_hidden(tag) and not mcp_may_ask(tag):
        return {"results": []}
    kinds = KINDS if include_tool_output else (TEXT,)
    with db.connect(DSN) as conn:
        rows = db.search(conn, query, source=source, since=_date(since), until=_date(until), kinds=kinds, tag=tag,
                         hide_prefixes=hidden_prefixes(), include_tags=_askable(include_tags), limit=min(limit, MAX_LIMIT))
    return {"results": [_plain(r) for r in rows]}


@server.tool(description="Read one conversation by its id (from search_conversations), in pages of messages.")
def get_conversation(conversation_id: int, offset: int = 0, limit: int = 30, include_tool_output: bool = False,
                     include_tags: list[str] | None = None) -> dict:
    with db.connect(DSN) as conn:
        conv = db.get_conversation(conn, conversation_id, offset=offset, limit=min(limit, MAX_LIMIT),
                                   kinds=None if include_tool_output else (TEXT,),
                                   hide_prefixes=hidden_prefixes(), include_tags=_askable(include_tags))
    if not conv:
        return {"error": "not found, or hidden (pass its tag in include_tags)"}
    conv.pop("file_id", None)
    conv["messages"] = [_plain(m) for m in conv["messages"]]
    return _plain(conv)


@server.tool(description="What the archive holds: conversations and messages per source, with first and last dates.")
def archive_stats() -> dict:
    with db.connect(DSN) as conn:
        return {"sources": [_plain(r) for r in db.stats(conn)]}


def serve(host: str = "0.0.0.0", port: int = 8000) -> None:
    allowed = [h.strip() for h in os.environ.get("MCP_ALLOWED_HOSTS", f"localhost:{port},127.0.0.1:{port}").split(",") if h.strip()]
    app = server.streamable_http_app(
        stateless_http=True, json_response=True, host=host,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=allowed),
    )
    uvicorn.run(app, host=host, port=port, log_level="warning")
