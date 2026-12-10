"""Find and mask secrets before anything reaches the database.

The database only ever holds masked text. Unmasked originals exist in the landing zone only,
so a database dump, a search hit or an agent's context can never carry a pasted key.
Patterns favour catching too much: a masked word costs little, a leaked key costs a rotation.
"""
from __future__ import annotations

import re

PATTERNS: list[tuple[str, re.Pattern]] = [
    ("private-key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.S)),
    ("age-key", re.compile(r"AGE-SECRET-KEY-1[0-9A-Z]{50,}")),
    ("aws-key", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github-token", re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})\b")),
    ("anthropic-key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}")),
    ("openai-key", re.compile(r"\bsk-(proj-|svcacct-)?[A-Za-z0-9_\-]{20,}")),
    ("slack-token", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}")),
    ("google-key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("tailscale-key", re.compile(r"\btskey-[A-Za-z0-9\-]{20,}")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")),
    ("bearer", re.compile(r"(?i)\b(bearer|token)\s+[A-Za-z0-9_\-\.=]{24,}")),
    ("url-credentials", re.compile(r"\b([a-z][a-z0-9+.\-]{1,20}://[^\s:/@]{1,64}):[^\s@/]{3,}@")),
]

# key = value assignments: mask the value, keep the key so the text stays readable.
ASSIGNMENT = re.compile(
    r"(?i)\b([A-Z0-9_\-]*(password|passwd|pwd|secret|token|api[_\-]?key|access[_\-]?key|client[_\-]?secret|private[_\-]?key)[A-Z0-9_\-]*)"
    r"(\s*[:=]\s*|\"\s*:\s*\")(['\"]?)([^\s'\",}]{6,})"
)
# Values that are clearly not secrets (placeholders, references to where a secret lives).
PLACEHOLDER = re.compile(r"(?i)^(\*+|x{4,}|<.*>|\$\{.*\}|\{\{.*\}\}|changeme|example|placeholder|redacted|none|null|true|false|env|os\.environ.*|/run/secrets/.*|\[masked.*)$")


def mask(text: str) -> tuple[str, list[str]]:
    """Returns (masked text, kinds found). The kinds list has one entry per masked secret."""
    if not text:
        return text, []
    found: list[str] = []

    def repl(kind):
        def _r(m):
            found.append(kind)
            if kind == "url-credentials":
                return f"{m.group(1)}:[masked:{kind}]@"
            return f"[masked:{kind}]"
        return _r

    for kind, pat in PATTERNS:
        text = pat.sub(repl(kind), text)

    def assign(m):
        value = m.group(5)
        if PLACEHOLDER.match(value) or value.startswith(("[masked", "$", "{", "<", "%")):
            return m.group(0)
        found.append("assignment")
        return f"{m.group(1)}{m.group(3)}{m.group(4)}[masked:assignment]"

    text = ASSIGNMENT.sub(assign, text)
    return text, found
