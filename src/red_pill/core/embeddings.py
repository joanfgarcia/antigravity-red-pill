import logging
from typing import Any, List, Optional

import red_pill.config as cfg

logger = logging.getLogger(__name__)


class EmbeddingEngine:
	"""Handles text vectorization using FastEmbed / ONNX models."""

	def __init__(self, config: Any = None):
		self.cfg = config if config else cfg
		self.encoder: Optional[Any] = None

	def get_vector(self, text: str) -> List[float]:
		"""Optimized vector retrieval strictly in-band."""
		if self.encoder is None:
			try:
				import os

				from red_pill.core import hf_policy

				# La política se fija ANTES de importar fastembed: la librería
				# importa huggingface_hub, que congela HF_HUB_OFFLINE al cargarse.
				hf_policy.apply_env()
				local_only = hf_policy.local_files_only()

				from fastembed import TextEmbedding

				cache_path = getattr(self.cfg, "FASTEMBED_CACHE_PATH", None)
				providers = [self.cfg.EXECUTION_PROVIDER] if getattr(self.cfg, "EXECUTION_PROVIDER", None) else None

				if cache_path and os.path.exists(cache_path):
					try:
						self.encoder = TextEmbedding(
							model_name=self.cfg.EMBEDDING_MODEL,
							cache_dir=cache_path,
							local_files_only=True,
							providers=providers,
						)
					except Exception as e:
						if local_only:
							# HF_OFFLINE=1 prohíbe la descarga sobre demanda: el
							# fallo es real y debe verse, no resolverse por la
							# espalda del operador yendo al Hub.
							raise RuntimeError(
								f"[EMBEDDINGS] El modelo {self.cfg.EMBEDDING_MODEL} no se pudo cargar de la caché "
								f"local ({cache_path}) y HF_OFFLINE=1 prohíbe descargarlo. Refresca la caché con "
								f"`scripts/hf_model_refresh.py` o arranca un proceso con HF_OFFLINE=0."
							) from e
						logger.warning(f"[EMBEDDINGS] Offline load failed ({e}); falling back to standard load.")
						self.encoder = TextEmbedding(
							model_name=self.cfg.EMBEDDING_MODEL,
							cache_dir=cache_path,
							local_files_only=False,
							providers=providers,
						)
				else:
					self.encoder = TextEmbedding(
						model_name=self.cfg.EMBEDDING_MODEL,
						cache_dir=cache_path,
						local_files_only=local_only,
						providers=providers,
					)
			except ImportError:
				raise RuntimeError("FastEmbed library is missing. All semantic memory operations are blocked.")

		assert self.encoder is not None
		vectors = list(self.encoder.embed([text]))
		if not vectors:
			raise IndexError(f"Embedding model returned no vectors for text: {text[:50]}...")

		v_item: Any = vectors[0]
		if hasattr(v_item, "tolist"):
			return list(v_item.tolist())
		return list(v_item)
