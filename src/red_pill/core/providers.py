import logging
import os
from abc import ABC, abstractmethod
from typing import Any, Dict, Iterator, List, Optional

from red_pill.core.inference_client import InferenceError

logger = logging.getLogger(__name__)


class BaseTelemetryProvider(ABC):
	"""Abstract Base Class for telemetry data (Hardware, Swarm, Enterprise)."""

	@abstractmethod
	def get_stats(self) -> Dict[str, Any]:
		"""Retrieve real-time stats."""
		return {}

	@abstractmethod
	def compute_delta(self, before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Any]:
		"""Compute the cognitive or hardware impact (delta) between two states."""
		return {}

	@abstractmethod
	def log_event(self, event_type: str, data: Dict[str, Any]):
		"""Log an event for auditing or telemetry."""
		pass


class BaseInferenceProvider(ABC):
	"""Abstract Base Class for LLM inference (OpenAI, Local BitNet, etc.)."""

	def register_capability(self, task_name: str):
		"""Marks this provider as validated for a specific task (The Exam)."""
		if not hasattr(self, "_capabilities"):
			self._capabilities = ["general"]
		if task_name not in self._capabilities:
			self._capabilities.append(task_name)

	def validate_task_capability(self, task_name: str) -> bool:
		"""Returns True if the provider is authorized for the task."""
		if not hasattr(self, "_capabilities"):
			return task_name == "general"
		return task_name in self._capabilities or "all" in self._capabilities

	@abstractmethod
	def generate(self, prompt: str, **kwargs) -> str:
		"""Generate a complete response for a prompt."""
		return ""

	@abstractmethod
	def stream(self, prompt: str, **kwargs) -> Iterator[str]:
		"""Stream response tokens for a prompt."""
		return iter([])

	def chat(
		self,
		messages: List[Dict[str, Any]],
		*,
		tools: Optional[List[Dict[str, Any]]] = None,
		tool_choice: Optional[str] = None,
		temperature: float = 0.3,
		max_tokens: int = 1024,
		response_format: Optional[Dict[str, Any]] = None,
		timeout: int = 600,
	) -> Dict[str, Any]:
		"""Full chat call returning the assistant MESSAGE dict (incl. tool_calls)."""
		raise NotImplementedError("chat is not implemented for this provider")


class ProviderRegistry:
	"""Registry to manage and discover active providers (IoC)."""

	_telemetry_provider: Optional[BaseTelemetryProvider] = None
	_inference_providers: Dict[str, BaseInferenceProvider] = {}
	_default_inference_key: Optional[str] = None

	@classmethod
	def register_telemetry_provider(cls, provider: BaseTelemetryProvider):
		cls._telemetry_provider = provider

	@classmethod
	def get_telemetry_provider(cls) -> BaseTelemetryProvider:
		if cls._telemetry_provider is None:
			# Lazy import to avoid circular dependencies
			from red_pill.telemetry import sentinel

			return sentinel
		return cls._telemetry_provider

	@classmethod
	def register_inference_provider(cls, name: str, provider: BaseInferenceProvider, default: bool = False):
		cls._inference_providers[name] = provider
		if default or cls._default_inference_key is None:
			cls._default_inference_key = name

	@classmethod
	def get_inference_provider(cls, name: Optional[str] = None) -> BaseInferenceProvider:
		key = name or cls._default_inference_key
		# Alias legado: configs/scripts antiguos pueden pedir `sip` o `router`
		# (RFC-INFER-001 R3); ambos resuelven al mismo provider registrado.
		if key in ("sip", "router"):
			alt = "router" if key == "sip" else "sip"
			if key not in cls._inference_providers and alt in cls._inference_providers:
				key = alt
		if not key or key not in cls._inference_providers:
			raise RuntimeError(f"No inference provider registered for key: {key}")
		return cls._inference_providers[key]

	@classmethod
	def list_inference_providers(cls) -> List[str]:
		return list(cls._inference_providers.keys())

	@classmethod
	def reset(cls):
		"""Reset the registry to its initial state (mainly for testing)."""
		cls._telemetry_provider = None
		cls._inference_providers = {}
		cls._default_inference_key = None


class OpenAIInferenceProvider(BaseInferenceProvider):
	"""Provider for OpenAI-compatible HTTP APIs."""

	def __init__(self, api_key: str, base_url: str = "https://api.openai.com/v1", model: str = "gpt-4o"):
		self.api_key = api_key
		self.base_url = base_url
		self.model = model

	def generate(self, prompt: str, **kwargs) -> str:
		# Simplified implementation using requests or httpx (to be refined)
		import httpx

		timeout = httpx.Timeout(300.0, connect=10.0)
		with httpx.Client(timeout=timeout) as client:
			response = client.post(
				f"{self.base_url}/chat/completions",
				headers={"Authorization": f"Bearer {self.api_key}"},
				json={
					"model": kwargs.get("model", self.model),
					"messages": kwargs.get("messages", [{"role": "user", "content": prompt}]),
					"temperature": kwargs.get("temperature", 0.7),
				},
			)
			response.raise_for_status()
			return str(response.json()["choices"][0]["message"]["content"])

	def stream(self, prompt: str, **kwargs) -> Iterator[str]:
		# Implementation for streaming
		return iter([])


# Compatibilidad de nombre: los errores del provider local son los del seam.
SipInferenceError = InferenceError

_GENERATE_CHAT_PARAMS = frozenset(
	{
		"max_tokens",
		"stop",
		"seed",
		"response_format",
		"tools",
		"tool_choice",
		"top_p",
		"top_k",
		"min_p",
		"thinking",
		"reasoning_effort",
		"chat_template_kwargs",
		"repeat_penalty",
		"repeat_last_n",
		"metadata",
		"temperature",
	}
)


class RouterInferenceProvider(BaseInferenceProvider):
	"""Provider de inferencia local sobre el router (RFC-INFER-001 D-06/R3).

	No abre sockets ni conoce endpoints de motores: habla el contrato a través
	de ``core.inference_client`` y resuelve ``task → model_id`` y la conducta
	localmente con ``core.task_models``. ``model`` explícito (constructor o por
	llamada, p. ej. el híbrido de hubs) gana al candidato default de la tarea;
	el router nunca recibe el nombre de la tarea.
	"""

	def __init__(self, model: str = "", *, client: Any = None, timeout: float = 600.0):
		self.model = model
		self._client = client
		self.timeout = float(timeout)

	def _get_client(self) -> Any:
		if self._client is None:
			from red_pill.core.inference_client import InferenceClient

			self._client = InferenceClient(timeout=self.timeout)
		return self._client

	def health(self, timeout: float = 2.0) -> bool:
		try:
			data = self._get_client().healthz(timeout=timeout)
			return isinstance(data, dict) and data.get("status") == "ok"
		except Exception:
			return False

	@staticmethod
	def _messages(prompt: str, kwargs: Dict[str, Any]) -> List[Dict[str, Any]]:
		messages = kwargs.get("messages")
		if isinstance(messages, list) and messages:
			return list(messages)
		out: List[Dict[str, Any]] = []
		system = kwargs.get("system_prompt", kwargs.get("system"))
		if system is not None:
			out.append({"role": "system", "content": str(system)})
		out.append({"role": "user", "content": prompt})
		return out

	@staticmethod
	def _chat_params(kwargs: Dict[str, Any]) -> Dict[str, Any]:
		return {key: value for key, value in kwargs.items() if key in _GENERATE_CHAT_PARAMS and value is not None}

	def _model_override(self, model: Any = None) -> Optional[str]:
		chosen = str(model or self.model or "").strip()
		return chosen or None

	def generate(self, prompt: str, **kwargs) -> str:
		from red_pill.core.task_models import extract_chat_content, task_chat

		task_id = str(kwargs.get("task") or kwargs.get("task_id") or "conversation")
		timeout = kwargs.get("timeout")
		response = task_chat(
			self._get_client(),
			task_id,
			self._messages(prompt, kwargs),
			model=self._model_override(kwargs.get("model")),
			placement=kwargs.get("placement"),
			timeout=float(timeout) if timeout is not None else None,
			**self._chat_params(kwargs),
		)
		return extract_chat_content(response)

	def chat(
		self,
		messages: List[Dict[str, Any]],
		*,
		tools: Optional[List[Dict[str, Any]]] = None,
		tool_choice: Optional[str] = None,
		temperature: float = 0.3,
		max_tokens: int = 1024,
		response_format: Optional[Dict[str, Any]] = None,
		timeout: int = 600,
		task: Optional[str] = None,
		model: Optional[str] = None,
		**params: Any,
	) -> Dict[str, Any]:
		"""Chat con tools/conducta; devuelve el ``message`` assistant (incl. tool_calls)."""
		from red_pill.core.task_models import task_chat

		task_id = str(task or "minion_tool")
		call = self._chat_params(params)
		if tools is not None:
			call["tools"] = tools
		if tool_choice is not None:
			call["tool_choice"] = tool_choice
		if response_format is not None:
			call["response_format"] = response_format
		response = task_chat(
			self._get_client(),
			task_id,
			messages,
			model=self._model_override(model),
			temperature=temperature,
			max_tokens=max_tokens,
			timeout=float(timeout) if timeout is not None else None,
			**call,
		)
		choices = response.get("choices") if isinstance(response, dict) else None
		if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
			raise InferenceError(
				"respuesta sin choices",
				status=200,
				code="invalid_response",
				type="server_error",
				headers=getattr(response, "headers", None),
				body=dict(response) if isinstance(response, dict) else None,
			)
		message = choices[0].get("message")
		if not isinstance(message, dict):
			raise InferenceError(
				"respuesta sin choices[0].message",
				status=200,
				code="invalid_response",
				type="server_error",
				headers=getattr(response, "headers", None),
				body=dict(response) if isinstance(response, dict) else None,
			)
		return message

	def stream(self, prompt: str, **kwargs) -> Iterator[str]:
		return iter([])


# Alias legado para scripts/consumidores antiguos; el provider ya no habla SIP.
SipInferenceProvider = RouterInferenceProvider


class BitNetInferenceProvider(BaseInferenceProvider):
	"""
	Provider for 1.58-bit (ternary) inference using local llama-cli.
	Optimized for 8GB VRAM (RTX 5070 Laptop GPU).
	Max context: 16384 (CUDA) / 2048 (CPU).
	"""

	def __init__(self, runner_path: str, model_path: str, grammar_path: Optional[str] = None):
		self.runner_path = runner_path
		self.model_path = model_path
		self.grammar_path = grammar_path

	def generate(self, prompt: str, **kwargs) -> str:
		import os
		import subprocess

		# Overrides from kwargs (via Minion Profiles)
		model_path = kwargs.get("model_path", self.model_path)
		max_tokens = kwargs.get("max_tokens", 128)
		temp = kwargs.get("temperature", 0.1)
		grammar_path = kwargs.get("grammar_path", self.grammar_path)
		use_mmap = kwargs.get("use_mmap", True)
		ngl = kwargs.get("ngl", 0)  # Hardware Offload

		# Dynamically calculate minimal context size if not explicitly set to prevent VRAM wastage/OOM
		if "ctx_size" not in kwargs:
			prompt_tokens_est = len(prompt.split()) * 2
			required_tokens = prompt_tokens_est + max_tokens + 16
			ctx_size = 32
			while ctx_size < required_tokens:
				ctx_size *= 2
		else:
			ctx_size = kwargs["ctx_size"]

		cmd = [
			str(self.runner_path),
			"-m",
			str(model_path),
			"-p",
			str(prompt),
			"-n",
			str(max_tokens),
			"--temp",
			str(temp),
			"-ngl",
			str(ngl),
			"-c",
			str(ctx_size),
		]

		if not use_mmap:
			cmd.append("--no-mmap")

		if grammar_path and os.path.exists(str(grammar_path)):
			cmd.extend(["--grammar-file", str(grammar_path)])

		try:
			# LD_LIBRARY_PATH must be explicitly set for local subprocesses or they will fail to find libllama.so
			env = os.environ.copy()
			build_dir = os.path.dirname(os.path.dirname(str(self.runner_path)))
			lib_path = os.path.join(build_dir, "3rdparty", "llama.cpp", "src")
			ggml_path = os.path.join(build_dir, "3rdparty", "llama.cpp", "ggml", "src")
			env["LD_LIBRARY_PATH"] = f"{lib_path}:{ggml_path}:" + env.get("LD_LIBRARY_PATH", "")

			# Use a short timeout for humble hardware to prevent hangs
			result = subprocess.run(cmd, capture_output=True, text=True, timeout=60, env=env)
			output = result.stdout
			if result.stderr:
				print(f"DEBUG (stderr):\n{result.stderr}")

			# Parsing logic - handle Falcon3 chat template delimiters
			if "<|assistant|>" in output:
				return output.split("<|assistant|>")[-1].split("[end of text]")[0].strip()
			elif prompt in output:
				return output.split(prompt)[-1].split("[end of text]")[0].strip()
			elif "Assistant:" in output:
				return output.split("Assistant:")[-1].split("[end of text]")[0].strip()

			# Fallback: return last non-empty line
			lines = [line.strip() for line in output.split("\n") if line.strip()]
			return lines[-1] if lines else ""

		except subprocess.TimeoutExpired:
			return "Error: Local BitNet inference timed out."
		except Exception as e:
			return f"Error: BitNet subprocess failed: {e}"

	def stream(self, prompt: str, **kwargs) -> Iterator[str]:
		# BitNet subprocess doesn't support easy streaming yet in this wrapper
		yield self.generate(prompt, **kwargs)


class FastFlowLMInferenceProvider(BaseInferenceProvider):
	"""
	Provider for AMD XDNA2 NPU inference via FastFlowLM server.
	Uses the OpenAI-compatible /v1/chat/completions API.

	Performance (measured):
		- Qwen3-0.6B: 96 tok/s @ ~2W
		- Qwen3-8B:   10.6 tok/s @ ~2W

	Requirements:
		- FastFlowLM v0.9.42+ installed
		- NPU validated: `flm validate`
		- memlock=unlimited for the serving process
		- Server running: `flm serve <model_tag>`
	"""

	def __init__(
		self,
		base_url: str = "http://localhost:52625",
		model: str = "qwen3:8b",
		timeout: float = 120.0,
	):
		self.base_url = base_url.rstrip("/")
		self.model = model
		self.timeout = timeout
		self._available: Optional[bool] = None

	def is_available(self) -> bool:
		"""Check if the FastFlowLM server is reachable."""
		try:
			import httpx

			with httpx.Client(timeout=2.0) as client:
				resp = client.get(f"{self.base_url}/v1/models")
				self._available = resp.status_code == 200
		except Exception:
			self._available = False
		return self._available

	def generate(self, prompt: str, **kwargs) -> str:
		import httpx

		model = kwargs.get("model", self.model)
		temperature = kwargs.get("temperature", 0.7)
		max_tokens = kwargs.get("max_tokens", 256)

		# Build messages from kwargs or wrap prompt
		messages = kwargs.get("messages")
		if not messages:
			system_prompt = kwargs.get("system_prompt")
			messages = []
			if system_prompt:
				messages.append({"role": "system", "content": system_prompt})
			messages.append({"role": "user", "content": prompt})

		payload: Dict[str, Any] = {
			"model": model,
			"messages": messages,
			"temperature": temperature,
			"max_tokens": max_tokens,
		}

		try:
			timeout_cfg = httpx.Timeout(self.timeout, connect=5.0)
			with httpx.Client(timeout=timeout_cfg) as client:
				response = client.post(
					f"{self.base_url}/v1/chat/completions",
					json=payload,
				)
				response.raise_for_status()
				data = response.json()

				content = str(data["choices"][0]["message"]["content"])

				# Strip Qwen3 <think> blocks if present (thinking mode)
				if "<think>" in content:
					if "</think>" in content:
						content = content.split("</think>")[-1].strip()
					else:
						# Truncated think block (max_tokens hit mid-thought)
						content = content.split("<think>")[0].strip()

				# Log performance metrics if available
				usage = data.get("usage", {})
				decode_tps = usage.get("decoding_speed_tps")
				if decode_tps:
					logger.debug(f"[NPU] {model}: {decode_tps:.1f} tok/s, {usage.get('total_tokens', '?')} tokens")

				return content

		except httpx.TimeoutException:
			logger.warning(f"[NPU] FastFlowLM timeout after {self.timeout}s")
			return "Error: NPU inference timed out."
		except httpx.HTTPStatusError as e:
			logger.error(f"[NPU] FastFlowLM HTTP error: {e.response.status_code}")
			return f"Error: NPU inference HTTP {e.response.status_code}"
		except Exception as e:
			logger.error(f"[NPU] FastFlowLM error: {e}")
			return f"Error: NPU inference failed: {e}"

	def stream(self, prompt: str, **kwargs) -> Iterator[str]:
		"""FastFlowLM supports streaming via SSE. Fallback to full generation."""
		import httpx

		model = kwargs.get("model", self.model)
		temperature = kwargs.get("temperature", 0.7)
		max_tokens = kwargs.get("max_tokens", 256)

		messages = kwargs.get("messages")
		if not messages:
			messages = [{"role": "user", "content": prompt}]

		payload: Dict[str, Any] = {
			"model": model,
			"messages": messages,
			"temperature": temperature,
			"max_tokens": max_tokens,
			"stream": True,
		}

		try:
			import json

			timeout_cfg = httpx.Timeout(self.timeout, connect=5.0)
			with httpx.Client(timeout=timeout_cfg) as client:
				with client.stream("POST", f"{self.base_url}/v1/chat/completions", json=payload) as response:
					for line in response.iter_lines():
						if not line or not line.startswith("data: "):
							continue
						chunk_str = line[6:]  # strip "data: "
						if chunk_str == "[DONE]":
							break
						try:
							chunk = json.loads(chunk_str)
							delta = chunk.get("choices", [{}])[0].get("delta", {})
							token = delta.get("content", "")
							if token:
								yield token
						except json.JSONDecodeError:
							continue
		except Exception:
			# Fallback to non-streaming
			yield self.generate(prompt, **kwargs)


# Self-registration of default providers (RFC-INFER-001 R3): el provider por
# defecto es el router local a través de inference_client, nunca un socket de
# daemon. El alias config `provider_alias: sip` se mantiene en la resolución.
try:
	ProviderRegistry.register_inference_provider("router", RouterInferenceProvider(), default=True)
except Exception:
	pass

# NPU Provider: auto-register if FastFlowLM server is reachable.
# En tests NO se sondea el FLM vivo: el import no debe abrir 127.0.0.1:52625
# (la guarda de aislamiento lo bloquea, y el proveedor se prueba explícitamente).
if os.environ.get("REDPILL_TESTING") != "1":
	try:
		_flm_url = os.environ.get("FLM_BASE_URL", "http://localhost:52625")
		_flm_model = os.environ.get("FLM_MODEL", "qwen3:8b")
		_npu_provider = FastFlowLMInferenceProvider(base_url=_flm_url, model=_flm_model)
		if _npu_provider.is_available():
			ProviderRegistry.register_inference_provider("npu", _npu_provider)
			logger.info(f"[NPU] FastFlowLM provider registered: {_flm_url} ({_flm_model})")
	except Exception:
		pass


class ForkServerInferenceProvider(BaseInferenceProvider):
	"""Adaptador de provider sobre `RuntimeServer` (AD-049).

	Los perfiles anclados a un runtime no-python (`PTQ1_0`, `PQ2_0`, `i2_s`) no
	pueden servirse en proceso con llama-cpp-python. `RuntimeServer` ya levanta el
	`llama-server` del runtime declarado, resuelve modelo/contexto/plan de KV/ngl
	desde el perfil y lleva el ciclo de vida (health real, log en el error,
	apagado con liberación de VRAM).

	Aquí sólo se expone el contrato de provider para que quien consume no sepa
	cuál hay detrás: **ni el daemon ni el Job Manager cambian cuando cambia el
	motor**. No se reimplementa el ciclo de vida; duplicarlo fue el primer intento
	y era peor que el original.
	"""

	def __init__(
		self,
		profile_name: str,
		*,
		ctx: Optional[int] = None,
		kv_type: Optional[str] = None,
		variant: Optional[str] = None,
		extra_args: Optional[List[str]] = None,
		unload_daemon: bool = False,
	):
		self.profile_name = profile_name
		self.ctx = ctx
		self.kv_type = kv_type
		self.variant = variant
		self.extra_args = list(extra_args or [])
		self.unload_daemon = unload_daemon
		self._srv: Optional[Any] = None

	def _server(self) -> Any:
		"""Servidor vivo, arrancándolo si hace falta. Idempotente."""
		from red_pill.inference.runtime_server import RuntimeServer

		if self._srv is None or not self._srv.is_running():
			self._srv = RuntimeServer(
				self.profile_name,
				ctx=self.ctx,
				kv_type=self.kv_type,
				variant=self.variant,
				extra_args=self.extra_args,
				unload_daemon=self.unload_daemon,
			).start()
		return self._srv

	def is_available(self) -> bool:
		try:
			self._server()
			return True
		except Exception as e:
			logger.warning(f"[FORK-PROVIDER] '{self.profile_name}' no disponible: {e}")
			return False

	def stop(self) -> None:
		if self._srv is not None:
			try:
				self._srv.stop()
			except Exception as e:
				logger.warning(f"[FORK-PROVIDER] fallo al parar: {e}")
		self._srv = None

	def generate(self, prompt: str, **kwargs) -> str:
		messages = kwargs.get("messages")
		if not messages:
			messages = []
			system_prompt = kwargs.get("system_prompt")
			if system_prompt:
				messages.append({"role": "system", "content": system_prompt})
			messages.append({"role": "user", "content": prompt})
		message = self.chat(
			messages,
			temperature=float(kwargs.get("temperature", 0.3)),
			max_tokens=int(kwargs.get("max_tokens", 1024)),
		)
		return str(message.get("content") or "")

	def stream(self, prompt: str, **kwargs) -> Iterator[str]:  # pragma: no cover - streaming pendiente
		yield self.generate(prompt, **kwargs)

	def chat(
		self,
		messages: List[Dict[str, Any]],
		*,
		tools: Optional[List[Dict[str, Any]]] = None,
		tool_choice: Optional[str] = None,
		temperature: float = 0.3,
		max_tokens: int = 1024,
		response_format: Optional[Dict[str, Any]] = None,
		timeout: int = 600,
	) -> Dict[str, Any]:
		payload = self._server().chat(
			messages,
			max_tokens=max_tokens,
			temperature=temperature,
			tools=tools,
			tool_choice=tool_choice,
			response_format=response_format,
			timeout=float(timeout),
		)
		choices = payload.get("choices") or [{}]
		return choices[0].get("message") or {}


def provider_for_profile(resolved: Any) -> Optional[BaseInferenceProvider]:
	"""Devuelve el provider que corresponde al runtime declarado en el perfil.

	Un perfil con `runtime: llama_cpp_fork` (PTQ1_0, PQ2_0, i2_s) no puede servirse
	en proceso: devuelve un provider que delega en `RuntimeServer`. El resto
	devuelve `None` y sigue por el camino stock (llama-cpp-python en proceso).
	"""
	from red_pill.core.runtime_registry import RuntimeRegistry

	# `runtime` es el dict ya resuelto; el id es `runtime_id` (str).
	runtime_id = getattr(resolved, "runtime_id", None) or RuntimeRegistry.default_id()
	entry = RuntimeRegistry.get(runtime_id) or {}
	if entry.get("kind") != "llama_cpp_fork":
		return None
	profile_name = getattr(resolved, "profile_name", None)
	if not profile_name:
		raise RuntimeError(
			f"perfil con runtime '{runtime_id}' sin `profile_name`: RuntimeServer resuelve "
			"modelo, contexto y plan de KV desde el perfil, no desde aquí"
		)
	return ForkServerInferenceProvider(
		profile_name,
		ctx=getattr(resolved, "n_ctx", None),
		kv_type=getattr(resolved, "kv_cache_type", None),
		extra_args=getattr(resolved, "extra_server_args", None) or [],
	)
