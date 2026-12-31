"""Guardia de imports de inferencia local (RFC-INFER-001 D-11, R0).

Prohíbe ``llama_cpp`` y el acceso CUDA (``torch.cuda``) en el runtime de
red-pill. Los infractores actuales están en allowlist con su rodaja de
eliminación; la lista se compara exacta contra el escaneo para que, al limpiar
un archivo en R1/R3, la allowlist no quede obsoleta y siga cazando regresiones.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = ROOT / "src" / "red_pill"

ALLOWLIST: dict[str, tuple[set[str], str]] = {
	"core/providers.py": (
		{"import:llama_cpp", "import:torch", "torch.cuda"},
		"R3: SipInferenceProvider/LlamaCppInferenceProvider salen del runtime",
	),
	"inference/runtime.py": (
		{"import:llama_cpp"},
		"F2: handlers de thinking se mueven al router/runner",
	),
	"inference/local_backend.py": (
		{"import:llama_cpp"},
		"R3/F2: fallback stock in-process sale del runtime",
	),
	"swarm/agents/edge_engine.py": (
		{"import:llama_cpp"},
		"R1: EdgeEngine pasa a inference_client",
	),
	"config.py": (
		{"import:torch", "torch.cuda"},
		"Telemetría VRAM de configuración (BE_WATER); revisar en medición F1",
	),
	"rituals.py": (
		{"import:torch", "torch.cuda"},
		"Telemetría de mantenimiento (CUDA); revisar en limpieza F1/F3",
	),
}


def _is_name(node: ast.AST, name: str) -> bool:
	return isinstance(node, ast.Name) and node.id == name


def scan_source(source: str) -> set[str]:
	"""Devuelve los tipos de infracción de un fuente Python."""

	try:
		tree = ast.parse(source)
	except SyntaxError:
		return set()
	torch_aliases: set[str] = {"torch"}
	violations: set[str] = set()
	for node in ast.walk(tree):
		if isinstance(node, ast.Import):
			for alias in node.names:
				root = alias.name.split(".", 1)[0]
				if root == "llama_cpp":
					violations.add("import:llama_cpp")
				if root == "torch":
					violations.add("import:torch")
					torch_aliases.add(alias.asname or "torch")
				if alias.name == "torch.cuda":
					violations.add("torch.cuda")
		elif isinstance(node, ast.ImportFrom):
			module = node.module or ""
			if module == "llama_cpp" or module.startswith("llama_cpp."):
				violations.add("import:llama_cpp")
			if module == "torch" or module.startswith("torch."):
				violations.add("import:torch")
			if module == "torch" and any(alias.name == "cuda" for alias in node.names):
				violations.add("torch.cuda")
			if module == "torch.cuda" or module.startswith("torch.cuda."):
				violations.add("torch.cuda")
		elif isinstance(node, ast.Attribute):
			if isinstance(node.value, ast.Name) and node.value.id in torch_aliases and node.attr == "cuda":
				violations.add("torch.cuda")
	return violations


def scan_tree() -> dict[str, set[str]]:
	found: dict[str, set[str]] = {}
	for path in sorted(SRC_ROOT.rglob("*.py")):
		if "__pycache__" in path.parts:
			continue
		violations = scan_source(path.read_text(encoding="utf-8"))
		if violations:
			found[path.relative_to(SRC_ROOT).as_posix()] = violations
	return found


def test_no_new_llama_cpp_or_cuda_in_red_pill_runtime():
	found = scan_tree()
	unexpected = {path: kinds for path, kinds in found.items() if path not in ALLOWLIST}
	assert not unexpected, (
		"Imports prohibidos en runtime de red-pill (usa inference_client/router): "
		f"{ {path: sorted(kinds) for path, kinds in unexpected.items()} }"
	)
	for path, (expected_kinds, reason) in ALLOWLIST.items():
		actual = found.get(path, set())
		assert actual == expected_kinds, (
			f"Allowlist desactualizada para {path}: esperado {sorted(expected_kinds)}, "
			f"encontrado {sorted(actual)} ({reason}). Actualiza la allowlist al limpiar o si cambia el infractor."
		)


def test_guard_detects_new_violations():
	assert scan_source("from llama_cpp import Llama\n") == {"import:llama_cpp"}
	assert scan_source("import llama_cpp.llama_chat_format as f\n") == {"import:llama_cpp"}
	assert scan_source("import torch\nx = torch.cuda.is_available()\n") == {"import:torch", "torch.cuda"}
	assert scan_source("from torch import cuda\n") == {"import:torch", "torch.cuda"}
	assert scan_source("import torch as t\nx = t.cuda.get_device_properties(0)\n") == {"import:torch", "torch.cuda"}
	assert scan_source("import torch.nn as nn\n") == {"import:torch"}
	assert scan_source("x = 'llama_cpp mencionado en un string'\n") == set()


def test_inference_client_import_is_engine_free():
	code = (
		"import sys\n"
		"import red_pill.core.inference_client as client\n"
		"assert 'llama_cpp' not in sys.modules, 'llama_cpp importado por inference_client'\n"
		"assert 'torch' not in sys.modules, 'torch importado por inference_client'\n"
		"assert client.InferenceClient\n"
	)
	proc = subprocess.run(
		[sys.executable, "-c", code],
		cwd=ROOT,
		env={"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin"},
		capture_output=True,
		text=True,
		timeout=10,
	)
	assert proc.returncode == 0, proc.stderr or proc.stdout
