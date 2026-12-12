# Security policy

## Reporting a vulnerability

Please report it **privately**, and do not open a public issue.

- **Preferred:** use this repository's private vulnerability reporting: *Security → Report a vulnerability* (a GitHub security advisory). Only the maintainers can see it, and we can work on a fix with you in a private fork.
- **By e-mail:** security@kadanskonsult.be

Include what you found, how to reproduce it (the smallest export, request or config that shows it), the commit or image you tested and what you think an attacker gains. Please do not test against an archive you do not own, and do not read or change other people's conversations.

**What to expect:** an acknowledgement within 3 working days, an assessment within 10, and a fix or a dated plan for confirmed issues as quickly as we can. We will tell you when it is released and credit you in the release notes if you wish. We ask for coordinated disclosure: please give us a reasonable time (90 days at most) before you publish.

## Supported versions

Only the latest commit on `main` receives fixes while the project is pre-1.0.

## Scope

In scope: the importers (`chat_archive/importers/`), the secret masking (`chat_archive/secrets.py`), the web UI and its upload page (`chat_archive/web.py`, `chat_archive/inbox.py`), the MCP server (`chat_archive/mcp_server.py`), the container image and the documentation where it would lead someone to an insecure setup. The interesting ones: a secret that survives masking into the database, a crafted export that escapes the landing zone or the inbox (path traversal, zip bombs), cross-site scripting in the rendered conversations, a way past the web login or the cross-site upload check, and hidden conversations reachable without asking for their tag.

Out of scope: a hostile operator of the machine the archive runs on, an MCP server exposed on a network you do not control without access control in front of it (see below), and findings in the tools whose exports are imported (report those to their projects).

## Design notes

- **The database holds masked text only.** Every importer goes through one ingest path that replaces API keys, tokens, private keys, credentials in URLs and `key = value` secrets with `[masked:<kind>]` before anything is stored. Masking is pattern based: it lowers the risk, it does not make the archive safe to publish.
- **The landing zone keeps the originals unmasked.** Exports are stored once, by SHA-256, and never rewritten. Protect that directory like the conversations themselves.
- **The MCP server has no login of its own.** It answers only the host names in `MCP_ALLOWED_HOSTS` (default: localhost), which defeats DNS rebinding; put it behind your own access control before exposing it beyond loopback.
- **The web UI is read-only and server-rendered**: no JavaScript, a strict Content-Security-Policy, markdown rendered with raw HTML switched off. It refuses to listen beyond loopback without HTTP basic auth (`CHAT_ARCHIVE_WEB_USER`, password from a file named by `CHAT_ARCHIVE_WEB_PASSWORD_FILE`). Use TLS (a reverse proxy) when exposing it.
- **The upload page only writes into an inbox.** It recognises the export type, refuses duplicates by hash and refuses cross-site posts; a separate importer process ingests the inbox.
- **Tags can hide conversations.** Tags with a hidden prefix (default `client:`) stay out of search and lists unless asked for by name.
- **Live SQLite databases are never opened in place.** Importers copy the database and its WAL to a private temp dir and read the checked copy.
- Tests use synthetic fixtures only; no real conversation is part of this repository.
