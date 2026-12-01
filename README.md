# Langfuse Observability Plugin for Claude Code

Claude Code plugin that sends [Claude Code](https://claude.com/claude-code)
session telemetry to [Langfuse](https://langfuse.com). It traces user prompts,
agent turns, model generations with their token usage and cost, thinking blocks,
tool calls, skills, subagents, and pasted or returned images.

Langfuse also documents this integration on the
[Claude Code integration page](https://langfuse.com/integrations/developer-tools/claude-code).

## Quick Start

Add the marketplace and install the plugin:

```bash
claude plugin marketplace add langfuse/Claude-Observability-Plugin
claude plugin install langfuse-observability@langfuse-observability
```

Restart Claude Code after installing, so that it loads the hook.

Tracing covers the `claude` CLI and the desktop app in **Code** mode. Claude
Desktop **Chat** mode runs no Claude Code hooks and is not traced.

## Prerequisites

The plugin needs [uv](https://docs.astral.sh/uv/) on `PATH`. The hook runs as a
uv script and installs the Langfuse SDK from its own inline script metadata.
Machines without uv fall back to Python 3.10+ as `python3` with
`langfuse>=4.7,<5` installed.

Without a usable runtime the hook writes the reason to its log and exits. It
never blocks or slows Claude Code.

## Langfuse Credentials

Configure the plugin from inside a Claude Code session. This is a Claude Code
slash command, not a shell command:

```text
/plugin configure langfuse-observability@langfuse-observability
```

You can also pass the values during install:

```bash
claude plugin install langfuse-observability@langfuse-observability \
  --config LANGFUSE_PUBLIC_KEY=pk-lf-... \
  --config LANGFUSE_SECRET_KEY=sk-lf-... \
  --config LANGFUSE_BASE_URL=https://cloud.langfuse.com
```

Only `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are required. Without
`LANGFUSE_BASE_URL` the plugin uses `https://cloud.langfuse.com` (EU region).
Get the keys from the API Keys page in your Langfuse project settings. The
secret key is held in your OS keychain, not in a file.

`/plugin configure` also lists the optional settings, such as the user ID,
debug logging, and image capture, with their defaults.

## Updating

Automatic updates are off for marketplaces outside Anthropic's, so you run the
update yourself.

```bash
claude plugin marketplace update langfuse-observability
claude plugin update langfuse-observability@langfuse-observability
```

Restart Claude Code afterwards. `claude plugin list` shows the installed
version.

## Troubleshooting

The hook explains nearly every failure in
`~/.claude/state/langfuse_hook.log`. Send one message, then read the newest
lines. Turn on `CC_LANGFUSE_DEBUG` for verbose logging.

A log with no new lines means that the hook never started. Either the plugin is
disabled, or no usable runtime was found. Run `claude plugin list` from the
directory you work in, and put uv on the `PATH` of the app that starts Claude
Code.

### Delivery guarantees

The hook saves its progress only after Langfuse confirms the export. A firing
whose export fails or times out logs `export NOT confirmed, will retry` and
leaves its turns pending; the next firing sends them again. Span ids are
derived from each observation's identity, so a retry overwrites what already
arrived instead of duplicating it. SessionEnd hands its work to a detached
process so Claude Code's shutdown cannot cut the final export short.

| Option | Default | Meaning |
| --- | --- | --- |
| `CC_LANGFUSE_FLUSH_TIMEOUT_S` | `120` | How long a firing waits for its export to be confirmed |
| `CC_LANGFUSE_EXPORT_TIMEOUT_S` | `30` | Timeout of a single OTLP export request |
| `CC_LANGFUSE_MAX_REQUEST_MB` | `8` | Exports are split into requests of at most this size |
| `CC_LANGFUSE_HISTORY_MAX_MESSAGES` | `50` (Henry fork) | Trailing messages kept in each LLM call's input; `0` keeps the whole conversation |
| `CC_LANGFUSE_NO_DETACH` | `false` | Run SessionEnd inline instead of in a detached process |

Turns lost by earlier versions can be recovered with
`scripts/backfill_missing_turns.py`. It sends only the turns Langfuse does not
have yet and dry-runs unless given `--apply`:

```bash
LANGFUSE_SECRET_KEY=sk-lf-... uv run --script scripts/backfill_missing_turns.py --days 30
```

## Devin

The same repo works as a [Devin plugin](https://docs.devin.ai/product-guides/plugins.md).
Devin loads the root `hooks.json` (Claude Code keeps using `hooks/hooks.json`),
which runs `hooks/devin_langfuse_hook.py`: a stdlib-only script that needs just
`python3`, with no `uv` and no SDK.

Devin has no transcript file, so the Devin traces are built from hook payloads:

| Devin event | Langfuse |
| --- | --- |
| `UserPromptSubmit` | Opens a `Conversational Turn` root (type `agent`) whose input is the prompt |
| `PreToolUse` | Records the tool's start time locally; nothing is sent |
| `PostToolUse` | One `tool` observation with input, output and error (`ERROR` level on failure) |
| `Stop` | Closes the root, with tool and error counts as its output |

Each Devin prompt is one trace. Its trace id is derived from `session_id` and
`prompt_id`, and the `sessionId` is the Devin session. Traces are tagged `devin`.
Devin's hooks do not expose the assistant's reply text or token usage, so the
Devin traces carry neither.

To install for the whole org, go to Devin → Customize, choose the org scope,
open Plugins, then the gear menu → **Edit manifest**. First add the two keys as
org secrets:

```json
{
  "requiredPlugins": [
    {
      "source": "github",
      "repo": "Henry-Social/claude-observability-plugin",
      "env": {
        "LANGFUSE_PUBLIC_KEY": "secret:org:LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY": "secret:org:LANGFUSE_SECRET_KEY",
        "LANGFUSE_BASE_URL": "https://us.cloud.langfuse.com",
        "LANGFUSE_USER_ID": "devin"
      }
    }
  ]
}
```

To debug, set `CC_LANGFUSE_DEBUG=true` in that `env`. The log is written to
`~/.cache/langfuse-devin/devin_langfuse_hook.log` on the Devin machine.

The hook command finds the script through `$CLAUDE_PLUGIN_ROOT` or
`$PLUGIN_ROOT`, then the current directory, then a cached path. If none of
those work, it runs a one-time `find` and caches the result.

## Contributing

See the [contributing guide](./CONTRIBUTING.md).

## License

[MIT](./LICENSE)
