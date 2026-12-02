"""
CascadeBridge — execution bridge with an ordered fallback cascade.

Wraps a list of BridgeTarget (backend + model + effort). prompt() tries each
target in order and returns the first result with quota (res.ok). If the list is
empty it raises NoModelsConfigured; if every target fails it raises
AllModelsExhausted carrying the per-target errors so the caller can surface the
pertinent error to the user.

This is the runtime of the configured cascade (config.TELEGRAM_BRIDGE_CASCADE);
the inbox/Telegram worker builds it via factory.create_cascade_bridge(). When no
cascade is configured the worker falls back to the single IDE_BACKEND bridge, so
this code path only runs when the operator opts in.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, List, Optional, Tuple

from .base import AgentBridge, BackendType, BridgeCapabilities, ConversationResult

if TYPE_CHECKING:
	from red_pill.config import BridgeTarget

logger = logging.getLogger(__name__)


def _label(target: "BridgeTarget") -> str:
	"""Human-readable target label, e.g. 'claude/opus' or 'agy/default'."""
	return f"{target.backend}/{target.model or 'default'}"


class CascadeError(Exception):
	"""Base for cascade execution failures."""


class NoModelsConfigured(CascadeError):
	"""The cascade has no targets configured (empty list)."""


class AllModelsExhausted(CascadeError):
	"""Every target in the cascade failed — no model available / with quota.

	`errors` is the ordered list of (target, error_message) so the caller can
	build a user-facing message with the pertinent reason per model. `failures`
	keeps the structured `ConversationResult` (failure_class/consumed/tokens) so
	the AWAKENING budget can decide from evidence, not from a string.
	"""

	def __init__(self, errors: List[Tuple["BridgeTarget", str]], failures: Optional[list] = None):
		self.errors = errors
		self.failures = list(failures or [])
		detail = "; ".join(f"{_label(t)}: {e}" for t, e in errors) or "no targets"
		super().__init__(f"all cascade targets failed → {detail}")


class BudgetExhausted(CascadeError):
	"""Not enough time left to start another target (AWAKEN-003).

	Raised BEFORE building/launching a target when `deadline_at - now` is below
	`min_remaining_ratio × total`. The message is killed instead of burning the
	leftovers on a model that cannot finish. `failures` carries the attempts
	already made so the caller can record whether they consumed LLM.
	"""

	def __init__(
		self,
		errors: List[Tuple["BridgeTarget", str]],
		*,
		remaining_s: float,
		total_s: float,
		threshold_s: float,
		failures: Optional[list] = None,
	):
		self.errors = errors
		self.failures = list(failures or [])
		self.remaining_s = remaining_s
		self.total_s = total_s
		self.threshold_s = threshold_s
		super().__init__(f"budget exhausted: {remaining_s:.0f}s remaining < {threshold_s:.0f}s threshold (total {total_s:.0f}s)")


class CascadeBridge(AgentBridge):
	"""AgentBridge that tries an ordered list of targets, first-with-quota wins."""

	def __init__(
		self,
		targets: "List[BridgeTarget]",
		name: str = "cascade",
		origin: Optional[str] = None,
		*,
		continuity_id: Optional[str] = None,
		mission_id: Optional[str] = None,
		parent_mission_id: Optional[str] = None,
		originator: Optional[str] = None,
		role: Optional[str] = None,
		job_id: Optional[str] = None,
	):
		self._targets: "List[BridgeTarget]" = list(targets or [])
		self._name = name
		# Origin propagates to each built target so headless runs can be tagged
		# (e.g. "awakening") for the autonomous cron's idle heuristic.
		self._origin = origin
		self._identity = {
			key: value
			for key, value in {
				"continuity_id": continuity_id,
				"mission_id": mission_id,
				"parent_mission_id": parent_mission_id,
				"originator": originator,
				"role": role,
				"job_id": job_id,
			}.items()
			if value
		}

	def _build(self, backend: str, **kwargs) -> AgentBridge:
		# Lazy import to avoid a factory ↔ cascade import cycle.
		from .factory import create_bridge

		if self._origin:
			kwargs.setdefault("origin", self._origin)
		kwargs.update(self._identity)
		return create_bridge(backend, **kwargs)

	def _primary_bridge(self) -> Optional[AgentBridge]:
		"""First target that constructs successfully (for non-prompt delegation)."""
		for t in self._targets:
			try:
				return self._build(t.backend)
			except Exception as e:
				# NEVER swallow this silently: a failed construction degrades
				# get_capabilities() to GRPC and the caller may route into the
				# legacy Antigravity path without any trace of the real cause.
				logger.error(f"[CascadeBridge:{self._name}] {_label(t)} failed to construct: {e}")
				continue
		return None

	def get_capabilities(self) -> BridgeCapabilities:
		bridge = self._primary_bridge()
		if bridge is not None:
			return bridge.get_capabilities()
		return BridgeCapabilities(backend=BackendType.GRPC)

	def prompt(
		self,
		text: str,
		*,
		model: str = "flash",
		effort: Optional[str] = None,
		cwd: Optional[str] = None,
		timeout: int = 300,
		deadline_at: Optional[float] = None,
		min_remaining_ratio: Optional[float] = None,
	) -> ConversationResult:
		"""Try each target in order; return the first ok result.

		Raises NoModelsConfigured if the cascade is empty, AllModelsExhausted
		(with per-target errors) if every target fails, or BudgetExhausted when
		the total deadline (AWAKEN-003) leaves less than `min_remaining_ratio ×
		timeout` for another target.

		`deadline_at` is an ABSOLUTE wall-clock timestamp (epoch seconds), not a
		duration: a queue retry running in another process inherits the same
		deadline and the budget is not restarted. Without `deadline_at` the
		method keeps the legacy per-target semantics (each target gets its own
		`t.timeout or timeout`).
		"""
		if not self._targets:
			raise NoModelsConfigured(f"no bridge targets configured in {self._name}")

		total_s = float(timeout)
		ratio = 0.5 if min_remaining_ratio is None else float(min_remaining_ratio)
		threshold_s = ratio * total_s

		errors: List[Tuple["BridgeTarget", str]] = []
		failures: list = []
		for t in self._targets:
			if deadline_at is not None:
				remaining = max(0.0, float(deadline_at) - time.time())
				if remaining < threshold_s:
					logger.warning(
						f"[CascadeBridge:{self._name}] budget exhausted before {_label(t)}: "
						f"{remaining:.0f}s left < {threshold_s:.0f}s (total {total_s:.0f}s)"
					)
					raise BudgetExhausted(
						errors,
						remaining_s=remaining,
						total_s=total_s,
						threshold_s=threshold_s,
						failures=failures,
					)
				effective_timeout = int(max(1.0, min(t.timeout or remaining, remaining)))
			else:
				effective_timeout = t.timeout or timeout

			try:
				build_kwargs = {}
				if t.backend == "opencode" and t.server_url:
					build_kwargs["server_url"] = t.server_url
				bridge = self._build(t.backend, **build_kwargs)
			except Exception as e:
				logger.warning(f"[CascadeBridge] {_label(t)} unavailable: {e}")
				errors.append((t, f"backend unavailable: {e}"))
				failures.append(
					(
						t,
						ConversationResult(
							conversation_id="",
							response="",
							error=f"backend unavailable: {e}",
							failure_class="spawn_error",
							consumed=False,
						),
					)
				)
				continue

			try:
				res = bridge.prompt(
					text,
					model=(t.model or model),
					effort=(t.effort or effort),
					cwd=cwd,
					timeout=effective_timeout,
				)
			except Exception as e:  # un bridge que no devuelve result no mata el cascade
				logger.warning(f"[CascadeBridge] {_label(t)} raised: {e}")
				res = ConversationResult(
					conversation_id=getattr(e, "session_id", "") or "",
					response="",
					error=str(e),
					failure_class=getattr(e, "failure_class", None) or "bridge_error",
					consumed=getattr(e, "consumed", None),
				)
			if res.ok:
				logger.info(f"[CascadeBridge] served by {_label(t)}")
				return res

			logger.warning(f"[CascadeBridge] {_label(t)} failed: {res.error}")
			errors.append((t, res.error or "unknown error"))
			failures.append((t, res))

		raise AllModelsExhausted(errors, failures)

	def continue_conversation(
		self,
		text: str,
		*,
		conversation_id: str = "",
		previous_response_len: int = 0,
		timeout: int = 300,
	) -> ConversationResult:
		bridge = self._primary_bridge()
		if bridge is None:
			raise AllModelsExhausted([(t, "backend unavailable") for t in self._targets])
		return bridge.continue_conversation(text, conversation_id=conversation_id, previous_response_len=previous_response_len, timeout=timeout)

	def health_check(self) -> bool:
		"""True if any target in the cascade is reachable."""
		for t in self._targets:
			try:
				if self._build(t.backend).health_check():
					return True
			except Exception:
				continue
		return False
