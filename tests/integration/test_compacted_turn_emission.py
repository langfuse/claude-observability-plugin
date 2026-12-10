from __future__ import annotations

import json
from pathlib import Path
from typing import Any

PROMPT_AT = "2026-11-04T14:11:56.232Z"

# A precomputed auto-compaction lands between the prompt and the first reply;
# its summary row carries the time the summary was built in the background.
PROMPT_ROWS: list[dict[str, Any]] = [
    {
        "type": "user",
        "uuid": "prompt",
        "timestamp": PROMPT_AT,
        "message": {"role": "user", "content": "Fix the failing test."},
    },
]
COMPACTION_AND_REPLY_ROWS: list[dict[str, Any]] = [
    {
        "type": "system",
        "subtype": "compact_boundary",
        "uuid": "boundary",
        "timestamp": "2026-11-04T14:11:56.849Z",
        "compactMetadata": {"trigger": "auto", "precomputed": True},
    },
    {
        "type": "user",
        "uuid": "summary",
        "timestamp": "2026-11-04T00:59:23.276Z",
        "isCompactSummary": True,
        "message": {"role": "user", "content": "This session is being continued from a previous conversation..."},
    },
    {
        "type": "assistant",
        "uuid": "a1",
        "timestamp": "2026-11-04T14:12:18.000Z",
        "message": {"id": "msg-1", "role": "assistant", "content": [{"type": "text", "text": "Looking."}]},
    },
    {
        "type": "assistant",
        "uuid": "a2",
        "timestamp": "2026-11-04T14:13:32.671Z",
        "message": {"id": "msg-2", "role": "assistant", "content": [{"type": "text", "text": "Fixed."}]},
    },
]
NEXT_TURN_ROWS: list[dict[str, Any]] = [
    {
        "type": "user",
        "uuid": "prompt-2",
        "timestamp": "2026-11-04T14:20:00.000Z",
        "message": {"role": "user", "content": "Now run the linter."},
    },
    {
        "type": "assistant",
        "uuid": "a3",
        "timestamp": "2026-11-04T14:20:05.000Z",
        "message": {"id": "msg-3", "role": "assistant", "content": [{"type": "text", "text": "Clean."}]},
    },
]


def append_rows(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")


def turn_roots(fake_langfuse) -> list:
    return [o for o in fake_langfuse.observations if o.name == "Conversational Turn"]


def test_compacted_turn_starts_at_the_prompt_across_stop_runs(
    hook_module,
    fake_langfuse,
    isolated_hook_state,
    tmp_path,
):
    transcript = tmp_path / "session.jsonl"
    config = hook_module.LangfuseConfig("public", "secret", "https://example.test", "user-1")

    # The prompt's Stop holds its turn open; the compaction and replies follow.
    append_rows(transcript, PROMPT_ROWS)
    assert hook_module.emit_new_turns_from_transcript(fake_langfuse, config, "session-compacted", transcript) == 0

    append_rows(transcript, COMPACTION_AND_REPLY_ROWS)
    emitted = hook_module.emit_new_turns_from_transcript(
        fake_langfuse, config, "session-compacted", transcript, flush_deferred_agent_turns=True,
    )

    assert emitted == 1
    [root] = turn_roots(fake_langfuse)
    assert root._otel_span.start_time == hook_module.to_otel_nanoseconds(hook_module.parse_timestamp(PROMPT_AT))
    assert root.kwargs["input"] == {"role": "user", "content": "Fix the failing test."}
    state = json.loads((isolated_hook_state / "langfuse_state.json").read_text(encoding="utf-8"))
    assert next(iter(state.values()))["turn_numbers"] == {"prompt": 1}


def test_session_history_keeps_the_compacted_turn(hook_module, tmp_path):
    transcript = tmp_path / "session.jsonl"
    append_rows(transcript, PROMPT_ROWS + COMPACTION_AND_REPLY_ROWS + NEXT_TURN_ROWS)

    history = hook_module.build_session_history(transcript)

    assert history.prefix_for_turn("prompt") == []
    prefix = history.prefix_for_turn("prompt-2")
    assert prefix[0] == {"role": "user", "content": "Fix the failing test."}
    assert len(prefix) == 3


def test_turn_opened_by_a_summary_keeps_its_boundary_start_across_stop_runs(
    hook_module,
    fake_langfuse,
    isolated_hook_state,
    tmp_path,
):
    transcript = tmp_path / "session.jsonl"
    config = hook_module.LangfuseConfig("public", "secret", "https://example.test", "user-1")
    finished_turn = [
        {
            "type": "user",
            "uuid": "prompt",
            "timestamp": "2026-11-04T10:00:00.000Z",
            "message": {"role": "user", "content": "Say hello."},
        },
        {
            "type": "assistant",
            "uuid": "a1",
            "timestamp": "2026-11-04T10:00:05.000Z",
            "message": {"id": "msg-1", "role": "assistant", "content": [{"type": "text", "text": "Hello."}]},
        },
    ]
    boundary, summary, resumed_reply = COMPACTION_AND_REPLY_ROWS[0], COMPACTION_AND_REPLY_ROWS[1], COMPACTION_AND_REPLY_ROWS[2]

    # The boundary is written in one run, its summary and the resumed work in later ones.
    append_rows(transcript, finished_turn + [boundary])
    hook_module.emit_new_turns_from_transcript(fake_langfuse, config, "session-resumed", transcript)
    append_rows(transcript, [summary, resumed_reply])
    hook_module.emit_new_turns_from_transcript(fake_langfuse, config, "session-resumed", transcript)
    hook_module.emit_new_turns_from_transcript(
        fake_langfuse, config, "session-resumed", transcript, flush_deferred_agent_turns=True,
    )

    resumed_root = next(root for root in turn_roots(fake_langfuse) if root.kwargs["input"]["content"].startswith("This session"))
    assert resumed_root._otel_span.start_time == hook_module.to_otel_nanoseconds(
        hook_module.parse_timestamp(boundary["timestamp"])
    )
