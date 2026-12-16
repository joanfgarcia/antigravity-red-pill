import logging
from typing import Any, Dict, List, Optional

# Force CPU to avoid CUDA library mismatch in BERT (handled via device="cpu" in pipeline)
# os.environ["CUDA_VISIBLE_DEVICES"] = "-1"

logger = logging.getLogger(__name__)

# Singleton for the emotion classifier to avoid reloading
_classifier = None
_model_failed = False


def get_emotions(text: str, top_k: int = 3, threshold: float = 0.2) -> List[Dict[str, Any]]:
	"""
	Detect multiple emotions in text.
	Returns a list of {label, score}.
	"""
	global _classifier, _model_failed

	if _model_failed:
		return []

	try:
		if _classifier is None:
			from red_pill.core import hf_policy

			# La política se fija antes de importar transformers (hf_hub congela
			# HF_HUB_OFFLINE al importarse). Con HF_OFFLINE=1 la carga es de
			# caché: ni HEAD de frescura ni descarga en caliente.
			hf_policy.apply_env()
			model_name = "boltuix/bert-emotion"
			pretrained_kwargs = hf_policy.pretrained_kwargs()

			from transformers import AutoModelForSequenceClassification, AutoTokenizer, pipeline

			logger.info(  # pragma: no cover
				f"Loading BERT-Emotion model ({model_name}) on CPU"
				+ (" [offline]" if pretrained_kwargs else "")
				+ "..."
			)
			tokenizer = AutoTokenizer.from_pretrained(model_name, **pretrained_kwargs)  # pragma: no cover
			model = AutoModelForSequenceClassification.from_pretrained(model_name, **pretrained_kwargs)  # pragma: no cover
			_classifier = pipeline(  # pragma: no cover
				"text-classification",
				model=model,
				tokenizer=tokenizer,
				device="cpu",
				top_k=top_k,
			)

		results = _classifier(text)
		if isinstance(results, dict):
			results = [results]

		# Flatten if nested
		if results and isinstance(results[0], list):
			results = results[0]

		filtered = [{"label": str(r["label"]).lower(), "score": float(r["score"])} for r in results if float(r["score"]) >= threshold]
		return filtered
	except Exception as e:
		_model_failed = True
		logger.warning(f"Multi-emotion model missing/failed (disabling module): {e}")
		return []


def get_emotion(text: str) -> Optional[str]:
	"""Legacy single-emotion detector."""
	emotions = get_emotions(text, top_k=1)
	if emotions:
		return str(emotions[0]["label"])
	return None


EMOTION_CHROMA_MAP = {
	"happiness": "yellow",
	"love": "orange",
	"surprise": "cyan",
	"neutral": "gray",
	"sadness": "blue",
	"fear": "purple",
	"anger": "red",
	"disgust": "green",
	"shame": "purple",
	"guilt": "blue",
	"confusion": "cyan",
	"desire": "orange",
	"sarcasm": "yellow",
}


def get_chroma_for_emotion(emotion: str) -> str:
	if not emotion:
		return "gray"
	return EMOTION_CHROMA_MAP.get(emotion.lower(), "gray")
