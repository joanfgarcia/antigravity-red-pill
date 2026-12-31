"""Pydantic schemas for distiller parameters YAML validation."""

from pydantic import BaseModel, Field


class DistillEngramParams(BaseModel):
	temperature: float = Field(default=0.1, ge=0.0, le=2.0)
	max_retries: int = Field(default=2, ge=1, le=10)
	provider_alias: str = Field(default="router")
	prompt_file: str = Field(default="distiller_v3.txt")


class SynthesizeHubV2Params(BaseModel):
	temperature: float = Field(default=0.1, ge=0.0, le=2.0)
	provider_alias: str = Field(default="router")
	prompt_file: str = Field(default="hub_synthesis_v2.txt")
	# Tope de generación por llamada. No es un recorte de texto: es el
	# presupuesto de salida del modelo. Sin él, un modelo con thinking (Spark)
	# genera hasta llenar el contexto (16k tokens) y trunca la respuesta.
	max_tokens: int = Field(default=2048, ge=64, le=8192)
	# Si el llamador fija un `model` por llamada (híbrido/bake-off), usar la
	# temperatura y samplers del PERFIL de ese modelo en vez de los del task.
	# Sin esto, el path de producción ignoraba la receta oficial del modelo.
	use_model_sampling: bool = Field(default=False)
	# Respaldos de la task `hub` si el titular no puede cargar (VRAM/503). Deben
	# ser candidatos de la task en task_profiles.yaml (K1). Pegajoso dentro de
	# la síntesis: el primero que responde sirve al resto de la sesión.
	fallback_models: list[str] = Field(default_factory=list)


class ClassifyCategoryParams(BaseModel):
	temperature: float = Field(default=0.0, ge=0.0, le=2.0)
	provider_alias: str = Field(default="router")
	prompt_file: str = Field(default="classify_category.txt")


class DistillSessionAnchorsParams(BaseModel):
	temperature: float = Field(default=0.1, ge=0.0, le=2.0)
	max_tokens: int = Field(default=1024, ge=64, le=8192)
	prompt_file: str = Field(default="session_anchors.txt")


class DistillerParamsConfig(BaseModel):
	distill_engram: DistillEngramParams = Field(default_factory=DistillEngramParams)
	synthesize_hub_v2: SynthesizeHubV2Params = Field(default_factory=SynthesizeHubV2Params)
	classify_category: ClassifyCategoryParams = Field(default_factory=ClassifyCategoryParams)
	distill_session_anchors: DistillSessionAnchorsParams = Field(default_factory=DistillSessionAnchorsParams)
