"""`disk_report.py` / `red-pill disk` — recuento por secciones, hardlinks y CLI."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from red_pill.cli_parser import build_parser
from red_pill.disk_report import DiskScanner, Node, build_forest, build_report, format_report_text, run_cli


def _write(path: Path, size: int = 1024) -> Path:
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_bytes(b"x" * size)
	return path


def _fake_home(root: Path) -> Path:
	home = root / "home"
	data = home / ".local" / "share" / "red-pill"
	_write(data / "models" / "model-a.gguf", 8192)
	_write(data / "db" / "collections" / "work" / "segment.bin", 4096)
	_write(data / "memento" / "2026-12" / "hoja.md", 2048)
	_write(data / "state" / "pulse.json", 512)
	_write(data / "backups" / "old.tar.zst", 1024)
	_write(home / "Documents" / "IA" / "Aleth_Core" / "planner" / "plan.md", 1024)
	_write(home / "Documents" / "IA" / "sharing" / "README.md", 1024)
	_write(home / "Documents" / "IA" / "PolyStrata-data" / "models" / "swift" / "s.gguf", 4096)
	_write(home / ".fermion" / "models" / "neutrino.weights", 4096)
	_write(home / "opt" / "llama.cpp-master" / "bin" / "llama", 1024)
	_write(home / "opt" / "image-forge" / "models" / "img.bin", 2048)
	_write(home / "Documents" / "IA" / "backups" / "qdrant" / "snap.bin", 2048)
	_write(home / ".cache" / "uv" / "blob", 1024)
	_write(home / ".cache" / "huggingface" / "blob", 1024)
	_write(home / ".config" / "red-pill" / "local_router.json", 256)
	# Caja Dokimé: boxes/*.json + volúmenes + desk + kernel
	_write(home / ".local" / "share" / "dokime" / "boxes" / "dokime.json", 64)
	vols = home / ".local" / "share" / "containers" / "storage" / "volumes"
	_write(vols / "dokime-state" / "_data" / "home" / ".pi" / "agent" / "sessions" / "s.jsonl", 2048)
	_write(vols / "dokime-state" / "_data" / "xdg" / "data" / "red-pill" / "memento" / "nota.md", 1024)
	_write(vols / "dokime-qdrant" / "_data" / "collections" / "c" / "data.bin", 4096)
	_write(home / ".local" / "share" / "dokime" / "desk" / "dokime" / "inbox" / "carta.md", 512)
	_write(home / ".local" / "share" / "dokime" / "kernel" / "dokime" / "src" / "a.py", 512)
	_write(vols / "orphan-vol" / "_data" / "x.bin", 1024)
	return home


def test_build_forest_has_all_sections(tmp_path):
	home = _fake_home(tmp_path)
	ids = {section.id for section in build_forest(home)}
	assert {"models", "memory", "desk", "benches", "backups", "opt", "workspaces", "caches", "config"} <= ids


def test_report_measures_sections_and_json(tmp_path):
	home = _fake_home(tmp_path)
	report = build_report(home=home, depth=2, top=12, podman_fallback=False)
	assert report["total_bytes"] > 0
	assert report["sum_sections_bytes"] >= report["total_bytes"]
	by_id = {s["id"]: s for s in report["sections"]}
	assert by_id["models"]["bytes"] > 0
	assert by_id["benches"]["bytes"] > 0
	models_children = {c["id"]: c for c in by_id["models"]["children"]}
	assert models_children["models.kernel-llm"]["bytes"] > 0
	assert models_children["models.fermion"]["bytes"] > 0
	benches_children = {c["id"] for c in by_id["benches"]["children"]}
	assert {"benches.dokime.qdrant", "benches.dokime.state", "benches.dokime.desk", "benches.dokime.kernel"} <= benches_children
	# JSON serializable
	roundtrip = json.loads(json.dumps(report))
	assert roundtrip["sections"][0]["id"]


def test_hardlinks_dedupe_inside_node(tmp_path):
	scanner = DiskScanner(podman_fallback=False)
	one = tmp_path / "one"
	_write(one / "a.bin", 64 * 1024)
	n1 = Node(id="one", label="one", paths=[one])
	scanner.measure(n1)

	two = tmp_path / "two"
	_write(two / "a.bin", 64 * 1024)
	(two / "b.bin").hardlink_to(two / "a.bin")
	n2 = Node(id="two", label="two", paths=[two])
	scanner.measure(n2)
	assert n1.bytes == n2.bytes


def test_sparse_file_uses_allocated_blocks(tmp_path):
	sparse = tmp_path / "sparse.bin"
	with open(sparse, "wb") as f:
		f.truncate(32 * 1024 * 1024)
	node = Node(id="sparse", label="sparse", paths=[sparse])
	DiskScanner(podman_fallback=False).measure(node)
	assert node.bytes < 1024 * 1024


def test_hardlinks_overlap_between_sections(tmp_path):
	home = _fake_home(tmp_path)
	shared = home / ".local" / "share" / "red-pill" / "models" / "shared.bin"
	_write(shared, 32 * 1024)
	backup = home / "Documents" / "IA" / "backups" / "qdrant" / "shared.bin"
	backup.parent.mkdir(parents=True, exist_ok=True)
	backup.hardlink_to(shared)
	report = build_report(home=home, depth=1, podman_fallback=False)
	assert report["hardlink_overlap_bytes"] >= 32 * 1024
	assert report["sum_sections_bytes"] - report["total_bytes"] == report["hardlink_overlap_bytes"]


def test_section_filter_and_unknown(tmp_path):
	home = _fake_home(tmp_path)
	report = build_report(home=home, only=["models"], depth=1, podman_fallback=False)
	assert [s["id"] for s in report["sections"]] == ["models"]
	assert report["filtered_sections"] == ["models"]
	with pytest.raises(ValueError, match="sección desconocida"):
		build_report(home=home, only=["nope"], podman_fallback=False)


def test_depth_three_expands_boxes(tmp_path):
	home = _fake_home(tmp_path)
	report = build_report(home=home, only=["benches"], depth=3, podman_fallback=False)
	bench = report["sections"][0]
	state = next(c for c in bench["children"] if c["id"] == "benches.dokime.state")
	state_children = {c["label"] for c in state.get("children", [])}
	assert {"home", "xdg"} <= state_children


def test_format_text_contains_sections_and_total(tmp_path):
	home = _fake_home(tmp_path)
	report = build_report(home=home, depth=2, podman_fallback=False)
	text = format_report_text(report)
	assert "[disk]" in text
	assert "Modelos [models]" in text
	assert "Total real" in text


def test_cli_parser_disk_defaults():
	parser, _ = build_parser()
	args = parser.parse_args(["disk"])
	assert args.command == "disk"
	assert args.depth == 2
	assert args.json is False
	args = parser.parse_args(["disk", "--section", "models,memory", "--json", "--depth", "3", "--top", "5"])
	assert args.section == ["models,memory"]
	assert args.json is True
	assert args.depth == 3
	assert args.top == 5


def test_run_cli_json_and_unknown_section(tmp_path, monkeypatch, capsys):
	home = _fake_home(tmp_path)
	monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
	code = run_cli(argparse.Namespace(section=None, depth=2, top=12, json=True, no_podman=True))
	assert code == 0
	payload = json.loads(capsys.readouterr().out)
	assert payload["home"] == str(home)
	assert payload["sections"]
	code = run_cli(argparse.Namespace(section=["nope"], depth=1, top=12, json=False, no_podman=True))
	assert code == 2
	assert "sección desconocida" in capsys.readouterr().err
