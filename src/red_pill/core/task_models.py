"""Resolución ``task → model_id`` del router local (RFC-INFER-001 D-06).

Red-pill conserva ``task_profiles.yaml`` y decide qué modelo usa cada tarea; el
router solo conoce ids de su catálogo. Este módulo es el único punto de
traducción entre ambos mundos para el seam ``inference_client``: resuelve el
``model_id`` y la conducta de la tarea (temperatura, max_tokens, thinking,
sampling) y arma la llamada al contrato sin enviar campos de dominio (``task``).
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any, Iterable, cast

from red_pill.core.inference_client import InferenceClient, InferenceError, InferenceResponse
from red_pill.core.inference_metrics import record_call
from red_pill.core.model_runtime import ModelRuntimeConfigError, resolve_task_conduct

logger = logging.getLogger(__name__)

EDGE_TASK = "edge"
DEFAULT_EDGE_MODEL = "granite_4_2_8b"
ENV_EDGE_MODEL = "REDPILL_EDGE_PROFILE"

DEFAULT_TEMPERATURE = 0.3
DEFAULT_MAX_TOKENS = 4096
DEFAULT_THINKING = "off"
SAMPLING_FIELDS = ("top_p", "top_k", "min_p")


def resolve_task_model(task_id: str, *, fallback: str | None = None) -> str | None:
	"""Devuelve el ``model_id`` candidato default de ``task_id`` o ``fallback``.

	Un task sin perfil resoluble no inventa un modelo: cae al fallback explícito
	(si lo hay) y deja constancia para que el operador corrija la config.
	"""
	try:
		conduct = resolve_task_conduct(task_id)
	except ModelRuntimeConfigError as exc:
		logger.debug("task '%s' sin perfil de tarea: %s", task_id, exc)
		return fallback
	model_id = str(conduct.get("profile") or "").strip()
	if not model_id:
		logger.warning("task '%s' sin candidato de modelo resoluble", task_id)
		return fallback
	return model_id


def resolve_edge_model() -> str | None:
	"""Modelo del carril ``edge`` (EdgeEngine); override por ``REDPILL_EDGE_PROFILE``."""
	fallback = (os.getenv(ENV_EDGE_MODEL) or DEFAULT_EDGE_MODEL).strip() or None
	return resolve_task_model(EDGE_TASK, fallback=fallback)


def resolve_task_plan(
	task_id: str,
	*,
	model: str | None = None,
	require: bool = False,
) -> dict[str, Any]:
	"""Conducta completa de ``task_id`` con el ``model_id`` ya resuelto.

	``model`` explícito (p. ej. ``RP_LLM_MODEL`` de un job) gana al candidato
	default de la tarea. Si la tarea no existe se usan defaults neutros salvo
	``require=True``. El router nunca recibe ``task_id``: solo el ``model_id``.
	"""
	try:
		conduct = resolve_task_conduct(task_id)
	except ModelRuntimeConfigError as exc:
		if require:
			raise
		logger.debug("task '%s' sin perfil de tarea: %s", task_id, exc)
		conduct = {}
	chosen = str(model or "").strip() or str(conduct.get("profile") or "").strip()
	if require and not chosen:
		raise ModelRuntimeConfigError(f"task '{task_id}' no resuelve model_id en task_profiles")
	temperature = conduct.get("temperature")
	max_tokens = conduct.get("max_tokens")
	thinking = conduct.get("thinking")
	reasoning_effort = conduct.get("reasoning_effort")
	sampling = dict(conduct.get("sampling") or {})
	return {
		"task": task_id,
		"model": chosen,
		"prompt_file": conduct.get("prompt_file"),
		"temperature": DEFAULT_TEMPERATURE if temperature is None else float(temperature),
		"max_tokens": DEFAULT_MAX_TOKENS if max_tokens is None else int(max_tokens),
		"thinking": DEFAULT_THINKING if not thinking else str(thinking),
		"reasoning_effort": reasoning_effort,
		"sampling": sampling,
	}


def placement_from_device_fallback(device_fallback: Iterable[str] | None) -> dict[str, Any] | None:
	"""Traduce la cascada ``device_fallback`` (``["gpu"]``/``["gpu","cpu"]``) a placement.

	Un solo dispositivo → ``require`` (sin fallback); dos → ``prefer`` del primero.
	Devuelve ``None`` si no hay cascada (el router decide).
	"""
	if not device_fallback:
		return None
	devices = [str(item).strip().lower() for item in device_fallback if str(item).strip().lower() in ("gpu", "cpu")]
	if not devices:
		return None
	unique = list(dict.fromkeys(devices))
	return {
		"device": unique[0],
		"mode": "prefer" if len(unique) > 1 else "require",
		"wait_timeout_s": 0,
	}


def placement_from_env(name: str = "RP_LLM_DEVICE_FALLBACK") -> dict[str, Any] | None:
	"""Placement derivado de la variable de cascada del job (JSON list)."""
	raw = os.getenv(name, "").strip()
	if not raw:
		return None
	try:
		parsed = json.loads(raw)
	except json.JSONDecodeError:
		return None
	return placement_from_device_fallback(parsed if isinstance(parsed, list) else None)


def extract_chat_content(response: InferenceResponse) -> str:
	"""Texto del primer choice de una respuesta chat; error estable si no lo hay."""
	choices = response.get("choices")
	if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
		raise InferenceError(
			"respuesta sin choices",
			status=200,
			code="invalid_response",
			type="server_error",
			headers=response.headers,
			body=dict(response),
		)
	message = choices[0].get("message")
	if not isinstance(message, dict):
		raise InferenceError(
			"respuesta sin choices[0].message",
			status=200,
			code="invalid_response",
			type="server_error",
			headers=response.headers,
			body=dict(response),
		)
	content = message.get("content")
	return "" if content is None else str(content)


def task_chat(
	client: InferenceClient,
	task_id: str,
	messages: list[dict[str, Any]],
	*,
	model: str | None = None,
	temperature: float | None = None,
	max_tokens: int | None = None,
	thinking: str | None = None,
	reasoning_effort: str | None = None,
	placement: dict[str, Any] | None = None,
	timeout: float | None = None,
	session_id: str | None = None,
	continuity: str = "none",
	require: bool = False,
	**params: Any,
) -> InferenceResponse:
	"""Chat al router con la conducta de ``task_id`` resuelta localmente.

	No manda ``task`` ni ``profile`` al router: resuelve ``task → model_id`` y
	envía solo el contrato OpenAI-compatible + ``thinking``/sampling/placement.
	"""
	plan = resolve_task_plan(task_id, model=model, require=require)
	chosen = str(plan["model"] or "").strip()
	if not chosen:
		raise InferenceError(
			f"task '{task_id}' no resuelve model_id en task_profiles",
			status=None,
			code="invalid_request",
			type="invalid_request_error",
		)
	call: dict[str, Any] = {
		"temperature": plan["temperature"] if temperature is None else temperature,
		"max_tokens": plan["max_tokens"] if max_tokens is None else max_tokens,
	}
	effective_thinking = plan["thinking"] if thinking is None else thinking
	if effective_thinking:
		call["thinking"] = str(effective_thinking)
	effective_effort = plan["reasoning_effort"] if reasoning_effort is None else reasoning_effort
	if effective_effort:
		call["reasoning_effort"] = str(effective_effort)
	for key in SAMPLING_FIELDS:
		value = (plan.get("sampling") or {}).get(key)
		if value is not None and key not in params:
			call[key] = value
	call.update(params)
	t0 = time.monotonic()
	try:
		response = client.chat(
			messages,
			model=chosen,
			placement=placement,
			timeout=timeout,
			session_id=session_id,
			continuity=continuity,
			**call,
		)
	except Exception as exc:
		record_call(task_id, chosen, (time.monotonic() - t0) * 1000.0, error=str(getattr(exc, "code", "") or type(exc).__name__))
		raise
	record_call(task_id, chosen, (time.monotonic() - t0) * 1000.0)
	return cast(InferenceResponse, response)


def task_generate(
	client: InferenceClient,
	task_id: str,
	prompt: str,
	*,
	system: str | None = None,
	model: str | None = None,
	temperature: float | None = None,
	max_tokens: int | None = None,
	thinking: str | None = None,
	reasoning_effort: str | None = None,
	placement: dict[str, Any] | None = None,
	timeout: float | None = None,
	require: bool = False,
	**params: Any,
) -> str:
	"""Conveniencia: chat de un turno user (+system) con conducta de la tarea."""
	messages: list[dict[str, Any]] = []
	if system is not None:
		messages.append({"role": "system", "content": system})
	messages.append({"role": "user", "content": prompt})
	response = task_chat(
		client,
		task_id,
		messages,
		model=model,
		temperature=temperature,
		max_tokens=max_tokens,
		thinking=thinking,
		reasoning_effort=reasoning_effort,
		placement=placement,
		timeout=timeout,
		session_id=None,
		continuity="none",
		require=require,
		**params,
	)
	return extract_chat_content(response)
