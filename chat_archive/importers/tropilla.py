"""Tropilla (agent hub): <hub data>/hub.db, a live SQLite database (WAL).

Each thread is a stream of agent events (user message, streamed text and reasoning deltas, tool call start,
arguments and result). The importer rebuilds the messages from the stream, from a consistent snapshot.
A text snapshot event replaces the deltas of its message. Run lifecycle, activity and raw events are skipped.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from ..model import TEXT, THINKING, TOOL_CALL, TOOL_RESULT, Conversation, Message, clip, ts
from ._io import read_only, sqlite_snapshot

SOURCE = "tropilla"
LANDING_MODE = "latest"
snapshot = sqlite_snapshot


def files(path: Path) -> list[Path]:
    path = Path(path)
    if path.is_file():
        return [path]
    db = path / "hub.db"
    return [db] if db.exists() else []


def _text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, list):
        return "\n".join(_text(x.get("text") if isinstance(x, dict) and "text" in x else x) for x in v)
    return json.dumps(v, ensure_ascii=False)


class _Thread:
    def __init__(self):
        self.messages: list[Message] = []
        self.by_key: dict[str, Message] = {}

    def open(self, key: str, **kw) -> Message:
        if key not in self.by_key:
            m = Message(text="", **kw)
            self.by_key[key] = m
            self.messages.append(m)
        return self.by_key[key]

    def done(self) -> list[Message]:
        out = []
        for m in self.messages:
            if m.text.strip():
                m.text = clip(m.text, m.kind)
                out.append(m)
        return out


def _events(conn, thread_id: str):
    for (raw,) in conn.execute("SELECT json FROM events WHERE thread_id = ? ORDER BY seq", (thread_id,)):
        try:
            e = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            continue
        if isinstance(e, dict):
            yield e


def _messages(events) -> list[Message]:
    t = _Thread()
    tool_names: dict[str, str] = {}
    for e in events:
        typ, when = e.get("type"), ts(e.get("ts"))
        meta = {"from_agent": e["fromAgent"]} if e.get("fromAgent") else {}
        if typ == "USER_MESSAGE":
            t.open(f"user:{e.get('seq')}", role="user", kind=TEXT, created_at=when, meta=meta).text = _text(e.get("text"))
        elif typ == "TEXT_MESSAGE_START":
            t.open(f"text:{e.get('messageId')}", role=e.get("role") or "assistant", kind=TEXT, created_at=when,
                   external_id=e.get("messageId"), meta=meta)
        elif typ == "TEXT_MESSAGE_CONTENT":
            t.open(f"text:{e.get('messageId')}", role="assistant", kind=TEXT, created_at=when,
                   external_id=e.get("messageId")).text += _text(e.get("delta"))
        elif typ == "TEXT_MESSAGE_SNAPSHOT":
            t.open(f"text:{e.get('messageId')}", role="assistant", kind=TEXT, created_at=when,
                   external_id=e.get("messageId"), meta=meta).text = _text(e.get("text"))
        elif typ == "REASONING_CONTENT":
            t.open(f"think:{e.get('messageId')}", role="assistant", kind=THINKING, created_at=when,
                   external_id=f"{e.get('messageId')}:reasoning").text += _text(e.get("delta"))
        elif typ == "TOOL_CALL_START":
            tool_names[e.get("toolCallId")] = e.get("name") or "tool"
            t.open(f"call:{e.get('toolCallId')}", role="assistant", kind=TOOL_CALL, created_at=when,
                   name=tool_names[e.get("toolCallId")], external_id=e.get("toolCallId"))
        elif typ == "TOOL_CALL_ARGS":
            t.open(f"call:{e.get('toolCallId')}", role="assistant", kind=TOOL_CALL, created_at=when,
                   name=tool_names.get(e.get("toolCallId"), "tool")).text += _text(e.get("delta"))
        elif typ == "TOOL_CALL_RESULT":
            t.open(f"result:{e.get('toolCallId')}", role="tool", kind=TOOL_RESULT, created_at=when,
                   name=tool_names.get(e.get("toolCallId"), "tool"),
                   external_id=f"{e.get('toolCallId')}:result").text = _text(e.get("content"))
        elif typ == "RUN_ERROR":
            t.open(f"error:{e.get('seq')}", role="tool", kind=TOOL_RESULT, created_at=when,
                   name="run_error").text = _text(e.get("message"))
    return t.done()


def parse(path: Path, db_path: Path | None = None):
    conn = read_only(db_path or path)
    conn.row_factory = sqlite3.Row
    try:
        projects = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM projects")}
        threads = conn.execute("SELECT id, agent_id, title, created_at, project_id FROM threads").fetchall()
        for th in threads:
            msgs = _messages(_events(conn, th["id"]))
            if not any(m.role == "user" for m in msgs):
                continue
            times = [m.created_at for m in msgs if m.created_at]
            yield Conversation(source=SOURCE, external_id=str(th["id"]), title=(th["title"] or "").strip() or None,
                               created_at=ts(th["created_at"]) or (min(times) if times else None),
                               updated_at=max(times) if times else ts(th["created_at"]),
                               project=projects.get(th["project_id"]), messages=msgs, source_file=str(path),
                               meta={"agent": th["agent_id"]})
    finally:
        conn.close()
