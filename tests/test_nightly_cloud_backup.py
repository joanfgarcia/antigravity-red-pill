"""Wrapper nocturno: encola el backup como hijo del job de sueño."""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WRAPPER = REPO / "scripts" / "nightly_cloud_backup.sh"


def test_wrapper_encola_backup_con_parent(tmp_path):
	calls = tmp_path / "calls"
	stub = tmp_path / "red-pill"
	stub.write_text(
		"#!/usr/bin/env bash\n"
		'echo "$@" >> "$CALLS"\n'
		'echo "[OK] Job 12345678-1234-1234-1234-123456789012 encolado (source=dag_job, priority=8)."\n',
		encoding="utf-8",
	)
	stub.chmod(0o755)
	env = {**os.environ, "RED_PILL_BIN": str(stub), "CALLS": str(calls)}
	res = subprocess.run(["bash", str(WRAPPER)], cwd=str(REPO), env=env, capture_output=True, text=True)
	assert res.returncode == 0, res.stderr
	lines = calls.read_text(encoding="utf-8").splitlines()
	assert len(lines) == 2
	assert "configs/jobs/nightly.yaml" in lines[0]
	assert "--recipe cloud_backup" in lines[1]
	assert "--parent 12345678" in lines[1]
	assert "--singleton" in lines[1]


def test_schedule_pulse_usa_el_wrapper_en_el_nightly():
	"""El timer re-instalado no puede volver a encolar solo el nightly (perdería el backup hijo)."""
	script = REPO / "scripts" / "schedule_pulse.py"
	spec = importlib.util.spec_from_file_location("schedule_pulse_nightly_test", script)
	sp = importlib.util.module_from_spec(spec)
	sys.modules["schedule_pulse_nightly_test"] = sp
	spec.loader.exec_module(sp)
	cmd = sp._nightly_enqueue_command()
	assert "/bin/bash" in cmd
	assert cmd.endswith("scripts/nightly_cloud_backup.sh")
	src = script.read_text(encoding="utf-8")
	assert "NIGHTLY_WRAPPER" in src
	# El bloque Linux de _install_linux no llama directo a `job submit` para el nightly.
	linux_block = src.split("def _install_linux", 1)[1].split("def _write_systemd_unit", 1)[0]
	assert "_nightly_enqueue_command()" in linux_block
	assert "job submit --recipe" not in linux_block
