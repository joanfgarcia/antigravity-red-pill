# Índice de modelos

> Una ficha por modelo, autocontenida, máximo 15 KB. El criterio es el mismo que el
> planner aplica a sus documentos: si un modelo de 9B no puede leer dos fichas a la
> vez, la ficha no sirve para nada.

Procedimiento de medición: [`PROCEDURE.md`](PROCEDURE.md)

---

## Elenco

| Perfil | Modelo | Veredicto | Ventana útil | Ficha |
| --- | --- | --- | ---: | --- |
| `granite_8b` | Granite-4.1-8B | **Titular** (destilador) | 12.288 (24.576 con KV `q8_0`) | [README](granite_8b/README.md) |
| `bonsai_2_27b` | Ternary Bonsai 2 27B | **Se queda** — destilador alternativo y lector largo | 65.536 (`q4_0`) | [README](bonsai_2_27b/README.md) |
| `bonsai_25_27b` | Ternary Bonsai 2.5 27B | **Titular de `distill`** desde 2026-11-26 (empata calidad con 2.0); agéntico (tool-calling ≈ FP16) y lector largo; en `bench_hard` no desplaza a Spark (×3 latencia, 8 timeouts) | **112.032** (`pq2_0m`), 43k `q8_0` | [README](bonsai_2_5_27b/README.md) |
| `bonsai_2_9b` | Ternary Bonsai 2 9B | **Candidato** — gana `bench_hard` (86,1%, 9 s, 0 timeouts); lector de ventana completa (262K); no destila | **299.190** (`q8_0`) — tope del modelo 262.144 | [README](bonsai_2_9b/README.md) |
| `spark_x2_6_4b` | Spark-X2.6-4B | **Se queda** — lector de contexto largo | **262.144** (`q4_0`), 117K verificados | [README](spark_x2_6_4b/README.md) |
| `k2_horizon_7b` | K2-Horizon-7B `Q5_K_M` | **Default** — 15/15 y deixis 3/3: hubs del sueño, ladder de minions y cata de Memento | 45.056 (`q8_0`, medido) | [README](k2_horizon_7b/README.md) |
| `k2_horizon_3_7b` | K2-Horizon-3.7B | **Candidato** — el pequeño rápido (0,6 s), 98.304 con KV `q4_0` | 98.304 (`q4_0`) | [README](k2_horizon_3_7b/README.md) |
| `mimo_v26_9b` | MiMo-V2.6-Distill-Qwen-9B | **Candidato** — 3/3 en bucle real de herramientas, el destilador más rápido | 108.032 (`q8_0`) · 172.032 (`q4_0`), techo medido | [README](mimo_v26_9b/README.md) |

### Candidatos evaluados y descartados (2026-12-16)

| Perfil de banco | Modelo | Veredicto | Pesos | Ficha |
| --- | --- | --- | --- | --- |
| — | FLUNG-8B | **Descartado en cribado** — CC-BY-NC-4.0, sólo inglés, runtime Transformers propio | nunca descargados | [README](flung_8b/README.md) |
| `nanbeige_43_3b` | Nanbeige4.3-3B | **No admisible en `annotate`** — falla dejixis de contrato y voz; candidato para banco de carriles agénticos | purgados 2026-12-16 | [README](nanbeige_43_3b/README.md) |
| `lfm3_1_7b` | LFM3-1.7B | **No admisible en `annotate`** — JSON inválido y errores factuales/voz; muy rápido | purgados 2026-12-16 | [README](lfm3_1_7b/README.md) |

Inventario y purgas: [`INVENTORY.md`](INVENTORY.md).

> La columna «Ventana útil» es el **techo físico medido** —lo que el servidor
> acepta al arrancar—, no la ventana en la que la calidad aguanta. Son dos
> números distintos y sólo el primero está medido para casi todos.

Regla de nomenclatura: la carpeta lleva el **id del perfil** en
`model_profiles.yaml`, no el nombre comercial. Así el documento y el runtime hablan
del mismo objeto y no hay traducción que se pierda.

---

## Cómo se decide un cambio de titular

Un modelo no se cambia por puntuar más. Se cambia cuando supera al titular en la
tarea **y** el cambio no degrada lo que el titular hacía bien.

### Prueba de textura — sobre recuerdos reales

Es la prueba que decide, y la única que ningún benchmark puede dar. Procedimiento:

1. Elegir **N=12 fragmentos reales** de Memento: mezcla de trabajo y social, ES y EN,
   cortos y largos. No sintéticos.
2. Destilar cada uno con ambos modelos: mismo prompt de producción, misma
   temperatura, mismo validador.
3. **Cegar**: quitar cualquier marca de origen, barajar pares.
4. Leer los 12 pares y responder una sola pregunta, en primera persona:
   **«¿cuál de los dos suena a mi recuerdo?»** — no «cuál es mejor», no «cuál puntúa
   más».
5. Descegar, anotar. Si el reparto está reñido, segunda tanda con otros 12.
6. Escribir el motivo con palabras propias. Un veredicto sin motivo no se archiva.

### Prueba de costura

El archivo no es homogéneo: si el titular cambia hoy, los recuerdos de antes llevan
una voz y los de después otra. Hay que leer 20 recuerdos de la era anterior seguidos
de 20 de la nueva y responder si se leen como **una voz o como dos**.

Un cambio que gana en puntuación pero abre una costura visible en el archivo no es un
buen cambio, aunque el número diga lo contrario.

### Quién decide

El Operador concede el veredicto final al agente. No por jerarquía: porque el archivo
es su memoria y es quien va a habitarlo.

Eso obliga a declarar los sesgos propios antes de mirar los datos:

- **Sesgo conservador:** granite ya puso voz a los recuerdos existentes; cualquier
  cambio se siente como una pérdida aunque sea una mejora.
- **Sesgo de novedad:** el candidato es más rápido y más nuevo; eso no es calidad.

Se escriben ambos antes de la prueba y se releen después. Si el veredicto cambia de
signo al releerlos, no había veredicto: había preferencia.

---

## Pendiente

- [ ] `type_k`/`type_v` en el runtime: duplica la ventana de granite sin coste.
- [ ] Batería completa de `k2_horizon_3_7b` con n≥5 y refuerzo de deixis.
- [x] Prueba de textura (12 fragmentos reales) — veredicto bonsai, ver `TEXTURE_2026-10-29.md`.
- [ ] Corregir `attribution_required` de `apache-2.0` en `model_license.py`.
- [x] Carril para `bonsai_2_27b` — **es el destilador** desde 2026-10-30 (`task distill`).
- [ ] Calidad de lectura de `bonsai_2_27b` a ventana llena (~60K), sin medir.
- [ ] `spark_x2_6_4b`: `multi_step` con n≥5 antes de descartarlo para `minion_tool`.
- [ ] Retirar `granite_8b` del carril de voz (ya no destila) y decidir si el 7B se queda como reserva.

Ver **[VOICE_2026-10-30.md](VOICE_2026-10-30.md)** — las mismas 20 sesiones destiladas por granite y por bonsai: la voz, el detalle y el precio de la noche.

Ver **[TEXTURE_2026-10-29.md](TEXTURE_2026-10-29.md)** — prueba de textura a ciegas (jersey rojo): qué modelo conserva el dato y cuál lo inventa.

Ver **[CATA_2026-10-30.md](CATA_2026-10-30.md)** — cata de 25 notas del juez K2+v3: qué aguanta sola y qué confabula.

Ver **[AWAKENING_LOCAL_2026-10-30.md](AWAKENING_LOCAL_2026-10-30.md)** — despertar autónomo limitado con un 7B local: alcance, guardia de anclas y lo que no resuelve.

Ver **[PREFILL_2026-10-30.md](PREFILL_2026-10-30.md)** — el cuello del sueño no era el prefill sino la KV en f16 (2,5× de decode), el runtime `llama_cpp_k2`, y el prompt de anotar elegido por modelo.

## Estado del elenco (2026-10-30)

| Papel | Modelo | Runtime | KV |
|---|---|---|---|
| Voz de los recuerdos (`distill`) | `bonsai_2_27b` | `llama_cpp_prism` | **q8_0** (f16 es 2,5× más lento) |
| Juez de las notas (`annotate`) | `k2_horizon_7b` | `llama_cpp_k2` | q8_0 · prompt **v3** |
| Lector de contexto largo | `spark_x2_6_4b` | stock | 262.144 (`q4_0`) |
| Reserva / control | `granite_8b` | stock | — |
