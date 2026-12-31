"""
VramProbe — Hardware-agnostic GPU free-VRAM detection.

Responsabilidad única: detectar cuánta VRAM libre hay en el hardware instalado
*en el momento de la consulta*, sin cache. Se usa para seleccionar el tier de
capas de inferencia en ModelRegistry y para el preflight check del ciclo de
sueño.

Backends por orden de prioridad: CUDA (nvidia-smi) → ROCm (sysfs DRM) → CPU fallback (0 MB).
"""

import logging
import os
import shutil
import subprocess
from functools import lru_cache
from typing import Literal

logger = logging.getLogger(__name__)

GpuBackend = Literal["cuda", "rocm", "cpu"]

# Module-level constant so tests can patch it without filesystem mocking
_DRM_ROOT = "/sys/class/drm"


class VramProbe:
	"""Detects available (free) VRAM on the host GPU at query time.

	Todas las consultas de disponibilidad son stateless y sin caché: cada
	llamada mide el estado real de la GPU *ahora* (otros procesos pueden haber
	cargado modelos). `get_total_mb` sí cachea porque el total es estático.
	"""

	@staticmethod
	def get_backend() -> GpuBackend:
		"""Returns the detected GPU backend: 'cuda', 'rocm', or 'cpu'.

		FIX (RFC_JOB_DAG §5.6): 'cuda' exige que nvidia-smi RESPONDA con exit
		code 0, no solo que el binario exista — un nvidia-smi presente pero sin
		GPU NVIDIA detrás (binario muerto / driver sin tarjeta) era un falso
		positivo que elegía el tier cuda y luego fallaba la query de VRAM.
		"""
		if shutil.which("nvidia-smi"):
			try:
				probe = subprocess.run(
					["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
					capture_output=True,
					text=True,
					timeout=5,
				)
				if probe.returncode == 0 and probe.stdout.strip():
					return "cuda"
				logger.warning("[VramProbe] nvidia-smi presente pero no responde (exit!=0): GPU no usable, backend NO cuda.")
			except Exception as e:
				logger.warning(f"[VramProbe] nvidia-smi probe falló: {e}. Backend NO cuda.")
		# AMD: check for at least one amdgpu DRM card with a busy_percent file
		if os.path.isdir(_DRM_ROOT):
			for card in sorted(os.listdir(_DRM_ROOT)):
				busy_path = os.path.join(_DRM_ROOT, card, "device", "gpu_busy_percent")
				if os.path.exists(busy_path):
					return "rocm"
		return "cpu"

	@staticmethod
	@lru_cache(maxsize=1)
	def get_total_mb() -> int:
		"""Total VRAM in MiB (0 si no hay GPU). Cache estática: el total no cambia."""
		if shutil.which("nvidia-smi"):
			try:
				output = subprocess.check_output(
					["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
					stderr=subprocess.DEVNULL,
					timeout=5,
				).decode()
				first = output.strip().splitlines()[0].strip()
				if first:
					return int(first)
			except Exception as e:  # noqa: BLE001
				logger.debug(f"[VramProbe] nvidia total query failed: {e}")
		if os.path.isdir(_DRM_ROOT):
			try:
				for card in sorted(os.listdir(_DRM_ROOT)):
					total_path = os.path.join(_DRM_ROOT, card, "device", "mem_info_vram_total")
					if os.path.exists(total_path):
						with open(total_path, encoding="utf-8") as fh:
							return int(fh.read().strip()) // (1024 * 1024)
			except Exception as e:  # noqa: BLE001
				logger.debug(f"[VramProbe] AMD total query failed: {e}")
		return 0

	@staticmethod
	def get_free_mb() -> int:
		"""Returns free VRAM in MB, or 0 if no GPU is present or an error occurs.

		For NVIDIA, queries memory.free directly from nvidia-smi (single field,
		no parsing of used/total).
		For AMD, reads sysfs mem_info_vram_total - mem_info_vram_used.
		For CPU-only systems, returns 0 (the most conservative tier is selected).
		"""
		backend = VramProbe.get_backend()

		actual_free = 0
		if backend == "cuda":
			actual_free = VramProbe._nvidia_free_mb()
		elif backend == "rocm":
			actual_free = VramProbe._amd_free_mb()
		else:
			return 0

		try:
			from red_pill.core.gpu_reservation import GpuReservationManager

			current_pid = os.getpid()
			if GpuReservationManager.is_exclusive_active(exclude_pid=current_pid):
				logger.info("[VramProbe] Exclusive GPU reservation is active. Returning 0 MB free VRAM.")
				return 0
			reserved = GpuReservationManager.get_total_reserved_mb(exclude_pid=current_pid)
			if reserved == -1:
				return 0
			if reserved > 0:
				adjusted = max(0, actual_free - reserved)
				logger.info(f"[VramProbe] Adjusted free VRAM: {adjusted} MB (Actual free: {actual_free} MB, Reserved by others: {reserved} MB)")
				return adjusted
		except Exception as e:
			logger.warning(f"[VramProbe] Failed to apply GPU reservations: {e}")

		return actual_free

	@staticmethod
	def _nvidia_free_mb() -> int:
		"""Queries NVIDIA free VRAM via nvidia-smi (memory.free field, MiB)."""
		try:
			cmd = [
				"nvidia-smi",
				"--query-gpu=memory.free",
				"--format=csv,noheader,nounits",
			]
			output = subprocess.check_output(cmd, stderr=subprocess.DEVNULL).decode().strip()
			# Multi-GPU: take the first GPU (index 0)
			first_line = output.split("\n")[0].strip()
			free_mb = int(first_line)
			logger.debug(f"[VramProbe] NVIDIA free VRAM: {free_mb} MB")
			return free_mb
		except Exception as e:
			logger.warning(f"[VramProbe] nvidia-smi query failed: {e}. Defaulting to 0 MB.")
			return 0

	@staticmethod
	def _amd_free_mb() -> int:
		"""Queries AMD free VRAM via sysfs DRM interface."""
		try:
			for card in sorted(os.listdir(_DRM_ROOT)):
				card_path = os.path.join(_DRM_ROOT, card)
				busy_path = os.path.join(card_path, "device", "gpu_busy_percent")
				if not os.path.exists(busy_path):
					continue

				# Confirm this is an amdgpu device
				uevent_path = os.path.join(card_path, "device", "uevent")
				if os.path.exists(uevent_path):
					with open(uevent_path) as f:
						if "amdgpu" not in f.read():
							continue

				total_path = os.path.join(card_path, "device", "mem_info_vram_total")
				used_path = os.path.join(card_path, "device", "mem_info_vram_used")
				if not (os.path.exists(total_path) and os.path.exists(used_path)):
					continue

				with open(total_path) as f:
					vram_total_bytes = int(f.read().strip())
				with open(used_path) as f:
					vram_used_bytes = int(f.read().strip())

				free_mb = (vram_total_bytes - vram_used_bytes) // (1024 * 1024)
				logger.debug(f"[VramProbe] AMD free VRAM: {free_mb} MB")
				return free_mb

		except Exception as e:
			logger.warning(f"[VramProbe] AMD sysfs query failed: {e}. Defaulting to 0 MB.")

		return 0
