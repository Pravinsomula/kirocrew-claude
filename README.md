# kirocrew-claude

Re-registers KiroCrew's dormant Claude Code ACP backend, so KiroCrew agent
sessions run on the real `claude` binary via the official
[claude-agent-acp](https://github.com/agentclientprotocol/claude-agent-acp)
adapter instead of `kiro-cli`.

## Why this exists

KiroCrew's public edition ships `kiro-cli` as its only wired ACP backend, but
the `ACP_BACKEND_CLAUDE` protocol path is still alive in `acp/client.py` — only
the registration glue was removed when the project de-Amazoned. Upstream left
the `ProviderRegistry.register_acp_backends` seam and a `kirocrew.plugins`
entry-point group specifically so a companion package could re-attach it
without forking KiroCrew.

This package is that companion:

- Registers `AcpProvider(acp_backend=ACP_BACKEND_CLAUDE)` so sessions spawn
  `claude-agent-acp`, which in turn spawns the genuine `claude` CLI.
- Re-attaches the two client-side seams the deleted glue used to own: writing
  a per-session `.claude/settings.local.json` (keeps the permission-approval
  flow live) and injecting the agent's MCP servers into `session/new`
  (kiro-cli gets these through `--agent`; the Claude adapter has no
  equivalent, so without this a Claude session comes up with zero KiroCrew
  tools).
- Fixes a Windows-only spawn failure where Node refuses to exec the npm
  `claude.cmd` shim (`EINVAL`), by resolving the real `claude.exe` beside it.
- Isolates each session's `CLAUDE_CONFIG_DIR` from your real `~/.claude`, so
  personal plugins, the marketplace, and global MCP servers don't load (and
  slow down) every agent session.
- Rebinds the dashboard's first-run readiness gate and `/api/models` so they
  probe the Claude backend instead of `kiro-cli`, which this edition doesn't
  ship.

It edits nothing inside KiroCrew itself — everything above happens through
seams upstream already exposes.

## Install

Requires two npm packages — the Claude Code CLI itself and the ACP adapter
this plugin routes sessions through — plus this package installed into the
same Python environment as `kirocrew`:

```bash
npm install -g @anthropic-ai/claude-code @zed-industries/claude-agent-acp
claude login
pip install kirocrew kirocrew-claude   # same venv as kirocrew
kirocrew gateway
```

Or from source:

```bash
git clone https://github.com/pravinsomula/kirocrew-claude
pip install -e ./kirocrew-claude
```

KiroCrew discovers the plugin automatically via the `kirocrew.plugins` entry
point — no config changes needed — as long as it lands in the same
environment `kirocrew` runs in; installed elsewhere, KiroCrew's boot-time
entry-point scan simply never finds it, and sessions silently stay on
`kiro-cli`. Start (or restart) the gateway and it picks up the Claude
backend.

**Compatibility:** KiroCrew >= 0.5 requires kirocrew-claude >= 0.1.1. Earlier
versions relied on `kwargs.setdefault("acp_backend", ...)`, but KiroCrew >=
0.5 passes `acp_backend` explicitly from config on every provider
construction, so the setdefault never lands and sessions silently fall back
to `kiro-cli`.

## Windows notes

**Sandbox opt-in (required):** KiroCrew sandboxes every adapted ACP backend
except `kiro-cli`, which carries an internal waiver. Windows has no OS
sandbox backend, so every Claude session spawn fails with
`SandboxUnavailableError` until you explicitly opt in:

```bash
kirocrew config set agent.sandbox_allow_unsandboxed_exec true
```

(This edits `agent.sandbox_allow_unsandboxed_exec` in the data home's
`config.json` — `~/.kiro/crew/config.json`, or `$KIROCREW_HOME/config.json`
if set.) This runs the `claude` process unconfined — the same posture as
running Claude Code in a terminal yourself. It's an explicit operator
choice; this plugin does not set it for you.

**`PYTHONUTF8=1` (recommended):** upstream KiroCrew prints emoji to stdout.
When stdout is redirected — a background/detached gateway, `kirocrew
restart`, logging to `gateway.log` — Windows Python encodes with the legacy
ANSI codepage, and the gateway dies about 3 seconds after boot on a
`UnicodeEncodeError`, silently: exit code 1, nothing in the log. Interactive
terminal runs are unaffected, which makes it look intermittent. Set
`PYTHONUTF8=1` in the environment that starts the gateway (`setx PYTHONUTF8
1` to make it permanent). This is an upstream KiroCrew issue, documented
here because this is where affected users will look.

## Credentials

This plugin never talks to Anthropic's API directly and never handles API
keys. Every session spawns your own local `claude` binary, which uses
whatever session you're already signed into via `claude login`. The only file
this package touches is a per-session copy of `~/.claude/.credentials.json`
into an isolated config directory — it never leaves your machine and is never
transmitted anywhere by this package.

Bring your own Claude Code login. This is not a hosted or multi-user service.

## License

Apache-2.0
