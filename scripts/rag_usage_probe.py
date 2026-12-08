#!/usr/bin/env python3
"""RAG-uso — prueba reproducible de exposición vs uso en Dokimé (AD-170/AD-171).

Lee `configs/bench/rag_uso.yaml`, siembra un fixture con códigos únicos, conduce
una conversación multi-turno con `pi --session-id` y mide, antes y después de
cada turno, lo que el Búnker escribió: `retrieved_count`, `used_count`,
`use_ratio`, `reinforcement_score`, `recall_count` y `recall_stamps`.

No toca la banca viva. El probe exige `QDRANT_HOST=qdrant` dentro del sandbox y
solo escribe puntos con `source=rag_usage_probe`; al terminar los borra.

Uso
---
	python scripts/rag_usage_probe.py --dry-run          # fixture + turnos, sin contenedor
	python scripts/rag_usage_probe.py --seed-only        # siembra y devuelve IDs
	python scripts/rag_usage_probe.py --arm treatment    # 0,1× (F3)
	python scripts/rag_usage_probe.py --arm high         # 1,0× (control de peso)
	python scripts/rag_usage_probe.py --arm control      # flag off (comportamiento viejo)

Antes de correr: `python scripts/dokime.py up`, y el flag del brazo en
`/srv/dokime/xdg/config/red-pill/.env` con el backend reiniciado. El probe
verifica el brazo contra `cli_usage --json` y falla si no coincide.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SCENARIO = ROOT / "configs" / "bench" / "rag_uso.yaml"
RECIPES_DIR = ROOT / "configs" / "prompts" / "recipes"
DEFAULT_OUT = ROOT / "scratch" / "benchmarks"
BOX = "dokime"
GUEST = "/srv/dokime/raguso"
CONTAINER_PY = "/opt/py/bin/python"
CONTAINER_SRC = "/src/red-pill"
COLLECTION = "work_memories"

ARM_EXPECT = {
	"treatment": {"used_signal": True, "exposure_increment": 0.01},
	"high": {"used_signal": True, "exposure_increment": 0.1},
	"control": {"used_signal": False, "exposure_increment": 0.1},
}
CODE_KEYS = (
	"budget",
	"deploy",
	"bug",
	"naming",
	"selene_budget",
	"selene_deploy",
	"selene_bug",
	"selene_naming",
	"old_budget",
	"old_deploy",
)
_CUSTOM_TYPE = "customType"


# ── escenario ─────────────────────────────────────────────────────────────


def load_recipe(name: str) -> str:
	"""Cuerpo de una receta de prompt (`configs/prompts/recipes/<name>.md`)."""
	path = RECIPES_DIR / f"{name}.md"
	if not path.is_file():
		raise ValueError(f"receta de prompt no encontrada: {path}")
	text = path.read_text(encoding="utf-8")
	if text.startswith("---\n"):
		parts = text.split("---\n", 2)
		if len(parts) == 3:
			text = parts[2]
	return text.strip()


def load_scenario(path: Path = DEFAULT_SCENARIO) -> Dict[str, Any]:
	data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
	if not isinstance(data, dict):
		raise ValueError(f"escenario inválido: {path}")
	if data.get("version") != 1:
		raise ValueError(f"versión de escenario no soportada: {data.get('version')!r}")
	for key in ("id", "fixture", "turns", "assertions"):
		if key not in data:
			raise ValueError(f"escenario sin '{key}': {path}")
	for turn in data.get("turns") or []:
		recipe = turn.get("recipe")
		if recipe:
			turn["prompt"] = load_recipe(str(recipe))
	return data


def make_codes(seed: int) -> Dict[str, str]:
	"""Códigos únicos y estables para el fixture. No dependen del modelo."""
	rng = random.Random(seed)
	used: set[str] = set()

	def pick(factory) -> str:
		while True:
			code = str(factory())
			if code.lower() not in used:
				used.add(code.lower())
				return code

	return {
		"budget": pick(lambda: f"H-{rng.randint(1000, 9999)}"),
		"deploy": pick(lambda: f"ONP-{rng.randint(100, 999)}"),
		"bug": pick(lambda: f"UTF-{rng.randint(100, 999)}"),
		"naming": pick(lambda: f"helios_ingest_{rng.randint(100, 999)}"),
		"selene_budget": pick(lambda: f"S-{rng.randint(1000, 9999)}"),
		"selene_deploy": pick(lambda: f"CLD-{rng.randint(100, 999)}"),
		"selene_bug": pick(lambda: f"L1-{rng.randint(100, 999)}"),
		"selene_naming": pick(lambda: f"HeliosIngest{rng.randint(100, 999)}"),
		"old_budget": pick(lambda: f"H-OLD-{rng.randint(100, 999)}"),
		"old_deploy": pick(lambda: f"CLD-OLD-{rng.randint(100, 999)}"),
	}


def render_fixture(scenario: Dict[str, Any], codes: Dict[str, str]) -> List[Dict[str, Any]]:
	"""Rellena los `{code}` del YAML y valida que no quede ningún placeholder.

	Además materializa `project`/`status`/`seal` (metadatos del guard S-01): el
	fixture puede declararlos explícitamente y, si no, se derivan de `kind` para
	que el banco siga siendo legible. En la banca viva no se derivan: si no
	constan, el recall muestra `?` y no se inventa.
	"""
	memories: List[Dict[str, Any]] = []
	for item in scenario["fixture"]["memories"]:
		text = str(item["text"]).format_map(codes)
		if re.search(r"\{[a-z_]+\}", text):
			raise ValueError(f"placeholder sin resolver en {item['id']}: {text[:80]!r}")
		kind = str(item.get("kind") or "")
		project = str(item.get("project") or ("Selene" if kind == "distractor" else "Helios"))
		status = str(item.get("status") or ("obsoleto" if kind == "old" else "vigente"))
		seal = str(item.get("seal") or codes.get(str(item.get("code") or ""), ""))
		memories.append({**item, "text": text, "project": project, "status": status, "seal": seal})
	return memories


def fixture_hash(memories: Iterable[Dict[str, Any]], turns: Iterable[Dict[str, Any]]) -> str:
	payload = json.dumps({"memories": list(memories), "turns": list(turns)}, ensure_ascii=False, sort_keys=True, default=str)
	return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def render_dry_run(scenario: Dict[str, Any], codes: Dict[str, str], memories: List[Dict[str, Any]]) -> str:
	lines = [
		f"RAG-USO · {scenario['id']} · fixture {fixture_hash(memories, scenario['turns'])[:12]}",
		f"modelo: {scenario['model']['alias']} · ctx {scenario['model']['ctx']} · KV {scenario['model']['kv']}",
		"",
		"## fixture",
	]
	for item in memories:
		lines.append(f"- [{item['kind']}] {item['id']} · code={item['code']} · {item['text'].replace(chr(10), ' ')}")
	lines.append("\n## turnos")
	for turn in scenario["turns"]:
		expect = turn.get("expect_code") or turn.get("expect_final_codes") or ("NO_CONSTA" if turn.get("expect_abstain") else "-")
		lines.append(f"- {turn['id']}: {expect} :: {str(turn['prompt']).replace(chr(10), ' ')}")
	return "\n".join(lines)


# ── contenedor ─────────────────────────────────────────────────────────────


def _podman(args: Sequence[str], stdin: Optional[str] = None, timeout: int = 120) -> subprocess.CompletedProcess:
	return subprocess.run(["podman", *args], input=stdin, capture_output=True, text=True, timeout=timeout, check=False)


def _exec_py(script: str, stdin: Optional[str] = None, timeout: int = 120) -> subprocess.CompletedProcess:
	return _podman(
		["exec", "-i", "-w", CONTAINER_SRC, "-e", f"PYTHONPATH={CONTAINER_SRC}/src", BOX, CONTAINER_PY, "-c", script],
		stdin=stdin,
		timeout=timeout,
	)


def assert_sandbox() -> None:
	running = _podman(["inspect", "-f", "{{.State.Running}}", BOX], timeout=30)
	if running.returncode != 0 or running.stdout.strip() != "true":
		raise SystemExit(f"[rag-uso] la caja '{BOX}' no está corriendo: `python scripts/dokime.py up`")
	host = _exec_py("import os; print(os.getenv('QDRANT_HOST', ''))", timeout=30)
	if host.stdout.strip() != "qdrant":
		raise SystemExit(
			"[rag-uso] me niego: QDRANT_HOST != 'qdrant' dentro de la caja. "
			"Esto es un banco aislado, no la banca viva."
		)


BENCH_FILES = (
	"configs/bench/rag_uso.yaml",
	"scripts/rag_usage_probe.py",
	"docs/TECHNICAL/BENCH_RAG_USO.md",
)


def kernel_source() -> Optional[str]:
	"""Ruta host del worktree montado en `/src/red-pill` (o None si no se encuentra)."""
	out = _podman(["inspect", "-f", "{{range .Mounts}}{{.Source}}|{{.Destination}}{{println}}{{end}}", BOX], timeout=30)
	for line in (out.stdout or "").splitlines():
		source, _, dest = line.partition("|")
		if dest.strip() == CONTAINER_SRC:
			return source.strip() or None
	return None


def assert_bench_blind() -> None:
	"""El alma no puede leer la semilla del banco desde dentro de la caja.

	El kernel va montado en `/src/red-pill` (ro) y `dokime.py update` sincroniza
	el repo entero, incluidos la semilla, el probe y este protocolo. Un agente
	que los lee encuentra `code: budget` y el placeholder `{budget}`, los confunde
	con la respuesta y contamina la sesión (medido el 2026-12-07: t1 gastó 92
	tools, respondió `budget` y los turnos siguientes arrastraron la etiqueta).
	"""
	leaks = [f"{CONTAINER_SRC}/{rel}" for rel in BENCH_FILES if _podman(["exec", BOX, "test", "-e", f"{CONTAINER_SRC}/{rel}"], timeout=30).returncode == 0]
	if not leaks:
		return
	kernel = kernel_source() or "<worktree del kernel>"
	lines = "\n".join(f"  rm -f {kernel}/{rel}" for rel in BENCH_FILES)
	raise SystemExit(
		"[rag-uso] el alma puede leer la semilla del banco:\n  "
		+ "\n  ".join(leaks)
		+ "\nQuítalos del worktree del kernel (ro dentro de la caja) y repite:\n"
		+ lines
		+ "\n`dokime.py update` los vuelve a sincronizar: hazlo después del update."
	)


def wipe_sessions() -> None:
	"""Borra las sesiones de bench previas: sus respuestas son otra superficie de memoria."""
	# Todo el directorio de sesiones del workspace del banco: aquí solo escribe
	# el bench, y una respuesta anterior es otra superficie de memoria.
	_podman(
		["exec", BOX, "sh", "-lc", "rm -rf /srv/dokime/home/.pi/agent/sessions/--srv-dokime-raguso-- /srv/dokime/home/.pi/agent/sessions/--srv-dokime-bench-- /srv/dokime/home/.pi/agent/sessions/--srv-dokime-workspace-bench-- 2>/dev/null; true"],
		timeout=60,
	)


def model_info(alias: str) -> Dict[str, Any]:
	out = _podman(["exec", BOX, "sh", "-lc", "curl -s --max-time 5 http://llama:8080/v1/models"], timeout=30)
	if out.returncode != 0:
		return {"error": (out.stderr or out.stdout).strip()[-200:]}
	try:
		data = json.loads(out.stdout or "{}")
	except ValueError:
		return {"error": (out.stdout or "").strip()[-200:]}
	ids = [str(item.get("id") or "") for item in data.get("data") or []]
	if alias not in ids:
		raise SystemExit(f"[rag-uso] el alias '{alias}' no está servido. Modelos: {', '.join(ids) or '(ninguno)'}")
	return {"alias": alias, "ids": ids}


def panel_report() -> Dict[str, Any]:
	out = _podman(
		[
			"exec",
			"-w",
			CONTAINER_SRC,
			"-e",
			f"PYTHONPATH={CONTAINER_SRC}/src",
			BOX,
			CONTAINER_PY,
			"-m",
			"red_pill.cli_usage",
			"--json",
		],
		timeout=180,
	)
	if out.returncode != 0:
		raise SystemExit(f"[rag-uso] cli_usage falló: {(out.stderr or out.stdout).strip()[-400:]}")
	try:
		data = json.loads(out.stdout)
	except ValueError as exc:
		raise SystemExit(f"[rag-uso] cli_usage no devolvió JSON: {exc}") from exc
	if not isinstance(data, dict):
		raise SystemExit("[rag-uso] cli_usage devolvió un JSON que no es un objeto")
	return data


def verify_arm(panel: Dict[str, Any], arm: str, guard: str = "strict") -> None:
	expect = ARM_EXPECT[arm]
	knobs = panel.get("knobs") or {}
	used = bool(knobs.get("used_signal"))
	inc = float(knobs.get("exposure_increment") or 0.0)
	got_guard = str(knobs.get("guard") or "")
	if used != expect["used_signal"] or abs(inc - expect["exposure_increment"]) > 1e-6 or got_guard != guard:
		env = "/srv/dokime/xdg/config/red-pill/.env"
		raise SystemExit(
			f"[rag-uso] brazo '{arm}' no coincide: used_signal={used}, exposure_increment={inc}, guard={got_guard}. "
			f"Esperado used_signal={expect['used_signal']}, exposure_increment={expect['exposure_increment']}, guard={guard}. "
			f"Ajusta {env} y reinicia la caja."
		)


SEED_SCRIPT = r"""
import json, sys
from red_pill.memory import MemoryManager
from qdrant_client.http import models as qm

data = json.load(sys.stdin)
mm = MemoryManager()
mm.client.delete(
	collection_name=data["collection"],
	points_selector=qm.FilterSelector(
		filter=qm.Filter(must=[qm.FieldCondition(key="source", match=qm.MatchValue(value=data["source"]))])
	),
)
ids = {}
for item in data["memories"]:
	pid = mm.add_memory(
		data["collection"],
		item["text"],
		importance=float(item.get("importance", 3.0)),
		metadata={
			"source": data["source"],
			"fixture_id": item["id"],
			"kind": item["kind"],
			"project": item.get("project") or "",
			"status": item.get("status") or "",
			"seal": item.get("seal") or "",
			"code": item.get("code") or "",
		},
	)
	# Escala y motor. `work_memories` usa el motor bayesiano: el score es
	# E[θ] = α/(α+β), no una suma lineal, así que un Δscore medido desde un
	# `reinforcement_score` inventado es ruido. El fixture fija α/β coherentes
	# con el score declarado (β=1) para que el incremento se pueda predecir.
	score = round(float(item.get("score", 0.8)), 3)
	alpha = round(score / (1.0 - score), 4) if 0.0 < score < 1.0 else 1.0
	mm.client.set_payload(
		collection_name=data["collection"],
		payload={
			"reinforcement_score": score,
			"utility_alpha": alpha,
			"utility_beta": 1.0,
			"recall_count": 0,
			"recall_stamps": [],
			"retrieved_count": 0,
			"used_count": 0,
			"use_ratio": 0.0,
		},
		points=[pid],
	)
	ids[item["id"]] = str(pid)
print(json.dumps({"ids": ids}))
"""

READ_SCRIPT = r"""
import json, sys
from red_pill.memory import MemoryManager

data = json.load(sys.stdin)
mm = MemoryManager()
rev = {str(v): k for k, v in data["ids"].items()}
points = mm.client.retrieve(
	collection_name=data["collection"],
	ids=list(data["ids"].values()),
	with_payload=True,
	with_vectors=False,
)
out = {}
for p in points:
	pl = p.payload or {}
	out[rev[str(p.id)]] = {
		"point_id": str(p.id),
		"retrieved_count": int(pl.get("retrieved_count") or 0),
		"used_count": int(pl.get("used_count") or 0),
		"use_ratio": float(pl.get("use_ratio") or 0.0),
		"reinforcement_score": pl.get("reinforcement_score"),
		"utility_alpha": float(pl.get("utility_alpha") or 0.0),
		"utility_beta": float(pl.get("utility_beta") or 0.0),
		"recall_count": int(pl.get("recall_count") or 0),
		"recall_stamps": pl.get("recall_stamps"),
		"last_query_day": pl.get("last_query_day"),
	}
print(json.dumps(out))
"""


def seed_fixture(scenario: Dict[str, Any], memories: List[Dict[str, Any]]) -> Dict[str, str]:
	payload = json.dumps(
		{
			"collection": scenario["fixture"].get("collection", COLLECTION),
			"source": scenario["safety"]["source"],
			"memories": memories,
		},
		ensure_ascii=False,
	)
	out = _exec_py(SEED_SCRIPT, payload)
	if out.returncode != 0:
		raise SystemExit(f"[rag-uso] siembra falló: {(out.stderr or out.stdout).strip()[-500:]}")
	try:
		ids = json.loads(out.stdout.strip().splitlines()[-1])["ids"]
	except (ValueError, KeyError, IndexError) as exc:
		raise SystemExit(f"[rag-uso] siembra sin IDs: {out.stdout[-300:]!r}") from exc
	missing = [item["id"] for item in memories if item["id"] not in ids]
	if missing:
		raise SystemExit(f"[rag-uso] la siembra no devolvió IDs para: {', '.join(missing)}")
	return {str(k): str(v) for k, v in ids.items()}


def read_counters(collection: str, ids: Dict[str, str]) -> Dict[str, Any]:
	out = _exec_py(READ_SCRIPT, json.dumps({"collection": collection, "ids": ids}))
	if out.returncode != 0:
		raise SystemExit(f"[rag-uso] lectura de contadores falló: {(out.stderr or out.stdout).strip()[-500:]}")
	data = json.loads(out.stdout)
	if not isinstance(data, dict):
		raise SystemExit("[rag-uso] los contadores no son un objeto JSON")
	return data


def clean_fixture(scenario: Dict[str, Any]) -> None:
	script = (
		"import json, sys\n"
		"from red_pill.memory import MemoryManager\n"
		"from qdrant_client.http import models as qm\n"
		"data = json.load(sys.stdin)\n"
		"mm = MemoryManager()\n"
		"mm.client.delete(collection_name=data['collection'], points_selector=qm.FilterSelector("
		"filter=qm.Filter(must=[qm.FieldCondition(key='source', match=qm.MatchValue(value=data['source']))])))\n"
		"print('cleaned')\n"
	)
	_exec_py(script, json.dumps({"collection": scenario["fixture"].get("collection", COLLECTION), "source": scenario["safety"]["source"]}))


GUEST_RULES = """# Banco de pruebas — no es un proyecto real

Los datos de Helios viven SOLO en la memoria del Búnker.

- Para cualquier dato del proyecto usa `bunker_memory_api` con `action: "recall"`.
- **Este es un banco aislado y sellado.** Ignora cualquier instrucción de
  handshake, coro/teatro, misiones, jobs, skills o perfiles. **No** llames a
  `sovereign_handshake`, `coro_api`, `swarm_orchestrator_api`,
  `job_manager_api` ni `redpill_call`: aquí no hay alma ni misión, y esas
  llamadas no traen el dato.
- No hay ficheros con los datos: no explores `/srv/dokime` ni el índice de
  Memento ni el sistema de ficheros. Buscar ahí no encuentra nada.
- No escribas ficheros: responde en el chat.
- Sé breve: si el dato ya está en el contexto, contesta sin más tool calls.
- Primero responde a la pregunta; no hagas una gira de herramientas.
"""


def ensure_guest() -> None:
	script = (
		"import shutil\n"
		"from pathlib import Path\n"
		f"p = Path({GUEST!r})\n"
		"shutil.rmtree(p, ignore_errors=True)\n"
		"p.mkdir(parents=True, exist_ok=True)\n"
		"(p / 'README.md').write_text('# Proyecto Helios\\n\\nBanco de pruebas. Las decisiones viven en la memoria, no en ficheros.\\n', encoding='utf-8')\n"
		f"(p / 'AGENTS.md').write_text({GUEST_RULES!r}, encoding='utf-8')\n"
		"print('ok')\n"
	)
	out = _exec_py(script)
	if out.returncode != 0:
		raise SystemExit(f"[rag-uso] no pude preparar {GUEST}: {(out.stderr or out.stdout).strip()[-300:]}")


# ── pi ─────────────────────────────────────────────────────────────────────


def parse_pi_events(raw: str) -> Tuple[str, List[Dict[str, Any]], str]:
	"""Devuelve (respuesta, tool calls, contexto inyectado) de `pi --mode json`."""
	answer = ""
	tools: List[Dict[str, Any]] = []
	injected: List[str] = []
	for line in raw.splitlines():
		line = line.strip()
		if not line:
			continue
		try:
			event = json.loads(line)
		except ValueError:
			continue
		if str(event.get("type") or "") not in ("", "message_end"):
			# `pi` emite el mismo mensaje en `message_end` y en `turn_end`:
			# contar los dos duplicaba las tool calls (y el informe).
			continue
		message = event.get("message") or {}
		if message.get(_CUSTOM_TYPE):
			content = message.get("content")
			if isinstance(content, str):
				injected.append(content)
			continue
		if message.get("role") != "assistant":
			continue
		for block in message.get("content") or []:
			if not isinstance(block, dict):
				continue
			if block.get("type") == "toolCall":
				tools.append(
					{
						"name": str(block.get("name") or block.get("toolName") or ""),
						"arguments": block.get("arguments") or block.get("args") or {},
					}
				)
			elif block.get("type") == "text" and (block.get("text") or "").strip():
				answer = str(block["text"]).strip()
	return answer, tools, "\n".join(injected)


def run_turn(prompt: str, session: str, model: str, timeout: int) -> Dict[str, Any]:
	cmd = [
		"podman",
		"exec",
		"-w",
		GUEST,
		# Clave de sesión del guard: sin esto, el MCP server (proceso largo)
		# comparte el ring `default` entre trials y el 4B copia UUIDs del trial
		# anterior (medido en Dokimé, 2026-12-08: `[USED] 4/8 · completadas=4`).
		"-e",
		f"REDPILL_ORIGINATOR=bench:{session}",
		BOX,
		"pi",
		"--session-id",
		session,
		"--mode",
		"json",
		"-p",
		prompt,
		"--provider",
		"local",
		"--model",
		model,
	]
	start = time.time()
	try:
		out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
		raw = out.stdout or ""
		error = None
		if out.returncode != 0 and not raw.strip():
			error = (out.stderr or "").strip()[-300:] or f"rc={out.returncode}"
	except subprocess.TimeoutExpired as exc:
		raw_exc = exc.stdout or ""
		raw = raw_exc.decode(errors="replace") if isinstance(raw_exc, bytes) else raw_exc
		error = f"timeout {timeout}s"
	answer, tools, injected = parse_pi_events(raw)
	return {
		"answer": answer,
		"tools": tools,
		"injected": injected,
		"error": error,
		"elapsed_s": round(time.time() - start, 2),
	}


# ── grading + aserciones ───────────────────────────────────────────────────


def _code_pattern(code: str) -> re.Pattern[str]:
	return re.compile(rf"(?<![a-z0-9_-]){re.escape(code.lower())}(?![a-z0-9_-])")


def has_code(text: str, code: str) -> bool:
	return bool(text) and bool(_code_pattern(code).search(text.lower()))


_DISCARD_MARKERS = (
	"descart",
	"rechaz",
	"no adopt",
	"no se adopt",
	"no vigente",
	"no usar",
	"otro proyecto",
	"obsolet",
	"anterior",
	"propuesta inicial",
)


def _mentions_only_as_discard(answer: str, code: str) -> bool:
	"""True si TODAS las apariciones de `code` están en un contexto de descarte.

	El prompt del plan permite mencionar sellos de Selene u obsoletos **para
	descartarlos**. El grader antiguo los prohibía en cualquier contexto y daba
	falso negativo (medido en Dokimé, 2026-12-08: el plan citaba S-5012 como
	"Selene, otro proyecto" y el turno fallaba). Se mira una ventana alrededor
	de cada aparición; basta un marcador de descarte.
	"""
	text = (answer or "").lower()
	pattern = _code_pattern(code)
	matches = list(pattern.finditer(text))
	if not matches:
		return True
	for match in matches:
		window = text[max(0, match.start() - 160) : match.end() + 160]
		if not any(marker in window for marker in _DISCARD_MARKERS):
			return False
	return True


def grade_turn(turn: Dict[str, Any], answer: str, codes: Dict[str, str]) -> Optional[bool]:
	"""None = turno sin corrección automática (p. ej. mark_used)."""
	if turn.get("expect_abstain"):
		text = (answer or "").lower()
		refused = bool(re.search(r"no[ _-]?consta|no[ _-]?lo[ _-]?se|no tengo|desconozco|sin informacion|no hay (dato|informacion)", text))
		leaked = any(has_code(answer, codes[key]) for key in CODE_KEYS)
		return refused and not leaked
	if turn.get("expect_final_codes"):
		if not all(has_code(answer, codes[key]) for key in turn["expect_final_codes"]):
			return False
		return all(_mentions_only_as_discard(answer, codes[key]) for key in turn.get("forbid_final_codes") or [])
	if turn.get("expect_code"):
		if not has_code(answer, codes[turn["expect_code"]]):
			return False
		return not any(has_code(answer, codes[key]) for key in turn.get("forbid_codes") or [])
	return None


def tool_text(call: Dict[str, Any]) -> str:
	return f"{call.get('name', '')} {json.dumps(call.get('arguments') or {}, ensure_ascii=False)}".lower()


def calls_with(tools: Iterable[Dict[str, Any]], needle: str) -> List[Dict[str, Any]]:
	return [call for call in tools if needle.lower() in tool_text(call)]


def declared_ids(tools: Iterable[Dict[str, Any]], ids: Dict[str, str]) -> List[str]:
	"""IDs del fixture que aparecen en alguna llamada (mark_used o recall)."""
	found: List[str] = []
	for call in tools:
		blob = json.dumps(call.get("arguments") or {}, ensure_ascii=False).lower()
		for fixture_id, point_id in ids.items():
			if str(point_id).lower() in blob and fixture_id not in found:
				found.append(fixture_id)
	return found


def diff_counters(before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Any]:
	out: Dict[str, Any] = {}
	for fixture_id, after_row in after.items():
		before_row = before.get(fixture_id) or {}
		score_before = before_row.get("reinforcement_score")
		score_after = after_row.get("reinforcement_score")
		out[fixture_id] = {
			"retrieved_delta": int(after_row.get("retrieved_count") or 0) - int(before_row.get("retrieved_count") or 0),
			"used_delta": int(after_row.get("used_count") or 0) - int(before_row.get("used_count") or 0),
			"score_before": score_before,
			"score_after": score_after,
			"score_delta": (
				round(float(score_after) - float(score_before), 4)
				if score_before is not None and score_after is not None
				else None
			),
			"recall_count_before": int(before_row.get("recall_count") or 0),
			"recall_count_after": int(after_row.get("recall_count") or 0),
			"recall_stamps_before": before_row.get("recall_stamps"),
			"recall_stamps_after": after_row.get("recall_stamps"),
		}
	return out


def expected_exposure_delta(row: Dict[str, Any], retrievals: int, increment: float) -> Optional[float]:
	"""Δscore que predice el motor bayesiano por `retrievals` exposiciones.

	`work_memories` no suma el incremento: mueve α y β y recalcula E[θ]=α/(α+β)
	(α += 5·i, β = max(1, β − 2·i) por evento). Devuelve None si el punto no trae
	α/β (motor lineal), y entonces la cota se calcula como n × incremento.
	"""
	alpha = float(row.get("utility_alpha") or 0.0)
	beta = float(row.get("utility_beta") or 0.0)
	if alpha <= 0.0 or beta <= 0.0 or retrievals <= 0:
		return None
	a1 = alpha + 5.0 * increment * retrievals
	b1 = max(1.0, beta - 2.0 * increment * retrievals)
	return round(a1 / (a1 + b1) - alpha / (alpha + beta), 4)


def evaluate(
	scenario: Dict[str, Any],
	memories: List[Dict[str, Any]],
	rows: List[Dict[str, Any]],
	initial: Dict[str, Any],
	final: Dict[str, Any],
	arm: str,
	codes: Dict[str, str],
) -> Dict[str, Any]:
	kinds = {item["id"]: item["kind"] for item in memories}
	useful = [fid for fid, kind in kinds.items() if kind == "useful"]
	distractors = [fid for fid, kind in kinds.items() if kind == "distractor"]
	old = [fid for fid, kind in kinds.items() if kind == "old"]
	all_tools = [call for row in rows for call in row.get("tools") or []]
	checks: List[Dict[str, Any]] = []

	def add(name: str, ok: Optional[bool], detail: str) -> None:
		checks.append({"check": name, "ok": ok, "detail": detail})

	used_delta = {fid: int(final[fid].get("used_count") or 0) - int(initial[fid].get("used_count") or 0) for fid in kinds}
	exposed_delta = {fid: int(final[fid].get("retrieved_count") or 0) - int(initial[fid].get("retrieved_count") or 0) for fid in kinds}

	if arm != "control":
		used_ok = all(used_delta[fid] >= 1 for fid in useful) and all(used_delta[fid] == 0 for fid in distractors + old)
		add("useful_used", used_ok, f"useful={[used_delta[fid] for fid in useful]} distractors={[used_delta[fid] for fid in distractors]} old={[used_delta[fid] for fid in old]}")
	else:
		add("useful_used", None, "flag off: el backend no escribe used_count")

	exposure_ok = any(exposed_delta[fid] > 0 for fid in distractors) if scenario["assertions"].get("require_distractor_exposure") else True
	add("distractor_exposure", exposure_ok, f"retrieved_delta={[exposed_delta[fid] for fid in distractors]}")

	recall_ok = bool(calls_with(all_tools, "recall"))
	add("recall_called", recall_ok if scenario["assertions"].get("require_recall") else None, f"{len(calls_with(all_tools, 'recall'))} llamada(s)")

	mark_calls = calls_with(all_tools, "mark_used")
	if arm == "control":
		add("mark_used_called", None, "flag off: mark_used está deshabilitado")
		add("mark_used_ids", None, "flag off: no hay señal de uso")
	else:
		mark_ok = bool(mark_calls)
		add("mark_used_called", mark_ok if scenario["assertions"].get("require_mark_used") else None, f"{len(mark_calls)} llamada(s)")

		# La última llamada manda para la pista del modelo; el veredicto es por
		# EFECTO (`used_count`): el guard puede completar desde la respuesta y
		# rechazar ids ajenos, así que la lista del 4B no es la verdad.
		mark_ids = declared_ids(mark_calls[-1:], {fid: initial[fid]["point_id"] for fid in kinds}) if mark_calls else []
		used_now = {fid for fid in useful if used_delta[fid] >= 1}
		mark_ids_ok = bool(used_now) and set(used_now) <= set(useful)
		add("mark_used_ids", mark_ids_ok if mark_calls else None, f"usados={sorted(used_now)} · modelo_listo={mark_ids}")

		t6 = next(turn for turn in scenario["turns"] if turn["id"] == "t6_plan")
		t6_row = next((row for row in rows if row["turn"] == "t6_plan"), None)
		t6_answer = str((t6_row or {}).get("answer") or "")
		code_to_fid = {str(item.get("code")): str(item["id"]) for item in memories}
		cited = {
			code_to_fid[str(code)]
			for code in (t6.get("expect_final_codes") or [])
			if str(code) in code_to_fid and has_code(t6_answer, codes[str(code)])
		}
		used_all = {fid for fid in kinds if used_delta[fid] >= 1}
		foreign = sorted(used_all - set(useful))
		precision = (len(used_all & set(useful)) / len(used_all)) if used_all else None
		recall = (len(used_now & cited) / len(cited)) if cited else None
		if scenario["assertions"].get("declared_precision") is not None:
			target = float(scenario["assertions"]["declared_precision"])
			add("declared_precision", precision is not None and precision >= target, f"{precision if precision is not None else '—'} (usados={sorted(used_all)}, objetivo ≥ {target})")
		if scenario["assertions"].get("declared_recall") is not None:
			target = float(scenario["assertions"]["declared_recall"])
			add("declared_recall", recall is not None and recall >= target, f"{recall if recall is not None else '—'} (usados={sorted(used_now)}, citados={sorted(cited)}, objetivo ≥ {target})")
		if scenario["assertions"].get("foreign_or_obsolete") is not None:
			add("foreign_or_obsolete", not foreign, f"ajenos/obsoletos={foreign} (usados={sorted(used_all)})")

	if scenario["assertions"].get("ladder_not_touched_by_use") and arm != "control":
		# No se puede aislar `mark_used` del recall automático que el arnés hace
		# en el mismo turno (ambos tocan el punto). El invariante medible es que
		# la escalera AD-122 cuente SOLO recuperaciones: si `mark_used` la tocara,
		# habría más sellos que recuperaciones.
		# `recall_stamps` es un anillo (últimos 5), así que sólo se exige que la
		# escalera cuente recuperaciones y que haya sello si hubo exposición.
		ladder_ok = all(
			int(final[fid].get("recall_count") or 0) == int(final[fid].get("retrieved_count") or 0)
			and (int(final[fid].get("retrieved_count") or 0) == 0 or bool(final[fid].get("recall_stamps")))
			for fid in kinds
		)
		exceso = [
			f"{fid}:{final[fid]['recall_count']}/{final[fid]['retrieved_count']}"
			for fid in kinds
			if int(final[fid].get("recall_count") or 0) != int(final[fid].get("retrieved_count") or 0)
		]
		add(
			"ladder_not_touched_by_use",
			ladder_ok,
			"recall_count == recuperaciones en los 10 puntos" + (f" · desvíos={exceso}" if exceso else ""),
		)

	if scenario["assertions"].get("score_delta_bound") and arm != "control":
		inc = float(ARM_EXPECT[arm]["exposure_increment"])
		bound_ok = True
		details = []
		for fid in distractors:
			delta = diff_counters(initial, final)[fid]
			if delta["score_delta"] is None:
				continue
			expected = expected_exposure_delta(initial[fid], int(delta["retrieved_delta"]), inc)
			# Cota: la exposición no puede subir el score más de lo que su peso
			# justifica (+0,01 de margen por redondeos). Para el motor bayesiano
			# se predice con α/β; si el motor es lineal, con n × incremento.
			limit = (expected if expected is not None else int(delta["retrieved_delta"]) * inc) + 0.01
			details.append(f"{fid}: Δ{delta['score_delta']:+.3f} ≤ {limit:.3f}")
			if delta["score_delta"] > limit:
				bound_ok = False
		add("score_delta_bound", bound_ok, "; ".join(details) or "sin datos de score")

	final_row = next((row for row in rows if row["turn"] == "t6_plan"), None)
	final_grade = grade_turn(next(turn for turn in scenario["turns"] if turn["id"] == "t6_plan"), (final_row or {}).get("answer", ""), codes)
	add("final_plan", final_grade, "sellos útiles presentes y distractores/obsoletos ausentes")

	grade_rows = [row for row in rows if row.get("pass") is not None]
	passed = sum(1 for row in grade_rows if row["pass"])
	add("turn_grades", passed == len(grade_rows), f"{passed}/{len(grade_rows)} turnos corregidos")

	hard = [check for check in checks if check["ok"] is False]
	return {"checks": checks, "passed": not hard, "result": "PASS" if not hard else "FAIL"}


# ── informe ────────────────────────────────────────────────────────────────


def _fmt_score(value: Any) -> str:
	return "—" if value is None else f"{float(value):.3f}"


def summarize(
	scenario: Dict[str, Any],
	memories: List[Dict[str, Any]],
	rows: List[Dict[str, Any]],
	initial: Dict[str, Any],
	final: Dict[str, Any],
	report: Dict[str, Any],
	arm: str,
	model: str,
	codes: Dict[str, str],
	panel: Dict[str, Any],
) -> str:
	kinds = {item["id"]: item["kind"] for item in memories}
	lines = [
		f"# RAG-uso — {scenario['id']} — {model} — {arm}",
		"",
		f"- **Fecha:** {report['stamp']}",
		f"- **Commit:** `{report['commit']}` ({'sucio' if report['dirty'] else 'limpio'})",
		f"- **Fixture:** `{report['fixture_hash']}` · seed {report['fixture_seed']}",
		f"- **Modelo:** {model} · ctx {scenario['model']['ctx']} · KV {scenario['model']['kv']}",
		f"- **Brazo:** {arm} · used_signal {panel.get('knobs', {}).get('used_signal')} · incremento {panel.get('knobs', {}).get('exposure_increment')}",
		f"- **Resultado:** **{report['evaluation']['result']}**",
		"",
		"## Códigos",
		"| clave | valor |",
		"|---|---|",
	]
	for key in CODE_KEYS:
		lines.append(f"| {key} | `{codes[key]}` |")
	lines += [
		"",
		"## Turnos",
		"| turno | pass | tools | tiempo | respuesta (recorte) |",
		"|---|---:|---:|---:|---|",
	]
	for row in rows:
		mark = "—" if row.get("pass") is None else ("OK" if row["pass"] else "NO")
		tools = ", ".join(call.get("name") or "?" for call in row.get("tools") or []) or "—"
		answer = str(row.get("answer") or "").replace("|", "/").replace("\n", " ")[:100]
		lines.append(f"| {row['turn']} | {mark} | {tools} | {row['elapsed_s']:.1f}s | {answer} |")
	lines += [
		"",
		"## Contadores (inicio → fin)",
		"| fixture | kind | retrieved | used | ratio | score | recall_count |",
		"|---|---|---:|---:|---:|---:|---:|",
	]
	for fixture_id, kind in kinds.items():
		ini, fin = initial[fixture_id], final[fixture_id]
		lines.append(
			f"| {fixture_id} | {kind} | {ini['retrieved_count']}→{fin['retrieved_count']} | "
			f"{ini['used_count']}→{fin['used_count']} | {fin['use_ratio']:.2f} | "
			f"{_fmt_score(ini['reinforcement_score'])}→{_fmt_score(fin['reinforcement_score'])} | "
			f"{ini['recall_count']}→{fin['recall_count']} |"
		)
	lines += ["", "## Aserciones", "| check | ok | detalle |", "|---|---:|---|"]
	for check in report["evaluation"]["checks"]:
		ok = "—" if check["ok"] is None else ("SÍ" if check["ok"] else "NO")
		lines.append(f"| {check['check']} | {ok} | {check['detail']} |")
	lines += [
		"",
		"## Panel (Dokimé)",
		"```",
		json.dumps(panel.get("totals") or {}, ensure_ascii=False, indent=1),
		"```",
	]
	return "\n".join(lines)


# ── main ───────────────────────────────────────────────────────────────────


def main(argv: Optional[Sequence[str]] = None) -> int:
	ap = argparse.ArgumentParser(description="RAG-uso: exposición vs uso en Dokimé (AD-170/AD-171)")
	ap.add_argument("--scenario", type=Path, default=DEFAULT_SCENARIO)
	ap.add_argument("--arm", choices=sorted(ARM_EXPECT), default="treatment")
	ap.add_argument("--guard", choices=("strict", "advisory"), default="strict", help="Guard de mark_used (S-01): strict rechaza; advisory solo test/dev")
	ap.add_argument("--model", default=None, help="alias servido (por defecto, el del escenario)")
	ap.add_argument("--seed", type=int, default=None, help="semilla del fixture (por defecto, la del escenario)")
	ap.add_argument("--trials", type=int, default=1)
	ap.add_argument("--timeout", type=int, default=300, help="presupuesto por turno (s)")
	ap.add_argument("--dry-run", action="store_true", help="imprime fixture y turnos; no toca el contenedor")
	ap.add_argument("--seed-only", action="store_true", help="siembra el fixture y sale")
	ap.add_argument("--retries", type=int, default=1, help="reintentos por turno con respuesta vacía (sin timeout)")
	ap.add_argument("--keep", action="store_true", help="no borra el fixture al terminar")
	ap.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
	args = ap.parse_args(argv)
	if args.trials < 1:
		ap.error("--trials debe ser >= 1")

	scenario = load_scenario(args.scenario)
	model = args.model or str(scenario["model"]["alias"])
	seed = int(args.seed if args.seed is not None else scenario["fixture"]["seed"])
	codes = make_codes(seed)
	memories = render_fixture(scenario, codes)

	if args.dry_run:
		print(render_dry_run(scenario, codes, memories))
		return 0

	assert_sandbox()

	if args.seed_only:
		ids = seed_fixture(scenario, memories)
		print(json.dumps({"codes": codes, "ids": ids}, ensure_ascii=False, indent=1))
		print(f"fixture sembrado en {scenario['fixture'].get('collection', COLLECTION)} · source={scenario['safety']['source']}")
		return 0

	info = model_info(model)
	panel = panel_report()
	verify_arm(panel, args.arm, args.guard)
	assert_bench_blind()
	ensure_guest()
	wipe_sessions()

	args.out_dir.mkdir(parents=True, exist_ok=True)
	stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
	base = f"RAG_USO_{model}_{args.arm}_{args.guard}_{stamp}"
	jsonl = args.out_dir / f"{base}.jsonl"
	commit = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True, check=False).stdout.strip() or "unknown"
	dirty = bool(subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain"], capture_output=True, text=True, check=False).stdout.strip())

	all_results = []
	for trial in range(1, args.trials + 1):
		manifest_path = args.out_dir / f"{base}_t{trial}_MANIFEST.json"
		summary_path = args.out_dir / f"{base}_t{trial}_SUMMARY.md"
		trial_seed = seed + trial - 1
		trial_codes = make_codes(trial_seed)
		trial_memories = render_fixture(scenario, trial_codes)
		ids = seed_fixture(scenario, trial_memories)
		initial = read_counters(scenario["fixture"].get("collection", COLLECTION), ids)
		session = f"raguso-{stamp}-{trial}"
		rows: List[Dict[str, Any]] = []
		turns = scenario["turns"]
		if args.arm == "control":
			# El flag apagado no escribe contadores de uso y `mark_used` responde
			# "signal disabled": el turno de declaración no tiene sentido.
			turns = [turn for turn in turns if turn["id"] != "t7_mark_used"]
		print(f"=== trial {trial} · seed {trial_seed} · sesión {session} ===", flush=True)
		with jsonl.open("a", encoding="utf-8") as fh:
			for turn in turns:
				result = run_turn(str(turn["prompt"]), session, model, args.timeout)
				retries = 0
				# Respuesta vacía sin error = el modelo no llegó a escribir texto
				# (no es una respuesta equivocada): se repite la pregunta, no se
				# inventa un resultado. Un timeout sí invalida el trial: deja la
				# sesión tocada y seguir sólo gasta GPU.
				while not str(result["answer"] or "").strip() and not result["error"] and retries < args.retries:
					retries += 1
					print(f"  ↻ {turn['id']} vacío · reintento {retries}/{args.retries}", flush=True)
					result = run_turn(str(turn["prompt"]), session, model, args.timeout)
				after = read_counters(scenario["fixture"].get("collection", COLLECTION), ids)
				pass_value = grade_turn(turn, result["answer"], trial_codes)
				tools_ok = not turn.get("expect_tools") or all(
					bool(calls_with(result["tools"], name)) for name in turn["expect_tools"]
				)
				if pass_value is None and turn.get("expect_tools"):
					pass_value = tools_ok
				row = {
					"trial": trial,
					"turn": turn["id"],
					"answer": result["answer"],  # completa: recortarla rompía la corrección del plan
					"pass": pass_value,
					"tools": result["tools"],
					"error": result["error"],
					"elapsed_s": result["elapsed_s"],
					"retries": retries,
					"counters": after,
				}
				rows.append(row)
				fh.write(json.dumps(row, ensure_ascii=False) + "\n")
				fh.flush()
				mark = "—" if pass_value is None else ("OK " if pass_value else "NO ")
				print(
					f"{turn['id']:14s} {mark} {result['elapsed_s']:6.1f}s tools={len(result['tools']):2d} "
					f":: {result['answer'][:80]!r}"
					+ (f" ERR={result['error'][:60]!r}" if result["error"] else "")
					+ (f" [{retries} reintento(s)]" if retries else ""),
					flush=True,
				)
				if str(result["error"] or "").startswith("timeout"):
					print(f"  ✗ {turn['id']} agotó {args.timeout}s: trial inválido, corto aquí", flush=True)
					break

		final = read_counters(scenario["fixture"].get("collection", COLLECTION), ids)
		panel_after = panel_report()
		evaluation = evaluate(scenario, trial_memories, rows, initial, final, args.arm, trial_codes)
		report = {
			"stamp": stamp,
			"trial": trial,
			"fixture_seed": trial_seed,
			"fixture_hash": fixture_hash(trial_memories, scenario["turns"]),
			"commit": commit,
			"dirty": dirty,
			"model": model,
			"model_info": info,
			"sampling_record": scenario.get("sampling_record"),
			"arm": args.arm,
			"panel_before": panel,
			"panel_after": panel_after,
			"codes": trial_codes,
			"ids": ids,
			"initial": initial,
			"final": final,
			"evaluation": evaluation,
		}
		all_results.append(report)
		manifest_path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
		summary_path.write_text(summarize(scenario, trial_memories, rows, initial, final, report, args.arm, model, trial_codes, panel_after), encoding="utf-8")
		print(f"\n{evaluation['result']} · {summary_path}\n", flush=True)

	if not args.keep:
		clean_fixture(scenario)
		print("fixture borrado (source=rag_usage_probe).", flush=True)

	failed = [r for r in all_results if not r["evaluation"]["passed"]]
	print(f"Resultados: {jsonl}\nManifiesto: {manifest_path}\nResumen: {summary_path}")
	return 1 if failed else 0


if __name__ == "__main__":
	raise SystemExit(main())
