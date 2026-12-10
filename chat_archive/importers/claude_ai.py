"""claude.ai data export (Settings > Privacy > Export data): the zip or its conversations.json."""
from __future__ import annotations

import json
from pathlib import Path

from ..model import TEXT, THINKING, TOOL_CALL, TOOL_RESULT, Conversation, Message, clip, ts
from ._io import load_json_from

SOURCE = "claude-ai"
LANDING_MODE = "versioned"


def files(path: Path) -> list[Path]:
    return [path]


def _blocks(m: dict) -> list[tuple[str, str, str | None]]:
    out = []
    for b in m.get("content") or []:
        t = b.get("type")
        if t == "text" and b.get("text"):
            out.append((TEXT, b["text"], None))
        elif t == "thinking" and b.get("thinking"):
            out.append((THINKING, b["thinking"], None))
        elif t == "tool_use":
            out.append((TOOL_CALL, json.dumps(b.get("input"), ensure_ascii=False), b.get("name")))
        elif t == "tool_result":
            c = b.get("content")
            text = c if isinstance(c, str) else "\n".join(x.get("text", "") for x in c or [] if isinstance(x, dict))
            out.append((TOOL_RESULT, text, b.get("name")))
    if not out and m.get("text"):
        out.append((TEXT, m["text"], None))
    for a in m.get("attachments") or []:
        if a.get("extracted_content"):
            out.append((TEXT, f"[attachment {a.get('file_name', '')}]\n{a['extracted_content']}", None))
    return out


def parse(path: Path):
    data = load_json_from(path, ("conversations.json",))
    for c in data if isinstance(data, list) else []:
        msgs = []
        for m in c.get("chat_messages") or []:
            role = {"human": "user", "assistant": "assistant"}.get(m.get("sender"), m.get("sender") or "unknown")
            for i, (kind, text, name) in enumerate(_blocks(m)):
                if text.strip():
                    msgs.append(Message(role=role, kind=kind, text=clip(text, kind), created_at=ts(m.get("created_at")),
                                        name=name, external_id=f"{m.get('uuid')}:{i}"))
        if not c.get("uuid"):
            continue
        yield Conversation(source=SOURCE, external_id=c["uuid"], title=c.get("name"),
                           created_at=ts(c.get("created_at")), updated_at=ts(c.get("updated_at")),
                           messages=msgs, source_file=str(path),
                           meta={"project_uuid": (c.get("project") or {}).get("uuid") if isinstance(c.get("project"), dict) else None})
