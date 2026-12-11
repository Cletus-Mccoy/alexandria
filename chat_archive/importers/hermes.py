"""Hermes agent: <hermes data>/state.db, a live SQLite database (WAL) holding every session.

Read from a consistent snapshot (never the live file). One conversation per session. Turns that were rewound
(active = 0 and not compacted) are skipped; compacted turns are kept, because they are the original text that a
summary replaced. Some message timestamps in the store are corrupt; those fall back to the session times.
"""
from __future__ import annotations

import json
from pathlib import Path

from ..model import TEXT, THINKING, TOOL_CALL, TOOL_RESULT, Conversation, Message, clip, ts
from ._io import read_only, sqlite_snapshot

SOURCE = "hermes"
LANDING_MODE = "latest"
snapshot = sqlite_snapshot


def files(path: Path) -> list[Path]:
    path = Path(path)
    if path.is_file():
        return [path]
    db = path / "state.db"
    return [db] if db.exists() else []


def _tool_calls(raw) -> list[tuple[str, str]]:
    try:
        calls = json.loads(raw) if isinstance(raw, str) else (raw or [])
    except json.JSONDecodeError:
        return []
    out = []
    for c in calls if isinstance(calls, list) else []:
        fn = (c or {}).get("function") or {}
        name = fn.get("name") or (c or {}).get("name") or "tool"
        args = fn.get("arguments") if fn else (c or {}).get("arguments")
        out.append((str(name), args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)))
    return out


def _cols(conn, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info('{table}')")}


def parse(path: Path, db_path: Path | None = None):
    conn = read_only(db_path or path)
    conn.row_factory = __import__("sqlite3").Row
    try:
        mcols = _cols(conn, "messages")
        scols = _cols(conn, "sessions")
        want = lambda cols, names: ", ".join(n if n in cols else f"NULL AS {n}" for n in names)  # noqa: E731
        sessions = conn.execute(f"SELECT {want(scols, ['id', 'source', 'title', 'display_name', 'model', 'started_at', 'ended_at', 'last_activity_at', 'parent_session_id', 'cwd', 'profile_name'])} FROM sessions").fetchall()
        rows = conn.execute(f"""SELECT {want(mcols, ['id', 'session_id', 'role', 'content', 'tool_calls', 'tool_name', 'timestamp', 'reasoning', 'reasoning_content', 'active', 'compacted', 'display_kind'])}
                                FROM messages ORDER BY session_id, id""").fetchall()
    finally:
        conn.close()
    by_session: dict[str, list] = {}
    for r in rows:
        by_session.setdefault(r["session_id"], []).append(r)

    for s in sessions:
        msgs: list[Message] = []
        for r in by_session.get(s["id"], []):
            if r["role"] == "session_meta" or (r["active"] == 0 and not r["compacted"]):
                continue
            when = ts(r["timestamp"])
            meta = {"compacted": True} if r["compacted"] else {}
            if r["display_kind"]:
                meta["display_kind"] = r["display_kind"]
            eid = str(r["id"])

            def add(role, kind, text, name=None, suffix=""):
                if text and str(text).strip():
                    msgs.append(Message(role=role, kind=kind, text=clip(str(text), kind), created_at=when, name=name,
                                        external_id=eid + suffix, meta=dict(meta)))

            if r["role"] == "user":
                add("user", TEXT, r["content"])
            elif r["role"] == "assistant":
                add("assistant", THINKING, r["reasoning"] or r["reasoning_content"], suffix=":reasoning")
                add("assistant", TEXT, r["content"])
                for i, (name, args) in enumerate(_tool_calls(r["tool_calls"])):
                    add("assistant", TOOL_CALL, args, name=name, suffix=f":call{i}")
            elif r["role"] == "tool":
                add("tool", TOOL_RESULT, r["content"], name=r["tool_name"] or "tool")
            else:
                add(r["role"] or "system", TEXT, r["content"])
        if not any(m.role == "user" for m in msgs):
            continue
        started = ts(s["started_at"])
        updated = ts(s["last_activity_at"]) or ts(s["ended_at"])
        times = [m.created_at for m in msgs if m.created_at]
        yield Conversation(source=SOURCE, external_id=str(s["id"]),
                           title=(s["title"] or s["display_name"] or "").strip() or None,
                           created_at=started or (min(times) if times else None),
                           updated_at=updated or (max(times) if times else started),
                           model=s["model"], project=s["cwd"] or None, messages=msgs, source_file=str(path),
                           meta={k: v for k, v in {"channel": s["source"], "parent_session": s["parent_session_id"],
                                                   "profile": s["profile_name"]}.items() if v})
