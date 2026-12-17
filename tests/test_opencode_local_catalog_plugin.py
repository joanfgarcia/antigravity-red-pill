"""Conducta del plugin OpenCode `redpill-local-catalog.js`.

Ejercita el plugin REAL con un catálogo estándar servido por un HTTP local falso
y un draft de OpenCode falso: verifica el mapeo a `ModelV2Info` (limit,
capabilities, variants/efforts, coste), que los ids declarados en el config no
se pisan, la compatibilidad con el draft nuevo (`draft.model.update`) y el
fallback a la caché compartida cuando el router no responde.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from red_pill.local_catalog import build_local_catalog
from tests._js_runtime import find_js_runtime, needs_js_runtime

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN = REPO_ROOT / "seeds" / "opencode" / "plugins" / "redpill-local-catalog.js"

# El plugin solo usa APIs de Node (fs/path/os/url/fetch): no necesita bun:sqlite.
_RT = find_js_runtime(require_bun_sqlite=False)
_runtime = needs_js_runtime(require_bun_sqlite=False)

_CFG = {
	"listen": {"host": "127.0.0.1", "port": 8780},
	"default_model": "qwen4",
	"models": {
		"qwen4": {
			"unit": "polystrata-qwen4.service",
			"port": 8080,
			"context": 262144,
			"display_name": "Qwen4 35B-A3B · IQ2_XS",
			"model_name": "qwen4-backend",
			"card": {
				"max_output": 16384,
				"capabilities": {"tools": True, "vision": False, "reasoning": True},
				"effort": {"values": ["off", "low", "high", "xhigh"], "default": "high"},
				"flavor": {"context": 262144, "kv": "basinkv", "measured": {"decode_tps": 93.6}},
			},
		},
		"qwen4-32k": {
			"unit": "polystrata-qwen4-32k.service",
			"port": 8083,
			"context": 32768,
			"display_name": "Qwen4 · 32K",
			"model_name": "qwen4-backend",
			"card": {
				"max_output": 16384,
				"capabilities": {"tools": True, "vision": False, "reasoning": True},
				"effort": {"values": ["off", "low", "high", "xhigh"], "default": "high"},
			},
		},
	},
}

_HARNESS_ONLINE = r"""
import http from "node:http";
import { readFileSync } from "node:fs";

const fixture = JSON.parse(readFileSync(process.env.FIXTURE_PATH, "utf8"));
const server = http.createServer((req, res) => {
	if (req.url === "/v1/model-catalog") {
		res.writeHead(200, { "content-type": "application/json" });
		res.end(JSON.stringify(fixture));
		return;
	}
	res.writeHead(404);
	res.end("no");
});
await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
const port = server.address().port;
process.env.REDPILL_LOCAL_CATALOG_URL = `http://127.0.0.1:${port}/v1/model-catalog`;

const mod = await import(process.env.PLUGIN_PATH);
const plugin = mod.default;

// ── draft viejo (ctx.model.transform): respeta id declarado ─────────────────
const store = new Map([["qwen4-32k", { id: "qwen4-32k", name: "Mi nombre a mano" }]]);
const oldDraft = {
	list(provider) {
		return provider === "local-router" ? Array.from(store.values()) : [];
	},
	update(provider, id, fn) {
		if (provider !== "local-router") throw new Error("provider inesperado: " + provider);
		const live = store.get(id) ?? { id };
		fn(live);
		store.set(id, live);
	},
};
let hidden = false;
await plugin.setup({
	model: {
		async transform(cb) {
			hidden = true;
			await cb(oldDraft);
		},
	},
});

// ── draft nuevo (ctx.catalog.transform + draft.model.update) ────────────────
const newStore = new Map();
const newDraft = {
	provider: {
		get(provider) {
			return provider === "local-router" ? { models: new Map() } : undefined;
		},
	},
	model: {
		update(provider, id, fn) {
			const live = newStore.get(id) ?? { id };
			fn(live);
			newStore.set(id, live);
		},
	},
};
await plugin.setup({
	catalog: {
		async transform(cb) {
			await cb(newDraft);
		},
	},
});

await new Promise((resolve) => server.close(resolve));
console.log(
	JSON.stringify({
		hidden,
		old: Object.fromEntries(store),
		newDraft: Object.fromEntries(newStore),
		cache_exists: Boolean(mod.loadCache()),
	}),
);
"""

_HARNESS_CACHE = r"""
import { writeFileSync, readFileSync } from "node:fs";
import { dirname } from "node:path";
import { mkdirSync } from "node:fs";

mkdirSync(dirname(process.env.REDPILL_LOCAL_CATALOG_CACHE), { recursive: true });
writeFileSync(
	process.env.REDPILL_LOCAL_CATALOG_CACHE,
	JSON.stringify({ fetched_at: Date.now(), url: "cache", catalog: JSON.parse(readFileSync(process.env.FIXTURE_PATH, "utf8")) }),
);
process.env.REDPILL_LOCAL_CATALOG_URL = "http://127.0.0.1:1/v1/model-catalog";
process.env.REDPILL_LOCAL_CATALOG_WAIT_MS = "100";

const plugin = (await import(process.env.PLUGIN_PATH)).default;
const store = new Map();
const draft = {
	update(provider, id, fn) {
		const live = store.get(id) ?? { id };
		fn(live);
		store.set(id, live);
	},
	list() {
		return [];
	},
};
await plugin.setup({ model: { transform: async (cb) => cb(draft) } });
console.log(JSON.stringify({ ids: Object.keys(Object.fromEntries(store)).sort() }));
"""


def _run_online(tmp_path: Path) -> dict:
	fixture = tmp_path / "catalog.json"
	fixture.write_text(json.dumps(build_local_catalog(_CFG)), encoding="utf-8")
	harness = tmp_path / "harness-online.mjs"
	harness.write_text(_HARNESS_ONLINE, encoding="utf-8")
	cache = tmp_path / "cache.json"
	res = _RT.run(
		str(harness),
		capture_output=True,
		text=True,
		env={
			**os.environ,
			"PLUGIN_PATH": str(PLUGIN),
			"FIXTURE_PATH": str(fixture),
			"REDPILL_LOCAL_CATALOG_CACHE": str(cache),
			"REDPILL_LOCAL_CATALOG_WAIT_MS": "1500",
		},
		timeout=60,
	)
	assert res.returncode == 0, f"{_RT.label} falló:\n{res.stdout}\n{res.stderr}"
	return json.loads(res.stdout.strip().splitlines()[-1])


def _run_cache(tmp_path: Path) -> dict:
	fixture = tmp_path / "catalog.json"
	fixture.write_text(json.dumps(build_local_catalog(_CFG)), encoding="utf-8")
	harness = tmp_path / "harness-cache.mjs"
	harness.write_text(_HARNESS_CACHE, encoding="utf-8")
	cache = tmp_path / "cache.json"
	res = _RT.run(
		str(harness),
		capture_output=True,
		text=True,
		env={
			**os.environ,
			"PLUGIN_PATH": str(PLUGIN),
			"FIXTURE_PATH": str(fixture),
			"REDPILL_LOCAL_CATALOG_CACHE": str(cache),
		},
		timeout=60,
	)
	assert res.returncode == 0, f"{_RT.label} falló:\n{res.stdout}\n{res.stderr}"
	return json.loads(res.stdout.strip().splitlines()[-1])


@_runtime
def test_plugin_inyecta_modelos_del_catalogo():
	with tempfile.TemporaryDirectory(prefix="opencode-local-catalog-") as tmp:
		out = _run_online(Path(tmp))

	assert out["hidden"] is True
	old = out["old"]
	assert set(old) == {"qwen4", "qwen4-32k"}
	m = old["qwen4"]
	assert m["name"] == "Qwen4 35B-A3B · IQ2_XS"
	assert m["limit"] == {"context": 262144, "output": 16384}
	assert m["capabilities"]["tools"] is True
	assert m["capabilities"]["input"] == ["text"]
	assert m["capabilities"]["output"] == ["text"]
	assert m["capabilities"]["reasoning"] == {"supported": True}
	assert m["capabilities"]["temperature"] is True
	assert m["variants"] == [
		{"id": "off", "settings": {"reasoningEffort": "off"}},
		{"id": "low", "settings": {"reasoningEffort": "low"}},
		{"id": "high", "settings": {"reasoningEffort": "high"}},
		{"id": "xhigh", "settings": {"reasoningEffort": "xhigh"}},
	]
	assert m["cost"] == [{"input": 0, "output": 0, "cache": {"read": 0, "write": 0}}]
	assert m["status"] == "active" and m["enabled"] is True

	# El id declarado a mano en el config NO se pisa.
	assert old["qwen4-32k"]["name"] == "Mi nombre a mano"
	assert "limit" not in old["qwen4-32k"]

	# Draft nuevo: mismos modelos vía draft.model.update.
	assert set(out["newDraft"]) == {"qwen4", "qwen4-32k"}
	assert out["newDraft"]["qwen4"]["limit"]["context"] == 262144
	assert out["cache_exists"] is True


@_runtime
def test_plugin_sirve_cache_si_router_caido():
	with tempfile.TemporaryDirectory(prefix="opencode-local-catalog-cache-") as tmp:
		out = _run_cache(Path(tmp))

	assert out["ids"] == ["qwen4", "qwen4-32k"]


_HARNESS_SESSION = r"""
import { mkdirSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";

mkdirSync(dirname(process.env.REDPILL_LOCAL_CATALOG_CACHE), { recursive: true });
process.env.REDPILL_LOCAL_CATALOG_URL = "http://127.0.0.1:1/v1/model-catalog";
process.env.REDPILL_LOCAL_CATALOG_WAIT_MS = "50";

const mod = await import(process.env.PLUGIN_PATH);
const plugin = mod.default;
const hooks = [];
await plugin.setup({
	model: { async transform(cb) { await cb({ list() { return []; }, update() {} }); } },
	session: {
		async hook(name, handler, opts) {
			hooks.push({ name, opts, handler });
		},
	},
});
const header = {};
const event = { sessionID: "ses_abc", headers: header, baseURL: "http://127.0.0.1:8780/v1" };
for (const h of hooks) {
	if (h.name === "model.request") await h.handler(event);
}
console.log(JSON.stringify({ names: hooks.map((h) => h.name), opts: hooks[0]?.opts, header }));
"""


@_runtime
def test_plugin_propaga_session_id_por_cabecera():
	with tempfile.TemporaryDirectory(prefix="opencode-session-header-") as tmp:
		harness = Path(tmp) / "harness-session.mjs"
		harness.write_text(_HARNESS_SESSION, encoding="utf-8")
		res = _RT.run(
			str(harness),
			capture_output=True,
			text=True,
			env={
				**os.environ,
				"PLUGIN_PATH": str(PLUGIN),
				"REDPILL_LOCAL_CATALOG_CACHE": str(Path(tmp) / "cache.json"),
			},
			timeout=60,
		)
		assert res.returncode == 0, f"{_RT.label} falló:\n{res.stdout}\n{res.stderr}"
		out = json.loads(res.stdout.strip().splitlines()[-1])

	assert out["names"] == ["model.request"]
	assert out["opts"] == {"providerID": "local-router"}
	assert out["header"]["X-RedPill-Session-Id"] == "opencode:ses_abc"
