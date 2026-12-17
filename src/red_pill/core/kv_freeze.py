"""Freeze nativo de KV para el swap de GPU del router local (RFC-S04 F1).

Adaptador PolyStrata sobre `POST /slots/0?action=save|restore`, manifiesto
`redpill.kv-freeze/v1` y verificación fail-closed. El router orquesta el
ciclo lease → SAVE → unload → load → RESTORE; este módulo no conoce systemd ni
el lease.

Seguridad: el blob contiene la conversación completa. Los ficheros se crean
con modo 0600 en un directorio 0700; nunca se registran tokens ni contenido en
logs (solo métricas: tokens/bytes/ms y códigos de error).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

MANIFEST_SCHEMA = "redpill.kv-freeze/v1"
HIBERNATE_ENGINES = frozenset({"strata-poly", "strata"})
IDENTITY_FIELDS = (
	"model_id",
	"flavor",
	"kv",
	"n_ctx",
	"engine",
	"engine_version",
	"model_path",
	"mtp",
	"tokenizer_hash",
	"model_sha256",
)


class FreezeError(Exception):
	"""Fallo del freeze/restore que el router trata como fallback replay."""

	def __init__(self, message: str, *, reason: str = "", status: int | None = None):
		super().__init__(message)
		self.message = message
		self.reason = reason or "freeze_error"
		self.status = status


class FreezeUnavailable(FreezeError):
	"""El motor no soporta SAVE/RESTORE o no está en condiciones de hacerlo."""


class FreezeRefused(FreezeError):
	"""Guarda dura: sin presupuesto de disco para SAVE (SessionRefused 503)."""


class ManifestMismatch(FreezeError):
	"""El manifiesto o el blob no pasan la verificación; nunca se restaura."""


def _model_get(spec: Any, name: str, default: Any = None) -> Any:
	if isinstance(spec, dict):
		return spec.get(name, default)
	return getattr(spec, name, default)


def flavor_id(spec: Any) -> str:
	"""Identidad estable del flavor KV (coincide con la del RFC-S04)."""
	card = _model_get(spec, "card", {}) or {}
	flavor = card.get("flavor") if isinstance(card, dict) else {}
	if not isinstance(flavor, dict):
		flavor = {}
	scheme = str(flavor.get("kv") or "dense")
	context = int(_model_get(spec, "context", 0) or flavor.get("context") or 0)
	if scheme == "basinkv":
		index = str(flavor.get("index") or "-")
		quant = str(flavor.get("kv_quant") or "-")
		return f"{scheme}/{index}/{quant}/{context}"
	return f"{scheme}/{context}" if context > 0 else scheme


def kv_descriptor(spec: Any) -> dict[str, Any]:
	card = _model_get(spec, "card", {}) or {}
	flavor = card.get("flavor") if isinstance(card, dict) else {}
	if not isinstance(flavor, dict):
		flavor = {}
	scheme = str(flavor.get("kv") or "dense")
	if scheme == "basinkv":
		return {
			"scheme": scheme,
			"index": flavor.get("index"),
			"quant": flavor.get("kv_quant"),
		}
	return {"scheme": scheme, "index": None, "quant": None}


def model_identity(spec: Any) -> dict[str, Any]:
	"""Campos de identidad derivados de la config del router (sin tocar motor)."""
	card = _model_get(spec, "card", {}) or {}
	flavor = card.get("flavor") if isinstance(card, dict) else {}
	if not isinstance(flavor, dict):
		flavor = {}
	mtp_raw = flavor.get("mtp", card.get("mtp") if isinstance(card, dict) else None)
	mtp = bool(mtp_raw) if isinstance(mtp_raw, bool) else None
	return {
		"model_id": str(_model_get(spec, "id", "") or ""),
		"flavor": flavor_id(spec),
		"kv": kv_descriptor(spec),
		"n_ctx": int(_model_get(spec, "context", 0) or 0),
		"engine": str(_model_get(spec, "engine", "") or "strata-poly"),
		"mtp": mtp,
	}


def conversation_prefix_hash(messages: Any) -> str:
	"""Hash estable del prefijo de conversación (hasta el primer `user`).

	Sirve como clave de respaldo cuando el arnés no manda `session_id`: el
	sistema y el primer mensaje de usuario no cambian al añadir turnos, así que
	la clave se mantiene entre peticiones de la misma conversación.
	"""
	prefix: list[Any] = []
	if isinstance(messages, list):
		for message in messages:
			prefix.append(message)
			if isinstance(message, dict) and message.get("role") == "user":
				break
	raw = json.dumps(prefix, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
	return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def clean_session_id(raw: Any) -> str:
	if raw is None:
		return ""
	text = re.sub(r"[\x00-\x1f\x7f]", "", str(raw)).strip()
	return text[:256]


def session_ref(spec: Any, *, session_id: Any = None, messages: Any = None) -> dict[str, Any]:
	"""Referencia de sesión + clave `(session_id, model_id, flavor)`.

	`blob_id`/nombres derivan de la clave; el nombre del fichero nunca contiene
	el `session_id` en claro.
	"""
	model_id = str(_model_get(spec, "id", "") or "")
	flavor = flavor_id(spec)
	prefix_hash = conversation_prefix_hash(messages)
	sid = clean_session_id(session_id)
	if sid:
		source = "header"
	else:
		source = "prefix"
		sid = f"prefix:{prefix_hash[:16]}"
	key = f"{sid}|{model_id}|{flavor}"
	blob_id = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
	return {
		"session_id": sid,
		"source": source,
		"prefix_hash": prefix_hash,
		"model_id": model_id,
		"flavor": flavor,
		"key": key,
		"blob_id": blob_id,
		"blob_file": f"kv_{blob_id}.bin",
		"manifest_file": f"kv_{blob_id}.json",
	}


def sha256_file(path: Path) -> str:
	h = hashlib.sha256()
	with open(path, "rb") as fh:
		while True:
			chunk = fh.read(1024 * 1024)
			if not chunk:
				break
			h.update(chunk)
	return h.hexdigest()


def disk_free_bytes(path: Path) -> int:
	return int(shutil.disk_usage(path).free)


def ensure_freeze_dir(path: Path) -> Path:
	path.mkdir(parents=True, exist_ok=True)
	with contextlib.suppress(OSError):
		os.chmod(path, 0o700)
	return path


def write_manifest(path: Path, manifest: dict[str, Any]) -> None:
	"""Escritura atómica con permisos 0600."""
	ensure_freeze_dir(path.parent)
	tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
	payload = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
	try:
		with open(tmp, "w", encoding="utf-8") as fh:
			fh.write(payload)
		os.chmod(tmp, 0o600)
		os.replace(tmp, path)
	except OSError:
		with contextlib.suppress(OSError):
			tmp.unlink()
		raise


def read_manifest(path: Path) -> dict[str, Any]:
	try:
		raw = path.read_text(encoding="utf-8")
	except FileNotFoundError as exc:
		raise ManifestMismatch(f"manifiesto ausente: {path.name}", reason="manifest_missing") from exc
	except OSError as exc:
		raise ManifestMismatch(f"manifiesto ilegible: {exc}", reason="manifest_unreadable") from exc
	try:
		data = json.loads(raw)
	except ValueError as exc:
		raise ManifestMismatch("manifiesto no es JSON válido", reason="manifest_invalid") from exc
	if not isinstance(data, dict):
		raise ManifestMismatch("manifiesto no es un objeto", reason="manifest_invalid")
	if data.get("schema") != MANIFEST_SCHEMA:
		raise ManifestMismatch(f"schema desconocido: {data.get('schema')!r}", reason="manifest_schema")
	return data


def verify_manifest(
	manifest: dict[str, Any],
	fingerprint: dict[str, Any],
	blob_path: Path,
	*,
	hash_fn: Callable[[Path], str] = sha256_file,
) -> dict[str, Any]:
	"""Verifica identidad motor/modelo/KV, tamaño y sha256; nunca restaura a ciegas."""
	if manifest.get("schema") != MANIFEST_SCHEMA:
		raise ManifestMismatch(f"schema desconocido: {manifest.get('schema')!r}", reason="manifest_schema")
	for field in IDENTITY_FIELDS:
		want = manifest.get(field)
		have = fingerprint.get(field)
		if want != have:
			raise ManifestMismatch(
				f"identidad distinta en {field}: manifiesto={want!r} actual={have!r}",
				reason="manifest_mismatch",
			)
	blob_file = manifest.get("blob_file")
	if not isinstance(blob_file, str) or not blob_file or Path(blob_file).name != blob_file:
		raise ManifestMismatch("blob_file inválido en manifiesto", reason="manifest_invalid")
	if blob_path.name != blob_file:
		raise ManifestMismatch("el blob no corresponde al manifiesto", reason="manifest_mismatch")
	if not blob_path.is_file():
		raise ManifestMismatch("blob ausente", reason="blob_missing")
	try:
		size = blob_path.stat().st_size
	except OSError as exc:
		raise ManifestMismatch(f"blob ilegible: {exc}", reason="blob_unreadable") from exc
	if int(manifest.get("bytes") or 0) != size:
		raise ManifestMismatch(
			f"tamaño del blob distinto: manifiesto={manifest.get('bytes')} actual={size}",
			reason="size_mismatch",
		)
	want_sha = str(manifest.get("sha256") or "")
	have_sha = hash_fn(blob_path)
	if not want_sha or want_sha != have_sha:
		raise ManifestMismatch("sha256 del blob no coincide", reason="sha256_mismatch")
	return manifest


def discard_frozen(manifest_path: Path | None, blob_path: Path | None) -> None:
	"""Descarta blob+manifiesto (fallback replay o tras RESTORE correcto)."""
	for path in (blob_path, manifest_path):
		if path is not None:
			with contextlib.suppress(OSError):
				path.unlink()


async def adapter_fingerprint(adapter: Any) -> dict[str, Any]:
	return await adapter.fingerprint()


class PolyStrataHibernateAdapter:
	"""Adaptador PolyStrata (`/props` + `/slots/0?action=save|restore`)."""

	def __init__(
		self,
		spec: Any,
		client: Any,
		freeze_dir: Path,
		*,
		min_free_disk_mib: float = 4096.0,
		hash_fn: Callable[[Path], str] = sha256_file,
	):
		self.spec = spec
		self._client = client
		self.freeze_dir = Path(freeze_dir)
		self.min_free_disk_mib = float(min_free_disk_mib)
		self.hash_fn = hash_fn

	def _base_url(self) -> str:
		port = int(_model_get(self.spec, "port", 0) or 0)
		return f"http://127.0.0.1:{port}"

	def can_hibernate(self) -> bool:
		return str(_model_get(self.spec, "engine", "") or "strata-poly") in HIBERNATE_ENGINES

	def ensure_disk_room(self) -> None:
		ensure_freeze_dir(self.freeze_dir)
		free = disk_free_bytes(self.freeze_dir)
		need = int(self.min_free_disk_mib * 1024 * 1024)
		if free < need:
			raise FreezeRefused(
				f"sin margen de disco para SAVE: {free // (1024 * 1024)} MiB libres < {int(self.min_free_disk_mib)} MiB",
				reason="disk_shortfall",
			)

	async def fingerprint(self) -> dict[str, Any]:
		if not self.can_hibernate():
			raise FreezeUnavailable("motor sin adaptador de freeze", reason="engine_unsupported")
		try:
			resp = await self._client.get(f"{self._base_url()}/props", timeout=5.0)
		except Exception as exc:  # noqa: BLE001 — el adaptador nunca tumba el router
			raise FreezeUnavailable(f"GET /props falló: {exc}", reason="props_unreachable") from exc
		if resp.status_code != 200:
			raise FreezeUnavailable(f"GET /props HTTP {resp.status_code}", reason="props_error", status=resp.status_code)
		try:
			data = resp.json()
		except Exception as exc:  # noqa: BLE001
			raise FreezeUnavailable("GET /props no devolvió JSON", reason="props_invalid") from exc
		if not isinstance(data, dict):
			raise FreezeUnavailable("GET /props no es un objeto", reason="props_invalid")
		build_info = data.get("build_info")
		if not isinstance(build_info, str) or not build_info.strip():
			raise FreezeUnavailable("GET /props sin build_info", reason="props_invalid")
		model_path = data.get("model_path")
		ident = model_identity(self.spec)
		ident.update(
			{
				"engine_version": build_info.strip(),
				"model_path": str(model_path) if isinstance(model_path, str) and model_path else None,
				"model_sha256": None,
				"tokenizer_hash": None,
			}
		)
		return ident

	async def save_state(self, filename: str) -> dict[str, Any]:
		url = f"{self._base_url()}/slots/0?action=save"
		try:
			resp = await self._client.post(url, json={"filename": filename}, timeout=600.0)
		except Exception as exc:  # noqa: BLE001
			raise FreezeError(f"SAVE falló: {exc}", reason="save_unreachable") from exc
		if resp.status_code == 507:
			raise FreezeRefused("el motor rechazó SAVE por falta de disco (507)", reason="disk_shortfall", status=507)
		if resp.status_code == 501:
			raise FreezeUnavailable("el motor no soporta SAVE (501)", reason="slot_save_unsupported", status=501)
		if resp.status_code != 200:
			msg = _short_error(resp)
			raise FreezeError(f"SAVE HTTP {resp.status_code}: {msg}", reason="save_http", status=resp.status_code)
		data = _json_dict(resp)
		timings = data.get("timings") if isinstance(data.get("timings"), dict) else {}
		return {
			"tokens": int(data.get("n_saved") or 0),
			"bytes": int(data.get("n_written") or 0),
			"save_ms": float(timings.get("save_ms") or 0.0),
		}

	async def restore_state(self, filename: str) -> dict[str, Any]:
		url = f"{self._base_url()}/slots/0?action=restore"
		try:
			resp = await self._client.post(url, json={"filename": filename}, timeout=600.0)
		except Exception as exc:  # noqa: BLE001
			raise FreezeError(f"RESTORE falló: {exc}", reason="restore_unreachable") from exc
		if resp.status_code == 501:
			raise FreezeUnavailable("el motor no soporta RESTORE (501)", reason="slot_save_unsupported", status=501)
		if resp.status_code != 200:
			msg = _short_error(resp)
			raise FreezeError(f"RESTORE HTTP {resp.status_code}: {msg}", reason="restore_http", status=resp.status_code)
		data = _json_dict(resp)
		timings = data.get("timings") if isinstance(data.get("timings"), dict) else {}
		return {
			"tokens": int(data.get("n_restored") or 0),
			"bytes": int(data.get("n_read") or 0),
			"restore_ms": float(timings.get("restore_ms") or 0.0),
		}


def _json_dict(resp: Any) -> dict[str, Any]:
	try:
		data = resp.json()
	except Exception:  # noqa: BLE001
		return {}
	return data if isinstance(data, dict) else {}


def _short_error(resp: Any) -> str:
	data = _json_dict(resp)
	err = data.get("error")
	if isinstance(err, dict):
		return str(err.get("message") or err.get("code") or "")[:200]
	if isinstance(err, str):
		return err[:200]
	try:
		return resp.text[:200]
	except Exception:  # noqa: BLE001
		return ""


def utc_now_iso() -> str:
	return datetime.now(timezone.utc).isoformat(timespec="seconds")
