"""Etapa annotate (MEM-006): anotaciones desde el RAW, una sola compresión.

A diferencia del refine legacy (que leía summaries de distill y producía
re-resúmenes), annotate lee el fragmento crudo (`memento/NNN-*.md`) y materializa
cada idea como texto propio. Incluye:
- P0: Bio de identidad (`prompts.IDENTITY_BIO`) — voz/género anclados.
- P1-A: dedup de anotaciones (hash normalizado + solape de tokens).
- Gate de calidad (detectores de MEM-006 P2): género/identidad → no asciende.
- Routing dual (work/social) con zona muerta: margen < δ → `unstable` (no asciende; queda en el árbol para re-scoring futuro).

Se activa con `MEMENTO_ANNOTATE_FROM_RAW` (RULE 4, default OFF); con OFF el pase
sigue usando `refine_session` legacy.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import prompts, runtime
from .annotation_phases import (  # noqa: F401  (re-exported: tests/agents use annotate.<phase>)
	_distill_ref,
	_extract,
	_needs_voice_rewrite,
	_score_dual,
	_with_annotate_task,
	dedup_post_rewrite,
	extract_resilient,
	rewrite_voice_notes,
)
from .annotation_quality import (
	compute_note_metrics,
	dedup_annotations,
	is_first_person,  # noqa: F401  (re-exported via red_pill.memento.agentic)
	looks_english,  # noqa: F401  (re-exported for tests)
	quality_flags,
)
from .annotation_state import (
	_PARTIAL,
	PHASES,
	_annotations_from_notes,
	_can_reuse_unit,
	_contract,
	_empty_partial,
	_inherit_contract,
	_load_partial,
	_load_reuse_manifest,
	_resolve_from,
	_reuse_unit_annotations,
	_save_partial,
	_scrub_idea,
)
from .fragments import _frontmatter_block, balanced_chunks, fragment_view, slugify_title, work_units

logger = logging.getLogger(__name__)


# ── MEM-010 F1: métricas por sesión para el gating (RFC §3.2) ────────────────
# Se computan SIEMPRE sobre las notas FINALES (post rewrite/dedup) y con el
# umbral de dedup efectivo guardado junto a la métrica, para que vivo y
# backfill comparen like-for-like (enmienda r3 del panel).


def session_input_hash(root: Path, dir_rel: str, units: List[Any]) -> Tuple[Optional[str], str]:
	"""Hash normativo de la ENTRADA de la sesión (MEM-010 §3.3) + su fuente.

	Camino normativo: `compute_hash(extract_body(memento/index.md))` — el MISMO
	cómputo que el `memento_hash` del render (§4.5.1). Fallback defensivo para
	árboles sin index (no ocurre en el árbol real): digest estable de las
	unidades leídas, con fuente distinguible para el gate.
	"""
	import hashlib

	from red_pill.memento.render import compute_hash, extract_body

	index = root / dir_rel / "memento" / "index.md"
	if index.exists():
		return compute_hash(extract_body(index.read_text(encoding="utf-8"))), "index"
	if not units:
		return None, "none"
	payload = "\x1e".join(f"{u.key}:{compute_hash(u.content)}" for u in units)
	return hashlib.sha256(payload.encode("utf-8")).hexdigest(), "units"


def _route(work: float, social: float, th_work: float, th_social: float, dead_zone: float) -> Optional[str]:
	"""Ruta por ejes con zona muerta: margen < δ → None (unstable, no asciende)."""
	over_w = work >= th_work
	over_s = social >= th_social
	if over_w and over_s:
		d_work = work - th_work
		d_social = social - th_social
		if abs(d_work - d_social) < dead_zone:
			return None
		route = "work" if d_work > d_social else "social"
		return route if max(d_work, d_social) >= dead_zone else None
	if over_w:
		return "work" if (work - th_work) >= dead_zone else None
	if over_s:
		return "social" if (social - th_social) >= dead_zone else None
	return None


def _track_degraded(transport: runtime.Transport) -> Tuple[runtime.Transport, List[bool]]:
	"""Envuelve el transporte para detectar el marcador DEGRADED (NB-001 F2b, D-NB-03).

	annotate extrae las ideas de UNA unidad con varias llamadas (work + social); si
	cualquiera truncó el prompt (fallback 500), la unidad se sella `degraded` y
	nunca se reusa entre noches. Flag OFF → no se envuelve (comportamiento exacto).
	"""
	degraded = [False]

	def tracked(system: str, user: str, max_tokens: int) -> str:
		raw = transport(system, user, max_tokens)
		if runtime.is_degraded(raw):
			degraded[0] = True
		return raw

	return tracked, degraded


# ── Evidencia de herida (2026-12-02 23:00) ──────────────────────────────────
# Cuántas respuestas crudas fallidas se conservan por sesión y cuántos chars de
# cada una. La herida guardaba solo 300 chars del error: suficiente para saber
# que algo se rompió, insuficiente para decidir si el fallo es del modelo o del
# parser (fue lo que bloqueó la propuesta de tolerancia en el despertar 15:22).
_FAILED_RAW_KEEP = 12
_FAILED_RAW_MAX_CHARS = 200_000


def _persist_failed_raw(annotate_dir: Path, nnn: str, key: str, exc: Exception) -> str:
	"""Guarda la respuesta ÍNTEGRA que hirió el split; devuelve su ruta relativa.

	Se poda a las `_FAILED_RAW_KEEP` más recientes: evidencia suficiente para
	diagnosticar, sin crecimiento sin techo en el árbol de memento.
	"""
	raw = getattr(exc, "raw", None)
	if not raw:
		return ""
	carpeta = annotate_dir / "failed_raw"
	carpeta.mkdir(parents=True, exist_ok=True)
	marca = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
	nombre = f"{nnn or 'unit'}_{key.replace('/', '-')}_{marca}.txt"
	(carpeta / nombre).write_text(str(raw)[:_FAILED_RAW_MAX_CHARS], encoding="utf-8")
	for viejo in sorted(carpeta.glob("*.txt"))[:-_FAILED_RAW_KEEP]:
		try:
			viejo.unlink()
		except OSError:
			pass
	return f"failed_raw/{nombre}"


def annotate_session(
	root: Path,
	dir_rel: str,
	session_id: str,
	source: str,
	transport: runtime.Transport,
	voice_rewrite: Optional[bool] = None,
	from_phase: Optional[str] = None,
	reason: Optional[str] = None,
	unit_keys: Optional[List[str]] = None,
	part_id: Optional[str] = None,
) -> float:
	"""Anota una sesión desde el RAW → `annotate/NNN-<slug>.md`. Devuelve la max significance.

	Los ficheros de anotación llevan el sello de ascensión preservado por fichero
	(stem) para que re-anotar sea idempotente. `voice_rewrite` (None → cfg) re-escribe
	en 1ª persona las notas que no lo están antes de puntuar.

	MEM-009 F1 — reanudable: nada se borra al empezar; `annotate/_partial.json`
	checkpointa cada split extraído (keyed por rango de mensajes, revalidado por
	`content_hash`) y cada fase (extract/rewrite/score). Un kill pierde como mucho
	un split. Al completar se materializan notas + `_meta.json`, se borran las notas
	huérfanas y el parcial. `from_phase` (extract|rewrite|score) re-ejecuta desde esa
	fase reutilizando el estado persistido de las anteriores (parcial o notas).
	"""
	import red_pill.config as cfg
	from red_pill.core.progress import report_stage_progress
	from red_pill.memento.render import compute_hash

	# 2026-09-24: contrato propio de annotate (ver `_with_annotate_task`).
	transport = _with_annotate_task(transport)

	th_work = float(getattr(cfg, "MEMENTO_GATE_MIN_SIGNIFICANCE_WORK", 0.6))
	th_social = float(getattr(cfg, "MEMENTO_GATE_MIN_SIGNIFICANCE_SOCIAL", 0.5))
	dead_zone = float(getattr(cfg, "MEMENTO_ANNOTATE_DEAD_ZONE", 0.05))
	if voice_rewrite is None:
		voice_rewrite = bool(getattr(cfg, "MEMENTO_ANNOTATE_VOICE_REWRITE", False))
	# RULE 4: lectura única del flag de reuso por unidad (NB-001 F2b).
	reuse_enabled = bool(getattr(cfg, "MEMENTO_ANNOTATE_REUSE_ENABLED", False))
	annotate_dir = root / dir_rel / "annotate"
	annotate_dir.mkdir(parents=True, exist_ok=True)

	prev_seals: Dict[str, Dict[str, Any]] = {}
	for prev in annotate_dir.glob("*.md"):
		try:
			from red_pill.memento.ascension import parse_refine as _parse_refine

			pfm, _ = _parse_refine(prev.read_text(encoding="utf-8"))
		except Exception:
			continue
		ascended_raw = pfm.get("ascended")
		ascended = ascended_raw if isinstance(ascended_raw, bool) else str(ascended_raw).strip().lower() == "true"
		if ascended:
			prev_seals[prev.stem] = {
				"ascended": True,
				"ascended_at": pfm.get("ascended_at"),
				"ascended_to": pfm.get("ascended_to"),
				"ascended_point_id": pfm.get("ascended_point_id"),
			}

	# El cierre tras partes también hereda: un `_LAST_SERVED` distinto no puede
	# tirar el trabajo del parcial (medido: 39 notas → 34 y 3 min de GPU).
	contract = _inherit_contract(annotate_dir, _contract(voice_rewrite))
	partial = _load_partial(annotate_dir, contract)
	entry, prior = _resolve_from(from_phase, partial, _annotations_from_notes(annotate_dir, contract) if from_phase else None, voice_rewrite)

	units = work_units(root / dir_rel)
	if unit_keys is not None:
		permitidas = set(unit_keys)
		disponibles = {u.key for u in units}
		faltan = permitidas - disponibles
		# Una unidad que pide el mapa pero ya no existe en el árbol. El caso real
		# (1-dic): la sesión crece, `memento_migrate` re-renderiza la última
		# unidad y cambia su rango (0054-0079 → 0054-0080). Antes se anotaba el
		# resto EN SILENCIO y la hoja se sellaba completa: 37 notas de las 64
		# quedaban sin escribir y solo el invariante lo veía (63,3 %).
		if faltan:
			raise ValueError(
				f"parte con unidades sin split: {part_id or '(sin id)'} — "
				f"{sorted(faltan)[:5]} (disponibles: {sorted(disponibles)[:5]})"
			)
		units = [u for u in units if u.key in permitidas]

	nnn_to_key = {unit.nnn: unit.key for unit in units}
	units_manifest: Dict[str, Any] = {}
	unit_hashes: Dict[str, str] = {}
	unit_degraded: Dict[str, bool] = {}
	if entry == "extract":
		if from_phase == "extract":
			partial = _empty_partial(contract)  # --from=extract: todo desde cero
		keys = [unit.key for unit in units]
		fresh_splits: Dict[str, Any] = {}
		reused = extracted = manifest_reused = 0
		# NB-001 F2b: manifest persistente INTER-run (a diferencia del `_partial.json`).
		reuse_manifest = _load_reuse_manifest(annotate_dir) if reuse_enabled else {}
		# MECH-001 (d/e): presupuesto de PARED proporcional al tamaño. Si se agota
		# (un bucle del modelo, un server atascado), los splits restantes se marcan
		# `failed` —sus notas viejas quedan protegidas— y la sesión se sella
		# `degraded`. El techo del step deja de ser quien decide.
		deadline = time.monotonic() + runtime.annotate_time_budget(sum(len(u.content) for u in units))
		for i_unit, unit in enumerate(units, 1):
			if time.monotonic() > deadline:
				restantes = units[i_unit - 1 :]
				failed_now = partial.setdefault("failed_splits", {})
				for u_rest in restantes:
					prev_time = failed_now.get(u_rest.key) or {}
					failed_now[u_rest.key] = {
						"tries": int(prev_time.get("tries") or 0) + 1,
						"error": "time_budget",
						"at": datetime.now(timezone.utc).isoformat(),
					}
				_save_partial(annotate_dir, partial)
				logger.warning(
					"annotate %s: presupuesto de tiempo agotado en el split %d/%d — %d marcados failed, sesión degraded",
					dir_rel,
					i_unit,
					len(units),
					len(restantes),
				)
				break
			report_stage_progress(label="extract", current=i_unit, total=len(units), session=session_id)
			key, nnn, ref, content = unit.key, unit.nnn, unit.ref, unit.content
			chash = compute_hash(content)
			unit_hashes[key] = chash
			saved = partial["splits"].get(key)
			if saved and saved.get("status") == "extracted" and saved.get("content_hash") == chash:
				saved["nnn"] = nnn
				saved["split_ref"] = ref
				for idea in saved.get("ideas") or []:
					idea["split_ref"], idea["nnn"] = ref, nnn
				fresh_splits[key] = saved
				unit_degraded[key] = bool(saved.get("degraded", False))
				reused += 1
				continue
			if reuse_enabled and _can_reuse_unit(reuse_manifest.get(key), chash, contract["prompt_version"], contract["engine"], annotate_dir):
				# Reuso entre noches: sin llamar al modelo (solo metadata refrescada).
				ideas = _reuse_unit_annotations(annotate_dir, reuse_manifest[key]["files"], nnn, ref)
				fresh_splits[key] = {"nnn": nnn, "split_ref": ref, "content_hash": chash, "status": "extracted", "degraded": False, "ideas": ideas}
				if not part_id:
					partial["splits"] = {k: v for k, v in partial["splits"].items() if k in keys}
				partial["splits"][key] = fresh_splits[key]
				partial["phases"] = {ph: "pending" for ph in PHASES}
				_save_partial(annotate_dir, partial)
				unit_degraded[key] = False
				manifest_reused += 1
				continue
			ideas = []
			extract_tr: runtime.Transport = transport
			degraded_flag = [False]
			if reuse_enabled:
				extract_tr, degraded_flag = _track_degraded(transport)
			view_mode, operator_label, agent_label = runtime.fragment_view_settings()
			# Troceo balanceado (2026-11-27, AD-146): un split p99 (24,1k chars) no
			# cabe ni a 10.240 ni completa en <180 s a 16.384; en trozos de tamaño
			# similar (≤8.000) sí. `0` desactiva y conserva el split entero.
			view = fragment_view(content, view_mode, operator_label, agent_label)
			# MECH-001 (c): un split hostil no tumba el pase. Si agota el troceo, se
			# marca `failed` y se sigue: el resto de la sesión se anota, sus notas
			# viejas no se podan y el parcial lo reintenta en el siguiente pase.
			failed_chunks = 0
			last_error = ""
			for chunk in balanced_chunks(view, runtime.annotate_chunk_chars()):
				try:
					for idea in extract_resilient(extract_tr, chunk):
						idea = _scrub_idea(idea)
						idea["split_ref"] = ref
						idea["nnn"] = nnn
						idea["flags"] = quality_flags(idea["text"])
						ideas.append(idea)
				except (runtime.TruncatedResponseError, runtime.MalformedResponseError) as exc:
					failed_chunks += 1
					evidencia = _persist_failed_raw(annotate_dir, nnn, key, exc)
					last_error = str(exc)[:300] + (f" · evidencia: {evidencia}" if evidencia else "")
					logger.warning(
						"annotate %s: split %s sin margen tras el troceo (%s: %s) — se marca failed y se sigue",
						dir_rel,
						key,
						type(exc).__name__,
						last_error,
					)
			fresh_splits[key] = {
				"nnn": nnn,
				"split_ref": ref,
				"content_hash": chash,
				"status": "failed" if failed_chunks else "extracted",
				"degraded": bool(degraded_flag[0] or failed_chunks),
				"failed_chunks": failed_chunks,
				"ideas": ideas,
			}
			if failed_chunks:
				prev_fail = (partial.get("failed_splits") or {}).get(key) or {}
				partial["failed_splits"] = {
					**(partial.get("failed_splits") or {}),
					key: {
						"tries": int(prev_fail.get("tries") or 0) + 1,
						"error": last_error,
						"at": datetime.now(timezone.utc).isoformat(),
					},
				}
			if not failed_chunks:
				# Reintento resuelto: la entrada de fallo desaparece (si no, la
				# sesión quedaría `degraded` para siempre y el guard la repetiría).
				partial.setdefault("failed_splits", {}).pop(key, None)
			# Rangos desaparecidos se descartan: solo sobreviven los de este run.
			# En modo PARTE no se descarta nada: las unidades de otras partes siguen
			# existiendo y su trabajo debe reutilizarse en el cierre.
			if not part_id:
				partial["splits"] = {k: v for k, v in partial["splits"].items() if k in keys}
				partial["failed_splits"] = {k: v for k, v in (partial.get("failed_splits") or {}).items() if k in keys}
			partial["splits"][key] = fresh_splits[key]
			partial["phases"] = {ph: "pending" for ph in PHASES}
			_save_partial(annotate_dir, partial)
			unit_degraded[key] = bool(degraded_flag[0] or failed_chunks)
			extracted += 1
		if reused or manifest_reused:
			logger.info(
				"annotate %s: %d splits reanudados del parcial, %d reusados del manifest, %d extraídos", dir_rel, reused, manifest_reused, extracted
			)
		ordered = [idea for key in keys if key in fresh_splits for idea in fresh_splits[key]["ideas"]]
		if extracted or partial["phases"]["extract"] != "done":
			annotations = dedup_annotations([dict(i) for i in ordered], threshold=runtime.memento_dedup_threshold())
			# En modo parte se FUSIONA: los splits de otras partes siguen vivos y
			# su trabajo debe reutilizarse al cerrar la sesión.
			partial["splits"] = {**partial["splits"], **fresh_splits} if part_id else fresh_splits
			partial["annotations"] = annotations
			partial["phases"] = {"extract": "done", "rewrite": "pending", "score": "pending"}
			_save_partial(annotate_dir, partial)
		else:
			annotations = partial["annotations"]
			# Cierre tras anotar por partes: el parcial tiene TODAS las unidades y
			# sus `annotations` solo reflejan la última parte. Se reconstruye para
			# no sellar una sesión a medias.
			todas = {k: v for k, v in partial["splits"].items() if k in keys}
			if len(todas) == len(keys) and all(v.get("status") == "extracted" for v in todas.values()):
				ordered_all = [idea for k in keys for idea in todas[k].get("ideas") or []]
				recalculadas = dedup_annotations([dict(i) for i in ordered_all], threshold=runtime.memento_dedup_threshold())
				if len(recalculadas) != len(annotations):
					annotations = recalculadas
					partial["annotations"] = annotations
					partial["phases"] = {"extract": "done", "rewrite": "pending", "score": "pending"}
					_save_partial(annotate_dir, partial)
	else:
		annotations = prior or []
		partial["annotations"] = annotations
		partial["phases"] = {"extract": "done", "rewrite": "pending" if entry == "rewrite" else "done", "score": "pending"}
		if entry == "score":
			for a in annotations:
				a.pop("work_score", None)
				a.pop("social_score", None)
		_save_partial(annotate_dir, partial)

	if voice_rewrite and partial["phases"]["rewrite"] != "done":
		rewrite_voice_notes(transport, annotations)
		partial["phases"]["rewrite"] = "done"
		_save_partial(annotate_dir, partial)
	if bool(getattr(cfg, "MEMENTO_ANNOTATE_POST_REWRITE_DEDUP", False)) and partial["phases"]["score"] != "done":
		# Idempotente: re-ejecutarla sobre una lista ya deduplicada no cambia nada.
		deduped = dedup_post_rewrite(annotations, float(getattr(cfg, "MEMENTO_ANNOTATE_EMBED_DEDUP_THRESHOLD", 0.90)))
		if len(deduped) != len(annotations):
			logger.info("annotate %s: dedup post-rewrite %d → %d notas", dir_rel, len(annotations), len(deduped))
			annotations = deduped
			partial["annotations"] = annotations
			_save_partial(annotate_dir, partial)
	if partial["phases"]["score"] != "done":
		if entry != "score" and partial["phases"]["rewrite"] == "done" and voice_rewrite:
			# El rewrite cambia el texto: un score previo ya no vale.
			for a in annotations:
				a.pop("work_score", None)
				a.pop("social_score", None)
		_score_dual(transport, annotations)
		partial["phases"]["score"] = "done"
		_save_partial(annotate_dir, partial)

	max_significance = 0.0
	route_count: Dict[str, int] = {"work": 0, "social": 0, "none": 0}
	flag_count: Dict[str, int] = {}
	written: set = set()
	for a in annotations:
		work = float(a.get("work_score", 0.0) or 0.0)
		social = float(a.get("social_score", 0.0) or 0.0)
		flags = sorted(set(a["flags"]) | ({"unscored"} if "work_score" not in a else set()))
		route = None if ({"gender", "identity"} & set(flags)) else _route(work, social, th_work, th_social, dead_zone)
		route_count[route or "none"] += 1
		for fl in flags:
			flag_count[fl] = flag_count.get(fl, 0) + 1
		significance = round(max(work, social), 2)
		max_significance = max(max_significance, significance)
		# AD-148: la extracción ya no pide título. Se usa uno provisional (tema o
		# primeras palabras) para el nombre del fichero; la fase `titles` lo
		# sustituye y sella `title_version`. Sin sello, la nota no asciende.
		title = str(a.get("title") or "").strip() or str(a.get("theme") or "").strip() or a["text"][:60]
		slug = slugify_title(title)
		# El sello de ascensión se conserva por stem; al renombrar (nnn cambió) el
		# stem no coincide y el sello viaja en la idea reusada (`_seal`).
		seal = prev_seals.get(f"{a['nnn']}-{slug}", {}) or a.get("_seal") or {}
		fm_fields: List[Tuple[str, Any]] = [
			("session_id", session_id),
			("source", source),
			("source_lines", a["split_ref"]),
			("split_ref", a["split_ref"]),
			("distill_ref", _distill_ref(root, dir_rel, a["nnn"])),
			("title", title),
			("title_version", ""),
			("significance", significance),
			("emotion", a["emotion"]),
			("intensity", float(a.get("intensity") or 0.0)),
			("texture", {"theme": a["theme"], "relics": a["relics"]}),
			("work_score", round(work, 2)),
			("social_score", round(social, 2)),
			("dual_route", route if route else "none"),
		]
		# F4-fusión (NB-001 P7): el `scope` declarado por la extracción combinada se
		# persiste en el frontmatter (solo existe con el flag ON; OFF no cambia nada).
		if a.get("scope"):
			fm_fields.append(("scope", a["scope"]))
		fm_fields += [
			("quality_flags", flags),
			("engine", contract["engine"]),
			("trust", runtime.model_trust()),
			("prompt_version", runtime.annotate_prompt_version()),
			("ascended", bool(seal.get("ascended", False))),
			("ascended_at", seal.get("ascended_at")),
			("ascended_to", seal.get("ascended_to")),
			("ascended_point_id", seal.get("ascended_point_id")),
		]
		refine_fm = _frontmatter_block(fm_fields)
		name = f"{a['nnn']}-{slug}.md"
		# Dos notas del MISMO split pueden slugificar igual (mismo título): sin
		# contador la segunda sobrescribe la primera y se pierde en silencio.
		# Medido 2026-11-27 en la sesión f839399b: 986 anotaciones → 983 ficheros.
		if name in written:
			k = 2
			while f"{a['nnn']}-{slug}-{k}.md" in written:
				k += 1
			name = f"{a['nnn']}-{slug}-{k}.md"
		(annotate_dir / name).write_text(f"{refine_fm}\n\n{a['text']}\n", encoding="utf-8")
		written.add(name)
		if reuse_enabled and entry == "extract":
			# Manifest F2b: lista de notas por unit_key (rango). Las notas se
			# agrupan por el `nnn` que escriben (cada nota pertenece a su unidad).
			unit_key = nnn_to_key.get(a["nnn"])
			if unit_key is not None:
				unit_entry = units_manifest.setdefault(
					unit_key,
					{
						"content_hash": unit_hashes.get(unit_key),
						"annotate_prompt_version": contract["prompt_version"],
						"engine": contract["engine"],
						"degraded": unit_degraded.get(unit_key, False),
						"files": [],
					},
				)
				unit_entry["files"].append(name)
	if part_id:
		# Modo parte: se sella SOLO la parte; `_meta.json` y la poda quedan para el
		# cierre de la sesión (la sesión aún no está completa).
		h_part, _src = session_input_hash(root, dir_rel, units)
		partes_dir = annotate_dir / "_parts"
		partes_dir.mkdir(parents=True, exist_ok=True)
		nombre = part_id.replace("/", "__") + ".json"
		from red_pill.memento.record import write_json_atomic

		polaroid_refs, polaroid_missing = _polaroid_state(root, dir_rel, units)
		empty = not annotations and not any(unit_degraded.values())

		# Poda ACOTADA a esta parte: re-anotarla no debe dejar duplicados de sí
		# misma, y las notas de otras partes son intocables.
		prefijos = set()
		for u in units:
			try:
				prefijos.add(f"{int(u.nnn):03d}-")
			except (TypeError, ValueError):
				continue
		for stale in annotate_dir.glob("*.md"):
			if stale.name in written:
				continue
			if any(stale.name.startswith(pref) for pref in prefijos):
				stale.unlink()

		# `tries` por unidad fallida (1-dic): el dolor `deuda` escala con los
		# intentos y `stuck` avisa. En modo parte no existía y el informe leía
		# siempre 1: una parte que nunca se cura dolía igual que la primera noche
		# (y el nocturno la reintentaba para siempre en silencio).
		prev_tries: Dict[str, Any] = {}
		try:
			prev_tries = (json.loads((partes_dir / nombre).read_text(encoding="utf-8")).get("tries") or {})
		except (OSError, json.JSONDecodeError):
			prev_tries = {}
		tries = {k: int(prev_tries.get(k) or 0) + 1 for k, v in unit_degraded.items() if v}

		write_json_atomic(
			partes_dir / nombre,
			{
				"part": part_id,
				"units": [u.key for u in units],
				# Contrato de la parte: el hash de SU material. El cierre valida por
				# unidad (D-02): el render puede crecer sin invalidar la parte vieja.
				"unit_hashes": {u.key: "sha256:" + hashlib.sha256(str(u.content).encode("utf-8")).hexdigest() for u in units},
				"notas": len(annotations),
				"engine": contract["engine"],
				"prompt": runtime.annotate_prompt_version(),
				"input_hash": h_part,
				"at": datetime.now(timezone.utc).isoformat(),
				# Una parte con una unidad fallida NO está hecha: sin esta marca
				# `_ya_hecha` la daba por buena y el split no se reintentaba nunca
				# (gigante 992k, 30-nov: 4 intentos a mano por este agujero).
				"degraded": bool(any(unit_degraded.values())),
				"failed_units": sorted(k for k, v in unit_degraded.items() if v),
				"tries": tries,
				# 1-dic: 0 notas es una categoría, no un fallo. `empty` explícito
				# (extracción limpia, 0 ideas) se distingue de un pase roto
				# (`degraded`/`failed_units`). El cierre y el invariante lo usan.
				"empty": empty,
				"empty_reason": "no_significant_ideas" if empty else None,
				"polaroids": polaroid_refs,
				"polaroid_missing": polaroid_missing,
			},
		)
		return max_significance

	input_hash, input_hash_source = session_input_hash(root, dir_rel, units)
	polaroid_refs, polaroid_missing = _polaroid_state(root, dir_rel, units)
	# 0 notas explícito: extracción limpia que no encontró nada anotable. No es
	# un fallo, pero tampoco se deja indistinguible de un pase roto.
	empty = not annotations and not (partial.get("failed_splits") or {})
	meta = {
		"session_id": session_id,
		"source": source,
		"annotated_at": datetime.now(timezone.utc).isoformat(),
		"engine": contract["engine"],
		"trust": runtime.model_trust(),
		"annotate_prompt_version": runtime.annotate_prompt_version(),
		# Sanitizado (MEM-009 §3.4): nunca la ruta absoluta del operador.
		"identity_bio_source": Path(str(prompts.IDENTITY_BIO_SOURCE)).name if prompts.IDENTITY_BIO_SOURCE else prompts.IDENTITY_BIO_SOURCE,
		"voice_rewrite": bool(voice_rewrite),
		"splits": len(units),
		"notas": len(annotations),
		"max_significance": round(max_significance, 2),
		"routes": route_count,
		"flags": flag_count,
		# Audit trail (MEM-009 §2.1): umbrales efectivos + punto de entrada + motivo.
		"thresholds": {"work": th_work, "social": th_social, "dead_zone": dead_zone},
		"from_phase": entry if from_phase else None,
		"from_requested": from_phase,
		"reason": reason,
		# MEM-010 F1: manifest + métricas + identidad de entrada (gating).
		"manifest": runtime.annotate_manifest(),
		"manifest_hash": runtime.annotate_manifest_hash(),
		"metrics": compute_note_metrics(annotations, dedup_threshold=runtime.memento_dedup_threshold()),
		"input_hash": input_hash,
		"input_hash_source": input_hash_source,
		# D-13: qué parte del index se anotó. Permite reconocer un append puro
		# (prefijo idéntico) y calcular el delta sin guardar el index viejo.
		"annotated_body_chars": _annotated_body_chars(root, dir_rel),
		"turns_total": _annotated_turns(root, dir_rel),
		# MECH-001 (c): si algún split agotó el troceo, la sesión queda `degraded`
		# (exit 0, sin perder el resto) y el parcial reintenta solo esos splits.
		"degraded": bool(partial.get("failed_splits")),
		"failed_splits": partial.get("failed_splits") or {},
		"empty": bool(empty),
		"empty_reason": "no_significant_ideas" if empty else None,
		"polaroids": polaroid_refs,
		"polaroid_missing": polaroid_missing,
	}
	# NB-001 F2b: manifest persistente por unit_key, solo con el flag ON y tras
	# una extracción real (el `--from=rewrite/score` no regenera el manifest).
	if reuse_enabled and entry == "extract":
		meta["units"] = units_manifest
	from red_pill.memento.record import write_json_atomic

	write_json_atomic(annotate_dir / "_meta.json", meta)
	# Solo tras el `_meta` verificado: huérfanos fuera y parcial plegado.
	protected = set()
	for unit in units:
		if (partial.get("failed_splits") or {}).get(unit.key):
			try:
				protected.add(f"{int(unit.nnn):03d}-")
			except (TypeError, ValueError):
				pass
	for stale in annotate_dir.glob("*.md"):
		if stale.name in written:
			continue
		if protected and any(stale.name.startswith(pref) for pref in protected):
			continue  # MECH-001 (c): notas de un split fallido: se conservan
		stale.unlink()
	if not (partial.get("failed_splits") or {}):
		# MECH-001 (c): con splits fallidos el parcial se conserva → el siguiente
		# pase reutiliza los splits buenos y reintenta solo esos.
		(annotate_dir / _PARTIAL).unlink(missing_ok=True)
	from red_pill.memento.record import update_session_record

	update_session_record(root, dir_rel, "annotate", meta)
	return max_significance


def _polaroid_state(root: Path, dir_rel: str, units: Sequence[Any]) -> tuple:
	"""Refs de la polaroid (distill) por unidad y las que faltan.

	Una sesión sin notas solo es «vacía por diseño» si su material destilado
	existe: sin polaroid no hay nada que anotar y es un fallo aguas arriba.
	"""
	refs: Dict[str, Optional[str]] = {}
	for u in units:
		try:
			nnn = f"{int(u.nnn):03d}"
		except (TypeError, ValueError):
			continue
		ref = _distill_ref(root, dir_rel, nnn)
		refs[nnn] = ref or None
	return refs, sorted(k for k, v in refs.items() if not v)


def _annotated_body_chars(root: Path, dir_rel: str) -> Optional[int]:
	try:
		from red_pill.memento.render import extract_body

		index = root / dir_rel / "memento" / "index.md"
		return len(extract_body(index.read_text(encoding="utf-8"))) if index.exists() else None
	except Exception:
		return None


def _annotated_turns(root: Path, dir_rel: str) -> Optional[int]:
	try:
		from red_pill.memento.cycles import turn_line_ranges

		index = root / dir_rel / "memento" / "index.md"
		if not index.exists():
			return None
		return len(turn_line_ranges(index.read_text(encoding="utf-8", errors="replace")))
	except Exception:
		return None


def _prompt_version_vigente(versiones: Sequence[str]) -> Optional[str]:
	"""Versión con la que se sella `_meta`: la VIGENTE, no la de una parte vieja.

	`_meta.annotate_prompt_version` es **frescura** (la compara `_annotate_fresh`),
	no un acta. Sellar la de la parte más antigua reencolaba la sesión y repetía
	trabajo; es el mismo criterio que `part_done` (procedencia no invalida). La
	procedencia real queda en `annotate_prompt_versions`.
	"""
	try:
		actual = runtime.annotate_prompt_version()
	except Exception:
		actual = ""
	if actual:
		return actual
	return versiones[0] if versiones else None


def close_blockers(root: Path, dir_rel: str) -> Dict[str, Any]:
	"""Qué impide cerrar la sesión desde sus partes — **sin escribir nada**.

	2026-12-02: las comprobaciones vivían dentro de `close_from_parts`, así que
	diagnosticar un cierre bloqueado obligaba a reimplementarlas (lo pasó con las
	3 de la noche 2). Ahora hay una sola fuente: `close_from_parts` levanta con
	`blockers[0]` y `scripts/memento_diagnose.py` las enseña. Los mensajes son
	los de siempre (los tests y el nocturno los citan literalmente).

	Devuelve además el material ya leído (`found`, `tries`, `engines`,
	`prompts`, `quarantined`) para que quien diagnostica no vuelva a abrir los
	nodos.
	"""
	base = root / dir_rel
	ann = base / "annotate"
	map_path = base / "cycles.json"
	if not map_path.exists():
		raise RuntimeError(f"close_from_parts: sin cycles.json en {dir_rel}")
	mapa = json.loads(map_path.read_text(encoding="utf-8"))
	expected = {f"{c['id']}/{p['id']}": list(p.get("units") or []) for c in mapa.get("cycles") or [] for p in c.get("parts") or []}
	found: Dict[str, Dict[str, Any]] = {}
	for f in (ann / "_parts").glob("*.json"):
		try:
			d = json.loads(f.read_text(encoding="utf-8"))
		except (OSError, json.JSONDecodeError):
			continue
		if d.get("part"):
			found[str(d["part"])] = d
	# Partes de otro render (p. ej. el chat de una sesión que ahora es artefacto):
	# no están en el mapa vigente y sus unidades ya no existen. Se podan — dejar
	# que bloqueen el cierre sería condenar la sesión para siempre.
	for _stale_id in [pid for pid in found if pid not in expected]:
		try:
			(ann / "_parts" / (_stale_id.replace("/", "__") + ".json")).unlink()
		except OSError:
			pass
		found.pop(_stale_id, None)
	blockers: List[str] = []
	missing = sorted(p for p in expected if p not in found)
	if missing:
		blockers.append(f"faltan partes anotadas: {', '.join(missing[:6])}")
	mismatch = sorted(p for p in expected if p in found and set(expected[p]) != set(found[p].get("units") or []))
	if not missing and mismatch:
		blockers.append(f"unidades incoherentes en {', '.join(mismatch[:6])}")
	# Las partes se anotaron sobre un render concreto. Lo que invalida una parte
	# es que SU MATERIAL haya cambiado, no que el render haya crecido: con D-02
	# la parte vieja se anotó sobre un render anterior y el delta añade otra al
	# final (antes esto abortaba el cierre de todo delta). Se comprueba por
	# unidad (clave + hash de contenido), que es el contrato real de la parte.
	from red_pill.memento.agentic.fragments import work_units as _work_units

	_ahora = {u.key: "sha256:" + hashlib.sha256(str(u.content).encode("utf-8")).hexdigest() for u in _work_units(root / dir_rel)}
	_reconstruido = "unit_hashes_prev" in mapa
	_fuente_uh = mapa.get("unit_hashes_prev") if _reconstruido else mapa.get("unit_hashes")
	_map_uh = {str(k): v for k, v in (_fuente_uh or {}).items()}
	de_otro = []
	for pid, d in found.items():
		_part_uh = {str(k): v for k, v in (d.get("unit_hashes") or {}).items()}
		for unit in d.get("units") or []:
			# La parte guarda el hash del material con el que se anotó: ese es el
			# contrato real (D-02). El mapa (`cycles.json`) es una foto que puede
			# quedar rancia tras un re-render; solo sirve de respaldo para partes
			# antiguas sin `unit_hashes` (2026-12-14: el mapa viejo bloqueaba el
			# cierre de una parte ya re-anotada con el material nuevo). Tras un
			# rebuild (`unit_hashes_prev`) la foto es la del mapa anterior: una
			# parte legacy sin ref válido no prueba que su material siga igual.
			ref = _part_uh.get(str(unit)) or _map_uh.get(str(unit))
			if str(unit) not in _ahora or (ref and _ahora[str(unit)] != ref) or (not ref and _reconstruido):
				de_otro.append(pid)
				break
	if not missing and not mismatch:
		if de_otro:
			blockers.append(f"partes de otro render (unidad cambiada): {', '.join(sorted(set(de_otro))[:6])}")
	# Una parte con unidades fallidas NO se cierra salvo que estén en cuarentena
	# declarada: cerrar con ella sería sellar un hueco como si estuviera completo.
	rotas = []
	for pid, d in found.items():
		failed = set(d.get("failed_units") or [])
		quarantined = set((d.get("quarantined") or {}).keys())
		if (d.get("degraded") or failed) and not (failed and failed <= quarantined):
			rotas.append(pid)
	if not (missing or mismatch or de_otro):
		if rotas:
			# S-06 (2-dic): el número de intentos es el dato que convierte el
			# bloqueo silencioso en una decisión («ya lo intentó N veces,
			# ¿cuarentena o subir techo?»). Sin él, cada noche la misma línea.
			intentos = max(
				(max((int(v or 0) for v in (found[p].get("tries") or {}).values()), default=0) for p in rotas),
				default=0,
			)
			blockers.append(f"partes con unidades fallidas sin cuarentena: {', '.join(sorted(rotas)[:6])} (intentos {intentos})")
	engines = sorted({str(d.get("engine") or "") for d in found.values()} - {""})
	prompts = sorted({str(d.get("prompt") or "") for d in found.values()} - {""})
	if not (missing or mismatch or de_otro or rotas) and len(engines) > 1:
		blockers.append(f"engines mezclados: {engines}")
	tries = {pid: max((int(v or 0) for v in (d.get("tries") or {}).values()), default=0) for pid, d in found.items()}
	return {
		"blockers": blockers,
		"ok": not blockers,
		"expected": expected,
		"found": found,
		"missing": missing,
		"mismatch": mismatch,
		"other_render": sorted(set(de_otro)),
		"wounded": sorted(rotas),
		"tries": tries,
		"engines": engines,
		"prompts": prompts,
		"mixed_prompts": len(prompts) > 1,
	}


def close_from_parts(root: Path, dir_rel: str, session_id: str, source: str) -> float:
	"""Cierra una sesión **desde sus partes**, sin volver a llamar al modelo.

	El cierre normal (`annotate_session` sin `unit_keys`) re-extrae la sesión
	entera si el parcial no contiene todos los splits. Tras un pase por partes,
	el trabajo completo está en `_parts/` y en las notas de disco: re-extraer es
	tirar horas de GPU. Esta ruta valida que TODAS las partes del mapa estén
	anotadas (mismas unidades, mismo engine/prompt), poda notas huérfanas y
	sella `_meta.json`. Si falta una parte o hay engines mezclados, aborta: no
	se finge un cierre.
	"""
	import red_pill.config as cfg
	from red_pill.memento.ascension import parse_refine
	from red_pill.memento.record import write_json_atomic

	from . import runtime

	base = root / dir_rel
	ann = base / "annotate"
	diagnostico = close_blockers(root, dir_rel)
	if diagnostico["blockers"]:
		raise RuntimeError(f"close_from_parts: {diagnostico['blockers'][0]}")
	found: Dict[str, Dict[str, Any]] = diagnostico["found"]
	versiones_prompt = list(diagnostico["prompts"])
	engines = set(diagnostico["engines"])
	if diagnostico["mixed_prompts"]:
		# 2026-12-02 (`ddf62`): procedencia, no frescura — el mismo criterio que
		# `part_done` ya aplica. Una parte se anotó antes del salto de prompt y
		# las demás después; el material no cambió, así que las notas son
		# válidas. Abortar dejaba la sesión bloqueada para siempre: 46 notas en
		# disco que `_meta` no declaraba (79 vs 125) y el invariante avisando
		# cada noche. Se cierra y la procedencia queda escrita.
		logger.warning(
			"close_from_parts: %s partes con %d versiones de prompt (%s); el material no cambió — se cierra igual",
			dir_rel,
			len(versiones_prompt),
			", ".join(v[:14] for v in versiones_prompt),
		)

	units = work_units(base)
	permitidos = {f"{int(u.nnn):03d}" for u in units} if units else set()
	# Unidades en cuarentena declarada: el cierre las admite (hueco explícito,
	# nunca silencioso) y las sella en `_meta.unannotatable`.
	unannotatable: Dict[str, Any] = {}
	for pid, d in found.items():
		for unit, meta_q in (d.get("quarantined") or {}).items():
			unannotatable[unit] = {**meta_q, "part": pid}
	expected = diagnostico["expected"]
	notes, removed = [], 0
	for f in sorted(ann.glob("*.md")):
		if permitidos and f.name[:3] not in permitidos:
			f.unlink()
			removed += 1
			continue
		fm, body = parse_refine(f.read_text(encoding="utf-8"))
		notes.append((f, fm, body))
	if not notes:
		# 0 notas es legítimo SI las partes lo declaran (`empty`, extracción
		# limpia sin ideas). Si no, es un pase roto: no se sella.
		empty = all(bool(found[p].get("empty")) for p in expected)
		if not empty:
			raise RuntimeError("close_from_parts: no quedan notas y las partes no están marcadas vacías")
	else:
		empty = False

	anns = [
		{"text": body, "title": fm.get("title"), "work_score": fm.get("work_score"), "social_score": fm.get("social_score")}
		for _f, fm, body in notes
	]
	metrics = compute_note_metrics(anns, dedup_threshold=runtime.memento_dedup_threshold())
	routes: Dict[str, int] = {}
	flags: Dict[str, int] = {}
	maxsig = 0.0
	for _f, fm, _b in notes:
		route = str(fm.get("dual_route") or "none")
		routes[route] = routes.get(route, 0) + 1
		for fl in fm.get("quality_flags") or []:
			flags[str(fl)] = flags.get(str(fl), 0) + 1
		try:
			maxsig = max(maxsig, float(fm.get("significance") or 0))
		except (TypeError, ValueError):
			pass

	h, h_source = session_input_hash(root, dir_rel, units)
	polaroid_refs, polaroid_missing = _polaroid_state(root, dir_rel, units)
	meta = {
		"session_id": session_id,
		"source": source,
		"annotated_at": datetime.now(timezone.utc).isoformat(),
		"engine": next(iter(engines), None),
		"trust": runtime.model_trust(),
		"annotate_prompt_version": _prompt_version_vigente(versiones_prompt),
		"annotate_prompt_versions": versiones_prompt,
		"identity_bio_source": None,
		"voice_rewrite": True,
		"splits": len(units),
		"notas": len(notes),
		"max_significance": round(maxsig, 2),
		"routes": routes,
		"flags": flags,
		"thresholds": {
			"work": float(getattr(cfg, "MEMENTO_GATE_MIN_SIGNIFICANCE_WORK", 0.6)),
			"social": float(getattr(cfg, "MEMENTO_GATE_MIN_SIGNIFICANCE_SOCIAL", 0.5)),
			"dead_zone": float(getattr(cfg, "MEMENTO_ANNOTATE_DEAD_ZONE", 0.05)),
		},
		"from_phase": "parts",
		"from_requested": None,
		"reason": "close_from_parts",
		"manifest": runtime.annotate_manifest(),
		"manifest_hash": runtime.annotate_manifest_hash(),
		"metrics": metrics,
		"input_hash": h,
		"input_hash_source": h_source,
		"annotated_body_chars": _annotated_body_chars(root, dir_rel),
		"turns_total": _annotated_turns(root, dir_rel),
		"degraded": False,
		"failed_splits": {},
		"unannotatable": unannotatable,
		"close_mode": "from_parts",
		"empty": bool(empty),
		"empty_reason": "no_significant_ideas" if empty else None,
		"polaroids": polaroid_refs,
		"polaroid_missing": polaroid_missing,
	}
	write_json_atomic(ann / "_meta.json", meta)
	(ann / "_partial.json").unlink(missing_ok=True)
	if removed:
		logger.info("close_from_parts: %d nota(s) huérfana(s) podada(s)", removed)
	return maxsig
