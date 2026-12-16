"""El registro de deprecaciones tiene fecha de retirada y el suite la respeta.

Una deprecación sin fecha se olvida. `docs/CORE/DEPRECATIONS.md` declara
`Remove in`; aquí se falla si esa versión ya llegó (el bump del release es el
disparador: primero falla el test, luego se borra el símbolo y se mueve la fila
a `Removed`).
"""

import re
from pathlib import Path

from red_pill import __version__

REGISTER = Path(__file__).resolve().parents[1] / "docs" / "CORE" / "DEPRECATIONS.md"
COLUMNS = 6


def _version_tuple(value: str):
	parts = re.findall(r"\d+", value)
	if not parts:
		raise ValueError(f"versión inválida: {value!r}")
	return tuple(int(p) for p in parts) + (0,) * (3 - len(parts))


def _active_rows(text: str):
	"""Filas de la tabla `## Active` (sin cabecera, separador ni placeholder)."""
	try:
		section = text.split("## Active", 1)[1].split("## ", 1)[0]
	except IndexError:
		return []
	rows = []
	for line in section.splitlines():
		line = line.strip()
		if not line.startswith("|"):
			continue
		cells = [cell.strip() for cell in line.strip("|").split("|")]
		if len(cells) != COLUMNS:
			continue
		if set(cells[0]) <= set(":- ") or cells[0] == "Symbol":
			continue
		if cells[0].startswith("_("):
			continue
		rows.append(cells)
	return rows


def _expired(text: str, current: str):
	current_tuple = _version_tuple(current)
	return [
		cells
		for cells in _active_rows(text)
		if cells[3] and _version_tuple(cells[3]) <= current_tuple
	]


def test_register_exists_and_active_entries_are_complete():
	assert REGISTER.is_file(), "falta docs/CORE/DEPRECATIONS.md"
	text = REGISTER.read_text(encoding="utf-8")
	for cells in _active_rows(text):
		symbol, kind, deprecated_in, remove_in, replacement, marker = cells
		assert symbol and kind and replacement, f"fila incompleta: {cells}"
		assert deprecated_in, f"{symbol}: falta Deprecated in"
		assert remove_in, f"{symbol}: falta Remove in (no hay deprecaciones abiertas)"
		_version_tuple(remove_in)  # valida formato


def test_no_active_deprecation_reached_its_removal_release():
	text = REGISTER.read_text(encoding="utf-8")
	expired = _expired(text, __version__)
	assert not expired, (
		f"Deprecaciones que ya tocan retirarse en {__version__}: "
		+ ", ".join(cells[0] for cells in expired)
		+ ". Bórralas y mueve la fila a `## Removed` en docs/CORE/DEPRECATIONS.md."
	)


def test_expiry_detector_catches_a_due_row():
	text = (
		"## Active\n\n"
		"| Symbol | Kind | Deprecated in | Remove in | Replacement | Marker |\n"
		"| :--- | :--- | :--- | :--- | :--- | :--- |\n"
		"| OLD_KEY | config key | 8.6 | 8.7 | NEW_KEY | # DEPRECATED(8.6) |\n"
		"\n## Removed\n"
	)
	assert [cells[0] for cells in _expired(text, "8.7.0")] == ["OLD_KEY"]
	assert _expired(text, "8.6.9") == []
