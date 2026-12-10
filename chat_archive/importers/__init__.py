"""One importer per source. Each exposes files(path) -> list of source files and
parse(path) -> iterator of Conversation, plus LANDING_MODE ("versioned" for exports,
"latest" for live transcripts that keep growing)."""
from . import agent_zero, chatgpt, claude_ai, claude_code, codex

IMPORTERS = {
    "agent-zero": agent_zero,
    "chatgpt": chatgpt,
    "claude-ai": claude_ai,
    "claude-code": claude_code,
    "codex": codex,
}
