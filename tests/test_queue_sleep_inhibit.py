"""El queue worker no debe morir si systemd-inhibit no puede inhibir el sueño.

En un boot sin sesión activa del usuario (pantalla de login), systemd-inhibit
sale 1 sin lanzar el comando → el timer reintentaba cada minuto y la cola queda
muerta (nocturno PENDING desde las 03:00). El wrapper debe caer al comando.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
WRAPPER = REPO / "scripts" / "run_with_sleep_inhibit.sh"


def _fake_inhibit(tmp_path: Path) -> Path:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	script = bin_dir / "systemd-inhibit"
	script.write_text(
		'#!/bin/sh\nif [ "${FAKE_INHIBIT_OK:-0}" = "1" ]; then\n  shift 3\n  exec "$@"\nfi\necho \'Failed to inhibit: Access denied\' >&2\nexit 1\n',
		encoding="utf-8",
	)
	script.chmod(0o755)
	return bin_dir


def _run(tmp_path: Path, inhibit_ok: bool) -> subprocess.CompletedProcess[str]:
	bin_dir = _fake_inhibit(tmp_path)
	env = dict(os.environ)
	env["PATH"] = f"{bin_dir}:{env['PATH']}"
	env["FAKE_INHIBIT_OK"] = "1" if inhibit_ok else "0"
	return subprocess.run(
		["/bin/bash", str(WRAPPER), "/bin/echo", "worker-ran"],
		env=env,
		capture_output=True,
		text=True,
		check=False,
	)


def test_wrapper_exists_and_is_executable():
	assert WRAPPER.exists()
	assert os.access(WRAPPER, os.X_OK)


def test_wrapper_falls_back_when_inhibit_denied(tmp_path):
	res = _run(tmp_path, inhibit_ok=False)
	assert res.returncode == 0
	assert "worker-ran" in res.stdout
	assert "[sleep-inhibit]" in res.stderr


def test_wrapper_uses_inhibit_when_available(tmp_path):
	res = _run(tmp_path, inhibit_ok=True)
	assert res.returncode == 0
	assert "worker-ran" in res.stdout
	assert "[sleep-inhibit]" not in res.stderr


def test_schedule_pulse_uses_sleep_inhibit_wrapper():
	src = (REPO / "scripts" / "schedule_pulse.py").read_text(encoding="utf-8")
	assert "SLEEP_INHIBIT_WRAPPER" in src
	assert "run_with_sleep_inhibit.sh" in src
	assert 'f"systemd-inhibit' not in src
