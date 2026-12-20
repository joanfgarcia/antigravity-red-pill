"""Clientes del router local (S-06): todos los providers locales apuntan al router.

Regla: un provider de OpenCode o Pi que ofrezca un modelo del catálogo del
router (`~/.config/red-pill/local_router.json`) debe apuntar SIEMPRE al
endpoint del router (`http://127.0.0.1:8780/v1`), nunca al puerto de la unidad
del modelo. Los puertos de modelo los levanta el router bajo demanda: un
cliente directo se encuentra `ECONNREFUSED` cuando la unidad está descargada
(caso real: Pi `polystrata` → `127.0.0.1:8080`, 2026-12-17).

La configuración de providers es del Operador y no se siembra desde el repo;
esta comprobación es el guard: `red-pill local-model check` y `red-pill doctor`.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from red_pill.core.paths import get_config_dir, get_harness_config_path

# Mismo limpiador string-aware que `scripts/_config_common.py`: preserva `//`
# dentro de strings (p. ej. `https://...` en `$schema`).
_JSONC_TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/', re.DOTALL)
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def strip_jsonc_comments(text: str) -> str:
	"""Quita comentarios ``//`` y ``/* */`` de JSONC sin romper strings."""

	def _repl(m: re.Match[str]) -> str:
		tok = m.group(0)
		return tok if tok.startswith('"') else ""

	return _JSONC_TOKEN.sub(_repl, text)


@dataclass(frozen=True)
class ClientProvider:
	"""Un provider declarado en la config de un arnés."""

	harness: str
	path: str
	provider: str
	base_url: str
	models: tuple[str, ...]


def router_config_path() -> Path:
	"""Ruta de la config local del router (no versionada, fuente de verdad del equipo)."""
	return get_config_dir() / "local_router.json"


def router_endpoint(cfg: dict[str, Any]) -> tuple[str, int, str]:
	"""``(host, puerto, url_base)`` a los que deben apuntar los clientes."""
	listen = cfg.get("listen") or {}
	port = int(listen.get("port") or 8780)
	host = str(listen.get("host") or "127.0.0.1")
	client_host = "127.0.0.1" if host in {"0.0.0.0", "::", ""} else host
	return client_host, port, f"http://{client_host}:{port}/v1"


def catalog(cfg: dict[str, Any]) -> tuple[set[str], dict[int, list[str]]]:
	"""``(ids_del_catalogo, puerto_de_modelo -> ids)`` desde `models`."""
	ids: set[str] = set()
	backend_ports: dict[int, list[str]] = {}
	for model_id, spec in (cfg.get("models") or {}).items():
		if not isinstance(spec, dict):
			continue
		model_id = str(model_id)
		ids.add(model_id)
		name = spec.get("model_name")
		if name:
			ids.add(str(name))
		port = spec.get("port")
		if port is not None:
			backend_ports.setdefault(int(port), []).append(model_id)
	return ids, backend_ports


def _first_url(provider: dict[str, Any]) -> str:
	"""Extrae la URL base de un provider (Pi top-level; OpenCode `settings`/`options`)."""
	containers = [provider]
	for key in ("settings", "options", "config"):
		sub = provider.get(key)
		if isinstance(sub, dict):
			containers.append(sub)
	for container in containers:
		for key in ("baseUrl", "baseURL", "base_url"):
			value = container.get(key)
			if isinstance(value, str) and value.strip():
				return value.strip()
	return ""


def discover_clients(paths: list[tuple[str, Path]] | None = None) -> list[ClientProvider]:
	"""Lee los providers declarados en las configs de OpenCode y Pi.

	``paths`` permite pasar rutas alternativas en tests. Sin él usa las rutas
	oficiales de cada arnés (`get_harness_config_path`). Ficheros ausentes o
	ilegibles se omiten: el chequeo es best-effort y no tumba el CLI/doctor.
	"""
	if paths is None:
		paths = [
			("opencode", get_harness_config_path("opencode", "opencode.jsonc")),
			("opencode", get_harness_config_path("opencode", "opencode.json")),
			("pi", get_harness_config_path("pi", "models.json")),
		]
	clients: list[ClientProvider] = []
	for harness, raw_path in paths:
		path = Path(raw_path)
		if not path.is_file():
			continue
		try:
			text = path.read_text(encoding="utf-8")
			if path.suffix == ".jsonc":
				text = strip_jsonc_comments(text)
			data = json.loads(text)
		except (OSError, ValueError):
			continue
		if not isinstance(data, dict):
			continue
		if harness == "pi":
			providers = data.get("providers")
			if not isinstance(providers, dict):
				continue
			for name, prov in providers.items():
				if not isinstance(prov, dict):
					continue
				models = tuple(str(m.get("id")) for m in (prov.get("models") or []) if isinstance(m, dict) and m.get("id") is not None)
				clients.append(ClientProvider(harness, str(path), str(name), _first_url(prov), models))
		else:
			# OpenCode v2 usa `providers` (plural); versiones/ejemplos antiguos usaban `provider`.
			providers = data.get("providers")
			if not isinstance(providers, dict):
				providers = data.get("provider")
			if not isinstance(providers, dict):
				continue
			for name, prov in providers.items():
				if not isinstance(prov, dict):
					continue
				models_spec = prov.get("models")
				models = tuple(str(m) for m in models_spec.keys()) if isinstance(models_spec, dict) else ()
				clients.append(ClientProvider(harness, str(path), str(name), _first_url(prov), models))
	return clients


def _url_port(parsed) -> int | None:
	if parsed.port is not None:
		return int(parsed.port)
	if parsed.scheme == "http":
		return 80
	if parsed.scheme == "https":
		return 443
	return None


def find_drift(cfg: dict[str, Any], clients: list[ClientProvider]) -> list[dict[str, Any]]:
	"""Providers que deben usar el router y no lo hacen.

	Se considera deriva si:
	- el provider declara algún id del catálogo del router (`model` / `model_name`)
	y su URL base no es el endpoint del router; o
	- su URL base apunta a un puerto de modelo del catálogo (aunque los ids no
	coincidan, p. ej. una variante antigua).
	Los providers de nube u otros servicios locales ajenos al catálogo se ignoran.
	"""
	router_host, router_port, router_url = router_endpoint(cfg)
	ids, backend_ports = catalog(cfg)
	drift: list[dict[str, Any]] = []
	for client in clients:
		if not client.base_url:
			continue
		try:
			parsed = urlparse(client.base_url)
		except ValueError:
			continue
		port = _url_port(parsed)
		host = (parsed.hostname or "").lower()
		is_router = port == router_port and host in (_LOOPBACK_HOSTS | {router_host.lower()})
		if is_router:
			continue
		model_hit = sorted(set(client.models) & ids)
		direct_port = port in backend_ports if port is not None else False
		if not model_hit and not direct_port:
			continue
		drift.append(
			{
				"harness": client.harness,
				"path": client.path,
				"provider": client.provider,
				"base_url": client.base_url,
				"expected_url": router_url,
				"models": model_hit or sorted(client.models),
				"reason": "catalog_model" if model_hit else "backend_port",
				"backend_models": backend_ports.get(port, []) if port is not None else [],
			}
		)
	return drift


def inspect_clients(
	*,
	config_path: Path | None = None,
	router_config: dict[str, Any] | None = None,
	client_paths: list[tuple[str, Path]] | None = None,
	clients: list[ClientProvider] | None = None,
) -> dict[str, Any]:
	"""Resultado estructurado del chequeo de clientes del router local.

	Si no hay config local del router, `configured=False` (router opt-in: el
	chequeo no es un fallo). Si la config está corrupta, `error` lo describe.
	"""
	path = Path(config_path) if config_path is not None else router_config_path()
	cfg = router_config
	if cfg is None:
		if not path.is_file():
			return {
				"configured": False,
				"config_path": str(path),
				"router_url": None,
				"clients": [],
				"drift": [],
				"error": None,
			}
		try:
			cfg = json.loads(path.read_text(encoding="utf-8"))
		except (OSError, ValueError) as exc:
			return {
				"configured": False,
				"config_path": str(path),
				"router_url": None,
				"clients": [],
				"drift": [],
				"error": f"config ilegible: {exc}",
			}
	if not isinstance(cfg, dict):
		return {
			"configured": False,
			"config_path": str(path),
			"router_url": None,
			"clients": [],
			"drift": [],
			"error": "config ilegible: no es un objeto JSON",
		}
	found = clients if clients is not None else discover_clients(client_paths)
	_, _, router_url = router_endpoint(cfg)
	return {
		"configured": True,
		"config_path": str(path),
		"router_url": router_url,
		"clients": [
			{
				"harness": c.harness,
				"path": c.path,
				"provider": c.provider,
				"base_url": c.base_url,
				"models": list(c.models),
			}
			for c in found
		],
		"drift": find_drift(cfg, found),
		"error": None,
	}
