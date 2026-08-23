"""The ``ProviderRegistry`` that selects the Claude ACP backend."""

from __future__ import annotations

import logging
import os
from typing import Any, Callable

logger = logging.getLogger(__name__)


def _to_claude_model_id(model: Any) -> Any:
    """Translate a kiro / canonical model id to its ``claude_code`` provider id.

    The stock factory ends its model resolution with
    ``model_registry.to_acp_id(m)``, which yields a **kiro-cli** id
    (``opus-4.8-1m`` -> ``claude-opus-4.8``) because upstream deleted the
    ``_claude_code`` factory that used to own the other half of the translation.
    claude-agent-acp accepts only its own ``global.anthropic.*`` ids, so without
    this every explicit model pick reaches ``session/set_config_option`` and
    ``settings.local.json`` as an id the adapter cannot match — it falls back to
    its default and the 1M window silently collapses to 200K.

    ``auto`` / empty pass through untouched: they mean "let the backend pick",
    which the adapter resolves from the ``availableModels`` allowlist that
    ``write_claude_local_settings`` writes.  An id the registry knows but has no
    ``claude_code`` row for also passes through — a wrong-but-explicit id fails
    loudly at ``session/new``, where blanking it would quietly run a different
    model than the user chose.

    NATIVE (non-Bedrock) installs skip translation entirely.  The registry's
    ``claude_code`` column holds Bedrock inference-profile ids, which the native
    backend rejects; its own ids arrive from the list it advertises at
    ``session/new`` (captured by ``_capture_available_models``, which is what the
    dashboard picker offers), and those are already correct on the wire.
    Translating there would turn a valid ``opus`` — a registry alias — into a
    profile id the native backend has never heard of.
    """
    from kiro_crew import model_registry
    from kiro_crew.acp.client import DEFAULT_MODEL

    from .seams import bedrock_mode

    if not isinstance(model, str) or not model or model == DEFAULT_MODEL:
        return model
    if not bedrock_mode():
        return model
    resolved = model_registry.to_provider_id(model, "claude_code")
    if not resolved:
        logger.warning("no claude_code id for model %r; passing it through unchanged", model)
        return model
    if resolved != model:
        logger.debug("model %r -> claude_code id %r", model, resolved)
    return resolved


def _with_claude_executable(extra_env: Any) -> Any:
    """Seed ``CLAUDE_CODE_EXECUTABLE`` into the child env when the core's own
    resolution would land on something node cannot spawn (Windows npm shims).

    ``_spawn`` applies ``extra_env`` BEFORE its ``if not env.get(...)`` fallback,
    so a value placed here wins over the core's PATH lookup — and an operator who
    exported the variable themselves still wins over both, since the resolver
    honours the env override first and then reports nothing to change.
    """
    from .seams import ensure_isolated_cc_config, resolve_spawnable_claude_executable

    merged = dict(extra_env or {})
    exe = resolve_spawnable_claude_executable()
    if exe:
        # Never clobber a caller-supplied value: the caller is closer to the session.
        merged.setdefault("CLAUDE_CODE_EXECUTABLE", exe)
    # Config isolation: keep the operator's personal plugins and global MCP
    # servers out of agent sessions (correctness), and their startup cost out
    # of every first turn (measured ~20s on this host). An operator who
    # exported CLAUDE_CONFIG_DIR themselves wins via setdefault + the child
    # env inheriting os.environ before extra_env is applied.
    if "CLAUDE_CONFIG_DIR" not in os.environ:
        iso = ensure_isolated_cc_config()
        if iso:
            merged.setdefault("CLAUDE_CONFIG_DIR", iso)
    return merged if merged else extra_env


def _bind_models_api() -> None:
    """Rebind ``kiro_crew.dashboard.handlers.api_models``.

    The core handler shells out to ``kiro-cli chat --list-models``, which does
    not exist on this edition — every poll answers 503 and the picker stays on
    its auto-only fallback. The replacement reads the model selector the live
    claude session advertised at ``session/new``.

    ``server.py`` holds the ``handlers`` PACKAGE (module-scope import) and reads
    ``handlers.api_models`` off it at route-registration time inside
    ``start_dashboard`` — after this bind runs at bootstrap. Idempotent.
    """
    import kiro_crew.dashboard.handlers as handlers_pkg

    if getattr(handlers_pkg.api_models, "_kirocrew_claude_bound", False):
        return

    from .models_api import api_models

    api_models._kirocrew_claude_bound = True  # type: ignore[attr-defined]
    handlers_pkg.api_models = api_models
    logger.info("kirocrew-claude: bound /api/models to the live Claude session")


def _bind_model_translation() -> None:
    """Make ``to_provider_id(…, "claude_code")`` the identity on native installs.

    The registry's ``claude_code`` column holds Bedrock inference-profile ids.
    On a native (non-Bedrock) install that whole namespace is inapplicable — the
    valid ids are the ones the adapter itself advertises (``opus[1m]``,
    ``sonnet``, ``haiku``) — yet three core paths still translate through the
    column before the wire: ``chat_handlers._wire_model_id`` (the picker's live
    switch), the warm-pool post-claim switch in ``session.py``, and the cron
    handlers. Most advertised ids pass through unchanged only by luck of not
    being registry aliases; ``sonnet`` IS an alias and gets rewritten to
    ``global.anthropic.claude-sonnet-4-6[1m]``, which the native backend
    rejects — a picker row that errors when clicked.

    No caller from-imports the function (verified), so wrapping the module
    attribute covers every site. ``""``/``"auto"`` still delegate to the
    original (the ``auto -> ""`` collapse is behavior, not translation), every
    other value passes through untouched, and Bedrock mode and every other
    provider are delegated unchanged. Idempotent.
    """
    from kiro_crew import model_registry

    if getattr(model_registry.to_provider_id, "_kirocrew_claude_bound", False):
        return

    from .seams import bedrock_mode

    _orig = model_registry.to_provider_id

    def to_provider_id(canonical_or_id: str, provider: str) -> str:
        if provider == "claude_code" and canonical_or_id not in ("", "auto") and not bedrock_mode():
            return canonical_or_id
        return _orig(canonical_or_id, provider)

    to_provider_id._kirocrew_claude_bound = True  # type: ignore[attr-defined]
    model_registry.to_provider_id = to_provider_id  # type: ignore[assignment]
    logger.info("kirocrew-claude: to_provider_id(claude_code) is identity in native mode")


def _bind_prerequisite_service() -> None:
    """Rebind ``kiro_crew.kiro_prerequisite.KiroPrerequisiteService``.

    The dashboard's first-run gate probes for kiro-cli, which this edition does
    not ship — so on an otherwise healthy Claude install it holds a full-screen
    "Install Kiro CLI" panel over ``/chat`` forever, and returns 503 from
    ``/api/models``, ``/api/sessions/usage``, the destructive reruns, and
    ``/v1/chat/completions``.

    Both construction sites (``dashboard/server.py`` ``start_dashboard`` and
    ``start_api_server``) import the symbol lazily inside the function, so the
    rebind is picked up exactly like ``AcpProvider``'s. Idempotent.
    """
    import kiro_crew.kiro_prerequisite as prereq_mod

    if getattr(prereq_mod.KiroPrerequisiteService, "_kirocrew_claude_bound", False):
        return

    from .prerequisite import ClaudePrerequisiteService

    ClaudePrerequisiteService._kirocrew_claude_bound = True  # type: ignore[attr-defined]
    prereq_mod.KiroPrerequisiteService = ClaudePrerequisiteService  # type: ignore[misc]
    logger.info("kirocrew-claude: bound KiroPrerequisiteService to the Claude backend")


def _bind_claude_provider() -> None:
    """Rebind ``kiro_crew.providers.acp.AcpProvider`` to the Claude subclass.

    ``KiroCrewConfig.create_provider_factory`` imports ``AcpProvider`` from
    ``kiro_crew.providers.acp`` *inside* the method and closes over it, then
    constructs it with keyword args only — and never passes ``acp_backend`` (it
    defaults to ``""``, i.e. kiro-cli).  Rebinding the module attribute means the
    closure captures our subclass, so the whole ~70 lines of model / effort /
    MCP-gateway resolution in the stock factory is reused verbatim rather than
    duplicated here.

    Every other construction site (``session.py``, ``eval/runner.py``) also
    imports the symbol lazily inside a function, so they pick up the subclass
    too.  The module-level import in ``dashboard/chat_handlers.py`` is only ever
    used for ``isinstance`` checks and type hints, which a subclass satisfies.

    Idempotent, and called from ``register_acp_backends`` so the swap lands once
    at boot rather than whenever the first factory happens to be built.
    """
    import kiro_crew.providers.acp as acp_mod
    from kiro_crew.acp.types import ACP_BACKEND_CLAUDE

    if getattr(acp_mod.AcpProvider, "_kirocrew_claude_bound", False):
        return

    _Base = acp_mod.AcpProvider

    class ClaudeAcpProvider(_Base):  # type: ignore[misc, valid-type]
        _kirocrew_claude_bound = True

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            # KiroCrew >= 0.5 passes acp_backend explicitly from config
            # (agent.acp_backend), and _normalize_acp_backend coerces any
            # non-selectable value — "claude" included — back to the kiro
            # default, so a setdefault alone never lands. Installing this
            # plugin IS the operator's backend choice: the kiro default is
            # overridden, while an explicit non-kiro pick (e.g. KAS) is
            # left alone.
            from kiro_crew.acp.types import ACP_BACKEND_KIRO

            if kwargs.get("acp_backend", ACP_BACKEND_KIRO) == ACP_BACKEND_KIRO:
                kwargs["acp_backend"] = ACP_BACKEND_CLAUDE
            # Translate at the single construction point every caller funnels
            # through, so the cold-start factory, the eval runner, and the
            # subagent path all agree. The live switch paths translate on their
            # own (chat_handlers._wire_model_id, SessionManager's warm-pool
            # post-claim switch), and re-translating an already-claude id is a
            # no-op there.
            if "model" in kwargs:
                kwargs["model"] = _to_claude_model_id(kwargs["model"])
            kwargs["extra_env"] = _with_claude_executable(kwargs.get("extra_env"))
            super().__init__(*args, **kwargs)

    acp_mod.AcpProvider = ClaudeAcpProvider  # type: ignore[misc]
    logger.info("kirocrew-claude: bound AcpProvider to %s", ACP_BACKEND_CLAUDE)


class ClaudeProviderRegistry:
    """Routes ACP sessions to ``claude-agent-acp`` instead of ``kiro-cli``.

    Two levers, matching the two things upstream removed:

    * ``register_acp_backends`` re-attaches the deleted client-side seams onto
      ``AcpClient`` (the core calls them through ``getattr`` guards / an
      overridable ``[]`` default, so they are inert until something like this
      attaches them) and binds the provider class.
    * ``create_factory`` returns the stock factory, which now constructs
      ``AcpProvider`` with ``acp_backend=ACP_BACKEND_CLAUDE`` — what flips
      ``AcpClient._is_claude`` and lights up the whole dormant branch set.
    """

    # ── seam re-attachment ──────────────────────────────────────────────
    def register_acp_backends(self) -> None:
        from kiro_crew.acp.client import AcpClient

        from .seams import claude_session_mcp_servers, write_claude_local_settings

        # The core's spawn path does:
        #     _seed = getattr(self, "_write_claude_local_settings", None)
        #     if callable(_seed): _seed()
        # ...so attaching the function to the class is the whole mechanism.
        # MUST land on the primary spawn path (not just the model-substitution
        # retry) or a claude session collapses to the 200K default window.
        AcpClient._write_claude_local_settings = (  # type: ignore[attr-defined]
            write_claude_local_settings
        )

        # This one OVERRIDES a real method rather than filling a getattr hole:
        # the core defines _claude_session_mcp_servers() returning [] and
        # documents it as the companion's seam. Without the override a claude
        # session gets no MCP servers at all (the adapter reads neither the kiro
        # agent spec nor kirocrew.mcp.json).
        AcpClient._claude_session_mcp_servers = (  # type: ignore[method-assign]
            claude_session_mcp_servers
        )

        # Bind the provider class here too, so backend selection is settled once
        # at boot instead of on the first create_factory call.
        _bind_claude_provider()

        # Readiness must be rebound BEFORE the dashboard constructs its service,
        # which happens later in gateway startup — register_acp_backends runs at
        # the tail of bootstrap_context, so it comfortably precedes it.
        _bind_prerequisite_service()

        # Same ordering argument: both must land before start_dashboard
        # registers routes / before the first picker switch.
        _bind_models_api()
        _bind_model_translation()

        logger.info("kirocrew-claude: attached Claude ACP client seams")

    # ── backend selection ───────────────────────────────────────────────
    def create_factory(self, cfg: Any) -> Callable[..., Any]:
        """Return the stock factory, with ``AcpProvider`` pre-bound to Claude.

        The bind is repeated (idempotently) because ``bootstrap_context`` treats
        ``register_acp_backends`` as best-effort — it logs and continues on
        failure — and a factory built after a failed registration must not
        silently hand back a kiro-cli provider.
        """
        _bind_claude_provider()
        return cfg.create_provider_factory()
