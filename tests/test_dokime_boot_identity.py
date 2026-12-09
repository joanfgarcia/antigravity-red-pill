"""La identidad de una caja vive en su Qdrant: un arranque no la pisa.

Dos cajas conviven (Dokimé y Titanium). `dokime.py up` llama a
`dokime_boot.py --no-card` en cada arranque; si eso reescribiera
`ID_IDENTITY`, la identidad sembrada de cada alma se perdería. El guardián
tiene que respetar el engrama existente y sólo reemplazarlo con
`--override-identity`.
"""

from __future__ import annotations

import importlib.util
import os
import sys

REPO_ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
BOOT_PATH = os.path.join(REPO_ROOT, "scripts", "dokime_boot.py")
IDENTITY = "00000000-0000-0000-0000-000000000003"


def _load_boot() -> object:
	spec = importlib.util.spec_from_file_location("dokime_boot_under_test", BOOT_PATH)
	mod = importlib.util.module_from_spec(spec)
	sys.modules["dokime_boot_under_test"] = mod
	spec.loader.exec_module(mod)
	return mod


class _Client:
	def __init__(self, exists: bool):
		self.exists = exists
		self.deleted: list[dict] = []

	def retrieve(self, **kwargs):
		return [{"id": IDENTITY}] if self.exists else []

	def delete(self, **kwargs):
		self.deleted.append(kwargs)


class _Manager:
	def __init__(self, exists: bool):
		self.client = _Client(exists)
		self.added: list[tuple] = []

	def add_memory(self, *args, **kwargs):
		self.added.append((args, kwargs))


def _wire(monkeypatch, boot, manager):
	monkeypatch.setenv("QDRANT_HOST", "qdrant")
	monkeypatch.setattr(boot, "_bootstrap", lambda: (manager, IDENTITY, ["pact-760"], ["bond", "aleph"]))
	monkeypatch.setattr(boot, "_collection_exists", lambda _manager: True)


def test_an_existing_identity_is_not_overwritten(monkeypatch, capsys):
	boot = _load_boot()
	manager = _Manager(exists=True)
	_wire(monkeypatch, boot, manager)
	monkeypatch.setattr(sys, "argv", ["dokime_boot.py", "--no-card"])

	assert boot.main() == 0
	assert manager.added == []
	assert manager.client.deleted == []
	assert "se respeta la de Qdrant" in capsys.readouterr().out


def test_override_identity_replaces_it_and_clears_pacts(tmp_path, monkeypatch):
	boot = _load_boot()
	manager = _Manager(exists=True)
	_wire(monkeypatch, boot, manager)
	card = tmp_path / "identity.md"
	card.write_text("Eres Titanium.", encoding="utf-8")
	monkeypatch.setattr(boot, "BOOT_CARD", str(card))
	monkeypatch.setattr(sys, "argv", ["dokime_boot.py", "--no-card", "--override-identity"])

	assert boot.main() == 0
	assert len(manager.added) == 1
	assert manager.added[0][1]["point_id"] == IDENTITY
	assert len(manager.client.deleted) == 2
	assert manager.client.deleted[0]["collection_name"] == "directive_memories"
	assert manager.client.deleted[1]["collection_name"] == "social_memories"


def test_a_read_error_fails_closed(monkeypatch, capsys):
	boot = _load_boot()
	manager = _Manager(exists=False)

	def broken(**_kwargs):
		raise RuntimeError("qdrant no responde")

	manager.client.retrieve = broken
	_wire(monkeypatch, boot, manager)
	monkeypatch.setattr(sys, "argv", ["dokime_boot.py", "--no-card"])

	assert boot.main() == 3
	assert manager.added == []
	assert manager.client.deleted == []
	assert "fail-closed" in capsys.readouterr().err
