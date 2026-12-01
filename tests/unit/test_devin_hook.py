import importlib
import json


def load(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_LANGFUSE_STATE_DIR", str(tmp_path))
    import hooks.devin_langfuse_hook as m
    return importlib.reload(m)


def attrs(span):
    return {a["key"]: list(a["value"].values())[0] for a in span["attributes"]}


def test_turn_flow(monkeypatch, tmp_path):
    m = load(monkeypatch, tmp_path)
    base = {"session_id": "s1", "prompt_id": "p1"}
    [root] = m.handle({**base, "hook_event_name": "UserPromptSubmit", "prompt": "hi"}, now_ns=1000)
    assert m.handle({**base, "hook_event_name": "PreToolUse", "tool_name": "exec", "tool_input": {"c": 1}}, now_ns=2000) == []
    [tool] = m.handle({**base, "hook_event_name": "PostToolUse", "tool_name": "exec", "tool_input": {"c": 1},
                       "tool_response": {"success": False, "output": "", "error": "boom"}}, now_ns=5000)
    [closed] = m.handle({**base, "hook_event_name": "Stop", "stop_hook_active": False}, now_ns=9000)

    tid = m.trace_id_for("s1", "p1")
    assert root["traceId"] == tool["traceId"] == closed["traceId"] == tid
    assert root["spanId"] == closed["spanId"] == m.root_span_id(tid)
    assert tool["parentSpanId"] == root["spanId"]
    assert (tool["startTimeUnixNano"], tool["endTimeUnixNano"]) == ("2000", "5000")
    assert (closed["startTimeUnixNano"], closed["endTimeUnixNano"]) == ("1000", "9000")
    a = attrs(tool)
    assert a["langfuse.observation.type"] == "tool"
    assert a["langfuse.observation.level"] == "ERROR"
    assert a["langfuse.session.id"] == "s1"
    assert json.loads(attrs(closed)["langfuse.observation.output"])["tool_errors"] == 1


def test_tool_without_prior_state_is_still_parented(monkeypatch, tmp_path):
    m = load(monkeypatch, tmp_path)
    [tool] = m.handle({"session_id": "s2", "prompt_id": "p9", "hook_event_name": "PostToolUse",
                       "tool_name": "read", "tool_input": {}, "tool_response": {"success": True, "output": "x" * 50}})
    assert tool["parentSpanId"] == m.root_span_id(m.trace_id_for("s2", "p9"))


def test_truncation(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_LANGFUSE_MAX_CHARS", "10")
    m = load(monkeypatch, tmp_path)
    assert m.truncate("x" * 25).startswith("x" * 10 + "... [truncated 15")
