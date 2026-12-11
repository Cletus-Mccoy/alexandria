"""One importer per source. Each exposes files(path) -> list of source files and
parse(path) -> iterator of Conversation, plus LANDING_MODE ("versioned" for exports,
"latest" for live transcripts that keep growing).

An importer of a live database also exposes snapshot(path), a context manager that yields a consistent
copy; the pipeline lands that copy and calls parse(path, copy)."""
from . import agent_zero, chatgpt, claude_ai, claude_code, codex, hermes, openclaw, tropilla

IMPORTERS = {
    "agent-zero": agent_zero,
    "chatgpt": chatgpt,
    "claude-ai": claude_ai,
    "claude-code": claude_code,
    "codex": codex,
    "hermes": hermes,
    "openclaw": openclaw,
    "tropilla": tropilla,
}
