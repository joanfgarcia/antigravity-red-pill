#!/usr/bin/env python3
"""Segmentación multi-día de Memento (SESSION-001): censo, prototipo y A/B.

Una sesión que dura varios días no es una sesión: es un **libro con secciones**
(un segmento por ciclo de sueño) y capítulos (hilos temáticos). Este script mide
y prepara esa tesis sin tocar el pipeline ni la GPU:

	census     Recorre TODAS las sesiones con `memento/index.md` y mide span, días
	naturales (locales), huecos > N h, chars y coste proyectado. Read-only y
	barato (~5 s): se puede lanzar con un job en marcha.
	prototype  Construye los segmentos de las sesiones indicadas (def: los 3
	gigantes), los compara con la sesión entera (chars/notas/ETA) y con
	`--export` escribe los textos por segmento como fixture.
	ab         Arma los árboles de andamiaje del A/B (sesión entera vs por
	segmentos vs por segmentos con hilo) y, solo con `--run`, anota cada brazo
	con el modelo real (GPU). Sin `--run` valida el andamiaje en CPU y deja los
	comandos listos.

Unidad de medida: los turnos del `index.md` (las mismas cabeceras
`## AAAA-MM-DD HH:MM:SS — Rol` que consume `annotate` vía los splits), no el
`raw.json`. Así los chars y las notas proyectadas son comparables con lo que
anota el pipeline de verdad.

	uv run python scripts/memento_segments.py census
	uv run python scripts/memento_segments.py prototype --export /tmp/opencode/seg-fixture
	uv run python scripts/memento_segments.py ab --fixture /tmp/opencode/seg-fixture --dry-run
	uv run python scripts/memento_segments.py ab --fixture /tmp/opencode/seg-fixture --run
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone, tzinfo
from datetime import time as dt_time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

_TURN_RE = re.compile(
	r"^## (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) — (Usuario|Asistente|Tool|Peer|None)\s*$",
	re.M,
)
ROLES = ("Usuario", "Asistente", "Tool", "Peer", "None")
RULES = ("gap", "day", "day+gap", "sleep", "sleep+gap")
DEFAULT_SLEEP_CUT = "03:00"  # hora del ciclo nocturno: el corte de "día" no es medianoche
DEFAULT_GAP_HOURS = 6.0
THREAD_TAIL_CHARS = 600


# ─────────────────────────────────────────────────────────────────────────────
# Lectura y turnos
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class Turn:
	"""Un bloque del `index.md`: cabecera con timestamp UTC + cuerpo del mensaje."""

	ts: datetime
	role: str
	text: str
	ordinal: int = 0

	@property
	def header(self) -> str:
		"""La cabecera tal cual la escribe `render.py` (para reconstruir el bloque)."""
		return f"## {self.ts.strftime('%Y-%m-%d %H:%M:%S')} — {self.role}"

	@property
	def chars(self) -> int:
		"""Chars del bloque completo (cabecera incluida): lo que ve `annotate`."""
		return len(self.header) + 1 + len(self.text)

	def block(self) -> str:
		return f"{self.header}\n{self.text}"


@dataclass
class SessionView:
	source: str
	session_id: str
	dir_rel: str
	turns: List[Turn]
	span_days: float
	days: int
	gaps: int

	@property
	def chars(self) -> int:
		return blocks_chars(self.turns)

	@property
	def msgs(self) -> int:
		return len(self.turns)


def blocks_chars(turns: Sequence[Turn]) -> int:
	"""Chars de un conjunto de turnos, con el separador `\\n\\n` entre bloques."""
	if not turns:
		return 0
	return sum(t.chars for t in turns) + 2 * (len(turns) - 1)


def blocks_body(turns: Sequence[Turn]) -> str:
	return "\n\n".join(t.block() for t in turns)


def parse_sleep_cut(value: str) -> dt_time:
	"""`"HH:MM"` → hora local del ciclo de sueño (default 03:00)."""
	try:
		h, m = str(value).strip().split(":")
		out = dt_time(int(h), int(m))
	except Exception as exc:  # noqa: BLE001
		raise SystemExit(f"sleep-cut inválido: {value!r} (HH:MM)") from exc
	return out


def sleep_day(ts: datetime, *, cut: dt_time, tz: Optional[tzinfo] = None) -> date:
	"""El "día" de una marca de tiempo es el ciclo de sueño al que pertenece.

	Un turno de las 02:00 pertenece al día anterior (el ciclo aún no ha cerrado);
	uno de las 04:00 ya es del día nuevo. Equivale a restar la hora de corte.
	"""
	local = ts.astimezone(tz)
	return (local - timedelta(hours=cut.hour, minutes=cut.minute)).date()


def crosses_sleep(prev: datetime, cur: datetime, *, cut: dt_time, tz: Optional[tzinfo] = None) -> bool:
	"""¿El ciclo de sueño (`cut`, hora local) ocurrió entre dos turnos?

	Es la frontera real: una sesión que termina a las 02:00 y sigue a las 04:00
	cruza el sueño de las 03:00 (dos secciones); una que va de 23:00 a 02:00 no
	lo cruza (una sola). No depende de la medianoche del calendario.
	"""
	prev_local, cur_local = prev.astimezone(tz), cur.astimezone(tz)
	d = prev_local.date()
	while d <= cur_local.date():
		candidate = datetime.combine(d, cut, tzinfo=prev_local.tzinfo)
		if prev_local < candidate <= cur_local:
			return True
		d += timedelta(days=1)
	return False


def parse_turns(body: str) -> List[Turn]:
	"""Turnos del cuerpo de un `index.md` (ignora TOC y frontmatter ya extraídos)."""
	matches = list(_TURN_RE.finditer(body))
	turns: List[Turn] = []
	for i, m in enumerate(matches):
		end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
		text = body[m.end() : end].strip("\n")
		ts = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
		turns.append(Turn(ts=ts, role=m.group(2), text=text, ordinal=i + 1))
	return turns


def read_view(root: Path, source: str, session_id: str, dir_rel: str) -> Optional[SessionView]:
	path = root / dir_rel / "memento" / "index.md"
	if not path.exists():
		return None
	from red_pill.memento.render import extract_body

	turns = parse_turns(extract_body(path.read_text(encoding="utf-8", errors="replace")))
	if not turns:
		return None
	ts = [t.ts for t in turns]
	span = (max(ts) - min(ts)).total_seconds() / 86400
	days = len({t.ts.astimezone().date() for t in turns})
	gaps = sum(1 for a, b in zip(ts, ts[1:]) if (b - a).total_seconds() > DEFAULT_GAP_HOURS * 3600)
	return SessionView(source, session_id, dir_rel, turns, round(span, 2), days, gaps)


def iter_sessions(root: Path, registry: Any = None) -> Iterable[Tuple[str, str, str]]:
	"""`(source, session_id, dir_rel)` de todas las sesiones registradas con index.md."""
	if registry is None:
		from red_pill.memento.registry import MementoRegistry

		registry = MementoRegistry()
	for source, sessions in (registry.state.get("registry") or {}).items():
		for session_id, entry in sessions.items():
			dir_rel = entry.get("dir")
			if dir_rel:
				yield source, session_id, dir_rel


def resolve_sessions(root: Path, wanted: Sequence[str], registry: Any = None) -> List[Tuple[str, str, str]]:
	"""Resuelve `source:ses_xxx`, `ses_xxx` o un sufijo único a filas del registro."""
	if registry is None:
		from red_pill.memento.registry import MementoRegistry

		registry = MementoRegistry()
	rows = list(iter_sessions(root, registry))
	out: List[Tuple[str, str, str]] = []
	for want in wanted:
		want = want.strip()
		if not want:
			continue
		if ":" in want:
			src, sid = want.split(":", 1)
			hit = [r for r in rows if r[0] == src and r[1].endswith(sid)]
		else:
			hit = [r for r in rows if r[1].endswith(want)]
		if not hit:
			raise SystemExit(f"sesión no encontrada: {want}")
		if len(hit) > 1:
			raise SystemExit(f"sufijo ambiguo {want}: {[h[1] for h in hit]}")
		out.append(hit[0])
	return out


# ─────────────────────────────────────────────────────────────────────────────
# Segmentación
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class Segment:
	index: int
	turns: List[Turn]
	rule: str
	day: str = ""  # etiqueta del ciclo (día de sueño) al que pertenece la pieza

	@property
	def start(self) -> datetime:
		return self.turns[0].ts

	@property
	def end(self) -> datetime:
		return self.turns[-1].ts

	@property
	def chars(self) -> int:
		return blocks_chars(self.turns)

	@property
	def span_hours(self) -> float:
		return (self.end - self.start).total_seconds() / 3600

	@property
	def seg_id(self) -> str:
		label = self.day or self.start.astimezone().strftime("%Y%m%d")
		return f"seg-{self.index:03d}-{label}"

	def preview(self, n: int = 90) -> str:
		"""Primer mensaje de usuario del segmento, para juzgar el hilo a ojo."""
		for t in self.turns:
			if t.role == "Usuario" and t.text.strip():
				return " ".join(t.text.split())[:n]
		return " ".join(self.turns[0].text.split())[:n]


def _split_by_chars(groups: Sequence[List[Turn]], max_chars: int) -> List[List[Turn]]:
	"""Segunda capa: parte cada grupo por tamaño, SIEMPRE en frontera de turno.

	Greedy: acumula turnos mientras quepan. Un turno que por sí solo supera el
	tope se queda en su propia pieza (nunca se corta un mensaje: `annotate` ya lo
	trocea a 8k chars por dentro). Cubre el caso medido del 2026-11-29: un solo
	día con 26 turnos y 688k chars, de los cuales **un único turno de 655k**.
	"""
	if max_chars <= 0:
		return [list(g) for g in groups]
	out: List[List[Turn]] = []
	for group in groups:
		cur: List[Turn] = []
		cur_chars = 0
		for turn in group:
			add = turn.chars + (2 if cur else 0)
			if cur and cur_chars + add > max_chars:
				out.append(cur)
				cur, cur_chars = [], 0
				add = turn.chars
			cur.append(turn)
			cur_chars += add
		if cur:
			out.append(cur)
	return out


def segment_turns(
	turns: Sequence[Turn],
	*,
	rule: str = "gap",
	gap_hours: float = DEFAULT_GAP_HOURS,
	tz: Optional[tzinfo] = None,
	max_chars: int = 0,
	sleep_cut: str = DEFAULT_SLEEP_CUT,
) -> List[Segment]:
	"""Parte los turnos donde el silencio supera `gap_hours` y/o cambia el día local.

	`gap` es la regla física (el mismo umbral que separa ciclos de sueño);
	`day` la semántica (día natural local); `day+gap` corta por cualquiera de
	las dos. Un cambio de día con 20 min de pausa no es un ciclo de sueño nuevo,
	así que `gap` es el default.

	`max_chars` (>0) añade la **segunda capa** decidida el 2026-11-29: si un
	segmento sigue siendo un gigante (un día de 200k+ chars), se parte en piezas
	de como mucho ese tamaño, en frontera de turno (`_split_by_chars`).
	"""
	if rule not in RULES:
		raise ValueError(f"regla desconocida: {rule}")
	if not turns:
		return []
	cut_time = parse_sleep_cut(sleep_cut)
	groups: List[List[Turn]] = [[turns[0]]]
	for prev, turn in zip(turns, turns[1:]):
		gap = (turn.ts - prev.ts).total_seconds() / 3600
		cut = rule in ("gap", "day+gap", "sleep+gap") and gap > gap_hours
		if not cut and rule in ("day", "day+gap"):
			cut = turn.ts.astimezone(tz).date() != prev.ts.astimezone(tz).date()
		if not cut and rule in ("sleep", "sleep+gap"):
			# La frontera es el CICLO DE SUEÑO, no la medianoche: una sesión que
			# termina a las 02:00 y sigue a las 04:00 son dos secciones; 23:00→02:00
			# es una sola, aunque cambie el día natural.
			cut = crosses_sleep(prev.ts, turn.ts, cut=cut_time, tz=tz)
		if cut:
			groups.append([turn])
		else:
			groups[-1].append(turn)
	groups = _split_by_chars(groups, max_chars)
	out: List[Segment] = []
	for i, g in enumerate(groups, start=1):
		label = ""
		if rule in ("sleep", "sleep+gap"):
			label = sleep_day(g[0].ts, cut=cut_time, tz=tz).strftime("%Y%m%d")
		out.append(Segment(i, g, rule, label))
	return out


def predict(chars: int) -> Dict[str, float]:
	"""ETA proyectado con el modelo medido (AD-153); fuente única en selection."""
	from red_pill.memento.agentic.selection import predict_session_seconds

	return predict_session_seconds(chars)


# ─────────────────────────────────────────────────────────────────────────────
# census
# ─────────────────────────────────────────────────────────────────────────────


def build_census(
	root: Path,
	*,
	limit: int = 0,
	gap_hours: float = DEFAULT_GAP_HOURS,
	max_chars: int = 0,
	sleep_cut: str = DEFAULT_SLEEP_CUT,
) -> Dict[str, Any]:
	rows: List[Dict[str, Any]] = []
	missing = 0
	for i, (source, session_id, dir_rel) in enumerate(iter_sessions(root), start=1):
		view = read_view(root, source, session_id, dir_rel)
		if view is None:
			missing += 1
			continue
		segs = segment_turns(view.turns, rule="gap", gap_hours=gap_hours, max_chars=max_chars, sleep_cut=sleep_cut)
		rows.append(
			{
				"source": source,
				"session_id": session_id,
				"dir": dir_rel,
				"msgs": view.msgs,
				"chars": view.chars,
				"span_days": view.span_days,
				"days": view.days,
				"gaps": view.gaps,
				"segments": len(segs),
			}
		)
		if limit and len(rows) >= limit:
			break
		if i % 400 == 0:
			print(f"  … {i} sesiones", file=sys.stderr)
	return {"rows": rows, "missing": missing, "gap_hours": gap_hours, "max_chars": max_chars}


def summarise_census(data: Dict[str, Any]) -> Dict[str, Any]:
	rows = data["rows"]
	n = len(rows)
	chars = sum(r["chars"] for r in rows)
	multiday = [r for r in rows if r["days"] > 1]
	multiseg = [r for r in rows if r["segments"] > 1]
	seg_hist: Dict[str, int] = {"1": 0, "2": 0, "3-5": 0, "6-10": 0, ">10": 0}
	for r in rows:
		s = r["segments"]
		key = "1" if s == 1 else "2" if s == 2 else "3-5" if s <= 5 else "6-10" if s <= 10 else ">10"
		seg_hist[key] += 1
	return {
		"sessions": n,
		"missing_index": data.get("missing", 0),
		"chars": chars,
		"msgs": sum(r["msgs"] for r in rows),
		"multi_day_sessions": len(multiday),
		"multi_day_pct_sessions": round(100 * len(multiday) / max(1, n), 1),
		"multi_day_chars": sum(r["chars"] for r in multiday),
		"multi_day_pct_chars": round(100 * sum(r["chars"] for r in multiday) / max(1, chars), 1),
		"multi_segment_sessions": len(multiseg),
		"multi_segment_pct_chars": round(100 * sum(r["chars"] for r in multiseg) / max(1, chars), 1),
		"median_days_multiday": statistics.median([r["days"] for r in multiday]) if multiday else 0,
		"max_days": max((r["days"] for r in rows), default=0),
		"max_span_days": max((r["span_days"] for r in rows), default=0),
		"segments_histogram": seg_hist,
		"gap_hours": data.get("gap_hours"),
		"max_chars": data.get("max_chars"),
	}


def _fmt_hours(seconds: float) -> str:
	return f"{seconds / 3600:.1f} h"


def print_census(summary: Dict[str, Any], rows: Sequence[Dict[str, Any]], top: int = 15) -> None:
	print(f"Sesiones con index.md: {summary['sessions']}  (sin index: {summary['missing_index']})")
	print(f"Corpus: {summary['chars'] / 1e6:.1f}M chars · {summary['msgs']:,} mensajes")
	print(
		f"Multi-día (días naturales locales > 1): {summary['multi_day_sessions']} sesiones "
		f"({summary['multi_day_pct_sessions']}%) = {summary['multi_day_pct_chars']}% del corpus"
	)
	print(
		f"Multi-segmento (hueco > {summary['gap_hours']:g} h): {summary['multi_segment_sessions']} sesiones "
		f"= {summary['multi_segment_pct_chars']}% del corpus"
	)
	print(f"Días distintos: mediana {summary['median_days_multiday']:g} · máx {summary['max_days']} · span máx {summary['max_span_days']:g} d")
	print("Segmentos por sesión:", " · ".join(f"{k}: {v}" for k, v in summary["segments_histogram"].items()))
	if summary.get("max_chars"):
		print(f"Tope por pieza: {summary['max_chars']:,} chars → {sum(r['segments'] for r in rows):,} piezas")
	print()
	print(f"Top {top} por chars (las que dominan el coste):")
	print(f"{'chars':>9} {'notas':>6} {'eta':>7} {'msgs':>5} {'días':>4} {'span':>5} {'segs':>4}  sesión")
	for r in sorted(rows, key=lambda x: -x["chars"])[:top]:
		p = predict(r["chars"])
		print(
			f"{r['chars']:>9,} {p['notes']:>6,} {_fmt_hours(p['seconds']):>7} {r['msgs']:>5} "
			f"{r['days']:>4} {r['span_days']:>5.1f} {r['segments']:>4}  {r['session_id'][-14:]}"
		)


# ─────────────────────────────────────────────────────────────────────────────
# prototype
# ─────────────────────────────────────────────────────────────────────────────

DEFAULT_GIANTS = ("ses_012acaf0effeMFqWhaPmHBSQGK", "cffeu9bjIGhNN7g2HO", "7cleLK4FXs5JUZ")


def build_prototype(
	views: Sequence[SessionView],
	*,
	rule: str,
	gap_hours: float,
	max_chars: int = 0,
	sleep_cut: str = DEFAULT_SLEEP_CUT,
) -> List[Dict[str, Any]]:
	out = []
	for view in views:
		segs = segment_turns(view.turns, rule=rule, gap_hours=gap_hours, max_chars=max_chars, sleep_cut=sleep_cut)
		tot = view.chars
		whole = predict(tot)
		rows = []
		for seg in segs:
			p = predict(seg.chars)
			rows.append(
				{
					"id": seg.seg_id,
					"start": seg.start.isoformat(),
					"end": seg.end.isoformat(),
					"span_hours": round(seg.span_hours, 2),
					"msgs": len(seg.turns),
					"first_msg": seg.turns[0].ordinal,
					"last_msg": seg.turns[-1].ordinal,
					"chars": seg.chars,
					"pct": round(100 * seg.chars / max(1, tot), 1),
					"notes": p["notes"],
					"eta_seconds": round(p["seconds"], 1),
					"preview": seg.preview(),
					"turns": seg.turns,
				}
			)
		out.append(
			{
				"source": view.source,
				"session_id": view.session_id,
				"dir": view.dir_rel,
				"chars": tot,
				"msgs": view.msgs,
				"days": view.days,
				"span_days": view.span_days,
				"gaps": view.gaps,
				"whole": {"notes": whole["notes"], "eta_seconds": round(whole["seconds"], 1)},
				"segments": rows,
			}
		)
	return out


def print_prototype(sessions: Sequence[Dict[str, Any]], rule: str) -> None:
	for s in sessions:
		segs = s["segments"]
		sum_chars = sum(x["chars"] for x in segs)
		sum_notes = sum(x["notes"] for x in segs)
		sum_eta = sum(x["eta_seconds"] for x in segs)
		print(
			f"\n=== {s['session_id']} · {s['msgs']} msgs · {s['chars']:,} chars · "
			f"{s['days']} días · span {s['span_days']:.1f} d · regla {rule} → {len(segs)} segmentos"
		)
		print(f"{'segmento':<20} {'inicio local':<17} {'h':>5} {'msgs':>5} {'chars':>9} {'%':>5} {'notas':>6} {'eta':>7}")
		for x in segs:
			local = datetime.fromisoformat(x["start"]).astimezone()
			print(
				f"{x['id']:<20} {local.strftime('%Y-%m-%d %H:%M'):<17} {x['span_hours']:>5.1f} "
				f"{x['msgs']:>5} {x['chars']:>9,} {x['pct']:>5.1f} {x['notes']:>6} {_fmt_hours(x['eta_seconds']):>7}"
			)
		delta = 100 * (sum_chars - s["chars"]) / max(1, s["chars"])
		biggest = max((x["chars"] for x in segs), default=0)
		print(
			f"suma: {sum_chars:,} chars ({delta:+.2f} %) · {sum_notes:,} notas vs {s['whole']['notes']:,} "
			f"· {_fmt_hours(sum_eta)} vs {_fmt_hours(s['whole']['eta_seconds'])} · mayor pieza {biggest:,} chars"
		)


def export_fixture(sessions: Sequence[Dict[str, Any]], out: Path, rule: str, gap_hours: float) -> Path:
	"""Escribe los textos por segmento + manifiesto para el A/B (CPU, sin GPU)."""
	out.mkdir(parents=True, exist_ok=True)
	manifest: Dict[str, Any] = {"rule": rule, "gap_hours": gap_hours, "created_at": datetime.now(timezone.utc).isoformat(), "sessions": []}
	for s in sessions:
		sdir = out / s["session_id"].split(":")[-1]
		sdir.mkdir(parents=True, exist_ok=True)
		entries = []
		for x in s["segments"]:
			body = blocks_body(x.pop("turns"))
			path = sdir / f"{x['id']}.md"
			path.write_text(body + "\n", encoding="utf-8")
			entries.append({**x, "file": str(path.name), "chars_file": len(body)})
		manifest["sessions"].append(
			{
				"source": s["source"],
				"session_id": s["session_id"],
				"dir": s["dir"],
				"chars": s["chars"],
				"msgs": s["msgs"],
				"days": s["days"],
				"span_days": s["span_days"],
				"whole": s["whole"],
				"segments": entries,
			}
		)
	(out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
	return out / "manifest.json"


# ─────────────────────────────────────────────────────────────────────────────
# ab — andamiaje y ejecución del A/B con GPU
# ─────────────────────────────────────────────────────────────────────────────

ARMS = ("whole", "segments", "segments-thread")


def _split_name(nnn: int, first: int, last: int) -> str:
	return f"{nnn:03d}-mensajes-{first:04d}-{last:04d}.md"


def _write_split(memento_dir: Path, name: str, body: str) -> None:
	lines = body.count("\n") + 1
	memento_dir.mkdir(parents=True, exist_ok=True)
	(memento_dir / name).write_text(f"> [!ref] memento/index.md#l1-{lines}\n\n{body}\n", encoding="utf-8")


def _thread_context(prev_body: str, prev_end: datetime) -> str:
	tail = " ".join(prev_body.split())
	if len(tail) > THREAD_TAIL_CHARS:
		tail = "…" + tail[-THREAD_TAIL_CHARS:]
	return f"> [!contexto] Cierre del segmento anterior ({prev_end.astimezone().strftime('%Y-%m-%d %H:%M')}): {tail}"


def scaffold_arm(root: Path, session: Dict[str, Any], arm: str, fixture: Path) -> Path:
	"""Árbol mínimo que `annotate_session` sabe leer: `memento/` con splits."""
	sid = session["session_id"].split(":")[-1]
	dir_rel = Path("ab") / f"{sid}-{arm}"
	memento = root / dir_rel / "memento"
	bodies: List[Tuple[str, str]] = []
	if arm == "whole":
		text = "\n\n".join((fixture / sid / seg["file"]).read_text(encoding="utf-8").strip("\n") for seg in session["segments"])
		bodies.append((_split_name(1, 1, session["msgs"]), text))
	else:
		prev_body = ""
		prev_end: Optional[datetime] = None
		for i, seg in enumerate(session["segments"], start=1):
			body = (fixture / sid / seg["file"]).read_text(encoding="utf-8").strip("\n")
			if arm == "segments-thread" and prev_body:
				body = f"{_thread_context(prev_body, prev_end)}\n\n{body}"
			first = seg["first_msg"]
			last = seg["last_msg"]
			bodies.append((_split_name(i, first, last), body))
			prev_body = body
			prev_end = datetime.fromisoformat(seg["end"])
	for name, body in bodies:
		_write_split(memento, name, body)
	return dir_rel


def _read_notes(session_dir: Path) -> List[Dict[str, Any]]:
	from red_pill.memento.ascension import parse_refine

	notes = []
	for path in sorted((session_dir / "annotate").glob("*.md")):
		fm, body = parse_refine(path.read_text(encoding="utf-8"))
		notes.append({"text": body, "title": fm.get("title"), "work_score": fm.get("work_score"), "social_score": fm.get("social_score")})
	return notes


def _arm_metrics(session_dir: Path, seconds: float, chars: int) -> Dict[str, Any]:
	import red_pill.config as cfg
	from red_pill.memento.agentic.annotation_quality import compute_note_metrics

	notes = _read_notes(session_dir)
	metrics = compute_note_metrics(notes, dedup_threshold=float(getattr(cfg, "MEMENTO_ANNOTATE_DEDUP_THRESHOLD", 0.6)))
	lens = [len(n["text"]) for n in notes]
	meta_path = session_dir / "annotate" / "_meta.json"
	meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
	titles = meta.get("titles") or {}
	return {
		**metrics,
		"notas": len(notes),
		"notes_per_kchar": round(len(notes) / max(1, chars) * 1000, 2),
		"p50_chars": statistics.median(lens) if lens else 0,
		"seconds": round(seconds, 1),
		"s_per_kchar": round(seconds / max(1, chars) * 1000, 2),
		"titles_pending": titles.get("pending") if isinstance(titles, dict) else None,
	}


def run_ab(args: argparse.Namespace) -> int:
	from red_pill.memento.agentic import http_transport
	from red_pill.memento.agentic.annotate import annotate_session

	fixture = Path(args.fixture).expanduser()
	manifest = json.loads((fixture / "manifest.json").read_text(encoding="utf-8"))
	work = Path(args.workdir).expanduser()
	work.mkdir(parents=True, exist_ok=True)
	arms = [a.strip() for a in args.arms.split(",") if a.strip()]
	for arm in arms:
		if arm not in ARMS:
			raise SystemExit(f"brazo desconocido: {arm} (válidos: {', '.join(ARMS)})")
	report: Dict[str, Any] = {"fixture": str(fixture), "arms": arms, "sessions": []}
	for session in manifest["sessions"]:
		srow: Dict[str, Any] = {"session_id": session["session_id"], "chars": session["chars"], "arms": {}}
		print(f"\n=== {session['session_id']} · {session['chars']:,} chars · {len(session['segments'])} segmentos", file=sys.stderr)
		for arm in arms:
			dir_rel = scaffold_arm(work, session, arm, fixture)
			sdir = work / dir_rel
			if not args.run:
				from red_pill.memento.agentic.fragments import work_units

				units = work_units(sdir)
				got = sum(len(u.content) for u in units)
				srow["arms"][arm] = {
					"scaffold": str(sdir),
					"splits": len(units),
					"chars_units": got,
					"chars_delta_pct": round(100 * (got - session["chars"]) / max(1, session["chars"]), 3),
				}
				continue
			t0 = time.monotonic()
			annotate_session(
				work,
				str(dir_rel),
				session["session_id"],
				session["source"],
				http_transport,
				voice_rewrite=True,
				reason="SESSION-001 segment A/B",
			)
			elapsed = time.monotonic() - t0
			from red_pill.memento.agentic.fragments import work_units

			srow["arms"][arm] = _arm_metrics(sdir, elapsed, session["chars"])
			srow["arms"][arm]["splits"] = len(work_units(sdir))
			print(f"  {arm}: {srow['arms'][arm]['notas']} notas en {elapsed:.0f} s", file=sys.stderr)
		if args.run and "whole" in srow["arms"]:
			base = srow["arms"]["whole"]["notas"]
			for arm, m in srow["arms"].items():
				if arm != "whole" and base:
					m["notas_vs_whole_pct"] = round(100 * (m["notas"] - base) / base, 1)
		report["sessions"].append(srow)
		out = Path(args.out).expanduser() if args.out else work / "ab_report.json"
		out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
	if not args.run:
		print(f"\nAndamiaje listo en {work}. Sin --run no se ha llamado al modelo.", file=sys.stderr)
		print("Para el A/B real (GPU libre): añade --run", file=sys.stderr)
	print(f"\nInforme: {args.out or work / 'ab_report.json'}")
	return 0


# ─────────────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────────────


def main(argv: Optional[Sequence[str]] = None) -> int:
	from red_pill.config import get_state_dir
	from red_pill.memento import get_memento_root

	parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	parser.add_argument("--root", type=Path, default=None, help="Raíz Memento (def: la configurada)")
	sub = parser.add_subparsers(dest="cmd", required=True)

	p_census = sub.add_parser("census", help="Censo multi-día de todas las sesiones (CPU).")
	p_census.add_argument("--limit", type=int, default=0, help="Máx. sesiones (0 = todas)")
	p_census.add_argument("--top", type=int, default=15, help="Cuántas sesiones listar por chars")
	p_census.add_argument("--out", type=Path, default=None, help="JSON de salida")
	p_census.add_argument("--quiet", action="store_true", help="Solo el JSON, sin tabla")
	p_census.add_argument("--max-chars", type=int, default=0, help="Tope por pieza (0 = sin capa intra-día)")
	p_census.add_argument("--sleep-cut", default=DEFAULT_SLEEP_CUT, help="Hora local del ciclo de sueño (HH:MM)")

	p_proto = sub.add_parser("prototype", help="Segmentos de las sesiones indicadas (CPU).")
	p_proto.add_argument("--sessions", default=",".join(DEFAULT_GIANTS), help="CSV de source:ses o sufijos")
	p_proto.add_argument("--rule", choices=RULES, default="gap", help="Regla de corte (def: gap)")
	p_proto.add_argument("--gap-hours", type=float, default=DEFAULT_GAP_HOURS, help="Umbral de hueco (def: 6)")
	p_proto.add_argument("--max-chars", type=int, default=0, help="Tope por pieza, en frontera de turno (0 = off)")
	p_proto.add_argument("--sleep-cut", default=DEFAULT_SLEEP_CUT, help="Hora local del ciclo de sueño (HH:MM)")
	p_proto.add_argument("--export", type=Path, default=None, help="Directorio de fixture para `ab`")
	p_proto.add_argument("--out", type=Path, default=None, help="JSON de salida")

	p_ab = sub.add_parser("ab", help="A/B sesión entera vs segmentos (GPU; sin --run es andamiaje).")
	p_ab.add_argument("--fixture", type=Path, required=True, help="Salida de `prototype --export`")
	p_ab.add_argument("--arms", default=",".join(ARMS), help="Brazos: whole,segments,segments-thread")
	p_ab.add_argument("--workdir", default="/tmp/opencode/memento-seg-ab", help="Raíz del andamiaje")
	p_ab.add_argument("--out", type=Path, default=None, help="Informe JSON")
	p_ab.add_argument("--run", action="store_true", help="Ejecuta annotate con el modelo (GPU)")
	p_ab.add_argument("--dry-run", action="store_true", help="Solo andamiaje, sin modelo (default)")

	args = parser.parse_args(argv)
	root = Path(args.root).expanduser() if args.root else get_memento_root()

	if args.cmd == "census":
		t0 = time.monotonic()
		data = build_census(root, limit=args.limit, max_chars=args.max_chars, sleep_cut=args.sleep_cut)
		summary = summarise_census(data)
		out = Path(args.out).expanduser() if args.out else get_state_dir() / "memento_segments" / "census.json"
		out.parent.mkdir(parents=True, exist_ok=True)
		out.write_text(json.dumps({**summary, "rows": data["rows"]}, ensure_ascii=False, indent=2), encoding="utf-8")
		if not args.quiet:
			print_census(summary, data["rows"], top=args.top)
		print(f"\nJSON: {out}  ({time.monotonic() - t0:.1f} s)", file=sys.stderr)
		return 0

	if args.cmd == "prototype":
		wanted = [s for s in args.sessions.split(",") if s.strip()]
		rows = resolve_sessions(root, wanted)
		views = []
		for source, session_id, dir_rel in rows:
			view = read_view(root, source, session_id, dir_rel)
			if view is None:
				raise SystemExit(f"sin index.md utilizable: {session_id}")
			views.append(view)
		sessions = build_prototype(views, rule=args.rule, gap_hours=args.gap_hours, max_chars=args.max_chars, sleep_cut=args.sleep_cut)
		print_prototype(sessions, args.rule)
		if args.export:
			manifest = export_fixture(sessions, Path(args.export).expanduser(), args.rule, args.gap_hours)
			print(f"\nFixture: {manifest}")
		out = Path(args.out).expanduser() if args.out else get_state_dir() / "memento_segments" / "prototype.json"
		out.parent.mkdir(parents=True, exist_ok=True)
		stripped = [{**s, "segments": [{k: v for k, v in x.items() if k != "turns"} for x in s["segments"]]} for s in sessions]
		out.write_text(json.dumps(stripped, ensure_ascii=False, indent=2), encoding="utf-8")
		print(f"JSON: {out}", file=sys.stderr)
		return 0

	if args.cmd == "ab":
		if args.run and args.dry_run:
			raise SystemExit("--run y --dry-run son incompatibles")
		return run_ab(args)

	return 1


if __name__ == "__main__":
	raise SystemExit(main())
