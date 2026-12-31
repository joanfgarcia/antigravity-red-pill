import ast
import logging
import os
import re
import subprocess
from typing import Any, Dict, List

from red_pill.swarm.agents.edge_engine import EdgeEngine
from red_pill.swarm.base import Minion

logger = logging.getLogger(__name__)


class HealerMinion(Minion):
	"""
	Specialized Minion for automated code repair.
	Integrates with Mypy and EdgeEngine for autonomous healing.
	"""

	name: str = "Healer"
	specialization: str = "Automated Code Repair"

	async def execute(self, task: str, **kwargs) -> Dict[str, Any]:
		"""
		Executes a healing cycle.
		Target: defaults to 'src/red_pill/' unless 'path' is provided.
		"""
		engine = EdgeEngine()
		dry_run = kwargs.get("dry_run", False)
		path = kwargs.get("path", "src/red_pill/")
		self.log(f"--- [Healer] Initializing Healing Cycle for: {path} ---")

		if not engine.available:
			return {"status": "error", "error": "No edge model configured for the local router."}

		# 1. Run Mypy to find targets
		raw_errors = self._run_mypy(path)
		if not raw_errors:
			return {"status": "success", "message": "No errors found. System tissue is healthy.", "fixes": 0}

		grouped_errors = self._parse_errors(raw_errors)
		total_fixes = 0

		# 2. Heal each file
		for file_path, errors in grouped_errors.items():
			fixes = self._heal_file(file_path, errors, engine, dry_run)
			total_fixes += fixes

		return {
			"status": "success",
			"message": f"Healing cycle complete. {total_fixes} lines repaired.",
			"fixes": total_fixes,
			"errors_addressed": len(raw_errors),
			"modified_files": total_fixes > 0,
		}

	def _run_mypy(self, path: str) -> List[str]:
		"""Captures raw mypy output."""
		try:
			result = subprocess.run(["uv", "run", "mypy", path, "--no-error-summary"], capture_output=True, text=True)
			return result.stdout.splitlines()
		except Exception as e:
			logger.error(f"Healer failed to run mypy: {e}")
			return []

	def _parse_errors(self, lines: List[str]) -> Dict[str, List[Dict]]:
		"""Groups errors by file."""
		parsed: Dict[str, List[Dict[str, Any]]] = {}
		for line in lines:
			match = re.match(r"([^:]+):(\d+): error: (.+)", line)
			if match:
				file_path = match.group(1)
				line_num = int(match.group(2))
				error_msg = match.group(3)

				if file_path not in parsed:
					parsed[file_path] = []
				parsed[file_path].append({"line": line_num, "msg": error_msg})
		return parsed

	def _heal_file(self, file_path: str, errors: List[Dict], engine: EdgeEngine, dry_run: bool) -> int:
		"""Applies fixes to a single file using EdgeEngine."""
		if not os.path.exists(file_path):
			return 0

		self.log(f"Processing {file_path} ({len(errors)} issues)...")

		with open(file_path, "r") as f:
			lines = f.read().splitlines()

		# Fix from bottom to top to preserve line numbers
		errors.sort(key=lambda x: x["line"], reverse=True)
		fixes_applied = 0

		for err in errors:
			line_idx = err["line"] - 1
			if line_idx >= len(lines):
				continue

			original_line = lines[line_idx]
			# Context window
			start_win = max(0, line_idx - 5)
			end_win = min(len(lines), line_idx + 5)
			context = "\n".join([f"{j + 1}: {line}" for j, line in enumerate(lines[start_win:end_win], start=start_win)])

			from red_pill.core import prompts as core

			prompt = core.render(
				"swarm",
				"healer_fix_user",
				file_path=file_path,
				error=err["msg"],
				line=err["line"],
				original_line=original_line,
			)

			try:
				raw_correction = engine.synthesize_strict(context, prompt)
			except Exception as e:  # noqa: BLE001 — sin inferencia no se toca la línea
				self.log(f"  [SKIP] L{err['line']}: inferencia no disponible ({e})")
				continue
			correction = self._clean_correction(raw_correction)
			# El LLM (o la limpieza) puede perder la indentación inicial: si la línea
			# original estaba indentada y la corrección llega a columna 0, re-indentar
			# con el sangrado original. Una línea desindentada = SyntaxError garantizado.
			if correction and not correction[:1].isspace():
				indent = original_line[: len(original_line) - len(original_line.lstrip())]
				if indent:
					correction = indent + correction.lstrip()

			if correction and correction != original_line:
				self.log(f"  [Fix] L{err['line']}: {original_line.strip()} -> {correction.strip()}")
				lines[line_idx] = correction
				fixes_applied += 1

		if not dry_run and fixes_applied > 0:
			new_source = "\n".join(lines) + "\n"
			# Gate de sintaxis: JAMÁS escribir a disco código que no parsea. Un heal
			# fallido debe dejar el archivo intacto, no mutilado (un healer que rompe
			# distiller.py tumba el ciclo de sueño de las 03:00 entero).
			try:
				ast.parse(new_source)
			except SyntaxError as e:
				self.log(f"  [ABORT] Healed source for {file_path} does not parse ({e}). Discarding all fixes for this file.")
				return 0
			with open(file_path, "w") as f:
				f.write(new_source)

		return fixes_applied

	def _clean_correction(self, raw: str) -> str:
		"""Cleans LLM output to extract a single code line, PRESERVING leading indentation.

		El .strip() original destruía el sangrado inicial de la línea corregida,
		dejándola en columna 0 aunque el modelo la devolviera perfecta.
		"""
		clean = raw.strip("\n\r")
		clean = re.sub(r"^```python[ \t]*\n?", "", clean, flags=re.IGNORECASE)
		clean = re.sub(r"^```[ \t]*\n?", "", clean)
		clean = re.sub(r"\n?[ \t]*```[ \t]*$", "", clean)
		lines = [ln for ln in clean.splitlines() if ln.strip()]
		return lines[0].rstrip() if lines else ""
