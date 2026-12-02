"""Conducta del plugin `redpill-harness.js` (identidad por hook, opencode v2).

2-dic-2026. El bloque de identidad viaja **por petición** y no se persiste, así
que la compactación —que sustituye el transcript por un resumen— lo borra. El
plugin decidía `full`/`light` con un `identitySeen` de sesión que nunca volvía a
`false`: tras la primera identidad, todas las peticiones eran `light` y una
sesión compactada se quedaba sin identidad **en silencio**. Medido en vivo: 31
días de sesión y el turno posterior a la compactación sin `<BUNKER_CONTEXT>`.

Este test ejercita el plugin REAL con un kernel falso por UDS (dentro del
runtime JS del arnés): comprueba qué `need`/`reason` pide en cada turno, que la
identidad vuelve al contexto tras `session.compaction.ended` (v2) y tras
`session.compacted` (v1), y que no se queda pidiendo `full` para siempre.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from tests._js_runtime import find_js_runtime, needs_js_runtime

REPO_ROOT = Path(__file__).resolve().parents[1]
SEED = REPO_ROOT / "seeds" / "opencode" / "plugins" / "redpill-harness.js"

# El plugin usa sólo APIs de Node (http/os/path/crypto): no necesita `bun:sqlite`.
_RT = find_js_runtime(require_bun_sqlite=False)
_runtime = needs_js_runtime(require_bun_sqlite=False)

_HARNESS = r"""
import http from "node:http";
import { readFileSync } from "node:fs";

const plugin = (await import(process.env.PLUGIN_PATH)).default;

// ── kernel falso: responde /hook/context y /hook/ack por el UDS ─────────────
const requests = [];
const server = http.createServer((req, res) => {
	let body = "";
	req.on("data", (chunk) => (body += chunk));
	req.on("end", () => {
		if (req.url === "/hook/context") {
			const payload = JSON.parse(body || "{}");
			requests.push(payload);
			const conIdentidad = payload.need === "full";
			res.writeHead(200, { "content-type": "application/json" });
			res.end(
				JSON.stringify({
					delivery_id: `d${requests.length}`,
					generation: 1,
					blocks: conIdentidad
						? [
								{
									kind: "identity",
									origin: "kernel",
									trusted: true,
									text: "<BUNKER_CONTEXT>Aleth</BUNKER_CONTEXT>",
								},
							]
						: [
								{
									kind: "telemetry",
									origin: "telemetry",
									trusted: true,
									text: "- Ahora: 12:00 (mié)",
								},
							],
					hint: "none",
				}),
			);
			return;
		}
		res.writeHead(200, { "content-type": "application/json" });
		res.end(JSON.stringify({ ok: true }));
	});
});
await new Promise((resolve) => server.listen(process.env.SOCKET, resolve));

// ── ctx del arnés v2: hooks capturados + stream de eventos controlable ─────
const hooks = {};
const events = [];
const waiters = [];
const push = (event) => {
	if (waiters.length) waiters.shift()(event);
	else events.push(event);
};
const ctx = {
	session: { hook: async (name, fn) => void (hooks[name] = fn) },
	tool: { hook: async (name, fn) => void (hooks[name] = fn) },
	event: {
		subscribe: async function* () {
			for (;;) {
				const event = events.length
					? events.shift()
					: await new Promise((resolve) => waiters.push(resolve));
				yield event;
			}
		},
	},
};

const cleanup = await plugin.setup(ctx);
const tick = () => new Promise((resolve) => setTimeout(resolve, 25));
const contexto = (sid) => {
	const system = [];
	hooks.context({ sessionID: sid, system });
	return system.map((part) => part.text).join("\n\n");
};
const turno = async (texto) => {
	await hooks.prompt({ sessionID: "s1", prompt: { text: texto } });
	return contexto("s1");
};

const contexts = [];
contexts.push(await turno("uno")); // arranque: full
contexts.push(await turno("dos")); // ya con identidad: light
push({ type: "session.compaction.ended", data: { sessionID: "s1" } });
await tick();
contexts.push(await turno("tres")); // tras compactar: full otra vez
contexts.push(await turno("cuatro")); // y vuelve a light
push({ type: "session.compacted", properties: { sessionID: "s1" } });
await tick();
contexts.push(await turno("cinco")); // forma v1 del evento: full

await cleanup();
await new Promise((resolve) => server.close(resolve));
console.log(JSON.stringify({ requests, contexts }));
"""


def _run(tmp_path: Path) -> dict:
	harness = tmp_path / "harness.mjs"
	harness.write_text(_HARNESS, encoding="utf-8")
	socket = str(tmp_path / "mcp.sock")
	res = _RT.run(
		str(harness),
		capture_output=True,
		text=True,
		env={
			**os.environ,
			"PLUGIN_PATH": str(SEED),
			"SOCKET": socket,
			"REDPILL_MCP_SOCKET": socket,
			"REDPILL_HARNESS_MODE": "auto",
		},
		timeout=60,
	)
	assert res.returncode == 0, f"{_RT.label} falló:\n{res.stdout}\n{res.stderr}"
	return json.loads(res.stdout.strip().splitlines()[-1])


@_runtime
def test_la_identidad_vuelve_tras_compactar():
	with tempfile.TemporaryDirectory(prefix="opencode-harness-") as tmp:
		out = _run(Path(tmp))

	pedidos = [(r["need"], r["reason"]) for r in out["requests"]]
	assert pedidos == [
		("full", "session_start"),
		("light", "kernel_trigger"),
		("full", "compaction"),  # session.compaction.ended (v2)
		("light", "kernel_trigger"),
		("full", "compaction"),  # session.compacted (v1)
	], pedidos

	textos = out["contexts"]
	assert "BUNKER_CONTEXT" in textos[0]
	assert "BUNKER_CONTEXT" not in textos[1], "un turno normal no repite 6,9k de identidad"
	assert "BUNKER_CONTEXT" in textos[2], "la compactación borra la identidad: debe volver"
	assert "BUNKER_CONTEXT" not in textos[3], "no puede quedarse pidiendo full para siempre"
	assert "BUNKER_CONTEXT" in textos[4]


@_runtime
def test_el_seed_documenta_la_compactacion():
	"""El contrato vive en el propio artefacto; si se borra, el test lo nota."""
	src = SEED.read_text(encoding="utf-8")
	assert "session.compaction.ended" in src
	assert "recompacted" in src
