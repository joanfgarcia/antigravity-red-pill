"""Política única de HF: una llave, aplicada antes de importar huggingface_hub."""

import os
import subprocess
import sys

from red_pill.core import hf_policy


def test_pretrained_kwargs_follow_policy(monkeypatch):
	monkeypatch.setattr(hf_policy, "offline", lambda: True)
	assert hf_policy.pretrained_kwargs() == {"local_files_only": True}

	monkeypatch.setattr(hf_policy, "offline", lambda: False)
	assert hf_policy.pretrained_kwargs() == {}


def test_apply_env_sets_both_flags(monkeypatch):
	monkeypatch.setattr(hf_policy, "offline", lambda: True)
	hf_policy.apply_env()
	assert os.environ["HF_HUB_OFFLINE"] == "1"
	assert os.environ["TRANSFORMERS_OFFLINE"] == "1"

	hf_policy.apply_env(False)
	assert os.environ["HF_HUB_OFFLINE"] == "0"
	assert os.environ["TRANSFORMERS_OFFLINE"] == "0"


def test_download_env_is_the_explicit_exception():
	env = hf_policy.download_env({"HF_OFFLINE": "1", "HF_HUB_OFFLINE": "1", "PATH": "/bin"})
	assert env["HF_OFFLINE"] == "0"
	assert env["HF_HUB_OFFLINE"] == "0"
	assert env["TRANSFORMERS_OFFLINE"] == "0"
	assert env["PATH"] == "/bin"


def _run_child(extra_env):
	env = {k: v for k, v in os.environ.items() if not k.startswith("HF_") and not k.startswith("TRANSFORMERS_")}
	env.update(extra_env)
	env["PYTHONPATH"] = os.pathsep.join(
		[p for p in (os.environ.get("PYTHONPATH") or "").split(os.pathsep) if p]
		+ [os.path.join(os.getcwd(), "src")]
	)
	code = "import red_pill.config; from red_pill.core import hf_policy; print(hf_policy.effective_offline())"
	return subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=120)


def test_switch_reaches_huggingface_hub_constant():
	"""La constante que congela HF refleja el interruptor en un proceso limpio."""
	off = _run_child({"HF_OFFLINE": "0"})
	assert off.returncode == 0, off.stderr
	assert off.stdout.strip() == "False"

	on = _run_child({"HF_OFFLINE": "1"})
	assert on.returncode == 0, on.stderr
	assert on.stdout.strip() == "True"
