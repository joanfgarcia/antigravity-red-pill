/**
 * Red Pill Local Catalog — extensión de Pi que consume el catálogo estándar del
 * router local (`GET /v1/model-catalog`, esquema `redpill.local-catalog/v1`).
 *
 * Registra dinámicamente el provider `local-router` con todos los modelos del
 * catálogo (contextWindow, maxTokens, input, reasoning/thinkingLevelMap,
 * compat openai, coste cero). El operador ya no mantiene los modelos locales a
 * mano en `~/.pi/agent/models.json`: el catálogo del router manda.
 *
 * Si el router no responde al arrancar se usa la última caché compartida
 * (`~/.cache/red-pill/local-catalog.json`); `refreshModels` vuelve a pedir el
 * catálogo vivo cuando Pi refresca modelos.
 *
 * En un sandbox sin acceso al loopback del host (Dokimé/Titanium), el puente
 * `local-router:8080` se inyecta con `REDPILL_LOCAL_CATALOG_URL` y
 * `REDPILL_LOCAL_PROVIDER_BASE_URL` (el catálogo publica `base_url` del host).
 */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { readFileSync, writeFileSync, mkdirSync, renameSync } from "node:fs";
import { dirname, join } from "node:path";
import { homedir } from "node:os";

const PROVIDER = process.env.REDPILL_LOCAL_PROVIDER || "local-router";
const CATALOG_URL =
	process.env.REDPILL_LOCAL_CATALOG_URL || "http://127.0.0.1:8780/v1/model-catalog";
// Override del baseUrl del provider para sandboxes que alcanzan el router por
// un puente (p. ej. `http://local-router:8080/v1`); si no, manda el del catálogo.
const PROVIDER_BASE_URL = process.env.REDPILL_LOCAL_PROVIDER_BASE_URL || "";
const CACHE_DIR = process.env.XDG_CACHE_HOME
	? join(process.env.XDG_CACHE_HOME, "red-pill")
	: join(homedir(), ".cache", "red-pill");
const CACHE_PATH =
	process.env.REDPILL_LOCAL_CATALOG_CACHE || join(CACHE_DIR, "local-catalog.json");
const FETCH_TIMEOUT_MS = Number(process.env.REDPILL_LOCAL_CATALOG_TIMEOUT_MS ?? 2000);

const TAG = "[redpill-local-catalog]";
const log = (...a: any[]) => {
	try {
		console.log(TAG, ...a);
	} catch (_) {}
};

const readJson = (path: string): any | null => {
	try {
		return JSON.parse(readFileSync(path, "utf8"));
	} catch (_) {
		return null;
	}
};

const writeJsonAtomic = (path: string, value: any): void => {
	mkdirSync(dirname(path), { recursive: true });
	const tmp = join(dirname(path), `.${path.split("/").pop()}.${process.pid}.tmp`);
	writeFileSync(tmp, JSON.stringify(value, null, 2) + "\n", { mode: 0o600 });
	renameSync(tmp, path);
};

type Catalog = {
	schema: string;
	provider: { id?: string; name?: string; base_url?: string; api?: string; api_key?: string };
	models: any[];
};

function loadCache(): { fetched_at: number; catalog: Catalog } | null {
	const c = readJson(CACHE_PATH);
	if (!c || !c.catalog || !Array.isArray(c.catalog.models)) return null;
	return c;
}

function writeCache(catalog: Catalog, url: string): void {
	writeJsonAtomic(CACHE_PATH, { fetched_at: Date.now(), url, catalog });
}

async function fetchCatalog(url: string, signal?: AbortSignal): Promise<Catalog> {
	const timeout = AbortSignal.timeout(FETCH_TIMEOUT_MS);
	const effective = signal ? (typeof AbortSignal.any === "function" ? AbortSignal.any([signal, timeout]) : timeout) : timeout;
	const r = await fetch(url, { headers: { accept: "application/json" }, signal: effective });
	if (!r.ok) throw new Error("GET model-catalog -> HTTP " + r.status);
	const body = (await r.json()) as Catalog;
	if (!body || typeof body.schema !== "string" || !body.schema.startsWith("redpill.local-catalog/")) {
		throw new Error("catálogo con schema desconocido");
	}
	if (!Array.isArray(body.models)) throw new Error("catálogo sin models");
	return body;
}

// ── catálogo estándar -> ProviderModelConfig de Pi ─────────────────────────

const CANONICAL_LEVELS = ["off", "low", "medium", "high", "xhigh", "max"] as const;

function normalizeThinkingLevels(raw: any): Record<string, string | null> | undefined {
	if (!raw || typeof raw !== "object") return undefined;
	const out: Record<string, string | null> = {};
	for (const level of CANONICAL_LEVELS) {
		const value = raw[level];
		out[level] = typeof value === "string" && value ? value : null;
	}
	return out;
}

export function toPiModel(m: any): any {
	const caps = m.capabilities ?? {};
	const reasoning = m.reasoning ?? {};
	const cost = m.cost ?? {};
	const inputRaw = Array.isArray(m.input) ? m.input : ["text"];
	const input = inputRaw.filter((x: unknown) => x === "text" || x === "image");
	const model: any = {
		type: "chat",
		id: String(m.id),
		name: String(m.name || m.id),
		reasoning: Boolean(reasoning.supported ?? caps.reasoning),
		input: input.length ? input : ["text"],
		cost: {
			input: Number(cost.input) || 0,
			output: Number(cost.output) || 0,
			cacheRead: Number(cost.cache_read) || 0,
			cacheWrite: Number(cost.cache_write) || 0,
		},
		contextWindow: Number(m.context_window) || 131072,
		maxTokens: Number(m.max_output_tokens) || 8192,
	};
	if (model.reasoning) {
		const levels = normalizeThinkingLevels(reasoning.thinking_levels);
		if (levels) model.thinkingLevelMap = levels;
		model.compat = {
			supportsReasoningEffort: true,
			thinkingFormat: "openai",
		};
	}
	return model;
}

function toPiModels(catalog: Catalog): any[] {
	return (catalog.models ?? []).map(toPiModel);
}

function registerFromCatalog(pi: ExtensionAPI, catalog: Catalog, url: string): void {
	const provider = catalog.provider ?? {};
	const baseUrl = String(PROVIDER_BASE_URL || provider.base_url || "");
	if (!baseUrl) {
		log("catálogo sin provider.base_url: no se registra el provider");
		return;
	}
	const models = toPiModels(catalog);
	if (!models.length) {
		log("catálogo sin modelos: no se registra el provider");
		return;
	}
	pi.registerProvider(PROVIDER as any, {
		name: String(provider.name || "Local · Router"),
		baseUrl,
		apiKey: String(provider.api_key || "local"),
		api: String(provider.api || "openai-completions") as any,
		models,
		async refreshModels(context: any) {
			try {
				const fresh = await fetchCatalog(url, context?.signal);
				writeCache(fresh, url);
				return toPiModels(fresh);
			} catch (e) {
				// Si Pi canceló el refresco (signal abortado), conservar el catálogo
				// vivo sin ruido; si falló de verdad, caer a la caché compartida.
				if (context?.signal?.aborted || (e as any)?.name === "AbortError") return models;
				log("refresco fallido: " + String((e as any)?.message ?? e));
				const cached = loadCache();
				return cached ? toPiModels(cached.catalog) : models;
			}
		},
	});
	log("provider '" + PROVIDER + "' registrado con " + models.length + " modelo(s) desde " + baseUrl);
}

function attachSessionHeader(pi: ExtensionAPI): void {
	try {
		pi.on("before_provider_headers", (event: any, ctx: any) => {
			try {
				const model = ctx?.model;
				if (model?.provider && model.provider !== PROVIDER) return;
				const sid = ctx?.sessionManager?.getSessionId?.();
				if (sid && event?.headers && typeof event.headers === "object") {
					event.headers["X-RedPill-Session-Id"] = "pi:" + sid;
				}
			} catch (_) {}
		});
	} catch (_) {}
}

export default async function (pi: ExtensionAPI) {
	attachSessionHeader(pi);
	const cache = loadCache();
	let catalog: Catalog | null = cache?.catalog ?? null;
	try {
		const fresh = await fetchCatalog(CATALOG_URL);
		writeCache(fresh, CATALOG_URL);
		catalog = fresh;
	} catch (e) {
		if (cache) {
			log("router sin respuesta: se sirve caché de " + cache.catalog.models.length + " modelo(s)");
		} else {
			log("router sin respuesta y sin caché: provider no registrado (" + String((e as any)?.message ?? e) + ")");
		}
	}
	if (!catalog) return;
	registerFromCatalog(pi, catalog, CATALOG_URL);
}
