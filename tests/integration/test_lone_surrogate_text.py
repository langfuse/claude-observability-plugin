from __future__ import annotations

import json
from pathlib import Path

import pytest

# Claude Code transcripts can hold a lone high surrogate, written as the
# JSON escape "\ud83d".
LONE_SURROGATE = "\ud83d"


def write_tool_turn_transcript(tmp_path: Path, prompt: str, tool_output: str, assistant_text: str) -> Path:
    rows = [
        {
            "type": "user",
            "timestamp": "2026-01-01T00:00:00.000Z",
            "sessionId": "session-surrogate",
            "uuid": "user-1",
            "message": {"role": "user", "content": prompt},
        },
        {
            "type": "assistant",
            "timestamp": "2026-01-01T00:00:01.000Z",
            "sessionId": "session-surrogate",
            "uuid": "assistant-1",
            "message": {
                "id": "msg-1",
                "role": "assistant",
                "model": "claude-test",
                "content": [{"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": "make"}}],
            },
        },
        {
            "type": "user",
            "timestamp": "2026-01-01T00:00:02.000Z",
            "sessionId": "session-surrogate",
            "uuid": "result-1",
            "message": {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": tool_output}],
            },
        },
        {
            "type": "assistant",
            "timestamp": "2026-01-01T00:00:03.000Z",
            "sessionId": "session-surrogate",
            "uuid": "assistant-2",
            "message": {
                "id": "msg-2",
                "role": "assistant",
                "model": "claude-test",
                "content": [{"type": "text", "text": assistant_text}],
            },
        },
        {
            "type": "user",
            "timestamp": "2026-01-01T00:00:04.000Z",
            "sessionId": "session-surrogate",
            "uuid": "user-2",
            "message": {"role": "user", "content": "Thanks."},
        },
    ]
    transcript = tmp_path / "transcript.jsonl"
    # json.dumps writes the lone surrogate as the escape "\ud83d", as Claude Code does.
    transcript.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    return transcript


@pytest.mark.parametrize("long_field", ["tool_output", "prompt", "assistant_text"])
def test_long_text_with_lone_surrogate_is_traced(
    hook_module, fake_langfuse, isolated_hook_state, tmp_path, long_field
):
    long_text = "x" * (hook_module.MAX_CHARS + 5000) + LONE_SURROGATE + " tail"
    texts = {"prompt": "Run the build.", "tool_output": "Build log.", "assistant_text": "Build finished."}
    texts[long_field] = long_text
    transcript = write_tool_turn_transcript(
        tmp_path, texts["prompt"], texts["tool_output"], texts["assistant_text"]
    )
    config = hook_module.LangfuseConfig("public", "secret", "https://example.test", "user-1")

    emitted = hook_module.emit_new_turns_from_transcript(
        fake_langfuse, config, "session-surrogate", transcript
    )

    assert emitted == 1
    names = [observation.name for observation in fake_langfuse.observations]
    assert "Conversational Turn" in names
    assert "Tool: Bash" in names
    state = json.loads((isolated_hook_state / "langfuse_state.json").read_text(encoding="utf-8"))
    assert next(iter(state.values()))["turn_count"] == 1
