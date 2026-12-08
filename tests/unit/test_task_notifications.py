from __future__ import annotations


def test_task_notification_detection_supports_queue_and_origin_rows(hook_module):
    queue_row = {
        "type": "queue-operation",
        "content": "<task-notification><task-id>a1</task-id><result>done</result></task-notification>",
    }
    origin_row = {
        "type": "user",
        "origin": {"kind": "task-notification"},
        "message": {"role": "user", "content": "plain notification text"},
    }

    assert hook_module.is_task_notification_row(queue_row)
    assert hook_module.is_task_notification_row(origin_row)


def test_task_notification_extracts_tool_use_id_task_id_and_result(hook_module):
    row = {
        "type": "user",
        "message": {
            "role": "user",
            "content": (
                "<task-notification><task-id>agent-1</task-id>"
                "<tool-use-id>toolu_agent</tool-use-id>"
                "<result>Agent result</result></task-notification>"
            ),
        },
    }

    assert hook_module.get_task_id_from_task_notification(row) == "agent-1"
    assert hook_module.get_tool_use_id_from_task_notification(row) == "toolu_agent"
    assert hook_module.get_result_from_task_notification(row) == "Agent result"


def test_origin_task_notification_extracts_tool_use_id_after_system_prefix(hook_module):
    row = {
        "type": "user",
        "origin": {"kind": "task-notification"},
        "message": {
            "role": "user",
            "content": (
                "[SYSTEM NOTIFICATION - NOT USER INPUT]\n"
                "This is an automated background-task event.\n\n"
                "<task-notification><task-id>agent-1</task-id>"
                "<tool-use-id>toolu_agent</tool-use-id>"
                "<result>Agent result</result></task-notification>"
            ),
        },
    }

    assert hook_module.is_task_notification_row(row)
    assert hook_module.get_tool_use_id_for_task_notification(row) == "toolu_agent"


def test_non_task_notification_does_not_extract_tool_use_id(hook_module):
    row = {
        "type": "assistant",
        "message": {
            "role": "assistant",
            "content": (
                "The transcript included: <task-notification>"
                "<tool-use-id>toolu_agent</tool-use-id>"
                "</task-notification>"
            ),
        },
    }

    assert not hook_module.is_task_notification_row(row)
    assert hook_module.get_tool_use_id_for_task_notification(row) is None


def test_task_id_fallback_maps_notification_to_tool_use_id(
    hook_module,
    fixture_transcript_path,
    read_fixture_jsonl,
):
    transcript = fixture_transcript_path("task_notification_task_id_fallback")
    subagents = hook_module.get_subagent_transcripts_by_tool_use_id(transcript)
    task_id_to_tool_use_id = hook_module.get_task_id_to_tool_use_id(subagents)
    rows = read_fixture_jsonl(transcript)
    notification = next(
        row
        for row in rows
        if hook_module.is_task_notification_row(row)
        and hook_module.get_task_id_from_task_notification(row) == "task-fallback"
    )

    assert hook_module.get_tool_use_id_from_task_notification(notification) is None
    assert hook_module.get_tool_use_id_for_task_notification(
        notification,
        task_id_to_tool_use_id,
    ) == "toolu_task_fallback"

    turns = hook_module.build_turns(rows, task_id_to_tool_use_id)
    assert len(turns) == 1
    result = turns[0].tool_results_by_id["toolu_task_fallback"]
    assert result["final_content"] == "Fallback result through task id."
    assert result["final_timestamp"] == "2026-01-01T00:04:03.000Z"


def _user_row(uuid, text, timestamp):
    return {
        "type": "user",
        "timestamp": timestamp,
        "uuid": uuid,
        "origin": {"kind": "human"},
        "message": {"role": "user", "content": text},
    }


def _assistant_row(uuid, message_id, content, timestamp):
    return {
        "type": "assistant",
        "timestamp": timestamp,
        "uuid": uuid,
        "message": {
            "id": message_id,
            "role": "assistant",
            "model": "claude-test",
            "content": content,
        },
    }


def _background_tool_result_row(tool_use_id, task_id, timestamp):
    return {
        "type": "user",
        "timestamp": timestamp,
        "uuid": f"result-{tool_use_id}",
        "message": {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": tool_use_id,
                    "content": [
                        {
                            "type": "text",
                            "text": f"Command running in background with ID: {task_id}.",
                        }
                    ],
                }
            ],
        },
        "toolUseResult": {"backgroundTaskId": task_id},
    }


def _notification_attachment_row(task_id, result, timestamp):
    return {
        "type": "attachment",
        "timestamp": timestamp,
        "uuid": f"attachment-{task_id}",
        "attachment": {
            "type": "queued_command",
            "commandMode": "task-notification",
            "prompt": (
                f"<task-notification><task-id>{task_id}</task-id>"
                f"<result>{result}</result></task-notification>"
            ),
        },
    }


def test_queued_command_attachment_is_a_task_notification(hook_module):
    row = _notification_attachment_row("task-1", "Background result.", "2026-01-01T00:00:03.000Z")

    assert hook_module.is_task_notification_row(row)
    assert hook_module.get_task_id_from_task_notification(row) == "task-1"
    assert hook_module.get_result_from_task_notification(row) == "Background result."


def test_other_attachment_rows_are_not_task_notifications(hook_module):
    row = {
        "type": "attachment",
        "attachment": {"type": "skill_listing", "content": "- review: Review a pull request"},
    }

    assert not hook_module.is_task_notification_row(row)


def test_background_task_id_maps_to_launching_tool_use_id(hook_module):
    rows = [
        _user_row("user-1", "Run the command in the background.", "2026-01-01T00:00:00.000Z"),
        _assistant_row(
            "assistant-1",
            "msg-1",
            [
                {
                    "type": "tool_use",
                    "id": "toolu_bg",
                    "name": "Bash",
                    "input": {"command": "sleep 150", "run_in_background": True},
                }
            ],
            "2026-01-01T00:00:01.000Z",
        ),
        _background_tool_result_row("toolu_bg", "task-1", "2026-01-01T00:00:02.000Z"),
        _notification_attachment_row("task-1", "Background result.", "2026-01-01T00:00:03.000Z"),
        _assistant_row(
            "assistant-2",
            "msg-2",
            [{"type": "text", "text": "The command finished."}],
            "2026-01-01T00:00:04.000Z",
        ),
    ]

    mapping = hook_module.get_background_task_id_to_tool_use_id(rows)
    assert mapping == {"task-1": "toolu_bg"}

    turns = hook_module.build_turns(rows, mapping)
    assert len(turns) == 1
    result = turns[0].tool_results_by_id["toolu_bg"]
    assert result["final_content"] == "Background result."
    assert result["final_timestamp"] == "2026-01-01T00:00:03.000Z"


def test_mid_turn_attachment_resolves_through_transcript_assembly(hook_module, tmp_path):
    import json

    rows = [
        _user_row("user-1", "Run the command in the background.", "2026-01-01T00:00:00.000Z"),
        _assistant_row(
            "assistant-1",
            "msg-1",
            [
                {
                    "type": "tool_use",
                    "id": "toolu_bg",
                    "name": "Bash",
                    "input": {"command": "sleep 150", "run_in_background": True},
                }
            ],
            "2026-01-01T00:00:01.000Z",
        ),
        _background_tool_result_row("toolu_bg", "task-1", "2026-01-01T00:00:02.000Z"),
        _notification_attachment_row("task-1", "Background result.", "2026-01-01T00:00:03.000Z"),
        _assistant_row(
            "assistant-2",
            "msg-2",
            [{"type": "text", "text": "The command finished."}],
            "2026-01-01T00:00:04.000Z",
        ),
    ]
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(
        "\n".join(json.dumps(row) for row in rows) + "\n",
        encoding="utf-8",
    )

    turns, _ = hook_module.get_new_turns_from_transcript(
        transcript,
        hook_module.SessionState(),
        flush_deferred_agent_turns=True,
    )

    assert len(turns) == 1
    assert turns[0].tool_results_by_id["toolu_bg"]["final_content"] == "Background result."


def test_background_task_id_ignores_quoted_or_unrelated_mentions(hook_module):
    quoted_row = {
        "type": "user",
        "timestamp": "2026-01-01T00:00:01.500Z",
        "uuid": "result-toolu_grep",
        "message": {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "toolu_grep",
                    "content": 'Matched log line: "task-1" and "Command running in background with ID: task-2"',
                }
            ],
        },
    }
    mcp_launch_row = {
        "type": "user",
        "timestamp": "2026-01-01T00:00:02.000Z",
        "uuid": "result-toolu_mcp",
        "message": {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "toolu_mcp",
                    "content": "Still running after 120s; moved to the background as task task-2.",
                }
            ],
        },
    }
    rows = [
        quoted_row,
        _background_tool_result_row("toolu_bg", "task-1", "2026-01-01T00:00:02.000Z"),
        mcp_launch_row,
        _notification_attachment_row("task-1", "Bash result.", "2026-01-01T00:00:03.000Z"),
        _notification_attachment_row("task-2", "MCP result.", "2026-01-01T00:00:04.000Z"),
    ]

    mapping = hook_module.get_background_task_id_to_tool_use_id(rows)
    assert mapping == {"task-1": "toolu_bg", "task-2": "toolu_mcp"}


def test_background_task_id_does_not_match_shorter_id_inside_longer_id(hook_module):
    longer_launch = {
        "type": "user",
        "timestamp": "2026-01-01T00:00:02.000Z",
        "uuid": "result-toolu_longer",
        "message": {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "toolu_longer",
                    "content": "Command running in background with ID: task-10.",
                }
            ],
        },
    }
    rows = [
        longer_launch,
        _notification_attachment_row("task-1", "Short task result.", "2026-01-01T00:00:03.000Z"),
    ]

    assert hook_module.get_background_task_id_to_tool_use_id(rows) == {}


def test_background_task_id_ignores_earlier_block_on_multiblock_row(hook_module):
    multiblock_row = {
        "type": "user",
        "timestamp": "2026-01-01T00:00:02.000Z",
        "uuid": "result-multi",
        "message": {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "toolu_other",
                    "content": "Read file finished.",
                },
                {
                    "type": "tool_result",
                    "tool_use_id": "toolu_bg",
                    "content": [
                        {
                            "type": "text",
                            "text": "Command running in background with ID: task-1.",
                        }
                    ],
                },
            ],
        },
        "toolUseResult": {"backgroundTaskId": "task-1"},
    }
    rows = [
        multiblock_row,
        _notification_attachment_row("task-1", "Background result.", "2026-01-01T00:00:03.000Z"),
    ]

    assert hook_module.get_background_task_id_to_tool_use_id(rows) == {"task-1": "toolu_bg"}


def test_merge_task_id_to_tool_use_id_preserves_existing_subagent_mapping(hook_module):
    rows = [
        _background_tool_result_row("toolu_other", "agent-1", "2026-01-01T00:00:02.000Z"),
        _background_tool_result_row("toolu_bg", "task-1", "2026-01-01T00:00:02.500Z"),
        _notification_attachment_row("agent-1", "Subagent result.", "2026-01-01T00:00:03.000Z"),
        _notification_attachment_row("task-1", "Background result.", "2026-01-01T00:00:04.000Z"),
    ]
    existing = {"agent-1": "toolu_agent"}

    bg_map = hook_module.get_background_task_id_to_tool_use_id(
        rows, existing_task_id_to_tool_use_id=existing
    )
    assert bg_map == {"task-1": "toolu_bg"}
    merged = hook_module.merge_task_id_to_tool_use_id(existing, bg_map)
    assert merged == {"agent-1": "toolu_agent", "task-1": "toolu_bg"}


def test_build_session_history_includes_background_task_final_content(hook_module, tmp_path):
    import json

    rows = [
        _user_row("user-1", "Run the command in the background.", "2026-01-01T00:00:00.000Z"),
        _assistant_row(
            "assistant-1",
            "msg-1",
            [
                {
                    "type": "tool_use",
                    "id": "toolu_bg",
                    "name": "Bash",
                    "input": {"command": "sleep 150", "run_in_background": True},
                }
            ],
            "2026-01-01T00:00:01.000Z",
        ),
        _background_tool_result_row("toolu_bg", "task-1", "2026-01-01T00:00:02.000Z"),
        _notification_attachment_row("task-1", "Background result.", "2026-01-01T00:00:03.000Z"),
        _assistant_row(
            "assistant-2",
            "msg-2",
            [{"type": "text", "text": "The command finished."}],
            "2026-01-01T00:00:04.000Z",
        ),
        _user_row("user-2", "Follow-up question.", "2026-01-01T00:01:00.000Z"),
        _assistant_row(
            "assistant-3",
            "msg-3",
            [{"type": "text", "text": "Follow-up answer."}],
            "2026-01-01T00:01:01.000Z",
        ),
    ]
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(
        "\n".join(json.dumps(row) for row in rows) + "\n",
        encoding="utf-8",
    )

    history = hook_module.build_session_history(transcript)
    assert history is not None
    prefix = history.prefix_for_turn("user-2")
    assert prefix is not None
    tool_msgs = [msg for msg in prefix if msg.get("role") == "tool"]
    assert len(tool_msgs) == 1
    assert tool_msgs[0]["tool_results"][0]["output"] == "Background result."


def test_stashed_background_notification_replays_when_launch_arrives(hook_module, tmp_path):
    import json

    transcript = tmp_path / "transcript.jsonl"
    state = hook_module.SessionState()

    # Batch 1: task-id-only notification arrives before its launch row -> stashed.
    batch_1 = [
        _notification_attachment_row("task-early", "Early background result.", "2026-01-01T00:00:01.000Z"),
    ]
    transcript.write_text(
        "\n".join(json.dumps(row) for row in batch_1) + "\n",
        encoding="utf-8",
    )
    turns, state = hook_module.get_new_turns_from_transcript(transcript, state)
    assert turns == []
    assert len(state.pending_task_notifications) == 1

    # Batch 2: the turn holding the launch tool_result lands -> stashed notification replays.
    batch_2 = [
        _user_row("user-1", "Run background task.", "2026-01-01T00:00:00.000Z"),
        _assistant_row(
            "assistant-1",
            "msg-1",
            [
                {
                    "type": "tool_use",
                    "id": "toolu_bg",
                    "name": "Bash",
                    "input": {"command": "sleep 150", "run_in_background": True},
                }
            ],
            "2026-01-01T00:00:00.500Z",
        ),
        _background_tool_result_row("toolu_bg", "task-early", "2026-01-01T00:00:02.000Z"),
        _assistant_row(
            "assistant-2",
            "msg-2",
            [{"type": "text", "text": "Finished."}],
            "2026-01-01T00:00:03.000Z",
        ),
    ]
    with transcript.open("a", encoding="utf-8") as f:
        for row in batch_2:
            f.write(json.dumps(row) + "\n")

    turns, state = hook_module.get_new_turns_from_transcript(transcript, state)
    assert turns == []
    assert state.pending_task_notifications == []

    # Flush / close the open turn -> final_content from the replayed stashed notification is present.
    turns, state = hook_module.get_new_turns_from_transcript(
        transcript,
        state,
        flush_deferred_agent_turns=True,
    )
    assert len(turns) == 1
    assert turns[0].tool_results_by_id["toolu_bg"]["final_content"] == "Early background result."


def test_stashed_background_notification_resolves_on_session_end_replay(hook_module, tmp_path):
    import json

    transcript = tmp_path / "transcript.jsonl"
    rows = [
        _notification_attachment_row("task-early", "SessionEnd background result.", "2026-01-01T00:00:01.000Z"),
        _user_row("user-1", "Run background task.", "2026-01-01T00:00:00.000Z"),
        _assistant_row(
            "assistant-1",
            "msg-1",
            [
                {
                    "type": "tool_use",
                    "id": "toolu_bg",
                    "name": "Bash",
                    "input": {"command": "sleep 150", "run_in_background": True},
                }
            ],
            "2026-01-01T00:00:00.500Z",
        ),
        _background_tool_result_row("toolu_bg", "task-early", "2026-01-01T00:00:02.000Z"),
        _assistant_row(
            "assistant-2",
            "msg-2",
            [{"type": "text", "text": "Finished."}],
            "2026-01-01T00:00:03.000Z",
        ),
    ]
    # Write launch rows first into open_turn, then append notification alone in batch 2 so it stays stashed,
    # or simulate pre-existing stashed notification replayed only at SessionEnd.
    transcript.write_text(
        "\n".join(json.dumps(row) for row in rows[1:]) + "\n",
        encoding="utf-8",
    )
    state = hook_module.SessionState(pending_task_notifications=[rows[0]])

    # Notice: held/open turn emits at SessionEnd; even before batch_background_tool_use_ids,
    # both live batch and SessionEnd replay should populate final_content cleanly.
    turns, state = hook_module.get_new_turns_from_transcript(
        transcript,
        state,
        flush_deferred_agent_turns=True,
    )
    assert len(turns) == 1
    assert state.pending_task_notifications == []
    assert turns[0].tool_results_by_id["toolu_bg"]["final_content"] == "SessionEnd background result."


def test_background_notification_routes_to_deferred_agent_turn(hook_module, tmp_path):
    import json

    transcript = tmp_path / "transcript.jsonl"
    state = hook_module.SessionState()

    def run(flush=False):
        sub_map = hook_module.get_subagent_transcripts_by_tool_use_id(transcript)
        turns, new_state = hook_module.get_new_turns_from_transcript(
            transcript,
            state,
            sub_map,
            flush_deferred_agent_turns=flush,
        )
        return hook_module.get_turns_to_emit(
            turns,
            new_state,
            flush_deferred_agent_turns=flush,
        ), new_state

    # Batch 1: Turn 1 launches an async Agent + a background Bash command,
    # then Turn 2 closes Turn 1 so Turn 1 defers into pending_agent_turns.
    batch_1 = [
        _user_row("user-1", "Run agent and background bash.", "2026-01-01T00:00:00.000Z"),
        _assistant_row(
            "assistant-1",
            "msg-1",
            [
                {
                    "type": "tool_use",
                    "id": "toolu_agent",
                    "name": "Agent",
                    "input": {"prompt": "Inspect logs", "run_in_background": True},
                },
                {
                    "type": "tool_use",
                    "id": "toolu_bg",
                    "name": "Bash",
                    "input": {"command": "sleep 150", "run_in_background": True},
                },
            ],
            "2026-01-01T00:00:01.000Z",
        ),
        {
            "type": "user",
            "timestamp": "2026-01-01T00:00:02.000Z",
            "uuid": "result-agent",
            "message": {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "toolu_agent",
                        "content": [{"type": "text", "text": "Async agent launched successfully."}],
                    }
                ],
            },
            "toolUseResult": {"status": "async_launched", "isAsync": True, "agentId": "agent-1"},
        },
        _background_tool_result_row("toolu_bg", "task-bg", "2026-01-01T00:00:02.500Z"),
        _assistant_row(
            "assistant-2",
            "msg-2",
            [{"type": "text", "text": "Both started."}],
            "2026-01-01T00:00:03.000Z",
        ),
        _user_row("user-2", "Unrelated follow-up.", "2026-01-01T00:01:00.000Z"),
        _assistant_row(
            "assistant-3",
            "msg-3",
            [{"type": "text", "text": "Working on turn 2."}],
            "2026-01-01T00:01:01.000Z",
        ),
    ]
    transcript.write_text(
        "\n".join(json.dumps(row) for row in batch_1) + "\n",
        encoding="utf-8",
    )
    emitted, state = run()
    assert emitted == []
    assert len(state.pending_agent_turns) == 1
    assert state.open_turn.get("user_row_uuid") == "user-2"

    # Batch 2: background Bash finishes while Turn 2 is open and Turn 1 is still
    # waiting on toolu_agent -> routed onto Turn 1, NOT attached to Turn 2.
    batch_2 = [
        _notification_attachment_row("task-bg", "Deferred bg result.", "2026-01-01T00:01:30.000Z"),
    ]
    with transcript.open("a", encoding="utf-8") as f:
        for row in batch_2:
            f.write(json.dumps(row) + "\n")

    emitted, state = run()
    assert emitted == []
    assert len(state.pending_agent_turns) == 1
    assert not any(
        hook_module.is_task_notification_row(r)
        for r in state.open_turn.get("rows", [])
    )

    # Batch 3: async Agent finishes -> Turn 1 emits with BOTH final_content results.
    batch_3 = [
        {
            "type": "user",
            "timestamp": "2026-01-01T00:02:00.000Z",
            "uuid": "notif-agent",
            "origin": {"kind": "task-notification"},
            "message": {
                "role": "user",
                "content": (
                    "<task-notification><tool-use-id>toolu_agent</tool-use-id>"
                    "<result>Agent result.</result></task-notification>"
                ),
            },
        }
    ]
    with transcript.open("a", encoding="utf-8") as f:
        for row in batch_3:
            f.write(json.dumps(row) + "\n")

    emitted, state = run()
    assert [t.user_msg["uuid"] for t in emitted] == ["user-1"]
    assert emitted[0].tool_results_by_id["toolu_bg"]["final_content"] == "Deferred bg result."
    assert emitted[0].tool_results_by_id["toolu_agent"]["final_content"] == "Agent result."
    assert state.pending_agent_turns == []

    # Flush open Turn 2 -> Turn 2 does NOT inherit Turn 1's background result.
    flushed, state = run(flush=True)
    assert [t.user_msg["uuid"] for t in flushed] == ["user-2"]
    assert "toolu_bg" not in flushed[0].tool_results_by_id
