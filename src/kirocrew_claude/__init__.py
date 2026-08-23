"""Companion plugin re-enabling KiroCrew's dormant Claude ACP backend.

KiroCrew's public edition ships kiro-cli as its only wired ACP backend, but
keeps the full ``ACP_BACKEND_CLAUDE`` protocol seam alive in ``acp/client.py``
(the ``_is_claude`` branches).  Upstream removed only the *registration glue*
during de-Amazoning and left ``ProviderRegistry.register_acp_backends`` as the
documented re-attachment point:

    # platform/defaults.py
    def register_acp_backends(self) -> None:
        # The public edition registers no extra ACP backends.  The companion
        # re-registers a Claude backend here via the acp/client.py:_is_claude
        # seam.

This package is that companion.  It edits nothing in KiroCrew.
"""

__version__ = "0.1.1"
