"""Alexandria command line (installed as alexandria, and as chat-archive for existing deployments).

    alexandria migrate
    alexandria import chatgpt ~/Downloads/chatgpt-export.zip
    alexandria import claude-code ~/.claude/projects
    alexandria import-inbox /inbox              (exports uploaded through the web UI)
    alexandria stats
    alexandria search "agent zero docker"
    alexandria serve-mcp --port 8000
    alexandria serve-web --port 8080

Environment: CHAT_ARCHIVE_DSN (Postgres), CHAT_ARCHIVE_LANDING (landing zone directory),
CHAT_ARCHIVE_TAG_RULES (tag rules YAML), CHAT_ARCHIVE_INBOX (upload inbox, default /inbox), CHAT_ARCHIVE_HIDE_TAG_PREFIXES (default client:).
Output never contains message text except search snippets, which are masked.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import db, ingest
from .importers import IMPORTERS


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="alexandria", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dsn", default=os.environ.get("CHAT_ARCHIVE_DSN"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate")
    p = sub.add_parser("import")
    p.add_argument("source", choices=sorted(IMPORTERS))
    p.add_argument("path", type=Path)
    p.add_argument("--landing", type=Path, default=Path(os.environ.get("CHAT_ARCHIVE_LANDING", "landing")))
    p.add_argument("--force", action="store_true", help="re-read live files even when their hash is unchanged")
    ib = sub.add_parser("import-inbox", help="import exports queued by the web UI's upload page")
    ib.add_argument("path", type=Path, nargs="?", default=None)
    ib.add_argument("--landing", type=Path, default=Path(os.environ.get("CHAT_ARCHIVE_LANDING", "landing")))
    sub.add_parser("stats")
    s = sub.add_parser("search")
    s.add_argument("query")
    s.add_argument("--source")
    s.add_argument("--limit", type=int, default=10)
    m = sub.add_parser("serve-mcp")
    m.add_argument("--host", default="0.0.0.0")
    m.add_argument("--port", type=int, default=8000)
    w = sub.add_parser("serve-web")
    w.add_argument("--host", default="0.0.0.0")
    w.add_argument("--port", type=int, default=8080)
    args = ap.parse_args(argv)

    if args.cmd == "serve-web":
        from . import web
        web.DSN = args.dsn
        web.serve(args.host, args.port)
        return 0

    if args.cmd == "serve-mcp":
        from . import mcp_server
        mcp_server.DSN = args.dsn
        mcp_server.serve(args.host, args.port)
        return 0
    if args.cmd == "import-inbox":
        from . import inbox
        if not inbox.pending(args.path):
            return 0  # runs every minute: no database work while the inbox is empty
    if not args.dsn:
        print("error: set CHAT_ARCHIVE_DSN or --dsn", file=sys.stderr)
        return 2
    with db.connect(args.dsn) as conn:
        db.migrate(conn)
        if args.cmd == "migrate":
            print("schema ready")
        elif args.cmd == "import":
            if not args.path.exists():
                print(f"error: {args.path} does not exist", file=sys.stderr)
                return 2
            totals = ingest.run(conn, args.source, args.path.expanduser(), args.landing.expanduser(), force=args.force,
                                skip_unreadable=True)
            for k, v in sorted(totals.items()):
                print(f"{k:<28} {v}")
            if totals[ingest.SKIPPED]:
                return 3  # the rest was imported; a nonzero exit keeps the skipped files visible to the caller
        elif args.cmd == "import-inbox":
            from . import inbox
            inbox.process(conn, args.landing.expanduser(), args.path)
        elif args.cmd == "stats":
            for r in db.stats(conn):
                print(f"{r['source']:<12} {r['conversations']:>6} conversations {r['messages'] or 0:>8} messages "
                      f"{r['secrets_masked'] or 0:>5} masked  {str(r['first'])[:10]} .. {str(r['last'])[:10]}")
        elif args.cmd == "search":
            from .tags import hidden_prefixes
            for r in db.search(conn, args.query, source=args.source, limit=args.limit, hide_prefixes=hidden_prefixes()):
                print(f"[{r['id']}] {str(r['created_at'])[:10]} {r['source']:<11} {r['hits']:>3} hits  {r['title'] or ''}")
                print(f"      {r['snippet'].replace(chr(10), ' ')[:200]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
