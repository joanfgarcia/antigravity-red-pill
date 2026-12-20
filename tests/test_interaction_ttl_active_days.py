"""`interaction_ttl` en días activos y matching de claves compuestas `pi`."""

import asyncio
import time
import uuid
from unittest.mock import MagicMock

import pytest
from qdrant_client.http import models

from red_pill.swarm.agents.janitor_plugins import interaction_ttl as ttl_mod
from red_pill.swarm.agents.janitor_plugins.interaction_ttl import InteractionTTLPlugin


@pytest.fixture
def config(monkeypatch):
	import red_pill.config as cfg

	monkeypatch.setattr(cfg, "SW_PURGE_GATE_ENABLED", True, raising=False)
	monkeypatch.setattr(cfg, "INTERACTION_MEMORIES_TTL_HOURS", 72, raising=False)
	monkeypatch.setattr(cfg, "PRE_HEATING_LOOKBACK_HOURS", 48, raising=False)
	monkeypatch.setattr(cfg, "INTERACTION_MAX_AGE_DAYS", 30, raising=False)
	monkeypatch.setattr(cfg, "INTERACTION_WARN_BEFORE_DAYS", 7, raising=False)
	return cfg


def _seed(mm, days_old, *, session_id=None, originator="unknown", ts=None):
	mm.storage.ensure_collection("interaction_memories")
	mm.storage.ensure_collection("signal_memories")
	ts = time.time() - days_old * 86400 if ts is None else ts
	pid = uuid.uuid4().int % (2**63)
	mm.client.upsert(
		collection_name="interaction_memories",
		points=[
			models.PointStruct(
				id=pid,
				vector=[0.0] * mm.cfg.VECTOR_SIZE,
				payload={
					"content": "USER: hola\n\nASSISTANT: respuesta",
					"timestamp": ts,
					"metadata": {"session_id": session_id, "originator": originator},
				},
			)
		],
	)
	return pid


def _run(mm, tmp_path):
	return asyncio.run(InteractionTTLPlugin().execute(MagicMock(), {}, memory_manager=mm, registry_path=str(tmp_path / "reg.json")))


def _clock(monkeypatch, days):
	monkeypatch.setattr(
		ttl_mod,
		"_read_buffer_day_clock",
		lambda plugin_cfg=None: {"clock": "agent", "epoch": len(days), "days": list(days), "started_epoch": len(days)},
	)


class TestDiasActivos:
	def test_ausencia_no_cobra_edad_ni_purga_al_volver(self, memory_manager, config, monkeypatch, tmp_path):
		now = time.time()
		days = [now - (5 - i) * 86400 for i in range(5)]  # 5 días activos
		_clock(monkeypatch, days)
		pid = _seed(memory_manager, 29, session_id="ses_viejo")

		res = _run(memory_manager, tmp_path)
		assert res["purged"] == 0 and res["orphaned"] == 0
		assert memory_manager.client.retrieve("interaction_memories", ids=[pid])

		# 8 días de ausencia: el reloj no suma días activos → no caduca ni purga.
		res = _run(memory_manager, tmp_path)
		assert res["purged"] == 0 and res["orphaned"] == 0
		assert memory_manager.client.retrieve("interaction_memories", ids=[pid])

		# Primer día de regreso: suma UN día activo, no los 8 de calendario.
		_clock(monkeypatch, days + [now])
		res = _run(memory_manager, tmp_path)
		assert res["purged"] == 0 and res["orphaned"] == 0
		assert memory_manager.client.retrieve("interaction_memories", ids=[pid])
		assert memory_manager.has_signal("interaction_unrendered_purged") is False

	def test_calendario_viejo_pero_pocos_dias_activos_no_purga(self, memory_manager, config, monkeypatch, tmp_path):
		now = time.time()
		# 35 días activos antiguos + 10 recientes; el punto nació hace 45 días de
		# calendario y solo tiene 10 días activos encima (lejos del cap de 30).
		days = [now - (100 - i) * 86400 for i in range(35)] + [now - (20 - i) * 86400 for i in range(10)]
		_clock(monkeypatch, days)
		pid = _seed(memory_manager, 45, session_id="ses_viejo")

		res = _run(memory_manager, tmp_path)
		assert res["purged"] == 0 and res["orphaned"] == 0
		assert memory_manager.client.retrieve("interaction_memories", ids=[pid])
		assert memory_manager.has_signal("interaction_expiring_soon") is False

	def test_sin_reloj_fail_closed_no_purga(self, memory_manager, config, monkeypatch, tmp_path):
		monkeypatch.setattr(ttl_mod, "_read_buffer_day_clock", lambda plugin_cfg=None: None)
		pid = _seed(memory_manager, 100, session_id="ses_viejo")

		res = _run(memory_manager, tmp_path)
		assert res["purged"] == 0 and res["orphaned"] == 0
		assert memory_manager.client.retrieve("interaction_memories", ids=[pid])
		assert memory_manager.has_signal("interaction_unrendered_purged") is False

	def test_tope_duro_purga_con_dias_activos_suficientes(self, memory_manager, config, monkeypatch, tmp_path):
		now = time.time()
		days = [now - (39 - i) * 86400 for i in range(40)]
		_clock(monkeypatch, days)
		pid = _seed(memory_manager, 31, session_id="ses_viejo")

		res = _run(memory_manager, tmp_path)
		assert res["purged"] == 1 and res["orphaned"] == 1
		assert memory_manager.client.retrieve("interaction_memories", ids=[pid]) == []

	def test_gate_ventana_caliente_enfriada_por_buffer_clock(self, memory_manager, config, monkeypatch, tmp_path):
		from red_pill.memento.registry import MementoRegistry

		now = time.time()
		days = [now - (1 - i) * 86400 for i in range(2)]  # solo 2 días activos
		_clock(monkeypatch, days)
		pid = _seed(memory_manager, 10, session_id="ses_render", originator="opencode")
		reg = MementoRegistry(path=tmp_path / "reg.json")
		reg.upsert("opencode", "ses_render", {"dir": "2026-11/x"})
		reg.save()

		# Diez días de calendario, pero solo 5 días activos del buffer: el gate no
		# purga la copia caliente (sigue siendo soltable cuando toque por reloj).
		res = _run(memory_manager, tmp_path)
		assert res["purged"] == 0
		assert memory_manager.client.retrieve("interaction_memories", ids=[pid])

	def test_pi_clave_compuesta_cuenta_como_renderizada(self, memory_manager, config, monkeypatch, tmp_path):
		from red_pill.memento.registry import MementoRegistry

		now = time.time()
		days = [now - (39 - i) * 86400 for i in range(40)]
		_clock(monkeypatch, days)
		sid = "01a20a45-d431-72d0-b062-477832d63a7f"
		_seed(memory_manager, 28, session_id=sid, originator=f"pi:{sid}")
		reg = MementoRegistry(path=tmp_path / "reg.json")
		reg.upsert(
			"pi",
			f"pi:--home-joan-Documents-IA-sharing--/2026-11-23T10-00-00-000Z_{sid}",
			{"dir": "2026-11/pi/x"},
		)
		reg.save()

		res = _run(memory_manager, tmp_path)
		assert res["purged"] == 1  # la puerta la suelta porque vive en Memento
		assert memory_manager.has_signal("interaction_expiring_soon") is False
