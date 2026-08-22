"""Readiness for a Claude-backed install.

``KiroPrerequisiteService`` answers exactly one question — "is kiro-cli installed
and signed in" — and the dashboard treats a ``False`` as a full-screen,
un-dismissable first-run gate over ``/chat``.  On this edition kiro-cli is
deliberately absent, so that question is not merely unanswerable, it is the wrong
one: the backend the session actually launches is ``claude-agent-acp``.

Unlike providers and publish, readiness has no ``PlatformContext`` seam.  What it
does have is a lazy ``from kiro_crew.kiro_prerequisite import
KiroPrerequisiteService`` inside both ``dashboard/server.py`` construction sites
(``start_dashboard`` and ``start_api_server``), so rebinding the module attribute
substitutes this subclass the same way ``registry._bind_claude_provider`` does for
``AcpProvider``.  ``handlers/kiro_prerequisite._service`` gates on
``isinstance(..., KiroPrerequisiteService)``, which a subclass satisfies.

Only ``_probe`` is overridden.  Every reader — ``snapshot``, ``session_ready``,
``verified_ready``, ``warm_up`` — resolves through it onto ``self._status``, so
overriding that one method inherits the probe lock, the cache floor, and the
multi-tab coalescing rather than reimplementing them.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from kiro_crew.kiro_prerequisite import (
    _PROBE_CACHE_SECS,
    KiroPrerequisiteService,
    PrerequisiteStatus,
    _platform_label,
)

logger = logging.getLogger(__name__)

CLAUDE_DOCS_URL = "https://docs.claude.com/en/docs/claude-code/overview"
CLAUDE_LOGIN_COMMAND = "claude login"

# Present on Linux/Windows once Claude Code has been signed in. macOS keeps its
# credentials in the Keychain, so ABSENCE proves nothing — see _probe.
_CREDENTIALS_FILE = Path(".claude") / ".credentials.json"


class ClaudePrerequisiteService(KiroPrerequisiteService):
    """Reports readiness from the Claude backend instead of kiro-cli."""

    async def _probe(self, *, force: bool = False) -> PrerequisiteStatus:
        """Resolve the two binaries an ACP session actually needs.

        ``claude-agent-acp`` is the adapter KiroCrew spawns; ``claude`` is the
        native binary its SDK spawns in turn (the core passes it as
        ``CLAUDE_CODE_EXECUTABLE``).  Either one missing means a session cannot
        start, which is precisely what the gate exists to catch — and unlike a
        missing kiro-cli it is actionable, so it is reported as not-installed.

        Mirrors the base method's contract: honours ``self._assume_ready``, obeys
        the same cache window, and updates the same three fields under the same
        lock.
        """
        async with self._probe_lock:
            if self._assume_ready:
                return await self._settle(installed=True, authenticated=True)

            now = self._clock()
            if self._has_probed and not force and now - self._last_probe_at < _PROBE_CACHE_SECS:
                return self._status

            # Off the loop: both resolvers stat the filesystem and may shell out
            # to `mise which`. The base probe is careful about the same thing.
            acp_argv, claude_exe = await asyncio.to_thread(self._resolve_backend)
            installed = bool(acp_argv) and bool(claude_exe)
            if not installed:
                logger.warning(
                    "Claude backend not runnable (claude-agent-acp=%s, claude=%s); "
                    "dashboard will hold the setup gate",
                    bool(acp_argv),
                    bool(claude_exe),
                )
            return await self._settle(installed=installed, authenticated=installed)

    @staticmethod
    def _resolve_backend() -> tuple[object, str]:
        """Return ``(adapter_argv, claude_path)`` using the core's own resolvers.

        Deliberately the same functions ``AcpClient._spawn`` calls, so the gate
        cannot approve a layout the spawn path would then reject.
        """
        from kiro_crew.acp.client import _resolve_claude_acp_bin, _resolve_claude_code_executable

        from .seams import resolve_spawnable_claude_executable

        try:
            acp_argv = _resolve_claude_acp_bin()
        except Exception:
            logger.debug("claude-agent-acp resolution failed", exc_info=True)
            acp_argv = None
        # Prefer the spawnable override for the same reason the provider seeds it:
        # on Windows the PATH hit is a .cmd shim node refuses to spawn, and a gate
        # that approves it would greenlight a session that dies at session/new.
        claude_exe = resolve_spawnable_claude_executable()
        if not claude_exe:
            try:
                claude_exe = _resolve_claude_code_executable() or ""
            except Exception:
                logger.debug("claude executable resolution failed", exc_info=True)
                claude_exe = ""
        return acp_argv, claude_exe

    async def _settle(self, *, installed: bool, authenticated: bool) -> PrerequisiteStatus:
        """Write the status latch and the probe bookkeeping the readers use."""
        ready = installed and authenticated
        self._status = PrerequisiteStatus(
            platform=_platform_label(self._platform),
            installed=installed,
            authenticated=authenticated,
            ready=ready,
            # No kiro first-run exists on this edition, so a runnable backend IS a
            # completed setup. This is the field the SPA's blocking gate reads
            # (kiroPrerequisiteIsBlocking -> !initial_setup_complete), so leaving
            # it False would hold the full-screen panel even with ready=True.
            initial_setup_complete=ready,
            docs_url=CLAUDE_DOCS_URL,
            login_command=CLAUDE_LOGIN_COMMAND,
            sso_login_command=CLAUDE_LOGIN_COMMAND,
        )
        # Keep the property in step with the latch: handlers read it directly on
        # the probe-failure path, where it decides whether a returning user is
        # demoted to first-run.
        self._initial_setup_complete = bool(self._status.initial_setup_complete)
        self._last_probe_at = self._clock()
        self._has_probed = True
        if ready and not (self._home / _CREDENTIALS_FILE).is_file():
            # Diagnostic only, NEVER a gate. The file is absent on macOS (Keychain)
            # by design, and a false negative here would strand the user behind a
            # full-screen panel whose only remedy is a kiro-cli login they must not
            # run. A false positive costs one clear AcpAuthRequired error on the
            # first turn instead — the same authority the core defers to for
            # kiro-cli (see KiroPrerequisiteService.session_ready).
            logger.info(
                "no %s found; if Claude is signed out the first turn will say so",
                _CREDENTIALS_FILE,
            )
        return self._status
