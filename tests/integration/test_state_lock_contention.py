from __future__ import annotations

import io
import json
import os
import sys
import threading
import time
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _run_emit(hook_module: Any, fake_langfuse: Any, session_id: str, transcript: Path) -> int:
    config = hook_module.LangfuseConfig("public", "secret", "https://example.test", "user-1")
    return hook_module.emit_new_turns_from_transcript(
        fake_langfuse,
        config,
        session_id,
        transcript,
        flush_deferred_agent_turns=True,
    )


def _during_emit(hook_module: Any, monkeypatch: pytest.MonkeyPatch, callback: Any) -> None:
    """Run callback in the middle of the emit, where the old code held the lock."""
    original = hook_module.emit_and_close_ready_turns

    def wrapped(*args: Any, **kwargs: Any) -> int:
        callback()
        return original(*args, **kwargs)

    monkeypatch.setattr(hook_module, "emit_and_close_ready_turns", wrapped)


def test_emit_leaves_the_global_lock_free(
    hook_module: Any,
    fixture_transcript_path: Any,
    fake_langfuse: Any,
    isolated_hook_state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The emit must not hold the global lock, or a second session is starved.

    The emit takes seconds on a large transcript. While the global lock covered
    it, every other session waited for the whole emit, gave up and dropped its
    turn without a trace in the log.
    """
    acquired: list[bool] = []

    def try_global_lock() -> None:
        try:
            with hook_module.FileLock(hook_module.LOCK_FILE, timeout_s=0.05):
                acquired.append(True)
        except TimeoutError:
            acquired.append(False)

    _during_emit(hook_module, monkeypatch, try_global_lock)

    emitted = _run_emit(hook_module, fake_langfuse, "session-simple", fixture_transcript_path("simple_turn"))

    assert emitted == 1
    assert acquired == [True], "the global lock was held across the emit"


def test_the_session_lock_is_held_across_the_emit(
    hook_module: Any,
    fixture_transcript_path: Any,
    fake_langfuse: Any,
    isolated_hook_state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One session still may not emit twice at the same time.

    Narrowing the global lock must not drop that guarantee: two firings of the
    same session would read one offset and emit the same turn twice.
    """
    acquired: list[bool] = []
    key = hook_module.get_session_state_key("session-simple", str(fixture_transcript_path("simple_turn")))

    def try_session_lock() -> None:
        try:
            with hook_module.FileLock(hook_module.get_session_lock_path(key), timeout_s=0.05):
                acquired.append(True)
        except TimeoutError:
            acquired.append(False)

    _during_emit(hook_module, monkeypatch, try_session_lock)

    _run_emit(hook_module, fake_langfuse, "session-simple", fixture_transcript_path("simple_turn"))

    assert acquired == [False], "a second firing of the same session could emit in parallel"


def test_entry_of_another_session_survives_the_emit(
    hook_module: Any,
    fixture_transcript_path: Any,
    fake_langfuse: Any,
    isolated_hook_state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The write must re-read the file, or it deletes a concurrent entry.

    The state file holds every session. A session that saves from the copy it
    loaded before its emit writes back a file without the entries that other
    sessions saved meanwhile.
    """
    def other_session_saves() -> None:
        with hook_module.FileLock(hook_module.LOCK_FILE):
            state = hook_module.load_hook_state()
            state["other-session-key"] = {"offset": 42, "updated": datetime.now(timezone.utc).isoformat()}
            hook_module.save_hook_state(state)

    _during_emit(hook_module, monkeypatch, other_session_saves)

    _run_emit(hook_module, fake_langfuse, "session-simple", fixture_transcript_path("simple_turn"))

    state = json.loads((isolated_hook_state / "langfuse_state.json").read_text(encoding="utf-8"))
    assert "other-session-key" in state, "the emit deleted the entry of a concurrent session"
    assert len(state) == 2, "the session under test did not save its own entry"


def _age(path: Path, days: int) -> None:
    stamp = (datetime.now(timezone.utc) - timedelta(days=days)).timestamp()
    os.utime(path, (stamp, stamp))


def test_a_stale_session_lock_file_is_swept(hook_module: Any, isolated_hook_state: Path) -> None:
    """A run that fails before it saves leaves a lock file with no entry to prune it."""
    orphan = hook_module.get_session_lock_path("a" * 64)
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.touch()
    _age(orphan, 365)

    hook_module.save_hook_state({})

    assert not orphan.exists(), "orphaned lock files accumulate in the state directory forever"


def test_a_fresh_session_lock_file_is_never_swept(
    hook_module: Any, isolated_hook_state: Path
) -> None:
    """The sweep must not delete a lock a running session still holds.

    Deleting it lets the next run of that session create its own file and take a
    second, independent lock, so the session would emit twice in parallel.
    """
    running = hook_module.get_session_lock_path("b" * 64)
    running.parent.mkdir(parents=True, exist_ok=True)
    running.touch()

    hook_module.save_hook_state({})

    assert running.exists(), "the sweep deleted a lock file that a live run may hold"


def test_the_sweep_keeps_the_lock_of_a_live_entry(
    hook_module: Any, isolated_hook_state: Path
) -> None:
    """An old lock file still belonging to a live state entry stays."""
    key = "c" * 64
    lock_path = hook_module.get_session_lock_path(key)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.touch()
    _age(lock_path, 365)

    hook_module.save_hook_state({key: {"offset": 1, "updated": _now_iso()}})

    assert lock_path.exists(), "the sweep removed the lock file of a live session"


def test_the_sweep_leaves_the_global_lock_alone(
    hook_module: Any, isolated_hook_state: Path
) -> None:
    """The global lock file must never be swept."""
    global_lock = Path(hook_module.LOCK_FILE)
    global_lock.parent.mkdir(parents=True, exist_ok=True)
    global_lock.touch()
    _age(global_lock, 365)

    hook_module.save_hook_state({})

    assert global_lock.exists(), "the sweep deleted the global lock file"


def test_main_logs_a_lock_timeout_without_debug(
    hook_module: Any, isolated_hook_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A skipped export must say so in the log under default settings.

    The symptom reaches the user as missing data in Langfuse, while the cause
    is local. At debug level the skip left no record at all.
    """
    monkeypatch.setattr(hook_module, "DEBUG", False)
    monkeypatch.setattr(hook_module, "get_langfuse_config", lambda: hook_module.LangfuseConfig(
        "public", "secret", "https://example.test", None
    ))
    monkeypatch.setattr(hook_module, "create_langfuse_client", lambda _config: object())
    monkeypatch.setattr(hook_module, "flush_and_shutdown_langfuse_client", lambda _client: None)

    def refuse(*_args: Any, **_kwargs: Any) -> int:
        raise TimeoutError("could not acquire lock within 2.0s")

    monkeypatch.setattr(hook_module, "emit_new_turns_from_transcript", refuse)

    transcript = isolated_hook_state / "transcript.jsonl"
    transcript.parent.mkdir(parents=True, exist_ok=True)
    transcript.write_text("", encoding="utf-8")
    payload = json.dumps(
        {"session_id": "s", "transcript_path": str(transcript), "hook_event_name": "Stop"}
    )
    monkeypatch.setattr("sys.stdin", io.StringIO(payload))

    assert hook_module.main() == 0

    log_file = Path(hook_module.LOG_FILE)
    log = log_file.read_text(encoding="utf-8") if log_file.exists() else ""
    assert "[INFO]" in log, "the skip left no log line: the cause stays invisible"
    assert "lock timeout" in log


# ----------------- SessionEnd next to an async Stop -----------------


def test_session_end_gives_up_on_a_busy_session_lock_within_its_budget(
    hook_module: Any,
    fixture_transcript_path: Any,
    fake_langfuse: Any,
    isolated_hook_state: Path,
) -> None:
    """SessionEnd must not wait out the Stop lock timeout.

    Claude Code gives SessionEnd hooks 1.5 s by default. A wait of 2 s for a
    session lock that an async Stop still holds outlasts that budget, so the
    hook is cancelled before it can log anything.
    """
    transcript = fixture_transcript_path("simple_turn")
    key = hook_module.get_session_state_key("session-simple", str(transcript))

    with hook_module.FileLock(hook_module.get_session_lock_path(key)):
        start = time.monotonic()
        with pytest.raises(TimeoutError):
            _run_emit(hook_module, fake_langfuse, "session-simple", transcript)
        waited = time.monotonic() - start

    assert waited < 1.0, f"SessionEnd waited {waited:.2f}s for the session lock"
    assert hook_module.get_session_end_marker_path(key).exists(), "the running Stop is never told"


def test_the_run_holding_the_lock_flushes_for_a_session_end_that_gave_up(
    hook_module: Any,
    fixture_transcript_path: Any,
    fake_langfuse: Any,
    isolated_hook_state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A SessionEnd that loses the lock to an async Stop must not lose the flush.

    Deferred agent turns and the trailing open turn are flushed only at
    SessionEnd. If that SessionEnd gives up because Stop holds the lock, the
    Stop has to flush them before it releases the lock.
    """
    transcript = fixture_transcript_path("async_agent_deferred")
    session_id = "session-agent-deferred"
    key = hook_module.get_session_state_key(session_id, str(transcript))
    config = hook_module.LangfuseConfig("public", "secret", "https://example.test", "user-1")
    session_end: list[Any] = []
    original = hook_module.get_new_turns_from_transcript

    def session_end_arrives_mid_stop(*args: Any, **kwargs: Any) -> Any:
        if not session_end:
            try:
                session_end.append(_run_emit(hook_module, fake_langfuse, session_id, transcript))
            except TimeoutError:
                session_end.append("lock timeout")
        return original(*args, **kwargs)

    monkeypatch.setattr(hook_module, "get_new_turns_from_transcript", session_end_arrives_mid_stop)

    emitted = hook_module.emit_new_turns_from_transcript(fake_langfuse, config, session_id, transcript)

    assert session_end == ["lock timeout"]
    assert emitted == 1, "the deferred turn was dropped with the SessionEnd that gave up"
    entry = json.loads((isolated_hook_state / "langfuse_state.json").read_text(encoding="utf-8"))[key]
    assert entry["turn_count"] == 1
    assert entry["pending_agent_turns"] == []
    assert entry["open_turn"] == {}
    assert not hook_module.get_session_end_marker_path(key).exists()


@pytest.mark.parametrize("resumed_after_s", [0, 3600], ids=["resumed-at-once", "resumed-an-hour-later"])
def test_a_stale_session_end_request_does_not_finalize_resumed_work(
    hook_module: Any,
    fake_langfuse: Any,
    isolated_hook_state: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    resumed_after_s: int,
) -> None:
    """A request left by an interrupted SessionEnd must not reach a resumed run.

    SessionEnd gave up on the lock and the run holding it died before it
    flushed, so the request stays behind. When the session is resumed, however
    soon, and a new turn waits on a background agent, the next Stop must keep
    that turn open; it ships once, with the agent's result, after the
    notification.
    """
    session_id = "session-resumed"
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("", encoding="utf-8")
    key = hook_module.get_session_state_key(session_id, str(transcript))
    config = hook_module.LangfuseConfig("public", "secret", "https://example.test", "user-1")

    # The earlier run's shutdown: SessionEnd gives up, its holder never flushes.
    with hook_module.FileLock(hook_module.get_session_lock_path(key)):
        with pytest.raises(TimeoutError):
            _run_emit(hook_module, fake_langfuse, session_id, transcript)
    assert hook_module.get_session_end_marker_path(key).exists()

    # The session is resumed and a turn starts a background agent.
    if resumed_after_s:
        real_time = time.time
        monkeypatch.setattr(time, "time", lambda: real_time() + resumed_after_s)
    notification = (
        "<task-notification>\n<task-id>task-1</task-id>\n"
        "<tool-use-id>toolu_agent1</tool-use-id>\n"
        "<status>completed</status>\n<result>42 results</result>\n</task-notification>"
    )
    rows = [
        {"type": "user", "uuid": "user-1", "timestamp": "2026-01-01T00:00:00.000Z",
         "sessionId": session_id, "message": {"role": "user", "content": "Start an agent."}},
        {"type": "assistant", "uuid": "a-1", "timestamp": "2026-01-01T00:00:01.000Z",
         "message": {"id": "msg-1", "role": "assistant", "model": "claude-test",
                     "content": [{"type": "tool_use", "id": "toolu_agent1", "name": "Agent",
                                  "input": {"prompt": "research"}}]}},
        {"type": "user", "uuid": "tr-1", "timestamp": "2026-01-01T00:00:02.000Z",
         "toolUseResult": {"status": "async_launched", "isAsync": True},
         "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_agent1",
                     "content": [{"type": "text", "text": "Async agent launched successfully."}]}]}},
        {"type": "assistant", "uuid": "a-2", "timestamp": "2026-01-01T00:00:04.000Z",
         "message": {"id": "msg-2", "role": "assistant", "model": "claude-test",
                     "content": [{"type": "text", "text": "The agent runs in the background."}]}},
    ]
    transcript.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    def roots() -> list[Any]:
        return [o for o in fake_langfuse.observations if o.name == "Conversational Turn"]

    hook_module.emit_new_turns_from_transcript(fake_langfuse, config, session_id, transcript)

    assert roots() == [], "the stale request finalized a turn whose agent is still running"
    entry = json.loads((isolated_hook_state / "langfuse_state.json").read_text(encoding="utf-8"))[key]
    assert entry["open_turn"]["rows"], "the resumed turn is no longer held open"

    with transcript.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"type": "user", "uuid": "n-1", "timestamp": "2026-01-01T00:00:05.000Z",
                            "origin": {"kind": "task-notification"},
                            "message": {"role": "user", "content": notification}}) + "\n")
        f.write(json.dumps({"type": "assistant", "uuid": "a-3", "timestamp": "2026-01-01T00:00:06.000Z",
                            "message": {"id": "msg-3", "role": "assistant", "model": "claude-test",
                                        "content": [{"type": "text", "text": "Done: 42 results."}]}}) + "\n")

    hook_module.emit_new_turns_from_transcript(fake_langfuse, config, session_id, transcript)
    hook_module.emit_new_turns_from_transcript(fake_langfuse, config, session_id, transcript)

    assert len(roots()) == 1
    assert roots()[0].output == {"role": "assistant", "content": "Done: 42 results."}


@pytest.mark.parametrize("resumed_rows", ["after-first-read", "before-first-read"])
def test_the_flush_for_a_session_end_stops_at_rows_written_after_it(
    hook_module: Any,
    fake_langfuse: Any,
    isolated_hook_state: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    resumed_rows: str,
) -> None:
    """A run that flushes on SessionEnd's behalf must not finalize later rows.

    A Stop still holds the lock when SessionEnd gives up, and the session is
    resumed while that Stop still runs: a new turn with a background agent is
    appended to the same transcript, either after the Stop has read the
    transcript or before it gets to read it. The flush closes the session that
    ended; the new turn stays open and ships once, after its agent.
    """
    session_id = "session-overlap"
    transcript = tmp_path / "transcript.jsonl"
    key = hook_module.get_session_state_key(session_id, str(transcript))
    config = hook_module.LangfuseConfig("public", "secret", "https://example.test", "user-1")
    notification = (
        "<task-notification>\n<task-id>task-1</task-id>\n"
        "<tool-use-id>toolu_agent1</tool-use-id>\n"
        "<status>completed</status>\n<result>42 results</result>\n</task-notification>"
    )

    def write_rows(rows: list[dict[str, Any]]) -> None:
        with transcript.open("a", encoding="utf-8") as f:
            f.write("".join(json.dumps(r) + "\n" for r in rows))

    write_rows([
        {"type": "user", "uuid": "user-0", "timestamp": "2026-01-01T00:00:00.000Z",
         "sessionId": session_id, "message": {"role": "user", "content": "Hello."}},
        {"type": "assistant", "uuid": "a-0", "timestamp": "2026-01-01T00:00:01.000Z",
         "message": {"id": "msg-0", "role": "assistant", "model": "claude-test",
                     "content": [{"type": "text", "text": "Hi."}]}},
    ])
    resumed_turn = [
        {"type": "user", "uuid": "user-1", "timestamp": "2026-01-01T00:01:00.000Z",
         "sessionId": session_id, "message": {"role": "user", "content": "Start an agent."}},
        {"type": "assistant", "uuid": "a-1", "timestamp": "2026-01-01T00:01:01.000Z",
         "message": {"id": "msg-1", "role": "assistant", "model": "claude-test",
                     "content": [{"type": "tool_use", "id": "toolu_agent1", "name": "Agent",
                                  "input": {"prompt": "research"}}]}},
        {"type": "user", "uuid": "tr-1", "timestamp": "2026-01-01T00:01:02.000Z",
         "toolUseResult": {"status": "async_launched", "isAsync": True},
         "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_agent1",
                     "content": [{"type": "text", "text": "Async agent launched successfully."}]}]}},
        {"type": "assistant", "uuid": "a-2", "timestamp": "2026-01-01T00:01:04.000Z",
         "message": {"id": "msg-2", "role": "assistant", "model": "claude-test",
                     "content": [{"type": "text", "text": "The agent runs in the background."}]}},
    ]
    session_end: list[Any] = []

    def session_ends() -> None:
        try:
            session_end.append(_run_emit(hook_module, fake_langfuse, session_id, transcript))
        except TimeoutError:
            session_end.append("lock timeout")

    if resumed_rows == "after-first-read":
        read_transcript = hook_module.get_new_turns_from_transcript

        def session_ends_then_resumes_after_the_read(*args: Any, **kwargs: Any) -> Any:
            if session_end:
                return read_transcript(*args, **kwargs)
            session_ends()
            result = read_transcript(*args, **kwargs)
            write_rows(resumed_turn)  # the resumed session writes while this Stop still runs
            return result

        monkeypatch.setattr(hook_module, "get_new_turns_from_transcript", session_ends_then_resumes_after_the_read)
    else:
        # The Stop's pass discovers subagent transcripts before it reads the
        # main one: SessionEnd and the resumed rows both land in that gap.
        discover = hook_module.get_subagent_transcripts_by_tool_use_id

        def session_ends_then_resumes_before_the_read(*args: Any, **kwargs: Any) -> Any:
            if not session_end:
                session_ends()
                write_rows(resumed_turn)
            return discover(*args, **kwargs)

        monkeypatch.setattr(
            hook_module, "get_subagent_transcripts_by_tool_use_id", session_ends_then_resumes_before_the_read
        )

    def roots() -> list[Any]:
        return [o for o in fake_langfuse.observations if o.name == "Conversational Turn"]

    hook_module.emit_new_turns_from_transcript(fake_langfuse, config, session_id, transcript)

    assert session_end == ["lock timeout"]
    assert [r.output for r in roots()] == [{"role": "assistant", "content": "Hi."}], (
        "the flush for the ended session finalized a turn written after it"
    )
    assert not hook_module.get_session_end_marker_path(key).exists()

    write_rows([
        {"type": "user", "uuid": "n-1", "timestamp": "2026-01-01T00:01:05.000Z",
         "origin": {"kind": "task-notification"}, "message": {"role": "user", "content": notification}},
        {"type": "assistant", "uuid": "a-3", "timestamp": "2026-01-01T00:01:06.000Z",
         "message": {"id": "msg-3", "role": "assistant", "model": "claude-test",
                     "content": [{"type": "text", "text": "Done: 42 results."}]}},
    ])
    hook_module.emit_new_turns_from_transcript(fake_langfuse, config, session_id, transcript)
    hook_module.emit_new_turns_from_transcript(fake_langfuse, config, session_id, transcript)

    assert [r.output for r in roots()] == [
        {"role": "assistant", "content": "Hi."},
        {"role": "assistant", "content": "Done: 42 results."},
    ]


def test_the_flush_for_a_session_end_runs_when_the_pass_before_it_fails(
    hook_module: Any,
    fixture_transcript_path: Any,
    fake_langfuse: Any,
    isolated_hook_state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An error in the holder's own pass must not drop the flush it owes SessionEnd.

    SessionEnd has already given up on the lock, so nothing else will flush the
    deferred turn. Here the holder's trailing save hits a global-lock timeout.
    """
    transcript = fixture_transcript_path("async_agent_deferred")
    session_id = "session-agent-deferred"
    key = hook_module.get_session_state_key(session_id, str(transcript))
    config = hook_module.LangfuseConfig("public", "secret", "https://example.test", "user-1")
    session_end: list[Any] = []
    read_transcript = hook_module.get_new_turns_from_transcript
    save = hook_module.save_session_state
    saves: list[str] = []

    def session_end_arrives_mid_stop(*args: Any, **kwargs: Any) -> Any:
        if not session_end:
            try:
                session_end.append(_run_emit(hook_module, fake_langfuse, session_id, transcript))
            except TimeoutError:
                session_end.append("lock timeout")
        return read_transcript(*args, **kwargs)

    def first_save_times_out(*args: Any, **kwargs: Any) -> None:
        if not saves:
            saves.append("timed out")
            raise TimeoutError("could not acquire langfuse_state.lock within 2.0s")
        saves.append("saved")
        save(*args, **kwargs)

    monkeypatch.setattr(hook_module, "get_new_turns_from_transcript", session_end_arrives_mid_stop)
    monkeypatch.setattr(hook_module, "save_session_state", first_save_times_out)

    with pytest.raises(TimeoutError):
        hook_module.emit_new_turns_from_transcript(fake_langfuse, config, session_id, transcript)

    assert session_end == ["lock timeout"]
    roots = [o for o in fake_langfuse.observations if o.name == "Conversational Turn"]
    assert len(roots) == 1, "the deferred turn was dropped with the failed pass"
    assert saves == ["timed out", "saved"]
    entry = json.loads((isolated_hook_state / "langfuse_state.json").read_text(encoding="utf-8"))[key]
    assert entry["pending_agent_turns"] == []
    assert entry["open_turn"] == {}
    assert not hook_module.get_session_end_marker_path(key).exists()


def test_a_session_end_that_gets_the_lock_leaves_no_marker(
    hook_module: Any,
    fixture_transcript_path: Any,
    fake_langfuse: Any,
    isolated_hook_state: Path,
) -> None:
    """A later run of a resumed session must not flush on behalf of a SessionEnd that already did."""
    transcript = fixture_transcript_path("simple_turn")
    key = hook_module.get_session_state_key("session-simple", str(transcript))

    assert _run_emit(hook_module, fake_langfuse, "session-simple", transcript) == 1

    assert not hook_module.get_session_end_marker_path(key).exists()


def test_a_stale_session_end_marker_is_swept(hook_module: Any, isolated_hook_state: Path) -> None:
    """A marker whose runs both died has no entry left to remove it."""
    orphan = hook_module.get_session_end_marker_path("d" * 64)
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.touch()
    _age(orphan, 365)

    hook_module.save_hook_state({})

    assert not orphan.exists(), "orphaned session-end markers accumulate forever"


# ----------------- Platforms without fcntl (Windows) -----------------


@pytest.fixture
def windows_locking(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Simulate a platform with msvcrt and without fcntl.

    The fake msvcrt.locking takes a real flock on the descriptor, so two open
    handles of one file exclude each other as they do under Windows byte-range
    locks, and it records the mode, file position and length of every call.
    This checks the hook's use of the API, not Windows itself.
    """
    real_fcntl = pytest.importorskip("fcntl")
    msvcrt = types.ModuleType("msvcrt")
    msvcrt.LK_UNLCK = 0
    msvcrt.LK_NBLCK = 2
    msvcrt.calls = []

    def locking(fd: int, mode: int, nbytes: int) -> None:
        msvcrt.calls.append((mode, os.lseek(fd, 0, os.SEEK_CUR), nbytes))
        if mode == msvcrt.LK_UNLCK:
            real_fcntl.flock(fd, real_fcntl.LOCK_UN)
            return
        try:
            real_fcntl.flock(fd, real_fcntl.LOCK_EX | real_fcntl.LOCK_NB)
        except BlockingIOError:
            # msvcrt.locking reports a region locked elsewhere as an OSError.
            raise PermissionError(13, "Permission denied") from None

    msvcrt.locking = locking
    monkeypatch.setitem(sys.modules, "fcntl", None)
    monkeypatch.setitem(sys.modules, "msvcrt", msvcrt)
    return msvcrt


def test_file_lock_excludes_a_second_holder_without_fcntl(
    hook_module: Any, isolated_hook_state: Path, windows_locking: Any
) -> None:
    """Without fcntl the lock used to be a no-op, so overlapping runs read one offset."""
    with hook_module.FileLock(hook_module.LOCK_FILE):
        with pytest.raises(TimeoutError):
            with hook_module.FileLock(hook_module.LOCK_FILE, timeout_s=0.05):
                pass

    with hook_module.FileLock(hook_module.LOCK_FILE, timeout_s=0.05):
        pass  # released on exit

    calls = windows_locking.calls
    assert calls, "msvcrt.locking was never called"
    assert {(position, nbytes) for _mode, position, nbytes in calls} == {(0, 1)}
    unlocks = [call for call in calls if call[0] == windows_locking.LK_UNLCK]
    assert len(unlocks) == 2, "every acquired lock, and only those, is released"


def test_concurrent_writers_without_fcntl_keep_every_entry(
    hook_module: Any, isolated_hook_state: Path, windows_locking: Any
) -> None:
    """Overlapping runs on Windows must not overwrite each other's state entries."""
    writers = 6
    barrier = threading.Barrier(writers)
    errors: list[BaseException] = []

    def write_entry(i: int) -> None:
        try:
            barrier.wait()
            with hook_module.FileLock(hook_module.LOCK_FILE):
                state = hook_module.load_hook_state()
                time.sleep(0.02)  # widen the read-modify-write window
                state[f"session-{i}"] = {"offset": i, "updated": _now_iso()}
                hook_module.save_hook_state(state)
        except BaseException as e:  # surfaced below, threads swallow exceptions
            errors.append(e)

    threads = [threading.Thread(target=write_entry, args=(i,)) for i in range(writers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert not errors
    state = json.loads((isolated_hook_state / "langfuse_state.json").read_text(encoding="utf-8"))
    assert sorted(state) == [f"session-{i}" for i in range(writers)], "a concurrent writer's entry was lost"


def test_writers_without_any_lock_never_share_a_tmp_file(
    hook_module: Any, isolated_hook_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no lock primitive at all, one writer must not replace another's tmp file.

    A shared tmp name lets the second writer truncate and move the first
    writer's file, so the first save is silently lost or a mixed file lands.
    """
    monkeypatch.setitem(sys.modules, "fcntl", None)
    monkeypatch.setitem(sys.modules, "msvcrt", None)
    sources: list[str] = []
    real_replace = os.replace

    def replace(src: Any, dst: Any) -> None:
        sources.append(str(src))
        if len(sources) == 1:
            # A second writer saves completely while the first is about to replace.
            inner = threading.Thread(
                target=hook_module.save_hook_state,
                args=({"inner": {"offset": 2, "updated": _now_iso()}},),
            )
            inner.start()
            inner.join(10)
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", replace)

    hook_module.save_hook_state({"outer": {"offset": 1, "updated": _now_iso()}})

    assert len(sources) == 2 and sources[0] != sources[1], "both writers used one tmp file"
    state = json.loads((isolated_hook_state / "langfuse_state.json").read_text(encoding="utf-8"))
    assert "outer" in state, "the first writer's save was lost"
    assert not list(isolated_hook_state.glob("*.tmp")), "a tmp file was left behind"
