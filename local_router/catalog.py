"""Catálogo estándar de modelos locales del router (RFC-INFER-001 F2).

Este modulo es la **base común** entre el router y cualquier adaptador de IDE
(OpenCode, Pi, futuros): traduce la configuración local del router (modelos,
puertos, `card` de cada flavor) a un documento JSON versionado y estable con
todo lo que un cliente necesita para registrar los modelos (contexto, salida,
capabilities, efforts, coste, ficha técnica…).

El router lo publica en `GET /v1/model-catalog`. Los plugins de cada IDE solo
mapean este esquema a su propio `Model`/`Provider`; no curan ni mantienen
listas. El formato se documenta en `docs/TECHNICAL/LOCAL_CATALOG.md`.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from local_router.kv_freeze import HIBERNATE_ENGINES

SCHEMA_ID = "redpill.local-catalog/v1"
SCHEMA_VERSION = 1
PROVIDER_ID = "local-router"
PROVIDER_NAME = "PolyStrata local (router)"

# Los niveles que Pi/OpenCode entienden como "thinking levels" canónicos.
THINKING_LEVELS = ("off", "low", "medium", "high", "xhigh", "max")


@dataclass(frozen=True)
class _ModelMeta:
	id: str
	display_name: str
	model_name: str
	context: int
	card: dict[str, Any]
	inject: dict[str, Any]
	engine: str = "strata-poly"


def _as_model_meta(model_id: str, item: Any) -> _ModelMeta:
	"""Acepta el dict crudo de `local_router.json` o un `ModelSpec` de scripts/."""
	if isinstance(item, dict):
		raw_card = item.get("card")
		raw_inject = item.get("inject")
		card = raw_card if isinstance(raw_card, dict) else {}
		inject = raw_inject if isinstance(raw_inject, dict) else {}
		return _ModelMeta(
			id=str(model_id),
			display_name=str(item.get("display_name") or model_id),
			model_name=str(item.get("model_name") or model_id),
			context=int(item.get("context") or item.get("context_length") or 0),
			card=dict(card),
			inject=dict(inject),
			engine=str(item.get("engine") or "strata-poly"),
		)
	obj_card = getattr(item, "card", None)
	obj_inject = getattr(item, "inject", None)
	return _ModelMeta(
		id=str(getattr(item, "id", model_id)),
		display_name=str(getattr(item, "display_name", "") or model_id),
		model_name=str(getattr(item, "model_name", "") or model_id),
		context=int(getattr(item, "context", 0) or 0),
		card=dict(obj_card) if isinstance(obj_card, dict) else {},
		inject=dict(obj_inject) if isinstance(obj_inject, dict) else {},
		engine=str(getattr(item, "engine", "") or "strata-poly"),
	)


def _config_header(cfg: Any) -> tuple[str, int, str, float, float, list[_ModelMeta]]:
	"""`(host, port, default_model, idle_timeout_s, load_timeout_s, modelos)`."""
	if isinstance(cfg, dict):
		raw_listen = cfg.get("listen")
		listen = raw_listen if isinstance(raw_listen, dict) else {}
		host = str(listen.get("host") or "127.0.0.1")
		port = int(listen.get("port") or 8780)
		raw_models = cfg.get("models")
		models_raw = raw_models if isinstance(raw_models, dict) else {}
		metas = [_as_model_meta(str(mid), item) for mid, item in models_raw.items()]
		default = str(cfg.get("default_model") or (metas[0].id if metas else ""))
		idle = float(cfg.get("idle_timeout_s") or 30)
		load = float(cfg.get("load_timeout_s") or 240)
		return host, port, default, idle, load, metas
	models_obj = getattr(cfg, "models", {}) or {}
	metas = [_as_model_meta(str(mid), item) for mid, item in models_obj.items()]
	default = str(getattr(cfg, "default_model", "") or (metas[0].id if metas else ""))
	return (
		str(getattr(cfg, "host", "127.0.0.1") or "127.0.0.1"),
		int(getattr(cfg, "port", 8780) or 8780),
		default,
		float(getattr(cfg, "idle_timeout_s", 30) or 30),
		float(getattr(cfg, "load_timeout_s", 240) or 240),
		metas,
	)


def _router_base_url(host: str, port: int) -> str:
	# Si el router escucha en wildcard, el cliente local usa loopback.
	client_host = "127.0.0.1" if host in {"0.0.0.0", "::", ""} else host
	return f"http://{client_host}:{port}/v1"


def _normalize_effort(card: dict[str, Any], reasoning_supported: bool) -> dict[str, Any]:
	"""Normaliza `card.effort` a efforts + thinking_levels canónicos."""
	raw = card.get("effort")
	values: list[str] = []
	default: str | None = None
	note = ""
	explicit: dict[str, str | None] = {}
	if isinstance(raw, list):
		values = [str(v) for v in raw if v is not None]
	elif isinstance(raw, dict):
		if isinstance(raw.get("values"), list):
			values = [str(v) for v in raw["values"] if v is not None]
		if raw.get("default") is not None:
			default = str(raw["default"])
		note = str(raw.get("note") or "")
		raw_map = raw.get("map") if isinstance(raw.get("map"), dict) else raw.get("thinking_levels")
		if isinstance(raw_map, dict):
			for key, value in raw_map.items():
				explicit[str(key)] = str(value) if value is not None else None
	if default is None and values:
		default = values[0]
	if default is not None and default not in values:
		values.append(default)

	efforts = [
		{
			"id": value,
			"value": value,
			"label": value,
			"default": value == default,
		}
		for value in values
	]

	levels: dict[str, str | None] = {}
	for level in THINKING_LEVELS:
		if level in explicit:
			levels[level] = explicit[level]
			continue
		if level in values:
			levels[level] = level
		elif level == "medium" and default in values:
			# Convención medida de Qwen4: `medium` se mapea al effort por defecto
			# (`high`) en vez de inventar un valor que el motor no conoce.
			levels[level] = default
		else:
			levels[level] = None

	return {
		"supported": bool(reasoning_supported),
		"format": "openai" if reasoning_supported else None,
		"request_field": "reasoning_effort" if reasoning_supported else None,
		"efforts": efforts,
		"default": default if reasoning_supported else None,
		"thinking_levels": levels,
		"note": note,
	}


def standard_model(
	meta: _ModelMeta,
	*,
	provider_id: str = PROVIDER_ID,
	status: str = "available",
	active: bool = False,
	loading: bool = False,
	hibernate_enabled: bool = False,
) -> dict[str, Any]:
	"""Convierte un modelo del router al descriptor estándar `v1`."""
	card = dict(meta.card)
	raw_caps = card.get("capabilities")
	caps_raw = raw_caps if isinstance(raw_caps, dict) else {}
	reasoning = bool(caps_raw.get("reasoning"))
	tools = bool(caps_raw.get("tools"))
	vision = bool(caps_raw.get("vision"))
	temperature = bool(caps_raw.get("temperature", True))

	input_modalities = card.get("input")
	if isinstance(input_modalities, list) and input_modalities:
		input_types = [str(m) for m in input_modalities]
	else:
		input_types = ["text"] + (["image"] if vision else [])
	output_modalities = card.get("output")
	if isinstance(output_modalities, list) and output_modalities:
		output_types = [str(m) for m in output_modalities]
	else:
		output_types = ["text"]

	effort = _normalize_effort(card, reasoning)
	max_output = card.get("max_output") or card.get("max_output_tokens") or card.get("maxTokens") or 16384
	raw_flavor = card.get("flavor")
	flavor = raw_flavor if isinstance(raw_flavor, dict) else {}
	raw_hardware = card.get("hardware")
	hardware = raw_hardware if isinstance(raw_hardware, dict) else {}
	raw_measured = flavor.get("measured")
	measured = raw_measured if isinstance(raw_measured, dict) else card.get("measured")
	if not isinstance(measured, dict):
		measured = {}
	license_info = card.get("license")

	model: dict[str, Any] = {
		"id": meta.id,
		"name": meta.display_name or meta.id,
		"model_name": meta.model_name or meta.id,
		"provider_id": provider_id,
		"api": "openai-completions",
		"context_window": meta.context,
		"max_output_tokens": int(max_output),
		"input": input_types,
		"output": output_types,
		"capabilities": {
			"tools": tools,
			"vision": vision,
			"reasoning": reasoning,
			"temperature": temperature,
			"streaming": True,
		},
		"reasoning": effort,
		"cost": {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "currency": "USD"},
		"status": status,
		"active": bool(active),
		"loading": bool(loading),
		"quantization": card.get("quantization"),
		"role": card.get("role"),
		"hibernate": "native" if (hibernate_enabled and meta.engine in HIBERNATE_ENGINES) else "replay",
		"hardware": hardware,
		"flavor": flavor,
		"measured": measured,
		"license": license_info,
		"notes": card.get("note") or card.get("notes") or "",
		"tags": list(card.get("tags") or []) if isinstance(card.get("tags"), list) else [],
		"card": card,
	}
	return model


def build_local_catalog(
	cfg: Any,
	*,
	statuses: dict[str, dict[str, Any] | str] | None = None,
	generated_at: float | None = None,
	provider_id: str = PROVIDER_ID,
	provider_name: str = PROVIDER_NAME,
) -> dict[str, Any]:
	"""Construye el documento estándar del catálogo local.

	`statuses` puede ser un mapa `id -> {"status", "active", "loading"}` (lo que
	calcula el router en vivo) o `id -> "loaded"/"available"/...`.
	"""
	host, port, default_model, idle, load, metas = _config_header(cfg)
	base_url = _router_base_url(host, port)
	if isinstance(cfg, dict):
		raw_freeze = cfg.get("freeze")
		freeze_raw = raw_freeze if isinstance(raw_freeze, dict) else {}
		hibernate_enabled = bool(freeze_raw.get("enabled"))
	else:
		hibernate_enabled = bool(getattr(cfg, "freeze_enabled", False))
	models: list[dict[str, Any]] = []
	for meta in metas:
		raw_status = (statuses or {}).get(meta.id)
		if isinstance(raw_status, str):
			status = raw_status
			active = status == "loaded"
			loading = status == "loading"
		elif isinstance(raw_status, dict):
			active = bool(raw_status.get("active"))
			loading = bool(raw_status.get("loading"))
			status = str(raw_status.get("status") or ("loading" if loading else "loaded" if active else "available"))
		else:
			status, active, loading = "available", False, False
		models.append(
			standard_model(
				meta,
				provider_id=provider_id,
				status=status,
				active=active,
				loading=loading,
				hibernate_enabled=hibernate_enabled,
			)
		)
	return {
		"schema": SCHEMA_ID,
		"schema_version": SCHEMA_VERSION,
		"generated_at": int(time.time() if generated_at is None else generated_at),
		"provider": {
			"id": provider_id,
			"name": provider_name,
			"api": "openai-completions",
			"base_url": base_url,
			"api_key": "local",
			"listen": {"host": host, "port": port},
			"default_model": default_model,
			"idle_timeout_s": idle,
			"load_timeout_s": load,
		},
		"models": models,
	}
