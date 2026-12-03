"""Detect Claude Code installation.

2026-12-03: `~/.claude` puede sobrevivir a una desinstalación (symlinks de skills,
hooks, backups). Un directorio residual no es una instalación: el inyector no
debe sembrar CLAUDE.md/MCP en un Claude que ya no está. La marca fiable es el
binario `claude` o el árbol versionado de la instalación.
"""

import os
import shutil


def detect(workspace: str | None = None) -> bool:
	if shutil.which("claude"):
		return True
	return os.path.isdir(os.path.expanduser("~/.local/share/claude"))
