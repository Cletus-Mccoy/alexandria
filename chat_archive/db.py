"""Postgres storage: files, conversations, messages (masked text only), full-text search."""
from __future__ import annotations

import json

import psycopg
from psycopg.rows import dict_row

from .model import TEXT, Conversation
from .tags import match

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    id            bigserial PRIMARY KEY,
    source        text NOT NULL,
    original_name text NOT NULL,
    live_key      text,
    sha256        text NOT NULL,
    size          bigint NOT NULL,
    landing_path  text NOT NULL,
    landing_mode  text NOT NULL,
    received_at   timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source, sha256)
);
CREATE UNIQUE INDEX IF NOT EXISTS files_live_key ON files (source, live_key) WHERE live_key IS NOT NULL;
-- Size and mtime of a live file at its last successful import: an unchanged file is skipped without being read
-- (card 1613). Rows from before this migration have NULLs, so their files are read (and hashed) once more.
ALTER TABLE files ADD COLUMN IF NOT EXISTS src_size bigint;
ALTER TABLE files ADD COLUMN IF NOT EXISTS src_mtime_ns bigint;

CREATE TABLE IF NOT EXISTS conversations (
    id              bigserial PRIMARY KEY,
    source          text NOT NULL,
    external_id     text NOT NULL,
    title           text,
    created_at      timestamptz,
    updated_at      timestamptz,
    model           text,
    project         text,
    file_id         bigint REFERENCES files(id) ON DELETE SET NULL,
    tags            text[] NOT NULL DEFAULT '{}',
    secrets_masked  integer NOT NULL DEFAULT 0,
    message_count   integer NOT NULL DEFAULT 0,
    meta            jsonb NOT NULL DEFAULT '{}',
    imported_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source, external_id)
);
CREATE INDEX IF NOT EXISTS conversations_time ON conversations (source, created_at);
CREATE INDEX IF NOT EXISTS conversations_tags ON conversations USING gin (tags);

CREATE TABLE IF NOT EXISTS messages (
    conversation_id bigint NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    seq             integer NOT NULL,
    external_id     text,
    role            text NOT NULL,
    kind            text NOT NULL,
    name            text,
    created_at      timestamptz,
    text            text NOT NULL,
    meta            jsonb NOT NULL DEFAULT '{}',
    tsv             tsvector GENERATED ALWAYS AS (to_tsvector('simple', coalesce(name, '') || ' ' || text)) STORED,
    PRIMARY KEY (conversation_id, seq)
);
CREATE INDEX IF NOT EXISTS messages_tsv ON messages USING gin (tsv);
"""


def connect(dsn: str) -> psycopg.Connection:
    return psycopg.connect(dsn, row_factory=dict_row, autocommit=False)


def migrate(conn: psycopg.Connection) -> None:
    with conn.cursor() as cur:
        cur.execute(SCHEMA)
    conn.commit()


def record_file(conn, source: str, original_name: str, live_key: str | None, landed, mode: str) -> int:
    with conn.cursor() as cur:
        if live_key:
            cur.execute("""
                INSERT INTO files (source, original_name, live_key, sha256, size, landing_path, landing_mode)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (source, live_key) WHERE live_key IS NOT NULL DO UPDATE
                  SET sha256 = EXCLUDED.sha256, size = EXCLUDED.size, landing_path = EXCLUDED.landing_path, received_at = now()
                RETURNING id""", (source, original_name, live_key, landed.sha256, landed.size, landed.landing_path, mode))
        else:
            cur.execute("""
                INSERT INTO files (source, original_name, sha256, size, landing_path, landing_mode)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (source, sha256) DO UPDATE SET original_name = files.original_name
                RETURNING id""", (source, original_name, landed.sha256, landed.size, landed.landing_path, mode))
        return cur.fetchone()["id"]


def file_unchanged(conn, source: str, live_key: str, sha256: str) -> bool:
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM files WHERE source = %s AND live_key = %s AND sha256 = %s", (source, live_key, sha256))
        return cur.fetchone() is not None


def file_stat_unchanged(conn, source: str, live_key: str, size: int, mtime_ns: int) -> bool:
    """True when a live file has the size and mtime recorded at its last successful import."""
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM files WHERE source = %s AND live_key = %s AND src_size = %s AND src_mtime_ns = %s",
                    (source, live_key, size, mtime_ns))
        return cur.fetchone() is not None


def record_stat(conn, source: str, live_key: str, size: int, mtime_ns: int) -> None:
    """Remember a live file's size and mtime; committed with the rest of that file's import."""
    with conn.cursor() as cur:
        cur.execute("UPDATE files SET src_size = %s, src_mtime_ns = %s WHERE source = %s AND live_key = %s",
                    (size, mtime_ns, source, live_key))


def _clean(value):
    """Postgres text and jsonb cannot hold NUL characters (agents sometimes store them); drop them everywhere."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {_clean(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


def upsert(conn, conv: Conversation, file_id: int | None, tags: list[str], secrets_masked: int) -> str:
    """Insert or replace one conversation. Returns 'new', 'updated' or 'same'."""
    for attr in ("external_id", "title", "model", "project"):
        setattr(conv, attr, _clean(getattr(conv, attr)))
    conv.meta = _clean(conv.meta)
    for m in conv.messages:
        m.text, m.name, m.external_id, m.role, m.meta = _clean(m.text), _clean(m.name), _clean(m.external_id), _clean(m.role), _clean(m.meta)
    with conn.cursor() as cur:
        cur.execute("SELECT id, updated_at, message_count FROM conversations WHERE source = %s AND external_id = %s",
                    (conv.source, conv.external_id))
        row = cur.fetchone()
        if row and row["message_count"] == len(conv.messages) and row["updated_at"] == conv.updated_at:
            return "same"
        values = (conv.title, conv.created_at, conv.updated_at, conv.model, conv.project, file_id, tags,
                  secrets_masked, len(conv.messages), json.dumps(conv.meta, default=str))
        if row:
            cid = row["id"]
            cur.execute("""UPDATE conversations SET title=%s, created_at=%s, updated_at=%s, model=%s, project=%s, file_id=%s,
                           tags=%s, secrets_masked=%s, message_count=%s, meta=%s, imported_at=now() WHERE id=%s""", values + (cid,))
            cur.execute("DELETE FROM messages WHERE conversation_id = %s", (cid,))
            status = "updated"
        else:
            cur.execute("""INSERT INTO conversations (title, created_at, updated_at, model, project, file_id, tags, secrets_masked,
                           message_count, meta, source, external_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                        values + (conv.source, conv.external_id))
            cid = cur.fetchone()["id"]
            status = "new"
        with cur.copy("COPY messages (conversation_id, seq, external_id, role, kind, name, created_at, text, meta) FROM STDIN") as cp:
            for i, m in enumerate(conv.messages):
                cp.write_row((cid, i, m.external_id, m.role, m.kind, m.name, m.created_at, m.text,
                              json.dumps(m.meta) if m.meta else "{}"))
    return status


def move_landed(conn, old: str, new: str) -> None:
    with conn.cursor() as cur:
        cur.execute("UPDATE files SET landing_path = %s WHERE landing_path = %s", (new, old))
    conn.commit()


def retag(conn, rules) -> dict[str, int]:
    """Apply the rules to every stored conversation: an import only tags new and changed ones."""
    totals = {"conversations checked": 0, "conversations retagged": 0}
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM conversations ORDER BY id")
        for cid in [r["id"] for r in cur.fetchall()]:
            cur.execute("SELECT title, project, tags FROM conversations WHERE id = %s", (cid,))
            conv = cur.fetchone()
            if not conv:
                continue
            cur.execute("SELECT text FROM messages WHERE conversation_id = %s AND text <> '' ORDER BY seq", (cid,))
            tags = match(rules, conv["title"], conv["project"], [r["text"] for r in cur.fetchall()])
            totals["conversations checked"] += 1
            if tags != conv["tags"]:
                cur.execute("UPDATE conversations SET tags = %s WHERE id = %s", (tags, cid))
                totals["conversations retagged"] += 1
    conn.commit()
    return totals


def _hidden_filter(hide_prefixes: list[str], include_tags: list[str]) -> tuple[str, list]:
    if not hide_prefixes:
        return "", []
    # Hide a conversation when it has a tag with a hidden prefix that the caller did not ask for.
    return (" AND NOT EXISTS (SELECT 1 FROM unnest(c.tags) t WHERE (" +
            " OR ".join("t LIKE %s" for _ in hide_prefixes) + ") AND NOT (t = ANY(%s)))",
            [p + "%" for p in hide_prefixes] + [include_tags])


def search(conn, query: str, *, source: str | None = None, since=None, until=None, kinds=(TEXT,),
           tag: str | None = None, hide_prefixes=(), include_tags=(), limit: int = 10, offset: int = 0,
           marks: tuple[str, str] = ("<b>", "</b>")) -> list[dict]:
    where, params = ["m.tsv @@ q", "m.kind = ANY(%s)"], [list(kinds)]
    if source:
        where.append("c.source = %s"); params.append(source)
    if since:
        where.append("c.created_at >= %s"); params.append(since)
    if until:
        where.append("c.created_at < %s"); params.append(until)
    if tag:
        where.append("%s = ANY(c.tags)"); params.append(tag)
    hidden_sql, hidden_params = _hidden_filter(list(hide_prefixes), list(include_tags) + ([tag] if tag else []))
    sql = f"""
        WITH q AS (SELECT websearch_to_tsquery('simple', %s) AS q),
        hits AS (
            SELECT m.conversation_id, m.seq, ts_rank(m.tsv, q.q) AS rank
            FROM messages m JOIN conversations c ON c.id = m.conversation_id, q
            WHERE {' AND '.join(where)}{hidden_sql}
        ),
        best AS (
            SELECT DISTINCT ON (conversation_id) conversation_id, seq, rank,
                   count(*) OVER (PARTITION BY conversation_id) AS hits
            FROM hits ORDER BY conversation_id, rank DESC
        )
        SELECT c.id, c.source, c.title, c.created_at, c.model, c.project, c.tags, b.hits, b.seq, round(b.rank::numeric, 4) AS rank,
               ts_headline('simple', m.text, q.q, %s) AS snippet
        FROM best b JOIN conversations c ON c.id = b.conversation_id
             JOIN messages m ON m.conversation_id = b.conversation_id AND m.seq = b.seq, q
        ORDER BY b.rank DESC, c.created_at DESC
        OFFSET %s LIMIT %s"""
    headline = f'MaxWords=40, MinWords=15, MaxFragments=2, StartSel="{marks[0]}", StopSel="{marks[1]}"'
    with conn.cursor() as cur:
        cur.execute(sql, [query] + params + hidden_params + [headline, offset, limit])
        return cur.fetchall()


def get_conversation(conn, conversation_id: int, *, offset: int = 0, limit: int = 50, kinds=None,
                     hide_prefixes=(), include_tags=()) -> dict | None:
    hidden_sql, hidden_params = _hidden_filter(list(hide_prefixes), list(include_tags))
    with conn.cursor() as cur:
        cur.execute(f"SELECT c.* FROM conversations c WHERE c.id = %s{hidden_sql}", [conversation_id] + hidden_params)
        conv = cur.fetchone()
        if not conv:
            return None
        kind_sql, kparams = ("AND kind = ANY(%s)", [list(kinds)]) if kinds else ("", [])
        cur.execute(f"""SELECT seq, role, kind, name, created_at, text FROM messages WHERE conversation_id = %s {kind_sql}
                        ORDER BY seq OFFSET %s LIMIT %s""", [conversation_id] + kparams + [offset, limit])
        conv["messages"] = cur.fetchall()
    return conv


def stats(conn) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute("""SELECT source, count(*) AS conversations, sum(message_count) AS messages,
                              sum(secrets_masked) AS secrets_masked, min(created_at) AS first, max(created_at) AS last
                       FROM conversations GROUP BY source ORDER BY source""")
        return cur.fetchall()


def list_conversations(conn, *, source: str | None = None, tag: str | None = None, since=None, until=None,
                       hide_prefixes=(), include_tags=(), offset: int = 0, limit: int = 50) -> list[dict]:
    """Newest first, for browsing without a query."""
    where, params = ["true"], []
    if source:
        where.append("c.source = %s"); params.append(source)
    if tag:
        where.append("%s = ANY(c.tags)"); params.append(tag)
    if since:
        where.append("c.created_at >= %s"); params.append(since)
    if until:
        where.append("c.created_at < %s"); params.append(until)
    hidden_sql, hidden_params = _hidden_filter(list(hide_prefixes), list(include_tags) + ([tag] if tag else []))
    with conn.cursor() as cur:
        cur.execute(f"""SELECT c.id, c.source, c.title, c.created_at, c.model, c.project, c.tags, c.message_count
                        FROM conversations c WHERE {' AND '.join(where)}{hidden_sql}
                        ORDER BY c.created_at DESC NULLS LAST, c.id DESC OFFSET %s LIMIT %s""",
                    params + hidden_params + [offset, limit])
        return cur.fetchall()


def tags_in_use(conn) -> list[str]:
    with conn.cursor() as cur:
        cur.execute("SELECT DISTINCT unnest(tags) AS t FROM conversations ORDER BY 1")
        return [r["t"] for r in cur.fetchall()]
