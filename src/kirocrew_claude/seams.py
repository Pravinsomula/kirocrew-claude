"""Client-side seams that upstream deleted with ``kiro_claw/cc_agent.py``.

Recovered from ``53634c53^`` (the commit that made the core KiroACP-only) and
ported across the ``kiro_claw`` -> ``kiro_crew`` rename.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from kiro_crew import platform_compat

logger = logging.getLogger(__name__)


def _atomic_settings_write(path: Path, data: dict, mode: int | None = 0o600) -> None:
    """tmp + fsync + os.replace, so a concurrent reader never sees a torn file.

    The tmp name carries the pid so two processes cannot collide, and it is
    unlinked on any failure so a crash leaves no orphaned ``.tmp`` beside the
    real settings file.
    """
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            # chmod_safe, not os.chmod: the settings file is written on Windows
            # too, where os.chmod cannot express an owner-only mode and the core
            # shim is the one place that knows what each platform can honour.
            platform_compat.chmod_safe(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def bedrock_mode() -> bool:
    """True when Claude Code is pointed at Bedrock rather than the native API.

    This decides which MODEL NAMESPACE is valid, and the two are mutually
    unintelligible.  ``model_registry.json``'s ``claude_code`` ids are Bedrock
    inference profiles (``global.anthropic.claude-opus-4-8[1m]``); the native
    subscription/API backend knows only its own ids (``opus``, ``sonnet``,
    ``claude-opus-4-5-20251101``) and rejects a profile id outright with
    ``"… is not a recognized model id"`` at ``session/new``.

    ``CLAUDE_CODE_USE_BEDROCK`` is the switch the SDK itself reads, so keying on
    it means KiroCrew agrees with the adapter by construction instead of
    guessing.  Unset (the default for a subscription install) = native.
    """
    from kiro_crew.constants import env_flag_enabled

    return env_flag_enabled("CLAUDE_CODE_USE_BEDROCK")


def write_claude_local_settings(self) -> None:
    """Write the per-session ``<work_dir>/.claude/settings.local.json``.

    Attached onto ``AcpClient`` by ``register_acp_backends``; the core calls it
    through a ``getattr`` guard on the PRIMARY spawn path (``acp/client.py``,
    the ``_is_claude`` branch of ``_spawn``).

    Highest-precedence project source the claude-agent-acp adapter reads. It
    carries:

    1. ``permissions.defaultMode='default'`` — keeps the adapter's ``canUseTool``
       callback live so every tool decision routes back to KiroCrew as
       ``session/request_permission``.  That is what makes the Claude backend
       participate in the same approve / trust_reads / trust / yolo protocol as
       kiro-cli, and it is why KiroCrew's ``HooksConfig.auto_deny_tools`` still
       applies.  Only ``bypassPermissions`` would short-circuit it.  Written on
       BOTH backends — it is the security-relevant half and has nothing to do
       with model naming.
    2. On Bedrock only: the ``availableModels`` allowlist + resolved ``model``,
       so the adapter resolves the versioned ``[1m]`` id (the real 1M window) by
       EXACT match even when the user's own ``~/.claude`` carries a bare
       ``['opus','sonnet']`` list (the adapter merges availableModels union+dedup
       across sources).

       On a native install the same allowlist is actively harmful: every entry is
       a Bedrock profile id, and the adapter picks the first one it sees, so the
       session dies at ``session/new`` before the user ever chooses a model. The
       native backend advertises its own real list at ``session/new``, which
       ``_capture_available_models`` captures and the dashboard picker reads —
       so omitting the allowlist costs nothing there.

    KiroCrew-owned and written into the session work_dir; never touches the
    user's ``~/.claude``.
    """
    from kiro_crew import model_registry
    from kiro_crew.acp.client import DEFAULT_MODEL

    settings_dir = Path(self._work_dir) / ".claude"
    settings_dir.mkdir(parents=True, exist_ok=True)
    local_settings = settings_dir / "settings.local.json"

    data: dict = {"permissions": {"defaultMode": "default"}}

    if bedrock_mode():
        allowlist = model_registry.available_models("claude_code")
        if allowlist:
            data["availableModels"] = allowlist
        else:
            # Only reachable if model_registry.json is corrupt/missing. Without
            # the allowlist the adapter can silently collapse the [1m] id to
            # 200k, so surface it rather than degrading quietly.
            logger.warning(
                "model registry availableModels empty (corrupt/missing registry?); "
                "settings.local.json written without an allowlist — 1M window may not resolve"
            )

    # An already-resolved backend id (Bedrock profile or native id, per
    # _to_claude_model_id). Omitted for "auto", which is what lets the backend
    # apply its own default.
    model = getattr(self, "_model", "")
    if model and model != DEFAULT_MODEL:
        data["model"] = model

    _atomic_settings_write(local_settings, data, mode=0o600)
    logger.debug("wrote claude settings.local.json -> %s", local_settings)


# ── CLAUDE_CODE_EXECUTABLE (Windows) ────────────────────────────────────
# The core resolves this off PATH, which on Windows finds npm's ``claude.cmd``
# shim.  Since the CVE-2024-27980 hardening (Node >= 18.20 / 20.12), Node's
# child_process.spawn REFUSES a .cmd/.bat target without ``shell: true`` and
# throws EINVAL — and the claude-agent-acp adapter hands this value straight to
# @anthropic-ai/claude-agent-sdk as ``pathToClaudeCodeExecutable``, which spawns
# it without a shell.  The symptom is a clean ACP handshake followed by
# ``session/new`` failing with ``-32603 spawn EINVAL``, which reads like a
# protocol fault rather than a path problem.
#
# The npm package ships a real ``bin/claude.exe`` next to the shim, so point at
# that instead.  POSIX is unaffected (the shim there is a shebang script Node
# spawns fine), hence the suffix test rather than a platform test.

_UNSPAWNABLE_SUFFIXES = frozenset({".cmd", ".bat", ".ps1"})
_PKG_EXE_SUBPATH = Path("node_modules/@anthropic-ai/claude-code/bin/claude.exe")


def resolve_spawnable_claude_executable() -> str:
    """Return a ``claude`` path Node can spawn directly, or ``""``.

    ``""`` means "nothing to override": either no claude was found at all (the
    core logs its own warning at spawn), or what was found is already directly
    spawnable.
    """
    from kiro_crew.acp.client import _resolve_claude_code_executable

    try:
        found = _resolve_claude_code_executable()
    except Exception:
        logger.debug("claude executable resolution failed", exc_info=True)
        return ""
    if not found:
        return ""
    path = Path(found)
    if path.suffix.lower() not in _UNSPAWNABLE_SUFFIXES:
        return ""

    # The shim lives in npm's global bin, with the package under its sibling
    # node_modules — true for a plain `npm i -g` as well as the mise/nvm/fnm
    # layouts, which only relocate that whole directory.
    real = path.parent / _PKG_EXE_SUBPATH
    if real.is_file():
        logger.info("claude shim %s is not spawnable by node; using %s", path.name, real)
        return str(real)
    logger.warning(
        "claude resolved to %s, which node cannot spawn (EINVAL), and no %s "
        "was found beside it; set CLAUDE_CODE_EXECUTABLE to a real executable",
        path,
        _PKG_EXE_SUBPATH.name,
    )
    return ""


# ── Isolated Claude config dir ──────────────────────────────────────────
# Without this, the embedded Claude Code reads the operator's REAL ~/.claude:
# personal plugins, the marketplace, and every global MCP server in
# ~/.claude.json load inside every KiroCrew agent session. Measured on this
# host: +20s on the first turn of every session (a global playwright server
# alone is an npx cold spawn), plus personal plugins executing in sessions
# they were never meant to touch. Upstream's deleted cc_agent glue solved
# this with CLAUDE_CONFIG_DIR -> <data_home>/cc-config; this is that seam,
# reduced to what a native (OAuth) install needs.

_ISOLATED_DIRNAME = "cc-config"
_CREDENTIALS_FILENAME = ".credentials.json"
_SETTINGS_FILENAME = "settings.json"
# Keys stripped from the seeded settings.json: plugin/marketplace state must
# not follow the user into agent sessions (it is the very thing being
# isolated), and cosmetic keys are meaningless to a headless session.
_SEED_STRIP_KEYS = frozenset(
    {"plugins", "enabledPlugins", "marketplaces", "tui", "theme", "customApiKeyResponses"}
)


def _user_cc_root() -> Path:
    return Path.home() / ".claude"


def ensure_isolated_cc_config() -> str:
    """Create/refresh ``<data_home>/cc-config`` and return its path ('' on failure).

    Seeds two files:

    * ``settings.json`` — the user's own settings minus plugin/cosmetic keys,
      re-seeded whenever the source is newer. Model selection is NOT seeded
      here: the per-session ``settings.local.json`` (higher precedence) already
      carries it.
    * ``.credentials.json`` — copied from ``~/.claude`` on EVERY call (spawn
      time), unconditionally. A mtime guard here deadlocks: the isolated
      Claude Code rewrites its own copy on a refresh ATTEMPT — including a
      FAILED one — which stamps the copy newer than the source, and a
      newer-source-only guard then refuses forever to replace the broken
      token with the good one (observed live: the main login rotated the
      grant, the isolated copy's refresh died, and every new session
      inherited the corpse). The file is ~0.5 KB; copying it per spawn is
      free and guarantees each session starts on the main install's current,
      valid token. An isolated session that outlives its access token may
      still fail mid-session after the main install rotates — the next
      session heals itself.

    Never writes into the real ``~/.claude`` (guarded), never raises — a
    failure returns '' and the session simply runs unisolated, exactly as
    before this seam existed.
    """
    from kiro_crew.config.loader import config_dir

    try:
        root = Path(config_dir()) / _ISOLATED_DIRNAME
        user_root = _user_cc_root()
        if root.resolve() == user_root.resolve():
            logger.warning("isolated CC root resolves to ~/.claude; refusing to seed")
            return ""
        root.mkdir(parents=True, exist_ok=True)

        # settings.json: user settings minus stripped keys, only when stale.
        src_settings = user_root / _SETTINGS_FILENAME
        dst_settings = root / _SETTINGS_FILENAME
        src_mtime = src_settings.stat().st_mtime if src_settings.is_file() else 0.0
        if not dst_settings.is_file() or dst_settings.stat().st_mtime < src_mtime:
            data: dict = {}
            if src_settings.is_file():
                try:
                    loaded = json.loads(src_settings.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        data = loaded
                except (ValueError, OSError):
                    logger.warning("could not parse ~/.claude/settings.json; seeding bare")
            for key in _SEED_STRIP_KEYS:
                data.pop(key, None)
            _atomic_settings_write(dst_settings, data, mode=0o600)

        # .credentials.json: unconditional per-spawn copy — see docstring for
        # why any staleness guard here is a trap.
        src_creds = user_root / _CREDENTIALS_FILENAME
        dst_creds = root / _CREDENTIALS_FILENAME
        if src_creds.is_file():
            tmp = dst_creds.with_name(f"{dst_creds.name}.{os.getpid()}.tmp")
            try:
                tmp.write_bytes(src_creds.read_bytes())
                platform_compat.restrict_to_owner(tmp)
                os.replace(tmp, dst_creds)
            except BaseException:
                try:
                    tmp.unlink()
                except OSError:
                    pass
                raise
        elif not dst_creds.is_file():
            # No credentials anywhere (e.g. macOS Keychain): isolation would
            # leave the session signed out. Run unisolated instead.
            logger.info("no ~/.claude/.credentials.json; skipping CC config isolation")
            return ""

        return str(root)
    except Exception:
        logger.warning("CC config isolation seed failed; running unisolated", exc_info=True)
        return ""


# ── MCP server injection ────────────────────────────────────────────────
# kiro-cli receives its MCP servers through ``--agent <name>``, which points at
# the resolved spec in ``~/.kiro/agents/``.  claude-agent-acp has no equivalent:
# it reads neither that spec nor ``kirocrew.mcp.json``, so the servers must be
# handed to it in the ``session/new`` / ``session/load`` ``mcpServers`` array.
# Without this the Claude backend comes up with zero KiroCrew tools — no
# kirocrew-core, no cron, no ask_question — which looks like a working session
# right up until the agent needs to do anything.


def _acp_mcp_element(name: str, entry: dict) -> dict[str, Any] | None:
    """Shape one kiro ``mcpServers`` map entry as an ACP ``McpServer`` element.

    Deliberately emits ONLY the four schema fields (``name``/``command``/
    ``args``/``env``).  kiro-specific keys travel with the spec — ``autoApprove``
    above all — and dropping them is the safe direction on this backend: an
    auto-approved tool is approved inside the agent process and emits no
    ``session/request_permission``, so KiroCrew's PreToolUse gate (deny floor,
    governance ceiling, approval clamp) would never see the call.

    Returns ``None`` for an entry with no command, which cannot be launched.
    """
    command = entry.get("command")
    if not isinstance(command, str) or not command:
        return None
    args = [
        a if isinstance(a, str) else json.dumps(a, sort_keys=True, default=str)
        for a in (entry.get("args") or [])
    ]
    raw_env = entry.get("env")
    env = (
        [{"name": str(k), "value": str(v)} for k, v in raw_env.items()]
        if isinstance(raw_env, dict)
        else []
    )
    return {"name": name, "command": command, "args": args, "env": env}


def claude_session_mcp_servers(self) -> list:
    """Return the resolved agent's MCP servers in ACP array shape.

    Overrides ``AcpClient._claude_session_mcp_servers`` (the core's documented
    ``[]`` default) via ``register_acp_backends``.

    Only servers the spec actually MOUNTS are injected: a server declared in
    ``mcpServers`` but carrying no ``@name`` entry in ``tools`` is defined but
    not exposed on the kiro path, and injecting it here would hand the Claude
    backend a broader toolset than the same agent gets on kiro-cli.  A spec with
    no ``tools`` list at all mounts everything, matching kiro-cli.

    Pooled broker stubs are excluded: the core appends
    ``_pooled_mcp_servers()`` AFTER this list, and the same name appearing twice
    in one ``mcpServers`` array is ambiguous at best.  The stub wins because it
    is the pooling mechanism.

    Fail-soft — an unreadable or malformed spec yields ``[]`` (a session with no
    MCP tools) rather than breaking session creation.
    """
    from kiro_crew.agent import ensure_agent_materialized, kiro_agents_dir_path

    agent = getattr(self, "_agent", "") or ""
    if not agent:
        return []

    # Self-heal the managed default before reading it. The core does this on the
    # kiro branch of _spawn only (kiro-cli needs the file to register the mode);
    # the claude branch never touches it, so a dev checkout that skipped
    # ``kirocrew setup`` would otherwise read nothing and run tool-less.
    try:
        ensure_agent_materialized(agent)
        spec = json.loads((kiro_agents_dir_path() / f"{agent}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("cannot read agent spec for %r; claude session gets no MCP servers", agent)
        return []
    if not isinstance(spec, dict):
        return []

    servers = spec.get("mcpServers")
    if not isinstance(servers, dict):
        return []

    tools = spec.get("tools")
    mounted: set[str] | None = None
    if isinstance(tools, list):
        mounted = {t[1:] for t in tools if isinstance(t, str) and t.startswith("@")}

    try:
        pooled = {e.get("name") for e in self._pooled_mcp_servers() if isinstance(e, dict)}
    except Exception:
        logger.debug("pooled-stub lookup failed; injecting the full spec", exc_info=True)
        pooled = set()

    out: list[dict[str, Any]] = []
    for name, entry in sorted(servers.items()):
        if not isinstance(entry, dict):
            continue
        if mounted is not None and name not in mounted:
            continue
        if name in pooled:
            continue
        shaped = _acp_mcp_element(str(name), entry)
        if shaped is not None:
            out.append(shaped)
    logger.debug("claude session/new mcpServers: %s", [s["name"] for s in out])
    return out
