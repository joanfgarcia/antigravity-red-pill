"""ResumableJobDriver — contrato de paso atómico del Centralized Job Manager.

Un driver convierte un trabajo pesado en una secuencia de steps atómicos:
pausar = no invocar el siguiente step(); jamás se interrumpe una transacción
a medias. El runner persiste `new_checkpoint` tras cada step, por lo que un
crash entre step y persistencia re-ejecuta como mucho UN step (at-least-once):
cada step() debe ser idempotente o tolerante a re-ejecución.

Política de timeout (RFC ScriptJobDriver §4c): vive AQUÍ, no en cada driver.
Es un detector de cuelgue, no un SLA — cotas generosas, adaptativas al
historial del propio job y duplicadas por intento.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Dict, Optional

from red_pill.core.progress import atomic_write_text as _atomic_write_text

logger = logging.getLogger(__name__)

# Vars de POLÍTICA: el bloque `env:` de una receta NO puede pisarlas — un payload no
# debe poder ensanchar el confín de escritura/caché del harness (§7). Filtrmos por
# PREFIJO (`RP_`/`REDPILL_`) + nombres explícitos: permite vars legítimas de receta
# (CUDA_VISIBLE_DEVICES, PYTHONPATH…) y bloquea las de política.
RESERVED_JOB_ENV_PREFIXES = ("RP_", "REDPILL_")
RESERVED_JOB_ENV = frozenset(
	{
		"IA_DIR",
		"MEMENTO_ROOT",
		"HF_HOME",
		"LAYA_VENV",
		"LLMTOOLS_VENV",
		"OUTDIR",
		"IMAGE_FORGE_HOME",
		"AUDIO_FORGE_HOME",
		"MUSIC_FORGE_HOME",
	}
)


def sanitize_job_env(raw: Any) -> Dict[str, str]:
	"""Filtra el bloque `env:` de una receta quitando las vars reservadas de política."""
	return {str(k): str(v) for k, v in (raw or {}).items() if str(k) not in RESERVED_JOB_ENV and not str(k).startswith(RESERVED_JOB_ENV_PREFIXES)}


@dataclass
class StepOutcome:
	"""Resultado de un step atómico."""

	completed: bool
	new_checkpoint: Dict[str, Any] = field(default_factory=dict)
	summary: str = ""
	progress: Optional[Dict[str, Any]] = None  # { current, total, percent, ... }
	concurrency: Optional[Dict[str, Any]] = None  # informativo: {parallel_stages, max_parallel_level, actually_parallel}
	pause_requested: bool = False  # el driver pidió pausa a mitad de step (el checkpoint ya incluye lo completado)
	# El step terminó su recorrido pero NO hizo el trabajo: ninguna etapa ejecutada
	# (todas degradadas por on_fail=warn). El runner lo sella como fallo, no éxito.
	failed: bool = False
	# Terminó y el resultado sirve, pero ALGUNA etapa degradó (on_fail=warn). El
	# runner lo sella como DEGRADED (terminal, desbloquea hijos, se entrega y
	# cuenta como dolor): «completado con algo que mirar» (D-01, 1-dic).
	degraded: bool = False


class JobDeferred(Exception):
	"""El entorno no está disponible (VRAM ocupada, IDE cerrado, SIP caído).

	El runner devuelve el job a PENDING SIN incrementar attempts (regla R1):
	el disyuntor de frustración es para fallos reales del job, no del entorno.

	`checkpoint` (opcional) es el estado que el driver quiere persistir ANTES de
	deferir (p.ej. el techo de pared por compuesto: `deferred_by_budget` y las
	hojas de fan-out diferidas). El runner lo guarda antes de devolver a PENDING,
	de modo que el contador de diferidos jamás queda silenciado (D-NB-07/13).
	"""

	def __init__(self, reason: str, checkpoint: Optional[Dict[str, Any]] = None):
		self.reason = reason
		self.checkpoint = checkpoint
		super().__init__(reason)


class JobPauseRequested(Exception):
	"""El satélite pide la pausa del operador (declarada vía `pause_exit_code`).

	No es fallo ni deferral: el trabajo llegó a un punto que exige juicio humano
	(un examen suspendido K veces, un umbral de calidad no alcanzado). El runner
	sella PAUSED con el checkpoint intacto y CERO intentos quemados; se reanuda
	con `red-pill job resume` cuando el operador haya revisado.
	"""

	def __init__(self, reason: str):
		self.reason = reason
		super().__init__(reason)


def build_pause_probe(job_id: str, gate: Any = None):
	"""Sonda de pausa a mitad de step para fases largas (p.ej. el drenaje de
	consolidación del sueño).

	Devuelve un callable que consulta el estado del job en la cola y lanza
	`JobPauseRequested` si el operador solicitó pausa (PAUSING) mientras el step
	está en vuelo. El runner lo sella PAUSED con el checkpoint intacto y cero
	intentos. Devuelve None si no hay job_id (fases one-shot sin dueño).

	`gate` (opcional) es el `_GroupPauseGate` del grupo paralelo del DAG: cuando
	existe, la pausa SOLO se honra si TODAS las etapas aún en vuelo del grupo son
	`pausable`; si alguna no lo es, la sonda registra la solicitud y el grupo la
	reevalúa en cada frontera de completación (el trabajo ya hecho se preserva).
	Sin gate (etapas secuenciales) la pausa es inmediata en el siguiente tick.
	"""
	if not job_id:
		return None

	def _probe() -> None:
		from red_pill.cognitive.queue_manager import CognitiveQueueManager

		task = CognitiveQueueManager().get_task(job_id)
		if not (task and task.get("status") == "PAUSING"):
			return
		if gate is not None:
			gate.request_pause()
			if not gate.can_pause():
				return
		raise JobPauseRequested(f"pausa del operador a mitad de fase (job {job_id[:8]})")

	return _probe


class JobStepTimeout(Exception):
	"""El step excedió su cota de tiempo y fue abatido como cgroup completo.

	Es un fallo real (attempts++), pero con rastro forense: el runner escribe
	la cota, la media observada y el intento en el log del job, en `error_log`
	y en la marca `dirty_kill` del checkpoint, para poder recalibrar después.
	"""

	def __init__(self, elapsed_s: float, bound_s: int, ema_s: float, attempt: int):
		self.elapsed_s = elapsed_s
		self.bound_s = bound_s
		self.ema_s = ema_s
		self.attempt = attempt
		super().__init__(
			f"step abatido por timeout tras {elapsed_s / 60:.1f} min (cota {bound_s / 60:.1f} min, media {ema_s / 60:.1f} min, intento {attempt})"
		)

	def forensics(self) -> Dict[str, Any]:
		"""Datos para la marca `dirty_kill` — con esto se recalibra la cota."""
		return {
			"reason": "timeout",
			"elapsed_s": round(self.elapsed_s),
			"bound_s": self.bound_s,
			"ema_s": round(self.ema_s),
			"attempt": self.attempt,
		}


def human_duration(seconds: float) -> str:
	"""Duración legible sin mentir por redondeo: segundos, minutos u horas."""
	seconds = float(seconds or 0)
	if seconds < 90:
		return f"{seconds:.0f} s"
	if seconds < 5400:
		return f"{seconds / 60:.1f} min"
	return f"{seconds / 3600:.1f} h"


def job_log_path(job_id: str) -> Path:
	"""Log por job. Un driver genérico no puede tragarse la salida del hijo:
	sin esto, el error real se pierde detrás del banner del envoltorio."""
	from red_pill.core.paths import get_state_dir

	return get_state_dir() / "jobs" / f"{(job_id or 'unbound')[:8]}.log"


def append_job_log(job_id: str, message: str) -> None:
	"""Anota una línea del runner en el log del job (best-effort, nunca rompe el step)."""
	try:
		path = job_log_path(job_id)
		path.parent.mkdir(parents=True, exist_ok=True)
		with open(path, "a", encoding="utf-8") as log_file:
			log_file.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}\n")
	except Exception:
		pass


def inject_llm_env(payload: Dict[str, Any], job_id: str = "", cwd: str = "") -> Dict[str, str]:
	"""Traduce el bloque `llm:` de un recipe a env RP_LLM_* para el proceso hijo.

	AD-030: `llm: {task, model, thinking | custom |
	experimental | context_file}`. Los campos simples (task/model/thinking)
	viajan como variables; los bloques anidados (custom/experimental) se
	escriben en un fichero de contexto `state/jobs/<job_id>/llm.json` y el env
	lleva solo `RP_LLM_CONTEXT_FILE`. `llm.context_file` (por referencia) se
	valida (JSON válido) y pasa tal cual — excluyente con el bloque inline.

	Un job sin `llm:` no devuelve nada (el hijo cae al default del daemon).
	"""
	llm = payload.get("llm") or {}
	env: Dict[str, str] = {}
	if not isinstance(llm, dict) or not llm:
		return env

	ref = (llm.get("context_file") or "").strip()
	inline = {k: v for k, v in llm.items() if k != "context_file" and v not in (None, "", {}, [])}
	if ref and inline:
		raise ValueError("llm.context_file es excluyente con el bloque llm: inline (L4)")
	if ref:
		path = Path(ref)
		if not path.is_absolute():
			path = Path(cwd or os.getcwd()) / path
		if not path.exists():
			raise ValueError(f"llm.context_file no existe: {path}")
		try:
			json.loads(path.read_text(encoding="utf-8"))
		except Exception as e:
			raise ValueError(f"llm.context_file no es JSON válido: {path} ({e})")
		env["RP_LLM_CONTEXT_FILE"] = str(path)
		return env

	if "task" in llm:
		env["RP_LLM_TASK"] = str(llm["task"])
	if "model" in llm and llm["model"]:
		env["RP_LLM_MODEL"] = str(llm["model"])
	if "thinking" in llm and llm["thinking"]:
		env["RP_LLM_THINKING"] = str(llm["thinking"])

	fallback = llm.get("device_fallback")
	if fallback:
		if not isinstance(fallback, list) or any(str(device) not in ("gpu", "cpu") for device in fallback):
			raise ValueError("llm.device_fallback debe ser una lista de 'gpu'/'cpu' (p. ej. [gpu])")
		env["RP_LLM_DEVICE_FALLBACK"] = json.dumps([str(device) for device in fallback])

	custom = llm.get("custom")
	experimental = llm.get("experimental")
	if custom or experimental:
		ctx = {"custom": custom} if custom else {"experimental": experimental}
		if "task" in llm:
			ctx["task"] = str(llm["task"])
		if "thinking" in llm and llm["thinking"]:
			ctx["thinking"] = str(llm["thinking"])
		from red_pill.core.paths import get_state_dir

		ctx_dir = get_state_dir() / "jobs"
		ctx_path = ctx_dir / f"{(job_id or 'unbound')[:16]}_llm.json"
		try:
			_atomic_write_text(ctx_path, json.dumps(ctx, ensure_ascii=False))
		except OSError as e:
			raise ValueError(f"no se pudo escribir RP_LLM_CONTEXT_FILE: {e}")
		env["RP_LLM_CONTEXT_FILE"] = str(ctx_path)

	return env


def compute_step_timeout(payload: Dict[str, Any], progress: Optional[Dict[str, Any]], attempts: int = 0) -> int:
	"""Cota de tiempo para el próximo step, en segundos (detector de cuelgue).

	Sin historial: `control.max_step_minutes` del payload, o el default generoso.
	Con historial: `max(FACTOR × EMA, FLOOR)` — la media viaja con el job, así que
	un cambio de hardware o un fallback GPU→CPU no contamina a otros jobs.
	Cada intento previo duplica la cota: un step legítimamente degradado a CPU
	sobrevive al segundo intento; un cuelgue real agota el disyuntor igual.
	"""
	import red_pill.config as cfg

	declared = (payload.get("control") or {}).get("max_step_minutes")
	ema = (progress or {}).get("step_seconds_ema")

	if ema:
		bound = max(int(cfg.JOB_STEP_TIMEOUT_FACTOR * float(ema)), int(cfg.JOB_STEP_TIMEOUT_FLOOR))
	elif declared:
		bound = int(declared) * 60
	else:
		bound = int(cfg.JOB_STEP_TIMEOUT_DEFAULT)

	# 2026-09-24: el `max_step_minutes` declarado es un SUELO, no solo el fallback
	# sin historial. La EMA de pasos rápidos recortaba etapas compuestas largas
	# (nightly: el pase annotate declarado 5400s quedó abatido a 1799s por el
	# floor de 1800). Con esto, el presupuesto del step respeta lo declarado y
	# las etapas internas conservan su propio timeout (`_stage_timeout`).
	if declared:
		bound = max(bound, int(declared) * 60)

	return int(bound * (2 ** max(0, int(attempts))))


def update_step_ema(
	progress: Optional[Dict[str, Any]], elapsed_s: float, previous: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
	"""Mezcla la duración observada del step en el progreso (media móvil + ETA).

	La EMA alimenta dos cosas a la vez: la cota de timeout del siguiente step y
	el ETA de los jobs con total conocido. Se calcula en el runner para que
	ningún driver tenga que reimplementarla.

	`previous` es el progreso del step ANTERIOR: sin él la EMA nunca suaviza
	(cada step entrega un dict limpio y `step_seconds_ema` acaba siendo el último
	valor). El ETA puede venir decidido por el driver con
	`eta_seconds_override` (None = «no hay número honesto»): el DAG lo usa para no
	extrapolar lotes de fan-out. Ver
	`.red-pill/memory/NOTE_2026-11-25_eta-job-manager.md`.
	"""
	import red_pill.config as cfg

	merged = dict(progress or {})
	# El dict del step manda; si no trae EMA, se hereda la del step anterior.
	if merged.get("step_seconds_ema") is None and previous:
		inherited = previous.get("step_seconds_ema")
		if inherited is not None:
			merged["step_seconds_ema"] = inherited
	previous_ema = merged.get("step_seconds_ema")
	alpha = float(cfg.JOB_STEP_EMA_ALPHA)
	merged["step_seconds_last"] = round(elapsed_s, 1)
	merged["step_seconds_ema"] = round(elapsed_s if not previous_ema else alpha * elapsed_s + (1 - alpha) * float(previous_ema), 1)

	override = merged.pop("eta_seconds_override", "absent")
	if override != "absent":
		if override is None:
			merged.pop("eta_seconds", None)
		else:
			merged["eta_seconds"] = int(override)
		return merged

	current, total = merged.get("current"), merged.get("total")
	if isinstance(current, (int, float)) and isinstance(total, (int, float)) and total > current:
		merged["eta_seconds"] = round((total - current) * merged["step_seconds_ema"])
	else:
		merged.pop("eta_seconds", None)

	return merged


class ResumableJobDriver(ABC):
	"""Contrato de ejecución reanudable.

	Atributos de clase:
	- source: source de la cola que este driver consume (carril propio).
	- min_vram_mb: VRAM mínima para un step (0 = CPU-only / backend remoto).
		El runner comprueba VramProbe ANTES de cada step y difiere si no hay
		margen — salvo que el modelo ya esté residente (preflight del driver).
	"""

	source: str = ""
	min_vram_mb: int = 0

	# Contexto de la ejecución en curso, inyectado por el runner vía bind().
	job_id: str = ""
	attempts: int = 0
	step_timeout_s: int = 0

	def bind(self, job_id: str, attempts: int = 0, step_timeout_s: int = 0) -> None:
		"""Ata el driver al job concreto antes de preflight/step.

		El scope de systemd y el log por job se nombran con este id. La cota de
		timeout la calcula el RUNNER (política uniforme, `compute_step_timeout`)
		y el driver solo la aplica: ningún driver reinventa la política.
		"""
		self.job_id = job_id
		self.attempts = attempts
		self.step_timeout_s = step_timeout_s

	@property
	def short_id(self) -> str:
		"""Id corto — nombra el scope de systemd y el fichero de log del job."""
		return (self.job_id or "unbound")[:8]

	def begin_step(self, payload: Dict[str, Any], checkpoint_data: Dict[str, Any]) -> Dict[str, Any]:
		"""Hook opcional ANTES de `step`: el runner persiste el checkpoint devuelto.

		Un driver que escribe intención (B-01j) lo hace aquí, no en `step`: así
		la intención queda en disco antes de invocar al modelo/tool. Default:
		no-op para los drivers que no lo necesitan.
		"""
		return checkpoint_data

	def on_terminal(self, payload: Dict[str, Any], checkpoint_data: Dict[str, Any], status: str, reason: str = "") -> None:
		"""Hook opcional al cerrar el job (completed/failed/killed).

		Default no-op. Los drivers que registran un leg/lease lo limpian aquí;
		un pause/deferral NO es terminal y no lo llama.
		"""
		return None

	def abort_step(self, payload: Dict[str, Any], checkpoint_data: Dict[str, Any], reason: str) -> Dict[str, Any]:
		"""Hook opcional al fallar/timeout: marca el step abortado en el checkpoint.

		El runner lo llama antes de `mark_failed`/`_handle_step_timeout` y persiste
		el checkpoint devuelto. Default: no-op.
		"""
		return checkpoint_data

	# ── Mecánica común de subproceso (script/element/dag comparten esto) ──────
	# Prefijo de log por driver (sobreescribible). El MECANISMO vive AQUÍ, no en cada
	# driver: un cambio en el scope systemd o en el detector de timeout no se duplica.
	_LOG_TAG: ClassVar[str] = "[JOB]"

	@staticmethod
	def _has_systemd() -> bool:
		return shutil.which("systemd-run") is not None

	def _log_path(self) -> Path:
		return job_log_path(self.job_id)

	def _log_tail(self, lines: int = 25) -> str:
		"""Cola del log — el error real del hijo, no el banner del envoltorio."""
		try:
			content = self._log_path().read_text(encoding="utf-8", errors="replace").strip().splitlines()
			return "\n".join(content[-lines:]) if content else "(sin salida)"
		except Exception:
			return "(log no disponible)"

	def _clear_stale_scope(self) -> None:
		"""Retira un scope homónimo huérfano de un crash previo (el flock impide concurrencia real)."""
		unit = f"redpill-job-{self.short_id}.scope"
		try:
			active = subprocess.run(["systemctl", "--user", "is-active", "--quiet", unit], timeout=5).returncode == 0
			if active:
				logger.warning(f"{self._LOG_TAG} Retirando scope huérfano {unit}.")
				subprocess.run(["systemctl", "--user", "stop", unit], check=False, capture_output=True, timeout=15)
			subprocess.run(["systemctl", "--user", "reset-failed", unit], check=False, capture_output=True, timeout=5)
		except Exception:
			pass

	def _looks_like_timeout(self, elapsed: float, returncode: int) -> bool:
		"""¿Lo abatió la cota o falló por sus propios medios?

		Detección por tiempo transcurrido (robusta ante el código de salida que
		propague systemd) y por los códigos canónicos de muerte por señal.
		"""
		if not self.step_timeout_s:
			return False
		if returncode in (124, 137, 143, -9, -15) and elapsed >= self.step_timeout_s * 0.9:
			return True
		return elapsed >= self.step_timeout_s

	@staticmethod
	def _llm_port() -> int:
		"""Puerto del LLM local (fuente única: red_pill.core.llm_endpoint)."""
		from red_pill.core.llm_endpoint import llm_port

		return llm_port()

	@staticmethod
	def _llm_healthy() -> bool:
		"""Health-check del LLM local: /health o /v1/models (mismo patrón que check_sip)."""
		import urllib.error
		import urllib.request

		from red_pill.core.llm_endpoint import llm_base_url

		for path in ("/health", "/v1/models"):
			try:
				resp = urllib.request.urlopen(f"{llm_base_url()}{path}", timeout=3)
				if resp.status == 200:
					return True
			except urllib.error.HTTPError as he:
				if he.code != 404:
					continue  # 404 en /health → probar /v1/models
			except Exception:
				continue
		return False

	def _request_vram_unload(self, base_url: str) -> None:
		"""POST /v1/unload al proxy dual-bind (fallback legado sin gpu_lease)."""
		import urllib.request

		try:
			request = urllib.request.Request(f"{base_url.rstrip('/')}/v1/unload", method="POST")
			with urllib.request.urlopen(request, timeout=5) as response:
				if response.status == 200:
					logger.info(f"{self._LOG_TAG} VRAM liberada en el proxy dual-bind.")
					time.sleep(2.0)
		except Exception as e:  # noqa: BLE001 — proxy inalcanzable no debe romper el preflight
			logger.debug(f"{self._LOG_TAG} Proxy dual-bind inalcanzable para unload: {e}")

	# ── lease de GPU en el router local (RFC-S04 F0) ─────────────────────

	def _router_url(self) -> str:
		from red_pill.core.local_router_gpu import router_url

		return router_url()

	def _gpu_lease_enter(self, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
		"""Adquiere/renueva el lease de GPU declarado en `preflight.gpu_lease`.

		Fallo de router/lease ocupado → `JobDeferred` (no quema intento ni cae al
		proxy 8760). Estado vivo del lease en la instancia del driver.
		"""
		pre = payload.get("preflight") or {}
		if not pre.get("gpu_lease"):
			return None
		from red_pill.core import local_router_gpu as gpu

		base = self._router_url()
		state: Dict[str, Any] | None = getattr(self, "_gpu_lease", None)
		if state is not None:
			try:
				renewed = gpu.lease_renew(str(state["lease_id"]), base_url=base)
				state.update({k: v for k, v in renewed.items() if k != "ok"})
				self._gpu_lease_heartbeat_start()
				return state
			except gpu.GpuLeaseInvalid:
				self._gpu_lease = None
			except gpu.GpuLeaseError as exc:
				raise JobDeferred(f"GPU lease no renovable: {exc}") from None
		owner = f"job:{getattr(self, 'source', '') or 'job'}:{self.short_id}"
		purpose = str(payload.get("title") or payload.get("mission_id") or "job")[:120]
		ttl_raw = pre.get("lease_ttl_s")
		try:
			ttl_s = float(ttl_raw) if ttl_raw is not None else None
		except (TypeError, ValueError):
			ttl_s = None
		try:
			lease = gpu.lease_acquire(owner, purpose=purpose, ttl_s=ttl_s, base_url=base)
		except gpu.GpuLeaseError as exc:
			raise JobDeferred(f"GPU lease no disponible: {exc}") from None
		lease["unloaded"] = False
		self._gpu_lease = lease
		self._gpu_lease_heartbeat_start()
		logger.info(
			f"{self._LOG_TAG} GPU lease {lease.get('lease_id')} adquirido "
			f"(prev={lease.get('previous_model')}, ttl={lease.get('ttl_s')}s)"
		)
		return lease

	def _gpu_lease_heartbeat_start(self) -> None:
		"""Renueva el lease mientras el job está en vuelo (steps largos > TTL)."""
		import threading

		state = getattr(self, "_gpu_lease", None)
		if not state:
			return
		th = getattr(self, "_gpu_lease_thread", None)
		if th is not None and th.is_alive():
			return
		ev = threading.Event()
		self._gpu_lease_stop = ev
		interval = max(5.0, min(20.0, float(state.get("ttl_s") or 60.0) / 3.0))
		driver = self
		base = self._router_url()

		def _loop() -> None:
			from red_pill.core import local_router_gpu as gpu

			while not ev.wait(interval):
				s = getattr(driver, "_gpu_lease", None)
				if not s or not s.get("lease_id"):
					continue
				try:
					gpu.lease_renew(str(s["lease_id"]), base_url=base)
				except gpu.GpuLeaseError as exc:
					logger.warning(f"{driver._LOG_TAG} lease {s.get('lease_id')} no se pudo renovar: {exc}")

		th = threading.Thread(target=_loop, name=f"gpu-lease-{self.short_id}", daemon=True)
		self._gpu_lease_thread: threading.Thread | None = th
		th.start()

	@staticmethod
	def _gpu_admission_targets(payload: Dict[str, Any]) -> tuple[int, int]:
		"""VRAM y RAM objetivo para admitir el job junto al modelo residente."""
		pre = payload.get("preflight") or {}
		min_free = int(pre.get("min_free_vram_mb") or 0)
		need_vram = int(pre.get("vram_need_mb") or 0)
		need_ram = int(pre.get("ram_need_mb") or 0)
		profile: Optional[Dict[str, Any]] = None
		model = payload.get("media_model")
		if model and (not need_vram or not need_ram):
			try:
				from red_pill.core import media_router

				profile = media_router.get_media_profiles().get(str(model))
			except Exception:  # noqa: BLE001 — sin perfil, decide el preflight explícito
				profile = None
		if profile:
			if not need_vram:
				need_vram = int((profile.get("vram_footprint") or {}).get("peak_mb") or 0)
			if not need_ram:
				need_ram = int((profile.get("ram_footprint") or {}).get("peak_mb") or 0)
		raw_vram_margin = pre.get("vram_margin_mb")
		try:
			vram_margin = int(raw_vram_margin) if raw_vram_margin is not None else 512
		except (TypeError, ValueError):
			vram_margin = 512
		raw_ram_margin = pre.get("ram_margin_mb")
		try:
			ram_margin = int(raw_ram_margin) if raw_ram_margin is not None else 512
		except (TypeError, ValueError):
			ram_margin = 512
		target_vram = max(min_free, need_vram + vram_margin if need_vram else 0)
		target_ram = need_ram + ram_margin if need_ram else 0
		return target_vram, target_ram

	@staticmethod
	def _available_ram_mb() -> int:
		try:
			for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
				if line.startswith("MemAvailable:"):
					return int(line.split()[1]) // 1024
		except OSError:
			pass
		try:
			import psutil

			return int(psutil.virtual_memory().available // (1024 * 1024))
		except Exception:  # noqa: BLE001
			return -1

	def _gpu_admission_and_unload(self, payload: Dict[str, Any], state: Optional[Dict[str, Any]]) -> bool:
		"""Admisión por medida y unload vía router con el lease (solo si no cabe)."""
		if not state:
			return False
		pre = payload.get("preflight") or {}
		admission = bool(pre.get("vram_admission"))
		want_unload = bool(pre.get("vram_unload"))
		if not (admission or want_unload):
			return False
		from red_pill.core.vram_probe import VramProbe

		target_vram = 0
		target_ram = 0
		if admission:
			target_vram, target_ram = self._gpu_admission_targets(payload)
			free_vram = VramProbe.get_free_mb()
			free_ram = self._available_ram_mb()
			vram_ok = target_vram <= 0 or free_vram >= target_vram
			ram_ok = target_ram <= 0 or free_ram < 0 or free_ram >= target_ram
			if vram_ok and ram_ok:
				logger.info(
					f"{self._LOG_TAG} GPU admission: cabe (VRAM {free_vram}/{target_vram} MiB, "
					f"RAM {free_ram}/{target_ram} MiB); no se descarga nada"
				)
				return False
		if state.get("unloaded"):
			return True
		from red_pill.core import local_router_gpu as gpu

		try:
			resp = gpu.router_unload(str(state["lease_id"]), base_url=self._router_url())
		except gpu.GpuLeaseError as exc:
			raise JobDeferred(f"no se pudo descargar el modelo por el router: {exc}") from None
		state["unloaded"] = True
		restore_model = resp.get("restore_model") or state.get("previous_model")
		state["restore_model"] = restore_model
		logger.info(
			f"{self._LOG_TAG} unload vía router para lease {state['lease_id']}: "
			f"{resp.get('unloaded')} (restore_model={restore_model})"
		)
		if admission:
			free_vram = VramProbe.get_free_mb()
			free_ram = self._available_ram_mb()
			vram_ok = target_vram <= 0 or free_vram >= target_vram
			ram_ok = target_ram <= 0 or free_ram < 0 or free_ram >= target_ram
			if not (vram_ok and ram_ok):
				raise JobDeferred(
					f"VRAM/RAM insuficiente tras unload: VRAM {free_vram}/{target_vram} MiB, "
					f"RAM {free_ram}/{target_ram} MiB"
				)
		return True

	def _gpu_lease_env(self) -> Dict[str, str]:
		state = getattr(self, "_gpu_lease", None)
		if not state or not state.get("lease_id"):
			return {}
		return {"RP_GPU_LEASE_ID": str(state["lease_id"])}

	def _gpu_lease_teardown(self, payload: Dict[str, Any] | None = None) -> None:
		"""Libera el lease en todas las salidas; el router restaura el modelo previo."""
		state = getattr(self, "_gpu_lease", None)
		if state is None:
			return
		self._gpu_lease = None
		ev = getattr(self, "_gpu_lease_stop", None)
		if ev is not None:
			ev.set()
		self._gpu_lease_thread = None
		from red_pill.core import local_router_gpu as gpu

		try:
			resp = gpu.lease_release(str(state["lease_id"]), base_url=self._router_url())
			logger.info(
				f"{self._LOG_TAG} lease {state['lease_id']} liberado (restored={resp.get('restored')})"
			)
		except gpu.GpuLeaseError as exc:
			logger.warning(
				f"{self._LOG_TAG} no se pudo liberar el lease {state.get('lease_id')}: {exc} "
				"(el watchdog del router lo recuperará)"
			)

	@classmethod
	def validate(cls, payload: Dict[str, Any]) -> None:
		"""Valida el payload EN EL SUBMIT. Lanza ValueError con motivo claro.

		Un payload malformado debe fallar al encolar, no tres intentos después
		y FRUSTRATED a las 3 de la mañana. Default: no-op.
		"""

	def preflight(self, payload: Dict[str, Any]) -> None:
		"""Comprobación de entorno previa al step. Lanza JobDeferred si no está listo.

		Default: no-op. Los drivers con requisitos (IDE abierto, SIP arriba,
		modelo residente) lo sobreescriben.
		"""

	def teardown(self, payload: Dict[str, Any]) -> None:
		"""Restaura lo que preflight alteró. Se invoca en TODAS las salidas.

		Fin, pausa, kill, deferral y fallo — nunca entre steps consecutivos
		(recargar un modelo residente entre épocas es thrash puro). El caso
		crítico es el deferral: sin teardown, un job que cede ante el ciclo de
		sueño dejaría el residente descargado toda la noche. Default: libera el
		lease de GPU si el driver lo tenía.
		"""
		self._gpu_lease_teardown(payload)

	@abstractmethod
	def step(self, payload: Dict[str, Any], checkpoint_data: Dict[str, Any]) -> StepOutcome:
		"""Ejecuta UN paso atómico (1 engrama, 1 etapa de flow) y retorna el nuevo checkpoint."""
