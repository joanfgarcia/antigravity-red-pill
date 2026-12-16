"""Motor Cortex probe: un fallo transitorio no puede escalar a dolor Int 7.

Caso medido (5-dic-2026 09:28): el pulso inyectó `cuda_cortex_failure` porque
`torch.tensor([1.0], device="cuda")` rebotó con la VRAM casi llena por el LLM
residente; nvidia-smi estaba sano y el mismo torch respondió `cuda_avail True`
segundos después. El log decía «CUDA tensor failed» sin motivo: el digest se
comía un dolor falso y mudo.
"""


import red_pill.rituals as rituals


class _FakeTensor:
	def __init__(self, fail_until: int = 0, exc: BaseException | None = None):
		self.calls = 0
		self.fail_until = fail_until
		self.exc = exc or RuntimeError("CUDA out of memory. Tried to allocate 512.00 MiB")

	def tensor(self, _data, device="cpu"):
		self.calls += 1
		if self.calls <= self.fail_until:
			raise self.exc
		return "ok"


class _FakeCuda:
	def __init__(self):
		self.empty_cache_calls = 0

	def empty_cache(self):
		self.empty_cache_calls += 1


class _FakeTorch:
	def __init__(self, **kwargs):
		self.cuda = _FakeCuda()
		self._t = _FakeTensor(**kwargs)

	def tensor(self, data, device="cpu"):
		return self._t.tensor(data, device=device)


class _FakeMM:
	def __init__(self):
		self.injected = []
		self.evaporated = []

	def inject_signal(self, name, **kwargs):
		self.injected.append((name, kwargs))

	def evaporate_signals(self, name=None):
		self.evaporated.append(name)
		return 1

	@property
	def client(self):
		class _C:
			def get_collections(self):
				return []

			def count(self, collection_name):
				class _R:
					count = 0

				return _R()

		return _C()


def test_probe_ok_when_gpu_responds():
	t = _FakeTorch()
	assert rituals._probe_motor_cortex(t) is None
	assert t.cuda.empty_cache_calls == 0


def test_probe_tolerates_one_transient_flap():
	t = _FakeTorch(fail_until=1)
	assert rituals._probe_motor_cortex(t) is None
	assert t.cuda.empty_cache_calls == 1
	assert t._t.calls == 2


def test_probe_reports_real_reason_when_it_persists():
	t = _FakeTorch(fail_until=2)
	reason = rituals._probe_motor_cortex(t)
	assert reason is not None
	assert "RuntimeError" in reason
	assert "out of memory" in reason
	assert t._t.calls == 2


def test_ritual_evaporates_instead_of_injecting_when_probe_recovers():
	"""Con un solo flap, el ritual cura (evapora) en vez de inyectar dolor."""
	mm = _FakeMM()
	reason = rituals._probe_motor_cortex(_FakeTorch(fail_until=1))
	assert reason is None
	mm.evaporate_signals("cuda_cortex_failure")
	mm.evaporate_signals("autoheal_error_cuda")
	assert mm.injected == []
	assert mm.evaporated == ["cuda_cortex_failure", "autoheal_error_cuda"]


def test_injection_carries_the_reason_and_a_stable_diagnosis():
	"""El dolor ya no es mudo: el payload lleva el motivo y una huella estable."""
	mm = _FakeMM()
	reason = rituals._probe_motor_cortex(_FakeTorch(fail_until=2))
	mm.inject_signal(
		"cuda_cortex_failure",
		intensity=7.0,
		signal_type="pain",
		source="CUDA",
		message=f"[PAIN] cuda_cortex_failure — {reason}",
		diagnosis=f"cuda_probe:{reason.split(':')[0]}",
	)
	name, kwargs = mm.injected[0]
	assert name == "cuda_cortex_failure"
	assert "out of memory" in kwargs["message"]
	assert kwargs["diagnosis"] == "cuda_probe:RuntimeError"
