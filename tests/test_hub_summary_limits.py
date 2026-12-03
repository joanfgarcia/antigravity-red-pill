"""Límites del summary relativos al número de ideas (2026-12-03).

Un tope fijo de 1.000 chars es 100/idea para 10 ideas; el maestro real mide
~172 chars/idea (p95 236; 6 ideas compactadas = 2.065, 344/idea; 10 ideas = 2.839). El tope se hace relativo con floor
y cap: 400/idea (hard) y 200/idea (target), cap 3.000/2.400.
"""

from red_pill.metabolism.distiller import (
	_hub_summary_hard_limit,
	_hub_summary_target_chars,
	count_hub_ideas,
)
from red_pill.metabolism.hub_synthesis import HUB_SYNTH_VERSION, is_stale_hub


def _summary(n: int, chars: int = 280) -> str:
	"""n frases de `chars` chars, cada una >20 (idea contable)."""
	return " ".join("x" * (chars - 1) + "." for _ in range(n))


def test_count_hub_ideas() -> None:
	assert count_hub_ideas("") == 0
	assert count_hub_ideas(_summary(10)) == 10


def test_hard_limit_relative_to_ideas() -> None:
	assert _hub_summary_hard_limit(_summary(2)) == 1000  # floor
	assert _hub_summary_hard_limit(_summary(4)) == 1600
	assert _hub_summary_hard_limit(_summary(10)) == 3000  # 10 * 300
	assert _hub_summary_hard_limit(_summary(40)) == 3000  # cap


def test_target_relative_to_ideas() -> None:
	assert _hub_summary_target_chars(_summary(2)) == 800  # floor
	assert _hub_summary_target_chars(_summary(4)) == 800
	assert _hub_summary_target_chars(_summary(10)) == 2000
	assert _hub_summary_target_chars(_summary(40)) == 2400  # cap


def test_is_stale_hub_uses_relative_hard_limit() -> None:
	title = "t"
	# 10 ideas / 2.800 chars: antes caía por el fijo 1.000; ahora pasa.
	assert not is_stale_hub(
		{
			"hub_synth_version": HUB_SYNTH_VERSION,
			"hub_title": title,
			"content": title + "\n" + _summary(10),
		}
	)
	# 40 ideas / 11.200 chars: supera incluso el cap 3.000.
	assert is_stale_hub(
		{
			"hub_synth_version": HUB_SYNTH_VERSION,
			"hub_title": title,
			"content": title + "\n" + _summary(40),
		}
	)
