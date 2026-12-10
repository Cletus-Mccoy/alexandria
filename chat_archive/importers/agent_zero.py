"""Agent Zero chats: <a0>/usr/chats/<id>/chat.json, one file per chat, rewritten while the chat runs.

The importer reads the chat's UI log, not the model history. The log is what the person saw, carries a
timestamp per entry and is never summarised; the history is compressed into topic summaries as the chat grows.
Subordinate agents (agentno > 0) stay in the same conversation, with the agent number in each message's meta.
"""
from __future__ import annotations

import json
from pathlib import Path

from ..model import TEXT, THINKING, TOOL_CALL, TOOL_RESULT, Conversation, Message, clip, ts
from ._io import files_for

SOURCE = "agent-zero"
LANDING_MODE = "latest"

# Log entries that are the framework talking to itself: recalled memories, warnings, progress, waits.
_SKIP = {"util", "warning", "info", "progress", "wait", "hint"}
# The agent's "response" tool call is followed by a "response" log entry with the same text.
_ANSWER_TOOLS = {"response"}


def files(path: Path) -> list[Path]:
    return files_for(path, "chat.json")


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(_text(v) for v in value)
    return json.dumps(value, ensure_ascii=False)


def _messages(logs: list[dict]) -> list[Message]:
    msgs: list[Message] = []
    for entry in logs:
        t = entry.get("type")
        if t in _SKIP:
            continue
        kv = entry.get("kvps") or {}
        when = ts(entry.get("timestamp"))
        agent = entry.get("agentno") or 0
        meta = {"agent": agent} if agent else {}
        eid = entry.get("id")
        content = _text(entry.get("content"))

        def add(role, kind, text, name=None, suffix=""):
            if text.strip():
                msgs.append(Message(role=role, kind=kind, text=clip(text, kind), created_at=when, name=name,
                                    external_id=f"{eid}{suffix}" if eid else None, meta=dict(meta)))

        if t == "user":
            names = [a if isinstance(a, str) else (a or {}).get("name", "") for a in kv.get("attachments") or []]
            if any(names):
                meta = {**meta, "attachments": [Path(n).name for n in names if n]}
            add("user", TEXT, content)
        elif t == "response":
            add("assistant", TEXT, content)
        elif t == "agent":
            add("assistant", THINKING, _text(kv.get("reasoning")), suffix=":reasoning")
            add("assistant", THINKING, _text(kv.get("thoughts")), suffix=":thoughts")
            tool = kv.get("tool_name")
            if tool and tool not in _ANSWER_TOOLS:
                add("assistant", TOOL_CALL, _text(kv.get("tool_args")), name=str(tool), suffix=":call")
            elif not kv:
                add("assistant", THINKING, content)  # raw streamed output without parsed fields
        elif t == "mcp":
            add("tool", TOOL_RESULT, content, name=str(kv.get("tool_name") or "mcp"))
        elif t == "text_editor":
            add("tool", TOOL_RESULT, content, name="text_editor")
        else:
            # code_exe, tool, subagent, memory, search_engine, scheduler, error, ...: tool output.
            add("tool", TOOL_RESULT, content, name=kv.get("_tool_name") or t)
    return msgs


def parse(path: Path):
    for f in files(path):
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                d = json.load(fh)
        except (OSError, json.JSONDecodeError):
            continue
        msgs = _messages((d.get("log") or {}).get("logs") or [])
        if not any(m.role == "user" for m in msgs):
            continue
        times = [m.created_at for m in msgs if m.created_at]
        agents = sorted({m.meta.get("agent", 0) for m in msgs})
        yield Conversation(source=SOURCE, external_id=str(d.get("id") or f.parent.name),
                           title=(d.get("name") or "").strip() or None,
                           created_at=ts(d.get("created_at")) or (min(times) if times else None),
                           updated_at=ts(d.get("last_message")) or (max(times) if times else None),
                           project=(d.get("project") or {}).get("name") if isinstance(d.get("project"), dict) else d.get("project"),
                           messages=msgs, source_file=str(f),
                           meta={"profile": d.get("agent_profile"), "agents": agents})
