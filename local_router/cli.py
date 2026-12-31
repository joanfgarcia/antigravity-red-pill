"""CLI propio del router local (RFC-INFER-001 F2, D-06).

Fachada fina sobre la misma API HTTP/UDS que usan los clientes: salida humana
en texto por defecto y JSON exacto de la API con ``--json``. No importa
red-pill ni arranca motores.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import socket
import sys
import urllib.parse
from typing import Any

from local_router.paths import default_runtime_socket

DEFAULT_URL = "http://127.0.0.1:8780"


class CliError(RuntimeError):
	"""Error de transporte o de API; el CLI lo imprime y sale con 1."""


class _UnixHTTPConnection(http.client.HTTPConnection):
	def __init__(self, path: str, timeout: float) -> None:
		super().__init__("localhost", timeout=timeout)
		self._socket_path = path

	def connect(self) -> None:
		sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
		sock.settimeout(self.timeout)
		try:
			sock.connect(self._socket_path)
		except Exception:
			sock.close()
			raise
		self.sock = sock


class RouterAPIClient:
	"""Cliente mínimo TCP/UDS con el mismo envelope que ``inference_client``."""

	def __init__(self, *, url: str | None = None, socket_path: str | None = None, timeout: float = 30.0):
		if url and socket_path:
			raise ValueError("usa --url o --socket, no ambos")
		self.timeout = timeout
		self.socket_path: str | None = None
		self.host = "127.0.0.1"
		self.port = 8780
		if url:
			parts = urllib.parse.urlsplit(url)
			if parts.scheme != "http" or not parts.hostname:
				raise ValueError(f"URL inválida: {url!r}")
			self.host = parts.hostname
			self.port = parts.port or 80
		elif socket_path:
			self.socket_path = socket_path
		else:
			env_socket = (os.getenv("REDPILL_ROUTER_SOCKET") or "").strip()
			env_url = (os.getenv("REDPILL_ROUTER_URL") or "").strip()
			if env_socket:
				self.socket_path = env_socket
			elif env_url:
				parts = urllib.parse.urlsplit(env_url)
				self.host, self.port = parts.hostname or "127.0.0.1", parts.port or 80
			else:
				self.socket_path = default_runtime_socket()

	def request(self, method: str, path: str, body: dict[str, Any] | None = None, *, timeout: float | None = None) -> tuple[int, dict[str, Any]]:
		data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
		headers = {"Accept": "application/json"}
		if data is not None:
			headers["Content-Type"] = "application/json"
		conn: http.client.HTTPConnection
		if self.socket_path is not None:
			conn = _UnixHTTPConnection(self.socket_path, timeout or self.timeout)
		else:
			conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout or self.timeout)
		try:
			conn.request(method, path, body=data, headers=headers)
			resp = conn.getresponse()
			raw = resp.read()
			status = resp.status
		except (OSError, http.client.HTTPException, TimeoutError) as exc:
			where = self.socket_path or f"{self.host}:{self.port}"
			raise CliError(f"router no responde en {where}: {type(exc).__name__}") from None
		finally:
			conn.close()
		try:
			payload = json.loads(raw.decode("utf-8")) if raw else {}
		except (UnicodeDecodeError, ValueError):
			payload = {"error": {"message": raw.decode("utf-8", "replace")[:400] or f"HTTP {status}"}}
		if not isinstance(payload, dict):
			payload = {"data": payload}
		return status, payload


def _emit_json(payload: Any) -> None:
	print(json.dumps(payload, ensure_ascii=False, indent=2))


def _fail(status: int, payload: dict[str, Any]) -> int:
	err = payload.get("error") if isinstance(payload.get("error"), dict) else {}
	message = str(err.get("message") or err.get("code") or f"HTTP {status}")
	print(f"⛔ {message}", file=sys.stderr)
	return 1


def _cmd_status(args: argparse.Namespace, api: Any) -> int:
	status, payload = api.request("GET", "/status", timeout=10.0)
	if status != 200:
		return _fail(status, payload)
	if args.json:
		_emit_json(payload)
		return 0
	active = payload.get("active_model") or "-"
	in_flight = (payload.get("active_requests") or {}).get(active, 0) if active != "-" else 0
	print(f"modelo activo: {active}")
	print(f"peticiones en vuelo: {in_flight}")
	print(f"cargando: {payload.get('loading') or '-'}")
	lease = payload.get("lease")
	if isinstance(lease, dict):
		print(f"lease: {lease.get('lease_id')} · {lease.get('owner')} · {lease.get('purpose') or '-'}")
	else:
		print("lease: -")
	for unit, state in sorted((payload.get("units") or {}).items()):
		print(f"{unit:<34} {state}")
	stats = payload.get("stats") or {}
	if "vram_mib" in stats:
		print(f"{'GPU (nvidia-smi)':<34} {stats['vram_mib']} MiB")
	if "ram_mb" in stats:
		print(f"{'RAM usada (free)':<34} {stats['ram_mb']} MB")
	sessions = payload.get("sessions") or payload.get("paused_sessions") or []
	print(f"sesiones: {len(sessions)}")
	classifiers = payload.get("classifiers") or {}
	for cid, info in sorted(classifiers.items()):
		print(
			f"classifier {cid:<24} {info.get('adapter', '?')} · {info.get('unit_state') or '-'} "
			f"· req {info.get('requests', 0)} err {info.get('errors', 0)}"
		)
	return 0


def _cmd_models(args: argparse.Namespace, api: Any) -> int:
	status, payload = api.request("GET", "/v1/models", timeout=5.0)
	if status != 200:
		return _fail(status, payload)
	if args.json:
		_emit_json(payload)
		return 0
	rows = payload.get("data") or []
	if not rows:
		print("catálogo vacío")
		return 0
	width = max(len(str(row.get("id", ""))) for row in rows)
	print(f"{'MODELO':<{width}}  {'CTX':>7}  ESTADO")
	for row in rows:
		ctx = row.get("context_length") or row.get("max_model_len") or "?"
		print(f"{row.get('id', '?'):<{width}}  {ctx:>7}  {row.get('status', '?')}")
	return 0


def _cmd_catalog(args: argparse.Namespace, api: Any) -> int:
	status, payload = api.request("GET", "/v1/model-catalog", timeout=5.0)
	if status != 200:
		return _fail(status, payload)
	if args.json:
		_emit_json(payload)
		return 0
	rows = payload.get("models") or []
	if not rows:
		print("catálogo vacío")
		return 0
	width = max(len(str(row.get("id", ""))) for row in rows)
	print(f"{'MODELO':<{width}}  {'CTX':>7}  ESTADO   NOMBRE")
	for row in rows:
		print(
			f"{row.get('id', '?'):<{width}}  {row.get('context_window', '?'):>7}  "
			f"{row.get('status', '?'):<8} {row.get('name', '')}"
		)
	return 0


def _cmd_load(args: argparse.Namespace, api: Any) -> int:
	body: dict[str, Any] = {"model": args.model}
	if args.lease_id:
		body["lease_id"] = args.lease_id
	status, payload = api.request("POST", "/admin/load", body, timeout=300.0)
	if status != 200:
		return _fail(status, payload)
	if args.json:
		_emit_json(payload)
		return 0
	print(
		f"listo: {payload.get('model')} · 127.0.0.1:{payload.get('port')} "
		f"· ctx {payload.get('context')} · switch {payload.get('switch_ms')} ms"
	)
	return 0


def _cmd_unload(args: argparse.Namespace, api: Any) -> int:
	body: dict[str, Any] = {"force": bool(args.force)}
	if args.lease_id:
		body["lease_id"] = args.lease_id
	status, payload = api.request("POST", "/admin/unload", body, timeout=120.0)
	if status != 200:
		return _fail(status, payload)
	if args.json:
		_emit_json(payload)
		return 0
	units = payload.get("unloaded") or []
	for unit in units:
		print(f"parado {unit}")
	if not units:
		print("no había nada cargado")
	before = payload.get("before") or {}
	after = payload.get("after") or {}
	parts: list[str] = []
	if "vram_mib" in before:
		parts.append(f"VRAM {before['vram_mib']} → {after.get('vram_mib', '?')} MiB")
	if "ram_mb" in before:
		parts.append(f"RAM {before['ram_mb']} → {after.get('ram_mb', '?')} MB")
	if parts:
		print(" · ".join(parts))
	return 0


def _cmd_sessions(args: argparse.Namespace, api: Any) -> int:
	status, payload = api.request("GET", "/status", timeout=10.0)
	if status != 200:
		return _fail(status, payload)
	sessions = payload.get("sessions")
	if sessions is None:
		sessions = payload.get("paused_sessions") or []
	if args.json:
		_emit_json({"sessions": sessions})
		return 0
	if not sessions:
		print("sin sesiones")
		return 0
	print(f"{'SESIÓN':<36} {'MODELO':<24} {'CONTINUIDAD':<12} {'BYTES':>10} ESTADO")
	for row in sessions:
		print(
			f"{str(row.get('session_id') or '?'):<36} {str(row.get('model_id') or '?'):<24} "
			f"{str(row.get('continuity') or 'none'):<12} {int(row.get('bytes') or 0):>10} "
			f"{'activa' if row.get('active') else 'congelada'}"
		)
	return 0


def _cmd_session_drop(args: argparse.Namespace, api: Any) -> int:
	status, payload = api.request("POST", "/admin/sessions/drop", {"session_id": args.session_id}, timeout=20.0)
	if status != 200:
		return _fail(status, payload)
	if args.json:
		_emit_json(payload)
		return 0
	count = int(payload.get("dropped") or len(payload.get("removed") or []))
	print(f"sesión {args.session_id} limpiada ({count} checkpoint(s))")
	return 0


def _cmd_classify(args: argparse.Namespace, api: Any) -> int:
	body: dict[str, Any] = {"model": args.model, "input": args.text}
	if args.labels:
		body["labels"] = [item.strip() for item in args.labels.split(",") if item.strip()]
	if args.timeout_ms is not None:
		body["timeout_ms"] = args.timeout_ms
	status, payload = api.request("POST", "/v1/classify", body, timeout=(args.timeout_ms or 5000) / 1000.0 + 5.0)
	if status != 200:
		return _fail(status, payload)
	if args.json:
		_emit_json(payload)
		return 0
	print(f"modelo: {payload.get('model')} · {payload.get('latency_ms')} ms")
	print(json.dumps(payload.get("result"), ensure_ascii=False, sort_keys=True))
	for row in payload.get("labels") or []:
		if isinstance(row, dict):
			print(f"  {row.get('label')}: {row.get('score')}")
	return 0


def _cmd_lease(args: argparse.Namespace, api: Any) -> int:
	action = args.lease_action
	if action == "acquire":
		body: dict[str, Any] = {"owner": args.owner, "purpose": args.purpose or ""}
		if args.ttl_s is not None:
			body["ttl_s"] = args.ttl_s
		status, payload = api.request("POST", "/admin/lease", body, timeout=10.0)
	elif action == "renew":
		status, payload = api.request("POST", "/admin/lease/renew", {"lease_id": args.lease_id}, timeout=10.0)
	else:
		status, payload = api.request("POST", "/admin/lease/release", {"lease_id": args.lease_id}, timeout=60.0)
	if status != 200:
		return _fail(status, payload)
	if args.json:
		_emit_json(payload)
		return 0
	if action == "acquire":
		print(
			f"lease {payload.get('lease_id')} · {payload.get('owner')} "
			f"· ttl {payload.get('ttl_s')} s · expires_at {payload.get('expires_at')}"
		)
	elif action == "renew":
		print(f"lease {payload.get('lease_id')} renovado hasta {payload.get('expires_at')}")
	else:
		print(f"lease {args.lease_id} liberado (restored={payload.get('restored')})")
	return 0


def _add_common(parser: argparse.ArgumentParser) -> None:
	parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="salida JSON de la API")
	parser.add_argument("--url", default=argparse.SUPPRESS, help="URL TCP del router (default env/REDPILL_ROUTER_URL)")
	parser.add_argument("--socket", default=argparse.SUPPRESS, help="ruta UDS del router (default env/XDG)")


def build_parser() -> argparse.ArgumentParser:
	parser = argparse.ArgumentParser(prog="router", description="CLI del router local de inferencia")
	parser.add_argument("--json", action="store_true", default=False, help="salida JSON de la API")
	parser.add_argument("--url", default=None, help="URL TCP del router")
	parser.add_argument("--socket", default=None, help="ruta UDS del router")
	sub = parser.add_subparsers(dest="command", required=True)

	p = sub.add_parser("status", help="estado del router")
	_add_common(p)
	p.set_defaults(handler=_cmd_status)

	p = sub.add_parser("models", help="modelos del catálogo")
	_add_common(p)
	p.set_defaults(handler=_cmd_models)

	p = sub.add_parser("catalog", help="catálogo estándar")
	_add_common(p)
	p.set_defaults(handler=_cmd_catalog)

	p = sub.add_parser("load", help="carga un modelo")
	_add_common(p)
	p.add_argument("model")
	p.add_argument("--lease-id", default=None)
	p.set_defaults(handler=_cmd_load)

	p = sub.add_parser("unload", help="descarga modelos")
	_add_common(p)
	p.add_argument("--force", action="store_true")
	p.add_argument("--lease-id", default=None)
	p.set_defaults(handler=_cmd_unload)

	p = sub.add_parser("sessions", help="sesiones con checkpoint")
	_add_common(p)
	p.set_defaults(handler=_cmd_sessions)

	p = sub.add_parser("session", help="gestión de sesiones")
	_add_common(p)
	ssub = p.add_subparsers(dest="session_command", required=True)
	drop = ssub.add_parser("drop", help="borra checkpoints de una sesión")
	_add_common(drop)
	drop.add_argument("session_id")
	drop.set_defaults(handler=_cmd_session_drop)

	p = sub.add_parser("classify", help="clasificación genérica")
	_add_common(p)
	p.add_argument("model")
	p.add_argument("text")
	p.add_argument("--labels", default=None, help="etiquetas separadas por comas")
	p.add_argument("--timeout-ms", type=int, default=None)
	p.set_defaults(handler=_cmd_classify)

	p = sub.add_parser("lease", help="lease de GPU")
	_add_common(p)
	lsub = p.add_subparsers(dest="lease_action", required=True)
	acq = lsub.add_parser("acquire")
	_add_common(acq)
	acq.add_argument("owner")
	acq.add_argument("--purpose", default="")
	acq.add_argument("--ttl-s", type=float, default=None)
	acq.set_defaults(handler=_cmd_lease)
	ren = lsub.add_parser("renew")
	_add_common(ren)
	ren.add_argument("lease_id")
	ren.set_defaults(handler=_cmd_lease)
	rel = lsub.add_parser("release")
	_add_common(rel)
	rel.add_argument("lease_id")
	rel.set_defaults(handler=_cmd_lease)
	return parser


def main(argv: list[str] | None = None, *, client: Any | None = None) -> int:
	parser = build_parser()
	args = parser.parse_args(argv)
	if args.url and args.socket:
		print("⛔ usa --url o --socket, no ambos", file=sys.stderr)
		return 2
	api = client
	if api is None:
		try:
			api = RouterAPIClient(url=args.url, socket_path=args.socket)
		except ValueError as exc:
			print(f"⛔ {exc}", file=sys.stderr)
			return 2
	try:
		return int(args.handler(args, api))
	except CliError as exc:
		print(f"⛔ {exc}", file=sys.stderr)
		return 1


if __name__ == "__main__":
	raise SystemExit(main())
