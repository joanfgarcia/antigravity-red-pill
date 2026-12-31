"""E-e03edb: una extracción truncada en annotate no debe podar ni sellar.

Con `finish_reason=length` el array de ideas llega sin cerrar. Antes se degradaba
a lista vacía y el pase borraba las notas previas (poda de huérfanas) y sellaba
la sesión con 0 notas, como si la sesión no tuviera nada que anotar.
"""

import json

import pytest

import red_pill.config as cfg
from red_pill.memento.agentic import runtime
from red_pill.memento.agentic.annotate import annotate_session
from red_pill.memento.agentic.runner import run_agentic
from red_pill.memento.registry import MementoRegistry
from red_pill.memento.render import render_session, write_session


def _tree(tmp_path):
	root = tmp_path / "memento"
	registry = MementoRegistry(path=tmp_path / "reg.json")
	msgs = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"Mensaje {i} útil.", "timestamp": 1787234592.0 + i * 60} for i in range(5)]
	rendered = render_session("opencode:s1", "opencode", "opencode", msgs)
	write_session(root, rendered)
	registry.upsert(
		"opencode",
		"opencode:s1",
		{
			"dir": rendered.dir_rel,
			"month": rendered.month,
			"created_at": rendered.created_at,
			"message_count": rendered.message_count,
			"memento_hash": rendered.memento_hash,
			"workspace": "-home-joan-Workspace",
		},
	)
	return root, registry, rendered


def _previas(root, rendered):
	annotate_dir = root / rendered.dir_rel / "annotate"
	annotate_dir.mkdir(parents=True, exist_ok=True)
	for i in (1, 2):
		(annotate_dir / f"00{i}-previa.md").write_text(
			f"---\ntitle: previa {i}\nwork_score: 0.9\nsocial_score: 0.1\nascended: true\n---\n\nnota previa {i}\n",
			encoding="utf-8",
		)
	return annotate_dir, {p.name: p.read_bytes() for p in annotate_dir.glob("*.md")}


def _truncado(system, user, max_tokens):
	# Array abierto a mitad: lo que deja finish_reason=length.
	return '```json\n[{"title": "corta", "text": "se cor'


def _vacio(system, user, max_tokens):
	return "[]"


def test_extract_truncado_marca_degraded_y_conserva_lo_del_split(tmp_path, monkeypatch):
	"""MECH-001 (c): un truncado sin margen ya no aborta el pase.

	Antes (`test_extract_truncado_aborta_sin_podar_ni_sellar`) el pase moría y no
	sellaba nada. Ahora la sesión se sella `degraded`, las notas **del split
	fallido** se conservan byte a byte y el parcial queda para reintentarlo.
	"""
	monkeypatch.setattr(cfg, "MEMENTO_ANNOTATE_FROM_RAW", True)
	root, _registry, rendered = _tree(tmp_path)
	annotate_dir, antes = _previas(root, rendered)

	annotate_session(root, rendered.dir_rel, "opencode:s1", "opencode", _truncado)

	meta = json.loads((annotate_dir / "_meta.json").read_text(encoding="utf-8"))
	assert meta["degraded"] is True and list(meta["failed_splits"]) == ["index"]
	assert (annotate_dir / "001-previa.md").read_bytes() == antes["001-previa.md"]
	assert (annotate_dir / "_partial.json").exists()


def test_herida_guarda_la_respuesta_cruda(tmp_path, monkeypatch):
	"""La herida lleva su evidencia, no solo 300 chars del error (2026-12-02 23:00).

	Sin la respuesta íntegra no se puede decidir si el fallo es del modelo o del
	parser: era el hueco exacto que dejó a ciegas el diagnóstico de `e87060c6` y
	`dccd5137` (despertar 15:22), y lo que impide diseñar tolerancia de parseo.
	"""
	monkeypatch.setattr(cfg, "MEMENTO_ANNOTATE_FROM_RAW", True)
	root, _registry, rendered = _tree(tmp_path)
	annotate_dir, _antes = _previas(root, rendered)

	annotate_session(root, rendered.dir_rel, "opencode:s1", "opencode", _truncado)

	evidencias = sorted((annotate_dir / "failed_raw").glob("*.txt"))
	assert len(evidencias) == 1
	assert evidencias[0].read_text(encoding="utf-8") == _truncado("", "", 0)
	meta = json.loads((annotate_dir / "_meta.json").read_text(encoding="utf-8"))
	assert "failed_raw/" in meta["failed_splits"]["index"]["error"]


def test_runner_cuenta_la_sesion_degraded_como_procesada(tmp_path, monkeypatch):
	"""MECH-001 (c): un split hostil no es un fallo del pase; la sesión sigue pendiente.

	El resto de la sesión se anota (aquí solo hay un split, así que 0 notas), la
	sesión se sella `degraded` y `annotate_pending` no se cierra: el siguiente
	pase reintenta solo el split fallido.
	"""
	monkeypatch.setattr(cfg, "MEMENTO_ANNOTATE_FROM_RAW", True)
	monkeypatch.setattr(cfg, "MEMENTO_STATIC_ASCENSION_ENABLED", False)
	root, registry, rendered = _tree(tmp_path)
	annotate_dir, antes = _previas(root, rendered)
	registry.upsert(
		"opencode",
		"opencode:s1",
		{"agentic": {"distill_hash": rendered.memento_hash, "annotate_pending": True}},
	)
	stats = run_agentic(root, registry, [("opencode", "opencode:s1")], _truncado, phase="annotate")

	assert stats["processed"] == 1 and stats["failed"] == 0
	assert (annotate_dir / "001-previa.md").read_bytes() == antes["001-previa.md"]
	meta = json.loads((annotate_dir / "_meta.json").read_text(encoding="utf-8"))
	assert meta["degraded"] is True
	assert registry.get("opencode", "opencode:s1")["agentic"]["annotate_pending"] is True  # sigue pendiente


def test_lista_vacia_valida_si_es_un_resultado(tmp_path, monkeypatch):
	"""Un `[]` bien cerrado no es un corte: la sesión no tiene ideas y se poda."""
	monkeypatch.setattr(cfg, "MEMENTO_ANNOTATE_FROM_RAW", True)
	root, _registry, rendered = _tree(tmp_path)
	annotate_dir, _antes = _previas(root, rendered)

	annotate_session(root, rendered.dir_rel, "opencode:s1", "opencode", _vacio)

	assert list(annotate_dir.glob("*.md")) == []
	assert (annotate_dir / "_meta.json").exists()


def test_ideas_or_raise_aborta_si_el_transporte_trunco_aunque_el_json_cierre(monkeypatch):
	"""2026-11-27: un corte que cierra el array por casualidad perdía ideas sólo
	con un warning. Si el transporte marcó truncado, se aborta igual."""
	from red_pill.memento.agentic import annotation_phases

	monkeypatch.setattr(runtime, "_LAST_TRUNCATED", True, raising=False)

	# `_extract` llama al transporte y luego a `_ideas_or_raise`; el flag ya está
	# puesto, así que un array cerrado NO debe aceptarse.
	with pytest.raises(runtime.TruncatedResponseError):
		annotation_phases._ideas_or_raise('[{"title": "a", "text": "b"}]', "annotate_work_user_v3")


def test_annotate_max_tokens_crece_con_el_fragmento(monkeypatch):
	from red_pill.core import model_runtime as mr

	class _Resolved:
		max_tokens = 2048
		n_ctx = 10240

	monkeypatch.setattr(mr, "resolve", lambda _selector: _Resolved())

	# 2026-11-28: el troceo deja cada trozo en ≤8.000 chars, así que el
	# crecimiento valía 0 y todo se quedaba en el `max_tokens` del perfil. El
	# suelo de 3.072 (AD-147) se aplica siempre.
	assert runtime.annotate_max_tokens(chars=8000) == 3072
	small = runtime.annotate_max_tokens(chars=12000)
	big = runtime.annotate_max_tokens(chars=16000)
	assert 3072 < small < big <= 4096
	# Un fragmento enorme no puede pedir más que el hueco del contexto (10.240).
	assert runtime.annotate_max_tokens(chars=20000) <= 4096
	assert runtime.annotate_max_tokens(chars=0) == 3072


def test_extract_resilient_trocea_cuando_el_modelo_se_corta(monkeypatch):
	"""K2 se engancha en bucle y se corta aun con 3.072: se reduce el material.

	2026-11-28: la noche anterior truncó 2/2 sesiones a 3.072 (con repeat_penalty
	1,15 y reintento a 0,3). Subir el presupuesto no garantiza cierre; partir el
	trozo sí.
	"""
	from red_pill.memento.agentic import annotation_phases

	llamadas = []
	exitos = []

	def _fake_extract(_transport, content):
		llamadas.append(len(content))
		if len(content) > 3000:
			raise runtime.TruncatedResponseError("corte en bucle")
		exitos.append(len(content))
		return [{"text": f"idea-{len(content)}"}]

	monkeypatch.setattr(annotation_phases, "_extract", _fake_extract)

	content = ("## 2026-09-01 — Usuario\n" + "contenido denso. " * 40 + "\n") * 12
	assert 8000 < len(content) < 10000  # tamaño real de un trozo de annotate
	ideas = annotation_phases.extract_resilient(None, content)

	assert len(llamadas) > 1  # hubo troceo
	assert all(size <= 3000 for size in exitos)  # las mitades cierran
	assert len(ideas) == len(exitos) > 1  # una idea por mitad completada


def test_extract_resilient_propaga_si_no_puede_reducir(monkeypatch):
	"""Por debajo del mínimo, el corte se propaga: el pase aborta sin tocar disco."""
	from red_pill.memento.agentic import annotation_phases

	def _siempre_corta(_transport, _content):
		raise runtime.TruncatedResponseError("corte en bucle")

	monkeypatch.setattr(annotation_phases, "_extract", _siempre_corta)

	with pytest.raises(runtime.TruncatedResponseError):
		annotation_phases.extract_resilient(None, "x" * 5000, min_chars=1200)


def test_prompt_que_no_cabe_falla_antes_de_llamar(monkeypatch):
	"""2026-11-27: el tope de prompt sale del contexto del modelo.

	Si la unidad no cabe, se falla con `PromptTooLongError` ANTES de generar: el
	pase no puede anotar una fracción como si fuera el split entero (lo que hacía
	el recorte silencioso a 20.000 chars), y no se gasta una generación que ya se
	sabe inválida.
	"""
	monkeypatch.setattr(runtime, "_prompt_char_cap", lambda _mt: 100)

	def _no_llm(*a, **k):
		pytest.fail("no debió llamar al LLM")

	monkeypatch.setattr(runtime, "_client", _no_llm)

	with pytest.raises(runtime.PromptTooLongError):
		runtime.http_transport("system", "x" * 500, max_tokens=2048)


def test_annotate_max_tokens_usa_el_modelo_fijado_por_el_job(monkeypatch):
	"""El presupuesto se calcula con el contexto del modelo que sirve la task.

	Antes resolvía sólo la task: un job que fija otro perfil (A/B de contexto)
	calculaba el hueco con el n_ctx del titular.
	"""
	from red_pill.core import model_runtime as mr

	class _Resolved:
		max_tokens = 2048

		def __init__(self, n_ctx):
			self.n_ctx = n_ctx

	seen = {}

	def _resolve(selector):
		seen.update(selector)
		return _Resolved(16384 if selector.get("model") == "k2_ctx16" else 10240)

	monkeypatch.setattr(mr, "resolve", _resolve)
	monkeypatch.setenv("RP_LLM_MODEL", "k2_ctx16")

	assert runtime.annotate_max_tokens(chars=20000) > 2048
	assert seen.get("model") == "k2_ctx16"


def test_served_engine_usa_el_modelo_fijado_antes_de_la_primera_respuesta(monkeypatch):
	"""Un juez fijado no se sella como el default del daemon en arranque frío.

	2026-11-27: con el daemon descargado, `/v1/models` devuelve `granite_4_2_8b`;
	el contrato del parcial y el `_meta` se sellaban con granite aunque el juez
	fuera K2, y la reanudación reseteaba el parcial en cada intento.
	"""
	monkeypatch.setattr(runtime, "_LAST_SERVED", None, raising=False)
	monkeypatch.setattr(runtime, "engine_id", lambda: "granite_4_2_8b")
	monkeypatch.setenv("RP_LLM_MODEL", "k2_horizon_7b")

	assert runtime.served_engine() == "k2_horizon_7b"


def test_combined_prompt_arranca_con_presupuesto_mayor(monkeypatch):
	"""La fusión work+social pide más salida: su suelo es 3.072 (AD-147).

	Con el suelo de la task (2.048) el primer intento se cortaba y obligaba a un
	reintento casi siempre; el combinado necesita ~1.300-2.600 tokens.
	"""
	from red_pill.core import model_runtime as mr

	class _Resolved:
		max_tokens = 2048
		n_ctx = 10240

	monkeypatch.setattr(mr, "resolve", lambda _selector: _Resolved())
	monkeypatch.setattr(runtime, "single_call_enabled", lambda: True)
	monkeypatch.setattr(runtime, "annotate_chunk_chars", lambda: 8000)

	assert runtime.annotate_max_tokens(chars=6658) == 3072


def test_ideas_or_raise_distingue_array_vacio_de_respuesta_ilegible():
	"""`[]` explícito = "nada relevante"; sin array = fallo de parseo.

	Antes ambos caían en `[]` y la sesión se sellaba con 0 notas idéntica a una
	anotación rota (1-dic)."""
	from red_pill.memento.agentic import annotation_phases

	assert annotation_phases._ideas_or_raise("[]", "p") == []
	assert annotation_phases._ideas_or_raise('{"text": "una idea"}', "p") == [{"text": "una idea"}]
	with pytest.raises(ValueError, match="sin array"):
		annotation_phases._ideas_or_raise("no puedo anotar esto", "p")
	with pytest.raises(runtime.TruncatedResponseError):
		annotation_phases._ideas_or_raise('{"text": "cortado sin cerrar', "p")


def test_array_completo_con_llave_suelta_en_una_nota_no_es_un_corte():
	"""2-dic (noche 2 de T-03): el heurístico de llaves miraba dentro de las cadenas.

	Medido en `e87060c6`: un array de 9 ideas, `finish_reason=stop`, se tiraba
	como "truncado" porque una nota citaba un `{` suelto (código / JSON de
	ejemplo). El troceo de rescate no lo arregla: el `{` sigue ahí. Sobre una
	respuesta que parsea, manda `last_truncated()`, no el contador.
	"""
	from red_pill.memento.agentic import annotation_phases

	raw = json.dumps(
		[
			{"text": "Joan dejó un `{` suelto citando un fragmento de código", "significance": 0.8},
			{"text": "otra idea limpia", "significance": 0.7},
		],
		ensure_ascii=False,
	)
	assert annotation_phases._unclosed_json_object(raw) is True  # el heurístico se engaña
	ideas = annotation_phases._ideas_or_raise(raw, "p")

	assert len(ideas) == 2


def test_objeto_suelto_valido_con_llave_dentro_se_acepta():
	"""El objeto suelto de K2 sigue entrando: una fila válida sin envolver."""
	from red_pill.memento.agentic import annotation_phases

	ideas = annotation_phases._ideas_or_raise('{"text": "idea con un { y un } dentro"}', "p")

	assert len(ideas) == 1
	assert ideas[0]["text"].startswith("idea con un {")


def test_objeto_ilegible_es_forma_invalida_y_dice_donde_falla():
	"""Comilla sin escapar = JSON cerrado pero roto: `MalformedResponseError`.

	Antes moría como `ValueError` genérico y, al no ser `TruncatedResponseError`,
	`extract_resilient` no lo mediaba: la hoja entera caía sin reintento
	(`dccd5137`). El mensaje lleva la posición del defecto para que la herida lo
	cuente sin guardar la respuesta entera.
	"""
	from red_pill.memento.agentic import annotation_phases

	raw = '{"text": "Joan dijo "esto" sin escapar", "significance": 0.8}'

	with pytest.raises(runtime.MalformedResponseError, match="Defecto:.*columna"):
		annotation_phases._ideas_or_raise(raw, "p")
	# Compatibilidad: quien capturaba ValueError sigue capturándolo.
	assert issubclass(runtime.MalformedResponseError, ValueError)


def test_extract_resilient_trocea_tambien_si_la_forma_es_invalida(monkeypatch):
	"""La forma inválida entra por la misma puerta que el corte (2-dic)."""
	from red_pill.memento.agentic import annotation_phases

	exitos = []

	def _fake_extract(_transport, content):
		if len(content) > 3000:
			raise runtime.MalformedResponseError("objeto con comilla sin escapar")
		exitos.append(len(content))
		return [{"text": f"idea-{len(content)}"}]

	monkeypatch.setattr(annotation_phases, "_extract", _fake_extract)

	content = ("## 2026-09-01 — Usuario\n" + "contenido denso. " * 40 + "\n") * 12
	ideas = annotation_phases.extract_resilient(None, content)

	assert exitos and all(size <= 3000 for size in exitos)
	assert len(ideas) == len(exitos) > 1


def test_forma_invalida_por_debajo_del_minimo_se_propaga(monkeypatch):
	"""Sin margen para trocear, no se acepta basura: la herida sube."""
	from red_pill.memento.agentic import annotation_phases

	def _siempre_roto(_transport, _content):
		raise runtime.MalformedResponseError("objeto roto")

	monkeypatch.setattr(annotation_phases, "_extract", _siempre_roto)

	with pytest.raises(runtime.MalformedResponseError):
		annotation_phases.extract_resilient(None, "x" * 5000, min_chars=1200)


def test_array_valido_con_corchete_dentro_de_una_nota_no_es_un_corte(monkeypatch):
	"""15-dic (`ddf62`): el contador de corchetes no miraba las cadenas.

	Una nota citaba el regex `` `[CORO]` `` y `` `[CORO` ``; `unclosed_json_array`
	veía más `[` que `]` y convertía un array JSON válido en
	`TruncatedResponseError`. Se parsea con `raw_decode` y el conteo ignora las
	cadenas (también escapes y corchetes anidados).
	"""
	from red_pill.memento.agentic import annotation_phases

	monkeypatch.setattr(runtime, "_LAST_TRUNCATED", False, raising=False)
	raw = json.dumps(
		[
			{
				"text": 'Joan corrigió el regex al sobre real `[CORO]`: ahora cuenta `[CORO`, `CORO notify` y "literal [ abierto"',
				"significance": 0.5,
			},
			{"text": "otra idea limpia", "significance": 0.4},
		],
		ensure_ascii=False,
	)
	assert runtime._extract_json_array(raw) == json.loads(raw)
	assert runtime.unclosed_json_array(raw) is False
	ideas = annotation_phases._ideas_or_raise(raw, "p")
	assert len(ideas) == 2
	# Un corte real sigue detectándose.
	assert runtime.unclosed_json_array('```json\n[{"text": "se cor') is True


def test_detector_bucle_repeticion_reconoce_la_salida_repetida():
	from red_pill.memento.agentic import runtime

	idea = {"text": "Joan me pidió un inventario de bucles", "significance": 0.6}
	raw = "```json\n[" + ",\n".join(json.dumps(idea, ensure_ascii=False) for _ in range(39))

	assert runtime._looks_like_repetition_loop(raw) is True
	variado = json.dumps([{"text": f"idea {i}", "significance": 0.5} for i in range(6)], ensure_ascii=False)
	assert runtime._looks_like_repetition_loop(variado) is False


def test_http_transport_reintenta_bucle_con_mas_temperatura(monkeypatch):
	"""La salida repetida que no rompe el 0,3 se reintenta más caliente (`da48c786`)."""
	import red_pill.config as cfg
	from red_pill.core.inference_client import InferenceResponse
	from red_pill.memento.agentic import runtime

	monkeypatch.setenv("RP_LLM_TASK", "annotate")
	monkeypatch.setattr("red_pill.core.task_models.resolve_task_conduct", lambda task: {"profile": "granite_4_2_8b", "temperature": 0.1, "max_tokens": 1024, "thinking": "off"})
	monkeypatch.setattr(cfg, "MEMENTO_ANNOTATE_REPEAT_PENALTY", 1.1)
	monkeypatch.setattr(runtime, "_LAST_SERVED", None, raising=False)
	repeticion = "```json\n[" + ",\n".join(
		json.dumps({"text": "misma idea", "significance": 0.6}) for _ in range(39)
	)
	valido = '[{"text": "idea única", "significance": 0.6}]'

	def resp(finish, text):
		return InferenceResponse({"model": "k2", "choices": [{"finish_reason": finish, "message": {"content": text}}]})

	respuestas = [resp("length", repeticion), resp("length", repeticion), resp("stop", valido)]
	payloads: list[dict] = []

	class FakeClient:
		def chat(self, messages, *, model, **params):
			payloads.append(dict(params, model=model, messages=messages))
			return respuestas.pop(0)

	monkeypatch.setattr(runtime, "_client", lambda timeout=180.0: FakeClient())
	out = runtime.http_transport("sys", "user", 2048)

	assert out == valido
	assert runtime.last_truncated() is False
	assert [p["temperature"] for p in payloads] == [0.1, 0.3, 0.5]
	assert payloads[2]["repeat_penalty"] > 1.1
