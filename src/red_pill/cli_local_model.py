"""Modelo local (router S-06): catálogo, arranque y descarga desde el CLI.

El contrato vive en el router (`/v1/models`, `/status`, `/admin/load`,
`/admin/unload`) y este módulo es un cliente fino. La config del equipo
(unidades systemd, puertos, modelos instalados) no se versiona; el catálogo es
la fuente de verdad y cualquier id que esté en él se puede arrancar por nombre.

Uso:
	red-pill local-model [list]
	red-pill local-model status
	red-pill local-model check
	red-pill local-model load <model-id>
	red-pill local-model unload [--force]

La URL sale de `--url`, luego de `REDPILL_ROUTER_URL` y por defecto
`http://127.0.0.1:8780`. `unload` sigue funcionando con el router caído: cae a
`systemctl --user stop` de las unidades `polystrata-*` activas.
"""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import subprocess
import sys
from typing import Any

import httpx

DEFAULT_URL = "http://127.0.0.1:8780"
UNIT_GLOB = "polystrata-*.service"


class RouterUnreachable(RuntimeError):
	"""El router no está escuchando; el llamante decide si hay plan B."""

	def __init__(self, url: str, reason: str):
		super().__init__(f"{url}: {reason}")
		self.url = url
		self.reason = reason


def router_url(args: argparse.Namespace) -> str:
	return (getattr(args, "url", None) or os.getenv("REDPILL_ROUTER_URL") or DEFAULT_URL).rstrip("/")


def _request(
	args: argparse.Namespace,
	method: str,
	path: str,
	*,
	body: dict[str, Any] | None = None,
	timeout: float = 10.0,
) -> tuple[int, dict[str, Any]]:
	"""Una llamada al router. `(status, json)`; `RouterUnreachable` si no responde."""
	url = router_url(args)
	try:
		with httpx.Client(base_url=url, timeout=timeout) as client:
			resp = client.request(method, path, json=body)
	except httpx.HTTPError as exc:
		raise RouterUnreachable(url, type(exc).__name__) from None
	try:
		payload = resp.json()
	except ValueError:
		payload = {"error": {"message": resp.text or f"HTTP {resp.status_code}"}}
	if not isinstance(payload, dict):
		payload = {"data": payload}
	return resp.status_code, payload


def _unreachable(args: argparse.Namespace, exc: RouterUnreachable) -> None:
	print(f"⛔ router no responde en {exc.url} ({exc.reason})", file=sys.stderr)
	print("   arráncalo: systemctl --user start redpill-local-router.service", file=sys.stderr)
	raise SystemExit(1)


def _fail(code: int, payload: dict[str, Any]) -> None:
	err = payload.get("error") or {}
	message = err.get("message") or err.get("code") or f"HTTP {code}"
	print(f"⛔ {message}", file=sys.stderr)
	raise SystemExit(1)


# ── comandos (router) ───────────────────────────────────────────────────────


def cmd_list(args: argparse.Namespace) -> None:
	try:
		code, payload = _request(args, "GET", "/v1/models", timeout=5.0)
	except RouterUnreachable as exc:
		_unreachable(args, exc)
	if code != 200:
		_fail(code, payload)
	rows = payload.get("data") or []
	if not rows:
		print("catálogo vacío")
		return
	width = max(len(str(row.get("id", ""))) for row in rows)
	print(f"{'MODELO':<{width}}  {'CTX':>7}  ESTADO")
	for row in rows:
		ctx = row.get("context_length") or row.get("max_model_len") or "?"
		print(f"{row.get('id', '?'):<{width}}  {ctx:>7}  {row.get('status', '?')}")


def cmd_status(args: argparse.Namespace) -> None:
	try:
		code, payload = _request(args, "GET", "/status", timeout=10.0)
	except RouterUnreachable as exc:
		_unreachable(args, exc)
	if code != 200:
		_fail(code, payload)
	active = payload.get("active_model") or "-"
	in_flight = (payload.get("active_requests") or {}).get(active, 0) if active != "-" else 0
	print(f"modelo activo: {active}")
	print(f"peticiones en vuelo: {in_flight}")
	print(f"cargando: {payload.get('loading') or '-'}")
	for unit, state in sorted((payload.get("units") or {}).items()):
		print(f"{unit:<34} {state}")
	stats = payload.get("stats") or {}
	if "vram_mib" in stats:
		print(f"{'GPU (nvidia-smi)':<34} {stats['vram_mib']} MiB")
	if "ram_mb" in stats:
		print(f"{'RAM usada (free)':<34} {stats['ram_mb']} MB")


def cmd_check(args: argparse.Namespace) -> None:
	"""Verifica que los providers locales apunten al router, no al puerto del modelo."""
	from red_pill.local_router_clients import inspect_clients

	res = inspect_clients()
	if not res.get("configured"):
		if res.get("error"):
			print(f"⛔ router local: {res['error']} ({res['config_path']})", file=sys.stderr)
			raise SystemExit(1)
		print(f"router local no configurado ({res['config_path']}): nada que revisar")
		return
	drift = res.get("drift") or []
	if drift:
		for d in drift:
			print(
				f"⛔ {d['harness']} · provider '{d['provider']}' apunta a {d['base_url']} ({d['path']})",
				file=sys.stderr,
			)
			models = ", ".join(d.get("models") or []) or "-"
			print(f"   modelos: {models}; debe apuntar al router {d['expected_url']}", file=sys.stderr)
		print(f"   {len(drift)} provider(s) fuera del router; corrige su URL base.", file=sys.stderr)
		raise SystemExit(1)
	print(f"ok: clientes locales apuntan al router {res['router_url']} ({len(res.get('clients') or [])} providers revisados)")


def cmd_unload(args: argparse.Namespace) -> None:
	try:
		code, payload = _request(
			args,
			"POST",
			"/admin/unload",
			body={"force": bool(getattr(args, "force", False))},
			timeout=120.0,
		)
	except RouterUnreachable as exc:
		print(f"router no responde en {exc.url}; parando las unidades directamente", file=sys.stderr)
		_unload_direct()
		return
	if code != 200:
		_fail(code, payload)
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


def cmd_load(args: argparse.Namespace) -> None:
	try:
		code, payload = _request(
			args,
			"POST",
			"/admin/load",
			body={"model": args.model},
			timeout=300.0,
		)
	except RouterUnreachable as exc:
		_unreachable(args, exc)
	if code != 200:
		_fail(code, payload)
	print(
		f"listo: {payload.get('model')} · 127.0.0.1:{payload.get('port')} "
		f"· ctx {payload.get('context')} · switch {payload.get('switch_ms')} ms"
	)


# ── plan B: router caído ────────────────────────────────────────────────────


def _active_units() -> list[str]:
	proc = subprocess.run(
		["systemctl", "--user", "list-units", UNIT_GLOB, "--state=active", "--no-legend"],
		capture_output=True,
		text=True,
		timeout=10,
	)
	return [line.split()[0] for line in proc.stdout.splitlines() if line.split()]


def _gpu_mib() -> int | None:
	try:
		proc = subprocess.run(
			["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
			capture_output=True,
			text=True,
			timeout=2,
		)
		return int(proc.stdout.split()[0]) if proc.returncode == 0 and proc.stdout.strip() else None
	except (OSError, subprocess.SubprocessError, ValueError):
		return None


def _ram_mb() -> int | None:
	try:
		total = avail = None
		with open("/proc/meminfo", encoding="ascii") as fh:
			for line in fh:
				if line.startswith("MemTotal:"):
					total = int(line.split()[1])
				elif line.startswith("MemAvailable:"):
					avail = int(line.split()[1])
				if total is not None and avail is not None:
					break
		return (total - avail) // 1024 if total is not None and avail is not None else None
	except OSError:
		return None


def _unload_direct() -> None:
	"""Sin router: para las unidades activas por systemd (mismo efecto)."""
	if shutil.which("systemctl") is None:
		print("⛔ sin router y sin systemctl: para el modelo a mano", file=sys.stderr)
		raise SystemExit(1)
	before_gpu, before_ram = _gpu_mib(), _ram_mb()
	units = _active_units()
	if not units:
		print(f"no hay ningún modelo cargado (GPU {before_gpu or 0} MiB)")
		return
	for unit in units:
		print(f"parado {unit}")
		subprocess.run(["systemctl", "--user", "stop", unit], capture_output=True, timeout=90)
	after_gpu, after_ram = _gpu_mib(), _ram_mb()
	parts: list[str] = []
	if before_gpu is not None and after_gpu is not None:
		parts.append(f"VRAM {before_gpu} → {after_gpu} MiB")
	if before_ram is not None and after_ram is not None:
		parts.append(f"RAM {before_ram} → {after_ram} MB")
	if parts:
		print(" · ".join(parts))


_COMMANDS = {
	"list": cmd_list,
	"status": cmd_status,
	"check": cmd_check,
	"unload": cmd_unload,
	"load": cmd_load,
}


def handle_local_model(args: argparse.Namespace) -> None:
	"""Despacha `red-pill local-model [list|status|load|unload]`; sin verbo, lista."""
	logging.getLogger("httpx").setLevel(logging.WARNING)  # el CLI no necesita el log de cada GET
	cmd = getattr(args, "local_cmd", None) or "list"
	_COMMANDS[cmd](args)
