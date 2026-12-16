# FLUNG-8B — ficha de cribado

> **Descartado en la puerta de cribado (2026-12-16)**: licencia CC-BY-NC-4.0,
> artefacto de investigación no apto para producción, entrenado casi todo en
> inglés y sin evaluación en español, runtime propio sin GGUF/llama.cpp. **No se
> descargaron pesos.**

Modelo de Black Forest Labs (FLUX) que lleva los *flow models* a texto: genera
bloques de 128 tokens en paralelo (hasta ~6,5 tokens por forward). **7,9B**
parámetros (9,0B con embeddings), transformers `model.safetensors`, post-entrenado
para chat; paper arXiv:2612.06003.

- Repo: <https://huggingface.co/black-forest-labs/flung-8b> (SHA `38e2406e`)
- Licencia: **CC-BY-NC-4.0** (sólo investigación no comercial; la card dice
  explícitamente «not intended for commercial use or production deployment»)
- Idiomas: la card dice **entrenado mayoritariamente en inglés y código; otros
  idiomas no evaluados**
- Runtime: `transformers` con `trust_remote_code` y librerías propias
  (`modeling_flung.py`, `generation_flung.py`), sin GGUF ni soporte en los
  builds de llama.cpp del puesto
- Pesos: no descargados (rechazo previo); si alguna vez se investiga en un
  banco de laboratorio, pesa ~16 GB en BF16 y no entra en el flujo de 8 GB con
  el resto del elenco

## Motivos de rechazo

1. **Licencia**: CC-BY-NC-4.0 no permite uso comercial ni despliegue de
   producción; es un artefacto de investigación.
2. **Idioma**: sin evaluación en castellano; entrenado principalmente en inglés
   y código.
3. **Runtime**: no es GGUF ni llama.cpp; exigiría un camino Python/Transformers
   separado del daemon y del `RuntimeServer`, con `trust_remote_code`.
4. **Encaje de tarea**: el carril `annotate` necesita JSON estricto y castellano
   con deixis controlada; no hay evidencia de ninguna de las dos cosas.

## Veredicto

Descartado para `annotate` y para el elenco local. Se conserva esta ficha como
constancia del cribado; no hay perfil ni pesos en el puesto.
