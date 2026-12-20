#!/usr/bin/env python3
"""
schedule_pulse.py — Cross-Platform Red Pill Heartbeat Scheduler
=============================================================
Registers periodic oneshot tasks (Pulse, Telemetry, Queue).
"""

import argparse
import os
import platform
import shlex
import shutil
import subprocess
import sys
import textwrap

from red_pill.core.paths import get_launchd_dir, get_opencode_bin_dir, get_systemd_user_dir, get_uv_bin

# Config
DEFAULT_INTERVAL_HOURS = 1
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# Systemd unit names (Linux)
WAKE_SERVICE = "redpill-wake.service"
WAKE_TIMER = "redpill-wake.timer"
SLEEP_SERVICE = "redpill-sleep.service"
SLEEP_TIMER = "redpill-sleep.timer"
CHRONICLE_SERVICE = "redpill-chronicle.service"
CHRONICLE_TIMER = "redpill-chronicle.timer"
NIGHTLY_SERVICE = "redpill-nightly.service"
NIGHTLY_TIMER = "redpill-nightly.timer"
GRAPHIFY_SERVICE = "redpill-graphify.service"
GRAPHIFY_TIMER = "redpill-graphify.timer"
BANK_JANITOR_SERVICE = "redpill-bank-janitor.service"
BANK_JANITOR_TIMER = "redpill-bank-janitor.timer"
COMPACT_SWEEP_SERVICE = "redpill-compact-sweep.service"
COMPACT_SWEEP_TIMER = "redpill-compact-sweep.timer"
SYSTEMD_USER_DIR = str(get_systemd_user_dir())

# Launchd label (macOS)
LAUNCHD_LABEL = "com.redpill.pulse"
LAUNCHD_PLIST = str(get_launchd_dir() / f"{LAUNCHD_LABEL}.plist")

# Task Scheduler name (Windows)
TASK_NAME_PULSE = "RedPill-Pulse"
TASK_NAME_TELEMETRY = "RedPill-Telemetry"
TASK_NAME_QUEUE = "RedPill-Queue"

# Scripts
TRIGGER_SCRIPT = os.path.join(PROJECT_ROOT, "scripts", "trigger_pulse.py")
TELEMETRY_SCRIPT = os.path.join(PROJECT_ROOT, "scripts", "bunker_telemetry.py")
SLEEP_INHIBIT_WRAPPER = os.path.join(PROJECT_ROOT, "scripts", "run_with_sleep_inhibit.sh")

# Recetas de los ciclos nocturnos: los timers de calendario ENCOLAN el job en la
# cola central en vez de ejecutar el ciclo directamente — el runner serializa
# sueño/chronicle/entrenamiento y nadie roba la VRAM a nadie (28 jul 2026).
SLEEP_RECIPE = os.path.join(PROJECT_ROOT, "configs", "jobs", "sleep.yaml")
CHRONICLE_RECIPE = os.path.join(PROJECT_ROOT, "configs", "jobs", "chronicle.yaml")
# Fase 4 §5.3 (opción A): un ÚNICO ciclo nocturno compone chronicle → sleep.
NIGHTLY_RECIPE = os.path.join(PROJECT_ROOT, "configs", "jobs", "nightly.yaml")
# El enqueue del nightly va por este wrapper: encola el ciclo y, como hijo suyo
# (`--parent`), el backup cloud completo. Llamar directo a `job submit` (solo la
# receta nightly) deja el backup sin encolar — regresión medida 2026-12-20:
# ninguna noche del 16 al 19 tuvo backup.
NIGHTLY_WRAPPER = os.path.join(PROJECT_ROOT, "scripts", "nightly_cloud_backup.sh")


def _nightly_enqueue_command() -> str:
	"""Comando de enqueue del ciclo nocturno: wrapper (nightly + backup hijo)."""
	return f"/bin/bash {shlex.quote(NIGHTLY_WRAPPER)}"


def _find_uv() -> str:
	"""Return the absolute path to the uv binary."""
	uv = shutil.which("uv")
	if uv:
		return uv
	# Fallback: common install location
	candidate = get_uv_bin()
	if os.path.exists(candidate):
		return candidate
	print("[ERROR] 'uv' not found. Install it first: https://docs.astral.sh/uv/")
	sys.exit(1)


# Linux — systemd user timer


def _is_systemd_available() -> bool:
	import shutil

	if not shutil.which("systemctl"):
		return False
	try:
		res = subprocess.run(["systemctl", "--user", "is-system-running"], capture_output=True)
		# 4 means systemd manager is not running / cannot connect to D-Bus
		return res.returncode != 4
	except Exception:
		return False


def _install_linux(interval_hours: int, uv_path: str) -> None:
	os.makedirs(SYSTEMD_USER_DIR, exist_ok=True)

	# 1. Wake Pulse (Hourly) — Social connectivity, swarm, hive sync
	_write_systemd_unit(WAKE_SERVICE, f"{uv_path} run python {TRIGGER_SCRIPT} --cycle wake", "Red Pill Wake Pulse", type="oneshot")
	_write_systemd_timer(WAKE_TIMER, f"{interval_hours}h", "Timer for Red Pill Wake Pulse (Hourly)")

	# 2. Nightly Cycle (03:00 Daily) — Fase 4 §5.2/5.3 (opción A): un ÚNICO job
	# compone chronicle → sleep. La unit solo ENCOLA (segundos): el ciclo real lo
	# ejecuta el runner de la cola, con prioridad alta y singleton anti-duplicados.
	_write_systemd_unit(
		NIGHTLY_SERVICE,
		_nightly_enqueue_command(),
		"Red Pill Nightly Cycle (chronicle → sleep, enqueue + cloud backup child)",
		type="oneshot",
	)
	_write_calendar_timer(NIGHTLY_TIMER, "*-*-* 03:00:00", "Nightly Cycle (chronicle → sleep)")
	# Migración Fase 4: retirar los pulsos individuales (quedan como recetas manuales).
	for _legacy in (SLEEP_TIMER, SLEEP_SERVICE, CHRONICLE_TIMER, CHRONICLE_SERVICE):
		if _is_systemd_available():
			subprocess.run(["systemctl", "--user", "disable", "--now", _legacy], check=False)
		_legacy_path = os.path.join(SYSTEMD_USER_DIR, _legacy)
		if os.path.exists(_legacy_path):
			os.remove(_legacy_path)

	# 3. Telemetry (Heartbeat) - 10s-30s
	_write_systemd_unit(
		"redpill-telemetry.service", f"{uv_path} run python {TELEMETRY_SCRIPT} --oneshot", "Red Pill Telemetry Heartbeat", type="oneshot"
	)
	_write_systemd_timer("redpill-telemetry.timer", "30s", "Timer for Red Pill Telemetry Heartbeat")

	# 4. Queue (Worker) - 1m — memoria + driver jobs (Centralized Job Manager).
	# systemd-inhibit: un step de GPU no debe morir por la suspensión automática
	# del portátil (CUDA no la sobrevive); el lock se libera al terminar el run.
	# El wrapper cae a ejecutar sin inhibidor si systemd-inhibit no puede (boot
	# en la pantalla de login, sin sesión activa → antes la cola quedaba muerta).
	# MemoryMax: OOM shield para steps pesados en el proceso del worker.
	_write_systemd_unit(
		"redpill-queue.service",
		f"/bin/bash {shlex.quote(SLEEP_INHIBIT_WRAPPER)} {shlex.quote(uv_path)} run python -m red_pill.core.queue_worker --oneshot",
		"Red Pill Queue Worker (memory + resumable jobs)",
		type="oneshot",
		memory_max="10G",
	)
	_write_systemd_timer("redpill-queue.timer", "1m", "Timer for Red Pill Queue Worker (memory + jobs)")

	# 4b. Compact sweep (B-02 safety net) — active continuities only. The
	# compactor may boot a local summarizer, so give the oneshot the same OOM
	# shield as the queue worker instead of the old 1G cap.
	_write_systemd_unit(
		COMPACT_SWEEP_SERVICE,
		f"{uv_path} run red-pill session compact-sweep",
		"Red Pill compact sweep (active continuities, B-02)",
		type="oneshot",
		nice=10,
		memory_max="10G",
		timeout_start_sec=120,
	)
	_write_systemd_timer(COMPACT_SWEEP_TIMER, "15m", "Timer for Red Pill compact sweep (B-02)")

	# 5. Sovereign Daemon (Telegram/Ide Bridge) - 1m
	DAEMON_SCRIPT = os.path.join(PROJECT_ROOT, "scripts", "run_sovereign_daemon.py")
	_write_systemd_unit("redpill-worker.service", f"{uv_path} run python {DAEMON_SCRIPT}", "Sovereign Daemon Pulse", type="oneshot", nice=10)
	_write_systemd_timer("redpill-worker.timer", "1m", "Timer for Sovereign Daemon Pulse")

	# 4. (retirado Fase 4) Chronicle Daily individual — ahora es la primera etapa
	# del Nightly Cycle (03:00). `chronicle.yaml` se conserva como receta manual.

	if _is_systemd_available():
		subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
		subprocess.run(["systemctl", "--user", "enable", "--now", WAKE_TIMER], check=True)
		subprocess.run(["systemctl", "--user", "enable", "--now", NIGHTLY_TIMER], check=True)
		subprocess.run(["systemctl", "--user", "enable", "--now", "redpill-telemetry.timer"], check=True)
		subprocess.run(["systemctl", "--user", "enable", "--now", "redpill-queue.timer"], check=True)
		subprocess.run(["systemctl", "--user", "enable", "--now", COMPACT_SWEEP_TIMER], check=True)
		subprocess.run(["systemctl", "--user", "enable", "--now", "redpill-worker.timer"], check=True)
		print("[OK] systemd timers installed. Protocol Zero-Daemon active.")
	else:
		print("[WARN] systemd is not available or user D-Bus is unreachable. Timers written to disk but not activated.")


def _write_systemd_unit(
	name,
	command,
	desc,
	type="oneshot",
	nice: int | None = None,
	memory_max: str | None = None,
	timeout_start_sec: int | None = None,
):
	path = os.path.join(SYSTEMD_USER_DIR, name)
	nice_line = f"\nNice={nice}" if nice is not None else ""
	if memory_max:
		nice_line += f"\nMemoryMax={memory_max}"
	if timeout_start_sec is not None:
		nice_line += f"\nTimeoutStartSec={int(timeout_start_sec)}"
	# Minimal, stable PATH — do NOT freeze the installer session's PATH, which can carry
	# ephemeral per-session dirs (e.g. Claude local-agent-mode plugin bins) ahead of the venv.
	# `~/.opencode/bin` goes before /usr/bin: the OpenCode 2.6.3 .deb puts the desktop GUI
	# at /usr/bin/opencode, and the bridge/shell tools need the CLI (`run --format json`).
	path_parts = []
	for part in (
		f"{PROJECT_ROOT}/.venv/bin",
		str(get_opencode_bin_dir()),
		os.path.dirname(get_uv_bin()),
		"/usr/local/bin",
		"/usr/bin",
		"/bin",
	):
		if part and part not in path_parts:
			path_parts.append(part)
	unit_path = ":".join(path_parts)
	content = textwrap.dedent(f"""\
		[Unit]
		Description={desc}

		[Service]
		Type={type}
		WorkingDirectory={PROJECT_ROOT}
		Environment="PATH={unit_path}"
		ExecStart={command}{nice_line}
	""")
	with open(path, "w") as f:
		f.write(content)


def _write_calendar_timer(name: str, calendar: str, desc: str) -> None:
	"""Write a systemd timer that fires at a fixed calendar time (not interval).
	Uses Persistent=true so it fires on next boot/wake if the system was off.
	"""
	path = os.path.join(SYSTEMD_USER_DIR, name)
	content = textwrap.dedent(f"""\
		[Unit]
		Description={desc}

		[Timer]
		OnCalendar={calendar}
		Persistent=true
		WakeSystem=false
		AccuracySec=5min

		[Install]
		WantedBy=timers.target
	""")
	with open(path, "w") as f:
		f.write(content)


def _write_systemd_timer(name, interval, desc):
	path = os.path.join(SYSTEMD_USER_DIR, name)
	content = textwrap.dedent(f"""\
		[Unit]
		Description={desc}

		[Timer]
		OnActiveSec=5s
		OnUnitInactiveSec={interval}
		AccuracySec=1s
		Persistent=true

		[Install]
		WantedBy=timers.target
	""")
	with open(path, "w") as f:
		f.write(content)


def _uninstall_linux() -> None:
	has_systemd = _is_systemd_available()
	for timer in (
		WAKE_TIMER,
		SLEEP_TIMER,
		NIGHTLY_TIMER,
		"redpill-telemetry.timer",
		"redpill-queue.timer",
		"redpill-worker.timer",
		"redpill-chronicle.timer",
		"redpill-pulse.timer",
		GRAPHIFY_TIMER,
		BANK_JANITOR_TIMER,
		COMPACT_SWEEP_TIMER,
	):
		if has_systemd:
			subprocess.run(["systemctl", "--user", "disable", "--now", timer], check=False)
	for name in (
		WAKE_TIMER,
		WAKE_SERVICE,
		SLEEP_TIMER,
		SLEEP_SERVICE,
		NIGHTLY_TIMER,
		NIGHTLY_SERVICE,
		"redpill-telemetry.timer",
		"redpill-telemetry.service",
		"redpill-queue.timer",
		"redpill-queue.service",
		"redpill-worker.timer",
		"redpill-worker.service",
		"redpill-chronicle.timer",
		"redpill-chronicle.service",
		"redpill-pulse.timer",
		"redpill-pulse.service",
		"red-pill-minion.service",
		GRAPHIFY_TIMER,
		GRAPHIFY_SERVICE,
		BANK_JANITOR_TIMER,
		BANK_JANITOR_SERVICE,
		COMPACT_SWEEP_TIMER,
		COMPACT_SWEEP_SERVICE,
	):
		path = os.path.join(SYSTEMD_USER_DIR, name)
		if os.path.exists(path):
			os.remove(path)
			print(f"[OK] Removed {path}")
	if has_systemd:
		subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
	print("[OK] systemd pulse timers uninstalled.")


# macOS — launchd plist


def _uninstall_macos() -> None:
	for label in ("wake", "sleep", "telemetry", "queue"):
		p = str(get_launchd_dir() / f"com.redpill.{label}.plist")
		if os.path.exists(p):
			subprocess.run(["launchctl", "unload", p], check=False)
			os.remove(p)
			print(f"[OK] Removed {p}")
	# Legacy cleanup
	if os.path.exists(LAUNCHD_PLIST):
		subprocess.run(["launchctl", "unload", LAUNCHD_PLIST], check=False)
		os.remove(LAUNCHD_PLIST)
	print("[OK] launchd pulse agents uninstalled.")


def _install_macos(interval_hours: int, uv_path: str) -> None:
	# 1. Wake Pulse (Interval-based, hourly)
	_write_launchd_plist("com.redpill.wake", f'"{uv_path}" run python "{TRIGGER_SCRIPT}" --cycle wake', interval_hours * 3600)
	# 2. Nightly Cycle (Calendar-based, 03:00 daily) — chronicle → sleep, encola
	_write_launchd_calendar_plist("com.redpill.nightly", _nightly_enqueue_command(), hour=3, minute=0)
	# 3. Telemetry
	_write_launchd_plist("com.redpill.telemetry", f'"{uv_path}" run python "{TELEMETRY_SCRIPT}" --oneshot', 30)
	# 4. Queue (use module entrypoint — scripts/process_queue.py does not exist; mirror the Linux branch)
	_write_launchd_plist("com.redpill.queue", f'"{uv_path}" run python -m red_pill.core.queue_worker --oneshot', 60)
	print("[OK] launchd agents installed. Protocol Zero-Daemon active.")


def _write_launchd_plist(label, command, interval_seconds):
	plist_path = str(get_launchd_dir() / f"{label}.plist")
	args = shlex.split(command)
	args_xml = "".join([f"<string>{a}</string>" for a in args])
	content = textwrap.dedent(f"""\
		<?xml version="1.0" encoding="UTF-8"?>
		<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
		<plist version="1.0">
		<dict>
			<key>Label</key>
			<string>{label}</string>
			<key>ProgramArguments</key>
			<array>
				{args_xml}
			</array>
			<key>WorkingDirectory</key>
			<string>{PROJECT_ROOT}</string>
			<key>StartInterval</key>
			<integer>{interval_seconds}</integer>
			<key>RunAtLoad</key>
			<true/>
		</dict>
		</plist>
	""")
	os.makedirs(os.path.dirname(plist_path), exist_ok=True)
	with open(plist_path, "w") as f:
		f.write(content)
	subprocess.run(["launchctl", "unload", plist_path], check=False, stderr=subprocess.DEVNULL)
	subprocess.run(["launchctl", "load", plist_path], check=True)


def _write_launchd_calendar_plist(label: str, command: str, hour: int, minute: int) -> None:
	"""Write a launchd plist that fires at a fixed daily time (StartCalendarInterval)."""
	plist_path = str(get_launchd_dir() / f"{label}.plist")
	args = shlex.split(command)
	args_xml = "".join([f"<string>{a}</string>" for a in args])
	content = textwrap.dedent(f"""\
		<?xml version="1.0" encoding="UTF-8"?>
		<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
		<plist version="1.0">
		<dict>
			<key>Label</key>
			<string>{label}</string>
			<key>ProgramArguments</key>
			<array>
				{args_xml}
			</array>
			<key>WorkingDirectory</key>
			<string>{PROJECT_ROOT}</string>
			<key>StartCalendarInterval</key>
			<dict>
				<key>Hour</key>
				<integer>{hour}</integer>
				<key>Minute</key>
				<integer>{minute}</integer>
			</dict>
		</dict>
		</plist>
	""")
	os.makedirs(os.path.dirname(plist_path), exist_ok=True)
	with open(plist_path, "w") as f:
		f.write(content)
	subprocess.run(["launchctl", "unload", plist_path], check=False, stderr=subprocess.DEVNULL)
	subprocess.run(["launchctl", "load", plist_path], check=True)


# Windows — Task Scheduler


def _install_windows(interval_hours: int, uv_path: str) -> None:
	# 1. Wake Pulse (interval — MINUTE-based)
	_create_win_task("RedPill-Wake", f'"{uv_path}" run python "{TRIGGER_SCRIPT}" --cycle wake', interval_hours * 60)
	# 2. Nightly Cycle (daily at 03:00) — chronicle → sleep, encola.
	# Windows no tiene bash: este camino no encola el backup cloud (el wrapper
	# nightly_cloud_backup.sh es POSIX). Pendiente de un wrapper .cmd si interesa.
	_create_win_daily_task("RedPill-Nightly", f'"{uv_path}" run red-pill job submit --recipe "{NIGHTLY_RECIPE}" --singleton', "03:00")
	# 3. Telemetry
	_create_win_task(TASK_NAME_TELEMETRY, f'"{uv_path}" run python "{TELEMETRY_SCRIPT}" --oneshot', 1)
	# 4. Queue (module entrypoint — scripts/process_queue.py does not exist; mirror the Linux branch)
	_create_win_task(TASK_NAME_QUEUE, f'"{uv_path}" run python -m red_pill.core.queue_worker --oneshot', 1)
	print("[OK] Windows Tasks created. Protocol Zero-Daemon active.")


def _create_win_task(name, command, minutes):
	cmd = [
		"schtasks",
		"/create",
		"/tn",
		name,
		"/tr",
		f'cmd.exe /c cd /d "{PROJECT_ROOT}" && {command}',
		"/sc",
		"MINUTE",
		"/mo",
		str(minutes),
		"/f",
		"/rl",
		"HIGHEST",
	]
	subprocess.run(cmd, check=True)


def _create_win_daily_task(name: str, command: str, start_time: str) -> None:
	"""Create a Windows Task Scheduler task that runs daily at a fixed time."""
	cmd = [
		"schtasks",
		"/create",
		"/tn",
		name,
		"/tr",
		f'cmd.exe /c cd /d "{PROJECT_ROOT}" && {command}',
		"/sc",
		"DAILY",
		"/st",
		start_time,
		"/f",
		"/rl",
		"HIGHEST",
	]
	subprocess.run(cmd, check=True)


def _uninstall_windows() -> None:
	for tn in ("RedPill-Wake", "RedPill-Sleep", TASK_NAME_TELEMETRY, TASK_NAME_QUEUE):
		subprocess.run(["schtasks", "/delete", "/tn", tn, "/f"], check=False)
	# Legacy cleanup
	subprocess.run(["schtasks", "/delete", "/tn", TASK_NAME_PULSE, "/f"], check=False)
	print("[OK] Windows tasks uninstalled.")


# Main


def install_graphify_timer(uv_path: str, interval_hours: int = 1) -> None:
	"""Opt-in: install + enable the periodic graphify reconciliation sync timer.

	NOT part of the default pulse install — invoked only via `--with-graphify`, so the
	operator explicitly turns on the recurring knowledge-graph refresh. Linux/systemd only.
	"""
	if platform.system() != "Linux":
		print("[graphify] timer install is Linux/systemd only; skipping.")
		return
	os.makedirs(SYSTEMD_USER_DIR, exist_ok=True)
	script = os.path.join(PROJECT_ROOT, "scripts", "graphify_sync.py")
	_write_systemd_unit(GRAPHIFY_SERVICE, f"{uv_path} run python {script}", "Red Pill Graphify Reconciliation Sync", type="oneshot", nice=15)
	_write_systemd_timer(GRAPHIFY_TIMER, f"{interval_hours}h", "Timer for Red Pill Graphify Reconciliation Sync")
	if _is_systemd_available():
		subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
		subprocess.run(["systemctl", "--user", "enable", "--now", GRAPHIFY_TIMER], check=True)
		print("[OK] graphify timer installed & enabled.")
	else:
		print("[WARN] systemd unavailable; graphify units written to disk but not activated.")


def install_bank_janitor_timer(uv_path: str) -> None:
	"""Opt-in: install + enable the nightly memory-bank hygiene timer (03:30).

	NOT part of the default pulse install — invoked only via `--with-bank-janitor`.
	Pure-logic hygiene (bank_janitor.py): archives stale unreferenced files, writes
	bank_health.json and emits a pain signal on threshold — semantic compaction stays
	on-demand (operator decision 2026-09-03). Linux/systemd only.
	"""
	if platform.system() != "Linux":
		print("[bank-janitor] timer install is Linux/systemd only; skipping.")
		return
	os.makedirs(SYSTEMD_USER_DIR, exist_ok=True)
	script = os.path.join(PROJECT_ROOT, "scripts", "bank_janitor.py")
	_write_systemd_unit(
		BANK_JANITOR_SERVICE, f"{uv_path} run python {script} --apply", "Red Pill Memory Bank Janitor (hygiene, no LLM)", type="oneshot", nice=15
	)
	_write_calendar_timer(BANK_JANITOR_TIMER, "*-*-* 03:30:00", "Nightly Memory Bank Hygiene (bank_health.json + pain on threshold)")
	if _is_systemd_available():
		subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
		subprocess.run(["systemctl", "--user", "enable", "--now", BANK_JANITOR_TIMER], check=True)
		print("[OK] bank-janitor timer installed & enabled.")
	else:
		print("[WARN] systemd unavailable; bank-janitor units written to disk but not activated.")


def main() -> None:
	parser = argparse.ArgumentParser(description="Cross-platform pulse scheduler for Red Pill.")
	parser.add_argument(
		"--interval-hours", type=int, default=DEFAULT_INTERVAL_HOURS, help=f"How often to run the pulse in hours (default: {DEFAULT_INTERVAL_HOURS})"
	)
	parser.add_argument("--uninstall", action="store_true", help="Remove the scheduled job for the current platform")
	parser.add_argument(
		"--with-graphify", action="store_true", help="Also install+enable the periodic graphify reconciliation timer (opt-in, Linux only)"
	)
	parser.add_argument(
		"--with-bank-janitor", action="store_true", help="Also install+enable the nightly memory-bank hygiene timer (opt-in, Linux only)"
	)
	args = parser.parse_args()

	system = platform.system()
	print(f"[INFO] Platform detected: {system}")

	if args.uninstall:
		if system == "Linux":
			_uninstall_linux()
		elif system == "Darwin":
			_uninstall_macos()
		elif system == "Windows":
			_uninstall_windows()
		else:
			print(f"[ERROR] Unsupported platform: {system}")
			sys.exit(1)
		return

	uv_path = _find_uv()
	print(f"[INFO] uv found at: {uv_path}")
	print(f"[INFO] trigger_pulse: {TRIGGER_SCRIPT}")
	print(f"[INFO] Interval: {args.interval_hours}h")

	if system == "Linux":
		_install_linux(args.interval_hours, uv_path)
	elif system == "Darwin":
		_install_macos(args.interval_hours, uv_path)
	elif system == "Windows":
		_install_windows(args.interval_hours, uv_path)
	else:
		print(f"[ERROR] Unsupported platform: {system}. Implement support or run trigger_pulse.py manually.")
		sys.exit(1)

	if args.with_graphify and system == "Linux":
		install_graphify_timer(uv_path, args.interval_hours)
	if args.with_bank_janitor and system == "Linux":
		install_bank_janitor_timer(uv_path)


if __name__ == "__main__":
	main()
