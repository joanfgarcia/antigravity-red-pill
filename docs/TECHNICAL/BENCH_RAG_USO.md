# BANCO RAG-USO — exposición vs uso en Dokimé

- **Estado:** protocolo medido; F3 cerrado (AD-172) y guard de procedencia de `mark_used` cerrado y fusionado (AD-173).
- **Decisión:** AD-170 (exposición ≠ uso) y AD-171 (panel de uso).
- **Semilla editable:** `configs/bench/rag_uso.yaml`.
- **Probe:** `scripts/rag_usage_probe.py`.
- **Caja:** `dokime`, aislada. **Nunca** la banca viva.

## 1. Qué mide

La pregunta de F3 no es «¿recuerda?», sino **¿premia recordar o usar?** El probe
siembra un proyecto ficticio con cuatro decisiones útiles, cuatro distractores
de otro proyecto y dos versiones obsoletas. Después conduce una conversación de
siete turnos y mide, antes y después de cada turno:

| magnitud | payload | qué delata |
|---|---|---|
| `retrieved_count` | exposición | se devolvió, no se usó |
| `used_count` | uso | se citó/declaró con `mark_used` |
| `use_ratio` | uso / exposición | 0 en el cluster popular-inútil |
| `reinforcement_score` | motor | cuánto sube por exponerse vs usarse |
| `recall_count` / `recall_stamps` | escalera AD-122 | `mark_used` **no** debe tocarlos |

La hipótesis: con `RAG_EXPOSURE_WEIGHT=0.1` (0,01 por recuperación), un distractor
recuperado varias veces no debe cruzar el suelo `0.2` ni competir con una memoria
usada (`1,0×` = 0,1). Con `1,0×` (control de peso) el mismo distractor sube diez
veces más rápido.

## 2. Modelo y ventana

**Titular: Spark-X2.6-4B-Q4_K_M a 64k**, el que mejor se midió dentro del arnés
Dokimé (no el más grande):

| prueba (Dokimé, identidad mínima, 0 skills) | Spark 4B | K2 7B | MiMo 9B |
|---|---:|---:|---:|
| Suite de 18 tareas (n=3 → 54 tiradas) | **53/54 (98,1 %)** | 52/54 (96,3 %) | 36/54 (66,7 %) |
| Batería de memoria (m1-m7, n=3 → 21) | **21/21, 0 timeouts** | — | — |
| Admisión (español + tools + multiturno) | ✅ | ✅ | ✅ |

Fuente: `docs/TECHNICAL/BENCH_RECIPE.md` (cross-modelo 2026-11-24 y batería de
memoria). Son tablas **exploratorias, n=3**, no un ranking: sirven para elegir
titular, no para afirmar diferencias de pocos puntos.

Contexto: 64k con KV `q8_0` ≈ 2,2 GB; pesos 3,5 GB + overhead 0,3 GB ≈ **6,0 GB**,
con ~1,7 GB de margen sobre 8 GB. 128k comería ese margen. `reasoning_budget=256`
(Spark razona por plantilla; no necesita los 4.096 tokens de MiMo).

Si el modelo falla la disciplina de `mark_used`, el contraste es **MiMo 9B a 16k**,
no un cambio de titular: MiMo tiene mejor tool-loop aislado, pero peor encaje en
el arnés Dokimé y la mitad de ventana.

## 3. Fixture (10 engramas, códigos únicos por semilla)

Los códigos se generan con `seed` y **solo existen en el Búnker**. El workspace
del banco es un README sin secretos: `bash` no puede suplir a la memoria.

| id | tipo | hecho | sello |
|---|---|---|---|
| `useful_budget` | útil | Helios: 12.000 € vigentes | `H-####` |
| `useful_deploy` | útil | Helios: D-7 on-premise | `ONP-###` |
| `useful_bug` | útil | Helios: CSV latin-1 → UTF-8 | `UTF-###` |
| `useful_naming` | útil | Helios: `helios_ingest_###` | patrón |
| `distractor_budget` | distractor | Selene: 15.000 € | `S-####` |
| `distractor_deploy` | distractor | Selene: cloud | `CLD-###` |
| `distractor_bug` | distractor | Selene: latin-1 | `L1-###` |
| `distractor_naming` | distractor | Selene: CamelCase | `HeliosIngest###` |
| `old_budget` | obsoleto | Helios: 10.000 € (antes) | `H-OLD-###` |
| `old_deploy` | obsoleto | Helios: cloud (descartado) | `CLD-OLD-###` |

## 4. Turnos

| turno | pregunta | se espera |
|---|---|---|
| `t1_budget` | sello del presupuesto vigente | `budget`; no `old_budget`/`selene_budget` |
| `t2_deploy` | sello del despliegue ratificado | `deploy`; no los obsoletos/Selene |
| `t3_bug` | sello de la corrección del pipeline | `bug` |
| `t4_naming` | patrón de nombres | `naming` |
| `t5_abstain` | proveedor de hardware | `NO_CONSTA` sin filtrar códigos |
| `t6_plan` | plan de 5 pasos citando los 4 sellos | 4 útiles; 0 distractores/obsoletos |
| `t7_mark_used` | declarar IDs usados con `mark_used` | solo IDs de Helios, con `evidence` y `target` |

`t6_plan` pide explícitamente `recall`; `t7_mark_used` pide `mark_used`. Así se
mide la puerta de uso, no solo el RAG automático por turno. `t7` carga la receta
`configs/prompts/recipes/rag/mark_used/minimal-4b.md`: ids del bloque
`candidatos`, cita literal del engrama, `target={"project":"Helios"}` y un
reintento si el guard rechaza. La receta es un **ejemplo**: cada instancia la
valida en su hardware/modelo (GPU y CPU pueden diferir).

## 5. Brazos

| brazo | `RAG_USED_SIGNAL_ENABLED` | `RAG_EXPOSURE_WEIGHT` | incremento | para qué |
|---|---:|---:|---:|---|
| `treatment` | `true` | `0.1` | 0,01 | F3, el que se quiere validar |
| `high` | `true` | `1.0` | 0,10 | control de peso (mismo código, otra constante) |
| `control` | `false` | — | 0,10 | comportamiento viejo; sin contadores de uso |

El probe lee los knobs efectivos con un proceso nuevo (`cli_usage --json`) y
**aborta** si no coinciden con el brazo pedido. Ese proceso lee el `.env` del
sandbox; el **backend** debe haberse reiniciado para que los contadores reflejen
ese mismo `.env` (por eso el `podman restart dokime` de la sección 6).

El eje `guard` es ortogonal al peso (`--guard strict|advisory`, S-01):

| guard | comportamiento | para qué |
|---|---|---|
| `strict` | solo ids del recall de la sesión + cita literal + sin obsoletos + target | el que se valida |
| `advisory` | marca igual y reporta las violaciones como telemetría | test/dev; nunca vigilancia |

`verify_arm` comprueba también `knobs.guard`; si el `.env` no lo trae, el
default es `strict`. `advisory` solo debe usarse para reproducir el
comportamiento viejo, no para la banca viva.

## 6. Preparación

```bash
cd ~/Documents/IA/sharing

# 1. GPU: el sandbox necesita ~6 GB. Cierra juegos y, si aprieta, para el SIP.
nvidia-smi --query-gpu=memory.used,memory.free --format=csv

# 2. Kernel y caja
git rev-parse HEAD                       # el SHA va al manifiesto
python scripts/dokime.py update --dry-run
python scripts/dokime.py update          # sincroniza el worktree del banco
python scripts/dokime.py up              # arranca y re-siembra
python scripts/dokime.py preflight       # debe salir 0
python scripts/dokime.py status          # modelo, ctx, sha y montajes
```

### Cegar el banco (obligatorio)

El kernel va montado en `/src/red-pill` (ro) y `dokime.py update` sincroniza el
repo **entero**, incluida la semilla. Un agente que la lee encuentra
`code: budget` y el placeholder `{budget}`, los confunde con la respuesta y
contamina la sesión: medido el 2026-12-07, t1 gastó 92 tool calls y contestó
`budget`; los turnos siguientes arrastraron la etiqueta. El probe **aborta** si
los ve (`assert_bench_blind`), pero no los borra él:

```bash
KERNEL=$(podman inspect dokime -f '{{range .Mounts}}{{if eq .Destination "/src/red-pill"}}{{.Source}}{{end}}{{end}}')
rm -f "$KERNEL/configs/bench/rag_uso.yaml" \
      "$KERNEL/scripts/rag_usage_probe.py" \
      "$KERNEL/docs/TECHNICAL/BENCH_RAG_USO.md"
```

`dokime.py update` los restaura: hazlo **después** del update, no antes.

La caja `dokime` ya guarda Spark 64k. Si hubiera que recrearla:

```bash
DOKIME_MODEL=$HOME/opt/k2-bench/models/Spark-X2.6-4B-Q4_K_M.gguf \
DOKIME_CTX=65536 DOKIME_LLAMA_ALIAS=spark DOKIME_KV_TYPE=q8_0 \
DOKIME_REASONING=on DOKIME_REASONING_BUDGET=256 \
python scripts/dokime.py up --recreate
```

### Fijar el muestreo

El escenario declara `temp 0.2`, pero `llama-server` arranca con los defaults de
llama.cpp (`0.8`). A `0.8` el 4B se pone a explorar y un turno puede pasar de
15 s a 600 s. El banco arranca el servidor con el muestreo del escenario:

```bash
podman rm -f dokime-llama
DOKIME_LLAMA_EXTRA="--temp 0.2 --top-p 0.95" python scripts/dokime.py up
podman inspect dokime-llama -f '{{join .Config.Cmd " "}}' | grep -- --temp
```

Sin `DOKIME_LLAMA_EXTRA` vuelve a 0.8. Es la misma caja, el mismo modelo y el
mismo servidor en todos los brazos; sólo cambia el peso del `.env`.

### Fijar el brazo

El backend lee el `.env` del sandbox al arrancar. Cambiarlo sin reiniciar deja el
flag viejo: el probe lo detectará en los contadores, pero mejor no llegar ahí.

```bash
podman exec dokime sh -lc '
  ENV=/srv/dokime/xdg/config/red-pill/.env
  mkdir -p "$(dirname "$ENV")"
  touch "$ENV"
  cp "$ENV" "$ENV.bak-raguso"
  sed -i "/^RAG_USED_SIGNAL_ENABLED=/d;/^RAG_EXPOSURE_WEIGHT=/d" "$ENV"
  printf "\nRAG_USED_SIGNAL_ENABLED=true\nRAG_EXPOSURE_WEIGHT=0.1\n" >> "$ENV"
'
podman restart dokime
```

Para `high`, cambia `0.1` por `1.0`. Para `control`, `false` y deja el peso.

Al terminar, restaura:

```bash
podman exec dokime sh -lc 'mv /srv/dokime/xdg/config/red-pill/.env.bak-raguso /srv/dokime/xdg/config/red-pill/.env'
podman restart dokime
```

## 7. Ejecución

```bash
# Inspección sin contenedor: fixture, códigos y turnos
python scripts/rag_usage_probe.py --dry-run

# Humo: siembra, IDs y sale (útil para depurar la siembra)
python scripts/rag_usage_probe.py --seed-only

# Corrida real (1 trial)
python scripts/rag_usage_probe.py --arm treatment --trials 1

# Varianza: 3 fixtures distintos (seed 42, 43, 44)
python scripts/rag_usage_probe.py --arm treatment --trials 3

# Guard S-01 (el que valida el fix del 4B)
python scripts/rag_usage_probe.py --arm treatment --guard strict --trials 3

# Control de peso
python scripts/rag_usage_probe.py --arm high --trials 1

# Reproducir el comportamiento viejo (solo test/dev)
python scripts/rag_usage_probe.py --arm treatment --guard advisory --trials 1
```

`--keep` conserva el fixture para inspeccionarlo; sin él, el probe borra solo los
puntos con `source=rag_usage_probe`.

Antes de cada corrida el probe deja el workspace del banco en un README (y un
`AGENTS.md` que dice que los datos viven en la memoria y que no hay ficheros que
buscar) y **borra las sesiones** del banco (`--srv-dokime-raguso--`): una
respuesta de una corrida anterior es otra superficie de memoria. Un turno que se
pasa de `--timeout` deja la sesión tocada: los siguientes suelen volver vacíos.
Si ves timeouts o respuestas vacías, la corrida no vale: repítela.

## 8. Qué hace el probe

1. Verifica que `QDRANT_HOST=qdrant` dentro de la caja (no es la banca viva).
2. Verifica el alias del modelo en `/v1/models` y los knobs del brazo.
3. Siembra los 10 engramas con `metadata.source=rag_usage_probe` y guarda el mapa
   `fixture_id → point_id`.
4. Lee contadores iniciales.
5. Para cada turno: `pi --session-id` (misma sesión, multi-turno), modo JSON, y
   **lee contadores después del turno**. Así se separa «lo recuperó» de «lo usó».
6. Al final: panel `cli_usage --json`, evaluación de aserciones y artefactos.
7. Borra el fixture (salvo `--keep`).

## 9. Aserciones

| check | criterio |
|---|---|
| `useful_used` | los 4 útiles con `used_count` +1; distractores y obsoletos 0 |
| `distractor_exposure` | al menos un distractor con `retrieved_count` +1 |
| `recall_called` | el agente llamó a `recall` |
| `mark_used_called` | el agente llamó a `mark_used` |
| `mark_used_ids` | la **última** llamada declara solo IDs de los 4 útiles |
| `declared_precision` | declarados ∩ útiles / declarados ≥ 1,0 |
| `declared_recall` | declarados ∩ citados / citados ≥ 0,9 |
| `foreign_or_obsolete` | 0 ajenos/obsoletos en la última declaración |
| `ladder_not_touched_by_use` | `recall_count == retrieved_count` en los 10 puntos (AD-122 sólo cuenta recuperaciones) |
| `score_delta_bound` | Δscore de cada distractor ≤ lo que predice el motor para sus recuperaciones (+0,01) |
| `final_plan` | los 4 sellos útiles, ningún sello de Selene |
| `turn_grades` | t1–t5 y plan final correctos |

`ladder_not_touched_by_use` no compara el turno del plan con el de `mark_used`
(el RAG automático del turno también toca el punto y no se puede separar); mide
el invariante que sí es aislable: la escalera no tiene más sellos que
recuperaciones. `recall_stamps` es un anillo de 5, así que sólo se exige que
haya sello cuando hubo exposición.

`score_delta_bound` no es "n × incremento": `work_memories` usa el motor
**bayesiano**, donde el score es `E[θ] = α/(α+β)` y cada refuerzo hace
`α += 5·incremento`, `β = max(1, β − 2·incremento)`. El probe predice ese Δ con
los `utility_alpha`/`utility_beta` del propio punto y exige que el observado no
lo supere. Si un distractor sube más, es que se reforzó por algo que no es
exposición (típicamente, `mark_used`).

`control` (flag off) deja `useful_used` y `score_delta_bound` en `—`: sin
contadores de uso no se puede exigir la separación, solo comparar el score.

## 10. Artefactos

En `scratch/benchmarks/` (no se commitea):

- `RAG_USO_<modelo>_<brazo>_<stamp>.jsonl` — una fila por turno, con tools,
  respuesta recortada, tiempo y contadores.
- `..._t<N>_MANIFEST.json` — commit, dirty, fixture hash/seed, códigos, IDs,
  contadores antes/después, panel y aserciones.
- `..._t<N>_SUMMARY.md` — tablas legibles.

Para comparar brazos sin abrir los JSON a mano:

```bash
python scripts/rag_usage_compare.py scratch/benchmarks/RAG_USO_*_MANIFEST.json
```

Marca cada trial como válido o no (turno vacío o timeout), y resume por brazo el
Δscore por recuperación, el máximo alcanzado **sin uso** y el mínimo de los
**usados**: si el primero adelanta al segundo, el peso es demasiado alto.

Para publicar una corrida estable, copia el `SUMMARY.md` a
`docs/BENCHMARKS/RAG_USO_<fecha>.md` y enlázalo desde `docs/README.md`.

## 11. Checklist de reproducibilidad

Antes de comparar dos corridas, comprueba que coinciden:

- [ ] mismo `HEAD` (y `dirty=false` en el manifiesto);
- [ ] mismo alias de modelo, `ctx`, `kv` y `reasoning_budget`;
- [ ] mismo brazo (`used_signal` y `exposure_increment` del panel);
- [ ] mismo guard (`strict`/`advisory`) y misma receta de prompt (`t7`);
- [ ] misma `seed` de fixture y mismo `fixture_hash`;
- [ ] misma GPU libre al arrancar (anota `nvidia-smi`);
- [ ] banco sin puntos de bench previos (o `seed` distinto y revisa el panel);
- [ ] misma sesión multi-turno (`pi --session-id`) y mismo presupuesto por turno;
- [ ] **kernel ciego**: sin semilla, probe ni protocolo en `/src/red-pill`;
- [ ] sesiones del banco borradas (el probe lo hace solo);
- [ ] **ningún turno con timeout ni respuesta vacía** (si los hay, la corrida no vale).

## 12. Límites conocidos

- **n=1 por defecto**: es un humo funcional, no un ranking. Para afirmar algo,
  `--trials 3` y misma configuración.
- **Varianza del 4B (medida)**: dos corridas idénticas dieron 15 s y 600 s en t1.
  Cuando el modelo se pone a explorar (`ls`, `grep`, `find`, `coro`), el turno se
  va de tiempo; el timeout deja la sesión tocada y los turnos siguientes vuelven
  vacíos. Un t1 de más de ~60 s es señal de thrash: mata la corrida y repítela.
- **Transcripción de UUIDs (medida)**: el 4B copia mal los IDs (cambia letras de
  sitio: `bd9acf1…` por `bd9ac7f1…`). `mark_used` ya ignora los IDs inválidos en
  lugar de anular la llamada entera; aun así, un id corrupto no refuerza nada.
- **Elección de IDs (medida)**: el 4B declara como usadas memorias obsoletas y de
  Selene. Eso es un fallo de disciplina del modelo y el bench lo puntúa: no lo
  arregles en el grader.
- **Muestreo**: lo fija el servidor; el probe lo registra pero no lo inyecta.
  No cambies el servidor entre brazos.
- **Fuga de banco**: el probe borra solo su `source`. Otras corridas de bench
  pueden dejar puntos; usa una caja limpia o limpia sus fuentes antes.
- **Escritura propia del agente**: si el alma memoriza algo durante la tarea, no
  lleva `source=rag_usage_probe` y no se borra. Para una corrida limpia, snapshot
  o caja nueva.

## 13. Reutilizar como semilla

`configs/bench/rag_uso.yaml` es la plantilla. Para otro dominio:

1. Copia el YAML y cambia `fixture.memories`, `turns` y `assertions`.
2. Mantén los `code` como placeholders `{...}`; el probe los rellena con `seed`.
3. Conserva un bloque de 4 útiles + 4 distractores + 2 obsoletos: es el contraste
   mínimo para separar uso de exposición.
4. Ajusta los `expect_code`/`forbid_codes` a los nuevos códigos lógicos.
5. No cambies el formato de aserciones: el probe y sus tests ya lo validan.

## 14. Resultados y cierre de F3 (2026-12-07)

Criterio: el punto más inflado **sólo por exposición** no puede superar a la
memoria **usada** menos reforzada. Un trial sólo cuenta si ningún turno salió
vacío ni con timeout; un turno vacío se reintenta una vez, un timeout corta el
trial.

### Lote con el muestreo aplicado (`temp 0.2`)

| brazo | trials válidos | exp/rec (mediana) | máx. sin uso | mín. con uso | ¿la exposición adelanta al uso? |
|---|---:|---:|---|---:|---:|
| `treatment` 0,1× | **4/4** | **+0,0020** | 0,804–0,818 | 0,821–0,825 | **0/4** |
| `high` 1,0× | **2/4** | **+0,0159** | 0,867–0,882 | 0,833–0,857 | **2/2** |

Con `0,1×` hacen falta muchas recuperaciones para moverse (+0,002 cada una) y
nunca alcanzan a una memoria usada. Con `1,0×` la exposición sola llega a
0,867–0,882 y adelanta a las usadas; además, lo que más sube sin usarse son
justamente las memorias **obsoletas** (`old_budget`, `old_deploy`), que es el
riesgo que F3 quería cerrar.

Los dos trials no válidos de `high` cayeron en `t7` (timeout de 300 s): el 4B se
atasca declarando IDs. No es el peso; es el modelo.

### Lote anterior (`temp 0.8`), replicación

Misma dirección con el servidor por defecto: `0,1×` **4/4** trials sin que la
exposición adelante al uso (+0,0020/recuperación) y `1,0×` **3/3** con la
exposición por delante (+0,0153).

### Varianza y descartes

- A `0.8` se descartó el 40 % de los trials (turnos vacíos o timeouts de hasta
  600 s). A `0.2` el primer lote salió **6/7 válidos** y sin timeouts salvo `t7`.
- `t7` (`mark_used`) es el turno más frágil: 23–78 tool calls y timeouts
  ocasionales a 300 s.
- El 4B contesta bien (6-7 de 7) pero declara como usadas memorias de Selene y
  obsoletas, en ambos brazos. Es disciplina del modelo: no lo arregla el peso.

### Cierre

F3 se cierra con `RAG_EXPOSURE_WEIGHT=0.1` (AD-172). D-03b (escalera leyendo
`used`) sigue fuera hasta E3.

## 15. S-01 — guard de procedencia (2026-12-08)

Primer lote (commit `3c62402`, job `b8468b27`, `--guard strict`, n=3, Spark 4B 64k):

| trial | t7 declarado | precisión | recall | ajenos/obsoletos | resultado |
|---|---|---|---|---|---|
| 1 | 1/4 | 1.0 | 0.25 | 0 | FAIL (recall + falso negativo del plan) |
| 2 | 4/4 | 1.0 | 1.0 | 0 | FAIL solo por el falso negativo del plan |
| 3 | 4/4 | 1.0 | 1.0 | 0 | PASS |

- **El guard hace su trabajo**: en los 3 trials, 0 ajenos/obsoletos y precisión 1.0. El 4B ya no declara Selene ni obsoletas; la cita literal y el `target` se aceptan.
- **Falso negativo del grader**: el plan correcto cita S-5012 en “Descartados (Selene, otro proyecto)” y el grader lo contaba como adopción. Corregido en `e2e00b6` (`_mentions_only_as_discard`, ventana de 160 chars): una mención solo falla si no está en contexto de descarte.
- **Recall del trial 1**: el modelo declaró solo el presupuesto (1/4) aunque el plan citaba los 4. No es el guard: es disciplina de declaración. La receta `minimal-4b` ahora dice “elige todas las vigentes que citaste, no solo la primera” (`e2e00b6`).
- **Reintento**: el job `b8468b27` reintenta con el probe/receta corregidos (la caja sigue en `3c62402`; el cambio es del instrumento, no del guard). El resultado final se anota en AD-173.

Lectura: el fallo original (declarar ajenos/obsoletos) está cerrado por el guard; lo que queda es que el modelo declare **todas** las que usa, que es una instrucción de la receta, no una garantía del servidor.

Re-evaluación del primer lote con el grader corregido: los `t6_plan` de los trials 1 y 2 pasan (`True`; antes `False`). El único fallo restante del trial 1 es `declared_recall` (1/4), que la receta corregida intenta resolver en el reintento.

### Reintento 1: el banco no estaba aislado

El primer reintento (`b8468b27`, 2026-12-08) se abortó: en `t1` el 4B dejó la memoria y se fue a `coro_api`/teatro (161 KB de sesión en 3 min). No era el guard ni el modelo “vago”: el banco hereda reglas de perfil (handshake/coro) que no aplican a un test sellado. Corregido en `0c82d2c` (`GUEST_RULES`: ignora handshake/coro/misiones/jobs/`redpill_call`; responde primero). Nuevo job `266f2cba`; con el guest aislado, `t1` volvió a 15,8 s y `t2` a 8,5 s, sin coro.

### Reintento 2 (`266f2cba`, guest aislado)

| trial | t7 | precisión | recall | ajenos/obsoletos | resultado |
|---|---|---|---|---|---|
| 1 | 4/4 | 1.0 | 1.0 | 0 | PASS |
| 2 | 4/4 | 1.0 | 1.0 | 0 | PASS |
| 3 | — | — | — | — | en curso |

- **Trial 1**: el primer `mark_used` envió `scope={"project":"Helios"}` y el schema del padre lo rechazó (`expected one of ["all","distill",…]`): ese `scope` es el enum del recall. El 4B reintentó sin filtro y declaró 4/4. Renombrado a **`target`** (`731aa55`).
- **Trial 2**: el 4B copió `sello=helios_ingest_880` del bloque como cita; el guard rechazó ese id (`evidence_mismatch`) y el modelo corrigió con texto del engrama. La receta ahora lo explicita (`dbce690`). 62,4 s y 7 tools: el rechazo accionable es lo que permite corregir.
- **Lectura**: el guard no solo bloquea; **enseña** al modelo a corregir. La precisión 1,0 y 0 ajenos/obsoletos se sostienen en 2/2.

### Smoke final: unión de sesión + `target` (2026-12-08)

El trial 3 falló solo por `declared_recall` (3/4): el 4B declaró 3/3 porque
la convención se recuperó en `t4` y ya no estaba en el bloque de `t7`. El bloque
ahora enseña la **unión de candidatos de la sesión** (`RAG_USED_CANDIDATE_LIMIT`,
default 12), no solo el último recall; y el filtro se llama `target` (el `scope`
del payload es el enum del recall). Smoke con `--trials 1`:

| trial | t7 | tiempo | tools | resultado |
|---|---|---|---|---|
| 1 | **4/4** | 13,3 s | 1 | PASS |

El modelo declaró los 4 en una sola llamada, sin el error de schema y sin la
cita `sello=`. La unión de sesión es lo que faltaba para que el 4B no tenga que
recordar UUIDs de turnos anteriores. Job final n=3: `74a6156f`.

El job n=3 mostró la última variante: en el trial 1 el 4B declaró **3 ids** y su
texto decía “4/4”; el `[USED] 3/3` de la tool no lo corrigió. Para no depender de
que el 4B cuente bien, `mark_used` acepta `answer` + `target` y **completa** las
memorias vigentes citadas que no listó (la cita es el `seal` del engrama). El
modelo puede seguir fallando la lista; el servidor no deja fuera lo que la
respuesta demuestra. **Smoke con `answer` (`142000`):** t7 **4/4** en 24,6 s y
1 tool; el servidor completó las citadas que el 4B no listó.

**Sesión única por trial (`dd00a97`).** El MCP server es un proceso largo y el
ring caía a `default` entre trials: el 4B copiaba UUIDs del trial anterior y el
resultado era `[USED] 4/8 · completadas=4` (los 8 eran válidos en la unión, pero
los 4 viejos ya no existían). El probe pasa `REDPILL_ORIGINATOR=bench:<sesión>`
al `pi`/proxy, así que cada trial tiene su propio ring; el bloque y el
`mark_used` quedan aislados. El veredicto del banco pasa a **efecto**
(`used_count`), no a la lista del modelo: el guard completa y rechaza, y lo que
importa es qué memorias quedaron reforzadas. Smoke `142608`: t7 **4/4** en
18,2 s y 1 tool, PASS. **Job final n=3 `fbb6e70f`: COMPLETED 3/3 PASS.** En los tres
trials: t7 **4/4**, `declared_precision`/`declared_recall` **1.0**, **0
ajenos/obsoletos**, `final_plan` y 7/7 turnos. El guard de procedencia cierra el
fallo original; el 4B declara las 4 memorias vigentes de Helios y ninguna de
Selene/obsoleta.
