"""AD-201 — relojes de actividad (`natural` / `operator` / `agent` / `system`)."""

import json
import sqlite3
import time

import pytest

from red_pill.core import activity_clocks as clocks

DAY = 86400.0


def _install_paths(monkeypatch, tmp_path):
	state = tmp_path / "activity_clocks.json"
	legacy = tmp_path / "olvido_active_days.json"
	monkeypatch.setattr(clocks, "_state_path", lambda: state)
	monkeypatch.setattr(clocks, "_legacy_operator_path", lambda: legacy)
	return state, legacy


def _days_back(n: int, now: float) -> list:
	today = clocks._day_start(now)
	out = []
	for i in range(n - 1, -1, -1):
		day = time.strftime("%Y-%m-%d", time.localtime(today - i * DAY))
		out.append(time.mktime(time.strptime(day, "%Y-%m-%d")))
	return out


class TestNormalizacion:
	def test_etiquetas_y_aliases(self):
		assert clocks.normalize_clock(None) == "natural"
		assert clocks.normalize_clock("") == "natural"
		assert clocks.normalize_clock("null") == "natural"
		assert clocks.normalize_clock("operator") == "operator"
		assert clocks.normalize_clock("AGENT") == "agent"
		assert clocks.normalize_clock("system") == "system"
		assert clocks.normalize_clock("natural") == "natural"
		with pytest.raises(ValueError):
			clocks.normalize_clock("operater", strict=True)

	def test_config_memory_clock_parametrizable_y_validada(self):
		from red_pill.config import RedPillConfig

		assert RedPillConfig().MEMORY_CLOCK == "operator"
		assert RedPillConfig().BUFFER_CLOCK == "agent"
		assert RedPillConfig(MEMORY_CLOCK="agent").MEMORY_CLOCK == "agent"
		assert RedPillConfig(MEMORY_CLOCK="").MEMORY_CLOCK == "natural"
		assert RedPillConfig(BUFFER_CLOCK="system").BUFFER_CLOCK == "system"
		assert RedPillConfig().SESSION_MIRROR_CLOCK == "agent"
		assert RedPillConfig(SESSION_MIRROR_CLOCK="operator").SESSION_MIRROR_CLOCK == "operator"
		assert RedPillConfig().SITUATION_CLOCK == "system"
		assert RedPillConfig(SITUATION_CLOCK="operator").SITUATION_CLOCK == "operator"
		assert RedPillConfig().SYSTEM_OPS_CLOCK == "system"
		assert RedPillConfig(AGENT_OPS_CLOCK="operator").AGENT_OPS_CLOCK == "operator"
		with pytest.raises(Exception):
			RedPillConfig(MEMORY_CLOCK="inventado")
		with pytest.raises(Exception):
			RedPillConfig(BUFFER_CLOCK="inventado")
		with pytest.raises(Exception):
			RedPillConfig(SESSION_MIRROR_CLOCK="inventado")
		with pytest.raises(Exception):
			RedPillConfig(SITUATION_CLOCK="inventado")
		with pytest.raises(Exception):
			RedPillConfig(SYSTEM_OPS_CLOCK="inventado")
		with pytest.raises(Exception):
			RedPillConfig(AGENT_OPS_CLOCK="inventado")

	def test_memory_clock_override(self, monkeypatch):
		import red_pill.config as cfg

		monkeypatch.setattr(cfg, "MEMORY_CLOCK", "agent", raising=False)
		monkeypatch.setattr(cfg, "BUFFER_CLOCK", "system", raising=False)
		monkeypatch.setattr(cfg, "SESSION_MIRROR_CLOCK", "operator", raising=False)
		monkeypatch.setattr(cfg, "SITUATION_CLOCK", "agent", raising=False)
		monkeypatch.setattr(cfg, "SYSTEM_OPS_CLOCK", "operator", raising=False)
		monkeypatch.setattr(cfg, "AGENT_OPS_CLOCK", "system", raising=False)
		assert clocks.memory_clock_name() == "agent"
		assert clocks.resolve_memory_clock("system") == "system"
		assert clocks.resolve_memory_clock("natural") == "natural"
		assert clocks.buffer_clock_name() == "system"
		assert clocks.resolve_buffer_clock() == "system"
		assert clocks.resolve_buffer_clock("operator") == "operator"
		assert clocks.resolve_session_mirror_clock() == "operator"
		assert clocks.resolve_session_mirror_clock("operator") == "operator"
		assert clocks.resolve_situation_clock() == "agent"
		assert clocks.resolve_situation_clock("agent") == "agent"
		assert clocks.resolve_system_ops_clock() == "operator"
		assert clocks.resolve_system_ops_clock("natural") == "natural"
		assert clocks.resolve_agent_ops_clock() == "system"
		assert clocks.resolve_agent_ops_clock("system") == "system"


class TestRelojesActividad:
	def test_record_day_monotono_ignora_backfill_y_futuros(self, monkeypatch, tmp_path):
		_install_paths(monkeypatch, tmp_path)
		now = time.time()
		yesterday = now - DAY
		older = now - 10 * DAY
		assert clocks.record_day("system", yesterday) is True
		snap = clocks.read_clock("system")
		assert snap["epoch"] == 1 and len(snap["days"]) == 1
		# Repetir el mismo día no avanza (ancla al inicio del día: cerca de
		# medianoche, `yesterday + 3600` podía cruzar al día siguiente).
		same_day = clocks._day_start(yesterday) + 60
		assert clocks.record_day("system", same_day) is True
		assert clocks.read_clock("system")["epoch"] == 1
		# Backfill de un día antiguo no infla el epoch.
		assert clocks.record_day("system", older) is True
		assert clocks.read_clock("system")["epoch"] == 1
		# Un día nuevo sí avanza una vez.
		assert clocks.record_day("system", now) is True
		assert clocks.read_clock("system")["epoch"] == 2

	def test_ausencia_no_avanza_y_regreso_solo_un_dia(self, monkeypatch, tmp_path):
		state, _ = _install_paths(monkeypatch, tmp_path)
		now = time.time()
		days = _days_back(40, now - 8 * DAY)  # último día activo hace 8 días
		state.write_text(
			json.dumps({"operator": {"epoch": 40, "days": days, "last_date": clocks._date_of(days[-1]), "started_epoch": 40}}),
			encoding="utf-8",
		)
		cut_abs = clocks.cutoff_for("operator", 30, now)
		assert cut_abs == days[-30]
		# La ausencia (sin días nuevos) no mueve el corte, por mucho calendario que pase.
		assert clocks.cutoff_for("operator", 30, now + 7 * DAY) == cut_abs
		# El primer día de regreso suma UN día activo, no los 8 de calendario.
		assert clocks.record_day("operator", now) is True
		cut_back = clocks.cutoff_for("operator", 30, now)
		assert cut_back == days[-29]
		assert cut_back - cut_abs == DAY

	def test_sin_estado_fail_closed(self, monkeypatch, tmp_path):
		_install_paths(monkeypatch, tmp_path)
		assert clocks.read_clock("operator")["epoch"] == 0
		assert clocks.cutoff_for("operator", 30) is None
		import red_pill.config as cfg

		monkeypatch.setattr(cfg, "MEMORY_CLOCK", "operator", raising=False)
		assert clocks.memory_cutoff(30) is None
		# Natural no necesita estado: tiempo exacto de calendario.
		now = time.time()
		assert clocks.cutoff_for("natural", 30, now) == now - 30 * DAY

	def test_memoria_usa_memory_clock(self, monkeypatch, tmp_path):
		state, _ = _install_paths(monkeypatch, tmp_path)
		now = time.time()
		agent_days = _days_back(35, now)
		operator_days = _days_back(35, now - 10 * DAY)
		state.write_text(
			json.dumps(
				{
					"agent": {"epoch": 35, "days": agent_days, "last_date": clocks._date_of(agent_days[-1]), "started_epoch": 35},
					"operator": {
						"epoch": 35,
						"days": operator_days,
						"last_date": clocks._date_of(operator_days[-1]),
						"started_epoch": 35,
					},
				}
			),
			encoding="utf-8",
		)
		import red_pill.config as cfg

		monkeypatch.setattr(cfg, "MEMORY_CLOCK", "agent", raising=False)
		monkeypatch.setattr(cfg, "BUFFER_CLOCK", "operator", raising=False)
		assert clocks.memory_cutoff(30, now) == agent_days[-30]
		assert clocks.memory_cutoff(30, now, override="operator") == operator_days[-30]
		assert clocks.buffer_cutoff(30, now) == operator_days[-30]
		# Por defecto el buffer es `agent`; la memoria, `operator`.
		monkeypatch.setattr(cfg, "MEMORY_CLOCK", "operator", raising=False)
		monkeypatch.setattr(cfg, "BUFFER_CLOCK", "agent", raising=False)
		assert clocks.memory_cutoff(30, now) == operator_days[-30]
		assert clocks.buffer_cutoff(30, now) == agent_days[-30]

	def test_ausencia_ocho_dias_no_mueve_cortes_y_regreso_suma_un_dia_activo(self, monkeypatch, tmp_path):
		state, _ = _install_paths(monkeypatch, tmp_path)
		now = time.time()
		departure = _days_back(40, now)  # 40 días activos consecutivos, el último hoy
		body = {
			name: {
				"epoch": 40,
				"days": list(departure),
				"last_date": clocks._date_of(departure[-1]),
				"started_epoch": 40,
			}
			for name in clocks.ACTIVE_CLOCKS
		}
		state.write_text(json.dumps(body), encoding="utf-8")
		ret = now + 8 * DAY
		cases = {
			"operator": (30, 0.5),
			"agent": (3, 7, 30),
			"system": (30,),
		}
		for name, units in cases.items():
			for unit in units:
				before = clocks.cutoff_for(name, unit, now)
				frozen = clocks.cutoff_for(name, unit, ret)
				assert frozen == before, f"{name}/{unit} no debe envejecer durante la ausencia"
		# Natural sí avanza (por eso no se usa en memoria/buffers).
		assert clocks.cutoff_for("natural", 30, ret) - clocks.cutoff_for("natural", 30, now) == 8 * DAY
		# Al volver y sumar UN día activo, el corte de 30d avanza un eslabón de la
		# lista activa (un día), no ocho de calendario.
		for name in clocks.ACTIVE_CLOCKS:
			old_cut = clocks.cutoff_for(name, 30, now)
			with_ret = sorted(set(departure) | {clocks._day_start(ret)})
			snap = {"clock": name, "epoch": 41, "days": with_ret, "started_epoch": 40}
			new_cut = clocks.cutoff_from_snapshot(snap, 30, ret)
			assert new_cut == departure[-29]
			assert new_cut - old_cut == DAY

	def test_record_day_agent_siembra_historico_del_espejo(self, monkeypatch, tmp_path):
		state, _ = _install_paths(monkeypatch, tmp_path)
		now = time.time()
		hist = _days_back(3, now - DAY)[:2]  # dos días anteriores al de hoy
		calls = []

		def _mirror(clock, after=None):
			calls.append((clock, after))
			return hist

		monkeypatch.setattr(clocks, "_mirror_days", _mirror)
		assert clocks.record_day("agent", now) is True
		snap = clocks.read_clock("agent")
		assert calls and calls[0][0] == "agent"
		assert snap["epoch"] == 3 and len(snap["days"]) == 3 and snap["days"][-1] == clocks._day_start(now)

	def test_migracion_reloj_legado_del_olvido(self, monkeypatch, tmp_path):
		state, legacy = _install_paths(monkeypatch, tmp_path)
		now = time.time()
		days = _days_back(2, now)
		legacy.write_text(
			json.dumps({"epoch": 2, "days": days, "last_date": clocks._date_of(days[-1]), "started_epoch": 1}),
			encoding="utf-8",
		)
		snap = clocks.read_clock("operator")
		assert snap["epoch"] == 2 and len(snap["days"]) == 2 and snap["clock"] == "operator"
		assert not state.exists(), "leer no debe escribir el estado"

	def test_origenes_operador_filtran_autonomos(self):
		origins = {
			"opencode": {
				"ses_user": {"origin": "user"},
				"ses_tg": {"origin": "telegram"},
				"ses_awk": {"origin": "awakening"},
				"ses_job": {"origin": "job"},
			}
		}
		assert clocks._is_operator_originator("opencode:ses_user", origins) is True
		assert clocks._is_operator_originator("opencode:ses_tg", origins) is True
		assert clocks._is_operator_originator("opencode:ses_nuevo", origins) is True
		assert clocks._is_operator_originator("opencode:ses_awk", origins) is False
		assert clocks._is_operator_originator("opencode:ses_job", origins) is False

	def test_mirror_days_operator_solo_mensajes_de_usuario_no_autonomos(self, monkeypatch, tmp_path):
		db = tmp_path / "session.db"
		con = sqlite3.connect(db)
		con.execute("CREATE TABLE session_mirror (ts REAL, originator TEXT, role TEXT)")
		now = time.time()
		con.executemany(
			"INSERT INTO session_mirror (ts, originator, role) VALUES (?,?,?)",
			[
				(now, "opencode:ses_user", "user"),
				(now, "opencode:ses_user", "assistant"),
				(now - DAY, "opencode:ses_user", "user"),
				(now, "opencode:ses_awk", "user"),
				(now, "pi:01abc", "user"),
			],
		)
		con.commit()
		con.close()
		monkeypatch.setattr("red_pill.core.paths.get_session_db", lambda: db)
		monkeypatch.setattr(
			"red_pill.core.origins.read_origins",
			lambda: {"opencode": {"ses_awk": {"origin": "awakening"}}},
		)
		op = sorted(clocks._mirror_days("operator"))
		assert len(op) == 2  # hoy y ayer del usuario; excluye awakening
		agent = sorted(clocks._mirror_days("agent"))
		assert len(agent) == 2  # cualquier sesión del agente, incluida awakening

	def test_refresh_avanza_una_vez_y_es_atomico(self, monkeypatch, tmp_path):
		state, _ = _install_paths(monkeypatch, tmp_path)
		now = time.time()
		d1, d2 = _days_back(2, now - DAY)
		monkeypatch.setattr(clocks, "_mirror_days", lambda clock, after=None: [d1, d2] if not after else [])
		first = clocks.refresh_clock("operator", now)
		assert first["epoch"] == 2 and state.exists()
		# Releer sin días nuevos no cambia.
		assert clocks.refresh_clock("operator", now)["epoch"] == 2


class TestEviccionSituation:
	def test_evict_situation_usa_reloj_system(self, memory_manager, monkeypatch, tmp_path):
		from qdrant_client.http import models

		from red_pill.metabolism import situation_semaphore as ss

		state, _ = _install_paths(monkeypatch, tmp_path)
		now = time.time()
		days = _days_back(40, now)
		state.write_text(
			json.dumps(
				{
					"system": {
						"epoch": 40,
						"days": days,
						"last_date": clocks._date_of(days[-1]),
						"started_epoch": 40,
					}
				}
			),
			encoding="utf-8",
		)
		memory_manager._ensure_collection(ss.COLLECTION)
		old = "00000000-0000-0000-0000-00000000ef01"
		fresh = "00000000-0000-0000-0000-00000000ef02"
		memory_manager.client.upsert(
			collection_name=ss.COLLECTION,
			points=[
				models.PointStruct(id=old, vector=[0.1] * 384, payload={"updated_at": now - 35 * DAY}),
				models.PointStruct(id=fresh, vector=[0.2] * 384, payload={"updated_at": now}),
			],
		)
		assert ss.evict_situation(memory_manager) == 1
		assert memory_manager.client.retrieve(collection_name=ss.COLLECTION, ids=[old]) == []
		assert memory_manager.client.retrieve(collection_name=ss.COLLECTION, ids=[fresh])

	def test_sin_reloj_system_es_fail_closed(self, memory_manager, monkeypatch, tmp_path):
		_install_paths(monkeypatch, tmp_path)
		assert clocks.resolve_situation_clock() == "system"
		assert clocks.cutoff_for("system", 30) is None


class TestIdentidadRelojEnPayload:
	def test_indice_de_otro_reloj_se_ignora(self):
		from red_pill.metabolism.forgetting import since_active_days

		now = time.time()
		days = _days_back(60, now)
		clock_agent = {"clock": "agent", "epoch": 60, "days": days, "started_epoch": 60}
		payload_operador = {
			"active_days_at_recall": 10,
			"active_days_clock": "operator",
			"last_recalled_at": now - 5 * DAY,
		}
		# El índice 10 era del reloj operator: en agent no se usa; manda el ts (~5d).
		assert since_active_days(payload_operador, clock_agent, now) <= 6
		payload_agent = dict(payload_operador, active_days_clock="agent")
		assert since_active_days(payload_agent, clock_agent, now) == 50
