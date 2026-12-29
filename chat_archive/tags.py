"""Tag conversations by rules, so client work can be kept apart.

Rules live outside the repo (site data), in a YAML file named by CHAT_ARCHIVE_TAG_RULES:

    client:acme:            # tag
      any: [acme, acme-corp, "plant 3"]   # case-insensitive words or phrases in title or text
    topic:homelab:
      any: [ansible, tailscale]
      projects: [homelab-inventory]       # optional: match the project or working directory

Tags with a prefix listed in CHAT_ARCHIVE_HIDE_TAG_PREFIXES (default "client:") are hidden from
search results unless a caller asks for that tag explicitly.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from .model import Conversation


@dataclass
class Rule:
    tag: str
    words: re.Pattern | None
    projects: list[str]


def load_rules(path: str | None = None) -> list[Rule]:
    path = path or os.environ.get("CHAT_ARCHIVE_TAG_RULES")
    if not path or not Path(path).is_file():
        return []
    data = yaml.safe_load(Path(path).read_text()) or {}
    rules = []
    for tag, spec in data.items():
        words = [w for w in (spec or {}).get("any", []) if str(w).strip()]
        pat = re.compile(r"(?i)(?<![\w])(" + "|".join(re.escape(str(w)) for w in words) + r")(?![\w])") if words else None
        rules.append(Rule(tag=str(tag), words=pat, projects=[str(p).lower() for p in (spec or {}).get("projects", [])]))
    return rules


def tag_conversation(conv: Conversation, rules: list[Rule]) -> list[str]:
    return match(rules, conv.title, conv.project, [m.text for m in conv.messages if m.text])


def match(rules: list[Rule], title: str | None, project: str | None, texts: list[str]) -> list[str]:
    if not rules:
        return []
    haystack = "\n".join([title or ""] + texts)
    project = (project or "").lower()
    tags = []
    for r in rules:
        if (r.words and r.words.search(haystack)) or any(p in project for p in r.projects):
            tags.append(r.tag)
    return sorted(set(tags))


def hidden_prefixes() -> list[str]:
    raw = os.environ.get("CHAT_ARCHIVE_HIDE_TAG_PREFIXES", "client:")
    return [p.strip() for p in raw.split(",") if p.strip()]


def is_hidden(tag: str) -> bool:
    return tag.startswith(tuple(hidden_prefixes()))


def mcp_may_ask(tag: str) -> bool:
    """Whether MCP callers may name this hidden tag. CHAT_ARCHIVE_MCP_HIDDEN_TAGS unset: any; set: only those
    listed (comma-separated), so an empty value means none."""
    allowed = os.environ.get("CHAT_ARCHIVE_MCP_HIDDEN_TAGS")
    return allowed is None or tag in [t.strip() for t in allowed.split(",")]
