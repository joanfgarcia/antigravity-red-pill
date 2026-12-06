"""Política única de acceso a Hugging Face.

Una sola llave (`HF_OFFLINE`, en `config.py` / `.env`) decide si un proceso
puede hablar con el Hub. Los modelos que ya están en la caché se cargan sin
ninguna comprobación de frescura; el refresco/descarga es un trabajo
programado (Janitor) o un instalador explícito, nunca una decisión de la
llamada en caliente.

Se aplica en dos capas, porque `huggingface_hub` congela sus constantes al
importarse (`constants.HF_HUB_OFFLINE`):

- `apply_env()` fija `HF_HUB_OFFLINE` / `TRANSFORMERS_OFFLINE` antes de ese
  import (lo llama `config.get_config()`). Cubre a fastembed, transformers y
  cualquier librería que consulte la constante por dentro.
- `pretrained_kwargs()` devuelve `local_files_only=True` para nuestras
  llamadas a transformers, por si HF ya estaba importado en el proceso.

`download_env()` es la excepción controlada: construye el entorno de un
subproceso que SÍ puede descargar (refresco del Janitor, instaladores).
"""

from __future__ import annotations

import logging
import os
from typing import Dict, Optional

logger = logging.getLogger(__name__)


def offline() -> bool:
	"""True si el proceso no debe hablar con el Hub."""
	import red_pill.config as cfg

	return bool(cfg.HF_OFFLINE)


def local_files_only() -> bool:
	"""Alias explícito para los cargadores de modelos (fastembed)."""
	return offline()


def pretrained_kwargs() -> Dict[str, bool]:
	"""Kwargs para `from_pretrained`/`pipeline` coherentes con la política."""
	return {"local_files_only": True} if offline() else {}


def apply_env(value: Optional[bool] = None) -> None:
	"""Fija las variables que leen las librerías de HF.

	`value=None` resuelve la política (`HF_OFFLINE`). Se llama en
	`config.get_config()`, antes de cualquier import de HF.
	"""
	if value is None:
		value = offline()
	flag = "1" if value else "0"
	# La política manda: si `HF_OFFLINE=0`, un `HF_HUB_OFFLINE=1` heredado no
	# debe dejar el proceso en offline sin querer (y viceversa).
	os.environ["HF_HUB_OFFLINE"] = flag
	os.environ["TRANSFORMERS_OFFLINE"] = flag


def download_env(base: Optional[Dict[str, str]] = None) -> Dict[str, str]:
	"""Entorno para un subproceso que SÍ puede ir al Hub.

	Incluye `HF_OFFLINE=0` para que `red_pill.config` no vuelva a poner el
	proceso en modo offline al importarse dentro del hijo.
	"""
	env = dict(os.environ if base is None else base)
	env["HF_OFFLINE"] = "0"
	env["HF_HUB_OFFLINE"] = "0"
	env["TRANSFORMERS_OFFLINE"] = "0"
	return env


def effective_offline() -> bool:
	"""Lo que realmente ve `huggingface_hub`, no lo que pedimos.

	Si HF se importó antes que `red_pill.config`, su constante quedó congelada
	con el valor anterior. Este helper permite detectarlo en tests y logs.
	"""
	try:
		# Aplicar antes de importar: si HF aún no está cargado, su constante
		# nace con el valor correcto.
		apply_env()
		from huggingface_hub import constants

		return bool(constants.HF_HUB_OFFLINE)
	except Exception:
		return offline()


def warn_if_frozen() -> None:
	"""Avisa una vez si la política no llegó a tiempo al import de HF."""
	if not offline() or effective_offline():
		return
	logger.warning(
		"[HF-POLICY] huggingface_hub se importó antes que red_pill.config: "
		"HF_HUB_OFFLINE no aplica a este proceso; usa local_files_only en la llamada."
	)
