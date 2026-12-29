![Alexandria](assets/banner.jpg)

# Alexandria

*Copies don’t burn.*

One searchable archive of every AI conversation: ChatGPT, claude.ai, Claude Code, Codex, Agent Zero, Hermes,
OpenClaw and Tropilla. Originals are kept unchanged in a landing zone; the database holds a parsed,
**secret-masked** copy with full-text search; an MCP server lets permitted agents search and read it, and a
read-only web UI lets you browse it.

**Why the name.** The Library of Alexandria copied every scroll from every ship that came into the harbour and
kept the copy. Alexandria does the same for AI conversations: every chat from every tool is copied in, the
original is kept exactly as it arrived, and a masked, searchable copy is what people and agents read. The
library burned; the point of keeping copies is that yours do not.

## How it works

1. **Landing zone**: each original export or transcript is stored gzipped under its SHA-256. Exports are kept
   forever and never rewritten (evidence); live transcripts keep only their latest copy. Optionally encrypted with [age](https://age-encryption.org), see below.
2. **Importers**: one per source, into a common shape (conversation, messages with role, kind, time, tool name).
   ChatGPT keeps the branch that was active at export time and counts the others. Claude Code subagents become
   their own conversations, linked to their parent session.
3. **Masking**: API keys, tokens, private keys, credentials in URLs and `key = value` secrets are replaced by
   `[masked:<kind>]` before anything reaches the database.
4. **Tagging**: rules from a YAML file (`CHAT_ARCHIVE_TAG_RULES`) tag conversations, for example by client.
   Tags with a hidden prefix (default `client:`) are left out of search unless asked for by name.
   An import tags new and changed conversations; run `alexandria retag` after changing the rules.
5. **Search**: Postgres full-text search (`websearch_to_tsquery`: quotes, `-word`, `or`), best snippet per conversation.

## Use

```
pip install .                               # installs the alexandria command (chat-archive is kept as an alias)
export CHAT_ARCHIVE_DSN=postgresql://...   CHAT_ARCHIVE_LANDING=/data/landing
alexandria import chatgpt ~/Downloads/chatgpt-export.zip
alexandria import claude-ai ~/Downloads/claude-export.zip
alexandria import-inbox /inbox     # exports uploaded through the web UI
alexandria import claude-code ~/.claude/projects
alexandria import codex ~/.codex/sessions
alexandria import agent-zero /opt/.../agent-zero/usr/chats
alexandria stats
alexandria search '"agent zero" docker'
alexandria serve-mcp --port 8000          # tools: search_conversations, get_conversation, archive_stats
alexandria serve-web --port 8080          # browse and search in a browser
```

The web UI is read-only and server-rendered (no JavaScript, strict CSP). It shows only the masked text the
database holds and renders markdown with raw HTML switched off. It asks for a login (HTTP basic auth)
when CHAT_ARCHIVE_WEB_USER and CHAT_ARCHIVE_WEB_PASSWORD_FILE are set, and refuses to listen beyond loopback
without them. Conversations with a hidden tag prefix stay out of lists until
"show hidden" is ticked.

The container image (`Dockerfile`) runs the MCP server on port 8000 as an unprivileged user; the same image runs
the web UI (`alexandria serve-web`) and the importers. The environment variables keep their `CHAT_ARCHIVE_` prefix.

Re-running an import is safe: live files with the size and mtime of their last import are skipped without being
read, touched but identical files are skipped by hash, unchanged conversations are left alone.

## Sources

| Source | How it arrives | Landing |
|---|---|---|
| ChatGPT | Manual export (Settings, Data controls), uploaded on the web UI's Upload page; no history API for personal plans | versioned |
| claude.ai | Manual export (Settings, Privacy), uploaded on the web UI's Upload page | versioned |
| Claude Code | Local transcripts, synced from each machine | latest |
| Codex | Local session files | latest |
| Agent Zero | `usr/chats/<id>/chat.json`, read from the UI log (timestamped, never summarised); subordinate agents keep their number | latest |
| Hermes | `state.db` (live SQLite): sessions and messages; rewound turns skipped, compacted turns kept | latest (snapshot) |
| OpenClaw | `agents/<agent>/agent/openclaw-agent.sqlite` per agent: live events, archived generations and the cold `sessions/cold/*.jsonl.zst` files, deduplicated by event id | latest (snapshot; cold files stay with OpenClaw) |
| Tropilla | `hub.db` (live SQLite): each thread's event stream rebuilt into messages | latest (snapshot) |

Live SQLite databases are never opened in place: the importer copies the database and its WAL to a private temp
dir, checks the copy, consolidates it with the backup API and lands and parses that snapshot.

## Client work

Conversations with a `client:` tag are hidden everywhere unless a caller names the tag. By default any MCP caller may
do that. Set `CHAT_ARCHIVE_MCP_HIDDEN_TAGS` on an MCP server to the hidden tags its callers may name
(comma-separated); an empty value means none. The server cannot tell its callers apart, so agents for one client
get their own MCP server with only that client's tag.

## Encrypting the landing zone

Off by default: originals are gzipped with mode 0600. To encrypt them:

1. `age-keygen -o key.txt` on a trusted machine. Keep the private key in a password manager, not on the archive's
   host. Without it the originals cannot be read back.
2. Set `CHAT_ARCHIVE_LANDING_RECIPIENTS` to the public key (`age1...`; several are allowed) for the importer. New
   originals land as `.gz.age`; the importer never needs the private key.
3. Once, for what landed before: stop the importer and run `alexandria encrypt-landing --identity key.txt`. Each
   plaintext file is removed only after its encrypted copy was decrypted and matched. It exits 3 when a file failed.

Read one back with `age -d -i key.txt FILE.gz.age | gunzip`. Outside the scope of this encryption: the inbox until an
upload is imported, the short-lived snapshots of live databases, the sources themselves, and backups made earlier.

## Tests

`pytest` runs the importer, masking and tagging tests. Set `CHAT_ARCHIVE_TEST_DSN` to a throwaway Postgres to
also run the end-to-end database test (CI does this with a service container).

## Upload page

`/upload` takes a ChatGPT or claude.ai export zip. The web container only writes it into the inbox
(`CHAT_ARCHIVE_INBOX`, see `chat_archive/inbox.py`): it recognises the source from `conversations.json`, refuses a
file whose SHA-256 is already in the archive or already queued, and refuses cross-site posts. The importer runs
`alexandria import-inbox` every minute, which ingests queued exports through the normal pipeline and writes a
status file with counts only. A newer export of the same account adds only new and changed conversations.

## Security

The archive holds private conversations. Run it behind your own access control: the MCP server has no login of
its own (it only answers the host names in `MCP_ALLOWED_HOSTS`), and the web UI needs a login before it listens
beyond loopback. Report vulnerabilities privately, see [SECURITY.md](SECURITY.md).

## License

Apache License 2.0, see [LICENSE](LICENSE) and [NOTICE](NOTICE).
