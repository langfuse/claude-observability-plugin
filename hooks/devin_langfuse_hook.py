#!/usr/bin/env python3
"""
Devin -> Langfuse hook (stdlib only).

Devin (cloud sessions, CLI, Desktop) runs plugin hooks from the plugin's root
`hooks.json`. Devin has no transcript file, so this script builds traces from
the hook payloads themselves:

  UserPromptSubmit  -> opens the turn's root span ("Conversational Turn"), input = prompt
  PreToolUse        -> remembers the tool's start time (local state only, no network)
  PostToolUse       -> exports one tool observation (input, output, error)
  Stop              -> closes the root span

Every observation is sent straight to Langfuse's OTLP/HTTP JSON endpoint, so
no SDK, `uv` or pip install is needed on the Devin VM. Trace and span ids are
derived from (session_id, prompt_id), and Langfuse upserts observations by id,
so re-sending a span (e.g. the root at Stop) updates it instead of duplicating.

The hook is best effort: it always exits 0, prints nothing on stdout (Devin
reads stdout as hook output), and sends in a detached child process so the
agent never waits on the network.

Config (env, e.g. from the Devin plugin manifest `env`):
  LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY   required
  LANGFUSE_BASE_URL                          default https://cloud.langfuse.com
  LANGFUSE_USER_ID                           default "devin"
  CC_LANGFUSE_TRACE_TAGS                     extra comma-separated trace tags
  CC_LANGFUSE_MAX_CHARS                      truncate fields (default 20000)
  CC_LANGFUSE_DEBUG=true                     log to <state dir>/devin_langfuse_hook.log
  CC_LANGFUSE_STATE_DIR                      state dir (default ~/.cache/langfuse-devin)
  CC_LANGFUSE_DEVIN_SYNC=true                send in-process (tests / debugging)
"""

import base64
import hashlib
import json
import os
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

SOURCE = "devin"
ROOT_NAME = "Conversational Turn"


def _opt(name: str) -> str:
    return os.environ.get(name) or os.environ.get(f"CLAUDE_PLUGIN_OPTION_{name}") or ""


try:
    MAX_CHARS = int(_opt("CC_LANGFUSE_MAX_CHARS") or "20000")
except ValueError:
    MAX_CHARS = 20000
DEBUG = _opt("CC_LANGFUSE_DEBUG").lower() == "true"
SYNC = _opt("CC_LANGFUSE_DEVIN_SYNC").lower() == "true"
STATE_DIR = Path(_opt("CC_LANGFUSE_STATE_DIR") or (Path.home() / ".cache" / "langfuse-devin")).expanduser()
LOG_FILE = STATE_DIR / "devin_langfuse_hook.log"
# Where the hooks.json launcher looks first when the plugin root is unknown.
PATH_CACHE = Path.home() / ".cache" / "langfuse-devin" / "hook_path"
STATE_TTL_S = 7 * 24 * 3600


def log(msg: str) -> None:
    if not DEBUG:
        return
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} [{os.getpid()}] {msg}\n")
    except Exception:
        pass


# ----------------- ids -----------------
def _hex(seed: str, n: int) -> str:
    h = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:n]
    return h if int(h, 16) else "1".rjust(n, "0")


def trace_id_for(session_id: str, prompt_id: str) -> str:
    return _hex(f"devin:{session_id}:{prompt_id}", 32)


def root_span_id(trace_id: str) -> str:
    return _hex(f"{trace_id}:root", 16)


def tool_span_id(trace_id: str, seq: Any) -> str:
    return _hex(f"{trace_id}:tool:{seq}", 16)


# ----------------- state -----------------
def _state_path(session_id: str) -> Path:
    return STATE_DIR / f"session-{_hex(session_id, 24)}.json"


def load_state(session_id: str) -> Dict[str, Any]:
    try:
        return json.loads(_state_path(session_id).read_text("utf-8"))
    except Exception:
        return {}


def save_state(session_id: str, state: Dict[str, Any]) -> None:
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        p = _state_path(session_id)
        tmp = p.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(state), "utf-8")
        os.replace(tmp, p)
    except Exception as e:
        log(f"save_state failed: {e!r}")


class _Lock:
    """Best-effort per-session lock so concurrent hook processes don't clobber state."""

    def __init__(self, session_id: str):
        self.path = STATE_DIR / f"session-{_hex(session_id, 24)}.lock"
        self.fh = None

    def __enter__(self):
        try:
            import fcntl
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            self.fh = open(self.path, "a+")
            deadline = time.time() + 2.0
            while True:
                try:
                    fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.time() > deadline:
                        break  # proceed unlocked rather than stall the agent
                    time.sleep(0.02)
        except Exception:
            pass
        return self

    def __exit__(self, *exc):
        try:
            if self.fh:
                self.fh.close()
        except Exception:
            pass


def sweep_old_state() -> None:
    try:
        cutoff = time.time() - STATE_TTL_S
        for p in STATE_DIR.glob("session-*"):
            if p.stat().st_mtime < cutoff:
                p.unlink()
    except Exception:
        pass


# ----------------- payload helpers -----------------
def truncate(value: Any) -> str:
    s = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    if MAX_CHARS > 0 and len(s) > MAX_CHARS:
        return s[:MAX_CHARS] + f"... [truncated {len(s) - MAX_CHARS} chars]"
    return s


def tool_key(tool_name: Any, tool_input: Any) -> str:
    return _hex(f"{tool_name}:{json.dumps(tool_input, sort_keys=True, default=str)}", 16)


def trace_tags() -> List[str]:
    tags = [SOURCE]
    for t in (_opt("CC_LANGFUSE_TRACE_TAGS") or "").split(","):
        t = t.strip()
        if t and t not in tags:
            tags.append(t)
    return tags


def _attr(key: str, value: Any) -> Dict[str, Any]:
    if isinstance(value, bool):
        v: Dict[str, Any] = {"boolValue": value}
    elif isinstance(value, int):
        v = {"intValue": str(value)}
    elif isinstance(value, list):
        v = {"arrayValue": {"values": [{"stringValue": str(x)} for x in value]}}
    else:
        v = {"stringValue": str(value)}
    return {"key": key, "value": v}


def common_attrs(session_id: str, prompt_id: str) -> List[Dict[str, Any]]:
    user_id = _opt("LANGFUSE_USER_ID") or "devin"
    attrs = [
        _attr("langfuse.session.id", session_id),
        _attr("langfuse.user.id", user_id),
        _attr("langfuse.trace.tags", trace_tags()),
        _attr("langfuse.trace.name", ROOT_NAME),
        _attr("langfuse.trace.metadata.source", SOURCE),
        _attr("langfuse.trace.metadata.devin_session_id", session_id),
        _attr("langfuse.trace.metadata.prompt_id", prompt_id),
    ]
    project_dir = os.environ.get("DEVIN_PROJECT_DIR")
    if project_dir:
        attrs.append(_attr("langfuse.trace.metadata.cwd", project_dir))
        attrs.append(_attr("langfuse.trace.metadata.project", Path(project_dir).name))
    return attrs


def make_span(*, trace_id: str, span_id: str, parent_span_id: Optional[str], name: str,
              start_ns: int, end_ns: int, attrs: List[Dict[str, Any]], error: Optional[str] = None) -> Dict[str, Any]:
    span: Dict[str, Any] = {
        "traceId": trace_id,
        "spanId": span_id,
        "name": name,
        "kind": 1,
        "startTimeUnixNano": str(start_ns),
        "endTimeUnixNano": str(max(end_ns, start_ns)),
        "attributes": attrs,
        "status": {"code": 2, "message": error} if error else {"code": 0},
    }
    if parent_span_id:
        span["parentSpanId"] = parent_span_id
    return span


def otlp_body(spans: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "resourceSpans": [{
            "resource": {"attributes": [_attr("service.name", "devin")]},
            "scopeSpans": [{"scope": {"name": "langfuse-devin-hook"}, "spans": spans}],
        }]
    }


def build_root_span(trace_id: str, session_id: str, prompt_id: str, turn: Dict[str, Any],
                    end_ns: int, closed: bool) -> Dict[str, Any]:
    attrs = common_attrs(session_id, prompt_id) + [
        _attr("langfuse.observation.type", "agent"),
        _attr("langfuse.observation.input", truncate({"role": "user", "content": turn.get("prompt", "")})),
    ]
    if closed:
        attrs.append(_attr("langfuse.observation.output", truncate({
            "tool_calls": turn.get("tool_count", 0),
            "tool_errors": turn.get("tool_errors", 0),
            "note": "Devin hooks do not expose the assistant's reply text.",
        })))
    return make_span(
        trace_id=trace_id, span_id=root_span_id(trace_id), parent_span_id=None, name=ROOT_NAME,
        start_ns=int(turn.get("start_ns") or end_ns), end_ns=end_ns, attrs=attrs,
    )


# ----------------- export -----------------
def get_config() -> Optional[Dict[str, str]]:
    pk = _opt("LANGFUSE_PUBLIC_KEY")
    sk = _opt("LANGFUSE_SECRET_KEY")
    if not pk or not sk:
        return None
    host = (_opt("LANGFUSE_BASE_URL") or _opt("LANGFUSE_HOST") or "https://cloud.langfuse.com").rstrip("/")
    return {"pk": pk, "sk": sk, "host": host}


def post_spans(config: Dict[str, str], spans: List[Dict[str, Any]]) -> None:
    auth = base64.b64encode(f"{config['pk']}:{config['sk']}".encode()).decode()
    req = urllib.request.Request(
        f"{config['host']}/api/public/otel/v1/traces",
        data=json.dumps(otlp_body(spans)).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Basic {auth}",
            "x-langfuse-ingestion-version": "4",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            log(f"exported {len(spans)} span(s): HTTP {resp.status}")
    except Exception as e:
        log(f"export failed: {e!r}")


def send(config: Dict[str, str], spans: List[Dict[str, Any]]) -> None:
    """Send without making the agent wait: fork a detached child when possible."""
    if not spans:
        return
    if SYNC or not hasattr(os, "fork"):
        post_spans(config, spans)
        return
    try:
        if os.fork() != 0:
            return  # parent returns immediately
        os.setsid()
        try:
            devnull = os.open(os.devnull, os.O_RDWR)
            for fd in (0, 1, 2):
                os.dup2(devnull, fd)
        except Exception:
            pass
        try:
            post_spans(config, spans)
        finally:
            os._exit(0)
    except Exception as e:
        log(f"fork failed ({e!r}); sending inline")
        post_spans(config, spans)


# ----------------- event handlers -----------------
def handle(payload: Dict[str, Any], now_ns: Optional[int] = None) -> List[Dict[str, Any]]:
    """Update local state for one hook event and return the spans to export."""
    now_ns = now_ns or time.time_ns()
    event = payload.get("hook_event_name") or payload.get("hookEventName") or ""
    session_id = str(payload.get("session_id") or payload.get("sessionId") or "")
    if not session_id:
        log(f"{event}: no session_id; skipping")
        return []
    prompt_id = str(payload.get("prompt_id") or payload.get("promptId") or "no-prompt")
    trace_id = trace_id_for(session_id, prompt_id)

    with _Lock(session_id):
        state = load_state(session_id)
        turns = state.setdefault("turns", {})
        turn = turns.setdefault(prompt_id, {"start_ns": now_ns, "tool_count": 0, "tool_errors": 0, "pending": {}})
        spans: List[Dict[str, Any]] = []

        if event == "UserPromptSubmit":
            turn["prompt"] = payload.get("prompt") or ""
            turn["start_ns"] = now_ns
            spans.append(build_root_span(trace_id, session_id, prompt_id, turn, now_ns, closed=False))

        elif event == "PreToolUse":
            key = tool_key(payload.get("tool_name"), payload.get("tool_input"))
            turn["pending"].setdefault(key, []).append(now_ns)

        elif event == "PostToolUse":
            tool_name = str(payload.get("tool_name") or "tool")
            tool_input = payload.get("tool_input")
            key = tool_key(tool_name, tool_input)
            starts = turn["pending"].get(key) or []
            start_ns = starts.pop(0) if starts else now_ns
            if not starts:
                turn["pending"].pop(key, None)
            seq = turn["tool_count"]
            turn["tool_count"] = seq + 1
            resp = payload.get("tool_response")
            error = None
            output: Any = resp
            if isinstance(resp, dict):
                if resp.get("success") is False or resp.get("error"):
                    error = str(resp.get("error") or "tool reported failure")[:1000]
                output = resp.get("output") if resp.get("output") is not None else resp
            if error:
                turn["tool_errors"] += 1
            attrs = common_attrs(session_id, prompt_id) + [
                _attr("langfuse.observation.type", "tool"),
                _attr("langfuse.observation.input", truncate(tool_input)),
                _attr("langfuse.observation.output", truncate(output if not error else {"output": output, "error": error})),
                _attr("langfuse.observation.metadata.tool_name", tool_name),
                _attr("langfuse.observation.metadata.sequence", seq),
            ]
            if error:
                attrs.append(_attr("langfuse.observation.level", "ERROR"))
                attrs.append(_attr("langfuse.observation.status_message", error))
            spans.append(make_span(
                trace_id=trace_id, span_id=tool_span_id(trace_id, seq), parent_span_id=root_span_id(trace_id),
                name=tool_name, start_ns=start_ns, end_ns=now_ns, attrs=attrs, error=error,
            ))

        elif event == "Stop":
            spans.append(build_root_span(trace_id, session_id, prompt_id, turn, now_ns, closed=True))

        else:
            log(f"ignoring event {event!r}")

        turn["updated_ns"] = now_ns
        # Keep the state file small: drop turns untouched for a day.
        cutoff = now_ns - 24 * 3600 * 10**9
        for pid in [p for p, t in turns.items() if t.get("updated_ns", 0) < cutoff]:
            turns.pop(pid, None)
        save_state(session_id, state)

    log(f"{event} session={session_id} prompt={prompt_id} trace={trace_id} spans={len(spans)}")
    return spans


def remember_own_path() -> None:
    """Cache this script's location for the hooks.json launcher."""
    try:
        me = str(Path(__file__).resolve())
        if not PATH_CACHE.exists() or PATH_CACHE.read_text("utf-8").strip() != me:
            PATH_CACHE.parent.mkdir(parents=True, exist_ok=True)
            PATH_CACHE.write_text(me, "utf-8")
    except Exception:
        pass


def main() -> int:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            return 0
        # A Claude Code payload carries a transcript; that path is handled by
        # langfuse_hook.py, never by this script.
        if payload.get("transcript_path") or payload.get("transcriptPath"):
            log("transcript_path present (Claude Code payload); skipping")
            return 0
        remember_own_path()
        config = get_config()
        if config is None:
            log("LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY not set; tracing disabled")
            return 0
        spans = handle(payload)
        if payload.get("hook_event_name") == "Stop":
            sweep_old_state()
        send(config, spans)
    except Exception as e:
        log(f"unexpected failure: {e!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
