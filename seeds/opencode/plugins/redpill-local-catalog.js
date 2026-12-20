/**
 * Red Pill Local Catalog — plugin de OpenCode que consume el catálogo estándar
 * del router local (`GET /v1/model-catalog`, esquema `redpill.local-catalog/v1`).
 *
 * ── QUÉ PROBLEMA RESUELVE ─────────────────────────────────────────────────
 * Los providers de modelos locales se declaraban a mano en `opencode.jsonc`
 * (contexto, efforts, variantes…). Cuando el catálogo del router cambiaba, el
 * config quedaba desincronizado en silencio. Este plugin pide el catálogo
 * estándar y traduce cada modelo a `ModelV2Info` de OpenCode; el config solo
 * conserva el provider shell (`name`, `package`, `settings.baseURL`).
 *
 * ── MECÁNICA ──────────────────────────────────────────────────────────────
 * · `ctx.model.transform(draft)` (API v2 de OpenCode; también acepta el draft
 *   nuevo `ctx.catalog.transform` con `draft.model.update`) corre tras fusionar
 *   el config: los ids ya declarados por el Operador MANDAN y no se tocan.
 * · Los modelos del catálogo se insertan/actualizan por UPSERT.
 * · Si el router no responde en `startup_wait_ms`, se sirve la última caché
 *   compartida (`~/.cache/red-pill/local-catalog.json`) y se refresca para el
 *   siguiente arranque. Sin catálogo ni caché no se inyecta nada.
 *
 * ── CLI (este fichero es ejecutable) ──────────────────────────────────────
 *   node redpill-local-catalog.js --status
 *   node redpill-local-catalog.js --refresh
 *   node redpill-local-catalog.js --list
 */

import { readFileSync, writeFileSync, mkdirSync, renameSync, existsSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { homedir } from "node:os";
import { fileURLToPath } from "node:url";

export const PLUGIN_ID = "redpill-local-catalog";
export const PROVIDER = process.env.REDPILL_LOCAL_PROVIDER || "local-router";
export const CATALOG_URL =
	process.env.REDPILL_LOCAL_CATALOG_URL || "http://127.0.0.1:8780/v1/model-catalog";

const CACHE_DIR = process.env.XDG_CACHE_HOME
	? join(process.env.XDG_CACHE_HOME, "red-pill")
	: join(homedir(), ".cache", "red-pill");
export const CACHE_PATH =
	process.env.REDPILL_LOCAL_CATALOG_CACHE || join(CACHE_DIR, "local-catalog.json");
const STARTUP_WAIT_MS = Number(process.env.REDPILL_LOCAL_CATALOG_WAIT_MS ?? 1500);
const FETCH_TIMEOUT_MS = Number(process.env.REDPILL_LOCAL_CATALOG_TIMEOUT_MS ?? 2000);

const TAG = "[redpill-local-catalog]";
const log = (...a) => {
	try {
		console.log(TAG, ...a);
	} catch (_) {}
};

const readJson = (path) => {
	try {
		return JSON.parse(readFileSync(path, "utf8"));
	} catch (_) {
		return null;
	}
};

const writeJsonAtomic = (path, value) => {
	mkdirSync(dirname(path), { recursive: true });
	const tmp = join(dirname(path), `.${path.split("/").pop()}.${process.pid}.tmp`);
	writeFileSync(tmp, JSON.stringify(value, null, 2) + "\n", { mode: 0o600 });
	renameSync(tmp, path);
};

// ── red + caché compartida ─────────────────────────────────────────────────

export async function fetchCatalog(url = CATALOG_URL, timeoutMs = FETCH_TIMEOUT_MS) {
	const r = await fetch(url, {
		headers: { accept: "application/json" },
		signal: AbortSignal.timeout(timeoutMs),
	});
	if (!r.ok) throw new Error("GET model-catalog -> HTTP " + r.status);
	const body = await r.json();
	if (!body || typeof body.schema !== "string" || !body.schema.startsWith("redpill.local-catalog/")) {
		throw new Error("catálogo con schema desconocido");
	}
	if (!Array.isArray(body.models)) throw new Error("catálogo sin models");
	return body;
}

export function loadCache() {
	const c = readJson(CACHE_PATH);
	if (!c || !c.catalog || !Array.isArray(c.catalog.models)) return null;
	return c;
}

export function writeCache(catalog, url = CATALOG_URL) {
	const entry = { fetched_at: Date.now(), url, catalog };
	writeJsonAtomic(CACHE_PATH, entry);
	return entry;
}

export async function refresh(opts = {}) {
	const url = opts.url ?? CATALOG_URL;
	try {
		const catalog = await fetchCatalog(url, opts.timeout_ms);
		writeCache(catalog, url);
		log("catálogo actualizado: " + catalog.models.length + " modelo(s) desde " + url);
		return { ok: true, catalog, error: null };
	} catch (e) {
		const error = String(e?.message ?? e);
		const cache = loadCache();
		log("refresco fallido: " + error);
		return { ok: false, catalog: cache?.catalog ?? null, error };
	}
}

// ── traducción catálogo estándar -> ModelV2Info de OpenCode ────────────────

export function toOpenCodeModel(m) {
	const caps = m.capabilities ?? {};
	const input = (m.input ?? ["text"]).filter((x) => x === "text" || x === "image");
	const output = (m.output ?? ["text"]).filter((x) => x === "text" || x === "image");
	const cost = m.cost ?? {};
	const reasoning = m.reasoning ?? {};
	const efforts = Array.isArray(reasoning.efforts) ? reasoning.efforts : [];
	const capabilities = {
		tools: Boolean(caps.tools),
		input: input.length ? input : ["text"],
		output: output.length ? output : ["text"],
		temperature: caps.temperature !== false,
	};
	if (reasoning.supported) capabilities.reasoning = { supported: true };
	return {
		id: m.id,
		name: m.name || m.id,
		capabilities,
		limit: {
			context: Number(m.context_window) || 131072,
			output: Number(m.max_output_tokens) || 8192,
		},
		variants: efforts.map((e) => ({
			id: String(e.id),
			settings: { reasoningEffort: String(e.value ?? e.id) },
		})),
		cost: [
			{
				input: Number(cost.input) || 0,
				output: Number(cost.output) || 0,
				cache: {
					read: Number(cost.cache_read) || 0,
					write: Number(cost.cache_write) || 0,
				},
			},
		],
		status: "active",
		enabled: true,
		time: { released: 0 },
	};
}

// ── inyección en el catálogo de OpenCode ───────────────────────────────────

function declaredIds(draft, provider) {
	try {
		if (typeof draft?.list === "function") {
			return new Set(Array.from(draft.list(provider) ?? []).map((m) => m?.id ?? m));
		}
		if (typeof draft?.provider?.get === "function") {
			const rec = draft.provider.get(provider);
			const models = rec?.models;
			if (models instanceof Map) return new Set(models.keys());
			if (models && typeof models === "object") return new Set(Object.keys(models));
		}
	} catch (_) {}
	return new Set();
}

function modelUpdater(draft) {
	if (typeof draft?.update === "function") {
		return (provider, id, fn) => draft.update(provider, id, fn);
	}
	if (typeof draft?.model?.update === "function") {
		return (provider, id, fn) => draft.model.update(provider, id, fn);
	}
	return null;
}

/**
 * Inserta/actualiza los modelos del catálogo en el draft. Los ids ya
 * declarados en el config se respetan (el Operador manda). Devuelve recuentos.
 */
export function injectModels(draft, catalog, provider = PROVIDER) {
	const update = modelUpdater(draft);
	if (!update) return { added: 0, kept: 0, failed: 0 };
	const declared = declaredIds(draft, provider);
	let added = 0;
	let kept = 0;
	let failed = 0;
	for (const std of catalog?.models ?? []) {
		if (!std?.id) continue;
		if (declared.has(std.id)) {
			kept++;
			continue;
		}
		const oc = toOpenCodeModel(std);
		try {
			update(provider, oc.id, (live) => {
				live.name = oc.name;
				live.capabilities = oc.capabilities;
				live.limit = oc.limit;
				live.variants = oc.variants;
				live.cost = oc.cost;
				live.status = oc.status;
				live.enabled = oc.enabled;
				live.time = oc.time;
			});
			added++;
		} catch (_) {
			failed++;
		}
	}
	return { added, kept, failed };
}

// ── el plugin ──────────────────────────────────────────────────────────────

export default {
	id: PLUGIN_ID,

	async setup(ctx) {
		const transform =
			typeof ctx?.model?.transform === "function"
				? ctx.model.transform.bind(ctx.model)
				: typeof ctx?.catalog?.transform === "function"
					? ctx.catalog.transform.bind(ctx.catalog)
					: null;
		if (!transform) {
			log("API de plugin incompatible (sin model/catalog.transform): plugin inactivo");
			return;
		}
		// Sesión por petición para el freeze de KV del router (RFC-S04 F1):
		// `session.hook("model.request")` permite mutar las cabeceras antes de
		// enviar la petición al provider. Solo afecta al provider local-router.
		if (typeof ctx?.session?.hook === "function") {
			try {
				await ctx.session.hook(
					"model.request",
					(event) => {
						try {
							const sid = event?.sessionID;
							if (!sid || !event?.headers || typeof event.headers !== "object") return;
							event.headers["X-RedPill-Session-Id"] = "opencode:" + sid;
						} catch (_) {}
					},
					{ providerID: PROVIDER },
				);
			} catch (e) {
				log("no se pudo registrar la cabecera de sesión: " + String(e?.message ?? e));
			}
		}
		const cache = loadCache();
		let catalog = cache?.catalog ?? null;
		const inflight = refresh({});
		const wait = Math.max(0, Number(STARTUP_WAIT_MS) || 0);
		const winner = await Promise.race([
			inflight.then((r) => ({ fromNet: true, r })),
			wait
				? new Promise((res) => setTimeout(() => res({ fromNet: false }), wait))
				: Promise.resolve({ fromNet: false }),
		]);
		if (winner.fromNet && winner.r?.ok && winner.r.catalog) {
			catalog = winner.r.catalog;
		} else if (winner.fromNet && winner.r?.catalog) {
			catalog = winner.r.catalog;
		} else if (cache) {
			log("router sin respuesta: se sirve caché de " + cache.catalog.models.length + " modelo(s)");
		}
		if (!catalog || !catalog.models?.length) {
			log("sin catálogo disponible: no se inyecta nada");
			return;
		}
		await transform((draft) => {
			const stats = injectModels(draft, catalog, PROVIDER);
			log(
				"catálogo: +" +
					stats.added +
					" auto (" +
					stats.kept +
					" declarados en config, " +
					stats.failed +
					" fallidos) de " +
					catalog.models.length,
			);
		});
	},
};

// ── modo CLI ──────────────────────────────────────────────────────────────

const isCli = (() => {
	try {
		return !!process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url);
	} catch (_) {
		return false;
	}
})();

if (isCli) {
	const flag = process.argv.slice(2).find((a) => a.startsWith("--")) ?? "--status";
	const show = (o) => console.log(JSON.stringify(o, null, 2));
	if (flag === "--status") {
		const c = loadCache();
		show({
			catalog_url: CATALOG_URL,
			cache_path: CACHE_PATH,
			cache_exists: existsSync(CACHE_PATH),
			fetched_hace_s: c ? Math.round((Date.now() - c.fetched_at) / 1000) : null,
			modelos: c?.catalog?.models?.length ?? 0,
			schema: c?.catalog?.schema ?? null,
		});
	} else if (flag === "--list") {
		const c = loadCache();
		if (!c) {
			console.log("sin caché; ejecuta --refresh primero");
			process.exit(1);
		}
		for (const m of c.catalog.models) {
			const effs = (m.reasoning?.efforts ?? []).map((e) => e.id).join("/") || "-";
			console.log(
				String(m.id).padEnd(46) +
					" ctx=" +
					m.context_window +
					" out=" +
					m.max_output_tokens +
					" efforts=" +
					effs +
					" medido=" +
					JSON.stringify(m.measured ?? {}),
			);
		}
	} else {
		const r = await refresh({});
		if (!r.ok) {
			console.error("falló: " + r.error);
			process.exit(1);
		}
		console.log(r.catalog.models.length + " modelos en catálogo (" + r.catalog.models[0]?.id + ", …)");
	}
}
