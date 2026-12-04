"""
Red Pill Sentinel Auditor (v6.6.0-alpha)
The tactical 'Frontal Lobe' for sovereign infrastructure monitoring.
"""

import hashlib
import json
import logging
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set


@dataclass
class AuditFinding:
	type: str  # 'formatting' | 'test' | 'security' | 'pain'
	severity: float  # 0.0 - 10.0
	message: str
	metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class AuditReport:
	status: str  # 'green' | 'yellow' | 'red'
	findings: List[AuditFinding] = field(default_factory=list)
	intensity: float = 0.0
	# RFC-OBS-005: nombres de señal que esta pasada SOSTIENE (aunque el heal las
	# cure: una señal curada sigue viva hasta que su causa desaparece de verdad) y
	# las que no se pudieron evaluar (paso saltado por fingerprint).
	emitted_signals: Set[str] = field(default_factory=set)
	preserved_signals: Set[str] = field(default_factory=set)


# RFC-OBS-005 §4.1: el inventario vive con el emisor. Los nombres de señal se
# derivan del tipo de finding (`signal_<tipo>_failure`) y este mapa dice qué
# segmento de la ronda puede emitir cada uno. `scripts/signal_inventory.py`
# vuelca este inventario al YAML para que el Operador lo vea sin leer código.
REPO_STEP_SIGNAL_NAMES: Dict[str, str] = {
	"ruff": "signal_formatting_failure",
	"mypy": "signal_typing_failure",
	"tests": "signal_test_failure",
}

SEGMENT_SIGNAL_NAMES: Dict[str, frozenset] = {
	"repo": frozenset({"signal_infra_failure", *REPO_STEP_SIGNAL_NAMES.values()}),
	"runtime": frozenset({"signal_daemon_failure", "signal_journal_failure"}),
	"vitals": frozenset({"signal_blindness_failure", "signal_exhaustion_failure", "signal_pain_failure"}),
}


def signal_name_for(finding_type: str) -> str:
	"""Nombre canónico de la señal de un finding (misma fórmula que sync_to_thalamus)."""
	return f"signal_{finding_type}_failure"


def _git(repo_path: str, *args: str, timeout: float = 30) -> tuple:
	"""(returncode, stdout bytes) of a read-only git query. Popen, not run():
	the fingerprint must not consume the subprocess.run mocks of the checks."""
	proc = subprocess.Popen(["git", "-C", repo_path, *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
	try:
		out, _ = proc.communicate(timeout=timeout)
	except subprocess.TimeoutExpired:
		proc.kill()
		proc.communicate()
		raise
	return proc.returncode, out


class SentinelAuditor:
	def __init__(self, target_repos: Optional[List[str]] = None, force: bool = False):
		self.target_repos = target_repos or []
		self.force = force
		self.logger = logging.getLogger("redpill.auditor")
		from red_pill.core.paths import get_uv_bin

		self.uv_path = get_uv_bin()

		# Auditor Cache System
		from red_pill.core.paths import get_data_dir

		self.cache_file = get_data_dir() / "auditor_cache.json"
		self.cache_file.parent.mkdir(parents=True, exist_ok=True)
		# Per-file byte offsets so the log scan only sees NEW content since the last
		# audit — a stale error must not keep re-firing a signal (error-in-log ≠ error-now).
		self.log_offsets_file = get_data_dir() / "auditor_logfile_offsets.json"

		from red_pill.memory import MemoryManager

		self.memory_mgr = MemoryManager()

		# Veredicto por paso y por repo dentro de la ronda en curso. Un paso solo
		# se entierra si PASÓ en todos los repos de la ronda: el pase limpio del
		# último repo no puede curar el dolor que el primero acaba de emitir.
		self._round_verdicts: Dict[str, Dict[str, str]] = {}
		self._round_repos: List[str] = []

	# Directories that never hold auditable code (venvs, caches, vendored trees).
	_FINGERPRINT_SKIP_DIRS = frozenset(
		{
			".git",
			".venv",
			"venv",
			"node_modules",
			"3rdparty",
			"__pycache__",
			".mypy_cache",
			".ruff_cache",
			".pytest_cache",
			"scratch",
			"build",
			"dist",
		}
	)

	def _project_fingerprint(self, repo_path: str) -> str:
		"""Hash of the auditable code: what ruff/mypy/pytest would see.

		git repo: HEAD + the diff of tracked files + untracked-but-not-ignored files
		(path, size, mtime). Noise outside the tree (venv reinstalls, caches,
		ignored artefacts) does not change it. Not a git repo: (path, size, mtime)
		of the *.py / pyproject.toml outside the skip dirs.
		"""
		h = hashlib.sha256()
		try:
			rc, head = _git(repo_path, "rev-parse", "HEAD")
			if rc == 0:
				h.update(head)
				h.update(_git(repo_path, "diff", "HEAD", "--binary", timeout=60)[1])
				others = _git(repo_path, "ls-files", "--others", "--exclude-standard", "-z")[1]
				for rel in sorted(r for r in others.split(b"\0") if r):
					parts = Path(rel.decode(errors="replace")).parts
					if parts and parts[0] in self._FINGERPRINT_SKIP_DIRS:
						continue
					self._hash_stat(h, Path(repo_path) / rel.decode(errors="replace"), rel)
				return h.hexdigest()
		except Exception as e:
			self.logger.debug(f"git fingerprint unavailable for {repo_path}: {e}")
		for root, dirs, files in os.walk(repo_path):
			dirs[:] = sorted(d for d in dirs if d not in self._FINGERPRINT_SKIP_DIRS)
			for name in sorted(files):
				if name.endswith(".py") or name == "pyproject.toml":
					p = Path(root) / name
					self._hash_stat(h, p, str(p.relative_to(repo_path)).encode())
		return h.hexdigest()

	@staticmethod
	def _hash_stat(h: Any, path: Path, rel: bytes) -> None:
		try:
			st = path.stat()
		except OSError:
			return
		h.update(rel + f"|{st.st_size}|{st.st_mtime_ns}".encode())

	def _load_cache(self) -> Dict[str, Any]:
		try:
			with open(self.cache_file, "r") as f:
				cache = json.load(f)
			return cache if isinstance(cache, dict) else {}
		except Exception:
			return {}

	def _step_is_current(self, repo_path: str, step: str, fingerprint: str) -> bool:
		"""True if `step` already ran to completion on exactly this code."""
		entry = self._load_cache().get(repo_path)
		return isinstance(entry, dict) and entry.get(step) == fingerprint

	def _mark_step(self, repo_path: str, step: str, fingerprint: str) -> None:
		"""Record that `step` finished on `fingerprint` — saved right away, so a run
		killed later (unit timeout) does not redo the steps that did finish."""
		cache = self._load_cache()
		entry = cache.get(repo_path)
		if not isinstance(entry, dict):
			entry = {}  # legacy {repo: mtime} format
		entry[step] = fingerprint
		cache[repo_path] = entry
		try:
			tmp = self.cache_file.with_suffix(".tmp")
			tmp.write_text(json.dumps(cache, indent=4), encoding="utf-8")
			os.replace(tmp, self.cache_file)
		except Exception as e:
			self.logger.warning(f"Failed to update auditor cache: {e}")

	def _record_step(self, repo_path: str, step: str, verdict: str) -> None:
		"""Anota el veredicto de un paso en un repo para la ronda en curso.

		2-dic-2026: además se **persiste** como último veredicto del par
		(repo, paso). Sin eso, un repo cuyo código no cambió se salta (auditoría
		diferencial) y su «paso limpio» no existía para el cierre de ronda:
		`close_round` no podía enterrar nada porque «sin medida no hay borrado»,
		y una señal ya curada vivía para siempre (medido: `ruff` desde el 24-nov y
		`mypy` desde el 27, con los dos repos en verde hoy).
		"""
		self._round_verdicts.setdefault(step, {})[repo_path] = verdict
		if repo_path not in self._round_repos:
			self._round_repos.append(repo_path)
		self._save_last_verdict(repo_path, step, verdict)

	# Clave reservada en el cache: los repos reales son rutas absolutas, así que
	# no colisiona con el mapa {repo: {paso: fingerprint}}.
	_VERDICTS_KEY = "__last_verdicts__"

	def _load_last_verdicts(self) -> Dict[str, Dict[str, str]]:
		entry = self._load_cache().get(self._VERDICTS_KEY)
		return entry if isinstance(entry, dict) else {}

	def _save_last_verdict(self, repo_path: str, step: str, verdict: str) -> None:
		if verdict not in ("pass", "fail", "error"):
			return  # `skipped` no es un veredicto nuevo: conserva el anterior
		cache = self._load_cache()
		por_repo = cache.get(self._VERDICTS_KEY)
		if not isinstance(por_repo, dict):
			por_repo = {}
		por_repo.setdefault(repo_path, {})[step] = verdict
		cache[self._VERDICTS_KEY] = por_repo
		try:
			tmp = self.cache_file.with_suffix(".tmp")
			tmp.write_text(json.dumps(cache, indent=4), encoding="utf-8")
			os.replace(tmp, self.cache_file)
		except Exception as e:
			self.logger.warning(f"Failed to persist auditor verdict: {e}")

	def _maybe_close_round(self, repo_path: str) -> None:
		"""Cierra la ronda al auditar el último repo declarado (o cada repo suelto)."""
		if not self.target_repos or repo_path == self.target_repos[-1]:
			self.close_round(self.target_repos or [repo_path])

	def close_round(self, repos: Optional[List[str]] = None) -> None:
		"""Entierra cada señal de paso solo si el paso pasó en TODOS los repos.

		`repos` es el alcance de la ronda (los que debían auditarse). Un repo
		auditado en esta ronda aporta su veredicto de hoy; uno **saltado** (código
		sin cambios, auditoría diferencial) aporta su **último** veredicto: el
		fingerprint dice que su código es el mismo, así que aquel resultado sigue
		valiendo. Sigue sin haber borrado sin medida: si el paso no se midió en
		ningún repo de la ronda, o el último veredicto conocido de alguno no es
		`pass`, la señal se queda (RFC-OBS-005 §4.5).

		2-dic-2026: sin el último veredicto, un repo que no cambia nunca bloqueaba
		para siempre el entierro de las señales del otro (medido: `ruff` desde el
		24-nov y `mypy` desde el 27, con los dos repos en verde).
		"""
		scope = list(repos) if repos is not None else list(self._round_repos)
		verdicts_by_step = self._round_verdicts
		if not verdicts_by_step and not self._round_repos:
			return  # nada medido en esta ronda: no se toca ninguna señal
		if verdicts_by_step and scope:
			ultimo = self._load_last_verdicts()

			def _veredicto(step: str, repo: str) -> Optional[str]:
				medido = verdicts_by_step.get(step, {}).get(repo)
				if medido in ("pass", "fail", "error"):
					return medido
				# Saltado en esta ronda: vale su último veredicto real (el
				# fingerprint dice que el código es el mismo).
				return (ultimo.get(repo) or {}).get(step)

			for step, signal_name in REPO_STEP_SIGNAL_NAMES.items():
				medidos = verdicts_by_step.get(step, {})
				if not medidos:
					continue  # este paso no se ha medido en la ronda: sin evidencia nueva
				if not any(v == "pass" for v in medidos.values()):
					continue  # nada limpio medido hoy: no hay nada que enterrar
				if all(_veredicto(step, repo) == "pass" for repo in scope):
					self.memory_mgr.evaporate_signals(signal_name)

		# La suite no corre en el latido horario: el dolor de tests de una etapa
		# anterior no debe quedar vivo, pero se barre UNA vez por ronda, no una
		# vez por repo.
		import red_pill.config as cfg

		if not cfg.get_config().AUDITOR_RUN_TESTS:
			self.memory_mgr.evaporate_signals("signal_test_failure")

		self._round_verdicts.clear()
		self._round_repos.clear()

	def audit_repo(self, repo_path: str) -> AuditReport:
		"""Run standard sovereign checks on a repository."""
		report = AuditReport(status="green")

		if not os.path.exists(repo_path):
			report.status = "red"
			report.findings.append(AuditFinding(type="infra", severity=10.0, message=f"Path not found: {repo_path}"))
			self._maybe_close_round(repo_path)
			return report

		# --- Differential audit: each step runs only if the code changed since it
		# last completed (fingerprint of the tree, not mtimes of the whole disk).
		# A skipped step keeps its previous verdict: its signal is neither
		# re-injected nor evaporated.
		fingerprint = self._project_fingerprint(repo_path)

		def _due(step: str) -> bool:
			if self.force or not self._step_is_current(repo_path, step, fingerprint):
				return True
			self.logger.info(f"Skipping {step} for {repo_path} (unchanged since its last run)")
			# RFC-OBS-005 §4.5: un paso saltado conserva su veredicto. Su nombre se
			# preserva para que la reconciliación no lo tome por huérfano.
			report.preserved_signals.add(REPO_STEP_SIGNAL_NAMES[step])
			self._record_step(repo_path, step, "skipped")
			return False

		# Each step runs only if the code changed since it last COMPLETED on this
		# repo (a failing verdict included: re-running unchanged code only re-fires
		# the same pain). A step that runs always clears its own signal on pass.
		if _due("ruff"):
			self._audit_ruff(repo_path, report)
			self._mark_step(repo_path, "ruff", fingerprint)
		if _due("mypy"):
			self._audit_mypy(repo_path, report)
			self._mark_step(repo_path, "mypy", fingerprint)

		# Testing (Pytest) — opt-in (AUDITOR_RUN_TESTS): tests belong to CI.
		import red_pill.config as cfg

		if not cfg.get_config().AUDITOR_RUN_TESTS:
			self.logger.info(f"Skipping tests for {repo_path} (AUDITOR_RUN_TESTS off)")
			# Se barre UNA vez por ronda en `close_round`, no una vez por repo.
		elif _due("tests"):
			self._audit_tests(repo_path, report)
			self._mark_step(repo_path, "tests", fingerprint)

		# Calculate global intensity based on findings
		report.intensity = sum(f.severity for f in report.findings)
		if any(f.severity >= 8.0 for f in report.findings):
			report.status = "red"
		elif report.findings:
			report.status = "yellow"

		self._maybe_close_round(repo_path)
		return report

	def _audit_ruff(self, repo_path: str, report: AuditReport) -> None:
		self.logger.info(f"Auditing formatting for {repo_path}")
		try:
			ruff = subprocess.run(
				[self.uv_path, "run", "ruff", "check", "."], cwd=repo_path, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=30
			)
			if ruff.returncode != 0:
				report.status = "yellow"
				self._record_step(repo_path, "ruff", "fail")
				errors = [line for line in ruff.stdout.splitlines() if ".py:" in line or "error" in line.lower()]
				detailed_msg = "\n".join(errors[:5]) if errors else (ruff.stdout[-300:] if ruff.stdout else "Ruff check failed")
				report.findings.append(
					AuditFinding(type="formatting", severity=5.0, message=f"Ruff check failed:\n{detailed_msg}", metadata={"stdout": ruff.stdout})
				)
			else:
				# El borrado de la señal lo decide la ronda (`close_round`): un repo
				# limpio no cura el fallo que otro repo de la misma ronda emitió.
				self._record_step(repo_path, "ruff", "pass")
		except subprocess.TimeoutExpired as te:
			report.status = "yellow"
			self._record_step(repo_path, "ruff", "error")
			report.findings.append(
				AuditFinding(
					type="formatting",
					severity=6.0,
					message="Ruff check timed out after 30s",
					metadata={"stdout": te.stdout.decode() if isinstance(te.stdout, bytes) else (te.stdout or "")},
				)
			)

	def _audit_mypy(self, repo_path: str, report: AuditReport) -> None:
		self.logger.info(f"Auditing types for {repo_path}")
		mypy_target = "src/red_pill/" if os.path.exists(os.path.join(repo_path, "src/red_pill")) else "src/"
		try:
			mypy = subprocess.run(
				[self.uv_path, "run", "mypy", mypy_target], cwd=repo_path, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60
			)
			if mypy.returncode != 0:
				report.status = "yellow"
				self._record_step(repo_path, "mypy", "fail")
				repo_name = os.path.basename(repo_path)

				# Parse Mypy output for explicit pain signals
				errors = []
				for line in mypy.stdout.splitlines():
					if "error:" in line:
						parts = line.split(":", 3)
						if len(parts) >= 3:
							file_path = parts[0].strip()
							line_num = parts[1].strip()
							msg = parts[3].strip() if len(parts) > 3 else parts[2].replace("error:", "").strip()
							errors.append(f"[{repo_name}] {file_path}:{line_num} -> {msg}")

				detailed_msg = "\n".join(errors[:5]) if errors else (mypy.stdout[-300:] if mypy.stdout else "Mypy type check failed")
				if len(errors) > 5:
					detailed_msg += f"\n... and {len(errors) - 5} more errors."

				report.findings.append(
					AuditFinding(type="typing", severity=5.0, message=f"Mypy errors:\n{detailed_msg}", metadata={"stdout": mypy.stdout})
				)
			else:
				self._record_step(repo_path, "mypy", "pass")
		except subprocess.TimeoutExpired as te:
			report.status = "yellow"
			self._record_step(repo_path, "mypy", "error")
			report.findings.append(
				AuditFinding(
					type="typing",
					severity=6.0,
					message="Mypy check timed out after 60s",
					metadata={"stdout": te.stdout.decode() if isinstance(te.stdout, bytes) else (te.stdout or "")},
				)
			)

	def _audit_tests(self, repo_path: str, report: AuditReport) -> None:
		"""Pytest of the live checkout, unit tests only (integration excluded)."""
		self.logger.info(f"Auditing tests for {repo_path}")
		try:
			pytest = subprocess.run(
				[self.uv_path, "run", "pytest", "-q", "-p", "no:cacheprovider", "-m", "not integration", "--ignore=tests/integration"],
				cwd=repo_path,
				stdout=subprocess.PIPE,
				stderr=subprocess.STDOUT,
				text=True,
				timeout=120,
			)
			if pytest.returncode != 0:
				report.status = "yellow"
				self._record_step(repo_path, "tests", "fail")
				failed_tests = [line for line in pytest.stdout.splitlines() if line.startswith("FAILED ") or line.startswith("ERROR ")]
				detailed_msg = "\n".join(failed_tests[:5]) if failed_tests else (pytest.stdout[-300:] if pytest.stdout else "Pytest suite failed")
				if len(failed_tests) > 5:
					detailed_msg += f"\n... and {len(failed_tests) - 5} more failures."

				report.findings.append(
					AuditFinding(type="test", severity=5.0, message=f"Pytest suite failed:\n{detailed_msg}", metadata={"stdout": pytest.stdout})
				)
			else:
				self._record_step(repo_path, "tests", "pass")
		except subprocess.TimeoutExpired as te:
			report.status = "yellow"
			self._record_step(repo_path, "tests", "error")
			report.findings.append(
				AuditFinding(
					type="test",
					severity=7.0,
					message="Pytest suite timed out after 120s",
					metadata={"stdout": te.stdout.decode() if isinstance(te.stdout, bytes) else (te.stdout or "")},
				)
			)

	def _load_log_offsets(self) -> Dict[str, int]:
		try:
			if self.log_offsets_file.exists():
				offsets: Dict[str, int] = json.loads(self.log_offsets_file.read_text(encoding="utf-8"))
				return offsets
		except Exception:
			pass
		return {}

	def _save_log_offsets(self, offsets: Dict[str, int]) -> None:
		try:
			self.log_offsets_file.parent.mkdir(parents=True, exist_ok=True)
			self.log_offsets_file.write_text(json.dumps(offsets), encoding="utf-8")
		except Exception as e:
			self.logger.warning(f"Failed to persist log offsets: {e}")

	def _read_log_new_lines(self, filepath: Path, max_bytes: int = 262144) -> List[str]:
		"""Return only lines written since the last audit (byte-offset cursor per file).

		First sight of a file initializes the cursor at its current end and returns
		nothing (history is not re-scanned — mirrors the journalctl cursor). Truncation
		or rotation (size shrank) resets the cursor to 0. This is what stops a stale
		error in the tail from re-firing a pain signal on every audit.
		"""
		if not filepath.exists() or not filepath.is_file():
			return []
		try:
			key = str(filepath.resolve())
			offsets = self._load_log_offsets()
			current_size = filepath.stat().st_size
			if key not in offsets:
				offsets[key] = current_size
				self._save_log_offsets(offsets)
				return []
			start = offsets[key]
			if current_size < start:
				start = 0
			if current_size - start > max_bytes:
				start = current_size - max_bytes
			with open(filepath, "rb") as f:
				f.seek(start)
				chunk = f.read(current_size - start)
			offsets[key] = current_size
			self._save_log_offsets(offsets)
			return chunk.decode("utf-8", errors="ignore").splitlines()
		except Exception as e:
			self.logger.warning(f"Failed to read new lines of {filepath}: {e}")
			return []

	def audit_runtime(self) -> AuditReport:
		"""Run dynamic runtime checks on Daemons and Logs."""
		report = AuditReport(status="green")
		self.logger.info("Auditing System Daemons and Runtime Logs...")

		# 1. Find all redpill units
		units_res = subprocess.run(
			["systemctl", "--user", "list-units", "--all", "--plain", "--no-legend"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
		)
		redpill_units = [line.split()[0] for line in units_res.stdout.splitlines() if line.startswith("redpill-")]

		# 2. Check failed systemd units
		failed_res = subprocess.run(
			["systemctl", "--user", "list-units", "--state=failed", "--plain", "--no-legend"],
			stdout=subprocess.PIPE,
			stderr=subprocess.STDOUT,
			text=True,
		)
		failed_daemons = [line.split()[0] for line in failed_res.stdout.splitlines() if line.startswith("redpill-")]

		if failed_daemons:
			report.status = "red"
			report.findings.append(
				AuditFinding(
					type="daemon",
					severity=9.0,
					message="Failed Red Pill daemons detected:\n" + "\n".join(failed_daemons),
					metadata={"failed_units": failed_daemons},
				)
			)
		else:
			self.memory_mgr.evaporate_signals("signal_daemon_failure")

		# 3. Scan journalctl for errors since last audit using a cursor file
		all_errors = []
		if redpill_units:
			from red_pill.core.paths import get_data_dir

			cursor_file = get_data_dir() / "auditor_journal_cursor"
			if not cursor_file.exists():
				# Initialize cursor at the current end of journal to avoid parsing history
				subprocess.run(["journalctl", "--user", "-n", "0", f"--cursor-file={cursor_file}"])

			cmd = ["journalctl", "--user", f"--cursor-file={cursor_file}", "--no-pager", "-p", "4"]
			for u in redpill_units:
				cmd.extend(["-u", u])

			jour_res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
			if jour_res.returncode == 0:
				for line in jour_res.stdout.splitlines():
					# Case-insensitive check for error signatures
					line_lower = line.lower()
					if "error" in line_lower or "exception" in line_lower or "traceback" in line_lower or "fatal" in line_lower:
						if "llama_model_loader" in line_lower:
							continue
						# Prevent self-referential feedback loops from the auditor's own logging
						if "active pain detected" in line_lower or "recent daemon errors in journal" in line_lower:
							continue
						# Filter ASGI/uvicorn framework internals (not real application errors)
						if "exception in asgi application" in line_lower:
							continue
						if "starlette/" in line_lower or "uvicorn/" in line_lower:
							continue
						all_errors.append(line)

		# 4. Scan external service error logs (stdout/stderr redirected to files)
		from red_pill.core.paths import get_agent_dir, get_daemon_persistent_dir

		external_logs = [
			get_daemon_persistent_dir() / "error.log",
			get_agent_dir() / "bunker_daemon_error.log",
		]
		for log_path in external_logs:
			if log_path.exists():
				lines = self._read_log_new_lines(log_path)
				for line in lines:
					line_lower = line.lower()
					if "error" in line_lower or "exception" in line_lower or "traceback" in line_lower or "fatal" in line_lower:
						if "llama_model_loader" in line_lower:
							continue
						if "active pain detected" in line_lower or "recent daemon errors in journal" in line_lower:
							continue
						# Filter benign ASGI/uvicorn framework noise (model load/unload cycles)
						if "exception in asgi application" in line_lower:
							continue
						if "starlette/" in line_lower or "uvicorn/" in line_lower:
							continue
						# Filter GNOME desktop noise (gnome-keyring, gnome-software, gnome-shell)
						if "gnome-keyring" in line_lower or "gnome-software" in line_lower or "gnome-shell" in line_lower:
							continue
						all_errors.append(f"[{log_path.name}] {line}")

		if all_errors:
			report.status = "yellow" if report.status == "green" else report.status
			detailed_msg = "\n".join(all_errors[:10])
			if len(all_errors) > 10:
				detailed_msg += f"\n... and {len(all_errors) - 10} more errors."
			report.findings.append(
				AuditFinding(
					type="journal",
					severity=6.0,
					message=f"Recent daemon errors in journal:\n{detailed_msg}",
					metadata={"error_count": len(all_errors)},
				)
			)
		else:
			self.memory_mgr.evaporate_signals("signal_journal_failure")

		# Calculate global intensity based on findings
		report.intensity = sum(f.severity for f in report.findings)
		if any(f.severity >= 8.0 for f in report.findings):
			report.status = "red"
		elif report.findings:
			report.status = "yellow"

		return report

	def _heal_finding(self, plugin: Any, config: Any, finding: AuditFinding) -> bool:
		"""Apply a plugin heal only when the operator enabled auto-heal.

		The Sentinel is the global dispatch point: gating here keeps every
		service/sqlite/duplicate plugin report-only when AUTO_HEAL_ENABLED=false,
		without having to duplicate the check in each plugin.
		"""
		if not bool(getattr(config, "AUTO_HEAL_ENABLED", False)):
			self.logger.info(
				"Sentinel Auditor: report-only (AUTO_HEAL_ENABLED=false); no se ejecuta heal de '%s'.",
				finding.type,
			)
			return False
		try:
			return bool(plugin.heal(config, finding))
		except Exception as heal_err:
			self.logger.error(f"Plugin {plugin.name} failed during heal: {heal_err}")
			return False

	def audit_vitals(self) -> AuditReport:
		"""Run dynamic runtime checks on System Vitals (Memory, VRAM, Net)."""
		report = AuditReport(status="green")
		self.logger.info("Auditing System Vitals...")

		# -- DYNAMIC PLUGIN DISCOVERY --
		import importlib
		import inspect
		import pkgutil

		import red_pill.config as cfg
		import red_pill.metabolism.sentinel_plugins as plugins_pkg
		from red_pill.metabolism.sentinel_plugins.base import SentinelPlugin

		config = cfg.get_config()

		try:
			for _, name, _ in pkgutil.iter_modules(plugins_pkg.__path__):
				module = importlib.import_module(f"red_pill.metabolism.sentinel_plugins.{name}")
				for _, obj in inspect.getmembers(module, inspect.isclass):
					if issubclass(obj, SentinelPlugin) and obj is not SentinelPlugin and not inspect.isabstract(obj):
						plugin = obj()
						try:
							if plugin.is_enabled(config):
								self.logger.info(f"Executing health check plugin: {plugin.name}")
								plugin_findings = plugin.audit(config)
								if plugin_findings:
									for finding in plugin_findings:
										self.logger.warning(f"Sentinel Auditor: Detected issue '{finding.type}': {finding.message}")
										# RFC-OBS-005: el finding sostiene su señal aunque el
										# heal lo cure; la señal muere cuando el finding deja
										# de aparecer, no cuando se cura.
										report.emitted_signals.add(signal_name_for(finding.type))
										healed = self._heal_finding(plugin, config, finding)

										if healed:
											self.logger.info(
												f"Sentinel Auditor: Successfully healed '{finding.type}' for {finding.metadata.get('service', 'unknown')}"
											)
										else:
											if bool(getattr(config, "AUTO_HEAL_ENABLED", False)):
												self.logger.warning(f"Sentinel Auditor: Auto-heal failed/not supported for '{finding.type}'")
											report.findings.append(finding)
						except Exception as e:
							self.logger.error(f"Plugin {plugin.name} failed during audit: {e}")
							report.status = "red"
							report.findings.append(AuditFinding(type="blindness", severity=10.0, message=f"Plugin {plugin.name} CRASHED: {e}"))
		except Exception as e:
			self.logger.error(f"Failed to load sentinel plugins: {e}")

		# 3. VRAM Exhaustion
		try:
			vram_res = subprocess.run(
				["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"], stdout=subprocess.PIPE, text=True
			)
		except FileNotFoundError:
			# No NVIDIA host — skip VRAM check, never drop the whole vitals report.
			vram_res = None
		if vram_res is not None and vram_res.returncode == 0 and vram_res.stdout.strip():
			try:
				used, total = map(int, vram_res.stdout.strip().split(","))
				if total > 0 and (used / total) > 0.95:
					report.status = "yellow" if report.status == "green" else report.status
					report.findings.append(AuditFinding(type="exhaustion", severity=8.0, message=f"VRAM Exhaustion Risk: {used}/{total} MB"))
			except Exception:
				pass

		# 4. Sensory Blindness (Network/LLM)
		import urllib.error
		import urllib.request

		try:
			urllib.request.urlopen("https://api.openai.com/v1/models", timeout=3)
		except Exception as e:
			if hasattr(e, "code") and e.code == 401:
				pass
			else:
				report.status = "yellow" if report.status == "green" else report.status
				report.findings.append(
					AuditFinding(type="blindness", severity=7.0, message=f"Sensory Blindness: Cannot reach external LLM endpoints ({e})")
				)

		# 5. OOM Killer in dmesg
		dmesg_res = subprocess.run(["dmesg", "-T"], stdout=subprocess.PIPE, text=True)
		if dmesg_res.returncode == 0:
			oom_lines = [line for line in dmesg_res.stdout.splitlines()[-500:] if "Out of memory: Killed process" in line and "redpill" in line]
			if oom_lines:
				report.status = "red"
				report.findings.append(
					AuditFinding(
						type="exhaustion", severity=10.0, message="OOM Killer executed against a redpill process:\n" + "\n".join(oom_lines[-5:])
					)
				)

		report.intensity = sum(f.severity for f in report.findings)
		if any(f.severity >= 8.0 for f in report.findings):
			report.status = "red"
		elif report.findings:
			report.status = "yellow"

		return report

	def sync_to_thalamus(self, report: AuditReport):
		"""Inject audit findings into signal_memories."""
		self.logger.info(f"Sentinel Analysis complete. Status: {report.status}. Intensity: {report.intensity}")

		for finding in report.findings:
			if finding.severity >= 5.0:
				# Deduce signal name and criticality
				signal_name = signal_name_for(finding.type)
				report.emitted_signals.add(signal_name)
				criticality = "CRITICAL" if finding.severity >= 8.0 else "WARNING"

				self.logger.warning(f"Active Pain detected: {finding.message}")
				grace: Dict[str, Any] = {}
				try:
					from red_pill.metabolism.reconcile import restore_within_grace

					grace = restore_within_grace(signal_name)
					if grace:
						self.logger.info(f"[RECONCILE] gracia: '{signal_name}' vuelve dentro de la ventana; conserva su edad y acuse")
				except Exception as grace_ex:
					self.logger.debug(f"[RECONCILE] gracia no disponible para '{signal_name}': {grace_ex}")
				self.memory_mgr.inject_signal(
					name=signal_name,
					intensity=finding.severity,
					signal_type="pain",
					source="SentinelAuditor",
					criticality=criticality,
					originator="Sentinel",
					message=(finding.message or "")[:500],
					restore_first_seen_at=grace.get("first_seen_at"),
					restore_acked_at=grace.get("acked_at"),
					restore_acked_intensity=grace.get("acked_intensity"),
				)
				# Drop a task report in MinionInbox for repository checks (formatting, typing, test)
				if finding.type in ("formatting", "typing", "test"):
					try:
						from red_pill.core.inbox import MinionInbox

						MinionInbox().drop_report(
							event_id=signal_name,
							source="SentinelAuditor",
							status="pain",
							content=finding.message,
							originator="Sentinel",
						)
						self.logger.info(f"Dropped auto-heal task in MinionInbox for '{signal_name}'")
					except Exception as inbox_ex:
						self.logger.error(f"Failed to drop task in MinionInbox: {inbox_ex}")


if __name__ == "__main__":
	import argparse

	parser = argparse.ArgumentParser()
	parser.add_argument("--force", action="store_true", help="Force validation and heal existing signals")
	args = parser.parse_args()

	logging.basicConfig(level=logging.INFO)
	from red_pill.core.paths import get_bunker_root

	auditor = SentinelAuditor(target_repos=[str(get_bunker_root().parent / "pure-mls"), str(get_bunker_root())], force=args.force)
	for repo in auditor.target_repos:
		res = auditor.audit_repo(repo)
		auditor.sync_to_thalamus(res)
		print(f"Audit of {repo}: {res.status} (Intensity: {res.intensity})")
	auditor.close_round(auditor.target_repos)
