"""MECH-001 (b): frescura por contenido, no solo por versión de prompt.

Un turno añadido al final de una sesión ya anotada NO puede quedar "fresco"
(pérdida silenciosa del delta), y el `--target` no debe re-anotar lo que ya
está al día.
"""

from __future__ import annotations

import json

from red_pill.memento.agentic.annotate import session_input_hash
from red_pill.memento.agentic.runner import _annotate_fresh, pending_agentic


def _tree(tmp_path, texto: str = "Turno uno.\n"):
	dir_rel = "2026-11/opencode/s1"
	base = tmp_path / dir_rel
	(base / "memento").mkdir(parents=True)
	(base / "memento" / "index.md").write_text(f"---\nsession_id: s1\n---\n{texto}", encoding="utf-8")
	(base / "annotate").mkdir()
	return dir_rel, base


def _meta(base, *, version="p1:test", con_hash=True):
	dir_rel = "2026-11/opencode/s1"
	h, _src = session_input_hash(base.parents[2], dir_rel, [])
	data = {"annotate_prompt_version": version}
	if con_hash:
		data["input_hash"] = h
	(base / "annotate" / "_meta.json").write_text(json.dumps(data), encoding="utf-8")


def test_fresco_si_version_y_contenido_coinciden(tmp_path):
	dir_rel, base = _tree(tmp_path)
	_meta(base)
	assert _annotate_fresh(tmp_path, dir_rel, "p1:test") is True


def test_un_turno_nuevo_deja_de_estar_fresco(tmp_path):
	dir_rel, base = _tree(tmp_path)
	_meta(base)
	index = base / "memento" / "index.md"
	index.write_text(index.read_text(encoding="utf-8") + "Turno dos.\n", encoding="utf-8")
	assert _annotate_fresh(tmp_path, dir_rel, "p1:test") is False


def test_version_vieja_no_esta_fresca(tmp_path):
	dir_rel, base = _tree(tmp_path)
	_meta(base, version="p1:viejo")
	assert _annotate_fresh(tmp_path, dir_rel, "p1:test") is False


def test_sin_huella_mantiene_el_criterio_historico(tmp_path):
	"""Árboles anotados antes de la huella: no se re-anota el corpus entero."""
	dir_rel, base = _tree(tmp_path)
	_meta(base, con_hash=False)
	assert _annotate_fresh(tmp_path, dir_rel, "p1:test") is True


class _Reg:
	def __init__(self, entry):
		self.state = {"registry": {"opencode": {"s1": entry}}}

	def get(self, source, sid):
		return self.state["registry"].get(source, {}).get(sid)


def test_pending_marca_el_delta_como_annotate(tmp_path, monkeypatch):
	"""El delta de una sesión anotada entra a la cola como `annotate`, no `stale`."""
	import red_pill.config as cfg
	from red_pill.memento.agentic import runtime

	monkeypatch.setattr(cfg, "MEMENTO_ANNOTATE_FROM_RAW", True, raising=False)
	monkeypatch.setattr(runtime, "annotate_prompt_version", lambda: "p1:test")
	dir_rel, base = _tree(tmp_path)
	_meta(base)  # anotada con el contenido viejo
	index = base / "memento" / "index.md"
	nuevo = index.read_text(encoding="utf-8") + "Turno dos.\n"
	index.write_text(nuevo, encoding="utf-8")

	entry = {"dir": dir_rel, "agentic": {"hash": "viejo", "distill_hash": "viejo"}, "memento_hash": "nuevo"}
	pending = pending_agentic(_Reg(entry), root=tmp_path, phase="annotate")
	assert [(s, i, r) for s, i, r in pending] == [("opencode", "s1", "annotate")]


def test_pending_excluye_sesion_marcada_skip(tmp_path, monkeypatch):
	"""MEM-014: una sesión marcada `skip` no se destila ni se anota.

	El caso real: la corrida de banco entró al árbol antes de marcarse y el
	nocturno la habría destilado como conversación. El marcador manda aunque
	la sesión ya esté renderizada.
	"""
	from red_pill.chronicle_sources import policy

	dir_rel, _base = _tree(tmp_path)
	entry = {"dir": dir_rel, "agentic": {"hash": "viejo", "distill_hash": "viejo"}, "memento_hash": "nuevo"}
	monkeypatch.setattr(policy, "get_policy", lambda provider, sid, **kw: policy.Policy("dry-run", "skip"))
	assert pending_agentic(_Reg(entry), root=tmp_path) == []


def test_pending_no_incluye_lo_que_esta_al_dia(tmp_path, monkeypatch):
	import red_pill.config as cfg
	from red_pill.memento.agentic import runtime

	monkeypatch.setattr(cfg, "MEMENTO_ANNOTATE_FROM_RAW", True, raising=False)
	monkeypatch.setattr(runtime, "annotate_prompt_version", lambda: "p1:test")
	dir_rel, base = _tree(tmp_path)
	_meta(base)
	entry = {"dir": dir_rel, "agentic": {"hash": "igual", "distill_hash": "igual"}, "memento_hash": "igual"}
	assert pending_agentic(_Reg(entry), root=tmp_path, phase="annotate") == []


def test_fresh_target_salta_lo_no_pendiente_y_no_salta_titles():
	from scripts.memento_agentic import _fresh_target

	pending = [("opencode", "otra", "stale")]
	assert _fresh_target(pending, "opencode", "s1", "annotate") is True
	assert _fresh_target(pending, "opencode", "otra", "annotate") is False
	assert _fresh_target(pending, "opencode", "s1", "titles") is False
	# `--force` es explícito: re-procesa aunque no esté pendiente (una sesión
	# sin `agentic` quedaba "ok" sin tocar: 6 de 42 el 1-dic).
	assert _fresh_target(pending, "opencode", "s1", "annotate", force=True) is False


def test_delta_pending_detecta_solo_el_crecimiento(tmp_path):
	"""Sesión anotada + turno nuevo → delta (no re-destilar entera, D-13)."""
	from red_pill.memento.agentic.runner import annotate_delta_pending

	dir_rel, base = _tree(tmp_path)
	_meta(base)
	assert annotate_delta_pending(tmp_path, dir_rel, "p1:test") is False
	index = base / "memento" / "index.md"
	index.write_text(index.read_text(encoding="utf-8") + "Turno dos.\n", encoding="utf-8")
	assert annotate_delta_pending(tmp_path, dir_rel, "p1:test") is True
	assert annotate_delta_pending(tmp_path, dir_rel, "p1:otra") is False  # otra versión: no es delta


def test_drop_deltas_aparta_solo_la_que_crecio(tmp_path, monkeypatch):
	"""El pase sigue con el resto; la del delta se reintenta cuando haya SESSION-002."""
	from scripts.memento_agentic import _drop_deltas

	dir_rel, base = _tree(tmp_path)
	_meta(base)
	index = base / "memento" / "index.md"
	index.write_text(index.read_text(encoding="utf-8") + "Turno dos.\n", encoding="utf-8")
	reg = _Reg({"dir": dir_rel})

	pending = [("opencode", "s1", "annotate"), ("opencode", "s2", "stale")]
	kept, dropped = _drop_deltas(pending, reg, tmp_path, "p1:test")
	assert kept == [("opencode", "s2", "stale")]
	assert dropped == 1


def test_target_key_no_confunde_sesiones_del_mismo_dia():
	"""(1-dic) Los 6 `memory_queue` compartían `2026-10-23` como último segmento:
	el `--target` canonicalizaba al primero del dict y "procesaba" otra sesión ya
	anotada (exit 0, la pedida intacta)."""
	from scripts.memento_agentic import _resolve_target_key

	rows = {"mcp:pi:aaa-1:2026-10-23": {}, "mcp:pi:bbb-2:2026-10-23": {}}
	assert _resolve_target_key(rows, "memory_queue", "mcp:pi:bbb-2:2026-10-23") == "mcp:pi:bbb-2:2026-10-23"
	assert _resolve_target_key(rows, "memory_queue", "mcp:pi:ccc-3:2026-10-23") is None


def test_target_key_tolera_el_prefijo_de_fuente():
	from scripts.memento_agentic import _resolve_target_key

	assert _resolve_target_key({"ses_x": {}}, "opencode", "opencode:ses_x") == "ses_x"
	assert _resolve_target_key({"opencode:ses_x": {}}, "opencode", "ses_x") == "opencode:ses_x"


def test_fresh_target_no_confunde_otra_memoria_del_mismo_dia():
	"""(1-dic) Comparar por el último segmento hacía que `…:2026-10-23` casara
	entre sesiones distintas: el guard creía pendiente a la que no lo estaba."""
	from scripts.memento_agentic import _fresh_target

	pending = [("memory_queue", "mcp:pi:aaa-1:2026-10-23", "annotate")]
	assert _fresh_target(pending, "memory_queue", "mcp:pi:aaa-1:2026-10-23", "annotate") is False
	assert _fresh_target(pending, "memory_queue", "mcp:pi:bbb-2:2026-10-23", "annotate") is True


def _part(base, part_id="cycle-001/part-01", unit="0001-0001", **extra):
	destino = base / "annotate" / "_parts" / (part_id.replace("/", "__") + ".json")
	destino.parent.mkdir(parents=True, exist_ok=True)
	data = {"part": part_id, "units": [unit], "notas": 0, "engine": "k2", "prompt": "p1:test", "input_hash": "h"}
	data.update(extra)
	destino.write_text(json.dumps(data), encoding="utf-8")


def test_una_hoja_herida_no_deja_fresca_la_sesion(tmp_path):
	"""S-06: la `_meta` sana no tapa una hoja `degraded` (antes: invisible para el nocturno)."""
	dir_rel, base = _tree(tmp_path)
	_meta(base)
	_part(base, degraded=True, failed_units=["0001-0001"], tries={"0001-0001": 1})
	assert _annotate_fresh(tmp_path, dir_rel, "p1:test") is False


def test_una_hoja_en_cuarentena_declarada_sigue_fresca(tmp_path):
	"""Hueco declarado, no herida: el cierre lo admite y la sesión no vuelve a la cola."""
	dir_rel, base = _tree(tmp_path)
	_meta(base)
	_part(base, degraded=True, failed_units=["0001-0001"], quarantined={"0001-0001": {"reason": "techo de salida"}})
	assert _annotate_fresh(tmp_path, dir_rel, "p1:test") is True


def test_degraded_parts_da_los_intentos_sin_cuarentena(tmp_path):
	from red_pill.memento.cycles import degraded_parts

	dir_rel, base = _tree(tmp_path)
	_part(base, part_id="cycle-001/part-01", degraded=True, failed_units=["0001-0001"], tries={"0001-0001": 2})
	_part(base, part_id="cycle-001/part-02", degraded=True, failed_units=["0002-0002"], quarantined={"0002-0002": {"reason": "x"}})
	assert degraded_parts(tmp_path, dir_rel) == {"cycle-001/part-01": 2}
