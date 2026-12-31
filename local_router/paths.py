"""Rutas propias del router local (RFC-INFER-001 F2).

El router ya no importa ``red_pill.core.paths``: resuelve su configuración y
datos con el mismo layout XDG (`red-pill`) pero sin acoplamiento al dominio.
"""

from __future__ import annotations

import os
from pathlib import Path

APP_DIR_NAME = "red-pill"


def _xdg_dir(env_name: str, fallback: str) -> Path:
	raw = (os.getenv(env_name) or "").strip()
	return Path(raw) if raw else Path.home() / fallback


def get_config_dir() -> Path:
	"""Directorio de configuración del router (`$XDG_CONFIG_HOME/red-pill`)."""
	return _xdg_dir("XDG_CONFIG_HOME", ".config") / APP_DIR_NAME


def get_data_dir() -> Path:
	"""Directorio de datos del router (`$XDG_DATA_HOME/red-pill`), creado si falta."""
	path = _xdg_dir("XDG_DATA_HOME", ".local/share") / APP_DIR_NAME
	path.mkdir(parents=True, exist_ok=True)
	return path


def default_runtime_socket() -> str:
	"""Ruta UDS por defecto (`$XDG_RUNTIME_DIR/red-pill/local_router.sock`)."""
	base = (os.getenv("XDG_RUNTIME_DIR") or "").strip() or f"/run/user/{os.getuid()}"
	return str(Path(base) / APP_DIR_NAME / "local_router.sock")


__all__ = ["APP_DIR_NAME", "default_runtime_socket", "get_config_dir", "get_data_dir"]
