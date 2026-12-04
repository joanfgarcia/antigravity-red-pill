"""Resolución del perfil de rol para los inyectores (RFC-HARNESS-001).

Vive en el paquete de inyección y no en `inject_anchor.py` porque ese script es
**pre-seed**: `test_preseed_scripts_son_standalone` exige que los scripts de la
fase de siembra no importen `red_pill`, y el contrato `--profile` sí necesita el
registro de perfiles (`red_pill.harness.profile`). El paquete `scripts/inject/`
ya resuelve perfiles en los adaptadores (opencode/pi), así que aquí está su sitio:
un solo contrato, una sola implementación.
"""

from __future__ import annotations

import os
import sys
from typing import Any


def resolve_profile(profile: Any) -> Any:
	"""`rol:capacidad:egress` → bundle del registro; `full`/vacío → `None`.

	Importa `red_pill` de forma perezosa y con `src/` resuelto desde la ruta del
	propio fichero (no de `cwd`): el inyector corre en la máquina del operador,
	a veces antes de instalar el paquete.
	"""
	spec = str(profile or "").strip()
	if not spec or spec == "full":
		return None
	parts = spec.split(":")
	if len(parts) != 3:
		raise ValueError("--profile debe ser `rol:capacidad:egress` (p.ej. worker:local-9b:none) o `full`")
	root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
	src = os.path.join(root, "src")
	if src not in sys.path:
		sys.path.insert(0, src)
	from red_pill.harness.profile import resolve  # noqa: PLC0415 — import perezoso a propósito

	return resolve(parts[0], parts[1], parts[2])
