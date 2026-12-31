"""Resolución ``task → model_id`` del router local (RFC-INFER-001 D-06).

Red-pill conserva ``task_profiles.yaml`` y decide qué modelo usa cada tarea; el
router solo conoce ids de su catálogo. Este módulo es el único punto de
traducción entre ambos mundos para el seam ``inference_client``.
"""

from __future__ import annotations

import logging
import os

from red_pill.core.model_runtime import ModelRuntimeConfigError, resolve_task_conduct

logger = logging.getLogger(__name__)

EDGE_TASK = "edge"
DEFAULT_EDGE_MODEL = "granite_4_2_8b"
ENV_EDGE_MODEL = "REDPILL_EDGE_PROFILE"


def resolve_task_model(task_id: str, *, fallback: str | None = None) -> str | None:
	"""Devuelve el ``model_id`` candidato default de ``task_id`` o ``fallback``.

	Un task sin perfil resoluble no inventa un modelo: cae al fallback explícito
	(si lo hay) y deja constancia para que el operador corrija la config.
	"""
	try:
		conduct = resolve_task_conduct(task_id)
	except ModelRuntimeConfigError as exc:
		logger.debug("task '%s' sin perfil de tarea: %s", task_id, exc)
		return fallback
	model_id = str(conduct.get("profile") or "").strip()
	if not model_id:
		logger.warning("task '%s' sin candidato de modelo resoluble", task_id)
		return fallback
	return model_id


def resolve_edge_model() -> str | None:
	"""Modelo del carril ``edge`` (EdgeEngine); override por ``REDPILL_EDGE_PROFILE``."""
	fallback = (os.getenv(ENV_EDGE_MODEL) or DEFAULT_EDGE_MODEL).strip() or None
	return resolve_task_model(EDGE_TASK, fallback=fallback)
