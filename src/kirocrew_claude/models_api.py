"""``GET /api/models`` for a Claude-backed install.

The core handler shells out to ``kiro-cli chat --list-models`` unconditionally,
so on this edition it answers 503 ("kiro binary not resolved") forever — and the
SPA polls it every 8s while the list is degraded, filling the console with
errors and leaving the model picker on its auto-only fallback.

The correct source already exists in-process: a live ``claude-agent-acp``
session advertises its model selector in the ``session/new`` response, which
``AcpClient`` retains (``_capture_available_models`` for the Bedrock-style
``models`` dict, ``_store_session_config`` for the native ``configOptions``
list). ``SessionManager.active_providers()`` is the documented way to reach it
— its own docstring names "the model list … a claude-agent-acp session
advertises" as the intended use.

Bound over ``kiro_crew.dashboard.handlers.api_models`` by
``registry._bind_models_api``: ``server.py`` imports the ``handlers`` package at
module scope and dereferences ``handlers.api_models`` at route-registration
time inside ``start_dashboard``, which runs after ``register_acp_backends``.

Response contract (what the SPA's ``fetchAvailableModels`` reads): a JSON array
of ``{model_name, description, context_window?}``. ``model_name`` is BOTH the
row label and the wire value later sent on a switch, so it must be an id the
adapter accepts verbatim — exactly what the advertised option values are.
"""

from __future__ import annotations

import logging
from typing import Any

from aiohttp import web

logger = logging.getLogger(__name__)

# The adapter's own "let the backend choose" sentinel. The dashboard already
# renders an Auto row (wire value ""), which means the same thing, so keeping
# this would show two spellings of the same choice.
_ADAPTER_DEFAULT_SENTINEL = "default"

# Last non-empty list served. A gateway with no live claude session (cold start,
# or all slots idle-reaped) still gets a populated picker instead of a 503 —
# model entitlement does not change between sessions of the same login.
_LAST_GOOD: list[dict[str, Any]] = []


def _window_for(model_id: str) -> int | None:
    """Best-effort context window for a native id, or None when unknown.

    ``model_registry.model_window`` already knows the two signals that matter
    here: a registry alias match, and the ``[1m]`` heuristic that catches native
    ids like ``opus[1m]`` (its step 5 — deliberately NOT gated behind
    ``has_known_window``, which checks only the cache/registry/supplementary
    sources and would drop exactly those rows). Unknown stays None — the
    frontend has its own fallback and treats a missing window as "the backend
    did not say".
    """
    from kiro_crew import model_registry

    try:
        return model_registry.model_window(model_id)
    except Exception:
        logger.debug("window lookup failed for %r", model_id, exc_info=True)
        return None


def _row(model_id: str, name: str, description: str) -> dict[str, Any]:
    row: dict[str, Any] = {
        "model_name": model_id,
        "display_name": name or model_id,
        "description": description or "",
    }
    window = _window_for(model_id)
    if window:
        row["context_window"] = window
    return row


def _rows_from_client(client: Any) -> list[dict[str, Any]]:
    """Extract model rows from one live ``AcpClient``, or ``[]``.

    Two shapes, matching the two ways the adapter advertises:

    * ``available_models()`` — the ``models`` dict (Bedrock-style deployments
      populate this with real ``modelId`` rows).
    * the ``configOptions`` entry with ``id == "model"`` — the native backend's
      selector; its option ``value``s are the ids ``session/set_config_option``
      accepts.
    """
    advertised = []
    try:
        advertised = client.available_models()
    except Exception:
        logger.debug("available_models() failed", exc_info=True)
    if advertised:
        return [
            _row(m.get("modelId", ""), m.get("name", ""), m.get("description", ""))
            for m in advertised
            if isinstance(m, dict) and m.get("modelId")
        ]

    for opt in getattr(client, "_acp_config_options", []) or []:
        if not isinstance(opt, dict) or opt.get("id") != "model":
            continue
        rows = []
        for choice in opt.get("options") or []:
            if not isinstance(choice, dict):
                continue
            value = str(choice.get("value") or "")
            if not value or value == _ADAPTER_DEFAULT_SENTINEL:
                continue
            rows.append(
                _row(value, str(choice.get("name") or ""), str(choice.get("description") or ""))
            )
        return rows
    return []


def rows_from_providers(providers: list) -> list[dict[str, Any]]:
    """Model rows from the first live claude provider that advertises any."""
    from kiro_crew.providers.acp import is_claude_backend

    for provider in providers:
        if not is_claude_backend(provider):
            continue
        client = getattr(provider, "client", None)
        if client is None:
            continue
        rows = _rows_from_client(client)
        if rows:
            return rows
    return []


async def api_models(request: web.Request) -> web.Response:
    """GET /api/models — the model list the live Claude backend advertises.

    Spawns nothing, so the core handler's ``reject_if_kiro_unverified`` guard
    (which exists to stop an unauthenticated ``kiro-cli`` spawn from opening a
    browser login on every poll) has no hazard to guard here and is omitted.
    Auth is unchanged: the route sits behind the same token middleware.
    """
    state = request.app["state"]
    sessions = getattr(state, "sessions", None)
    providers = sessions.active_providers() if sessions is not None else []

    rows = rows_from_providers(providers)
    if rows:
        _LAST_GOOD[:] = rows
        return web.json_response(rows)
    if _LAST_GOOD:
        return web.json_response(list(_LAST_GOOD))
    # No live session yet and nothing remembered: 503 keeps the client's
    # retry/cache behavior (a 200 [] would be cached as a real empty list).
    return web.json_response({"error": "no live claude session to read models from"}, status=503)
