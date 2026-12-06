"""Inventario declarativo de modelos de Hugging Face y política de refresco.

Los modelos NO se actualizan sobre la marcha (ver `core/hf_policy.py`): este
módulo alimenta el trabajo programado del Janitor, que una vez cada N días
compara la revisión cacheada con la upstream y aplica solo lo que el manifiesto
autoriza.

Manifiesto (`${CONFIG_DIR}/hf_models.yaml`, seed en `seeds/settings/`):
	cada modelo declara `mode`:
	- `auto`: si hay revisión nueva, se descarga y se actualiza la caché.
	- `notify`: se detecta y se avisa (señal INFO); NO se descarga. Es el modo
	para modelos cuyo cambio altera datos ya escritos (embeddings: cambia el
	espacio vectorial y exige re-embedding; LLM: cambia la salida).
	- `off`: se ignora.

La decisión es por modelo, nunca implícita: un manifiesto vacío no descarga
nada.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

_MODES = {"auto", "notify", "off"}


@dataclass
class ModelSpec:
	repo: str
	role: str = ""
	mode: str = "notify"
	reason: str = ""
	revision: str = "main"


@dataclass
class ModelResult:
	repo: str
	mode: str
	cached: Optional[str] = None
	upstream: Optional[str] = None
	action: str = "up-to-date"
	error: Optional[str] = None

	def as_dict(self) -> Dict[str, Any]:
		return {
			"repo": self.repo,
			"mode": self.mode,
			"cached": self.cached,
			"upstream": self.upstream,
			"action": self.action,
			"error": self.error,
		}


def get_hf_cache_root() -> Path:
	"""Caché de `huggingface_hub` (`HF_HOME/hub` o `~/.cache/huggingface/hub`)."""
	home = os.environ.get("HF_HOME")
	base = Path(home) if home else Path.home() / ".cache" / "huggingface"
	return base / "hub"


def cache_ref_path(repo: str, revision: str = "main", root: Optional[Path] = None) -> Path:
	folder = "models--" + repo.replace("/", "--")
	return (root or get_hf_cache_root()) / folder / "refs" / revision


def _cache_roots() -> List[Path]:
	"""Cachés donde puede vivir un modelo: HF y la propia de fastembed.

	fastembed guarda sus ONNX en `FASTEMBED_CACHE_PATH` con el mismo layout
	`models--org--name/refs/main`, así que un solo lector sirve para ambas.
	"""
	roots = [get_hf_cache_root()]
	try:
		import red_pill.config as cfg

		fastembed = getattr(cfg, "FASTEMBED_CACHE_PATH", None)
		if fastembed:
			roots.append(Path(str(fastembed)))
	except Exception:
		pass

	unique: List[Path] = []
	seen = set()
	for root in roots:
		if str(root) not in seen:
			seen.add(str(root))
			unique.append(root)
	return unique


def cached_revision(repo: str, revision: str = "main") -> Optional[str]:
	"""Commit ya resuelto en la caché local (None si no está).

	Busca en todas las cachés conocidas y compara el nombre de carpeta sin
	distinguir mayúsculas: HF usa `models--Qdrant--…` y fastembed
	`models--qdrant--…` para el mismo repo.
	"""
	wanted = ("models--" + repo.replace("/", "--")).lower()
	for root in _cache_roots():
		direct = root / wanted
		candidates = [direct] if direct.is_dir() else []
		if not candidates:
			try:
				candidates = [path for path in root.glob("models--*") if path.name.lower() == wanted]
			except OSError:
				candidates = []
		for folder in candidates:
			try:
				value = (folder / "refs" / revision).read_text(encoding="utf-8").strip()
			except OSError:
				continue
			if value:
				return value
	return None


def manifest_path() -> Path:
	"""`${CONFIG_DIR}/hf_models.yaml` si existe; si no, el seed del repo."""
	import red_pill.config as cfg
	from red_pill.core.paths import get_config_dir

	operator = Path(get_config_dir()) / "hf_models.yaml"
	if operator.is_file():
		return operator
	app_root = Path(getattr(cfg, "APP_ROOT", "."))
	return app_root / "seeds" / "settings" / "hf_models.yaml"


def load_manifest(path: Optional[Path] = None) -> List[ModelSpec]:
	"""(Re)lee el manifiesto; un YAML roto devuelve lista vacía con warning."""
	import yaml

	target = Path(path) if path else manifest_path()
	try:
		data = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
	except FileNotFoundError:
		logger.warning(f"[HF-MODELS] manifiesto no encontrado: {target}")
		return []
	except Exception as exc:
		logger.error(f"[HF-MODELS] no se pudo leer {target}: {exc}")
		return []

	raw = data.get("models") if isinstance(data, dict) else None
	if not isinstance(raw, list):
		logger.warning(f"[HF-MODELS] {target}: 'models' debe ser una lista")
		return []

	specs: List[ModelSpec] = []
	for item in raw:
		if not isinstance(item, dict) or not item.get("repo"):
			logger.warning(f"[HF-MODELS] entrada inválida en {target}: {item!r}")
			continue
		mode = str(item.get("mode", "notify")).lower()
		if mode not in _MODES:
			logger.warning(f"[HF-MODELS] modo desconocido '{mode}' para {item['repo']}; se trata como notify")
			mode = "notify"
		specs.append(
			ModelSpec(
				repo=str(item["repo"]),
				role=str(item.get("role", "")),
				mode=mode,
				reason=str(item.get("reason", "")),
				revision=str(item.get("revision", "main")),
			)
		)
	return specs


def upstream_revision(repo: str, revision: str = "main") -> Optional[str]:
	"""Commit actual en el Hub. Importa `huggingface_hub` de forma perezosa."""
	from huggingface_hub import HfApi

	info = HfApi().model_info(repo, revision=revision)
	return getattr(info, "sha", None)


def decide(spec: ModelSpec, cached: Optional[str], upstream: Optional[str]) -> str:
	"""Acción para un modelo: up-to-date | download | notify | missing | skip."""
	if spec.mode == "off":
		return "skip"
	if not upstream:
		return "missing" if not cached else "notify"
	if cached == upstream:
		return "up-to-date"
	if spec.mode == "auto":
		return "download"
	return "notify"


def download(repo: str, revision: str) -> None:
	"""Descarga la revisión indicada y actualiza la caché."""
	from huggingface_hub import snapshot_download

	snapshot_download(repo_id=repo, revision=revision)


def refresh(
	apply: bool = True,
	specs: Optional[List[ModelSpec]] = None,
	upstream_lookup=None,
	cached_lookup=None,
	downloader=None,
) -> List[ModelResult]:
	"""Compara caché vs Hub y aplica lo autorizado por el manifiesto.

	Los hooks (`upstream_lookup`, `cached_lookup`, `downloader`) existen para
	tests herméticos; en producción usan el Hub y la caché reales.
	"""
	specs = specs if specs is not None else load_manifest()
	upstream_lookup = upstream_lookup or upstream_revision
	cached_lookup = cached_lookup or cached_revision
	downloader = downloader or download

	results: List[ModelResult] = []
	for spec in specs:
		result = ModelResult(repo=spec.repo, mode=spec.mode)
		try:
			result.cached = cached_lookup(spec.repo, spec.revision)
			result.upstream = upstream_lookup(spec.repo, spec.revision)
			result.action = decide(spec, result.cached, result.upstream)
			if result.action == "download":
				if apply:
					downloader(spec.repo, result.upstream)
					result.action = "downloaded"
				else:
					result.action = "would-download"
		except Exception as exc:
			result.error = f"{type(exc).__name__}: {exc}"
			result.action = "error"
			logger.warning(f"[HF-MODELS] {spec.repo}: {result.error}")
		results.append(result)
	return results


def state_path() -> Path:
	from red_pill.core.paths import get_state_dir

	return get_state_dir() / "hf_model_refresh.json"


def write_state(results: List[ModelResult], ran_at: Optional[float] = None) -> Path:
	"""Registra el pase (cadencia del Janitor y trazabilidad)."""
	import json

	path = state_path()
	payload = {
		"last_run_ts": float(ran_at if ran_at is not None else time.time()),
		"last_run_iso": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(ran_at if ran_at is not None else time.time())),
		"results": [r.as_dict() for r in results],
	}
	try:
		path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
	except OSError as exc:
		logger.warning(f"[HF-MODELS] no se pudo escribir {path}: {exc}")
	return path


def last_run_ts() -> float:
	import json

	try:
		return float(json.loads(state_path().read_text(encoding="utf-8")).get("last_run_ts", 0.0))
	except Exception:
		return 0.0


def summarize(results: List[ModelResult]) -> Dict[str, Any]:
	return {
		"checked": len(results),
		"downloaded": [r.repo for r in results if r.action == "downloaded"],
		"would_download": [r.repo for r in results if r.action == "would-download"],
		"available": [r.repo for r in results if r.action == "notify"],
		"missing": [r.repo for r in results if r.action == "missing"],
		"errors": [r.repo for r in results if r.action == "error"],
	}
