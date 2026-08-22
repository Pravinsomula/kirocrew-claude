"""Composition root — the ``kirocrew.plugins`` entry point.

``discovery.discover_companion_context`` does ``build_context = ep.load()`` then
``ctx = build_context(cfg)`` and expects a :class:`PlatformContext` back.  Any
exception raised here is normalised to ``PlatformCompositionError`` and boot
fails closed, so keep this thin.
"""

from __future__ import annotations

import dataclasses
import logging
from typing import Any

from .registry import ClaudeProviderRegistry

logger = logging.getLogger(__name__)


def build_context(cfg: Any) -> Any:
    """Compose the all-defaults context, then swap in the Claude registry.

    Exactly the pattern PlatformContext's own docstring describes: "the Amazon
    companion replaces a subset via ``dataclasses.replace`` in its composition
    root."  Everything else — governance, security, sandbox policy, agent
    runtime — stays on the upstream defaults, so this inherits KiroCrew's
    security posture rather than reimplementing it.
    """
    from kiro_crew.platform.bootstrap import build_default_context
    from kiro_crew.platform.profile import PROFILE_ENTERPRISE

    ctx = build_default_context(cfg, profile=PROFILE_ENTERPRISE)
    ctx = dataclasses.replace(ctx, providers=ClaudeProviderRegistry())

    logger.info("kirocrew-claude: composed context (profile=%s)", ctx.profile)
    return ctx
