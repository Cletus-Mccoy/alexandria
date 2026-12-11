"""ChatGPT data export (Settings > Data controls > Export): the zip or its conversations.json.

Older exports hold one conversations.json; exports since late 2026 split it into conversations-000.json,
conversations-001.json and so on. Both are read.

Each conversation is a tree (every edit or regeneration starts a branch). The archive keeps the
branch that was active at export time, the one ChatGPT shows, and counts the other branches.
"""
from __future__ import annotations

import json
from pathlib import Path

from ..model import TEXT, THINKING, TOOL_CALL, TOOL_RESULT, Conversation, Message, clip, ts
from ._io import load_json_members

SOURCE = "chatgpt"
LANDING_MODE = "versioned"


def files(path: Path) -> list[Path]:
    return [path]


def _parts_text(content: dict) -> tuple[str, str]:
    """(kind, text) for one message content."""
    ctype = content.get("content_type")
    if ctype in ("text", "multimodal_text"):
        out = []
        for p in content.get("parts") or []:
            if isinstance(p, str):
                out.append(p)
            elif isinstance(p, dict):
                if p.get("content_type") == "image_asset_pointer":
                    out.append("[image]")
                elif isinstance(p.get("text"), str):
                    out.append(p["text"])
        return TEXT, "\n".join(x for x in out if x)
    if ctype == "code":
        return TOOL_CALL, content.get("text") or ""
    if ctype == "execution_output":
        return TOOL_RESULT, content.get("text") or ""
    if ctype == "thoughts":
        return THINKING, "\n\n".join(t.get("content", "") for t in content.get("thoughts") or [] if isinstance(t, dict))
    if ctype in ("tether_browsing_display", "tether_quote", "system_error"):
        return TOOL_RESULT, content.get("result") or content.get("text") or content.get("name") or ""
    return TEXT, ""  # reasoning_recap, user_editable_context and similar carry no conversation text


def _conversation(c: dict) -> Conversation | None:
    mapping = c.get("mapping") or {}
    node_id = c.get("current_node")
    path = []
    seen = set()
    while node_id and node_id in mapping and node_id not in seen:
        seen.add(node_id)
        path.append(mapping[node_id])
        node_id = mapping[node_id].get("parent")
    path.reverse()
    on_path = {n.get("id") for n in path}
    other = sum(1 for nid, n in mapping.items() if nid not in on_path and n.get("message"))

    msgs: list[Message] = []
    model = c.get("default_model_slug")
    for node in path:
        m = node.get("message")
        if not m:
            continue
        meta = m.get("metadata") or {}
        if meta.get("is_visually_hidden_from_conversation"):
            continue
        role = (m.get("author") or {}).get("role") or "unknown"
        kind, text = _parts_text(m.get("content") or {})
        if not text.strip():
            continue
        name = None
        if role == "tool":
            kind, name = (kind if kind != TEXT else TOOL_RESULT), (m.get("author") or {}).get("name")
        elif role == "assistant" and m.get("recipient") not in (None, "all"):
            kind, name = TOOL_CALL, m.get("recipient")
        model = meta.get("model_slug") or model
        msgs.append(Message(role=role, kind=kind, text=clip(text, kind), created_at=ts(m.get("create_time")),
                            name=name, external_id=m.get("id")))
    cid = c.get("conversation_id") or c.get("id")
    if not cid:
        return None
    return Conversation(source=SOURCE, external_id=str(cid), title=c.get("title"),
                        created_at=ts(c.get("create_time")), updated_at=ts(c.get("update_time")),
                        model=model, messages=msgs, meta={"other_branch_messages": other,
                                                           "gizmo_id": c.get("gizmo_id")})


def parse(path: Path):
    seen: set[str] = set()
    for data in load_json_members(path, r"conversations(-\d+)?\.json"):
        for c in data if isinstance(data, list) else []:
            conv = _conversation(c)
            if conv and conv.external_id not in seen:  # a conversation should sit in one part; never import it twice
                seen.add(conv.external_id)
                conv.source_file = str(path)
                yield conv
