"""`--since` re-renderiza la ventana que un adaptador dejó a medias (2026-12-14).

Cuando una fuente se arregla a posteriori, el delta normal no vuelve a tocar sus
sesiones: mismo `step_count`, nada pendiente. `--since` las mete en el pase para
poder regenerar solo la ventana afectada en vez de re-renderizar todo el banco.
"""

import importlib.util
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def migrate():
	spec = importlib.util.spec_from_file_location("memento_migrate_since", Path("scripts/memento_migrate.py"))
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


class _Plugin:
	name = "opencode"

	def discover(self):
		return [("s1", 5), ("s2", 3), ("s3", 1)]

	def qualify(self, cid):
		return f"opencode:{cid}"


class _Registry:
	def sessions_of(self, _source):
		return {
			"opencode:s1": {"created_at": "2026-12-01T10:00:00Z", "step_count": 5},
			"opencode:s2": {"created_at": "2026-11-01T10:00:00Z", "step_count": 3},
		}


def test_sin_since_solo_entra_lo_nuevo(migrate):
	pending = migrate._find_pending(_Registry(), [_Plugin()], force_all=False)
	assert [p[2] for p in pending] == ["opencode:s3"]


def test_since_entra_la_ventana_aunque_el_delta_no_cambie(migrate):
	pending = migrate._find_pending(_Registry(), [_Plugin()], force_all=False, since="2026-11-23")
	assert [p[2] for p in pending] == ["opencode:s1", "opencode:s3"]


def test_session_fuerza_una_sesion_concreta(migrate):
	"""`--session` re-renderiza una sesión aunque el delta no la vea (cambio de política)."""
	pending = migrate._find_pending(_Registry(), [_Plugin()], force_all=False, force_ids=["s2"])
	assert [p[2] for p in pending] == ["opencode:s2", "opencode:s3"]
