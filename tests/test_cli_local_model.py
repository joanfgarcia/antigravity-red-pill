"""Tests de `red-pill local-model` (cliente del router S-06).

No levantan nada: monkeypatchean `_request` (y el plan B) y comprueban el
formateo y los códigos de salida. Los endpoints se prueban en
`tests/test_local_router.py`.
"""

from __future__ import annotations

import argparse

import pytest

from red_pill import cli_local_model as mod


def _args(**kw) -> argparse.Namespace:
	base = {"url": None, "local_cmd": None, "force": False, "model": None}
	base.update(kw)
	return argparse.Namespace(**base)


def test_list_formatea_catalogo(monkeypatch, capsys):
	monkeypatch.setattr(
		mod,
		"_request",
		lambda *a, **k: (
			200,
			{
				"data": [
					{"id": "m1", "context_length": 1024, "status": "loaded"},
					{"id": "m2-largo", "context_length": 2048, "status": "available"},
				]
			},
		),
	)

	mod.cmd_list(_args())

	out = capsys.readouterr().out
	assert "MODELO" in out
	assert "m2-largo" in out
	assert "loaded" in out
	assert "available" in out


def test_status_muestra_unidades_y_metricas(monkeypatch, capsys):
	monkeypatch.setattr(
		mod,
		"_request",
		lambda *a, **k: (
			200,
			{
				"active_model": "m1",
				"active_requests": {"m1": 0},
				"loading": None,
				"units": {"unit1.service": "active", "unit2.service": "inactive"},
				"stats": {"vram_mib": 7186, "ram_mb": 18000},
			},
		),
	)

	mod.cmd_status(_args())

	out = capsys.readouterr().out
	assert "modelo activo: m1" in out
	assert "unit1.service" in out and "active" in out
	assert "7186 MiB" in out
	assert "18000 MB" in out


def test_unload_imprime_unidades_y_delta(monkeypatch, capsys):
	captured: dict = {}

	def fake(args, method, path, *, body=None, timeout=10.0):
		captured.update(method=method, path=path, body=body)
		return 200, {
			"ok": True,
			"unloaded": ["polystrata-qwen4.service"],
			"before": {"vram_mib": 7186, "ram_mb": 18100},
			"after": {"vram_mib": 16, "ram_mb": 9200},
		}

	monkeypatch.setattr(mod, "_request", fake)

	mod.cmd_unload(_args(force=True))

	out = capsys.readouterr().out
	assert captured["path"] == "/admin/unload"
	assert captured["body"] == {"force": True}
	assert "parado polystrata-qwen4.service" in out
	assert "VRAM 7186 → 16 MiB" in out
	assert "RAM 18100 → 9200 MB" in out


def test_unload_409_sale_con_error(monkeypatch, capsys):
	monkeypatch.setattr(
		mod,
		"_request",
		lambda *a, **k: (409, {"error": {"message": "1 petición(es) en vuelo", "code": "model_busy"}}),
	)

	with pytest.raises(SystemExit) as exc:
		mod.cmd_unload(_args())

	assert exc.value.code == 1
	assert "en vuelo" in capsys.readouterr().err


def test_unload_cae_a_systemctl_si_el_router_esta_caido(monkeypatch, capsys):
	def down(*a, **k):
		raise mod.RouterUnreachable("http://127.0.0.1:8780", "ConnectError")

	called = {"direct": False}

	def fake_direct():
		called["direct"] = True
		print("parado polystrata-qwen4.service")

	monkeypatch.setattr(mod, "_request", down)
	monkeypatch.setattr(mod, "_unload_direct", fake_direct)

	mod.cmd_unload(_args())

	assert called["direct"] is True
	assert "parando las unidades directamente" in capsys.readouterr().err


def test_load_imprime_resumen(monkeypatch, capsys):
	monkeypatch.setattr(
		mod,
		"_request",
		lambda *a, **k: (
			200,
			{"model": "m1", "port": 8080, "context": 262144, "switch_ms": 21777},
		),
	)

	mod.cmd_load(_args(model="m1"))

	out = capsys.readouterr().out
	assert "listo: m1" in out
	assert "127.0.0.1:8080" in out
	assert "262144" in out


def test_handle_sin_verbo_lista(monkeypatch, capsys):
	called = {"list": False}

	def fake_list(_args):
		called["list"] = True

	monkeypatch.setitem(mod._COMMANDS, "list", fake_list)

	mod.handle_local_model(_args())

	assert called["list"] is True
