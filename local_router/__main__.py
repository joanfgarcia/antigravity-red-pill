"""Entrypoint mínimo del router local (R0).

Hasta F2 la implementación sigue en ``scripts/local_router.py``; este módulo fija
el entrypoint del paquete propio (``python -m local_router``) para que la
migración a ``local_router.*`` no cambie el punto de arranque.
"""

from __future__ import annotations

from scripts.local_router import main

if __name__ == "__main__":
	raise SystemExit(main())
