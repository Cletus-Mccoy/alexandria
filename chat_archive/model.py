"""The common shape every importer produces."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

# Message kinds. Search covers "text" by default; the rest is there for completeness.
TEXT, TOOL_CALL, TOOL_RESULT, THINKING = "text", "tool_call", "tool_result", "thinking"
KINDS = (TEXT, TOOL_CALL, TOOL_RESULT, THINKING)

# Tool output can be whole files. The archive keeps a readable head; the original stays in the landing zone.
MAX_TOOL_TEXT = 4000


@dataclass
class Message:
    role: str                       # user | assistant | system | tool
    kind: str                       # one of KINDS
    text: str
    created_at: dt.datetime | None = None
    name: str | None = None         # tool name for tool calls and results
    external_id: str | None = None
    meta: dict = field(default_factory=dict)


@dataclass
class Conversation:
    source: str                     # chatgpt | claude-ai | claude-code | codex | agent-zero | ...
    external_id: str
    title: str | None
    created_at: dt.datetime | None
    updated_at: dt.datetime | None
    model: str | None = None
    project: str | None = None      # working directory, project name or workspace
    messages: list[Message] = field(default_factory=list)
    meta: dict = field(default_factory=dict)
    source_file: str | None = None  # path of the file it came from (for the landing zone link)


def ts(value) -> dt.datetime | None:
    """Parse epoch seconds, epoch milliseconds or ISO 8601 into an aware UTC datetime."""
    if value in (None, "", 0):
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        if v > 1e12:
            v /= 1000.0
        if not 9.4e8 < v < 4.1e9:  # outside 2000..2100: a corrupt value, not a time
            return None
        return dt.datetime.fromtimestamp(v, tz=dt.timezone.utc)
    if isinstance(value, str):
        s = value.strip().replace("Z", "+00:00")
        try:
            d = dt.datetime.fromisoformat(s)
        except ValueError:
            return None
        return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
    return None


def clip(text: str, kind: str) -> str:
    if kind in (TOOL_CALL, TOOL_RESULT) and len(text) > MAX_TOOL_TEXT:
        return text[:MAX_TOOL_TEXT] + f"\n[... {len(text) - MAX_TOOL_TEXT} more characters in the original]"
    return text
