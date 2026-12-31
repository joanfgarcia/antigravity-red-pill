"""Local inference governor (RFC-INFER-001).

The module lives in its own top-level package so F2 can move governance out of
``red_pill`` without importing red-pill code. During F0/R0 the legacy entrypoint
is still ``scripts/local_router.py``; the client-facing contract lives in
``local_router.contract``.
"""

from __future__ import annotations

from local_router.contract import CONTRACT_VERSION

__all__ = ["CONTRACT_VERSION"]
