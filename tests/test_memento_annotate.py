"""Etapa annotate (MEM-006): dedup P1-A, gate de calidad, routing dual y writer."""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

from red_pill.memento.agentic import (
	ANNOTATE_SOCIAL_SYSTEM,
	ANNOTATE_WORK_SYSTEM,
	DUAL_SCORE_SYSTEM,
	annotate_session,
	dedup_annotations,
	quality_flags,
	runtime,
)


def _idea(title, text, sig, theme="t"):
	return {"title": title, "text": text, "significance": sig, "emotion": "cyan", "intensity": 0.6, "theme": theme, "relics": []}


def _load_annotate_script():
	import importlib.util

	spec = importlib.util.spec_from_file_location("memento_annotate_script", Path("scripts/memento_annotate.py"))
	mod = importlib.util.module_from_spec(spec)
	assert spec.loader is not None
	spec.loader.exec_module(mod)
	return mod


def test_stale_engine_reanota_solo_sesiones_de_otro_motor(tmp_path, monkeypatch):
	"""`--stale-engine`: la frescura por prompt_version ignora el motor que anotó;
	con el flag, las sesiones anotadas por OTRO motor cuentan como stale."""
	mod = _load_annotate_script()
	root = tmp_path / "memento_root"
	for sid, engine in (("s1", "tiny_aya_water"), ("s2", "granite_8b")):
		d = root / "2026-09" / "opencode" / sid
		(d / "memento").mkdir(parents=True)
		(d / "memento" / "index.md").write_text("# idx", encoding="utf-8")
		(d / "annotate").mkdir()
		(d / "annotate" / "001-note.md").write_text("---\n---\nnota", encoding="utf-8")
		(d / "annotate" / "_meta.json").write_text(
			json.dumps(
				{
					"annotate_prompt_version": mod.annotate_prompt_version(),
					"engine": engine,
					"notas": 1,
					"annotated_at": "2026-01-01T00:00:00Z",
				}
			),
			encoding="utf-8",
		)
	monkeypatch.setattr(mod, "_current_engine", lambda: "granite_8b")

	assert mod.pending(root) == []
	assert mod.pending(root, stale_engine=True) == ["2026-09/opencode/s1"]
	stats = mod.status(root)
	assert stats["anotadas"] == 2
	assert stats["stale_engine"] == 1


def _fake_transport():
	def transport(system, user, max_tokens):
		if system == ANNOTATE_WORK_SYSTEM:
			return json.dumps(
				[
					_idea("Fix del endpoint", "Joan me pide arreglar el endpoint de auth; le explico el fix y lo despliego.", 0.9, "endpoint"),
					_idea("Ruido", "Hablamos del tiempo y de nada más.", 0.2, "smalltalk"),
				]
			)
		if system == ANNOTATE_SOCIAL_SYSTEM:
			return json.dumps(
				[
					_idea("Fix del endpoint (dup)", "Joan me pide arreglar el endpoint de auth; le explico el fix y lo despliego.", 0.85, "endpoint"),
					_idea("Samantha opina", "Samantha propone una idea sobre el vínculo y el cuidado.", 0.8, "vinculo"),
				]
			)
		if system == DUAL_SCORE_SYSTEM:
			return json.dumps(
				[
					{"i": 0, "work_score": 0.9, "social_score": 0.1},
					{"i": 1, "work_score": 0.3, "social_score": 0.7},
					{"i": 2, "work_score": 0.2, "social_score": 0.2},
				]
			)
		return "[]"

	return transport


def _tree(tmp_path: Path) -> str:
	dir_rel = "2026-09/opencode/s1"
	splits = tmp_path / dir_rel / "memento"
	splits.mkdir(parents=True)
	(splits / "001-split.md").write_text("> [!ref] memento/index.md#l1-20\nJoan me pide arreglar el endpoint.\n", encoding="utf-8")
	return dir_rel


def test_quality_flags_detecta_genero_identidad_voz():
	assert "gender" in quality_flags("Joan me dijo, cansada, que paraba.")
	assert "identity" in quality_flags("Samantha propone una idea.")
	assert "voice" in quality_flags("Aleth ha implementado el protocolo.")
	assert "voice" in quality_flags("Se creó la rama y se generó el PR.")
	assert "voice" in quality_flags("Aleth creó un branch para aislar cambios.")
	assert quality_flags("Joan me pide el fix y le explico el plan.") == []
	assert quality_flags("Creé la rama y generé el PR #37.") == []


def test_extract_tolera_relics_int(monkeypatch):
	from red_pill.memento.agentic import annotate

	def transport(system, user, max_tokens):
		if system == ANNOTATE_WORK_SYSTEM:
			return json.dumps(["texto suelto sin objeto", {"title": "T", "text": "Joan me pide algo.", "significance": 0.9, "relics": 3}])
		return "[]"

	ideas = annotate._extract(transport, "fragmento")
	assert len(ideas) == 1
	assert ideas[0]["relics"] == []


def test_dedup_annotations_colapsa_exactos_y_near_dups():
	items = [
		{"title": "Fix", "text": "Joan me pide arreglar el endpoint de auth y le explico el fix completo.", "significance": 0.9, "flags": []},
		{"title": "Fix dup", "text": "Joan me pide arreglar el endpoint de auth y le explico el fix completo.", "significance": 0.8, "flags": []},
		{"title": "Otra", "text": "Hablamos del tiempo y de nada más.", "significance": 0.2, "flags": []},
	]
	kept = dedup_annotations(items)
	assert len(kept) == 2
	assert kept[0]["significance"] == 0.9


def test_annotate_fija_su_propio_contrato(tmp_path, monkeypatch):
	"""2026-09-24: annotate fija `task=annotate` en cada llamada (el carril
	refine/distill era un apaño) y restaura el env al salir."""
	import os as _os

	monkeypatch.setattr(runtime, "engine_id", lambda *a, **k: "test-engine")
	monkeypatch.setenv("RP_LLM_TASK", "refine")
	seen = []

	def transport(system, user, max_tokens):
		seen.append(_os.environ.get("RP_LLM_TASK"))
		return _fake_transport()(system, user, max_tokens)

	dir_rel = _tree(tmp_path)
	annotate_session(tmp_path, dir_rel, "opencode:s1", "opencode", transport)
	assert seen and all(t == "annotate" for t in seen)
	assert _os.environ.get("RP_LLM_TASK") == "refine"


def test_annotate_session_escribe_con_rutas_y_gate(tmp_path, monkeypatch):
	monkeypatch.setattr(runtime, "engine_id", lambda *a, **k: "test-engine")
	dir_rel = _tree(tmp_path)
	max_sig = annotate_session(tmp_path, dir_rel, "opencode:s1", "opencode", _fake_transport())
	assert max_sig == 0.9
	files = sorted((tmp_path / dir_rel / "annotate").glob("*.md"))
	assert len(files) == 3  # dedup colapsa el gemelo exacto
	by_route = {}
	for f in files:
		txt = f.read_text(encoding="utf-8")
		# El frontmatter se parsea como YAML (los escalares van citados desde
		# AD-151: un `re` sobre el texto crudo confunde comillas con contenido).
		fm = yaml.safe_load(txt.split("---")[1]) or {}
		body = txt.split("---", 2)[2].strip()
		by_route[fm["dual_route"]] = (fm, body)
	assert "work" in by_route
	fm, body = by_route["work"]
	assert float(fm["work_score"]) == 0.9
	assert fm["prompt_version"]
	assert fm["source_lines"]  # obligatorio para el ascenso (regresión 2026-09-23)
	assert "Joan me pide arreglar el endpoint" in body
	assert by_route["none"][0]["quality_flags"] != []  # Samantha → identity → sin ruta
	meta = json.loads((tmp_path / dir_rel / "annotate" / "_meta.json").read_text(encoding="utf-8"))
	assert meta["notas"] == 3
	assert meta["routes"] == {"work": 1, "social": 0, "none": 2}
	assert meta["flags"].get("identity") == 1
	assert meta["annotate_prompt_version"]
	assert meta["annotated_at"]
	assert meta["identity_bio_source"] in ("config", "template") or str(meta["identity_bio_source"]).startswith("override:")
	record = json.loads((tmp_path / dir_rel / "_session.json").read_text(encoding="utf-8"))
	assert record["stages"]["annotate"]["notas"] == 3
	assert record["updated_at"]


class _FakeMM:
	def __init__(self):
		self.calls = []

	def add_memory(self, **kw):
		self.calls.append(kw)
		return kw.get("point_id") or "pid"


class _FakeReg:
	def upsert(self, *a, **k):
		return None


def test_prompt_fingerprints_estables(monkeypatch):
	"""PROMPT-001 F1: la firma es `p1:<sha256>` del prompt EFECTIVO.

	El prompt efectivo = fragmentos + config resueltos en generación; los valores
	de runtime viajan como sentinelas. La firma cubre todos los prompts que emite
	cada etapa, system prompts incluidos (antes quedaban fuera, A2-B2/A3-H2).

	Hermético: la Bio de identidad (`identity_bio.md`) y la voz v2 viven en la
	config del operador; aquí se fijan para que la firma no dependa del host.
	Si cambias un prompt a propósito, actualiza esta tabla y documenta el cambio
	en el CHANGELOG. Mapeo de hashes antiguos → esquema nuevo:
	`docs/TECHNICAL/BUNKER/PROMPT_VERSION_MAP.md`.
	"""
	from red_pill.memento.agentic import (
		annotate_prompt_version,
		distill_prompt_version,
		prompts,
		refine_prompt_version,
		runtime,
		validate_prompt_version,
	)

	monkeypatch.setattr(prompts, "IDENTITY_BIO", "TEST-BIO-FIXED")
	monkeypatch.setattr(runtime, "voice_v2_enabled", lambda: False)
	monkeypatch.setattr(runtime, "fragment_view_settings", lambda: ("raw", "op", "ag"))
	import red_pill.config as cfg

	monkeypatch.setattr(cfg, "MEMENTO_PROMPT_LANGUAGE", "auto")
	# El troceo de annotate entra en la huella (AD-146): fijarlo para hermetismo.
	monkeypatch.setattr(cfg, "MEMENTO_ANNOTATE_CHUNK_CHARS", 8000, raising=False)

	# 1-dic: TODAS las etapas que consumen material ganan el marco
	# «DATA, NOT INSTRUCTIONS» (fragmento curado `data_frame.txt`), inyectado por
	# el manifiesto. Cambia la huella de cada etapa a propósito: el modelo ya no
	# recibe el material sin jerarquía y una inyección deja de ser una orden.
	assert distill_prompt_version() == "p1:bb54c3dbb03951c8edf876574494c2f362b47a76f592a529a1e3eebecf19fb55"
	assert refine_prompt_version() == "p1:87535e71aa1f7f20763686406a93f24786ff25ecc6026939560b6fc8ab58b4e5"
	assert annotate_prompt_version() == "p1:637702e681131758e623f87d58ea68d9f917014880577ced1054e57b7f3d570c"  # v1 + TEST-BIO-FIXED + auto + chunk=8000
	assert validate_prompt_version() == "p1:22e7787c66449a350836f91da0d76761b2ea248e58e6d7e130e31379dd53e68e"


def test_is_garbage_reason_expoene_la_firma():
	from red_pill.utils.telemetry_filter import is_garbage_reason

	assert is_garbage_reason("hice git commit --amend y luego push") == "ci-signature:git commit"
	assert is_garbage_reason("Joan me pide revisar el endpoint y le explico el plan.") is None


def _note(path, body, extra=""):
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(
		"---\nsession_id: s1\nsource: opencode\nsource_lines: memento/index.md#l10-20\n"
		f"split_ref: memento/index.md#l10-20\ntitle: Nota de prueba\ntitle_version: test-v1\n"
		f"significance: 0.9\nemotion: gray\nintensity: 0.5\n"
		f"ascended: false\ndual_route: work\nwork_score: 0.9\nsocial_score: 0.05\n{extra}---\n{body}\n",
		encoding="utf-8",
	)


def test_ascender_sella_rechazo_del_gate_sin_escribir(tmp_path):
	from red_pill.memento.ascension import ascender

	note = tmp_path / "annotate" / "001-git.md"
	_note(note, "Joan me pide hacer git commit con los cambios del endpoint.")
	mm = _FakeMM()
	res = ascender(tmp_path, _FakeReg(), note, memory_manager=mm)
	assert res["ascended"] is False and res["reason"] == "gate_rejected"
	assert mm.calls == []  # no se intentó escribir
	txt = note.read_text(encoding="utf-8")
	assert "validator_approved: false" in txt
	assert "validator: is_garbage" in txt
	assert "machine-noise" in txt


def test_ascender_validadora_usa_bypass_y_sella_engrama(tmp_path):
	from red_pill.memento.ascension import ascender

	note = tmp_path / "annotate" / "002-ok.md"
	_note(note, "Joan me pide hacer git commit con los cambios del endpoint.", extra="validator_approved: true\nvalidator: granite_8b\n")
	mm = _FakeMM()
	res = ascender(tmp_path, _FakeReg(), note, memory_manager=mm)
	assert res["ascended"] is True
	assert mm.calls[0]["content_verified"] is True
	assert mm.calls[0]["metadata"]["content_verified"] is True
	assert mm.calls[0]["metadata"]["ascended_by"] == "validated"


def test_validate_notes_aprueba_y_rechaza(tmp_path, monkeypatch):
	from red_pill.memento.agentic import validate
	from red_pill.memento.agentic.validate import pending_validations, validate_notes

	monkeypatch.setattr(validate.runtime, "engine_id", lambda *a, **k: "test-engine")
	good = tmp_path / "annotate" / "001-ok.md"
	bad = tmp_path / "annotate" / "002-no.md"
	_note(good, "Joan me pide hacer git commit con los cambios del endpoint.")
	_note(bad, "collected 5 items / 2 errors")

	def transport(system, user, max_tokens):
		return json.dumps(
			[
				{"i": 0, "approved": True, "reason": "narración con comando citado"},
				{"i": 1, "approved": False, "reason": "salida cruda de tests"},
			]
		)

	pend = pending_validations(tmp_path)
	assert len(pend) == 2
	stats = validate_notes(transport, pend)
	assert stats == {"pending": 2, "approved": 1, "rejected": 1, "sin_respuesta": 0, "heuristic_rejected": 0}
	txt_good = good.read_text(encoding="utf-8")
	assert "validator_approved: true" in txt_good
	assert "validator: test-engine" in txt_good
	assert "validator_prompt_version:" in txt_good
	assert "validator_approved: false" in bad.read_text(encoding="utf-8")
	assert pending_validations(tmp_path) == []


def test_validate_notes_rechaza_volcado_evidente_sin_llm(tmp_path):
	from red_pill.memento.agentic.validate import pending_validations, validate_notes

	note = tmp_path / "annotate" / "001-stash.md"
	_note(note, "The user asks about pending commits. Let me check the git status. Todo limpio.")
	pend = pending_validations(tmp_path)
	assert len(pend) == 1

	def transport(system, user, max_tokens):
		raise AssertionError("el pre-check determinista no debe llamar al LLM")

	stats = validate_notes(transport, pend)
	assert stats["heuristic_rejected"] == 1 and stats["rejected"] == 1
	txt = note.read_text(encoding="utf-8")
	assert "validator: raw-dump-heuristic" in txt
	assert "validator_approved: false" in txt


def test_ascender_acepta_anotacion_con_source_lines(tmp_path):
	"""Regresión (incidente 2026-09-23): las notas annotate deben escribir
	`source_lines` (= split_ref); sin él `ascender` devolvía missing_key y el
	borrado legacy dejaba las sesiones sin engramas."""
	from red_pill.memento.ascension import ascender

	note = tmp_path / "annotate" / "002-filtro-de-empatia.md"
	note.parent.mkdir(parents=True)
	note.write_text(
		"---\nsession_id: s1\nsource: opencode\nsource_lines: memento/index.md#l10-20\n"
		"split_ref: memento/index.md#l10-20\ntitle: Filtro de empatía\ntitle_version: test-v1\n"
		"significance: 0.9\nemotion: gray\nintensity: 0.5\n"
		"ascended: false\ndual_route: work\nwork_score: 0.9\nsocial_score: 0.05\n---\nJoan me pide el fix y le explico.\n",
		encoding="utf-8",
	)
	mm = _FakeMM()
	res = ascender(tmp_path, _FakeReg(), note, memory_manager=mm)
	assert res["ascended"] is True
	assert res["collection"] == "work_memories"
	assert mm.calls[0]["metadata"]["dual_route"] == "work"
	assert mm.calls[0]["metadata"]["source_lines"] == "memento/index.md#l10-20"


def test_session_record_fusiona_etapas(tmp_path):
	from red_pill.memento.record import bump_session_record, read_session_record, update_session_record

	dir_rel = "2026-09/opencode/s1"
	(tmp_path / dir_rel).mkdir(parents=True)
	update_session_record(tmp_path, dir_rel, "distill", {"sections": 2})
	update_session_record(tmp_path, dir_rel, "annotate", {"notas": 5})
	bump_session_record(tmp_path, dir_rel, "ascend", {"ascendidos": 3})
	bump_session_record(tmp_path, dir_rel, "ascend", {"ascendidos": 2})
	record = read_session_record(tmp_path, dir_rel)
	assert record["stages"]["distill"]["sections"] == 2
	assert record["stages"]["annotate"]["notas"] == 5
	assert record["stages"]["ascend"]["ascendidos"] == 5
	assert record["updated_at"]


def test_score_dual_reintenta_faltantes(monkeypatch):
	from red_pill.memento.agentic import annotate

	anns = [{"text": f"nota {i}"} for i in range(4)]
	calls = {"n": 0}

	def transport(system, user, max_tokens):
		calls["n"] += 1
		if calls["n"] == 1:
			return json.dumps([{"i": 0, "work_score": 0.9, "social_score": 0.1}])
		pending_n = sum(1 for a in anns if "work_score" not in a)
		return json.dumps([{"i": i, "work_score": 0.8, "social_score": 0.1} for i in range(pending_n)])

	annotate._score_dual(transport, anns)
	assert all("work_score" in a for a in anns)
	assert calls["n"] == 2


def test_rewrite_voice_notes_reescribe_no_primera_persona(monkeypatch):
	from red_pill.memento.agentic import annotate

	anns = [
		{"text": "Se creó la rama y se generó el PR.", "flags": ["voice"]},
		{"text": "Joan me pide el fix y le explico el plan.", "flags": []},
	]
	calls = {"n": 0}

	def transport(system, user, max_tokens):
		calls["n"] += 1
		return json.dumps([{"i": 0, "text": "Creé la rama y generé el PR #37."}])

	rewritten = annotate.rewrite_voice_notes(transport, anns)
	assert rewritten == 1
	assert anns[0]["text"].startswith("Creé la rama")
	assert calls["n"] == 1


def test_rewrite_voice_notes_reintenta_hasta_cubrir(monkeypatch):
	from red_pill.memento.agentic import annotate

	anns = [{"text": f"Se implementó la tarea {i} en el sistema.", "flags": []} for i in range(3)]

	def transport(system, user, max_tokens):
		idx = [int(m) for m in re.findall(r"^\[(\d+)\]", user, re.M)]
		if len(idx) > 1:
			idx = idx[:-1]
		return json.dumps([{"i": i, "text": f"Implementé la tarea {i} en el sistema."} for i in idx])

	rewritten = annotate.rewrite_voice_notes(transport, anns)
	assert all(annotate.is_first_person(a["text"]) for a in anns)
	assert rewritten == 3


def test_is_first_person():
	from red_pill.memento.agentic import is_first_person

	assert is_first_person("Joan me pide algo y le explico.")
	assert is_first_person("Creé la rama y generé el PR.")
	assert not is_first_person("Se creó la rama y se generó el PR.")


def test_identity_bio_precedencia_env(tmp_path, monkeypatch):
	from red_pill.memento.agentic import prompts

	bio = tmp_path / "bio.md"
	bio.write_text("BIO DE PRUEBA", encoding="utf-8")
	monkeypatch.setenv("RP_IDENTITY_BIO", str(bio))
	assert prompts._load_identity_bio() == "BIO DE PRUEBA"
	assert prompts._identity_bio_with_source()[1].startswith("override:")
	monkeypatch.delenv("RP_IDENTITY_BIO")
	# Sin override: config del operador o plantilla neutra (nunca vacío).
	assert prompts._identity_bio_with_source()[1] in ("config", "template")
	assert "IDENTIDAD" in prompts._load_identity_bio()


def test_candidate_category_prefiere_dual_route():
	from red_pill.memento.ascension import _candidate_category

	assert _candidate_category({"dual_route": "work"}, "contenido personal y emocional") == "work"
	assert _candidate_category({"dual_route": "social"}, "código y tests") == "social"


def test_ascender_dual_route_none_no_asciende(tmp_path):
	from red_pill.memento.ascension import ascender

	refine = tmp_path / "refine" / "001-x.md"
	refine.parent.mkdir(parents=True)
	refine.write_text(
		"---\nsession_id: s1\nsource: opencode\nsource_lines: memento/index.md#l1-10\n"
		"significance: 0.9\nemotion: gray\nintensity: 0.5\nascended: false\ndual_route: none\n---\nNota sin ruta.\n",
		encoding="utf-8",
	)
	res = ascender(tmp_path, None, refine)
	assert res == {"ascended": False, "reason": "dual_route_none"}


def test_annotate_preserva_sello_ascended_yaml_bool(tmp_path, monkeypatch):
	"""Bug 2026-10-03: `pfm.get("ascended") == "true"` nunca casaba con el bool
	que devuelve yaml.safe_load → la re-anotación perdía el sello. Ahora se
	conserva si el stem no cambió (ascender es upsert idempotente por point id)."""
	monkeypatch.setattr(runtime, "engine_id", lambda *a, **k: "test-engine")
	dir_rel = _tree(tmp_path)
	annotate_dir = tmp_path / dir_rel / "annotate"
	annotate_dir.mkdir(parents=True, exist_ok=True)
	(annotate_dir / "001-fix-del-endpoint.md").write_text(
		"---\nsession_id: opencode:s1\nsource_lines: memento/index.md#l1-20\n"
		"ascended: true\nascended_at: 2026-09-17T00:00:00Z\nascended_to: work_memories\n"
		"ascended_point_id: P-123\n---\nnota previa\n",
		encoding="utf-8",
	)
	annotate_session(tmp_path, dir_rel, "opencode:s1", "opencode", _fake_transport())
	text = (annotate_dir / "001-fix-del-endpoint.md").read_text(encoding="utf-8")
	# El frontmatter se lee como YAML: desde AD-151 los escalares van citados.
	fm = yaml.safe_load(text.split("---")[1])
	assert fm["ascended"] is True
	assert fm["ascended_point_id"] == "P-123"


def _load_ascend_script():
	import importlib.util

	spec = importlib.util.spec_from_file_location("memento_ascend_script", Path("scripts/memento_ascend.py"))
	mod = importlib.util.module_from_spec(spec)
	assert spec.loader is not None
	spec.loader.exec_module(mod)
	return mod


def test_ascend_script_ignora_notas_ya_ascendidas(tmp_path):
	"""Bug 2026-10-03: `_ascendable_sessions` comparaba `== "true"` y colaba notas
	ya ascendidas (contadores inflados y trabajo redundante). Con el bool real se
	excluyen."""
	mod = _load_ascend_script()
	root = tmp_path / "memento_root"
	nota = root / "2026-09" / "opencode" / "s1" / "annotate"
	nota.mkdir(parents=True)
	(nota / "001-nota.md").write_text(
		"---\nsession_id: opencode:s1\ndual_route: work\nwork_score: 0.9\nsocial_score: 0.1\nsignificance: 0.9\nascended: true\n---\ncuerpo\n",
		encoding="utf-8",
	)
	assert mod._ascendable_sessions(root) == {}


import pytest as _pytest  # noqa: E402


@_pytest.fixture(autouse=True)
def _pin_instance_identity(monkeypatch):
	"""Fija la identidad del puesto en los tests de memento (los nombres propios
	son datos de test acordados con el Operador; no afectan a la identidad real)."""
	import red_pill.config as cfg

	c = cfg.get_config()
	monkeypatch.setattr(c, "MEMENTO_AGENT_LABEL", "Aleth", raising=False)
	monkeypatch.setattr(c, "MEMENTO_OPERATOR_LABEL", "Joan", raising=False)


def test_ascender_rechaza_anotacion_sin_titulo_sellado(tmp_path):
	"""AD-148: una nota de annotate sin `title_version` no asciende."""
	from red_pill.memento.ascension import ascender

	note = tmp_path / "annotate" / "003-sin-titulo.md"
	note.parent.mkdir(parents=True)
	note.write_text(
		"---\nsession_id: s1\nsource: opencode\nsource_lines: memento/index.md#l10-20\n"
		"split_ref: memento/index.md#l10-20\ntitle: provisional\ntitle_version: ''\n"
		"significance: 0.9\nemotion: gray\nintensity: 0.5\n"
		"ascended: false\ndual_route: work\nwork_score: 0.9\nsocial_score: 0.05\n---\nJoan me pide el fix.\n",
		encoding="utf-8",
	)
	res = ascender(tmp_path, _FakeReg(), note, memory_manager=_FakeMM())
	assert res == {"ascended": False, "reason": "no_title"}
