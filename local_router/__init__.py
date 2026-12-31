"""Local inference governor (RFC-INFER-001).

The module lives in its own top-level package and does not import red-pill
code. Entrypoint: ``python -m local_router``; the client-facing contract lives
in ``local_router.contract``.
"""

from __future__ import annotations

from local_router.contract import CONTRACT_VERSION

__all__ = ["CONTRACT_VERSION"]
