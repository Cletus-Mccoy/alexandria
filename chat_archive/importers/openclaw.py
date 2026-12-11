"""OpenClaw: <openclaw home>/agents/<agent>/agent/openclaw-agent.sqlite, one live SQLite database (WAL) per agent.

A session's transcript is spread over three places, and the importer reads all of them:
- transcript_events: the live events (JSON, or zstd-compressed JSON)
- session_transcript_archives: earlier generations of a rewritten transcript (zstd JSONL blobs)
- session_transcript_cold_archives: older events moved out of the database, as zstd JSONL files under
  <agent>/sessions/cold/ (or as blobs)
Events are deduplicated by their id. Only message events become messages; the session header gives the cwd.
The database is read from a consistent snapshot; cold files are read in place, read-only.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import zstandard

from ..model import TEXT, THINKING, TOOL_CALL, TOOL_RESULT, Conversation, Message, clip, ts
from ._io import read_only, sqlite_snapshot

SOURCE = "openclaw"
LANDING_MODE = "latest"
snapshot = sqlite_snapshot
_zstd = zstandard.ZstdDecompressor()


def files(path: Path) -> list[Path]:
    path = Path(path)
    if path.is_file():
        return [path]
    return sorted(p for p in path.glob("agents/*/agent/openclaw-agent.sqlite") if p.is_file())


def _unzstd(blob: bytes) -> bytes:
    return _zstd.decompressobj().decompress(blob)


def _jsonl(raw: bytes):
    for line in raw.splitlines():
        try:
            e = json.loads(line)
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if isinstance(e, dict):
            yield e


def _tables(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _session_events(conn, cold_dir: Path) -> dict[str, list[dict]]:
    tables = _tables(conn)
    out: dict[str, list[dict]] = {}
    if "session_transcript_archives" in tables:
        for sid, enc, blob in conn.execute(
                "SELECT session_id, encoding, archive_blob FROM session_transcript_archives ORDER BY session_id, generation"):
            if blob:
                raw = _unzstd(blob) if (enc or "zstd") == "zstd" else blob
                out.setdefault(sid, []).extend(_jsonl(raw))
    if "session_transcript_cold_archives" in tables:
        for sid, name, blob in conn.execute(
                "SELECT session_id, archive_name, archive_blob FROM session_transcript_cold_archives ORDER BY session_id, last_seq"):
            raw = None
            if blob:
                raw = blob
            elif name and (cold_dir / Path(name).name).is_file():
                raw = (cold_dir / Path(name).name).read_bytes()
            if raw:
                out.setdefault(sid, []).extend(_jsonl(_unzstd(raw) if raw[:4] == b"\x28\xb5\x2f\xfd" else raw))
    if "transcript_events" in tables:
        for sid, ej, ez in conn.execute("SELECT session_id, event_json, event_zstd FROM transcript_events ORDER BY session_id, seq"):
            try:
                e = json.loads(ej if ej is not None else _unzstd(ez))
            except (TypeError, ValueError, zstandard.ZstdError):
                continue
            if isinstance(e, dict):
                out.setdefault(sid, []).append(e)
    for sid, events in out.items():  # the same event can sit in an archive and in the live table
        seen, unique = set(), []
        for e in events:
            key = e.get("id") or json.dumps(e, sort_keys=True)
            if key not in seen:
                seen.add(key)
                unique.append(e)
        out[sid] = unique
    return out


def _parts(content) -> list[tuple[str, str, str | None]]:
    if isinstance(content, str):
        return [(TEXT, content, None)]
    out = []
    for p in content or []:
        if not isinstance(p, dict):
            continue
        t = p.get("type")
        if t == "text":
            out.append((TEXT, p.get("text") or "", None))
        elif t == "thinking":
            out.append((THINKING, p.get("thinking") or p.get("text") or "", None))
        elif t in ("toolCall", "tool_use", "toolUse"):
            args = p.get("arguments", p.get("input"))
            out.append((TOOL_CALL, args if isinstance(args, str) else json.dumps(args, ensure_ascii=False), p.get("name") or "tool"))
        elif t == "image":
            out.append((TEXT, "[image]", None))
    return out


def _messages(events: list[dict]) -> tuple[list[Message], str | None, str | None]:
    msgs: list[Message] = []
    cwd = model = None
    for e in events:
        if e.get("type") == "session":
            cwd = cwd or e.get("cwd")
            continue
        if e.get("type") != "message" or not isinstance(e.get("message"), dict):
            continue
        m = e["message"]
        role, when, eid = m.get("role"), ts(e.get("timestamp")) or ts(m.get("timestamp")), e.get("id")
        model = m.get("model") or model
        if role == "toolResult":
            text = "\n".join(t for k, t, _ in _parts(m.get("content")) if t)
            if text.strip():
                msgs.append(Message(role="tool", kind=TOOL_RESULT, text=clip(text, TOOL_RESULT), created_at=when,
                                    name=m.get("toolName") or "tool", external_id=eid))
            continue
        for i, (kind, text, name) in enumerate(_parts(m.get("content"))):
            if text and text.strip():
                msgs.append(Message(role="user" if role == "user" else "assistant", kind=kind, text=clip(text, kind),
                                    created_at=when, name=name, external_id=f"{eid}:{i}" if eid else None))
    return msgs, cwd, model


def parse(path: Path, db_path: Path | None = None):
    path = Path(path)
    agent = path.parent.parent.name
    conn = read_only(db_path or path)
    conn.row_factory = sqlite3.Row
    try:
        windows = {}
        if "session_windows" in _tables(conn):
            cols = {r[1] for r in conn.execute("PRAGMA table_info('session_windows')")}
            names = ["session_id", "session_key", "started_at", "ended_at", "status", "channel", "chat_type"]
            sel = ", ".join(n if n in cols else f"NULL AS {n}" for n in names)
            windows = {r["session_id"]: r for r in conn.execute(f"SELECT {sel} FROM session_windows")}
        sessions = _session_events(conn, path.parent.parent / "sessions" / "cold")
    finally:
        conn.close()
    for sid, events in sorted(sessions.items()):
        msgs, cwd, model = _messages(events)
        if not any(m.role == "user" for m in msgs):
            continue
        w = windows.get(sid)
        times = [m.created_at for m in msgs if m.created_at]
        first_user = next(m.text for m in msgs if m.role == "user").strip().splitlines()[0][:80]
        yield Conversation(source=SOURCE, external_id=f"{agent}/{sid}", title=first_user or None,
                           created_at=(ts(w["started_at"]) if w else None) or (min(times) if times else None),
                           updated_at=(max(times) if times else None) or (ts(w["ended_at"]) if w else None),
                           model=model, project=cwd, messages=msgs, source_file=str(path),
                           meta={k: v for k, v in {"agent": agent, "session_key": w["session_key"] if w else None,
                                                   "channel": w["channel"] if w else None}.items() if v})
