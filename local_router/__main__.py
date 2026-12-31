"""Entrypoint del router local (`python -m local_router`)."""

from __future__ import annotations

from local_router.router import main

if __name__ == "__main__":
	raise SystemExit(main())
