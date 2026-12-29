# AGENTS.md — Alexandria

One searchable archive of every AI conversation (ChatGPT, claude.ai, Claude Code, Codex, Agent Zero, ...).
Public repository (Apache-2.0): the code, tests and docs carry no site data (host names, domains, addresses,
paths of a real deployment) and no real conversation content. Deployments pin a commit of this repo.

## Rules

- **The database holds masked text only.** Every importer goes through `ingest.run`, which masks secrets
  before storing. Unmasked originals exist only in the landing zone. Never add a path that writes raw text to the database.
- **The landing zone is evidence.** Exports are stored once, by hash, and never rewritten (they are the
  provenance record). Only live transcripts (Claude Code, Codex) are replaced in place;
  `encrypt-landing` changes the wrapping, never the original inside it.
- **Never print conversation content** in logs, CLI output, cards or PRs. Counts, ids, dates and masked
  search snippets only. Tests use synthetic fixtures; real data stays on the machine it came from.
- **Client conversations stay apart.** Tag rules (site data, not in this repo) tag them; the MCP tools hide
  hidden-prefix tags unless asked by name. Nothing from this archive goes into any other repository.
- A new source = one module in `chat_archive/importers/` (`files`, `parse`, `SOURCE`, `LANDING_MODE`) plus a
  fixture test. Inspect a real file's structure by keys and record types only, never by content.
- Commits name the card (`(card N)`, or `(card ALX-N)` for the Alexandria board), branches are `<type>/<card>-<slug>`,
  PRs squash-merge after CI.
- The `chat-archive` command, the `chat_archive` package, the `CHAT_ARCHIVE_*` variables, the image user (uid 10001)
  and `/landing` stay as they are: running deployments depend on them.
