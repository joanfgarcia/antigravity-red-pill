"""hf_model_refresh — refresco programado de modelos de Hugging Face.

El proceso normal NO habla con el Hub: `HF_OFFLINE=1` (ver
`red_pill/core/hf_policy.py`) y todo se carga de la caché. Este plugin es la
única vía de descarga, y solo una vez cada `interval_days` (default 7):

- respeta la cadencia con `state/hf_model_refresh.json` (el timer del Janitor
  es diario; el refresco no);
- lanza `scripts/hf_model_refresh.py` en un subproceso con `HF_OFFLINE=0`
  (el proceso del Janitor sigue en offline; la excepción no contamina);
- aplica lo que el manifiesto autoriza (`auto`) y, para lo que solo se avisa
  (`notify`, p. ej. embeddings), deja una señal INFO con la revisión nueva.

Un Hub inalcanzable no es un fallo del Janitor: se registra y se reintenta en
el siguiente pase.
"""

import json
import logging
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict

from red_pill.core import hf_models, hf_policy
from red_pill.swarm.agents.janitor_plugins.base import JanitorPlugin, bury_signal

logger = logging.getLogger(__name__)

DEFAULT_INTERVAL_DAYS = 7
DEFAULT_TIMEOUT_S = 180
SIGNAL_NAME = "hf_model_update_available"


class HFModelRefreshPlugin(JanitorPlugin):
	@property
	def name(self) -> str:
		return "hf_model_refresh"

	async def execute(self, janitor: Any, config_dict: dict, **kwargs) -> Dict[str, Any]:
		plugin_cfg = config_dict.get("plugins", {}).get(self.name, {})
		interval_days = float(plugin_cfg.get("interval_days", DEFAULT_INTERVAL_DAYS))

		last = hf_models.last_run_ts()
		elapsed_days = (time.time() - last) / 86400.0 if last else None
		if elapsed_days is not None and elapsed_days < interval_days:
			janitor.log(
				f"[Janitor] hf_model_refresh: en espera (último pase hace {elapsed_days:.1f} d; "
				f"cadencia {interval_days:g} d)."
			)
			return {
				"hf_refresh_status": "skipped",
				"hf_refresh_days_since": round(elapsed_days, 1),
			}

		janitor.log(f"[Janitor] hf_model_refresh: lanzando refresco (cadencia {interval_days:g} d)...")
		summary = self._run_worker(plugin_cfg, janitor)
		if summary is None:
			return {"hf_refresh_status": "failed"}

		available = summary.get("available") or []
		if available:
			message = "[HF] revisión nueva disponible (modo notify, no se descarga): " + ", ".join(available)
			self._signal(kwargs, message, diagnosis=",".join(available))
		else:
			bury_signal(SIGNAL_NAME, memory_manager=kwargs.get("memory_manager"))

		return {
			"hf_refresh_status": "ran",
			"hf_refresh_downloaded": len(summary.get("downloaded") or []),
			"hf_refresh_available": available,
			"hf_refresh_errors": summary.get("errors") or [],
		}

	def _run_worker(self, plugin_cfg: dict, janitor: Any):
		import red_pill.config as cfg

		app_root = Path(getattr(cfg, "APP_ROOT", Path(__file__).resolve().parents[5]))
		script = app_root / "scripts" / "hf_model_refresh.py"
		timeout_s = int(plugin_cfg.get("timeout_s", DEFAULT_TIMEOUT_S))
		try:
			proc = subprocess.run(
				[sys.executable, str(script), "--json"],
				cwd=str(app_root),
				env=hf_policy.download_env(),
				capture_output=True,
				text=True,
				timeout=timeout_s,
			)
		except subprocess.TimeoutExpired:
			janitor.log(f"[Janitor] hf_model_refresh: timeout ({timeout_s}s) — se reintenta en el próximo pase.")
			return None
		except Exception as exc:
			logger.warning(f"[Janitor] hf_model_refresh: no se pudo lanzar el worker: {exc}")
			return None

		if proc.returncode != 0:
			tail = (proc.stderr or "").strip().splitlines()[-3:]
			janitor.log(f"[Janitor] hf_model_refresh: worker rc={proc.returncode} — {' | '.join(tail)}")
			return None

		summary = self._last_json(proc.stdout)
		if summary is None:
			janitor.log("[Janitor] hf_model_refresh: el worker no devolvió JSON; se registra como fallo.")
		return summary

	@staticmethod
	def _last_json(stdout: str):
		for line in reversed((stdout or "").strip().splitlines()):
			line = line.strip()
			if line.startswith("{") and line.endswith("}"):
				try:
					return json.loads(line)
				except json.JSONDecodeError:
					continue
		return None

	@staticmethod
	def _signal(kwargs: dict, message: str, diagnosis: str) -> None:
		try:
			manager = kwargs.get("memory_manager")
			if manager is None:
				from red_pill.memory import MemoryManager

				manager = MemoryManager()
			manager.inject_signal(
				SIGNAL_NAME,
				intensity=2.0,
				signal_type="info",
				source="Janitor",
				message=message,
				diagnosis=diagnosis,
			)
		except Exception as exc:  # best-effort: el aviso nunca tumba el barrido
			logger.debug(f"[Janitor] no se pudo emitir {SIGNAL_NAME}: {exc}")
