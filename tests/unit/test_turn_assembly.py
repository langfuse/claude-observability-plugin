from __future__ import annotations


def test_build_turns_merges_split_assistant_rows(
    hook_module,
    fixture_transcript_path,
    read_fixture_jsonl,
):
    rows = read_fixture_jsonl(fixture_transcript_path("simple_turn"))

    turns = hook_module.build_turns(rows)

    assert len(turns) == 1
    turn = turns[0]
    assert hook_module.extract_text_from_content(hook_module.get_content_from_row(turn.user_msg)) == "Say hello."
    assert len(turn.assistant_msgs) == 1
    content = hook_module.get_content_from_row(turn.assistant_msgs[0])
    assert [block["text"] for block in content] == ["Hello", "from Claude Code."]
    assert hook_module.get_usage_details_from_row(turn.assistant_msgs[0]) == {
        "input": 10,
        "output": 5,
    }


def test_build_turns_associates_tool_results_with_tool_use(
    hook_module,
    fixture_transcript_path,
    read_fixture_jsonl,
):
    rows = read_fixture_jsonl(fixture_transcript_path("tool_turn"))

    turns = hook_module.build_turns(rows)

    assert len(turns) == 1
    turn = turns[0]
    assert [len(hook_module.get_tool_use_blocks(hook_module.get_content_from_row(row))) for row in turn.assistant_msgs] == [1, 0]
    assert turn.tool_results_by_id["toolu_read_1"] == {
        "content": "# Example",
        "timestamp": "2026-01-01T00:01:02.000Z",
    }
    assert turn.tool_use_timestamps_by_id["toolu_read_1"] == "2026-01-01T00:01:01.000Z"


def test_meta_rows_do_not_start_or_flush_turns(hook_module):
    rows = [
        {
            "type": "user",
            "timestamp": "2026-01-01T00:00:00.000Z",
            "message": {"role": "user", "content": "Use a skill."},
        },
        {
            "type": "assistant",
            "timestamp": "2026-01-01T00:00:01.000Z",
            "message": {
                "id": "msg-skill",
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "toolu_skill",
                        "name": "Skill",
                        "input": {"skill": "example"},
                    }
                ],
            },
        },
        {
            "type": "user",
            "isMeta": True,
            "sourceToolUseID": "toolu_skill",
            "message": {"role": "user", "content": "Injected skill instructions"},
        },
        {
            "type": "user",
            "timestamp": "2026-01-01T00:00:02.000Z",
            "message": {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "toolu_skill",
                        "content": "Skill result",
                    }
                ],
            },
        },
    ]

    turns = hook_module.build_turns(rows)

    assert len(turns) == 1
    assert turns[0].injected_by_tool_id == {"toolu_skill": "Injected skill instructions"}
    assert turns[0].tool_results_by_id["toolu_skill"]["content"] == "Skill result"


def test_typed_non_chat_rows_with_a_chat_role_are_ignored(hook_module):
    # Claude Code also writes rows such as `api-request-blob` whose nested
    # message carries a chat role but no timestamp. They are request records,
    # not conversation rows: one must not stand in for the user prompt (the
    # turn would start at hook time) or add an extra generation.
    rows = [
        {
            "type": "user",
            "uuid": "u1",
            "timestamp": "2026-01-01T00:00:00.000Z",
            "message": {"role": "user", "content": "Say hello."},
        },
        {"type": "api-request-blob", "message": {"role": "user", "content": "Say hello."}},
        {
            "type": "assistant",
            "timestamp": "2026-01-01T00:00:01.000Z",
            "message": {"id": "msg-1", "role": "assistant", "content": [{"type": "text", "text": "Hello."}]},
        },
        {"type": "api-request-blob", "message": {"role": "assistant", "content": "Hello."}},
    ]

    turns = hook_module.build_turns(rows)

    assert len(turns) == 1
    assert turns[0].user_msg["uuid"] == "u1"
    assert hook_module.parse_timestamp(turns[0].user_msg) is not None
    assert len(turns[0].assistant_msgs) == 1
    assert hook_module.get_message_id(turns[0].assistant_msgs[0]) == "msg-1"


def test_untyped_rows_fall_back_to_the_message_role(hook_module):
    assert hook_module.get_user_or_assistant_role_from_row({"message": {"role": "user"}}) == "user"
    assert hook_module.get_user_or_assistant_role_from_row({"message": {"role": "assistant"}}) == "assistant"
    assert hook_module.get_user_or_assistant_role_from_row({"type": "api-request-blob", "message": {"role": "user"}}) is None


# Compaction rows. A precomputed summary is stamped when it was built in the
# background, so it can be hours older than its compact boundary.
def _chat_row(role: str, uuid: str, timestamp: str, content, **extra) -> dict:
    message = {"role": role, "content": content}
    if role == "assistant":
        message["id"] = f"msg-{uuid}"
    return {"type": role, "uuid": uuid, "timestamp": timestamp, "message": message, **extra}


def _tool_call(uuid: str, timestamp: str, tool_use_id: str) -> dict:
    return _chat_row(
        "assistant", uuid, timestamp,
        [{"type": "tool_use", "id": tool_use_id, "name": "Read", "input": {"file_path": "a.py"}}],
    )


def _tool_result(uuid: str, timestamp: str, tool_use_id: str) -> dict:
    return _chat_row("user", uuid, timestamp, [{"type": "tool_result", "tool_use_id": tool_use_id, "content": "x"}])


def _boundary(timestamp: str, trigger: str = "auto") -> dict:
    return {
        "type": "system",
        "subtype": "compact_boundary",
        "uuid": f"boundary-{timestamp}",
        "timestamp": timestamp,
        "compactMetadata": {"trigger": trigger, "precomputed": trigger == "auto"},
    }


def _summary(timestamp: str) -> dict:
    return _chat_row(
        "user", "summary", timestamp,
        "This session is being continued from a previous conversation...",
        isCompactSummary=True,
    )


def _turn_shape(turns) -> list:
    return [
        (turn.user_msg["uuid"], turn.user_msg["timestamp"], [row["uuid"] for row in turn.assistant_msgs])
        for turn in turns
    ]


def test_compact_summary_before_the_first_reply_stays_in_the_prompt_turn(hook_module):
    rows = [
        _chat_row("user", "prompt", "2026-11-04T14:11:56.232Z", "Fix the failing test."),
        _boundary("2026-11-04T14:11:56.849Z"),
        _summary("2026-11-04T00:59:23.276Z"),
        _chat_row("assistant", "a1", "2026-11-04T14:12:18.000Z", [{"type": "text", "text": "Looking."}]),
        _chat_row("assistant", "a2", "2026-11-04T14:13:32.671Z", [{"type": "text", "text": "Fixed."}]),
    ]

    turns = hook_module.build_turns(rows)

    assert _turn_shape(turns) == [("prompt", "2026-11-04T14:11:56.232Z", ["a1", "a2"])]
    assert any(row.get("isCompactSummary") for row in turns[0].rows)


def test_compact_summary_after_a_tool_result_stays_in_the_turn(hook_module):
    rows = [
        _chat_row("user", "prompt", "2026-11-04T14:00:00.000Z", "Refactor the parser."),
        _tool_call("a1", "2026-11-04T14:00:05.000Z", "toolu_1"),
        _tool_result("r1", "2026-11-04T14:00:06.000Z", "toolu_1"),
        _boundary("2026-11-04T14:05:00.000Z"),
        _summary("2026-11-04T13:10:00.000Z"),
        _chat_row("assistant", "a2", "2026-11-04T14:05:30.000Z", [{"type": "text", "text": "Done."}]),
    ]

    turns = hook_module.build_turns(rows)

    assert _turn_shape(turns) == [("prompt", "2026-11-04T14:00:00.000Z", ["a1", "a2"])]
    assert "toolu_1" in turns[0].tool_results_by_id


def test_compact_summary_after_a_pending_tool_call_stays_in_the_turn(hook_module):
    rows = [
        _chat_row("user", "prompt", "2026-11-04T14:00:00.000Z", "Refactor the parser."),
        _tool_call("a1", "2026-11-04T14:00:05.000Z", "toolu_1"),
        _boundary("2026-11-04T14:05:00.000Z"),
        _summary("2026-11-04T13:10:00.000Z"),
        _tool_result("r1", "2026-11-04T14:05:10.000Z", "toolu_1"),
        _chat_row("assistant", "a2", "2026-11-04T14:05:30.000Z", [{"type": "text", "text": "Done."}]),
    ]

    turns = hook_module.build_turns(rows)

    assert _turn_shape(turns) == [("prompt", "2026-11-04T14:00:00.000Z", ["a1", "a2"])]


def test_work_resumed_after_a_finished_turn_opens_a_turn_at_the_boundary(hook_module):
    rows = [
        _chat_row("user", "prompt", "2026-11-04T10:00:00.000Z", "Say hello."),
        _chat_row("assistant", "a1", "2026-11-04T10:00:05.000Z", [{"type": "text", "text": "Hello."}]),
        _boundary("2026-11-04T12:00:00.000Z"),
        _summary("2026-11-04T11:00:00.000Z"),
        _chat_row("assistant", "a2", "2026-11-04T12:00:30.000Z", [{"type": "text", "text": "Resuming."}]),
    ]

    turns = hook_module.build_turns(rows)

    assert _turn_shape(turns) == [
        ("prompt", "2026-11-04T10:00:00.000Z", ["a1"]),
        ("summary", "2026-11-04T12:00:00.000Z", ["a2"]),
    ]


def test_transcript_that_starts_with_a_compact_summary_opens_a_turn_at_the_boundary(hook_module):
    rows = [
        _boundary("2026-11-04T12:00:00.000Z"),
        _summary("2026-11-04T09:00:00.000Z"),
        _chat_row("assistant", "a1", "2026-11-04T12:00:30.000Z", [{"type": "text", "text": "Continuing."}]),
    ]

    turns = hook_module.build_turns(rows)

    assert _turn_shape(turns) == [("summary", "2026-11-04T12:00:00.000Z", ["a1"])]


def test_compact_summary_built_after_its_boundary_keeps_its_own_time(hook_module):
    rows = [
        _boundary("2026-11-04T12:00:00.000Z", trigger="manual"),
        _summary("2026-11-04T12:00:20.000Z"),
        _chat_row("assistant", "a1", "2026-11-04T12:00:30.000Z", [{"type": "text", "text": "Continuing."}]),
    ]

    turns = hook_module.build_turns(rows)

    assert _turn_shape(turns) == [("summary", "2026-11-04T12:00:20.000Z", ["a1"])]


def test_prompt_written_again_after_the_summary_opens_the_turn(hook_module):
    rows = [
        _chat_row("user", "prompt", "2026-11-04T14:00:00.000Z", "Fix the failing test."),
        _boundary("2026-11-04T14:00:01.000Z"),
        _summary("2026-11-04T14:00:02.000Z"),
        _chat_row("user", "prompt-again", "2026-11-04T14:00:03.000Z", "Fix the failing test."),
        _chat_row("assistant", "a1", "2026-11-04T14:00:10.000Z", [{"type": "text", "text": "Fixed."}]),
    ]

    turns = hook_module.build_turns(rows)

    assert _turn_shape(turns) == [("prompt-again", "2026-11-04T14:00:03.000Z", ["a1"])]


def test_manual_compact_between_turns_leaves_both_turns_intact(hook_module):
    rows = [
        _chat_row("user", "prompt-1", "2026-11-04T10:00:00.000Z", "Say hello."),
        _chat_row("assistant", "a1", "2026-11-04T10:00:05.000Z", [{"type": "text", "text": "Hello."}]),
        _chat_row("user", "compact-command", "2026-11-04T10:05:00.000Z", "<command-name>/compact</command-name>"),
        _boundary("2026-11-04T10:05:20.000Z", trigger="manual"),
        _summary("2026-11-04T10:05:21.000Z"),
        _chat_row("user", "compact-stdout", "2026-11-04T10:05:22.000Z", "<local-command-stdout>Compacted</local-command-stdout>"),
        _chat_row("user", "prompt-2", "2026-11-04T10:10:00.000Z", "Now say bye."),
        _chat_row("assistant", "a2", "2026-11-04T10:10:05.000Z", [{"type": "text", "text": "Bye."}]),
    ]

    turns = hook_module.build_turns(rows)

    assert _turn_shape(turns) == [
        ("prompt-1", "2026-11-04T10:00:00.000Z", ["a1"]),
        ("prompt-2", "2026-11-04T10:10:00.000Z", ["a2"]),
    ]


def test_compact_summary_after_a_split_tool_call_message_stays_in_the_turn(hook_module):
    tool_call = _tool_call("a1", "2026-11-04T14:00:05.000Z", "toolu_1")
    thinking = _chat_row("assistant", "a1-thinking", "2026-11-04T14:00:05.100Z", [{"type": "thinking", "thinking": "..."}])
    thinking["message"]["id"] = tool_call["message"]["id"]
    rows = [
        _chat_row("user", "prompt", "2026-11-04T14:00:00.000Z", "Refactor the parser."),
        tool_call,
        thinking,
        _boundary("2026-11-04T14:05:00.000Z"),
        _summary("2026-11-04T13:10:00.000Z"),
        _chat_row("assistant", "a2", "2026-11-04T14:05:30.000Z", [{"type": "text", "text": "Done."}]),
    ]

    turns = hook_module.build_turns(rows)

    assert [turn.user_msg["uuid"] for turn in turns] == ["prompt"]


def test_compact_summary_after_a_skill_injection_stays_in_the_turn(hook_module):
    rows = [
        _chat_row("user", "prompt", "2026-11-04T14:00:00.000Z", "Use a skill."),
        _tool_call("a1", "2026-11-04T14:00:05.000Z", "toolu_1"),
        _tool_result("r1", "2026-11-04T14:00:06.000Z", "toolu_1"),
        _chat_row("user", "skill-text", "2026-11-04T14:00:06.100Z", "Skill instructions", isMeta=True, sourceToolUseID="toolu_1"),
        _boundary("2026-11-04T14:05:00.000Z"),
        _summary("2026-11-04T13:10:00.000Z"),
        _chat_row("assistant", "a2", "2026-11-04T14:05:30.000Z", [{"type": "text", "text": "Done."}]),
    ]

    turns = hook_module.build_turns(rows)

    assert [turn.user_msg["uuid"] for turn in turns] == ["prompt"]


def test_compact_summary_while_an_async_agent_runs_stays_in_the_turn(hook_module):
    agent_launch = _chat_row(
        "assistant", "a1", "2026-11-04T14:00:01.000Z",
        [{"type": "tool_use", "id": "toolu_agent", "name": "Agent", "input": {"prompt": "Research"}}],
    )
    launch_result = _chat_row("user", "r1", "2026-11-04T14:00:02.000Z", [{
        "type": "tool_result",
        "tool_use_id": "toolu_agent",
        "content": [{"type": "text", "text": (
            "Async agent launched successfully.\nagentId: agent-1\n"
            "output_file: /tmp/agent-1.txt\nYou will be notified automatically when the agent completes."
        )}],
    }])
    notification = _chat_row(
        "user", "notification", "2026-11-04T14:10:00.000Z",
        "<task-notification><tool-use-id>toolu_agent</tool-use-id><result>Found it.</result></task-notification>",
    )
    rows = [
        _chat_row("user", "prompt", "2026-11-04T14:00:00.000Z", "Research this in the background."),
        agent_launch,
        launch_result,
        _chat_row("assistant", "a2", "2026-11-04T14:00:03.000Z", [{"type": "text", "text": "Started."}]),
        _boundary("2026-11-04T14:09:00.000Z"),
        _summary("2026-11-04T13:00:00.000Z"),
        notification,
        _chat_row("assistant", "a3", "2026-11-04T14:10:05.000Z", [{"type": "text", "text": "The agent found it."}]),
    ]

    turns = hook_module.build_turns(rows)

    assert [turn.user_msg["uuid"] for turn in turns] == ["prompt"]
    assert [row["uuid"] for row in turns[0].assistant_msgs] == ["a1", "a2", "a3"]


def test_compact_summary_after_a_task_notification_stays_in_the_turn(hook_module):
    rows = [
        _chat_row("user", "prompt", "2026-11-04T14:00:00.000Z", "Research this."),
        _chat_row("assistant", "a1", "2026-11-04T14:00:03.000Z", [{"type": "text", "text": "Waiting."}]),
        _chat_row(
            "user", "notification", "2026-11-04T14:08:00.000Z",
            "<task-notification><task-id>t1</task-id><result>Done.</result></task-notification>",
        ),
        _boundary("2026-11-04T14:09:00.000Z"),
        _summary("2026-11-04T13:00:00.000Z"),
        _chat_row("assistant", "a2", "2026-11-04T14:09:05.000Z", [{"type": "text", "text": "Got it."}]),
    ]

    turns = hook_module.build_turns(rows)

    assert [turn.user_msg["uuid"] for turn in turns] == ["prompt"]


def test_compact_summary_with_a_timestamp_without_zone_is_not_clamped(hook_module):
    rows = [
        _boundary("2026-11-04T12:00:00.000Z"),
        _summary("2026-11-04T09:00:00.000"),
        _chat_row("assistant", "a1", "2026-11-04T12:00:30.000Z", [{"type": "text", "text": "Continuing."}]),
    ]

    turns = hook_module.build_turns(rows)

    assert _turn_shape(turns) == [("summary", "2026-11-04T09:00:00.000", ["a1"])]
