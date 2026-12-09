"""Puerta previa al merge: el resumen de la suite nombra a los tests rojos.

Contexto (a5c7e39a, 8-dic): el log del job guardaba `1 failed, 5433 passed…`
sin el nombre, así que averiguar qué rompía costaba reproducir la suite entera.
"""

from __future__ import annotations

from scripts.premerge_gate import MAX_FAILED_NAMES, _suite_detail


def test_verde_solo_resumen() -> None:
	out = ".....                                    [100%]\n5434 passed in 200.30s\n"
	assert _suite_detail(out) == "5434 passed in 200.30s"


def test_rojo_nombra_los_tests() -> None:
	out = (
		"...F....                                  [ 12%]\n"
		"=========================== short test summary info ============================\n"
		"FAILED tests/test_flaky.py::test_orden - AssertionError: estado compartido\n"
		"1 failed, 5433 passed, 19 skipped in 200.25s\n"
	)
	got = _suite_detail(out)
	assert got.startswith("1 failed, 5433 passed, 19 skipped in 200.25s · ")
	assert "tests/test_flaky.py::test_orden" in got


def test_rojo_acota_los_nombres() -> None:
	failed = [f"FAILED tests/test_x.py::test_{i} - boom" for i in range(MAX_FAILED_NAMES + 3)]
	out = "\n".join([*failed, f"{len(failed)} failed, 10 passed in 1.0s"])
	got = _suite_detail(out)
	assert got.count("FAILED ") == MAX_FAILED_NAMES
	assert "(+3 más)" in got


def test_rojo_sin_resumen_de_pytest_devuelve_la_ultima_linea() -> None:
	out = "algo\nel intérprete murió\n"
	assert _suite_detail(out) == "el intérprete murió"


def test_salida_vacia() -> None:
	assert _suite_detail("") == ""
