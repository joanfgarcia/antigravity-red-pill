"""Contrato cliente ↔ router local (RFC-INFER-001 §4.0.4, congelado 2026-12-31).

Este módulo es la fuente de verdad del contrato *lado router*. El cliente de
red-pill (``red_pill.core.inference_client``) mantiene su propia copia sin
importar este paquete, para que ambos lados se separen en F3; el test de paridad
``tests/test_inference_client_contract.py`` falla si las constantes divergen.
"""

from __future__ import annotations

from typing import Any, Final

CONTRACT_VERSION: Final = "2026-12-31"

# ── Transporte / cabeceras ────────────────────────────────────────────────────

DEFAULT_SOCKET_NAME: Final = "local_router.sock"
SOCKET_DIR_NAME: Final = "red-pill"
DEFAULT_TCP_HOST: Final = "127.0.0.1"
DEFAULT_TCP_PORT: Final = 8780

SESSION_HEADER: Final = "X-Inference-Session"
LEGACY_SESSION_HEADER: Final = "X-RedPill-Session-Id"
CONTINUITY_HEADER: Final = "X-Inference-Continuity"
CONTINUITY_VALUES: Final = ("none", "session")
CONTINUITY_DEFAULT: Final = "none"

RESPONSE_MODEL_HEADER: Final = "X-Inference-Model"
RESPONSE_DEVICE_HEADER: Final = "X-Inference-Device"
RESPONSE_CONTINUITY_HEADER: Final = "X-Inference-Continuity"

# ── Endpoints ────────────────────────────────────────────────────────────────

HEALTHZ_ENDPOINT: Final = "/healthz"
MODELS_ENDPOINT: Final = "/v1/models"
MODEL_CATALOG_ENDPOINT: Final = "/v1/model-catalog"
CHAT_ENDPOINT: Final = "/v1/chat/completions"
CLASSIFY_ENDPOINT: Final = "/v1/classify"
STATUS_ENDPOINT: Final = "/status"

ADMIN_LEASE_ENDPOINT: Final = "/admin/lease"
ADMIN_LEASE_RENEW_ENDPOINT: Final = "/admin/lease/renew"
ADMIN_LEASE_RELEASE_ENDPOINT: Final = "/admin/lease/release"
ADMIN_LOAD_ENDPOINT: Final = "/admin/load"
ADMIN_UNLOAD_ENDPOINT: Final = "/admin/unload"
ADMIN_FREEZE_ENDPOINT: Final = "/admin/freeze"
ADMIN_FREEZE_GC_ENDPOINT: Final = "/admin/freeze/gc"
ADMIN_RESTORE_ENDPOINT: Final = "/admin/restore"
ADMIN_SESSION_DROP_ENDPOINT: Final = "/admin/sessions/drop"

# ── Chat ─────────────────────────────────────────────────────────────────────

CHAT_ALLOWED_FIELDS: Final = frozenset(
	{
		"stream",
		"temperature",
		"max_tokens",
		"top_p",
		"top_k",
		"min_p",
		"stop",
		"seed",
		"response_format",
		"tools",
		"tool_choice",
		"thinking",
		"reasoning_effort",
		"chat_template_kwargs",
		"repeat_penalty",
		"repeat_last_n",
		"metadata",
	}
)
CHAT_FORBIDDEN_DOMAIN_FIELDS: Final = frozenset({"task", "profile", "lane", "priority"})

PLACEMENT_DEVICES: Final = ("gpu", "cpu", "any")
PLACEMENT_MODES: Final = ("require", "prefer")
PLACEMENT_FIELDS: Final = frozenset({"device", "mode", "wait_timeout_s"})

# ── Clasificación (D-09) ─────────────────────────────────────────────────────

CLASSIFY_ALLOWED_FIELDS: Final = frozenset({"model", "input", "labels", "schema", "timeout_ms"})

# ── Errores ──────────────────────────────────────────────────────────────────

ERROR_CODES: Final[dict[str, int]] = {
	"invalid_request": 400,
	"unknown_model": 400,
	"model_busy": 409,
	"lease_held": 409,
	"lease_invalid": 409,
	"backend_unavailable": 502,
	"restore_failed": 502,
	"session_refused": 503,
	"placement_unavailable": 503,
	"load_timeout": 504,
	"classify_timeout": 504,
}

ERROR_ENVELOPE_KEYS: Final = ("type", "code", "message")
ERROR_TYPE_BY_STATUS: Final = {
	400: "invalid_request_error",
	409: "server_error",
	502: "server_error",
	503: "server_error",
	504: "server_error",
}
RETRY_AFTER_STATUSES: Final = frozenset({409})
SESSION_NOT_FOUND_CODE: Final = "session_not_found"


def error_envelope(*, code: str, message: str, type: str | None = None) -> dict[str, Any]:
	"""Construye el envelope estable de error del contrato."""

	status = ERROR_CODES.get(code, 500) if code != SESSION_NOT_FOUND_CODE else 404
	return {
		"error": {
			"type": type or ERROR_TYPE_BY_STATUS.get(status, "server_error"),
			"code": code,
			"message": message,
		}
	}
