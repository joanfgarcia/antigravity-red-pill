"""Refresco programado de modelos de Hugging Face (modo descarga).

Lo lanza el Janitor (`janitor_plugins/hf_model_refresh.py`) o el Operador a
mano. Es el ÚNICO camino que habla con el Hub: el resto del sistema corre con
`HF_OFFLINE=1` y carga de caché.

Uso:
	.venv/bin/python scripts/hf_model_refresh.py            # aplica el manifiesto
	.venv/bin/python scripts/hf_model_refresh.py --check    # solo compara
	.venv/bin/python scripts/hf_model_refresh.py --json     # resumen para el Janitor
	.venv/bin/python scripts/hf_model_refresh.py --only boltuix/bert-emotion

Salida: líneas humanas por stderr; con `--json`, una línea JSON final en stdout.
Siempre sale con código 0: el estado viaja en el resumen (un Hub caído no es
un crash del Janitor).
"""

from __future__ import annotations

import os

# Debe quedar ANTES de importar red_pill.config / huggingface_hub: la política
# del proceso hijo es "sí puedo descargar". `HF_OFFLINE=0` evita que config
# vuelva a poner el proceso en offline al importarse.
os.environ["HF_OFFLINE"] = "0"
os.environ["HF_HUB_OFFLINE"] = "0"
os.environ["TRANSFORMERS_OFFLINE"] = "0"

import argparse  # noqa: E402
import json  # noqa: E402
import sys  # noqa: E402
from pathlib import Path  # noqa: E402

_APP_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_APP_ROOT / "src"))

from red_pill.core import hf_models  # noqa: E402


def _parse_args(argv=None):
	parser = argparse.ArgumentParser(description="Refresco programado de modelos HF")
	parser.add_argument("--check", action="store_true", help="Compara sin descargar")
	parser.add_argument("--json", action="store_true", help="Resumen JSON en stdout")
	parser.add_argument("--only", action="append", default=None, help="Limita a un repo (repetible)")
	parser.add_argument("--manifest", default=None, help="Manifiesto alternativo (tests)")
	return parser.parse_args(argv)


def main(argv=None) -> int:
	args = _parse_args(argv)
	specs = hf_models.load_manifest(Path(args.manifest) if args.manifest else None)
	if args.only:
		wanted = set(args.only)
		specs = [spec for spec in specs if spec.repo in wanted]

	results = hf_models.refresh(apply=not args.check, specs=specs)
	summary = hf_models.summarize(results)
	hf_models.write_state(results)

	for result in results:
		detail = f"{result.repo}: {result.action}"
		if result.cached or result.upstream:
			detail += f" (caché={_short(result.cached)} hub={_short(result.upstream)})"
		if result.error:
			detail += f" — {result.error}"
		print(f"[HF-REFRESH] {detail}", file=sys.stderr)

	print(f"[HF-REFRESH] resumen: {summary}", file=sys.stderr)
	if args.json:
		print(json.dumps(summary, ensure_ascii=False))
	return 0


def _short(sha):
	return (sha or "—")[:10]


if __name__ == "__main__":
	raise SystemExit(main())
