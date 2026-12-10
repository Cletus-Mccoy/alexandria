"""Codex CLI session files: ~/.codex/sessions/<yyyy>/<mm>/<dd>/rollout-*.jsonl."""
from __future__ import annotations

import json
from pathlib import Path

from ..model import TEXT, THINKING, TOOL_CALL, TOOL_RESULT, Conversation, Message, clip, ts
from ._io import files_for

SOURCE = "codex"
LANDING_MODE = "latest"
# Injected context, not something a person wrote.
_INJECTED = ("<environment_context>", "<user_instructions>", "# AGENTS.md instructions", "<permissions instructions>")


def files(path: Path) -> list[Path]:
    return files_for(path, "*.jsonl")


def parse(path: Path):
    for f in files(path):
        meta, model, msgs = {}, None, []
        with open(f, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue
                t, p, when = d.get("type"), d.get("payload") or {}, ts(d.get("timestamp"))
                if t == "session_meta":
                    meta = p
                    continue
                if t == "turn_context":
                    model = p.get("model") or model
                    continue
                if t != "response_item" or not isinstance(p, dict):
                    continue
                pt = p.get("type")
                if pt == "message":
                    role = p.get("role")
                    if role == "developer":
                        continue
                    text = "\n".join(c.get("text", "") for c in p.get("content") or [] if isinstance(c, dict))
                    if not text.strip() or text.lstrip().startswith(_INJECTED):
                        continue
                    msgs.append(Message(role=role, kind=TEXT, text=text, created_at=when, external_id=p.get("id")))
                elif pt == "reasoning":
                    text = "\n".join(s.get("text", "") for s in p.get("summary") or [] if isinstance(s, dict))
                    if text.strip():
                        msgs.append(Message(role="assistant", kind=THINKING, text=text, created_at=when, external_id=p.get("id")))
                elif pt in ("function_call", "custom_tool_call"):
                    text = p.get("arguments") or p.get("input") or ""
                    msgs.append(Message(role="assistant", kind=TOOL_CALL, text=clip(str(text), TOOL_CALL), created_at=when,
                                        name=p.get("name"), external_id=p.get("call_id")))
                elif pt in ("function_call_output", "custom_tool_call_output"):
                    out = p.get("output")
                    if isinstance(out, dict):
                        out = out.get("content") or json.dumps(out, ensure_ascii=False)
                    msgs.append(Message(role="tool", kind=TOOL_RESULT, text=clip(str(out or ""), TOOL_RESULT), created_at=when,
                                        external_id=(p.get("call_id") or "") + ":out"))
        if not msgs:
            continue
        times = [m.created_at for m in msgs if m.created_at]
        first_user = next((m.text for m in msgs if m.role == "user"), "")
        yield Conversation(source=SOURCE, external_id=str(meta.get("id") or f.stem),
                           title=first_user.strip().splitlines()[0][:100] if first_user.strip() else None,
                           created_at=ts(meta.get("timestamp")) or (min(times) if times else None),
                           updated_at=max(times) if times else None, model=model, project=meta.get("cwd"),
                           messages=msgs, source_file=str(f),
                           meta={"cli_version": meta.get("cli_version"), "originator": meta.get("originator")})
