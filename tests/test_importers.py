import json
import zipfile

from chat_archive.importers import chatgpt, claude_ai, claude_code, codex
from chat_archive.model import TEXT, THINKING, TOOL_CALL, TOOL_RESULT


def _node(nid, parent, children, role, parts, t, **extra):
    msg = {"id": nid, "author": {"role": role}, "create_time": t,
           "content": {"content_type": "text", "parts": parts}, "metadata": extra.pop("metadata", {})}
    msg.update(extra)
    return {"id": nid, "parent": parent, "children": children, "message": msg}


def chatgpt_export(tmp_path):
    mapping = {
        "root": {"id": "root", "parent": None, "children": ["u1"], "message": None},
        "u1": _node("u1", "root", ["a1", "a1b"], "user", ["How do I run agent zero in docker?"], 1730000000),
        "a1": _node("a1", "u1", ["u2"], "assistant", ["Use a Dockerfile."], 1730000010, metadata={"model_slug": "gpt-4o"}),
        "a1b": _node("a1b", "u1", [], "assistant", ["An abandoned regeneration."], 1730000011),
        "u2": _node("u2", "a1", ["t1"], "user", ["My key is sk-proj-abcdefghijklmnopqrstuvwxyz123456"], 1730000020),
        "t1": {"id": "t1", "parent": "u2", "children": ["a2"], "message": {
            "id": "t1", "author": {"role": "assistant"}, "recipient": "python", "create_time": 1730000030,
            "content": {"content_type": "code", "text": "print(1)"}, "metadata": {}}},
        "a2": _node("a2", "t1", [], "assistant", ["Done."], 1730000040),
    }
    conv = [{"id": "conv-1", "title": "Agent Zero in Docker", "create_time": 1730000000, "update_time": 1730000040,
             "mapping": mapping, "current_node": "a2", "default_model_slug": "gpt-4o"}]
    z = tmp_path / "export.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("conversations.json", json.dumps(conv))
    return z


def test_chatgpt_follows_the_active_branch(tmp_path):
    convs = list(chatgpt.parse(chatgpt_export(tmp_path)))
    assert len(convs) == 1
    c = convs[0]
    assert c.external_id == "conv-1" and c.title == "Agent Zero in Docker" and c.model == "gpt-4o"
    texts = [m.text for m in c.messages]
    assert "An abandoned regeneration." not in texts
    assert texts[0].startswith("How do I run agent zero")
    assert c.meta["other_branch_messages"] == 1
    assert [m.kind for m in c.messages] == [TEXT, TEXT, TEXT, TOOL_CALL, TEXT]
    assert c.messages[3].name == "python"
    assert c.created_at.year == 2024


def test_claude_ai_export(tmp_path):
    data = [{"uuid": "c1", "name": "Planning", "created_at": "2024-10-01T10:00:00Z", "updated_at": "2024-10-01T11:00:00Z",
             "chat_messages": [
                 {"uuid": "m1", "sender": "human", "text": "hello", "content": [{"type": "text", "text": "hello"}],
                  "created_at": "2024-10-01T10:00:00Z", "attachments": [{"file_name": "a.txt", "extracted_content": "notes"}]},
                 {"uuid": "m2", "sender": "assistant", "content": [{"type": "thinking", "thinking": "hmm"},
                                                                    {"type": "text", "text": "hi"}],
                  "created_at": "2024-10-01T10:00:05Z"}]}]
    p = tmp_path / "conversations.json"
    p.write_text(json.dumps(data))
    [c] = list(claude_ai.parse(p))
    assert c.source == "claude-ai" and c.title == "Planning"
    assert [(m.role, m.kind) for m in c.messages] == [("user", TEXT), ("user", TEXT), ("assistant", THINKING), ("assistant", TEXT)]
    assert "notes" in c.messages[1].text


def test_claude_code_transcript(tmp_path):
    d = tmp_path / "proj"
    d.mkdir()
    lines = [
        {"type": "mode", "mode": "x", "sessionId": "s1"},
        {"type": "user", "sessionId": "s1", "uuid": "u1", "timestamp": "2026-12-01T10:00:00Z", "cwd": "/work",
         "message": {"role": "user", "content": "build the archive"}},
        {"type": "assistant", "sessionId": "s1", "uuid": "a1", "timestamp": "2026-12-01T10:00:05Z",
         "message": {"role": "assistant", "model": "claude-x",
                     "content": [{"type": "thinking", "thinking": "plan"}, {"type": "text", "text": "ok"},
                                 {"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}]}},
        {"type": "user", "sessionId": "s1", "uuid": "u2", "timestamp": "2026-12-01T10:00:06Z",
         "message": {"role": "user", "content": [{"type": "tool_result", "content": "file.txt"}]}},
        {"type": "user", "sessionId": "s1", "uuid": "u3", "isMeta": True, "message": {"role": "user", "content": "meta"}},
        {"type": "ai-title", "sessionId": "s1", "aiTitle": "Build the archive"},
        {"type": "api-request-blob", "sessionId": "s1", "message": {"role": "user", "content": "should be ignored"}},
    ]
    (d / "s1.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    [c] = list(claude_code.parse(tmp_path))
    assert c.external_id == "s1" and c.title == "Build the archive" and c.model == "claude-x" and c.project == "/work"
    assert [(m.role, m.kind) for m in c.messages] == [("user", TEXT), ("assistant", THINKING), ("assistant", TEXT),
                                                     ("assistant", TOOL_CALL), ("tool", TOOL_RESULT)]
    assert all("should be ignored" not in m.text and m.text != "meta" for m in c.messages)


def test_codex_session(tmp_path):
    lines = [
        {"timestamp": "2026-11-01T09:00:00Z", "type": "session_meta", "payload": {"id": "sess-9", "cwd": "/repo", "timestamp": "2026-11-01T09:00:00Z"}},
        {"timestamp": "2026-11-01T09:00:01Z", "type": "turn_context", "payload": {"model": "gpt-5-codex"}},
        {"timestamp": "2026-11-01T09:00:02Z", "type": "response_item", "payload": {"type": "message", "role": "user",
                                                                                   "content": [{"type": "input_text", "text": "<environment_context>x</environment_context>"}]}},
        {"timestamp": "2026-11-01T09:00:03Z", "type": "response_item", "payload": {"type": "message", "role": "user",
                                                                                   "content": [{"type": "input_text", "text": "fix the tests"}]}},
        {"timestamp": "2026-11-01T09:00:04Z", "type": "response_item", "payload": {"type": "custom_tool_call", "name": "apply_patch", "input": "diff", "call_id": "c1"}},
        {"timestamp": "2026-11-01T09:00:05Z", "type": "response_item", "payload": {"type": "custom_tool_call_output", "output": "ok", "call_id": "c1"}},
        {"timestamp": "2026-11-01T09:00:06Z", "type": "response_item", "payload": {"type": "message", "role": "assistant",
                                                                                   "content": [{"type": "output_text", "text": "fixed"}]}},
    ]
    f = tmp_path / "rollout-1.jsonl"
    f.write_text("\n".join(json.dumps(x) for x in lines))
    [c] = list(codex.parse(tmp_path))
    assert c.external_id == "sess-9" and c.model == "gpt-5-codex" and c.title == "fix the tests" and c.project == "/repo"
    assert [(m.role, m.kind) for m in c.messages] == [("user", TEXT), ("assistant", TOOL_CALL), ("tool", TOOL_RESULT), ("assistant", TEXT)]


def test_claude_code_subagents_are_their_own_conversations(tmp_path):
    main = tmp_path / "proj"
    sub = main / "s1" / "subagents"
    sub.mkdir(parents=True)
    (main / "s1.jsonl").write_text(json.dumps({"type": "user", "sessionId": "s1", "uuid": "u1",
                                               "message": {"role": "user", "content": "main task"}}) + "\n")
    (sub / "agent-a1.jsonl").write_text(json.dumps({"type": "user", "sessionId": "s1", "agentId": "a1", "isSidechain": True,
                                                    "uuid": "x1", "message": {"role": "user", "content": "sub task"}}) + "\n")
    convs = {c.external_id: c for c in claude_code.parse(tmp_path)}
    assert set(convs) == {"s1", "s1/agent-a1"}
    assert convs["s1"].messages[0].text == "main task"
    assert convs["s1/agent-a1"].meta["parent_session"] == "s1"
