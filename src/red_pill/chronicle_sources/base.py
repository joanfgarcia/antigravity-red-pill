"""Base y descubrimiento de los Chronicle Source Plugins (pipeline de ARCHIVO).

NO confundir con `red_pill.metabolism.chronicle` (ChronicleExtractorPlugin):
aquello snatchea trayectorias hacia staging para alimentar la CONSOLIDACIÓN;
esto enumera y carga conversaciones completas para que `memento_migrate.py`
las vuelque al árbol Memento (raw/ + index.md, RFC-002). Desde 2026-09-11 la
ingesta cruda a Qdrant está retirada. Mismo patrón agnóstico que
JanitorMinion: añadir un orquestador nuevo (IDE/CLI) = un archivo nuevo en
este paquete, sin tocar el pipeline.
"""

from __future__ import annotations

import importlib
import logging
import pkgutil
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


class ChronicleSourcePlugin(ABC):
	"""Una fuente de conversaciones archivables (Antigravity, Claude Code, opencode...)."""

	name: str = "base"

	# Prefijo del session_id lógico en el árbol Memento. Antigravity queda SIN
	# prefijo porque sus puntos ya acuñados usan el cascade_id desnudo y el evict
	# de copias previas casa por session_id; toda fuente nueva DEBE prefijar para
	# que la clave lógica (session_id, sequence_index, role) no colisione entre IDEs.
	session_prefix: str = ""

	def qualify(self, conversation_id: str) -> str:
		"""session_id namespaced con el que la conversación vive en el árbol Memento."""
		return f"{self.session_prefix}{conversation_id}"

	def policy_id(self, conversation_id: str) -> str:
		"""session_id con el que la fuente aparece en `session_registry` (MEM-014).

		Por defecto es el mismo `conversation_id`; las fuentes que indexan por ruta
		(pi) lo sobrescriben para resolver el UUID del header.
		"""
		return conversation_id

	def is_enabled(self) -> bool:
		import red_pill.config as cfg

		return self.name in getattr(cfg, "CHRONICLE_ARCHIVE_SOURCES", ["antigravity"])

	def workspace_of(self, conversation_id: str) -> Optional[str]:
		"""Workspace de la conversación si la fuente lo conoce (RFC-002 Q6); None si no aplica."""
		return None

	def export_raw(self, conversation_id: str, dest_dir: "Path") -> Optional["Path"]:
		"""Copia verbatim provider-nativa a `dest_dir` (el `raw/` del Memento, RFC-002 §4.2).

		El raw es la copia de respaldo y punto único de backup del operador: con
		él el árbol se regenera desde cero sin provider stores. None si la fuente
		no lo soporta.
		"""
		return None

	def load_raw(self, raw_file: "Path") -> List[Dict[str, Any]]:
		"""Renormaliza mensajes desde una copia `raw/` previa (regeneración sin store)."""
		raise NotImplementedError(f"Source '{self.name}' does not support raw reload")

	@abstractmethod
	def discover(self) -> List[Tuple[str, int]]:
		"""[(conversation_id, step_count)] de todas las conversaciones visibles de la fuente."""

	@abstractmethod
	def load(self, conversation_id: str) -> List[Dict[str, Any]]:
		"""Mensajes normalizados [{role, content, timestamp}] de una conversación."""

	def load_canonical(self, conversation_id: str) -> List[Dict[str, Any]]:
		"""Turnos canónicos para el espejo de sesión (Fase 1, `session_mirror`).

		Aditivo: la ruta Memento sigue usando `load()`. El default degrada a texto
		(sin `tool_calls`); las fuentes que sí exponen tools nativas lo sobrescriben
		(opencode, claude_code) para no perder la pareja tool-call/resultado.
		"""
		turns: List[Dict[str, Any]] = []
		for message in self.load(conversation_id):
			role = str(message.get("role") or "")
			if role not in ("system", "user", "assistant", "tool"):
				continue
			content = message.get("content")
			if not isinstance(content, str):
				content = "" if content is None else str(content)
			if not content.strip():
				continue
			turns.append(
				{
					"role": role,
					"content": content,
					"tool_calls": None,
					"tool_call_id": None,
					"model": None,
					"ts": canonical_ts(message.get("timestamp")),
					"source_ref": None,
				}
			)
		return turns

	def models_of(self, conversation_id: str) -> Dict[str, int]:
		"""Modelo → turnos del asistente que lo usaron, en orden de aparición.

		Sale de `load_canonical` (las fuentes que lo sobrescriben traen `model`; el
		default no lo sabe y devuelve `{}`). Una sesión puede cambiar de modelo a mitad:
		por eso es un recuento y no un solo valor. Nunca lanza: sin dato, `{}`.
		"""
		counts: Dict[str, int] = {}
		try:
			turns = self.load_canonical(conversation_id)
		except Exception:
			return counts
		for turn in turns:
			model = turn.get("model")
			# `<synthetic>`: mensajes que fabrica el arnés (interrupción, error de API), no un modelo.
			if turn.get("role") == "assistant" and isinstance(model, str) and model and not model.startswith("<"):
				counts[model] = counts.get(model, 0) + 1
		return counts


def canonical_ts(value: Any) -> float:
	"""Timestamp a epoch en segundos (ISO o numérico); 0.0 si no es interpretable."""
	if value is None:
		return 0.0
	if isinstance(value, (int, float)):
		return float(value) if float(value) > 0 else 0.0
	try:
		from datetime import datetime

		text = str(value).strip().replace("Z", "+00:00")
		return datetime.fromisoformat(text).timestamp()
	except (TypeError, ValueError):
		return 0.0


def discover_source_plugins(only_enabled: bool = True) -> List[ChronicleSourcePlugin]:
	"""Auto-descubre las subclases de ChronicleSourcePlugin de este paquete."""
	import red_pill.chronicle_sources as sources_pkg

	plugins: List[ChronicleSourcePlugin] = []
	for _importer, mod_name, _ispkg in pkgutil.iter_modules(sources_pkg.__path__):
		if mod_name.startswith("_") or mod_name == "base":
			continue
		try:
			module = importlib.import_module(f"red_pill.chronicle_sources.{mod_name}")
			for attr_name in dir(module):
				attr = getattr(module, attr_name)
				if isinstance(attr, type) and issubclass(attr, ChronicleSourcePlugin) and attr is not ChronicleSourcePlugin:
					plugins.append(attr())
		except Exception as e:
			logger.error(f"[ChronicleSources] Failed to load source module '{mod_name}': {e}")

	if only_enabled:
		plugins = [p for p in plugins if p.is_enabled()]
	# Orden determinista: mismo barrido cada noche, logs comparables.
	plugins.sort(key=lambda p: p.name)
	return plugins
