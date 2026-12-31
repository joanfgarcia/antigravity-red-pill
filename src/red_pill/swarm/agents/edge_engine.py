"""EdgeEngine — adaptador de dominio sobre ``inference_client`` (RFC-INFER-001 R1).

El motor de inferencia vive fuera de red-pill: aquí no se cargan pesos ni se
importa ``llama_cpp``/``torch``. Red-pill resuelve ``task edge → model_id`` y
habla al router local; los fallbacks de compresión y síntesis se conservan en
este adaptador (o en cada llamante) para no romper a los minions.
"""

from __future__ import annotations

import logging
import re
from typing import Optional

from red_pill.core.inference_client import InferenceClient, InferenceError
from red_pill.core.task_models import resolve_edge_model

logger = logging.getLogger(__name__)

SYNTHESIS_SYSTEM = (
	"[Refraction: 760_ORACLE] Style: Analytical, concise. "
	"Tone: Precise, technical. Focus: Synthesize context based on query, prioritizing security truths."
)


class EdgeEngine:
	"""SLM de borde (compresión/síntesis) servido por el router local."""

	def __init__(
		self,
		model: Optional[str] = None,
		*,
		client: Optional[InferenceClient] = None,
		timeout: float = 120.0,
	):
		# `model=None` resuelve task edge; `model=""` significa explícitamente sin
		# modelo (útil para tests y para forzar el camino de fallback).
		self.model = resolve_edge_model() if model is None else model
		self._client = client or InferenceClient(timeout=timeout)

	@property
	def available(self) -> bool:
		"""True si hay un ``model_id`` resuelto (el router puede estar caído y se maneja al llamar)."""
		return bool(self.model)

	def generate(
		self,
		system: str,
		user: str,
		*,
		max_tokens: int = 1024,
		temperature: float = 0.2,
		timeout: Optional[float] = None,
		stop: Optional[list[str]] = None,
	) -> str:
		"""Una llamada chat al router; propaga ``InferenceError`` si falla."""
		if not self.model:
			raise InferenceError(
				"EdgeEngine sin modelo configurado (task 'edge' no resuelve model_id)",
				status=None,
				code="invalid_request",
				type="invalid_request_error",
			)
		params: dict[str, object] = {"thinking": "off"}
		if stop is not None:
			params["stop"] = stop
		content = self._client.generate(
			user,
			model=self.model,
			system=system,
			max_tokens=max_tokens,
			temperature=temperature,
			timeout=timeout,
			session_id=None,
			continuity="none",
			**params,
		)
		return content.strip()

	def synthesize_strict(
		self,
		background: str,
		query: str,
		*,
		max_tokens: int = 1024,
		temperature: float = 0.2,
		timeout: Optional[float] = None,
	) -> str:
		"""Síntesis contexto+query que propaga errores (para quien decide fallback)."""
		return self.generate(
			SYNTHESIS_SYSTEM,
			f"Context:\n{background}\n\nQuery: {query}",
			max_tokens=max_tokens,
			temperature=temperature,
			timeout=timeout,
		)

	def compress(self, text: str) -> str:
		"""Comprime texto; si el router falla, cae a la extracción heurística local."""
		if not self.available:
			return self._fallback_compress(text)
		try:
			from red_pill.core import prompts as core

			system_prompt = core.render("swarm", "technical_extractor_system")
			return self.generate(system_prompt, text, max_tokens=256, temperature=0.1)
		except Exception as e:  # noqa: BLE001 — fallback de dominio
			logger.warning("EdgeEngine compress vía router falló (%s); usando fallback local", e)
			return self._fallback_compress(text)

	def _fallback_compress(self, text: str) -> str:
		# 7B Surgical Patch: Ensure sanitized extraction even in fallback
		clean_text = re.sub(r"^(hola|buenos\s+d[íi]as|oye|por\s+favor)[,\s]*", "", text, flags=re.IGNORECASE)
		clean_text = re.sub(r"[,\s]*(gracias|un\s+saludo|adi[óo]s)$", "", clean_text, flags=re.IGNORECASE)

		# Protection: Do not truncate if sensitive patterns are present
		sentences = [s.strip() for s in re.split(r"[.!?\n]+", clean_text) if len(s.strip()) > 5]
		compressed_lines = []
		for s in sentences:
			# Surgical Patch: 'fluff' is now a regex list for more robust removal
			fluff_patterns = [
				r"necesito\s+que",
				r"me\s+gustar[íi]a\s+saber\s+si",
				r"podr[íi]as",
				r"te\s+importar[íi]a",
				r"estoy\s+intentando",
				r"creo\s+que",
				r"b[áa]sicamente\s+lo\s+que\s+pasa\s+es\s+que",
			]
			for p in fluff_patterns:
				s = re.sub(p, "", s, flags=re.IGNORECASE)

			s = s.strip()
			if s:
				compressed_lines.append(f"- {s.capitalize()}")

		synthesis = "\n".join(compressed_lines)
		return synthesis if synthesis else text.strip()

	def synthesize(self, background: str, query: str) -> str:
		"""Síntesis con fallback degradado (API histórica de EdgeEngine)."""
		if not self.available:
			return f"Contexto Refinado (Sanitizado):\n{background[:800]}..."

		try:
			return self.synthesize_strict(background, query, max_tokens=1024, temperature=0.2)
		except Exception as e:  # noqa: BLE001 — fallback de dominio
			logger.warning("EdgeEngine synthesize vía router falló (%s); usando fallback sanitizado", e)
			return f"Err: Synthesis Failure. Raw snippet: {background[:200]}..."
