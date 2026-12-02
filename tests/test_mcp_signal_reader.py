"""El lector oficial de señales no puede esconder un WARNING activo.

2-dic-2026: pedía 10 puntos a Qdrant **sin orden**; con 11 señales vivas, el
`jobs_degraded` recién inyectado no salió en la primera lectura. Ahora ordena por
intensidad y, si recorta, lo dice.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from red_pill import mcp_server


def _punto(nombre: str, intensidad: float) -> MagicMock:
	p = MagicMock()
	p.payload = {
		"name": nombre,
		"content": nombre,
		"intensity": intensidad,
		"criticality": "WARNING",
		"created_at": "2026-12-02T00:00:00+00:00",
	}
	return p


async def test_ordena_por_intensidad_y_avisa_del_recorte():
	puntos = [_punto(f"ruido_{i}", 1.0) for i in range(24)] + [_punto("jobs_degraded", 3.0)]
	manager = MagicMock()
	manager.client.scroll.return_value = (puntos, None)

	with patch("red_pill.memory.MemoryManager", return_value=manager):
		salida = await mcp_server.handle_fetch_signal_memories({})

	texto = salida[0].text
	assert "jobs_degraded" in texto
	assert texto.index("jobs_degraded") < texto.index("ruido_")
	assert "y 5 señal(es) más" in texto


async def test_cabe_todo_sin_avisar_de_recorte():
	manager = MagicMock()
	manager.client.scroll.return_value = ([_punto("a", 2.0), _punto("b", 1.0)], None)

	with patch("red_pill.memory.MemoryManager", return_value=manager):
		salida = await mcp_server.handle_fetch_signal_memories({})

	assert "señal(es) más" not in salida[0].text
	assert "a" in salida[0].text and "b" in salida[0].text
