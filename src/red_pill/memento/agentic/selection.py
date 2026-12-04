"""Selección con DOS presupuestos del pase agéntico nocturno (2026-11-03).

El coste del ciclo tiene dos sumandos y el tope solo medía uno: una sesión de 10
mensajes y otra de 1.500 contaban igual, aunque la segunda cuesta 45 min de LLM.
Ahora hay dos presupuestos y gana el que se cruce primero:

- `limit` (sesiones) acota el coste fijo (distill + annotate por sesión).
- `msg_limit` (mensajes) acota el coste variable (~2 s/msg medidos).

La primera sesión entra siempre: un ítem mayor que el presupuesto no puede
quedarse fuera para siempre (hambruna). `limit == 0` apaga AMBOS presupuestos
(rescates manuales): el comentario de config dice "0 = sin tope" y debe ser
verdad; apagar solo el de sesiones dejaba el de mensajes actuando en silencio.

NB-001 F5 (2026-11-10): el presupuesto por mensajes es un proxy, no el coste.
Con `MEMENTO_NIGHT_COST_MODEL_ENABLED` la selección presupuesta en la DIVISA de
cada fase, porque el coste real no es el mismo para las dos:

- `distill` es O(chars) → presupuesto en **chars** de work-unit.
- `annotate` es O(unidades)×2 + O(notas) → presupuesto en **unidades** y **notas
	esperadas** (predicción, no las notas reales — se expone para compararla con la
	duración real).

Ambas conservan el tope de sesiones y el anti-hambruna. Con el flag OFF (default)
la selección es byte-idéntica a la de siempre (msg_limit).

UNA sola implementación: la usan el `discover` del DAG
(`scripts/list_memento_agentic_pending.py`) y el pase clásico sin `--target`
(`scripts/memento_agentic.py`). Duplicarla fue cómo el tope por mensajes habría
quedado inerte en la mitad de las puertas de entrada.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

# Modelo de ETA medido 2026-11-28 (AD-153). Se exponen como constantes para que
# el predictor y los scripts no dupliquen números. Los ritmos son de PARED con la
# concurrencia real: annotate va secuencial (K2 np=1) y títulos con 4 batches en
# vuelo (MEMENTO_TITLES_CONCURRENCY=4), así que no hay bonus de slots que sumar.
DISTILL_S_PER_KCHAR = 2.38       # 15 sesiones / 3,1M chars / 7.358 s (27B np=1)
ANNOTATE_S_PER_KCHAR = 11.3      # f7df55b2: 379.309 chars / 4.292 s (K2 np=1, serial)
TITLES_S_PER_NOTE = 0.28         # 504 notas / 140 s con 4 batches en vuelo
CHARS_PER_POLAROID = 6157        # los fragmentos se cortan a cabecera de turno
NOTES_PER_KCHAR = 1.33           # 504 notas / 379,3k chars (annotate desde RAW)


def message_count(registry: Any, source: str, session_id: str) -> int:
	"""Tamaño de la sesión en mensajes (0 si no se puede leer)."""
	if registry is None:
		return 0
	try:
		entry = (registry.state.get("registry", {}).get(source, {}) or {}).get(session_id) or {}
		return int(entry.get("message_count") or 0)
	except Exception:
		return 0


def _entry(registry: Any, source: str, session_id: str) -> Dict[str, Any]:
	if registry is None:
		return {}
	try:
		return (registry.state.get("registry", {}).get(source, {}) or {}).get(session_id) or {}
	except Exception:
		return {}


def _work_units(root: Any, dir_rel: str) -> List[Any]:
	"""Los work units de una sesión (lista vacía si no se pueden leer)."""
	try:
		from .fragments import work_units

		return work_units(root / dir_rel)
	except Exception:
		return []


def work_unit_chars(root: Any, dir_rel: str) -> int:
	"""Suma de chars de los work units de una sesión (0 si no se puede leer)."""
	try:
		return sum(len(unit.content) for unit in _work_units(root, dir_rel))
	except Exception:
		return 0


def work_unit_count(root: Any, dir_rel: str) -> int:
	"""Número de work units (splits) de una sesión (0 si no se puede leer)."""
	try:
		return len(_work_units(root, dir_rel))
	except Exception:
		return 0


def predict_session_cost(
	root: Any,
	dir_rel: str,
	phase: Optional[str],
	*,
	notes_per_unit: Optional[int] = None,
) -> Dict[str, int]:
	"""Predicción de coste de una sesión en la divisa de su fase (NB-001 F5).

	- `distill`  → ``{"chars": N}`` (suma de chars de los work units).
	- `annotate` → ``{"units": N, "notes": M}`` (splits y notas esperadas).
	- `None`/otra fase → ``{}`` (sin predicción).

	Se expone para poder compararla con la duración real (P8.4): no decide qué
	ideas entran (el gate no se toca, D-NB-06), solo estima el coste de procesar
	la sesión en la fase dada.
	"""
	if root is None or not dir_rel:
		return {}
	if phase == "distill":
		return {"chars": work_unit_chars(root, dir_rel)}
	if phase == "annotate":
		units = work_unit_count(root, dir_rel)
		per_unit = notes_per_unit if notes_per_unit is not None else _annotate_notes_per_unit()
		return {"units": units, "notes": units * per_unit}
	return {}


def predict_session_seconds(chars: int, *, notes: Optional[int] = None) -> Dict[str, float]:
	"""ETA de una sesión completa (distill + annotate + títulos) desde sus chars.

	Modelo medido 2026-11-28 (AD-153), con el pipeline vigente:
	- distill: **2,38 s/1k chars** (15 sesiones, 3,1M chars, 503 polaroids).
	- annotate: **11,3 s/1k chars** (sesión f7df55b2, 379k chars → 504 notas).
	- títulos: **0,28 s/nota** (504 notas en 140 s con 4 batches en vuelo).
	- polaroids ≈ chars / 6.157 (el fragmento se corta a cabecera de turno).

	Las notas son la variable (±25 %): si el llamante las conoce (predicción F5),
	se usan; si no, 1,33 notas/1k chars (medido). Validación: 379.309 chars y 504
	notas → 89,1 min predichos vs 91,2 reales (error 2,3 %).
	"""
	import math

	chars = max(0, int(chars))
	polaroids = int(math.ceil(chars / CHARS_PER_POLAROID)) if chars else 0
	notas = int(notes) if notes is not None else int(round(chars * NOTES_PER_KCHAR / 1000))
	distill_s = chars / 1000 * DISTILL_S_PER_KCHAR
	annotate_s = chars / 1000 * ANNOTATE_S_PER_KCHAR
	titles_s = notas * TITLES_S_PER_NOTE
	return {
		"seconds": distill_s + annotate_s + titles_s,
		"distill_s": round(distill_s, 1),
		"annotate_s": round(annotate_s, 1),
		"titles_s": round(titles_s, 1),
		"chars": chars,
		"polaroids": polaroids,
		"notes": notas,
	}


def _cost_model_enabled() -> bool:
	"""Flag F5 (RULE 4): default OFF → presupuesto por mensajes, sin cambios."""
	try:
		import red_pill.config as cfg

		return bool(getattr(cfg, "MEMENTO_NIGHT_COST_MODEL_ENABLED", False))
	except Exception:
		return False


def _deferred_first_enabled() -> bool:
	"""Flag F3.2 (RULE 4): default OFF → orden byte-idéntico al de siempre."""
	try:
		import red_pill.config as cfg

		return bool(getattr(cfg, "NIGHTLY_DEFERRED_FIRST_ENABLED", False))
	except Exception:
		return False


def _order_cost(
	source: str,
	session_id: str,
	*,
	cost_model: bool,
	phase: Optional[str],
	registry: Optional[Any],
	root: Optional[Any],
) -> Tuple[int, int, int]:
	"""Coste de una sesión en la divisa de su fase, para ORDENAR (D-NB-16).

	Es el mismo coste que usa el presupuesto —no una métrica nueva— para que
	«barato» signifique lo que de verdad ocupa sitio en la noche. Sin modelo de
	coste la divisa es la de siempre: mensajes.
	"""
	if cost_model and phase in ("distill", "annotate"):
		dir_rel = _entry(registry, source, session_id).get("dir") or ""
		cost = predict_session_cost(root, dir_rel, phase)
		if phase == "distill":
			return (int(cost.get("chars", 0)), 0, 0)
		return (int(cost.get("units", 0)), int(cost.get("notes", 0)), 0)
	return (0, 0, message_count(registry, source, session_id))


def _order_deferred_first(
	pending: Sequence[Tuple[str, str, str]],
	*,
	cost_model: bool,
	phase: Optional[str],
	registry: Optional[Any],
	root: Optional[Any],
) -> List[Tuple[str, str, str]]:
	"""D-NB-16: más noches diferidas primero; a igualdad, el MÁS BARATO.

	El desempate por coste no es un adorno: `select_targets` corta con `break` en
	el primer desbordamiento, así que el orden decide quién queda fuera. Sin él,
	«lo diferido primero» sería «el monstruo otra vez» y las pequeñas —las que
	llevan más noches fuera— no saldrían nunca.

	`stale-first` se conserva como último criterio: `sorted` es estable, así que
	los empates exactos mantienen el orden previo.
	"""
	from red_pill.core import nightly_deferred

	ledger = nightly_deferred.load()
	if not ledger:
		return list(pending)

	def _key(item: Tuple[str, str, str]) -> Tuple[int, ...]:
		source, session_id, _reason = item
		unit = nightly_deferred.unit_key(source, session_id)
		cost = _order_cost(source, session_id, cost_model=cost_model, phase=phase, registry=registry, root=root)
		return (-nightly_deferred.nights(ledger, unit), *cost)

	return sorted(pending, key=_key)


def _distill_char_limit() -> int:
	try:
		import red_pill.config as cfg

		return int(getattr(cfg, "MEMENTO_NIGHT_DISTILL_CHAR_LIMIT", 0))
	except Exception:
		return 0


def _annotate_unit_limit() -> int:
	try:
		import red_pill.config as cfg

		return int(getattr(cfg, "MEMENTO_NIGHT_ANNOTATE_UNIT_LIMIT", 0))
	except Exception:
		return 0


def _annotate_note_limit() -> int:
	try:
		import red_pill.config as cfg

		return int(getattr(cfg, "MEMENTO_NIGHT_ANNOTATE_NOTE_LIMIT", 0))
	except Exception:
		return 0


def _annotate_notes_per_unit() -> int:
	try:
		import red_pill.config as cfg

		return int(getattr(cfg, "MEMENTO_NIGHT_ANNOTATE_NOTES_PER_UNIT", 8))
	except Exception:
		return 8


def select_targets(
	pending: Sequence[Tuple[str, str, str]],
	limit: int,
	msg_limit: int = 0,
	registry: Optional[Any] = None,
	*,
	phase: Optional[str] = None,
	root: Optional[Any] = None,
) -> List[Tuple[str, str, str]]:
	"""Selección stale-first con topes de coste.

	`pending` es `[(source, session_id, reason)]` (la salida de `pending_agentic`).
	Devuelve el mismo trío, en el mismo orden, para que cada llamante elija su forma.

	Con `MEMENTO_NIGHT_COST_MODEL_ENABLED` OFF (default) el presupuesto variable es
	`msg_limit` (mensajes), igual que siempre. Con ON y una `phase` conocida, el
	presupuesto variable pasa a la divisa de la fase (chars para `distill`; unidades
	+ notas esperadas para `annotate`). En ambos casos se conserva el tope de
	sesiones y el anti-hambruna (la primera entra siempre).
	"""
	if limit <= 0:
		# `0` = sin tope: apaga AMBOS presupuestos (rescates manuales).
		return list(pending)
	ordered = sorted(pending, key=lambda t: t[2] != "stale")
	cost_model = _cost_model_enabled() and phase in ("distill", "annotate")
	if _deferred_first_enabled():
		# D-NB-16: lo que el techo dejó fuera vuelve PRIMERO (noches desc, coste asc).
		ordered = _order_deferred_first(ordered, cost_model=cost_model, phase=phase, registry=registry, root=root)
	chosen: List[Tuple[str, str, str]] = []
	total_msgs = 0
	total_chars = 0
	total_units = 0
	total_notes = 0
	for source, session_id, reason in ordered:
		if limit > 0 and len(chosen) >= limit:
			break
		if cost_model:
			dir_rel = _entry(registry, source, session_id).get("dir") or ""
			cost = predict_session_cost(root, dir_rel, phase)
			if phase == "distill":
				budget = _distill_char_limit()
				chars = cost.get("chars", 0)
				if budget > 0 and chosen and total_chars + chars > budget:
					break
				total_chars += chars
			else:  # annotate
				unit_budget = _annotate_unit_limit()
				note_budget = _annotate_note_limit()
				units = cost.get("units", 0)
				notes = cost.get("notes", 0)
				if unit_budget > 0 and chosen and total_units + units > unit_budget:
					break
				if note_budget > 0 and chosen and total_notes + notes > note_budget:
					break
				total_units += units
				total_notes += notes
		else:
			msgs = message_count(registry, source, session_id) if msg_limit > 0 else 0
			if msg_limit > 0 and chosen and total_msgs + msgs > msg_limit:
				break
			total_msgs += msgs
		chosen.append((source, session_id, reason))
	return chosen
