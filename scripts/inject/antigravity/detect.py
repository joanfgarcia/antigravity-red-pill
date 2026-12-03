"""Detect Antigravity (Gemini Code Assist) installation.

2026-12-03: `~/.gemini` puede existir solo porque la telemetría de Red Pill
escribe `antigravity/rules/00_bunker_telemetry.md`. Un directorio residual no
es una instalación: si el IDE ya no está, el inyector no debe sembrar
GEMINI.md/MCP. La marca fiable es el binario `agy` o el árbol de extensiones.
"""

import os
import shutil


def detect(workspace: str | None = None) -> bool:
	if shutil.which("agy"):
		return True
	root = os.path.expanduser("~/.antigravity")
	return os.path.isdir(os.path.join(root, "extensions")) or os.path.exists(
		os.path.join(root, "extensions.json")
	)
