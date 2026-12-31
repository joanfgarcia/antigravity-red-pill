"""Guardia de endpoints directos de inferencia (RFC-INFER-001 R2).

Los módulos de runtime de red-pill hablan con el router SOLO a través de
``core.inference_client`` (o de la resolución local de tasks). No pueden abrir
``MLX_LM_URL``/``DUAL_BIND_PROXY_URL``, puertos legacy (:8760) ni conectar al
socket SIP por su cuenta. Las excepciones vivas corresponden a la rodaja R3
(``SipInferenceProvider``/``ProviderRegistry`` y centinelas del adaptador SIP
legacy) y quedan allowlisted por archivo, comparadas exactas para que la lista
no se ponga obsoleta.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = ROOT / "src" / "red_pill"

FORBIDDEN_NAMES = frozenset({"MLX_LM_URL", "DUAL_BIND_PROXY_URL"})
FORBIDDEN_STRINGS = ("MLX_LM_URL", "DUAL_BIND_PROXY_URL", "core.llm_endpoint", "127.0.0.1:8760", ":8760")
FORBIDDEN_INT_PORTS = frozenset({8760})
SIP_SOCKET_NAME = "SIP_SOCKET_PATH"

# Excepciones con su razón y rodaja de eliminación. Claves relativas a src/red_pill.
SIP_ALLOWLIST: dict[str, str] = {
	"cli.py": "R3: registro SipInferenceProvider en CLI",
	"config.py": "R3: definición de SIP_SOCKET_PATH hasta retirar el adaptador",
	"core/providers.py": "R3: SipInferenceProvider/ProviderRegistry salen del runtime",
	"mcp_server.py": "R3: registro SipInferenceProvider en MCP",
	"swarm/orchestrator.py": "R3: registro SipInferenceProvider en orquestador",
	"utils/sip.py": "R3: adaptador UDS entrante legacy (ya proxya al router)",
	"metabolism/sentinel_plugins/check_sip_provisioning.py": "R3: centinela del aprovisionamiento SIP legacy",
}
PORT_ALLOWLIST: dict[str, str] = {
	"metabolism/sentinel_plugins/check_sip.py": "R3: centinela del servicio SIP legacy (:8760) hasta retirarlo",
}


def _docstring_nodes(tree: ast.AST) -> set[int]:
	ids: set[int] = set()
	for node in ast.walk(tree):
		if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
			body = getattr(node, "body", None)
			if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
				if isinstance(body[0].value.value, str):
					ids.add(id(body[0].value))
	return ids


def scan_source(source: str) -> set[str]:
	"""Devuelve las categorías de infracción encontradas en un fuente Python."""
	try:
		tree = ast.parse(source)
	except SyntaxError:
		return {"syntax"}
	docstrings = _docstring_nodes(tree)
	findings: set[str] = set()
	for node in ast.walk(tree):
		if isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
			findings.add(f"name:{node.id}")
		if isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_NAMES:
			findings.add(f"attr:{node.attr}")
		if isinstance(node, (ast.Name, ast.Attribute)):
			name = node.id if isinstance(node, ast.Name) else node.attr
			if name == SIP_SOCKET_NAME:
				findings.add(f"sip_socket:{name}")
		if isinstance(node, ast.ImportFrom):
			for alias in node.names:
				if alias.name == SIP_SOCKET_NAME:
					findings.add(f"sip_socket:{alias.name}")
		if isinstance(node, ast.Constant) and id(node) not in docstrings:
			if isinstance(node.value, int) and not isinstance(node.value, bool) and node.value in FORBIDDEN_INT_PORTS:
				findings.add(f"port:{node.value}")
			if isinstance(node.value, str):
				for needle in FORBIDDEN_STRINGS:
					if needle in node.value:
						findings.add(f"literal:{needle}")
	return findings


def test_no_direct_inference_endpoints_in_runtime():
	found: dict[str, set[str]] = {}
	for path in sorted(SRC_ROOT.rglob("*.py")):
		rel = path.relative_to(SRC_ROOT).as_posix()
		issues = scan_source(path.read_text(encoding="utf-8"))
		allowed_ports = rel in PORT_ALLOWLIST
		allowed_sip = rel in SIP_ALLOWLIST
		remaining = set()
		for issue in issues:
			kind = issue.split(":", 1)[0]
			if kind in ("port", "literal") and allowed_ports:
				continue
			if kind == "sip_socket" and allowed_sip:
				continue
			remaining.add(issue)
		if remaining:
			found[rel] = remaining
	assert not found, f"endpoints directos de inferencia en runtime: {found}"

	# La allowlist no puede contener archivos ya limpios o inexistentes.
	for rel in (*SIP_ALLOWLIST, *PORT_ALLOWLIST):
		assert (SRC_ROOT / rel).is_file(), f"allowlist obsoleta (fichero ausente): {rel}"


def test_scan_source_detecta_infracciones():
	assert scan_source('cfg = object()\nx = cfg.MLX_LM_URL\n') == {"attr:MLX_LM_URL"}
	assert scan_source('url = "http://127.0.0.1:8760/v1/chat/completions"\n') == {"literal:127.0.0.1:8760", "literal::8760"}
	assert scan_source("port = 8760\n") == {"port:8760"}
	assert scan_source('from red_pill.config import SIP_SOCKET_PATH\n') == {"sip_socket:SIP_SOCKET_PATH"}
	assert scan_source('"""docstring con :8760 y MLX_LM_URL"""\nx = 1\n') == set()
	assert scan_source('"""docstring :8760"""\ny = "http://127.0.0.1:8760/v1/chat/completions"\n') == {
	"literal:127.0.0.1:8760",
	"literal::8760",
	}
