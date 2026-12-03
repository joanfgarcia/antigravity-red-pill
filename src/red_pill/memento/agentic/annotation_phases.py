"""Annotate phase logic — extract, voice rewrite, post-rewrite dedup and dual scoring.

Split from annotate.py (SHARD-PS-04). Consumes the transport; no partial-state IO.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import prompts, runtime
from .annotation_quality import _ALETH_OPENER, dedup_annotations, is_first_person, looks_english, quality_flags
from .fragments import _as_list, balanced_chunks

logger = logging.getLogger(__name__)


_SCORE_BATCH = 20

# Tamaño mínimo al que se baja troceando tras un corte (2026-11-28). Por debajo,
# el corte se propaga: el pase aborta sin podar disco, como siempre.
_MIN_TRUNCATED_CHARS = 1200


def _ideas_or_raise(raw: str, prompt_id: str) -> List[Dict[str, Any]]:
	"""Parsea el array de ideas; un JSON abierto es un CORTE, no una lista vacía.

	E-e03edb (2026-11-19): con `finish_reason=length` el array llega sin cerrar,
	`_extract_json_array` devolvía None y el pase seguía con 0 ideas: podaba las
	notas previas de la sesión y la sellaba. Levantar aquí corta el pase antes de
	tocar disco (annotate escribe poda y `_meta` al final) y el runner lo cuenta
	como fallo, no como sesión anotada.

	2026-11-27: también se levanta si el transporte marcó truncado **aunque el
	array haya cerrado** — un corte que cierra por casualidad perdía ideas en
	silencio (solo quedaba un warning).

	2026-12-02 (medido en la noche 2 de T-03): **primero se parsea, después se
	juzga la forma**. `_unclosed_json_object` cuenta llaves sin mirar las cadenas
	y por eso leía como corte un array COMPLETO de 9 ideas cuando una nota citaba
	un `{` suelto (código, JSON de ejemplo); el troceo de rescate tiraba esas 9
	ideas y la parte sellaba herida. Sobre una respuesta que ya parsea, los
	contadores de llaves no mandan: manda `last_truncated()` (lo que vio el
	transporte). Si nada parsea, el mismo contador distingue corte de basura.
	"""
	ideas = runtime._extract_json_array(raw)
	if ideas is None:
		# K2 a veces devuelve UNA idea como objeto suelto (`{"text": ...}`) en vez
		# de `[{...}]`. Es una fila válida sin envolver: se acepta, no se pierde.
		ideas = _object_as_ideas(raw)
	if ideas is None:
		# 2026-12-03: y a veces devuelve VARIAS así, separadas por comas y sin
		# corchetes (`{...},{...},…`). Medido en el probe de `e87060c6` (trozo 1/2,
		# 14.349 chars): el parser rechazaba la lista entera («Extra data, char
		# 342»), `_unclosed_json_object` la leía como corte y la escalera partía el
		# material en dos. Las ideas no se perdían, pero se pagaba una llamada
		# lenta de más y el troceo partía notas. La secuencia entera es válida.
		ideas = _objects_sequence(raw)
	if ideas is not None:
		if runtime.last_truncated():
			raise runtime.TruncatedResponseError(
				f"respuesta truncada en {prompt_id}: el modelo se cortó (finish_reason=length)"
				f" — se aborta el pase sin podar notas."
				f" Revisar presupuesto de la task annotate para fragmentos grandes (max_tokens dinámico y thinking).",
				raw=str(raw),
			)
		return ideas
	if runtime.unclosed_json_array(raw) or runtime.last_truncated() or _unclosed_json_object(raw):
		raise runtime.TruncatedResponseError(
			f"respuesta truncada en {prompt_id}: el modelo se cortó (finish_reason=length)"
			f" — se aborta el pase sin podar notas."
			f" Revisar presupuesto de la task annotate para fragmentos grandes (max_tokens dinámico y thinking).",
			raw=str(raw),
		)
	# 1-dic: `None` (sin array) NO es una lista vacía. Antes se devolvía `[]` y
	# una respuesta ilegible o una negativa se sellaba como "0 notas", idéntica a
	# "no había nada relevante". Un `[]` explícito sí es vacío legítimo.
	# 2-dic: con la forma presente pero ilegible, el error dice DÓNDE falla el
	# JSON (antes solo los 200 primeros chars, y el defecto se perdía).
	snippet = " ".join(str(raw).split())[:400]
	raise runtime.MalformedResponseError(
		f"respuesta sin array de ideas en {prompt_id}: no se puede distinguir "
		f"'nada relevante' de un fallo de parseo — se aborta sin tocar notas. "
		f"Defecto: {_json_defect(raw)}. Respuesta: {snippet!r}",
		raw=str(raw),
	)


def _json_defect(raw: str) -> str:
	"""Dónde falla el JSON (mensaje y posición), para que la herida lo diga."""
	text = runtime._strip_code_fence(str(raw)).strip()
	start = min((i for i in (text.find("["), text.find("{")) if i >= 0), default=-1)
	if start < 0:
		return "sin JSON (ni '[' ni '{')"
	try:
		json.loads(text[start:])
	except json.JSONDecodeError as exc:
		return f"{exc.msg} (línea {exc.lineno}, columna {exc.colno}, char {exc.pos})"
	except Exception:
		return "JSON ilegible"
	return "JSON válido con texto después del cierre"


def _object_as_ideas(raw: str) -> Optional[List[Dict[str, Any]]]:
	"""Una idea devuelta como objeto JSON suelto (sin `[]`)."""
	text = runtime._strip_code_fence(str(raw)).strip()
	start, end = text.find("{"), text.rfind("}")
	if start < 0 or end <= start:
		return None
	try:
		obj = json.loads(text[start : end + 1])
	except Exception:
		return None
	if isinstance(obj, dict) and str(obj.get("text") or "").strip():
		return [obj]
	return None


def _objects_sequence(raw: str) -> Optional[List[Dict[str, Any]]]:
	"""VARIAS ideas como objetos sueltos separados por comas, sin `[]` alrededor.

	2026-12-03 (probe `e87060c6`): K2 devolvió `{"text": …},{"text": …},…` —
	cada fila válida, la secuencia sin corchetes. `_extract_json_array` no ve
	array y `_object_as_ideas` no ve un único objeto: la respuesta se declaraba
	herida y la escalera troceaba el material. Aquí se recorre la secuencia con
	`raw_decode`, que sí sabe dónde acaba cada objeto.

	Solo se acepta si **todo** el texto es secuencia (objetos separados por comas
	y espacios): una nota con prosa alrededor no es una lista, y aceptarla sería
	leer basura como ideas. Se exige el campo `text` no vacío en cada objeto,
	igual que `_object_as_ideas`.
	"""
	text = runtime._strip_code_fence(str(raw)).strip()
	start = text.find("{")
	if start < 0:
		return None
	decoder = json.JSONDecoder()
	ideas: List[Dict[str, Any]] = []
	pos = start
	while pos < len(text):
		while pos < len(text) and text[pos] in " \t\r\n,":
			pos += 1
		if pos >= len(text):
			break
		if text[pos] != "{":
			return None  # prosa entre objetos: no es una secuencia
		try:
			obj, pos = decoder.raw_decode(text, pos)
		except ValueError:
			return None
		if not isinstance(obj, dict) or not str(obj.get("text") or "").strip():
			return None
		ideas.append(obj)
	return ideas if len(ideas) > 1 else None


def _unclosed_json_object(raw: str) -> bool:
	"""¿El modelo abrió un objeto y no lo cerró? (corte, no lista vacía).

	Cuenta llaves sobre el texto CRUDO, sin distinguir cadenas: un `{` citado
	dentro de una nota lo engaña. Por eso **solo vale cuando nada parseó**
	(`_ideas_or_raise`); sobre una respuesta válida manda `last_truncated()`.
	"""
	text = runtime._strip_code_fence(str(raw))
	start = text.find("{")
	if start < 0:
		return False
	depth = 0
	for ch in text[start:]:
		if ch == "{":
			depth += 1
		elif ch == "}":
			depth -= 1
	return depth > 0


def extract_resilient(transport: runtime.Transport, content: str, *, min_chars: int = _MIN_TRUNCATED_CHARS) -> List[Dict[str, Any]]:
	"""Extrae ideas de un trozo; si el modelo se corta **o responde roto**, lo reduce por la mitad.

	2026-11-28: medido sobre la sesión que truncó (f7df55b2), el corte es VOLUMEN:
	un trozo de 8.000 chars produce ~52 notas (≈3.500 tokens de salida), más de
	lo que cabe en 3.072 — y el reintento a 0,3 tampoco cierra porque no hay
	bucle, hay material. Subir más el presupuesto roza el watchdog de 180 s
	(~31 t/s), así que se reduce el material: dos mitades semánticas
	(`balanced_chunks`) que sí caben. La recursión para en `min_chars`; por
	debajo, el corte se propaga y el pase aborta sin tocar disco (igual que
	antes: nunca se poda con material truncado).

	2026-12-02: la forma inválida (`MalformedResponseError`) entra por la misma
	puerta. Antes solo se mediaba para el corte, así que un objeto con una
	comilla sin escapar mataba la hoja entera sin reintento — la herida de
	`dccd5137`. Media respuesta = menos superficie para que vuelva a salir mal; si
	aun así falla, se propaga igual (nunca se acepta basura como resultado).
	"""
	try:
		return _extract(transport, content)
	except (runtime.TruncatedResponseError, runtime.MalformedResponseError) as exc:
		if len(content) <= min_chars:
			raise
		parts = balanced_chunks(content, (len(content) + 1) // 2)
		if len(parts) < 2 or any(len(part) >= len(content) for part in parts):
			raise
		logger.warning(
			"annotate: %s con %d chars; se reintenta en %d trozos (%s chars)",
			"respuesta truncada" if isinstance(exc, runtime.TruncatedResponseError) else "respuesta con forma inválida",
			len(content),
			len(parts),
			"+".join(str(len(part)) for part in parts),
		)
		ideas: List[Dict[str, Any]] = []
		for part in parts:
			ideas.extend(extract_resilient(transport, part, min_chars=min_chars))
		return ideas


def _extract(transport: runtime.Transport, content: str) -> List[Dict[str, Any]]:
	ideas: List[Dict[str, Any]] = []
	# 2026-10-30: la variante la dicta el modelo juez (perfil → annotate_prompt_set).
	# v3 = mismo contrato de voz que v2, pero pide el ACTO y no la escena.
	work_scope, social_scope = runtime.annotate_scopes()
	# F4-fusión (NB-001 P7): con el flag ON, UNA llamada combinada (work+social) con
	# `scope` por idea. OFF → dos llamadas (work + social), comportamiento exacto.
	combined = runtime.annotate_combined_prompt_id()
	if combined is not None:
		static = {"identity": prompts.IDENTITY_BIO, "work_scope": work_scope, "social_scope": social_scope}
		prompt = prompts.render(combined, static=static, fragment=content)
		raw = transport(prompts.system(combined) or "", prompt, runtime.annotate_max_tokens(chars=len(content)))
		for idea in _ideas_or_raise(raw, combined):
			materialized = _idea_from_row(idea)
			if materialized is None:
				continue
			scope = _normalize_scope(idea.get("scope"))
			if scope:
				materialized["scope"] = scope
			ideas.append(materialized)
		return ideas
	prompt_ids = runtime.annotate_extract_prompt_ids()
	static = {"identity": prompts.IDENTITY_BIO, "work_scope": work_scope, "social_scope": social_scope}
	for prompt_id in prompt_ids:
		prompt = prompts.render(prompt_id, static=static, fragment=content)
		raw = transport(prompts.system(prompt_id) or "", prompt, runtime.annotate_max_tokens(chars=len(content)))
		for idea in _ideas_or_raise(raw, prompt_id):
			materialized = _idea_from_row(idea)
			if materialized is None:
				continue
			ideas.append(materialized)
	return ideas


def _normalize_scope(raw: Any) -> Optional[str]:
	"""Normaliza el `scope` declarado por el modelo combinado a "work" | "social" | None.

	El prompt combinado pide "scope" ("work" | "social"); cualquier otro valor (o
	ausente) se trata como None — el routing final no depende de él (sigue siendo
	`_route` sobre los scores duales).
	"""
	value = str(raw or "").strip().lower()
	return value if value in ("work", "social") else None


def _idea_from_row(idea: Any) -> Optional[Dict[str, Any]]:
	"""Materializa una idea desde una fila del array JSON devuelto por el modelo."""
	if not isinstance(idea, dict):
		return None
	text = str(idea.get("text") or "").strip()
	if not text:
		return None
	return {
		"title": str(idea.get("title") or "").strip()[:80],
		"text": text,
		"significance": idea.get("significance"),
		"emotion": str(idea.get("emotion") or "gray"),
		"intensity": idea.get("intensity"),
		"theme": str(idea.get("theme") or ""),
		"relics": [str(r) for r in _as_list(idea.get("relics"))][:4],
	}


def _needs_voice_rewrite(text: str) -> bool:
	"""¿La nota necesita re-escritura de voz? Solo si tiene la bandera `voice`.

	2026-09-25: antes el criterio era "no está en 1ª persona", y el prompt exigía
	empezar por "Joan me…" y prohibía "Joan implementó". Resultado medido: el 50,2%
	de las notas abría con la muletilla y había inversiones de sujeto ("Joan me
	comprometió dos cambios" por commits de Aleth). Una nota que narra una acción de
	Joan con Joan como sujeto ya es correcta; se reescriben solo las impersonales o
	en 3ª persona de Aleth (`quality_flags` → `voice`).
	"""
	if not runtime.voice_v2_enabled():
		return not is_first_person(text)  # voz v1
	# v2.1 (piloto 2026-09-26): el detector `voice` solo conoce patrones en español;
	# las notas que el modelo escribió en inglés y en 3ª persona ("Aleth updated…")
	# pasaban sin reescribir. También se reescriben si están en inglés o si abren
	# con "Aleth <verbo>" (el narrador hablando de sí mismo en 3ª persona).
	return "voice" in quality_flags(text) or looks_english(text) or bool(_ALETH_OPENER.match(text))


def rewrite_voice_notes(transport: runtime.Transport, annotations: List[Dict[str, Any]], batch_size: int = 10) -> int:
	"""Re-escribe la voz de las notas con bandera `voice` (MEM-006 Q8, lever b).

	Reintenta con lotes decrecientes hasta individual (el modelo responde a veces
	solo una parte). Actualiza `text` y recalcula `flags` in-place. Devuelve cuántas
	se reescribieron.
	"""
	rewritten = 0
	for size in (batch_size, 4, 1):
		pending = [a for a in annotations if _needs_voice_rewrite(str(a.get("text") or ""))]
		if not pending:
			break
		for start in range(0, len(pending), size):
			chunk = pending[start : start + size]
			listing = "\n\n".join(f"[{i}] {a['text'][:600]}" for i, a in enumerate(chunk))
			prompt_id = "voice_rewrite_user_v2" if runtime.voice_v2_enabled() else "voice_rewrite_user"
			user = prompts.render(prompt_id, static={"identity": prompts.IDENTITY_BIO}, notes=listing)
			raw = transport(prompts.system(prompt_id) or "", user, 2048)
			for row in runtime._extract_json_array(raw) or []:
				if not isinstance(row, dict):
					continue
				raw_idx = row.get("i")
				if raw_idx is None:
					continue
				try:
					idx = int(raw_idx)
				except (TypeError, ValueError):
					continue
				new_text = str(row.get("text") or "").strip()
				if 0 <= idx < len(chunk) and new_text:
					chunk[idx]["text"] = new_text
					chunk[idx]["flags"] = quality_flags(new_text)
					rewritten += 1
	return rewritten


def dedup_post_rewrite(
	annotations: List[Dict[str, Any]],
	threshold: float = 0.90,
	embed_fn: Optional[Any] = None,
) -> List[Dict[str, Any]]:
	"""Dedup DESPUÉS de la re-escritura de voz (feedback de recall 2026-09-25).

	La dedup P1-A corre sobre las ideas crudas; la re-escritura puede hacer que dos
	ideas distintas acaben con el mismo texto (7 duplicados exactos en el corpus) o
	con paráfrasis casi idénticas. Dos pasadas: (1) P1-A otra vez (hash normalizado
	+ solape de tokens); (2) casi-duplicados por embedding dentro de la sesión:
	coseno ≥ `threshold` entre cuerpos sin muletilla → se queda la mejor variante
	(mismo orden de `_rank`). Umbral 0,90 medido: en el corpus, los pares de la
	misma sesión en 0,90-0,93 son el mismo hecho dicho dos veces.

	`embed_fn(textos) -> vectores` inyectable (tests); por defecto, el embedder vigente.
	"""
	kept = dedup_annotations(annotations)
	if threshold <= 0 or len(kept) < 2:
		return kept
	from red_pill.memento.embed_text import strip_lead

	texts = [strip_lead(str(a.get("text") or "")) or str(a.get("text") or "") for a in kept]
	if embed_fn is None:
		from red_pill.core.embeddings import EmbeddingEngine

		engine = EmbeddingEngine()
		engine.get_vector("warmup")
		encoder: Any = engine.encoder
		vectors = list(encoder.embed(texts, batch_size=64))
	else:
		vectors = list(embed_fn(texts))
	import numpy as np

	units = []
	for v in vectors:
		arr = np.asarray(v, dtype=float)
		n = float(np.linalg.norm(arr))
		units.append(arr / n if n else arr)
	out: List[Dict[str, Any]] = []
	out_units: List[Any] = []
	for a, u in zip(kept, units):  # `kept` ya viene ordenado por `_rank` (mejor primero)
		if any(float(u @ w) >= threshold for w in out_units):
			continue
		out.append(a)
		out_units.append(u)
	return out


def _score_dual(transport: runtime.Transport, annotations: List[Dict[str, Any]]) -> None:
	"""Puntúa cada anotación en los ejes work/social con reintento por lotes decrecientes.

	El lote grande puede truncarse por contexto (500 → recorte del transporte) y el
	modelo responde solo una parte: los no puntuados se reintentan en lotes menores
	hasta individual. Los que aun así queden sin puntuar se marcan `unscored`.
	"""
	for batch_size in (_SCORE_BATCH, 5, 1):
		pending = [a for a in annotations if "work_score" not in a]
		if not pending:
			return
		for start in range(0, len(pending), batch_size):
			chunk = pending[start : start + batch_size]
			listing = "\n\n".join(f"[{i}] {a['text'][:400]}" for i, a in enumerate(chunk))
			if runtime.voice_v2_enabled():
				work_scope, social_scope = runtime.annotate_scopes()
				prompt_id = "dual_score_user_v2"
				user = prompts.render(prompt_id, static={"work_scope": work_scope, "social_scope": social_scope}, memories=listing)
			else:
				prompt_id = "dual_score_user"
				user = prompts.render(prompt_id, memories=listing)
			raw = transport(prompts.system(prompt_id) or "", user, 2048)
			for row in runtime._extract_json_array(raw) or []:
				if not isinstance(row, dict):
					continue
				raw_idx = row.get("i")
				if raw_idx is None:
					continue
				try:
					idx = int(raw_idx)
					work = max(0.0, min(1.0, float(row.get("work_score", 0.0) or 0.0)))
					social = max(0.0, min(1.0, float(row.get("social_score", 0.0) or 0.0)))
				except (TypeError, ValueError):
					continue
				if 0 <= idx < len(chunk):
					chunk[idx]["work_score"] = work
					chunk[idx]["social_score"] = social


def _distill_ref(root: Path, dir_rel: str, nnn: str) -> str:
	files = sorted((root / dir_rel / "distill").glob(f"{nnn}-*.md"))
	return str(files[0].relative_to(root)) if files else ""


def _with_annotate_task(transport: runtime.Transport) -> runtime.Transport:
	"""Envuelve el transporte fijando `RP_LLM_TASK=annotate` durante cada llamada.

	Annotate tiene su PROPIO contrato task (el carril refine/distill era un apaño
	de AD-030). Se fija por llamada: el nocturno (stage task=distill)
	y el rebuild (task=annotate) usan el mismo contrato sin cambiar sus recipes.
	"""

	def call(system: str, user: str, max_tokens: int) -> str:
		previous = os.environ.get("RP_LLM_TASK")
		os.environ["RP_LLM_TASK"] = "annotate"
		try:
			return transport(system, user, max_tokens)
		finally:
			if previous is None:
				os.environ.pop("RP_LLM_TASK", None)
			else:
				os.environ["RP_LLM_TASK"] = previous

	return call
