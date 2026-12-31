"""Samantha on-demand — llamada local al router con la task ``conversation``.

El router es el único gobernador de modelos: Samantha ya no sondea puertos ni
arranca un ``llama-server`` efímero en red-pill. Resuelve task → model_id y
llama al seam ``inference_client``; si el router falla devuelve ``None`` y el
llamante aplica su fallback.
"""

import logging
from typing import Optional

from red_pill.core.inference_client import InferenceClient
from red_pill.core.task_models import task_generate

logger = logging.getLogger(__name__)

_REQUEST_TIMEOUT_S = 60
TASK = "conversation"


def _call_llm(
	prompt: str,
	system_prompt: str = "",
	max_tokens: int = 300,
	temperature: float = 0.0,
) -> Optional[str]:
	"""Una llamada chat al router con la conducta de la task ``conversation``."""
	try:
		response = task_generate(
			InferenceClient(timeout=_REQUEST_TIMEOUT_S),
			TASK,
			prompt,
			system=system_prompt or None,
			max_tokens=max_tokens,
			temperature=temperature,
			seed=-1,
			stop=["<|im_end|>", "<|endoftext|>"],
			timeout=_REQUEST_TIMEOUT_S,
		)
		content = str(response or "").strip()
		return content or None
	except Exception as e:
		logger.error(f"[Samantha] LLM request failed: {e}")
		return None


def invoke(
	prompt: str,
	system_prompt: str = "",
	max_tokens: int = 300,
	temperature: float = 0.0,
) -> Optional[str]:
	"""Invoca Samantha vía router local; None si el motor no está disponible."""
	return _call_llm(prompt, system_prompt, max_tokens, temperature)
