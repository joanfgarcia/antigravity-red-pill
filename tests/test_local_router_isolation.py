"""Aislamiento del router local respecto a red-pill (RFC-INFER-001 F2-a).

Cubre el criterio §4.0.5 F2 #1: ningún módulo de ``local_router`` importa
``red_pill.*``; el router arranca/valida configuración incluso si ``red_pill``
está bloqueado y su proceso no carga ``llama_cpp``/``torch`` ni abre
``/dev/nvidia*``.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "local_router"


def scan_red_pill_imports(source: str) -> set[str]:
	tree = ast.parse(source)
	found: set[str] = set()
	for node in ast.walk(tree):
		if isinstance(node, ast.Import):
			for alias in node.names:
				if alias.name == "red_pill" or alias.name.startswith("red_pill."):
					found.add(alias.name)
		elif isinstance(node, ast.ImportFrom):
			module = node.module or ""
			if module == "red_pill" or module.startswith("red_pill."):
				found.add(module)
	return found


def test_local_router_no_importa_red_pill():
	offenders: dict[str, set[str]] = {}
	for path in sorted(PKG.rglob("*.py")):
		if "__pycache__" in path.parts:
			continue
		imports = scan_red_pill_imports(path.read_text(encoding="utf-8"))
		if imports:
			offenders[path.relative_to(ROOT).as_posix()] = imports
	assert not offenders, f"local_router importa red_pill.*: {offenders}"


def test_check_arranca_con_red_pill_bloqueado_sin_motores_ni_nvidia(tmp_path):
	cfg = tmp_path / "router.json"
	cfg.write_text(
		json.dumps(
			{
				"listen": {"host": "127.0.0.1", "port": 8780},
				"models": {"m1": {"unit": "u.service", "port": 9001, "context": 1024}},
			}
		),
		encoding="utf-8",
	)
	code = r"""
import importlib.abc, json, os, runpy, sys

class _BlockRedPill(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "red_pill" or fullname.startswith("red_pill."):
            raise ImportError("red_pill bloqueado para el router")
        return None

sys.meta_path.insert(0, _BlockRedPill())
sys.argv = ["local_router", "--check", "--config", sys.argv[1]]
runpy.run_module("local_router", run_name="__main__")
assert "red_pill" not in sys.modules
assert "llama_cpp" not in sys.modules
assert "torch" not in sys.modules
bad = []
for fd in os.listdir("/proc/self/fd"):
    try:
        target = os.readlink(f"/proc/self/fd/{fd}")
    except OSError:
        continue
    if target.startswith("/dev/nvidia"):
        bad.append(target)
assert not bad, bad
"""
	proc = subprocess.run(
		[sys.executable, "-c", code, str(cfg)],
		cwd=ROOT,
		env={"PYTHONPATH": str(ROOT), "PATH": "/usr/bin:/bin"},
		capture_output=True,
		text=True,
		timeout=30,
	)
	assert proc.returncode == 0, proc.stderr or proc.stdout
	payload = json.loads(proc.stdout)
	assert payload["default_model"] == "m1"
	assert "m1" in payload["models"]


def test_entrypoint_paquete_es_el_unico_router():
	import local_router.__main__ as entry
	import local_router.router as canonical

	assert entry.main is canonical.main
