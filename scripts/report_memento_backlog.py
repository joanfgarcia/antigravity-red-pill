#!/usr/bin/env python3
"""Contador del backlog de Memento: qué quedó sin destilar tras el pase nocturno.

El tope `MEMENTO_AGENTIC_NIGHT_LIMIT` evita que una noche de pico monopolice el
LLM, pero deja sesiones fuera. Sin un contador visible, ese resto es invisible:
parece que "todo está al día" cuando hay N esperando.

Este paso cierra el chronicle (después de distill/annotate) y:

- cuenta las sesiones que siguen pendientes (`pending_agentic`, la misma
	selección que usa el pase; el contador es acumulativo porque lo que no se
	procesa sigue en la cola), **partidas por motivo**: destilado
	(`missing|stale|redistill`, lo que el tope raciona) y notas (`annotate`, que no
	compite por el tope y se auto-cura en la pasada siguiente);
- emite/actualiza la señal `memento_backlog` con el número de las que faltan por
	**destilar** y la edad de la más antigua de esas (clase `sed`: escala con el
	tiempo y su acantilado son los 30 días del tope duro del buffer — cuando
	cruza, la señal pasa a SYSTEM-FAILURE). Las notas pendientes no encienden la
	señal: no tienen acantilado de buffer;
- la evapora cuando no queda nada por destilar.

Motivo (2026-11-18): una sesión ya destilada cuyas notas faltan entraba en el
mismo contador, así que el WARNING decía "3 sin destilar" sobre material al día.

Uso:
	scripts/report_memento_backlog.py            # emite/actualiza la señal
	scripts/report_memento_backlog.py --dry-run  # solo cuenta (sin tocar Qdrant)
	scripts/report_memento_backlog.py --json     # salida estructurada
"""

import argparse
import hashlib
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

SIGNAL = "memento_backlog"
SIGNAL_DEGRADED = "memento_degraded"


def _epoch(iso: Any) -> Optional[float]:
	"""Epoch UTC de un `created_at` ISO del registry.

	El registry guarda `...Z`. Parsearlo con `strptime` + `mktime` lo leía como
	hora LOCAL, así que la edad salía inflada por el desfase del huso (medido:
	+3.600–7.201 s en las 1.486 entradas vivas con `created_at`), justo contra el
	acantilado de 30 d de la clase `sed`. Misma lectura que
	`ascension._session_created_at`.
	"""
	try:
		return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
	except Exception:
		return None


def compute(registry: Any, root: Path) -> Dict[str, Any]:
	"""Cuenta los pendientes por motivo y la edad del destilado más antiguo.

	`annotate` no entra en la edad ni en el conteo de "sin destilar": esa sesión
	ya tiene polaroids de este hash y lo que le falta son las notas.
	"""
	from red_pill.memento.agentic import pending_agentic

	pending = list(pending_agentic(registry, root=root, force=False, redistill_since=None))
	by_reason: Dict[str, int] = {}
	más_vieja: Optional[float] = None
	for source, session_id, reason in pending:
		by_reason[reason] = by_reason.get(reason, 0) + 1
		if reason == "annotate":
			continue
		entry = (registry.state.get("registry", {}).get(source, {}) or {}).get(session_id) or {}
		ts = _epoch(entry.get("created_at"))
		if ts is None:
			continue
		más_vieja = ts if más_vieja is None else min(más_vieja, ts)
	age_days = round((time.time() - más_vieja) / 86400, 1) if más_vieja else None
	notas = by_reason.get("annotate", 0)
	return {
		"pending": len(pending),
		"distill_pending": len(pending) - notas,
		"annotate_pending": notas,
		"by_reason": by_reason,
		"oldest_days": age_days,
	}


def _degraded(registry: Any, root: Path) -> list:
	"""Sesiones con unidades fallidas (degradado), con unidad y error.

	La verdad puede estar en `_meta.failed_splits` (pase whole) o en los nodos
	de parte (`degraded`/`failed_units`) cuando el pase fue por hojas y no se
	cerró. El error vive en el parcial (`failed_splits`), que sobrevive al fallo.
	"""
	out = []
	for source, sessions in (registry.state.get("registry") or {}).items():
		for sid, entry in sessions.items():
			dir_rel = entry.get("dir")
			if not dir_rel:
				continue
			base = root / dir_rel
			meta = {}
			try:
				meta = json.loads((base / "annotate" / "_meta.json").read_text(encoding="utf-8"))
			except (OSError, json.JSONDecodeError):
				meta = {}
			partial = {}
			try:
				partial = json.loads((base / "annotate" / "_partial.json").read_text(encoding="utf-8"))
			except (OSError, json.JSONDecodeError):
				partial = {}
			detalles = {**((partial.get("failed_splits") or {}))}
			detalles.update(meta.get("failed_splits") or {})
			unidades = set(detalles)
			# En modo parte la herida vive en el nodo de la parte (`failed_units`),
			# no en `failed_splits`: su `tries` y su error hay que leerlos de ahí o
			# toda parte clavada se reporta como primer intento para siempre
			# (1-dic: `ses_e87060c6` dolía 3,0 cada noche con el bucle en marcha).
			part_tries: dict = {}
			part_error: dict = {}
			for f in (base / "annotate" / "_parts").glob("*.json"):
				try:
					d = json.loads(f.read_text(encoding="utf-8"))
				except (OSError, json.JSONDecodeError):
					continue
				if not (d.get("degraded") or d.get("failed_units")):
					continue
				heridas = d.get("failed_units") or []
				unidades.update(heridas)
				err_parte = str(d.get("error") or "")
				tries_parte = d.get("tries") or {}
				for u in heridas:
					part_tries[u] = max(part_tries.get(u, 0), int(tries_parte.get(u) or 0))
					if err_parte and not part_error.get(u):
						part_error[u] = err_parte
			for unit in sorted(unidades):
				info = detalles.get(unit) or {}
				error = str(info.get("error") or part_error.get(unit) or "sin detalle")[:200]
				out.append(
					{
						"session": f"{source}:{sid}",
						"unit": unit,
						"tries": int(info.get("tries") or part_tries.get(unit) or 1),
						"error": error,
						# Huella ESTABLE del fallo: unidad + error normalizado. Un
						# error distinto es un fallo nuevo (D-03, 1-dic).
						"error_fp": hashlib.sha256(f"{unit}|{error}".encode("utf-8")).hexdigest()[:12],
					}
				)
	return out


def report_degraded(items: list, *, memory: Any = None, dry_run: bool = False) -> Dict[str, Any]:
	"""Dolor desde la PRIMERA noche, con intensidad creciente por repetición.

	`tries` es el contador de intentos del parcial (sube en cada pase fallido):
	1 → 3.0 · 2 → 4.5 · 3+ → 6.0+. No espera a la tercera noche: un fallo que
	no cambia no se arregla reintentando.
	"""
	out = {"degraded": len(items), "signal": "none", "intensity": 0.0}
	if not items:
		if memory is not None and not dry_run:
			memory.evaporate_signals(SIGNAL_DEGRADED)
			out["signal"] = "evaporated"
		return out
	max_tries = max(i["tries"] for i in items)
	intensity = min(9.0, 1.5 + 1.5 * max_tries)
	worst = max(items, key=lambda i: i["tries"])
	stuck = int(worst["tries"]) >= 2
	# Huella del CONJUNTO de heridas: si cambia (unidad o error distintos), el
	# reloj vuelve a cero y el acuse se re-arma.
	def _fp(item: dict) -> str:
		return item.get("error_fp") or hashlib.sha256(f"{item['unit']}|{item.get('error', '')}".encode("utf-8")).hexdigest()[:12]

	fp = hashlib.sha256(
		"|".join(sorted(f"{i['session']}::{i['unit']}::{_fp(i)}" for i in items)).encode("utf-8")
	).hexdigest()[:16]
	out["intensity"] = intensity
	out["signal"] = "injected"
	out["stuck"] = stuck
	if memory is not None and not dry_run:
		muestra = items[:5]
		detalle = "; ".join(f"{i['session'][-14:]}·{i['unit']} (x{i['tries']}): {i['error'][:80]}" for i in muestra)
		cola = (
			" · STUCK: reintento sin cambio — subir techo de `max_tokens` o sub-dividir la unidad"
			if stuck
			else ""
		)
		memory.inject_signal(
			name=SIGNAL_DEGRADED,
			intensity=intensity,
			signal_type="pain",
			source="Nightly",
			message=f"{len(items)} unidad(es) degradada(s) en Memento — {detalle}{cola}",
			originator=f"memento_degraded ({len(items)} heridas)",
			diagnosis=fp,
			reset_age_on_new_diagnosis=True,
			meta={
				"unit": worst["unit"],
				"tries": int(worst["tries"]),
				"nights": int(worst["tries"]),
				"error_fp": _fp(worst),
				"stuck": stuck,
				"degraded_units": len(items),
			},
		)
	return out


def report(counts: Dict[str, Any], *, cap: int, msg_cap: int = 0, memory: Any = None, dry_run: bool = False) -> Dict[str, Any]:
	"""Emite/actualiza o evapora la señal según lo que falte por DESTILAR."""
	total = int(counts.get("pending") or 0)
	notas = int(counts.get("annotate_pending") or 0)
	n = int(counts.get("distill_pending", total - notas))
	oldest = counts.get("oldest_days")
	out = {
		"pending": total,
		"distill_pending": n,
		"annotate_pending": notas,
		"oldest_days": oldest,
		"cap": cap,
		"msg_cap": msg_cap,
		"signal": "none",
	}
	if n <= 0:
		if memory is not None and not dry_run:
			memory.evaporate_signals(SIGNAL)
			out["signal"] = "evaporated"
		return out
	if memory is not None and not dry_run:
		edad = f" · la más antigua hace {oldest} d" if oldest else ""
		cola = f" Aparte, {notas} sesión(es) solo esperan notas (no compiten por el tope)." if notas else ""
		tope = "sin tope nocturno" if cap <= 0 else f"tope {cap} sesiones / {msg_cap} mensajes por noche"
		memory.inject_signal(
			name=SIGNAL,
			intensity=4.0,
			signal_type="pain",
			source="Nightly",
			message=(
				f"{n} sesión(es) sin destilar tras el pase ({tope}{edad}). "
				f"Quedan para la siguiente; el contador es acumulativo.{cola}"
			),
			originator=f"memento_backlog ({n} pendientes)",
		)
		out["signal"] = "injected"
	return out


def main() -> int:
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("--dry-run", action="store_true", help="solo cuenta; no toca Qdrant")
	parser.add_argument("--json", action="store_true", help="salida JSON")
	args = parser.parse_args()

	import red_pill.config as cfg
	from red_pill.memento import get_memento_root
	from red_pill.memento.registry import MementoRegistry

	registry = MementoRegistry()
	root = get_memento_root()
	counts = compute(registry, root)
	counts["degraded_items"] = _degraded(registry, root)
	cap = int(getattr(cfg, "MEMENTO_AGENTIC_NIGHT_LIMIT", 0))
	msg_cap = int(getattr(cfg, "MEMENTO_AGENTIC_NIGHT_MSG_LIMIT", 0))
	memory = None
	if not args.dry_run:
		try:
			from red_pill.memory import MemoryManager

			memory = MemoryManager()
		except Exception as exc:  # sin Qdrant, el contador aún se imprime
			print(f"[backlog] Qdrant no disponible ({exc}); solo cuento", file=sys.stderr)
	resultado = report(counts, cap=cap, msg_cap=msg_cap, memory=memory, dry_run=args.dry_run)
	resultado["degraded"] = report_degraded(counts["degraded_items"], memory=memory, dry_run=args.dry_run)

	if args.json:
		print(json.dumps(resultado, ensure_ascii=False))
	else:
		edad = f" · la más antigua hace {resultado['oldest_days']} d" if resultado["oldest_days"] else ""
		notas = f" · {resultado['annotate_pending']} solo esperan notas" if resultado["annotate_pending"] else ""
		print(f"[backlog] {resultado['distill_pending']} sesión(es) sin destilar (tope {cap} sesiones / {msg_cap} mensajes por noche){edad}{notas}")
		deg = resultado["degraded"]
		if deg["degraded"]:
			print(f"[backlog] ⚠ {deg['degraded']} unidad(es) degradada(s) · dolor {deg['intensity']:.1f}")
	return 0


if __name__ == "__main__":
	sys.exit(main())
