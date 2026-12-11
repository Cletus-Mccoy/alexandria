"""Hermes, OpenClaw and Tropilla importers against small SQLite databases shaped like theirs."""
import json
import sqlite3

import zstandard

from chat_archive.importers import hermes, openclaw, tropilla
from chat_archive.importers._io import sqlite_snapshot
from chat_archive.model import TEXT, THINKING, TOOL_CALL, TOOL_RESULT, ts


def _db(path, ddl, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path)
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript(ddl)
    for sql, values in rows:
        c.executemany(sql, values)
    c.commit()
    return c  # left open, so the WAL holds the data like a running agent's database


def test_snapshot_reads_the_wal_and_leaves_no_copy(tmp_path):
    live = _db(tmp_path / "live.db", "CREATE TABLE t (x);", [("INSERT INTO t VALUES (?)", [(1,), (2,)])])
    assert (tmp_path / "live.db-wal").exists()
    with sqlite_snapshot(tmp_path / "live.db") as snap:
        assert sqlite3.connect(snap).execute("SELECT count(*) FROM t").fetchone()[0] == 2
        tmpdir = snap.parent
    assert not tmpdir.exists()
    live.close()


def test_corrupt_timestamps_are_dropped():
    assert ts(1.4e274) is None and ts(-7.7e128) is None and ts(1791402142.7).year == 2026


def test_hermes_sessions(tmp_path):
    live = _db(tmp_path / "data" / "state.db", """
        CREATE TABLE sessions (id, source, title, display_name, model, started_at, ended_at, last_activity_at,
                               parent_session_id, cwd, profile_name);
        CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id, role, content, tool_calls, tool_name, timestamp,
                               reasoning, reasoning_content, active, compacted, display_kind);""", [
        ("INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?)", [
            ("s1", "tui", "Disk check", None, "qwen", 1791402142.7, None, 1791402200.0, None, "/work", "default"),
            ("s2", "cron", None, None, None, 1791402142.7, None, None, None, None, None)]),
        ("INSERT INTO messages (session_id, role, content, tool_calls, tool_name, timestamp, reasoning, active, compacted) VALUES (?,?,?,?,?,?,?,?,?)", [
            ("s1", "session_meta", None, None, None, 1791402142.0, None, 1, 0),
            ("s1", "user", "check the disks", None, None, 1.4e274, None, 1, 0),
            ("s1", "assistant", "", json.dumps([{"function": {"name": "terminal", "arguments": "{\"cmd\": \"df\"}"}}]), None, 1791402150.0, "look first", 1, 0),
            ("s1", "tool", "/dev/sda1 40%", None, "terminal", 1791402151.0, None, 1, 0),
            ("s1", "assistant", "rewound answer", None, None, 1791402152.0, None, 0, 0),
            ("s1", "assistant", "older answer, summarised", None, None, 1791402153.0, None, 0, 1),
            ("s1", "assistant", "40% used", None, None, 1791402154.0, None, 1, 0),
            ("s2", "assistant", "no user here", None, None, 1791402154.0, None, 1, 0)])])
    f = hermes.files(tmp_path / "data")[0]
    with hermes.snapshot(f) as snap:
        [c] = list(hermes.parse(f, snap))
    assert c.external_id == "s1" and c.title == "Disk check" and c.project == "/work" and c.meta["channel"] == "tui"
    assert [(m.role, m.kind, m.name) for m in c.messages] == [
        ("user", TEXT, None), ("assistant", THINKING, None), ("assistant", TOOL_CALL, "terminal"),
        ("tool", TOOL_RESULT, "terminal"), ("assistant", TEXT, None), ("assistant", TEXT, None)]
    assert c.messages[0].created_at is None and c.messages[4].meta == {"compacted": True}
    assert all(m.text != "rewound answer" for m in c.messages)
    live.close()


def _z(data: bytes) -> bytes:
    return zstandard.ZstdCompressor().compress(data)


def _ev(i, typ, **kw):
    return {"id": f"e{i}", "type": typ, "timestamp": f"2026-11-0{1 + i % 8}T10:00:00Z", **kw}


def test_openclaw_merges_cold_archived_and_live_events(tmp_path):
    agent = tmp_path / "agents" / "coder"
    cold = [_ev(0, "session", cwd="/repo"), _ev(1, "message", message={"role": "user", "content": "build it"})]
    (agent / "sessions" / "cold").mkdir(parents=True)
    (agent / "sessions" / "cold" / "abc.jsonl.zst").write_bytes(_z("\n".join(json.dumps(e) for e in cold).encode()))
    archived = [cold[1], _ev(2, "message", message={"role": "assistant", "model": "m1", "content": [
        {"type": "thinking", "thinking": "plan"}, {"type": "toolCall", "name": "exec", "arguments": {"cmd": "make"}}]})]
    live_events = [
        (json.dumps(_ev(3, "message", message={"role": "toolResult", "toolName": "exec", "content": [{"type": "text", "text": "ok"}]})), None),
        (None, _z(json.dumps(_ev(4, "message", message={"role": "assistant", "content": [{"type": "text", "text": "built"}]})).encode())),
        (json.dumps(_ev(5, "custom", customType="x", data={})), None)]
    live = _db(agent / "agent" / "openclaw-agent.sqlite", """
        CREATE TABLE session_windows (session_id, session_key, started_at, ended_at, status, channel);
        CREATE TABLE transcript_events (session_id, seq, event_json, event_zstd);
        CREATE TABLE session_transcript_archives (session_id, generation, encoding, archive_blob);
        CREATE TABLE session_transcript_cold_archives (session_id, archive_name, storage, last_seq, archive_blob);""", [
        ("INSERT INTO session_windows VALUES (?,?,?,?,?,?)", [("s1", "agent:coder:main", 1792252043800, None, "done", None)]),
        ("INSERT INTO session_transcript_cold_archives VALUES (?,?,?,?,?)", [("s1", "abc.jsonl.zst", "file", 1, None)]),
        ("INSERT INTO session_transcript_archives VALUES (?,?,?,?)", [("s1", 1, "zstd", _z("\n".join(json.dumps(e) for e in archived).encode()))]),
        ("INSERT INTO transcript_events VALUES ('s1', ?, ?, ?)", [(i, j, z) for i, (j, z) in enumerate(live_events)])])
    [f] = openclaw.files(tmp_path)
    with openclaw.snapshot(f) as snap:
        [c] = list(openclaw.parse(f, snap))
    assert c.external_id == "coder/s1" and c.project == "/repo" and c.model == "m1" and c.title == "build it"
    assert c.meta == {"agent": "coder", "session_key": "agent:coder:main"}
    assert [(m.role, m.kind, m.name) for m in c.messages] == [  # e1 sits in cold and archived: kept once
        ("user", TEXT, None), ("assistant", THINKING, None), ("assistant", TOOL_CALL, "exec"),
        ("tool", TOOL_RESULT, "exec"), ("assistant", TEXT, None)]
    live.close()


def test_tropilla_rebuilds_messages_from_the_event_stream(tmp_path):
    ev = [
        {"type": "RUN_STARTED"}, {"type": "USER_MESSAGE", "text": "check the forge"},
        {"type": "REASONING_CONTENT", "messageId": "m1", "delta": "first "}, {"type": "REASONING_CONTENT", "messageId": "m1", "delta": "look"},
        {"type": "TOOL_CALL_START", "toolCallId": "t1", "name": "http"}, {"type": "TOOL_CALL_ARGS", "toolCallId": "t1", "delta": "{\"url\":"},
        {"type": "TOOL_CALL_ARGS", "toolCallId": "t1", "delta": " \"/\"}"}, {"type": "TOOL_CALL_END", "toolCallId": "t1"},
        {"type": "TOOL_CALL_RESULT", "toolCallId": "t1", "content": "200 OK"},
        {"type": "TEXT_MESSAGE_START", "messageId": "m2", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "messageId": "m2", "delta": "It is "}, {"type": "TEXT_MESSAGE_CONTENT", "messageId": "m2", "delta": "up."},
        {"type": "TEXT_MESSAGE_END", "messageId": "m2"}, {"type": "ACTIVITY", "activity": "x"},
        {"type": "TEXT_MESSAGE_SNAPSHOT", "messageId": "m3", "fromAgent": "codex", "text": "Agrees."},
        {"type": "RUN_ERROR", "message": "timeout"}]
    live = _db(tmp_path / "data" / "hub.db", """
        CREATE TABLE projects (id, name, created_at);
        CREATE TABLE threads (id, agent_id, title, created_at, project_id);
        CREATE TABLE events (thread_id, seq, run_id, type, json, ts);""", [
        ("INSERT INTO projects VALUES (?,?,?)", [("p1", "homelab", 0)]),
        ("INSERT INTO threads VALUES (?,?,?,?,?)", [("th1", "agent-zero", "Forge check", 1794143852467, "p1"),
                                                     ("th2", "codex", "empty", 1794143852467, None)]),
        ("INSERT INTO events VALUES ('th1', ?, 'r1', ?, ?, ?)",
         [(i, e["type"], json.dumps({**e, "seq": i, "ts": 1794143852467 + i}), 1794143852467 + i) for i, e in enumerate(ev)])])
    [f] = tropilla.files(tmp_path / "data")
    with tropilla.snapshot(f) as snap:
        [c] = list(tropilla.parse(f, snap))
    assert c.title == "Forge check" and c.project == "homelab" and c.meta == {"agent": "agent-zero"}
    assert [(m.role, m.kind, m.name, m.text) for m in c.messages] == [
        ("user", TEXT, None, "check the forge"), ("assistant", THINKING, None, "first look"),
        ("assistant", TOOL_CALL, "http", '{"url": "/"}'), ("tool", TOOL_RESULT, "http", "200 OK"),
        ("assistant", TEXT, None, "It is up."), ("assistant", TEXT, None, "Agrees."), ("tool", TOOL_RESULT, "run_error", "timeout")]
    assert c.messages[5].meta == {"from_agent": "codex"}
    live.close()
