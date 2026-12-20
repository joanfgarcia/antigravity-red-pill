"""Tests del catálogo estándar de modelos locales (`redpill.local-catalog/v1`).

Cubre el builder puro y el endpoint del router con un catálogo tipo Qwen4
(principal + flavor 32K) para fijar el contrato que consumen los adaptadores de
OpenCode y Pi.
"""

from __future__ import annotations

import asyncio

from red_pill.local_catalog import SCHEMA_ID, SCHEMA_VERSION, build_local_catalog

RAW_CFG = {
	"listen": {"host": "127.0.0.1", "port": 8780},
	"default_model": "qwen4",
	"idle_timeout_s": 30,
	"load_timeout_s": 240,
	"models": {
		"qwen4": {
			"unit": "polystrata-qwen4.service",
			"port": 8080,
			"context": 262144,
			"display_name": "Qwen4 35B-A3B · IQ2_XS",
			"model_name": "qwen4-backend",
			"card": {
				"quantization": "UD-IQ2_XS",
				"max_output": 16384,
				"capabilities": {"tools": True, "vision": False, "reasoning": True},
				"effort": {
					"values": ["off", "low", "high", "xhigh"],
					"default": "high",
					"note": "medium se mapea a high",
				},
				"hardware": {"ram_gib": 16, "vram_gib": 8},
				"role": "principal",
				"flavor": {
					"context": 262144,
					"kv": "basinkv",
					"measured": {"decode_tps": 93.6, "niah": True},
				},
				"note": "nota",
				"tags": ["principal"],
			},
		},
		"qwen4-32k": {
			"unit": "polystrata-qwen4-32k.service",
			"port": 8083,
			"context": 32768,
			"display_name": "Qwen4 35B-A3B · IQ2_XS · 32K",
			"model_name": "qwen4-backend",
			"card": {
				"max_output": 16384,
				"capabilities": {"tools": True, "vision": False, "reasoning": True},
				"effort": {"values": ["off", "low", "high", "xhigh"], "default": "high"},
				"flavor": {"context": 32768, "kv": "dense", "measured": {"decode_tps": 127.6}},
			},
		},
	},
}


def test_catalogo_estandar_completo():
	doc = build_local_catalog(RAW_CFG, statuses={"qwen4": {"status": "loaded", "active": True}})

	assert doc["schema"] == SCHEMA_ID
	assert doc["schema_version"] == SCHEMA_VERSION
	assert doc["provider"]["id"] == "local-router"
	assert doc["provider"]["base_url"] == "http://127.0.0.1:8780/v1"
	assert doc["provider"]["default_model"] == "qwen4"
	assert doc["provider"]["listen"] == {"host": "127.0.0.1", "port": 8780}

	models = {m["id"]: m for m in doc["models"]}
	assert list(models) == ["qwen4", "qwen4-32k"]
	m = models["qwen4"]
	assert m["name"] == "Qwen4 35B-A3B · IQ2_XS"
	assert m["model_name"] == "qwen4-backend"
	assert m["context_window"] == 262144
	assert m["max_output_tokens"] == 16384
	assert m["input"] == ["text"]
	assert m["output"] == ["text"]
	assert m["capabilities"] == {
		"tools": True,
		"vision": False,
		"reasoning": True,
		"temperature": True,
		"streaming": True,
	}
	assert m["cost"] == {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "currency": "USD"}
	assert m["status"] == "loaded" and m["active"] is True and m["loading"] is False
	assert m["quantization"] == "UD-IQ2_XS"
	assert m["role"] == "principal"
	assert m["hardware"] == {"ram_gib": 16, "vram_gib": 8}
	assert m["flavor"]["kv"] == "basinkv"
	assert m["measured"] == {"decode_tps": 93.6, "niah": True}
	assert m["notes"] == "nota"
	assert m["tags"] == ["principal"]
	assert m["card"]["effort"]["values"] == ["off", "low", "high", "xhigh"]  # ficha cruda preservada

	# Flavor: contexto y medida propios; el id conserva el sufijo.
	f = models["qwen4-32k"]
	assert f["context_window"] == 32768
	assert f["measured"] == {"decode_tps": 127.6}
	assert f["status"] == "available" and f["active"] is False


def test_efforts_y_thinking_levels_canonicos():
	doc = build_local_catalog(RAW_CFG)
	m = doc["models"][0]
	reasoning = m["reasoning"]
	assert reasoning["supported"] is True
	assert reasoning["format"] == "openai"
	assert reasoning["request_field"] == "reasoning_effort"
	assert reasoning["default"] == "high"
	assert [e["id"] for e in reasoning["efforts"]] == ["off", "low", "high", "xhigh"]
	assert [e["id"] for e in reasoning["efforts"] if e["default"]] == ["high"]
	assert reasoning["thinking_levels"] == {
		"off": "off",
		"low": "low",
		"medium": "high",
		"high": "high",
		"xhigh": "xhigh",
		"max": None,
	}


def test_effort_explicito_y_lista_simple():
	cfg = {
		"models": {
			"a": {
				"unit": "u.service",
				"port": 9001,
				"context": 1024,
				"card": {
					"capabilities": {"reasoning": True},
					"effort": {
						"values": ["min", "max"],
						"default": "min",
						"map": {"low": "min", "high": "max"},
					},
				},
			},
			"b": {
				"unit": "u2.service",
				"port": 9002,
				"context": 1024,
				"card": {"capabilities": {"reasoning": True}, "effort": ["off", "low", "high"]},
			},
		}
	}
	doc = build_local_catalog(cfg)
	a, b = doc["models"]
	assert a["reasoning"]["thinking_levels"]["low"] == "min"
	assert a["reasoning"]["thinking_levels"]["high"] == "max"
	assert a["reasoning"]["thinking_levels"]["off"] is None
	assert b["reasoning"]["thinking_levels"]["off"] == "off"
	assert b["reasoning"]["default"] == "off"


def test_sin_effort_ni_razonamiento():
	cfg = {
		"models": {
			"m": {
				"unit": "u.service",
				"port": 9001,
				"context": 4096,
				"card": {"capabilities": {"tools": True, "vision": True}},
			}
		}
	}
	m = build_local_catalog(cfg)["models"][0]
	assert m["capabilities"]["reasoning"] is False
	assert m["reasoning"]["supported"] is False
	assert m["reasoning"]["efforts"] == []
	assert m["input"] == ["text", "image"]
	assert m["max_output_tokens"] == 16384  # default documentado


def test_model_catalog_endpoint_del_router():
	from starlette.testclient import TestClient

	from scripts.local_router import build_app

	cfg = load_config_from_dict(RAW_CFG)

	async def health(spec):
		return spec.id == "qwen4"

	app = build_app(cfg, systemctl=lambda *a: True, health=health, stats=lambda: None)
	with TestClient(app) as client:
		resp = client.get("/v1/model-catalog")
	assert resp.status_code == 200
	body = resp.json()
	assert body["schema"] == SCHEMA_ID
	assert body["provider"]["base_url"] == "http://127.0.0.1:8780/v1"
	assert [m["id"] for m in body["models"]] == ["qwen4", "qwen4-32k"]
	assert body["models"][0]["reasoning"]["thinking_levels"]["medium"] == "high"


def load_config_from_dict(raw):
	import json
	import tempfile
	from pathlib import Path

	from scripts.local_router import load_config

	with tempfile.TemporaryDirectory() as td:
		path = Path(td) / "local_router.json"
		path.write_text(json.dumps(raw), encoding="utf-8")
		return load_config(path)


def test_router_adopta_modelo_y_lo_marca_loaded():
	from scripts.local_router import LocalRouter

	cfg = load_config_from_dict(RAW_CFG)

	async def health(spec):
		return spec.id == "qwen4"

	router = LocalRouter(cfg, systemctl=lambda *a: True, health=health)
	router.active_model = "qwen4"

	doc = asyncio.run(router.model_catalog())
	by_id = {m["id"]: m for m in doc["models"]}
	assert by_id["qwen4"]["status"] == "loaded" and by_id["qwen4"]["active"] is True
	assert by_id["qwen4-32k"]["status"] == "available"


def test_hibernate_native_solo_con_freeze_y_motor_soportado():
	import copy

	raw = copy.deepcopy(RAW_CFG)
	raw["freeze"] = {"enabled": True}
	doc = build_local_catalog(raw)
	assert all(m["hibernate"] == "native" for m in doc["models"])

	raw["models"]["qwen4"]["engine"] = "llama.cpp"
	doc2 = build_local_catalog(raw)
	by_id = {m["id"]: m for m in doc2["models"]}
	assert by_id["qwen4"]["hibernate"] == "replay"
	assert by_id["qwen4-32k"]["hibernate"] == "native"

	raw3 = copy.deepcopy(RAW_CFG)
	assert all(m["hibernate"] == "replay" for m in build_local_catalog(raw3)["models"])
