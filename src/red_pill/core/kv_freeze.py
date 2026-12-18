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
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, cast

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from red_pill.core.paths import get_config_dir

MANIFEST_SCHEMA = "redpill.kv-freeze/v1"
HIBERNATE_ENGINES = frozenset({"strata-poly", "strata"})
ENCRYPTION_ALG = "aes-256-gcm"
ENCRYPTION_MAGIC = b"RPKFC\x01"
ENCRYPTION_NONCE_LEN = 12
ENCRYPTION_CHUNK_BYTES = 4 * 1024 * 1024
PRIORITY_RANKS = {"interactive": 0, "foreground": 1, "batch": 2}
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


def _hkdf_key(master: bytes) -> bytes:
	return HKDF(
		algorithm=hashes.SHA256(),
		length=32,
		salt=b"redpill-kv-freeze/v1",
		info=b"aes-256-gcm",
	).derive(master)


def _write_key_file(path: Path) -> bytes:
	path.parent.mkdir(parents=True, exist_ok=True)
	master = os.urandom(32)
	tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
	fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
	try:
		with os.fdopen(fd, "wb") as fh:
			fh.write(master)
			fh.flush()
			os.fsync(fh.fileno())
		os.replace(tmp, path)
	except OSError:
		with contextlib.suppress(OSError):
			tmp.unlink()
		raise
	return master


def resolve_freeze_key(
	key_file: str | Path | None = None,
	*,
	config_dir: Path | None = None,
) -> tuple[bytes, str]:
	"""Clave AES-256 del freeze y su origen (`vault` | `file` | `ephemeral`).

	Prioridad: `key_file` explícito (se crea 0600 si falta); seed del Búnker
	(`<config>/vault.seed`, HKDF-SHA256); clave efímera persistente 0600 en
	`<config>/kv_freeze.key`. La clave nunca se registra en logs.
	"""
	cfg_dir = Path(config_dir) if config_dir is not None else get_config_dir()
	if key_file:
		path = Path(os.path.expanduser(str(key_file)))
		if path.is_file():
			try:
				master = path.read_bytes()
			except OSError as exc:
				raise FreezeError(f"clave de freeze ilegible: {exc}", reason="key_unreadable") from exc
			source = "file"
		else:
			try:
				master = _write_key_file(path)
			except OSError as exc:
				raise FreezeError(f"no se pudo crear clave de freeze: {exc}", reason="key_unwritable") from exc
			source = "file"
	else:
		seed = cfg_dir / "vault.seed"
		if seed.is_file():
			try:
				master = seed.read_bytes()
			except OSError as exc:
				raise FreezeError(f"seed del Búnker ilegible: {exc}", reason="key_unreadable") from exc
			source = "vault"
		else:
			eph = cfg_dir / "kv_freeze.key"
			try:
				if eph.is_file():
					master = eph.read_bytes()
				else:
					master = _write_key_file(eph)
			except OSError as exc:
				raise FreezeError(f"no se pudo resolver clave efímera: {exc}", reason="key_unwritable") from exc
			source = "ephemeral"
	if len(master) < 16:
		raise FreezeError("clave de freeze demasiado corta", reason="key_invalid")
	return _hkdf_key(master), source


def _chunk_nonce(base: bytes, counter: int) -> bytes:
	ctr = (counter & ((1 << 96) - 1)).to_bytes(ENCRYPTION_NONCE_LEN, "big")
	return bytes(a ^ b for a, b in zip(base, ctr))


def encrypt_file(path: Path, key: bytes, *, blob_file: str) -> dict[str, Any]:
	"""Cifra `path` in-place con AES-256-GCM por chunks (4 MiB) y cabecera MAGIC.

	Devuelve `{alg, chunk_mib, plaintext_bytes, bytes}`; el fichero resultante
	queda 0600 y sin el texto plano de la KV.
	"""
	aes = AESGCM(key)
	base = os.urandom(ENCRYPTION_NONCE_LEN)
	tmp = path.with_name(f".{path.name}.{os.getpid()}.enc.tmp")
	plaintext_bytes = 0
	counter = 0
	try:
		with open(path, "rb") as src:
			fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
			with os.fdopen(fd, "wb") as dst:
				dst.write(ENCRYPTION_MAGIC)
				dst.write(base)
				while True:
					chunk = src.read(ENCRYPTION_CHUNK_BYTES)
					if not chunk:
						break
					plaintext_bytes += len(chunk)
					aad = blob_file.encode("utf-8") + b":" + counter.to_bytes(8, "big")
					ct = aes.encrypt(_chunk_nonce(base, counter), chunk, aad)
					dst.write(len(ct).to_bytes(4, "big"))
					dst.write(ct)
					counter += 1
				dst.flush()
				os.fsync(dst.fileno())
		os.replace(tmp, path)
		with contextlib.suppress(OSError):
			os.chmod(path, 0o600)
	except Exception:
		with contextlib.suppress(OSError):
			tmp.unlink()
		raise
	return {
		"alg": ENCRYPTION_ALG,
		"chunk_mib": ENCRYPTION_CHUNK_BYTES // (1024 * 1024),
		"plaintext_bytes": plaintext_bytes,
		"bytes": path.stat().st_size,
	}


def decrypt_file(path: Path, key: bytes, out_path: Path, *, blob_file: str) -> int:
	"""Descifra un blob cifrado por `encrypt_file` a `out_path` (0600).

	Fail-closed: cabecera inválida, truncado o tag incorrecto → `FreezeError`
	y se borra el temporal.
	"""
	aes = AESGCM(key)
	tmp = out_path.with_name(f".{out_path.name}.{os.getpid()}.tmp")
	written = 0
	try:
		with open(path, "rb") as src:
			magic = src.read(len(ENCRYPTION_MAGIC))
			if magic != ENCRYPTION_MAGIC:
				raise FreezeError("blob no cifrado o cabecera desconocida", reason="decrypt_failed")
			base = src.read(ENCRYPTION_NONCE_LEN)
			if len(base) != ENCRYPTION_NONCE_LEN:
				raise FreezeError("blob cifrado truncado (nonce)", reason="decrypt_failed")
			fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
			with os.fdopen(fd, "wb") as dst:
				counter = 0
				while True:
					hdr = src.read(4)
					if not hdr:
						break
					if len(hdr) != 4:
						raise FreezeError("blob cifrado truncado (longitud)", reason="decrypt_failed")
					n = int.from_bytes(hdr, "big")
					if n <= 16 or n > ENCRYPTION_CHUNK_BYTES + 16:
						raise FreezeError("blob cifrado con chunk inválido", reason="decrypt_failed")
					ct = src.read(n)
					if len(ct) != n:
						raise FreezeError("blob cifrado truncado (chunk)", reason="decrypt_failed")
					aad = blob_file.encode("utf-8") + b":" + counter.to_bytes(8, "big")
					try:
						pt = aes.decrypt(_chunk_nonce(base, counter), ct, aad)
					except Exception as exc:  # noqa: BLE001 — InvalidTag/clave mala
						raise FreezeError("descifrado falló (clave o blob inválido)", reason="decrypt_failed") from exc
					dst.write(pt)
					written += len(pt)
					counter += 1
				dst.flush()
				os.fsync(dst.fileno())
		os.replace(tmp, out_path)
		with contextlib.suppress(OSError):
			os.chmod(out_path, 0o600)
	except Exception:
		with contextlib.suppress(OSError):
			tmp.unlink()
		raise
	return written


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
	require_encryption: bool = False,
) -> dict[str, Any]:
	"""Verifica identidad motor/modelo/KV, tamaño y sha256; nunca restaura a ciegas."""
	if manifest.get("schema") != MANIFEST_SCHEMA:
		raise ManifestMismatch(f"schema desconocido: {manifest.get('schema')!r}", reason="manifest_schema")
	enc = manifest.get("encryption")
	if enc is not None:
		if not isinstance(enc, dict) or enc.get("alg") != ENCRYPTION_ALG:
			raise ManifestMismatch(f"cifrado no soportado: {enc!r}", reason="encryption_unsupported")
	elif require_encryption:
		raise ManifestMismatch("manifiesto sin cifrado declarado (G9)", reason="manifest_unencrypted")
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


def normalize_priority(raw: Any, default: str = "interactive") -> str:
	"""Clase de prioridad válida (`interactive` > `foreground` > `batch`)."""
	if raw is None or raw == "":
		return default
	value = str(raw).strip().lower()
	if value not in PRIORITY_RANKS:
		raise ValueError(f"priority inválida: {raw!r} (usa interactive|foreground|batch)")
	return value


def priority_rank(priority: Any) -> int:
	return PRIORITY_RANKS.get(str(priority or "").strip().lower(), PRIORITY_RANKS["foreground"])


def manifest_timestamp(manifest: dict[str, Any]) -> float:
	"""Última actividad conocida del checkpoint (epoch seconds)."""
	for field in ("last_used_at", "updated_at", "created_at"):
		value = manifest.get(field)
		if value is None:
			continue
		if isinstance(value, (int, float)):
			return float(value)
		try:
			return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
		except ValueError:
			continue
	return 0.0


def session_key_from_manifest(manifest: dict[str, Any]) -> str:
	"""Reconstruye la clave `(session_id, model_id, flavor)` de un manifiesto."""
	return f"{manifest.get('session_id') or ''}|{manifest.get('model_id') or ''}|{manifest.get('flavor') or ''}"


def manifest_summary(manifest: dict[str, Any], *, manifest_file: str | None = None) -> dict[str, Any]:
	out = {
		"session_id": manifest.get("session_id"),
		"session_source": manifest.get("session_source"),
		"prefix_hash": manifest.get("prefix_hash"),
		"model_id": manifest.get("model_id"),
		"flavor": manifest.get("flavor"),
		"tokens": manifest.get("tokens"),
		"bytes": manifest.get("bytes"),
		"plaintext_bytes": manifest.get("plaintext_bytes"),
		"sha256": manifest.get("sha256"),
		"priority": manifest.get("priority") or "interactive",
		"encrypted": bool(manifest.get("encryption")),
		"encryption": manifest.get("encryption"),
		"generation": manifest.get("generation"),
		"created_at": manifest.get("created_at"),
		"updated_at": manifest.get("updated_at"),
		"last_used_at": manifest.get("last_used_at"),
		"owner": manifest.get("owner"),
		"lease_id": manifest.get("lease_id"),
		"swap_id": manifest.get("swap_id"),
	}
	if manifest_file is not None:
		out["manifest_file"] = manifest_file
		if isinstance(manifest.get("blob_file"), str):
			out["blob_file"] = manifest.get("blob_file")
	return out


def prune_freeze_dir(
	freeze_dir: Path,
	*,
	ttl_hours: float = 24.0,
	max_disk_mib: float = 20480.0,
	protect_blob_ids: set[str] | None = None,
	now: float | None = None,
) -> dict[str, Any]:
	"""Limpia temporales, aplica TTL y evicción LRU por prioridad bajo presupuesto.

	- `protect_blob_ids` (ids `kv_<id>` sin extensión) no se evictan: es la sesión que se acaba de congelar/guardar.
	- Evicción: primero expirados por TTL (`last_used_at`/`updated_at`/`created_at`), luego por presupuesto: `batch` antes que `foreground` antes que `interactive` y, dentro de cada clase, el menos usado primero (LRU).
	- Borra blobs huérfanos y restos `rp-restore-*.bin` tras un fallo.
	"""
	protect = set(protect_blob_ids or set())
	now_ts = float(now) if now is not None else time.time()
	ttl_s = max(0.0, float(ttl_hours)) * 3600.0
	max_bytes = max(0, int(float(max_disk_mib) * 1024 * 1024)) if max_disk_mib and float(max_disk_mib) > 0 else 0
	report: dict[str, Any] = {
		"removed": [],
		"invalid": [],
		"bytes_freed": 0,
		"remaining_bytes": 0,
		"remaining_sessions": 0,
		"max_bytes": max_bytes,
		"ttl_hours": float(ttl_hours),
	}
	if not freeze_dir.is_dir():
		return report
	for tmp in list(freeze_dir.glob("rp-restore-*.bin")):
		with contextlib.suppress(OSError):
			tmp.unlink()
	for tmp in list(freeze_dir.glob(".*.tmp")):
		with contextlib.suppress(OSError):
			tmp.unlink()
	entries: list[dict[str, Any]] = []
	referenced: set[str] = set()
	for path in sorted(freeze_dir.glob("kv_*.json")):
		try:
			manifest = read_manifest(path)
		except FreezeError:
			report["invalid"].append(path.name)
			with contextlib.suppress(OSError):
				path.unlink()
			continue
		blob_file = manifest.get("blob_file")
		if not isinstance(blob_file, str) or not blob_file or Path(blob_file).name != blob_file:
			report["invalid"].append(path.name)
			with contextlib.suppress(OSError):
				path.unlink()
			continue
		blob_path = freeze_dir / blob_file
		if not blob_path.is_file():
			with contextlib.suppress(OSError):
				path.unlink()
			report["removed"].append({"manifest_file": path.name, "blob_file": blob_file, "reason": "blob_missing", "bytes": 0})
			continue
		blob_id = path.stem[3:] if path.stem.startswith("kv_") else path.stem
		try:
			manifest_bytes = path.stat().st_size
			blob_bytes = blob_path.stat().st_size
		except OSError:
			continue
		referenced.add(blob_file)
		entries.append(
			{
				"manifest_path": path,
				"manifest_file": path.name,
				"blob_path": blob_path,
				"blob_file": blob_file,
				"blob_id": blob_id,
				"priority": manifest.get("priority") or "interactive",
				"last_used": manifest_timestamp(manifest),
				"total_bytes": manifest_bytes + blob_bytes,
				"protected": blob_id in protect or blob_file in protect,
			}
		)

	def _evict(entry: dict[str, Any], reason: str) -> None:
		size = entry["total_bytes"]
		discard_frozen(entry["manifest_path"], entry["blob_path"])
		report["removed"].append(
			{
				"session_id": None,
				"manifest_file": entry["manifest_file"],
				"blob_file": entry["blob_file"],
				"reason": reason,
				"bytes": size,
			}
		)
		report["bytes_freed"] += size

	if ttl_s > 0:
		for entry in sorted(entries, key=lambda e: e["last_used"]):
			if entry["protected"]:
				continue
			if now_ts - entry["last_used"] > ttl_s:
				_evict(entry, "ttl")
				entries.remove(entry)
	total = sum(e["total_bytes"] for e in entries)
	if max_bytes > 0 and total > max_bytes:
		candidates = [e for e in entries if not e["protected"]]
		candidates.sort(key=lambda e: (-priority_rank(e["priority"]), e["last_used"]))
		for entry in candidates:
			if total <= max_bytes:
				break
			_evict(entry, "lru")
			entries.remove(entry)
			total -= entry["total_bytes"]
	# blobs huérfanos (sin manifiesto válido)
	for blob in freeze_dir.glob("kv_*.bin"):
		if blob.name in referenced:
			continue
		if any(blob.name == e["blob_file"] for e in entries):
			continue
		if blob.name.endswith((".tmp", ".enc.tmp")):
			continue
		with contextlib.suppress(OSError):
			blob.unlink()
			report["removed"].append({"manifest_file": None, "blob_file": blob.name, "reason": "orphan", "bytes": 0})
	report["remaining_bytes"] = sum(e["total_bytes"] for e in entries)
	report["remaining_sessions"] = len(entries)
	return report


async def adapter_fingerprint(adapter: Any) -> dict[str, Any]:
	return cast(dict[str, Any], await adapter.fingerprint())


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
		raw_timings = data.get("timings")
		timings = raw_timings if isinstance(raw_timings, dict) else {}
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
		raw_timings = data.get("timings")
		timings = raw_timings if isinstance(raw_timings, dict) else {}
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
		return str(resp.text)[:200]
	except Exception:  # noqa: BLE001
		return ""


def utc_now_iso() -> str:
	return datetime.now(timezone.utc).isoformat(timespec="seconds")
