"""Resolución del CLI de OpenCode tras el reparto GUI/CLI de la 2.6.3.

El `.deb` 2.6.3 deja la GUI en `/usr/bin/opencode` (`opencode-rune ...`) y el
CLI en `/usr/share/opencode/opencode-cli`; el TUI actualizado vive en
`~/.opencode/bin/opencode`. Red Pill necesita el CLI (`run --format json`): no
debe resolver nunca la GUI si hay un CLI disponible, y los units de systemd deben
llevar `~/.opencode/bin` en el PATH.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from red_pill.core import paths
from red_pill.swarm.bridges import opencode as bridge_mod


def _fake_exe(path: Path) -> Path:
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
	path.chmod(0o755)
	return path


def test_resolver_prefiere_cli_del_home_sobre_gui_del_path(tmp_path, monkeypatch):
	home = tmp_path / "home"
	cli = _fake_exe(home / ".opencode" / "bin" / "opencode")
	monkeypatch.setenv("HOME", str(home))
	monkeypatch.delenv("OPENCODE_BIN", raising=False)
	monkeypatch.setattr(paths.shutil, "which", lambda name: "/usr/bin/opencode" if name == "opencode" else None)

	assert paths.find_harness_binary("opencode") == str(cli)


def test_resolver_honra_opencode_bin(tmp_path, monkeypatch):
	monkeypatch.setenv("HOME", str(tmp_path / "home"))
	monkeypatch.setenv("OPENCODE_BIN", "/custom/opencode")
	assert paths.find_harness_binary("opencode") == "/custom/opencode"


def test_resolver_rechaza_gui_si_no_hay_cli(tmp_path, monkeypatch):
	home = tmp_path / "home"
	home.mkdir()
	monkeypatch.setenv("HOME", str(home))
	monkeypatch.delenv("OPENCODE_BIN", raising=False)
	monkeypatch.setattr(paths.shutil, "which", lambda name: "/usr/bin/opencode" if name == "opencode" else None)
	monkeypatch.setattr(paths, "_is_opencode_gui", lambda binary: binary == "/usr/bin/opencode")
	# El resto de candidatos absolutos del host no deben colarse en el test.
	monkeypatch.setattr(paths.os, "access", lambda p, mode: str(p) == "/usr/bin/opencode")

	assert paths.find_harness_binary("opencode") == ""


def test_is_opencode_gui_distingue_rune_de_cli(monkeypatch):
	class _Proc:
		stderr = ""

		def __init__(self, out: str):
			self.stdout = out

	monkeypatch.setattr(paths.subprocess, "run", lambda *a, **k: _Proc("opencode-rune 2.6.3 (stable)\n"))
	assert paths._is_opencode_gui("/usr/bin/opencode") is True
	monkeypatch.setattr(paths.subprocess, "run", lambda *a, **k: _Proc("opencode v2.6.3\n"))
	assert paths._is_opencode_gui("/usr/share/opencode/opencode-cli") is False


def test_bridge_usa_el_resolutor_canonico(monkeypatch):
	monkeypatch.setattr("red_pill.core.paths.find_harness_binary", lambda name: f"/resolved/{name}")
	assert bridge_mod._resolve_opencode_bin() == "/resolved/opencode"


def test_bridge_sin_cli_devuelve_none(monkeypatch):
	monkeypatch.setattr("red_pill.core.paths.find_harness_binary", lambda name: "")
	assert bridge_mod._resolve_opencode_bin() is None


def test_schedule_pulse_pone_opencode_bin_en_el_path_de_los_units(tmp_path, monkeypatch):
	repo = Path(__file__).resolve().parent.parent
	script = repo / "scripts" / "schedule_pulse.py"
	spec = importlib.util.spec_from_file_location("schedule_pulse_under_test", script)
	sp = importlib.util.module_from_spec(spec)
	sys.modules["schedule_pulse_under_test"] = sp
	spec.loader.exec_module(sp)

	home = tmp_path / "home"
	monkeypatch.setenv("HOME", str(home))
	unit_dir = tmp_path / "systemd"
	unit_dir.mkdir()
	monkeypatch.setattr(sp, "SYSTEMD_USER_DIR", str(unit_dir))
	sp._write_systemd_unit("redpill-test.service", "/bin/true", "test unit")

	content = (unit_dir / "redpill-test.service").read_text(encoding="utf-8")
	path_line = next(line for line in content.splitlines() if line.startswith('Environment="PATH='))
	parts = path_line.split("PATH=", 1)[1].rstrip('"').split(":")
	assert str(home / ".opencode" / "bin") in parts
	assert parts.index(str(home / ".opencode" / "bin")) < parts.index("/usr/bin")
