"""MEM-014 en el chronicle: `ingest: skip` no llega a renderizar (deja fantasma)."""

import importlib.util
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def migrate():
	spec = importlib.util.spec_from_file_location("memento_migrate_policy", Path("scripts/memento_migrate.py"))
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


class _Plugin:
	name = "opencode"
	session_prefix = "opencode:"

	def discover(self):
		return [("keep", 3), ("skipme", 9)]

	def qualify(self, cid):
		return f"opencode:{cid}"

	def policy_id(self, cid):
		return cid


class _Registry:
	def sessions_of(self, _source):
		return {}


def test_skip_no_entra_en_pending(migrate, monkeypatch):
	from red_pill.chronicle_sources import policy

	vistos = {}

	def fake_decide(provider, sid, fingerprint="", **kw):
		vistos[sid] = kw
		if sid == "skipme":
			return policy.Policy("dry-run", "skip")
		return policy.Policy()

	monkeypatch.setattr(policy, "decide", fake_decide)
	pending = migrate._find_pending(_Registry(), [_Plugin()], force_all=False)
	assert [p[1] for p in pending] == ["keep"]
	assert vistos["skipme"]["ghost"] is True


def test_artifacts_si_entra(migrate, monkeypatch):
	from red_pill.chronicle_sources import policy

	monkeypatch.setattr(
		policy,
		"decide",
		lambda provider, sid, fingerprint="", **kw: policy.Policy("bench", "artifacts"),
	)
	pending = migrate._find_pending(_Registry(), [_Plugin()], force_all=False)
	assert [p[1] for p in pending] == ["keep", "skipme"]


class _PluginOne(_Plugin):
	def discover(self):
		return [("keep", 3)]


class _RegistryEntry:
	def __init__(self, entry):
		self._entry = entry

	def sessions_of(self, _source):
		return {"opencode:keep": self._entry}


def test_cambio_de_politica_fuerza_re_render(migrate, monkeypatch):
	"""Marcar una sesión ya renderizada como `artifacts` la re-renderiza con el marco nuevo."""
	from red_pill.chronicle_sources import policy

	monkeypatch.setattr(
		policy,
		"decide",
		lambda provider, sid, fingerprint="", **kw: policy.Policy("bench", "artifacts"),
	)
	entry = {"created_at": "2026-12-01T00:00:00Z", "step_count": 3, "ingest": "full"}
	pending = migrate._find_pending(_RegistryEntry(entry), [_PluginOne()], force_all=False)
	assert [p[1] for p in pending] == ["keep"]

	entry["ingest"] = "artifacts"
	assert migrate._find_pending(_RegistryEntry(entry), [_PluginOne()], force_all=False) == []
