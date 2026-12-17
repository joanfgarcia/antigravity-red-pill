"""Tests del guard de clientes del router local (S-06, LOCAL-ROUTER-CLIENTS).

Caso que lo motivó (2026-12-17): el provider `polystrata` de Pi apuntaba a
`http://127.0.0.1:8080/v1` (puerto de la unidad del modelo) en vez de al router
`http://127.0.0.1:8780/v1`; la unidad está disabled y solo la arranca el
router, así que Pi recibía ECONNREFUSED.
"""

from __future__ import annotations

import json

from red_pill.local_router_clients import (
	ClientProvider,
	discover_clients,
	find_drift,
	inspect_clients,
	strip_jsonc_comments,
)

CFG = {
	"listen": {"host": "127.0.0.1", "port": 8780},
	"default_model": "qwen4",
	"models": {
		"qwen4": {"unit": "polystrata-qwen4.service", "port": 8080, "model_name": "qwen4-real"},
		"qwen4-32k": {"unit": "polystrata-qwen4-32k.service", "port": 8083, "model_name": "qwen4-real"},
	},
}


def _client(provider="polystrata", url="http://127.0.0.1:8780/v1", models=("qwen4",), harness="pi"):
	return ClientProvider(harness, "/tmp/models.json", provider, url, tuple(models))


def test_provider_al_router_no_es_deriva():
	assert find_drift(CFG, [_client()]) == []
	assert find_drift(CFG, [_client(url="http://localhost:8780/v1")]) == []


def test_provider_a_puerto_de_modelo_con_id_del_catalogo_es_deriva():
	drift = find_drift(CFG, [_client(url="http://127.0.0.1:8080/v1")])
	assert len(drift) == 1
	d = drift[0]
	assert d["provider"] == "polystrata"
	assert d["base_url"] == "http://127.0.0.1:8080/v1"
	assert d["expected_url"] == "http://127.0.0.1:8780/v1"
	assert d["reason"] == "catalog_model"
	assert "qwen4" in d["models"]
	assert d["backend_models"] == ["qwen4"]


def test_puerto_de_modelo_sin_ids_conocidos_tambien_es_deriva():
	drift = find_drift(CFG, [_client(models=("alias-viejo",), url="http://127.0.0.1:8083/v1")])
	assert len(drift) == 1
	assert drift[0]["reason"] == "backend_port"
	assert drift[0]["backend_models"] == ["qwen4-32k"]


def test_id_del_catalogo_en_url_remota_es_deriva():
	drift = find_drift(CFG, [_client(url="http://192.0.2.10:9000/v1")])
	assert len(drift) == 1
	assert drift[0]["reason"] == "catalog_model"


def test_provider_ajeno_o_de_nube_se_ignora():
	ajeno = _client(provider="otro", url="http://127.0.0.1:8760/v1", models=("otro-modelo",))
	nube = _client(provider="openrouter", url="https://openrouter.ai/api/v1", models=("deepseek",))
	assert find_drift(CFG, [ajeno, nube]) == []


def test_model_name_tambien_cuenta_como_catalogo():
	# El servidor backend publica `qwen4-real`; si un provider usa ese id, es del catálogo.
	drift = find_drift(CFG, [_client(models=("qwen4-real",), url="http://127.0.0.1:8080/v1")])
	assert len(drift) == 1


def test_strip_jsonc_conserva_urls_en_strings():
	text = '// comentario\n{"$schema": "https://pi.dev/schemas/models.schema.json", /* b */ "x": 1}'
	assert "https://pi.dev/schemas/models.schema.json" in strip_jsonc_comments(text)
	assert json.loads(strip_jsonc_comments(text))["x"] == 1


def test_discover_clients_lee_pi_y_opencode(tmp_path):
	pi_dir = tmp_path / "pi"
	oc_dir = tmp_path / "opencode"
	pi_dir.mkdir()
	oc_dir.mkdir()
	pi_models = {
		"providers": {
			"polystrata": {
				"baseUrl": "http://127.0.0.1:8080/v1",
				"models": [{"id": "qwen4"}],
			},
			"nube": {
				"baseUrl": "https://api.example.com/v1",
				"models": [{"id": "cloud-model"}],
			},
		}
	}
	(pi_dir / "models.json").write_text(json.dumps(pi_models), encoding="utf-8")
	opencode_text = (
		"\t// comentario de jsonc con https://example.com\n"
		"\t{\n"
		'\t\t"providers": {\n'
		'\t\t\t"local-router": {\n'
		'\t\t\t\t"settings": {"baseURL": "http://127.0.0.1:8780/v1"},\n'
		'\t\t\t\t"models": {"qwen4": {}}\n'
		"\t\t\t}\n"
		"\t\t}\n"
		"\t}\n"
	)
	(oc_dir / "opencode.jsonc").write_text(opencode_text, encoding="utf-8")

	clients = discover_clients(
		[
			("opencode", oc_dir / "opencode.jsonc"),
			("pi", pi_dir / "models.json"),
		]
	)

	by_key = {(c.harness, c.provider): c for c in clients}
	assert by_key[("pi", "polystrata")].base_url == "http://127.0.0.1:8080/v1"
	assert by_key[("pi", "polystrata")].models == ("qwen4",)
	assert by_key[("opencode", "local-router")].base_url == "http://127.0.0.1:8780/v1"
	assert by_key[("opencode", "local-router")].models == ("qwen4",)


def test_discover_clients_acepta_provider_singular_legacy(tmp_path):
	path = tmp_path / "opencode.jsonc"
	path.write_text(
		json.dumps(
			{
				"provider": {
					"local-router": {
						"settings": {"baseURL": "http://127.0.0.1:8780/v1"},
						"models": {"qwen4": {}},
					}
				}
			}
		),
		encoding="utf-8",
	)
	clients = discover_clients([("opencode", path)])
	assert [c.provider for c in clients] == ["local-router"]


def test_inspect_detecta_deriva_de_pi(tmp_path):
	pi_models = tmp_path / "models.json"
	pi_models.write_text(
		json.dumps(
			{
				"providers": {
					"polystrata": {"baseUrl": "http://127.0.0.1:8080/v1", "models": [{"id": "qwen4"}]},
					"polystrata-abliterated": {
						"baseUrl": "http://127.0.0.1:8780/v1",
						"models": [{"id": "qwen4-abliterated"}],
					},
				}
			}
		),
		encoding="utf-8",
	)
	cfg_path = tmp_path / "local_router.json"
	cfg_path.write_text(json.dumps(CFG), encoding="utf-8")

	res = inspect_clients(config_path=cfg_path, client_paths=[("pi", pi_models)])

	assert res["configured"] is True
	assert res["router_url"] == "http://127.0.0.1:8780/v1"
	assert len(res["drift"]) == 1
	assert res["drift"][0]["provider"] == "polystrata"


def test_inspect_sin_config_del_router_no_es_fallo(tmp_path):
	res = inspect_clients(config_path=tmp_path / "no-existe.json", client_paths=[])
	assert res["configured"] is False
	assert res["error"] is None
	assert res["drift"] == []


def test_inspect_config_corrupta_da_error(tmp_path):
	cfg_path = tmp_path / "local_router.json"
	cfg_path.write_text("{no es json", encoding="utf-8")
	res = inspect_clients(config_path=cfg_path, client_paths=[])
	assert res["configured"] is False
	assert res["error"] and "ilegible" in res["error"]
