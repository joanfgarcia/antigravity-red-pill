"""Conducta de la extensión Pi `redpill-local-catalog.ts`.

Ejercita la extensión REAL con un catálogo estándar servido por un HTTP local
falso y un `pi` falso: verifica que registra el provider `local-router` con los
campos que Pi necesita (`contextWindow`, `maxTokens`, `reasoning`,
`thinkingLevelMap`, `compat`, `cost`, `input`), `refreshModels`, y el fallback a
la caché compartida cuando el router no responde.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from red_pill.local_catalog import build_local_catalog
from tests._js_runtime import find_js_runtime, needs_js_runtime

REPO_ROOT = Path(__file__).resolve().parents[1]
EXT = REPO_ROOT / "seeds" / "pi" / "extensions" / "redpill-local-catalog.ts"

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
let requests = 0;
const server = http.createServer((req, res) => {
	if (req.url === "/v1/model-catalog") {
		requests++;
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

const mod = await import(process.env.EXT_PATH);
const registered = [];
const pi = {
	registerProvider(id, config) {
		registered.push({ id, config });
	},
};
await mod.default(pi);

const first = registered[0];
const refreshed = first ? await first.config.refreshModels({}) : null;
await new Promise((resolve) => server.close(resolve));
console.log(
	JSON.stringify({
		count: registered.length,
		id: first?.id,
		name: first?.config?.name,
		baseUrl: first?.config?.baseUrl,
		api: first?.config?.api,
		apiKey: first?.config?.apiKey,
		models: first?.config?.models,
		refreshed_count: refreshed?.length ?? null,
		requests,
		cache_exists: Boolean(JSON.parse(readFileSync(process.env.REDPILL_LOCAL_CATALOG_CACHE, "utf8")).catalog),
	}),
);
"""

_HARNESS_CACHE = r"""
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";

mkdirSync(dirname(process.env.REDPILL_LOCAL_CATALOG_CACHE), { recursive: true });
writeFileSync(
	process.env.REDPILL_LOCAL_CATALOG_CACHE,
	JSON.stringify({ fetched_at: Date.now(), url: "cache", catalog: JSON.parse(readFileSync(process.env.FIXTURE_PATH, "utf8")) }),
);
process.env.REDPILL_LOCAL_CATALOG_URL = "http://127.0.0.1:1/v1/model-catalog";
process.env.REDPILL_LOCAL_CATALOG_TIMEOUT_MS = "150";

const mod = await import(process.env.EXT_PATH);
const registered = [];
await mod.default({ registerProvider(id, config) { registered.push({ id, config }); } });
console.log(
	JSON.stringify({
		count: registered.length,
		id: registered[0]?.id,
		models: (registered[0]?.config?.models ?? []).map((m) => m.id),
	}),
);
"""

_HARNESS_DOWN = r"""
process.env.REDPILL_LOCAL_CATALOG_URL = "http://127.0.0.1:1/v1/model-catalog";
process.env.REDPILL_LOCAL_CATALOG_TIMEOUT_MS = "100";
const mod = await import(process.env.EXT_PATH);
const registered = [];
await mod.default({ registerProvider(id, config) { registered.push({ id, config }); } });
console.log(JSON.stringify({ count: registered.length }));
"""

_HARNESS_OVERRIDE = r"""
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";

mkdirSync(dirname(process.env.REDPILL_LOCAL_CATALOG_CACHE), { recursive: true });
writeFileSync(
	process.env.REDPILL_LOCAL_CATALOG_CACHE,
	JSON.stringify({ fetched_at: Date.now(), url: "cache", catalog: JSON.parse(readFileSync(process.env.FIXTURE_PATH, "utf8")) }),
);
process.env.REDPILL_LOCAL_CATALOG_URL = "http://127.0.0.1:1/v1/model-catalog";
process.env.REDPILL_LOCAL_CATALOG_TIMEOUT_MS = "100";
process.env.REDPILL_LOCAL_PROVIDER_BASE_URL = "http://local-router:8080/v1";

const mod = await import(process.env.EXT_PATH);
const registered = [];
await mod.default({ registerProvider(id, config) { registered.push({ id, config }); } });
console.log(
	JSON.stringify({
		count: registered.length,
		baseUrl: registered[0]?.config?.baseUrl,
		models: (registered[0]?.config?.models ?? []).map((m) => m.id),
	}),
);
"""


def _run(tmp_path: Path, harness_src: str, extra_env: dict | None = None) -> dict:
	fixture = tmp_path / "catalog.json"
	fixture.write_text(json.dumps(build_local_catalog(_CFG)), encoding="utf-8")
	harness = tmp_path / "harness.mjs"
	harness.write_text(harness_src, encoding="utf-8")
	res = _RT.run(
		str(harness),
		capture_output=True,
		text=True,
		env={
			**os.environ,
			"EXT_PATH": str(EXT),
			"FIXTURE_PATH": str(fixture),
			"REDPILL_LOCAL_CATALOG_CACHE": str(tmp_path / "cache.json"),
			**(extra_env or {}),
		},
		timeout=60,
	)
	assert res.returncode == 0, f"{_RT.label} falló:\n{res.stdout}\n{res.stderr}"
	return json.loads(res.stdout.strip().splitlines()[-1])


@_runtime
def test_extension_registra_provider_con_catalogo():
	with tempfile.TemporaryDirectory(prefix="pi-local-catalog-") as tmp:
		out = _run(Path(tmp), _HARNESS_ONLINE)

	assert out["count"] == 1
	assert out["id"] == "local-router"
	assert out["name"] == "PolyStrata local (router)"
	assert out["baseUrl"] == "http://127.0.0.1:8780/v1"
	assert out["api"] == "openai-completions"
	assert out["apiKey"] == "local"
	assert [m["id"] for m in out["models"]] == ["qwen4", "qwen4-32k"]

	m = out["models"][0]
	assert m["name"] == "Qwen4 35B-A3B · IQ2_XS"
	assert m["reasoning"] is True
	assert m["input"] == ["text"]
	assert m["cost"] == {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}
	assert m["contextWindow"] == 262144
	assert m["maxTokens"] == 16384
	assert m["thinkingLevelMap"] == {
		"off": "off",
		"low": "low",
		"medium": "high",
		"high": "high",
		"xhigh": "xhigh",
		"max": None,
	}
	assert m["compat"] == {"supportsReasoningEffort": True, "thinkingFormat": "openai"}
	assert out["models"][1]["contextWindow"] == 32768
	assert out["refreshed_count"] == 2
	assert out["requests"] >= 2
	assert out["cache_exists"] is True


@_runtime
def test_extension_sirve_cache_si_router_caido():
	with tempfile.TemporaryDirectory(prefix="pi-local-catalog-cache-") as tmp:
		out = _run(Path(tmp), _HARNESS_CACHE)

	assert out["count"] == 1
	assert out["id"] == "local-router"
	assert out["models"] == ["qwen4", "qwen4-32k"]


@_runtime
def test_extension_base_url_override_para_puente():
	with tempfile.TemporaryDirectory(prefix="pi-local-catalog-override-") as tmp:
		out = _run(Path(tmp), _HARNESS_OVERRIDE)

	assert out["count"] == 1
	assert out["baseUrl"] == "http://local-router:8080/v1"
	assert out["models"] == ["qwen4", "qwen4-32k"]


@_runtime
def test_extension_sin_router_ni_cache_no_registra_nada():
	with tempfile.TemporaryDirectory(prefix="pi-local-catalog-down-") as tmp:
		out = _run(Path(tmp), _HARNESS_DOWN)

	assert out["count"] == 0


_HARNESS_SESSION = r"""
import { mkdirSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";

mkdirSync(dirname(process.env.REDPILL_LOCAL_CATALOG_CACHE), { recursive: true });
process.env.REDPILL_LOCAL_CATALOG_URL = "http://127.0.0.1:1/v1/model-catalog";
process.env.REDPILL_LOCAL_CATALOG_TIMEOUT_MS = "100";

const mod = await import(process.env.EXT_PATH);
const handlers = new Map();
const pi = {
	registerProvider() {},
	on(name, handler) {
		const list = handlers.get(name) ?? [];
		list.push(handler);
		handlers.set(name, list);
	},
};
await mod.default(pi);
const headers = {};
const ctx = {
	model: { provider: "local-router" },
	sessionManager: { getSessionId: () => "sess_pi_1" },
};
for (const h of handlers.get("before_provider_headers") ?? []) {
	await h({ type: "before_provider_headers", headers }, ctx);
}
const other = { "x-test": "1" };
for (const h of handlers.get("before_provider_headers") ?? []) {
	await h(
		{ type: "before_provider_headers", headers: other },
		{ model: { provider: "openrouter" }, sessionManager: { getSessionId: () => "sess_other" } },
	);
}
console.log(JSON.stringify({ headers, other }));
"""


@_runtime
def test_extension_propaga_session_id_por_cabecera():
	with tempfile.TemporaryDirectory(prefix="pi-session-header-") as tmp:
		out = _run(Path(tmp), _HARNESS_SESSION)

	assert out["headers"]["X-RedPill-Session-Id"] == "pi:sess_pi_1"
	assert "X-RedPill-Session-Id" not in out["other"]
