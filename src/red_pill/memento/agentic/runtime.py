"""Runtime del pase agéntico Memento: modelo servido, fingerprints y transporte LLM."""

from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from . import prompts

logger = logging.getLogger(__name__)

# Endpoint from the single resolver (CONVENTIONS §10.8.1) — no hardcoded host/port.
from red_pill.core.llm_endpoint import llm_chat_url, llm_health_url  # noqa: E402

EDGE_ENGINE_URL = llm_chat_url()


EDGE_HEALTH_URL = llm_health_url()


EDGE_MODEL = "Granite-4.1-8B-Q4_K_M.gguf"


# Trazabilidad de las etapas (2026-09-15): cada distill/refine y el registry guardan
# con qué MODELO real y qué VERSIÓN de prompt se hicieron. Permite saber si un
# engrama se generó con granite o aya, y si los prompts cambiaron desde entonces.
_ENGINE_CACHE: Optional[str] = None


def engine_id() -> str:
	"""Modelo REAL servido por el daemon (consulta /v1/models, cacheada).
	`EDGE_MODEL` es un nombre fijo; el daemon puede servir otro (granite/aya)."""
	global _ENGINE_CACHE
	if _ENGINE_CACHE:
		return _ENGINE_CACHE
	import json
	import urllib.request

	try:
		resp = urllib.request.urlopen(EDGE_HEALTH_URL, timeout=3)
		data = json.loads(resp.read().decode("utf-8"))
		models = data.get("data") or []
		if models:
			_ENGINE_CACHE = str(models[0].get("id") or EDGE_MODEL)
	except Exception:
		_ENGINE_CACHE = EDGE_MODEL
	return str(_ENGINE_CACHE)


def distill_prompt_version() -> str:
	"""Fingerprint de la etapa de SÍNTESIS (user+system, con fragmento de voz)."""
	return prompts.stage_signature(["distill_user", "distill_user_opening", "distill_user_continuation"])


def annotate_prompt_version() -> str:
	"""Fingerprint de ANNOTATE: cubre TODOS los prompts que emite la etapa.

	Incluye system prompts (vía stage_signature), re-escritura de voz y scorer
	dual — antes quedaban fuera de la huella v1 (A2-B2/A3-H2 del RFC). La Bio y
	los scopes entran como valores estáticos; la vista de fragmento como marcador.

	F4-fusión (NB-001 P7): con `MEMENTO_ANNOTATE_SINGLE_CALL_ENABLED` ON, los dos
	prompts de extracción (work+social) se sustituyen por el combinado y la firma
	lo marca (`annotate_extract=single`) para disparar la regeneración prevista.
	OFF → firma idéntica a la anterior (comportamiento exacto).
	"""
	work_scope, social_scope = annotate_scopes()
	view = fragment_view_settings()
	# El troceo entra en la huella: cambiar el tope de annotate cambia las
	# unidades que ve el modelo, así que las notas viejas dejan de ser reusables.
	extra = {"chunk": str(annotate_chunk_chars())}
	if view[0] != "raw":
		extra["view"] = "|".join(view)
	combined = annotate_combined_prompt_id()
	combined_static = {combined: {"identity": prompts.IDENTITY_BIO, "work_scope": work_scope, "social_scope": social_scope}} if combined else {}
	combined_extra = {"annotate_extract": "single"} if combined else {}
	if annotate_prompt_set() == "v3":
		extract_ids = [combined] if combined else ["annotate_work_user_v3", "annotate_social_user_v3"]
		extract_static = (
			combined_static
			if combined
			else {
				"annotate_work_user_v3": {"identity": prompts.IDENTITY_BIO, "work_scope": work_scope},
				"annotate_social_user_v3": {"identity": prompts.IDENTITY_BIO, "social_scope": social_scope},
			}
		)
		return prompts.stage_signature(
			extract_ids + ["voice_rewrite_user_v2", "dual_score_user_v2"],
			static={
				**extract_static,
				"voice_rewrite_user_v2": {"identity": prompts.IDENTITY_BIO},
				"dual_score_user_v2": {"work_scope": work_scope, "social_scope": social_scope},
			},
			extra={**extra, "annotate_set": "v3", **combined_extra},
		)
	if voice_v2_enabled():
		extract_ids = [combined] if combined else ["annotate_work_user_v2", "annotate_social_user_v2"]
		extract_static = (
			combined_static
			if combined
			else {
				"annotate_work_user_v2": {"identity": prompts.IDENTITY_BIO, "work_scope": work_scope},
				"annotate_social_user_v2": {"identity": prompts.IDENTITY_BIO, "social_scope": social_scope},
			}
		)
		return prompts.stage_signature(
			extract_ids + ["voice_rewrite_user_v2", "dual_score_user_v2"],
			static={
				**extract_static,
				"voice_rewrite_user_v2": {"identity": prompts.IDENTITY_BIO},
				"dual_score_user_v2": {"work_scope": work_scope, "social_scope": social_scope},
			},
			extra={**extra, **combined_extra},
		)
	extract_ids = [combined] if combined else ["annotate_work_user", "annotate_social_user"]
	extract_static = (
		combined_static
		if combined
		else {
			"annotate_work_user": {"identity": prompts.IDENTITY_BIO},
			"annotate_social_user": {"identity": prompts.IDENTITY_BIO},
		}
	)
	return prompts.stage_signature(
		extract_ids + ["voice_rewrite_user", "dual_score_user"],
		static={
			**extract_static,
			"voice_rewrite_user": {"identity": prompts.IDENTITY_BIO},
		},
		extra={**extra, **combined_extra},
	)


def fragment_view_settings() -> Tuple[str, str, str]:
	"""(modo, etiqueta del operador, etiqueta del agente) de la vista del fragmento.

	`MEMENTO_ANNOTATE_FRAGMENT_VIEW` = raw | actors | pairs (default raw = conducta
	previa). Los nombres salen de config (`MEMENTO_OPERATOR_LABEL`, `MEMENTO_AGENT_LABEL`),
	nunca del código. Si el modo no es `raw`, entra en la huella de annotate.
	"""
	import red_pill.config as cfg

	mode = str(getattr(cfg, "MEMENTO_ANNOTATE_FRAGMENT_VIEW", "raw") or "raw").strip().lower()
	return mode, str(getattr(cfg, "MEMENTO_OPERATOR_LABEL", "Operador")), str(getattr(cfg, "MEMENTO_AGENT_LABEL", "Agente"))


def annotate_scopes() -> Tuple[str, str]:
	"""Alcance WORK/SOCIAL del operador (`MEMENTO_WORK_SCOPE`/`MEMENTO_SOCIAL_SCOPE`).

	Qué cuenta como "trabajo" depende del oficio: para un ingeniero de software, lo
	legal/laboral propio (contratos, RRHH, anexos) es vida personal → SOCIAL; para un
	jurista sería WORK. Decisión del operador 2026-09-26; nunca hardcodeado en el prompt.
	"""
	import red_pill.config as cfg

	return str(getattr(cfg, "MEMENTO_WORK_SCOPE", "")), str(getattr(cfg, "MEMENTO_SOCIAL_SCOPE", ""))


# Niveles ESTÁNDAR de razonamiento (2026-10-30). El perfil del modelo declara a
# qué flags equivalen en SU runtime; el código no sabe de `--reasoning-budget`.
# `low` = sin thinking, por contrato (así lo pidió el Operador y así se documenta).
REASONING_LEVELS = ("low", "medium", "high", "max")
DEFAULT_REASONING_LEVEL = "medium"


def model_trust() -> str:
	"""Marca de confianza del modelo que escribe: full | concern | draft.

	Se declara en el perfil (`trust:`); ausente = `full`, que es como se leen los
	recuerdos anteriores a esta marca. Viaja al frontmatter de la polaroid y de la
	nota, para que al recordar se sepa con qué cerebro se escribió.

	Autoría (2026-10-30): la escala y la idea de propagarla son de la agente
	(`full`/`draft`); el nivel intermedio `concern` es aportación del Operador, y
	es el que impide que un 7B competente caiga en el mismo saco que un 4B al que
	se le cortó la respuesta. El símil es suyo: "un recuerdo de borrachera" — no
	es falso, es de cuando no estabas del todo.
	"""
	try:
		from red_pill.core.model_registry import ModelRegistry

		for nombre in (os.getenv("RP_LLM_MODEL", "").strip(), runtime_profile_name()):
			if not nombre:
				continue
			prof = ModelRegistry.get_profile(nombre) or {}
			valor = str(prof.get("trust") or "").strip().lower()
			if valor in ("full", "concern", "draft"):
				return valor
	except Exception:
		pass
	return "full"


def runtime_profile_name() -> str:
	"""Perfil resuelto para la task vigente (RP_LLM_TASK o `annotate`)."""
	try:
		from red_pill.core import model_runtime as mr

		task = os.getenv("RP_LLM_TASK", "").strip() or "annotate"
		return mr.resolve({"task": task}).profile_name
	except Exception:
		return ""


def _resolved_for_task(task: str):
	"""Perfil que sirve `task`, honrando `RP_LLM_MODEL` si el job lo fija.

	2026-11-27: `annotate_max_tokens` y `annotate_prompt_set` resolvían solo la
	task. Con un job que fija otro modelo (el A/B de contexto, o un carril con
	titular sustituido), el presupuesto de salida y la variante de prompt se
	calculaban para el perfil por defecto. Si el modelo fijado no es candidato
	de la tarea se vuelve a la task (comportamiento histórico), para no romper
	jobs que fijan un modelo auxiliar.
	"""
	from red_pill.core import model_runtime as mr

	body: Dict[str, Any] = {"task": task}
	model = os.getenv("RP_LLM_MODEL", "").strip()
	if model:
		body["model"] = model
	try:
		return mr.resolve(body)
	except Exception:
		if model:
			return mr.resolve({"task": task})
		raise


def annotate_time_budget(chars_total: int) -> int:
	"""Presupuesto de PARED (s) para anotar una sesión (MECH-001 d/e).

	Proporcional al tamaño, con suelo: `max(1800, chars × 0,025)`. Medido sobre
	el backfill (13,8 s/1k real), deja ~1,8× de margen. El pase se autolimita con
	este presupuesto y sella `degraded`: el techo del step deja de ser el
	mecanismo que decide (y deja de convertir "sesión grande" en "timeout").
	"""
	return max(1800, int(chars_total * 0.025))


def annotate_chunk_chars() -> int:
	"""Tope de chars por trozo de annotate (`MEMENTO_ANNOTATE_CHUNK_CHARS`).

	0 o negativo desactiva el troceo (split entero). El pase trocea con
	`fragments.balanced_chunks`, que reparte en partes similares.
	"""
	import red_pill.config as cfg

	return int(getattr(cfg, "MEMENTO_ANNOTATE_CHUNK_CHARS", 8000) or 0)


def annotate_max_tokens(default: int = 1024, chars: int | None = None) -> int:
	"""Presupuesto de salida de la extracción de notas, según la task `annotate`.

	2026-10-30: era un `1024` clavado en el código. Con K2 el array se cortaba a
	medias (`finish_reason=length`) y la sesión salía con 0 notas: parecía que no
	había nada que anotar. El presupuesto es configuración de la task, no una
	constante del pase.

	2026-11-27: el tope era **fijo** aunque la unidad que se anota no lo sea.
	`annotate` no trocea por caracteres (solo distill, a `MEMENTO_FRAGMENT_MAX_CHARS`);
	sus unidades son los splits de `memento/`, con p50 12,2k chars y p99 24,1k.
	El presupuesto crece con el fragmento y se recorta al hueco REAL del contexto
	del modelo juez (n_ctx − prompt estimado − margen), así no se pide más de lo
	que cabe. Medido el 27-11: ~3,0 chars/token y ~800 tokens de salida para 16,6k
	chars; el margen cubre unidades densas (muchas ideas cortas).

	2026-11-28: el suelo se aplica **siempre**, no solo con la fusión. El troceo
	de AD-146 deja cada trozo en ≤8.000 chars, así que el crecimiento
	(`(chars−8000)//8`) valía 0 y el presupuesto se quedaba en el `max_tokens` del
	perfil (2.048): la noche del 28 las 2 sesiones se cortaron a 3.072. El suelo
	es el 3.072 que AD-147 midió estable con K2 (`MEMENTO_ANNOTATE_MAX_TOKENS_FLOOR`).
	"""
	try:
		resolved = _resolved_for_task("annotate")
		base = int(getattr(resolved, "max_tokens", 0) or 0) or default
		ctx = int(getattr(resolved, "n_ctx", 0) or 0)
	except Exception:
		base, ctx = default, 0
	import red_pill.config as cfg

	floor = int(getattr(cfg, "MEMENTO_ANNOTATE_MAX_TOKENS_FLOOR", 3072) or 0)
	if single_call_enabled():
		# El prompt combinado extrae work Y social en la misma respuesta: el
		# volumen se acerca al doble, y el suelo no baja de 3.072 (AD-147).
		floor = max(floor, 3072)
	base = max(base, floor)
	if not chars or chars <= 0:
		return base

	ceiling = int(getattr(cfg, "MEMENTO_ANNOTATE_MAX_TOKENS_CEILING", 4096) or 4096)
	# +1 token de salida por cada ~8 chars por encima del suelo clásico (8k).
	target = base + max(0, (int(chars) - 8000) // 8)
	if ctx > 0:
		prompt_tokens = int(chars / 3.0) + 64
		room = ctx - prompt_tokens - 256
		if room > base:
			target = min(target, room)
	return max(base, min(target, ceiling))


def distill_max_tokens(default: int = 2048) -> int:
	"""Presupuesto de salida del destilado, según la task `distill`.

	Estaba clavado a **512** en `distill.py`: una sesión larga se destilaba en un
	resumen corto y truncado (`finish_reason=length`), y el annotate posterior
	trabajaba sobre material pobre. Con Spark a 128k, 512 tokens no cubren ni un
	episodio de la conversación.
	"""
	try:
		from red_pill.core import model_runtime as mr

		resolved = mr.resolve({"task": "distill"})
		val = int(getattr(resolved, "max_tokens", 0) or 0)
		if val > 0:
			return val
	except Exception:
		pass
	return default


def annotate_extract_prompt_ids() -> Tuple[str, str]:
	"""Los DOS prompts de extracción (work, social) de la variante vigente.

	2-dic-2026: la tabla vivía dentro de `_extract`, y el diagnóstico
	(`scripts/memento_diagnose.py`) la necesitaba para etiquetar qué prompt
	produjo cada respuesta. Una sola fuente: si la variante cambia, cambia aquí.
	"""
	return {
		"v3": ("annotate_work_user_v3", "annotate_social_user_v3"),
		"v2": ("annotate_work_user_v2", "annotate_social_user_v2"),
	}.get(annotate_prompt_set(), ("annotate_work_user", "annotate_social_user"))


def annotate_prompt_set() -> str:
	"""Variante de prompts de ANNOTATE que debe usar el juez actual.

	Devuelve "v3", "v2" o "" (v1). Prioridad:

	1. `MEMENTO_ANNOTATE_PROMPT` (override explícito; tests y experimentos).
	2. `annotate_prompt_set` del PERFIL del modelo que sirve la task `annotate`
	— así el prompt viaja con el modelo y no con un `if` en el código.
	3. `MEMENTO_ANNOTATE_VOICE_V2` (flag histórico, se conserva por compatibilidad).

	Por qué existe (2026-10-30): la v2 nació alrededor de granite y su ejemplo de
	voz ("Joan me dijo que el daemon perdía VRAM") enseña a narrar el diálogo. Con
	K2 como juez eso produjo **45% de notas tituladas "Joan me pide/cuenta…"** frente
	a 0% con granite — el mismo prompt, dos conductas opuestas. La v3 pide el acto,
	no la escena.
	"""
	import os

	raw = os.getenv("MEMENTO_ANNOTATE_PROMPT", "").strip().lower()
	if raw in ("v3", "annotate_v3"):
		return "v3"
	if raw in ("v2", "annotate_v2"):
		return "v2"
	if raw in ("", "auto"):
		try:
			resolved = _resolved_for_task("annotate")
			setc = (getattr(resolved, "annotate_prompt_set", None) or "").strip().lower()
			if setc in ("v3", "v2", "v1", ""):
				if setc:
					return "" if setc == "v1" else setc
		except Exception:  # resolución caída → camino histórico, nunca romper el pase
			pass
	if raw in ("v1", "annotate_v1"):
		return ""
	import red_pill.config as cfg

	return "v2" if bool(getattr(cfg, "MEMENTO_ANNOTATE_VOICE_V2", False)) else ""


def voice_v2_enabled() -> bool:
	"""`MEMENTO_ANNOTATE_VOICE_V2` (RULE 4, default OFF): voz v2 de annotate.

	v2 = el sujeto es quien actuó, sin muletilla "el Operador me…" y nombrando la entidad
	(regla `voice_rule_annotate.txt` + `voice_rewrite_user_v2.txt`), y la re-escritura
	solo toca notas con bandera `voice`. OFF → voz v1 intacta (fingerprint 07a5c9b529).
	"""
	# 2026-10-30: el set manda. v3 reutiliza la maquinaria de voz v2 (reescritura y
	# scorer dual intactos); solo cambia el prompt de extracción.
	return annotate_prompt_set() in ("v2", "v3")


def single_call_enabled() -> bool:
	"""`MEMENTO_ANNOTATE_SINGLE_CALL_ENABLED` (RULE 4, default OFF): fusión work+social
	en UNA llamada (NB-001 F4, P7). OFF → dos llamadas por split (comportamiento exacto)."""
	import red_pill.config as cfg

	return bool(getattr(cfg, "MEMENTO_ANNOTATE_SINGLE_CALL_ENABLED", False))


def annotate_combined_prompt_id() -> Optional[str]:
	"""Prompt de extracción combinada (work+social) según la variante vigente, o None si el flag está OFF.

	F4-fusión: con el flag ON la extracción emite UNA llamada (no dos) usando el
	prompt combinado con `scope` por idea. La variante sigue a `annotate_prompt_set()`
	(v3/v2/v1) para conservar voz y contrato del juez actual.
	"""
	if not single_call_enabled():
		return None
	setc = annotate_prompt_set()
	return {"v3": "annotate_combined_user_v3", "v2": "annotate_combined_user_v2"}.get(setc, "annotate_combined_user")


# ── MEM-010 F1: manifest estructurado del pipeline annotate ──────────────────
# Capa NUEVA y aditiva: `annotate_prompt_version()` no cambia (compatibilidad
# con las metas existentes). El manifest expone los componentes por separado
# para el gating por predicados (RFC MEM-010 §3.1) y separa el contrato de
# extracción del de scoring (rescore sin re-extraer).

MANIFEST_SCHEMA = "gate-manifest-v1"


def memento_dedup_threshold() -> float:
	"""Umbral efectivo de dedup P1-A (fuente única para dedup y métrica)."""
	import red_pill.config as cfg

	return float(getattr(cfg, "MEMENTO_ANNOTATE_DEDUP_THRESHOLD", 0.6))


def _sha_text(text: str) -> str:
	import hashlib

	return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _component_signature(prompt_id: str, static: Optional[Mapping[str, str]] = None) -> str:
	"""Firma user+system de UN prompt (misma cobertura que el agregado)."""
	by_id = {prompt_id: static} if static is not None else None
	return prompts.stage_signature([prompt_id], static=by_id)


def annotate_manifest() -> Dict[str, Any]:
	"""Componentes del pipeline annotate por separado (MEM-010 §3.1), deterministas.

	`extract_contract` agrupa lo que cambia el TEXTO extraído (prompts de
	extracción, Bio, prompt de voz, vista del fragmento); `score_contract` lo que
	solo afecta a puntuación/routing (scorer dual + umbrales) — `--from=score`
	exige `extract_contract` intacto (D3 del RFC).
	"""
	import red_pill.config as cfg

	work_scope, social_scope = annotate_scopes()
	view = "|".join(fragment_view_settings())
	bio = _sha_text(prompts.IDENTITY_BIO)
	combined = annotate_combined_prompt_id()
	if combined:
		extract_combined = _component_signature(combined, {"identity": prompts.IDENTITY_BIO, "work_scope": work_scope, "social_scope": social_scope})
	else:
		extract_combined = None
	if voice_v2_enabled():
		extract_work = _component_signature("annotate_work_user_v2", {"identity": prompts.IDENTITY_BIO, "work_scope": work_scope})
		extract_social = _component_signature("annotate_social_user_v2", {"identity": prompts.IDENTITY_BIO, "social_scope": social_scope})
		voice_prompt = _component_signature("voice_rewrite_user_v2", {"identity": prompts.IDENTITY_BIO})
		dual = _component_signature("dual_score_user_v2", {"work_scope": work_scope, "social_scope": social_scope})
	else:
		extract_work = _component_signature("annotate_work_user", {"identity": prompts.IDENTITY_BIO})
		extract_social = _component_signature("annotate_social_user", {"identity": prompts.IDENTITY_BIO})
		voice_prompt = _component_signature("voice_rewrite_user", {"identity": prompts.IDENTITY_BIO})
		dual = _component_signature("dual_score_user")
	thresholds = {
		"work": float(getattr(cfg, "MEMENTO_GATE_MIN_SIGNIFICANCE_WORK", 0.6)),
		"social": float(getattr(cfg, "MEMENTO_GATE_MIN_SIGNIFICANCE_SOCIAL", 0.5)),
		"dead_zone": float(getattr(cfg, "MEMENTO_ANNOTATE_DEAD_ZONE", 0.05)),
	}
	components: Dict[str, Any] = {
		"voice_rewrite_prompt": voice_prompt,
		"voice_rewrite_enabled": bool(getattr(cfg, "MEMENTO_ANNOTATE_VOICE_REWRITE", False)),
		"dual_score": dual,
		"bio": bio,
		"work_scope": work_scope,
		"social_scope": social_scope,
		"fragment_view": view,
		"dedup_policy": {"algo": "p1a-hash+tokens", "threshold": memento_dedup_threshold()},
		"thresholds": thresholds,
	}
	if extract_combined is not None:
		components["extract_combined"] = extract_combined
		components["annotate_extract"] = "single"
		extract_contract = _sha_text(
			json.dumps(
				{
					"extract_combined": extract_combined,
					"voice_rewrite_prompt": voice_prompt,
					"bio": bio,
					"fragment_view": view,
				},
				sort_keys=True,
			)
		)
	else:
		components["extract_work"] = extract_work
		components["extract_social"] = extract_social
		extract_contract = _sha_text(
			json.dumps(
				{
					"extract_work": extract_work,
					"extract_social": extract_social,
					"voice_rewrite_prompt": voice_prompt,
					"bio": bio,
					"fragment_view": view,
				},
				sort_keys=True,
			)
		)
	score_contract = _sha_text(json.dumps({"dual_score": dual, "thresholds": thresholds}, sort_keys=True))
	return {"schema": MANIFEST_SCHEMA, "components": components, "extract_contract": extract_contract, "score_contract": score_contract}


def annotate_manifest_hash() -> str:
	"""Hash agregado del manifest (índice del gate; NO sustituye al legacy)."""
	return _sha_text(json.dumps(annotate_manifest(), sort_keys=True))


def validate_prompt_version() -> str:
	"""Fingerprint del VALIDADOR de contenido (user + system)."""
	return prompts.stage_signature(["content_validate_user"])


def refine_prompt_version() -> str:
	"""Fingerprint de REFINADO (WORK + SOCIAL + sistemas + fragmento de voz)."""
	return prompts.stage_signature(["refine_work_user", "refine_social_user"])


# transport(system, user, max_tokens) -> str — inyectable para tests y para futuros bake-offs
Transport = Callable[[str, str, int], str]


# Marca inequívoca de prompt truncado en fallback (NB-001 F2a, D-NB-03): cuando
# `http_transport` recorta el user ante un 500 por exceso de contexto (0.6×), la
# respuesta se marca con este sufijo. `distill` lo detecta con `is_degraded` y
# sella la sección `degraded` — y una sección degraded NUNCA se reusa.
DEGRADED_MARKER = "[REDPILL:DEGRADED:TRUNCATED]"


def is_degraded(raw: str) -> bool:
	"""True si el transporte truncó el prompt en un fallback (marca inequívoca)."""
	return DEGRADED_MARKER in raw


def llm_available(url: str = EDGE_HEALTH_URL) -> bool:
	import urllib.request

	try:
		urllib.request.urlopen(url, timeout=3)
		return True
	except Exception:
		return False


# ── Transporte selectivo (AD-030): el pase Memento lee su demanda
# de inferencia del env RP_LLM_* (inyectado por el driver del job desde la
# receta `llm:`), o cae a los defaults del daemon si no hay override.
#
# n_ctx del modelo servido (2026-09-15): Granite-4.1-8B sirve 10240; tiny-aya
# 32768. El presupuesto de prompt del refine es DINÁMICO según el modelo real,
# resuelto vía model_runtime (fin del MODEL_N_CTX hardcodeado y del hack
# "tiny-aya" en engine_id).
MODEL_N_CTX = 10240  # fallback solo si model_runtime no puede resolver


MODEL_PROMPT_BUDGET = MODEL_N_CTX - 4096  # margen: sistema (~600) + salida (512-1024) + colchón


_LAST_SERVED: Optional[str] = None


def _note_served_model(model: Optional[str]) -> None:
	"""Guarda el modelo que el daemon dice haber servido en ESTA respuesta.

	2026-10-30: `engine_id()` consulta /v1/models y cachea por proceso. Durante un
	cambio de modelo la primera consulta puede caer con el modelo VIEJO todavía
	cargado, y entonces la sesión entera se sella mal (pasó: K2 juzgando y
	`engine: granite_8b` en la nota y en el `_meta`). La respuesta OpenAI trae el
	campo `model`: eso no miente y no cuesta una llamada extra.
	"""
	global _LAST_SERVED
	if model:
		_LAST_SERVED = str(model)


def served_engine() -> str:
	"""Quién sirve la fase: respuesta real → juez fijado → **perfil de la task**.

	Devuelve el NOMBRE DEL PERFIL cuando la ruta corresponde a uno conocido (el
	registry y las fichas hablan de perfiles, no de ficheros); si no, el nombre
	del fichero.

	Orden (MECH-001 a, 2026-11-30):

	1. `_LAST_SERVED`: el `model` de la última respuesta. No miente.
	2. `RP_LLM_MODEL`: juez fijado por el job.
	3. **Perfil resuelto de `RP_LLM_TASK`** (si el job la declara): la task
	decide qué modelo se carga. `/v1/models` solo dice lo que el daemon tiene
	ahora, y tras un `distill` es otro (bonsai) — sellarlo aquí forzaba un reset
	del parcial en cada reanudación (28-nov 13:46; 29-nov 03:21).
	4. `engine_id()`: `/v1/models`, último recurso (tests y arranques fríos).
	"""
	global _LAST_SERVED
	path = _LAST_SERVED
	if not path:
		pinned = os.getenv("RP_LLM_MODEL", "").strip()
		if pinned:
			return pinned
		task = os.getenv("RP_LLM_TASK", "").strip()
		if task:
			try:
				name = str(_resolved_for_task(task).profile_name or "").strip()
				if name:
					return name
			except Exception:
				pass
		return engine_id()
	try:
		from red_pill.core.model_registry import ModelRegistry

		for name, prof in (ModelRegistry.get_all_profiles() or {}).items():
			if str(prof.get("model_path") or "") == path:
				return str(name)
	except Exception:
		pass
	return path.rsplit("/", 1)[-1]


def _llm_env() -> dict:
	"""Demanda de inferencia del job: RP_LLM_TASK / RP_LLM_MODEL / RP_LLM_THINKING.

	Un job que NO declara `llm:` no las define → el transporte cae al default
	del daemon (comportamiento actual, sin cambios). `RP_LLM_DEVICE_FALLBACK`
	(JSON, p. ej. `["gpu"]`) fija la cascada de dispositivos por request: con
	`[gpu]` el daemon NUNCA cae a CPU (si no cabe → error, y el job difiere).
	"""
	device_fallback: List[str] = []
	raw = os.getenv("RP_LLM_DEVICE_FALLBACK", "").strip()
	if raw:
		try:
			parsed = json.loads(raw)
			if isinstance(parsed, list):
				device_fallback = [str(d) for d in parsed if str(d) in ("gpu", "cpu")]
		except json.JSONDecodeError:
			device_fallback = []
	return {
		"task": os.getenv("RP_LLM_TASK", "").strip(),
		"model": os.getenv("RP_LLM_MODEL", "").strip(),
		"thinking": os.getenv("RP_LLM_THINKING", "").strip(),
		"device_fallback": device_fallback,
	}


def model_prompt_budget() -> int:
	"""Presupuesto de chars del prompt del refine según el modelo resuelto.

	Resuelve la conducta de la tarea (`refine` o `distill` según el env RP_LLM_TASK)
	vía model_runtime: n_ctx del perfil → presupuesto. Si la resolución falla,
	usa el presupuesto por engine_id (fallback histórico).
	"""
	task = _llm_env()["task"] or "refine"
	try:
		from red_pill.core import model_runtime as mr

		resolved = mr.resolve({"task": task})
		n_ctx = resolved.n_ctx
		if n_ctx and n_ctx > 0:
			return int(n_ctx - 4096)
	except Exception:
		pass
	n_ctx = 32768 if "tiny-aya" in engine_id() else MODEL_N_CTX
	return int(n_ctx - 4096)


MEMENTO_PROMPT_CHARS_PER_TOKEN = 3.5
"""Ratio de planificación chars/token del prompt (medido 3,7 en K2 con plantilla).

Se aplica al recorte de seguridad del prompt: con un `n_ctx` conocido, el tope de
chars debe salir del contexto, no de una constante de 20.000. 3,5 deja margen
para tokenizadores peores sin recortar unidades que sí caben.
"""


def _prompt_char_cap(max_tokens: int) -> int:
	"""Chars máximos de prompt para el contexto del modelo que sirve la tarea.

	2026-11-27: el tope era un `20000` clavado. Con annotate, el split p99
	(24.107 chars) se recortaba en silencio **aunque el perfil tuviera contexto
	para él** (16.384): el A/B medía el recorte, no el contexto. Con `n_ctx`
	resoluble, el tope = `(n_ctx − max_tokens − 512) * 3,5`; sin `n_ctx` (o sin
	task declarada) se conserva el 20.000 histórico.
	"""
	llm = _llm_env()
	task = llm["task"]
	if not task:
		return 20000
	try:
		resolved = _resolved_for_task(task)
		n_ctx = int(getattr(resolved, "n_ctx", 0) or 0)
	except Exception:
		n_ctx = 0
	if n_ctx <= 0:
		return 20000
	return max(4000, int((n_ctx - int(max_tokens) - 512) * MEMENTO_PROMPT_CHARS_PER_TOKEN))


_LAST_PROMPT_CAPPED = False


def _fit_prompt(user: str, hard_cap: int = 20000) -> str:
	"""Cap de seguridad del prompt; marca `last_prompt_capped()` si recorta.

	El ajuste fino sigue siendo el reintento adaptativo de `http_transport`
	(la ratio chars/token varía 1-4). Pero un recorte aquí NO es cosmético: el
	modelo ve una fracción de la unidad. El consumidor (annotate) lo consulta y
	aborta en vez de anotar una unidad incompleta como si estuviera entera.
	"""
	global _LAST_PROMPT_CAPPED
	if len(user) <= hard_cap:
		return user
	_LAST_PROMPT_CAPPED = True
	cut = user[:hard_cap]
	cut = cut[: cut.rfind(" ")] if " " in cut else cut
	return cut + "\n[... truncado por presupuesto de contexto]"


def last_prompt_capped() -> bool:
	"""True si el prompt de la última llamada se recortó por el tope de contexto."""
	return _LAST_PROMPT_CAPPED


_LAST_TRUNCATED = False
_LAST_CALL_STATS: Dict[str, Any] = {}


def last_call_stats() -> Dict[str, Any]:
	"""Telemetría de la ÚLTIMA llamada de `http_transport`.

	Para medir admisión (contexto/tokens/finish_reason) sin replicar el
	transporte en cada banco: `model` pedido, modelo servido, `finish_reason`,
	`prompt_tokens`/`completion_tokens` (del `usage` o de `timings`), `attempts`,
	`prompt_cuts` (recortes por 500) y `elapsed_s`. Se reinicia en cada llamada.
	"""
	return dict(_LAST_CALL_STATS)


def last_truncated() -> bool:
	"""True si la ÚLTIMA llamada de `http_transport` se cortó por presupuesto.

	Lo consulta annotate para abortar el pase en vez de aceptar un array al que
	le falta la cola (el JSON puede cerrar por casualidad y perder ideas en
	silencio). El flag se reinicia al empezar cada llamada.
	"""
	return _LAST_TRUNCATED


def _reset_truncated() -> None:
	global _LAST_TRUNCATED, _LAST_PROMPT_CAPPED
	_LAST_TRUNCATED = False
	_LAST_PROMPT_CAPPED = False


class PromptTooLongError(RuntimeError):
	"""El prompt no cabe en el contexto del modelo y recortarlo perdería la unidad.

	2026-11-27: antes se recortaba a 20.000 chars en silencio y el pase anotaba
	una fracción como si fuera el split entero. Un prompt que no cabe es una
	unidad mal servida: se trocea (annotate) o se sube `n_ctx`, nunca se anota
	a medias.
	"""


_RE_TEXT_IDEA = re.compile(r'"text"\s*:\s*"((?:[^"\\]|\\.)*)"')


def _looks_like_repetition_loop(text: str) -> bool:
	"""¿La salida truncada es un bucle de repetición del modelo?

	K2 repite la misma idea objeto a objeto hasta agotar `max_tokens` (herida
	`da48c786`, 2026-12-16: 39 copias idénticas sobre 163 chars de material).
	Devuelve True si al menos la mitad de las filas `"text"` son la misma cadena.
	"""
	textos = _RE_TEXT_IDEA.findall(text or "")
	if len(textos) < 3:
		return False
	return len(set(textos)) * 2 <= len(textos)


def http_transport(system: str, user: str, max_tokens: int, temperature: float = 0.1) -> str:
	"""Envío al LLM local con recorte adaptativo ante 500 por exceso de contexto.

	El llama-server devuelve 500 si el prompt supera n_ctx (10240); la ratio
	chars/token es impredecible (1-4), así que si falla se recorta el user y se
	reintenta (hasta 4 veces) — robusto independientemente de la densidad.

	2026-11-27: si el modelo se corta por presupuesto (`finish_reason=length`) se
	reintenta UNA vez con un 50 % más de margen antes de devolver. El pase de
	annotate consulta `last_truncated()` y aborta sin tocar disco si aun así se
	cortó: nunca se descartan ideas en silencio.

	2026-12-16: si el corte es un bucle de repetición (la misma fila repetida),
	el reintento con 0,3 puede seguir en bucle (caso `da48c786`); se permiten
	hasta dos reintentos extra escalando temperatura y `repeat_penalty`.

	Watchdog (2026-09-15): timeout por llamada `MEMENTO_LLM_TIMEOUT` (default
	180s). Una generación de distill/refine no debe excederlo; si lo hace, la
	llamada lanza ReadTimeout y el pase lo cuenta como cuelgue (→ deferral tras
	3 consecutivos), en vez de quedarse horas esperando a un daemon que generó
	sin terminar (incidente f6493c71).
	"""
	import requests

	import red_pill.config as cfg

	_reset_truncated()
	llm_timeout = int(getattr(cfg, "MEMENTO_LLM_TIMEOUT", 180))
	budget = int(max_tokens)
	cap = _prompt_char_cap(budget)
	attempt_user = _fit_prompt(user, hard_cap=cap)
	if _LAST_PROMPT_CAPPED:
		# Nunca enviar una unidad recortada como si estuviera entera: el pase
		# anotaría una fracción y la sellaría como completa. Fallar aquí ahorra
		# además una generación larga que ya se sabe inválida.
		raise PromptTooLongError(
			f"prompt de {len(user)} chars no cabe en el contexto del modelo "
			f"(tope {cap} chars para max_tokens={budget}): trocear la unidad o subir n_ctx "
			f"(MODEL_ADMISSION.md)."
		)
	llm = _llm_env()
	global _LAST_CALL_STATS
	_LAST_CALL_STATS = {
		"model_requested": llm["model"] or None,
		"max_tokens": budget,
		"chars_sent": len(attempt_user),
		"prompt_capped": _LAST_PROMPT_CAPPED,
		"attempts": 0,
		"prompt_cuts": 0,
		"started": time.monotonic(),
	}
	payload: Dict[str, Any] = {
		"messages": [{"role": "system", "content": system}, {"role": "user", "content": attempt_user}],
		"temperature": temperature,
		"max_tokens": budget,
	}
	# AD-030: task/model/thinking desde el env del job (RP_LLM_*).
	# Sin env → sin task/model → el daemon cae a su default (comportamiento actual).
	if llm["task"]:
		payload["task"] = llm["task"]
	if llm["model"]:
		payload["model"] = llm["model"]
	if llm["thinking"]:
		payload["thinking"] = llm["thinking"]
	if llm["device_fallback"]:
		payload["device_fallback"] = llm["device_fallback"]
	# AD-148: en annotate, penalización de repetición por request. K2 entra en
	# bucle con contenido denso y agota el presupuesto repitiendo la misma idea;
	# el sampler del perfil NO se aplica a las peticiones con task, así que viaja
	# aquí. Solo annotate: distill/refine no lo necesitan y no se toca su conducta.
	if llm["task"] == "annotate":
		rp = float(getattr(cfg, "MEMENTO_ANNOTATE_REPEAT_PENALTY", 1.1) or 0)
		if rp > 0:
			payload["repeat_penalty"] = rp
			payload["repeat_last_n"] = int(getattr(cfg, "MEMENTO_ANNOTATE_REPEAT_LAST_N", 256) or 256)
	# El pase de memoria sintetiza mejor SIN razonamiento en un modelo pequeño: con
	# thinking gasta el presupuesto pensando y devuelve extractos literales en vez de
	# notas en su voz. Se apaga por PETICIÓN (no reiniciando el servidor, que también
	# sirve al chat, donde el thinking sí ayuda).
	if os.getenv("RP_NO_THINK", "").strip().lower() in ("1", "true", "yes"):
		payload.setdefault("chat_template_kwargs", {})["enable_thinking"] = False
	truncated = False
	for _attempt in range(4):
		_LAST_CALL_STATS["attempts"] = _attempt + 1
		response = requests.post(EDGE_ENGINE_URL, json=payload, timeout=llm_timeout)
		if response.status_code == 500 and len(attempt_user) > 1500:
			# Probable exceso de contexto: recortar y reintentar.
			new_len = int(len(attempt_user) * 0.6)
			logger.warning(f"LLM 500 (posible contexto) — recortando prompt {len(attempt_user)}→{new_len} chars y reintentando")
			attempt_user = attempt_user[:new_len]
			payload["messages"][1]["content"] = attempt_user
			_LAST_CALL_STATS["prompt_cuts"] += 1
			_LAST_CALL_STATS["chars_sent"] = len(attempt_user)
			truncated = True
			continue
		response.raise_for_status()
		_body = response.json()
		_note_served_model(_body.get("model"))
		# Instrumentación (2026-10-31): el reloj real de UNA llamada, visto por el
		# cliente. El log del servidor dice ~22 tok/s en las corridas y ~45 aislado;
		# con esto se sabrá si la diferencia es del servidor (encolado incluido en
		# `eval time`) o real. DEBUG: no ensucia el nocturno.
		_timings = _body.get("timings") or {}
		if _timings:
			logger.debug(
				f"[llm] prefill {_timings.get('prompt_per_second', 0):.0f} tok/s · "
				f"decode {_timings.get('predicted_per_second', 0):.1f} tok/s · "
				f"{_timings.get('predicted_n', 0)} tok"
			)
		_choice = (_body.get("choices") or [{}])[0]
		# El flag refleja el ÚLTIMO intento, no la historia: si el reintento con
		# más margen termina en `stop`, la respuesta es completa y el pase NO debe
		# abortar (bug destapado por el A/B del 27-11: truncados recuperados se
		# contaban como fallo).
		global _LAST_TRUNCATED
		_LAST_TRUNCATED = _choice.get("finish_reason") == "length"
		content = str(_choice.get("message", {}).get("content") or "").strip()
		if _LAST_TRUNCATED:
			# 2026-10-30: K2 con 1024 tokens truncaba el array a medias → el parser
			# no encontraba el cierre y la sesión salía con 0 notas. Parecía "no hay
			# nada que anotar" y era presupuesto. Nunca silencioso.
			# 2026-11-27: antes de aceptar el corte, un reintento con más margen.
			if _attempt == 0:
				ceiling = int(getattr(cfg, "MEMENTO_ANNOTATE_MAX_TOKENS_CEILING", 4096) or 4096)
				bigger = min(int(budget * 1.5), ceiling) if llm["task"] == "annotate" else int(budget * 1.5)
				logger.warning(
					f"LLM truncado (finish_reason=length, max_tokens={budget} → {bigger}, modelo={_body.get('model')}) — reintentando con más margen"
				)
				budget = bigger
				payload["max_tokens"] = budget
				if llm["task"] == "annotate":
					# Un bucle de repetición no siempre se rompe con más margen: a
					# 4.096 puede seguir. Subir la temperatura solo en el reintento
					# lo saca (medido: 2/2 trozos densos, 9/11 ideas, 0 truncados).
					payload["temperature"] = float(getattr(cfg, "MEMENTO_ANNOTATE_RETRY_TEMPERATURE", 0.3) or 0.3)
					logger.warning(f"LLM truncado — reintento con temperatura {payload['temperature']} para romper el bucle")
				continue
			if llm["task"] == "annotate" and _attempt < 3 and _looks_like_repetition_loop(content):
				# K2 puede seguir repitiendo la misma idea con el 0,3 del primer
				# reintento: se escala la temperatura y la penalización de repetición.
				base = float(getattr(cfg, "MEMENTO_ANNOTATE_RETRY_TEMPERATURE", 0.3) or 0.3)
				hotter = min(max(float(payload.get("temperature", temperature) or temperature), base) + 0.2, 0.7)
				payload["temperature"] = hotter
				rp_now = float(payload.get("repeat_penalty", 0) or 0)
				if rp_now > 0:
					payload["repeat_penalty"] = min(rp_now + 0.1, 1.3)
				extra = f" y repeat_penalty {payload['repeat_penalty']}" if rp_now > 0 else ""
				logger.warning(
					f"LLM truncado en bucle de repetición (modelo={_body.get('model')}) — reintento con temperatura {hotter}{extra}"
				)
				continue
			logger.warning(
				f"LLM truncado (finish_reason=length, max_tokens={budget}, modelo={_body.get('model')}) "
				"— sin margen: el pase decidirá (annotate aborta sin tocar disco)"
			)
		_usage = _body.get("usage") or {}
		_LAST_CALL_STATS.update(
			{
				"served_model": _body.get("model"),
				"finish_reason": _choice.get("finish_reason"),
				"max_tokens": budget,
				"prompt_tokens": _usage.get("prompt_tokens") or _timings.get("prompt_n"),
				"completion_tokens": _usage.get("completion_tokens") or _timings.get("predicted_n"),
				"elapsed_s": round(time.monotonic() - _LAST_CALL_STATS["started"], 2),
				"degraded_prompt": truncated,
			}
		)
		if truncated:
			# Marca inequívoca (D-NB-03): el modelo vio solo una fracción del
			# prompt; el consumidor (distill) debe sellar la sección `degraded`.
			content += DEGRADED_MARKER
		return content
	# Agotados los reintentos: propagar el error real del último intento.
	response.raise_for_status()
	return ""


def _extract_json(text: str) -> Optional[Dict[str, Any]]:
	start = text.find("{")
	if start < 0:
		return None
	depth = 0
	for i in range(start, len(text)):
		if text[i] == "{":
			depth += 1
		elif text[i] == "}":
			depth -= 1
			if depth == 0:
				try:
					parsed = json.loads(text[start : i + 1])
					return parsed if isinstance(parsed, dict) else None
				except Exception:
					return None
	return None


def _strip_code_fence(text: str) -> str:
	"""Quita una valla markdown (```json ... ```) si el modelo la metió."""
	import re

	m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
	return m.group(1) if m else text


class TruncatedResponseError(RuntimeError):
	"""JSON abierto: el modelo se cortó a mitad de generar el array.

	`finish_reason=length` deja la respuesta sin cierre; el parser no puede
	distinguir "el modelo no encontró ideas" de "se quedó sin presupuesto". Antes
	se degradaba a lista vacía y el pase de annotate podaba las notas previas y
	sellaba la sesión con 0 notas (E-e03edb, 2026-11-19). Un corte es un fallo
	del pase, no un resultado.
	"""

	def __init__(self, message: str, *, raw: Optional[str] = None) -> None:
		super().__init__(message)
		# 2026-12-02 23:00: la respuesta íntegra viaja con el error. El pase la
		# persiste en disco al marcar el split `failed` (annotate._persist_failed_raw);
		# sin ella la herida solo guardaba 300 chars y no se podía diagnosticar.
		self.raw = raw


class MalformedResponseError(ValueError):
	"""JSON cerrado pero ilegible: la forma está, el contenido no parsea.

	2026-12-02: el caso real de la noche 2 fue un objeto suelto
	(`{"text": ...}`) con una comilla sin escapar dentro del texto. No es un
	corte (el modelo terminó con `finish_reason=stop`) ni una lista vacía: es una
	respuesta corrupta, y hasta hoy mataba la parte entera sin reintento porque
	`extract_resilient` solo media para `TruncatedResponseError`. Hereda de
	`ValueError` para no romper a quien ya capturaba el error de forma.
	"""

	def __init__(self, message: str, *, raw: Optional[str] = None) -> None:
		super().__init__(message)
		self.raw = raw


def unclosed_json_array(text: str) -> bool:
	"""True si el texto abre un array JSON que no cierra (respuesta truncada).

	Un `[]` válido cierra y no dispara: la lista vacía legítima sigue siendo un
	resultado. El conteo ignora los corchetes dentro de las cadenas JSON (con
	escapes): una nota que cita `[CORO` no es un array abierto. El contador
	ingenuo leía esa cita como corte y tiraba JSON válido (herida `ddf62`,
	2026-12-16).
	"""
	stripped = _strip_code_fence(text or "")
	start = stripped.find("[")
	if start < 0:
		return False
	depth = 0
	in_string = False
	escape = False
	for ch in stripped[start:]:
		if in_string:
			if escape:
				escape = False
			elif ch == "\\":
				escape = True
			elif ch == '"':
				in_string = False
			continue
		if ch == '"':
			in_string = True
		elif ch == "[":
			depth += 1
		elif ch == "]":
			depth -= 1
			if depth == 0:
				return False
	return depth > 0


def _extract_json_array(text: str) -> Optional[List[Dict[str, Any]]]:
	"""Refine multi-idea (§5.4.2): extrae el primer array JSON del texto (puede ser vacío).

	Tolera vallas markdown: varios modelos (K2 entre ellos) devuelven ```` ```json ````
	alrededor del array aunque el prompt pida JSON puro (2026-10-30).

	2026-12-16: parsea con `raw_decode` en vez de contar corchetes a mano. El
	contador no miraba las cadenas y una nota con `` `[CORO` `` desbalanceaba el
	array completo (`ddf62`, `cycle-001/part-10`).
	"""
	text = _strip_code_fence(text or "")
	start = text.find("[")
	if start < 0:
		return None
	try:
		parsed, _end = json.JSONDecoder().raw_decode(text, start)
	except Exception:
		return None
	return parsed if isinstance(parsed, list) else None
