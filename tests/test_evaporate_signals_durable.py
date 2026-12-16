"""Un borrado de dolor sin `wait` no es un borrado.

Caso medido (5-dic-2026 09:28): `setup_torch` imprimió «Pain signal cleared» y un
minuto después el punto seguía vivo en `signal_memories`, con el mismo
`created_at`. Qdrant aplica los updates de forma asíncrona: sin `wait=True` la
llamada vuelve con un «aceptado», y si el proceso muere o el contenedor reinicia
(replay de WAL) el dolor resucita. `evaporate_signals` además daba por curado
con un `retrieve` previo, sin comprobar el estado posterior.
"""

import uuid

from red_pill.memory import MemoryManager


def _point_id(name: str) -> str:
	return str(uuid.UUID(__import__("hashlib").sha256(name.encode("utf-8")).hexdigest()[:32]))


class FakeClient:
	def __init__(self, present=(), apply_delete=True):
		self.present = set(present)
		self.apply_delete = apply_delete
		self.deletes = []

	def retrieve(self, collection_name, ids):
		return [object() for i in ids if i in self.present]

	def delete(self, collection_name, points_selector, wait=None):
		self.deletes.append(wait)
		if wait is not True or not self.apply_delete:
			return
		self.present -= set(getattr(points_selector, "points", []))


def _manager(client):
	mm = object.__new__(MemoryManager)
	mm.client = client
	return mm


class TestEvaporateSignalsDurable:
	def test_borra_con_wait_y_confirma(self):
		name = "cuda_cortex_failure"
		client = FakeClient(present=[_point_id(name)])
		assert _manager(client).evaporate_signals(name) == 1
		assert client.deletes == [True], "el delete debe ir con wait=True"
		assert _point_id(name) not in client.present

	def test_ausente_no_llama_a_delete(self):
		client = FakeClient(present=[])
		assert _manager(client).evaporate_signals("cuda_cortex_failure") == 0
		assert client.deletes == []

	def test_no_canta_cura_si_el_punto_sigue_ahi(self):
		name = "cuda_cortex_failure"
		client = FakeClient(present=[_point_id(name)], apply_delete=False)
		assert _manager(client).evaporate_signals(name) == 0

	def test_reset_total_va_con_wait(self):
		client = FakeClient(present=[_point_id("a"), _point_id("b")])
		assert _manager(client).evaporate_signals(None) == 1
		assert client.deletes == [True]
