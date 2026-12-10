"""Claude Code session transcripts: ~/.claude/projects/<project>/<session>.jsonl.

Transcripts keep growing while a session runs, and most of their volume is request logging.
Only user and assistant turns and the generated title are read.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path

from ..model import TEXT, THINKING, TOOL_CALL, TOOL_RESULT, Conversation, Message, clip, ts
from ._io import files_for

SOURCE = "claude-code"
LANDING_MODE = "latest"
# Cheap pre-filter: only these record types are parsed (the rest is request logging).
_WANTED = re.compile(r'"type":\s*"(user|assistant|ai-title)"')


def files(path: Path) -> list[Path]:
    return files_for(path, "*.jsonl")


def _blocks(content) -> list[tuple[str, str, str | None]]:
    if isinstance(content, str):
        return [(TEXT, content, None)]
    out = []
    for b in content or []:
        if not isinstance(b, dict):
            continue
        t = b.get("type")
        if t == "text" and b.get("text"):
            out.append((TEXT, b["text"], None))
        elif t == "thinking" and b.get("thinking"):
            out.append((THINKING, b["thinking"], None))
        elif t == "tool_use":
            out.append((TOOL_CALL, json.dumps(b.get("input"), ensure_ascii=False), b.get("name")))
        elif t == "tool_result":
            c = b.get("content")
            if isinstance(c, list):
                c = "\n".join(x.get("text", "[image]" if x.get("type") == "image" else "") for x in c if isinstance(x, dict))
            out.append((TOOL_RESULT, c or "", None))
        elif t == "image":
            out.append((TEXT, "[image]", None))
    return out


def parse(path: Path):
    for f in files(path):
        sessions: dict[str, dict] = defaultdict(lambda: {"msgs": [], "title": None, "model": None, "cwd": None,
                                                         "branch": None, "sidechain": 0})
        with open(f, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if not _WANTED.search(line):
                    continue
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue
                # A subagent's transcript carries its parent's sessionId plus its own agentId: it is its own
                # conversation, linked to the parent, never a replacement of it.
                sid = d.get("sessionId") or f.stem
                if d.get("agentId"):
                    sid = f"{sid}/agent-{d['agentId']}"
                s = sessions[sid]
                if d.get("type") == "ai-title":
                    s["title"] = d.get("aiTitle") or s["title"]
                    continue
                if d.get("type") not in ("user", "assistant") or d.get("isMeta"):
                    continue
                m = d.get("message") or {}
                role = m.get("role") or d["type"]
                s["cwd"] = s["cwd"] or d.get("cwd")
                s["branch"] = d.get("gitBranch") or s["branch"]
                if d.get("isSidechain"):
                    s["sidechain"] += 1
                if role == "assistant" and m.get("model") and not str(m.get("model")).startswith("<"):
                    s["model"] = m["model"]
                for i, (kind, text, name) in enumerate(_blocks(m.get("content"))):
                    if not text or not text.strip():
                        continue
                    r = "tool" if kind == TOOL_RESULT else role
                    s["msgs"].append(Message(role=r, kind=kind, text=clip(text, kind), created_at=ts(d.get("timestamp")),
                                             name=name, external_id=f"{d.get('uuid')}:{i}",
                                             meta={"sidechain": True} if d.get("isSidechain") else {}))
        for sid, s in sessions.items():
            if not s["msgs"]:
                continue
            times = [m.created_at for m in s["msgs"] if m.created_at]
            first_user = next((m.text for m in s["msgs"] if m.role == "user" and m.kind == TEXT and m.text.strip()), "")
            title = s["title"] or (first_user.strip().splitlines()[0][:100] if first_user else None)
            yield Conversation(source=SOURCE, external_id=sid, title=title,
                               created_at=min(times) if times else None, updated_at=max(times) if times else None,
                               model=s["model"], project=s["cwd"], messages=s["msgs"], source_file=str(f),
                               meta={"git_branch": s["branch"], "sidechain_messages": s["sidechain"],
                                     "parent_session": sid.split("/agent-")[0] if "/agent-" in sid else None})
