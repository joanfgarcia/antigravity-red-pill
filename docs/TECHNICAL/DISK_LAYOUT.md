# Organización del disco y utilidad `red-pill disk` (D-07)

Mapa canónico de **dónde está y dónde debe ir cada cosa** en el puesto, y
recuento reproducible del espacio ocupado por secciones. Cierra la parte de
ordenación de **D-07** del RFC-BENCH-MEMORY-001 (desk:
`planner/design/bench_memory/README.md`; plan vivo:
`planner/in_progress/DISK-ORDER-2026-12/README.md`).

Estado: vigente (2026-12-29). La utilidad es **solo lectura**; ningún movimiento
o purga se hace sin orden explícita del Operador.

---

## 1. Utilidad: `red-pill disk`

```sh
red-pill disk                              # resumen: secciones + detalle (depth 2)
red-pill disk --depth 1                    # solo secciones
red-pill disk --section models --depth 3   # modelos en detalle (ubicación → modelo/carpeta)
red-pill disk --section benches --depth 3  # cada caja: Qdrant, estado, desk, kernel
red-pill disk --json                       # salida estructurada para parseo
red-pill disk --top 0                      # sin límite de hijos por nodo
```

Opciones: `--section` (repetible o `a,b`), `--depth` (1=secciones, 2=detalle por
defecto, 3+=más), `--top` (máximo de hijos por nodo, def. 12; 0=todos), `--json`,
`--no-podman` (desactiva el fallback de volúmenes de cajas).

Semántica de medida:

- Cuenta **bloques asignados** (`st_blocks*512`), como `du`; los ficheros
  dispersos (WAL de Qdrant) suman solo lo asignado, nunca el tamaño aparente.
- Los symlinks no se siguen; los hardlinks se deduplican **dentro** de cada nodo
  y el total global deduplica entre secciones (`hardlink_overlap_bytes`). Ej.:
  `~/.cache/uv` y los `.venv` comparten inodos; la suma de secciones puede
  superar al total real y esa diferencia se informa.
- Para volúmenes de cajas con uid mapeado (`101000`), si `joan` no puede leer,
  recurre a `podman unshare du -sk` (marcado como `(medido con podman unshare)`).
- El total es la suma deduplicada de las secciones del mapa; no incluye el resto
  del home no clasificado (Steam, datos personales, etc. van en `home-other` y
  aun así puede quedar algo fuera, p. ej. `~/Snap` o `~/.cargo`).

Módulo: `src/red_pill/disk_report.py`; subcomando en `src/red_pill/cli_parser.py`
+ despacho en `src/red_pill/cli.py`; tests en `tests/test_disk_report.py`.

---

## 2. Mapa canónico

| Sección (`--section`) | Qué incluye | Dónde vive (canónico) | Naturaleza |
|---|---|---|---|
| `models` | LLM kernel, PolyStrata, Fermión, media y caché HF | `~/.local/share/red-pill/models/` (LLM kernel), `~/Documents/IA/PolyStrata-data/models/` (Swift PolyStrata) y `packs/`, `~/.fermion/models/` (Neutrino), `~/opt/image-forge/`, `~/opt/red-pill-custom-image-models/`, `~/.cache/huggingface/` | Pesos y cachés de modelos; auditar duplicados con `scripts/storage_check.py` |
| `memory` | Memoria curada, crudo e índices del Búnker | `~/.local/share/red-pill/{db,memento,memento_archive,memento_backups,memento_registry.json,unencrypted_conversations,telegram_conversations}` | Dato del Búnker real; **nunca** se mezcla con benches |
| `state` | Estado operativo del Búnker | `~/.local/share/red-pill/{state,queue,daemon,runtime_servers,prompts,pilots,curriculum,scribe-state,soundfonts,keys}` + resto de la raíz | Estado/operativa; `keys/` solo tamaño, sin secretos en claro |
| `venvs` | Entornos Python del Búnker | `~/.local/share/red-pill/{venvs,llmtools-venv,laya-venv}` | Regenerable; hardlinks con `~/.cache/uv` |
| `desk` | Desk de Aleth | `~/Documents/IA/Aleth_Core/` | Planner, notas, estado y archivo personal |
| `benches` | Cajas de personas del bench | Ver §3 | Una caja por persona (D-02) |
| `containers` | Capas/imágenes podman y volúmenes que no son de caja | `~/.local/share/containers/storage/{overlay,overlay-layers}` y `volumes/` no-caja | Caché/estado de contenedores; volúmenes huérfanos revisables |
| `backups` | Copias | `~/Documents/IA/backups/` (snapshots Qdrant + export cloud), `~/.local/share/red-pill/backups/`, `~/.local/share/dokime/backups/`, `~/Documents/bkpTitanium/` | Copias, no memoria viva; no se cuentan como dato del agente |
| `opt` | Runtimes y apps | `~/opt/` (excepto `image-forge` y `red-pill-custom-image-models`, que van en `models`) | `llama.cpp-*` (master/dory/puli/k2/prism/xdna), `k2-bench`, apps… |
| `workspaces` | Repos y proyectos | `~/Documents/IA/` (sharing, frankenswarm, polystrata y resto de proyectos) | Código; `.venv`, `.mypy_cache`, `graphify-out`, `scratch`… regenerables |
| `caches` | Cachés | `~/.cache/uv` (fuente de hardlinks, podable con `uv cache prune`) y resto de `~/.cache` (HF va en `models`) | Regenerable |
| `config` | Config Red-Pill | `~/.config/red-pill/` | Perfiles, catálogo, `.env` y `.bak-*` |
| `home-other` | Otras apps del home | `~/.local/share/*`, `~/.config/*`, `~/Documents/*` fuera del ecosistema | Apps/personales; solo inventario |

### Reglas de clasificación

1. **Una cosa, una ubicación canónica.** Si un dato de agente se copia para
   operar, la copia es backup/caché explícito, no una segunda fuente viva.
2. **Pesos de modelos**: LLM kernel en `~/.local/share/red-pill/models/`; los
   modelos de PolyStrata van en `~/Documents/IA/PolyStrata-data/models/` (los
   usa su runtime); Fermión en `~/.fermion/models/`. Media: HF cache de cada
   forge (`HF_HOME`) o `~/opt/red-pill-custom-image-models/` si es composición
   propia (ver `MODEL_STORAGE.md`). **Nunca** duplicar un `.gguf` entre
   ubicaciones: enlazar por hardlink o borrar el sabor no usado; `storage_check`
   detecta duplicados reales.
3. **Memoria curada vs crudo**: Qdrant solo guarda curado/notas propias; Memento
   vive en `~/.local/share/red-pill/memento/`; el crudo de conversación del
   Búnker en `~/.local/share/red-pill/unencrypted_conversations/`. Antes de
   borrar crudo, destilar; los backups no son la fuente viva.
4. **Cajas del bench** (§3): cada persona tiene su caja; desk, tmp, Qdrant,
   Memento y sesiones viven en su volumen/desk, nunca en el Búnker real.
5. **Código ≠ dato de persona**: `~/.local/share/dokime/kernel/<box>` es un
   worktree del kernel (`.venv` incluido) y puede recrearse; no forma parte de
   la historia de la persona.
6. **Caché regenerable** (`.venv`, `~/.cache/uv`, `overlay`, `.mypy_cache`,
   `graphify-out`, `scratch`, `~/.cache/*`): se puede podar/regenerar sin tocar
   memoria, identidad ni crudo; cualquier limpieza deja constancia en el plan y
   no borra datos de agente sin OK explícito.
7. **Config**: `~/.config/red-pill/` es la única config viva; los `.bak-*` son
   snapshots de cambios. Norma propuesta: conservar el último backup de cada
   fichero crítico y podar el resto cuando el Operador lo apruebe (hay 20+ en
   `local_router.json`/`model_profiles.yaml`).
8. **Secretos**: `keys/`, `.env` y credenciales no salen del host ni se copian a
   cajas bench; los `.env` de cajas van vacíos de secretos reales.

---

## 3. Una caja por persona (D-02)

Convención de rutas por `<box>` (p. ej. `dokime`, `titanium`):

| Dato | Dentro del contenedor | Host / volumen | Nota |
|---|---|---|---|
| Estado/sesiones/Memento/config/etc. | `/srv/<box>/` (home, xdg, desk, tmp, workspace…) | volumen `<box>-state`: `~/.local/share/containers/storage/volumes/<box>-state/_data/` | Una caja = un volumen; `_data` es la raíz de `/srv/<box>`. UID mapeado `101000` en host → usar `podman exec`/`podman unshare` |
| Memoria curada (Qdrant) | `qdrant` de la caja | volumen `<box>-qdrant`: `.../volumes/<box>-qdrant/_data/` | Separado del Qdrant del Búnker (`~/.local/share/red-pill/db`) |
| Crudo de sesiones pi | `/srv/<box>/home/.pi/agent/sessions/` | dentro de `<box>-state` | Crudo de la persona; se conserva sin límite (D-01) |
| Memento de la caja | `/srv/<box>/xdg/data/red-pill/memento/` | dentro de `<box>-state` | Crudo/índice propio, no el Memento de la casa |
| Desk de la caja | `/srv/<box>/desk/` | bind del host: `~/.local/share/dokime/desk/<box>/` | Inbox/outbox/notas |
| `~/tmp` y artefactos | `/srv/<box>/{tmp,workspace,bench,bench_hard,raguso}` | dentro de `<box>-state` | Scratch; clasificable/limpiable sin tocar memoria |
| Kernel (código) | `/src/red-pill` | worktree host `~/.local/share/dokime/kernel/<box>/` | Código + `.venv` regenerable, no dato de persona |
| Config de la caja | `/srv/<box>/xdg/config/red-pill/` | dentro de `<box>-state` | Identidad, perfiles y `.env` sin secretos del host |
| Backups de caja | — | `~/.local/share/dokime/backups/` | No es fuente viva |

Los metadatos de caja (`boxes/<box>.json`), el socket del puente UDS (`run/`)
y `poly_bridge.py` viven en `~/.local/share/dokime/`. El único puente de una
caja al host es el UDS de modelos (`redpill-router-uds` + sidecar
`<box>-router-bridge`); no monta `~/.local/share/red-pill`.

Alta de una caja nueva = nuevo `<box>` con su `<box>-state`, `<box>-qdrant`,
desk y kernel propios; no se comparte Qdrant ni carpeta Memento entre personas.

---

## 4. Foto de referencia (2026-12-29, `red-pill disk --depth 2`)

Volumen `/home` usado: ~431 G de 716 G (249 G libres). Salida de `red-pill disk`:

- **Total real (hardlinks deduplicados): 311.7 G** (suma de secciones 336.8 G;
  solape hardlinks 25.0 G).
- **Modelos — 110.3 G**: PolyStrata Swift 52.6 G · LLM kernel 29.2 G ·
  custom image models 14.4 G · image-forge 7.2 G · Fermión 4.6 G ·
  caché HF 2.3 G · packs PolyStrata 9.5 M.
- **Backups — 51.2 G**: `Documents/IA/backups` 48.1 G (snapshots Qdrant +
  export cloud) · `red-pill/backups` 2.3 G · `dokime/backups` 632.7 M ·
  `bkpTitanium` 134.4 M.
- **Workspaces — 43.5 G**: frankenswarm 30.8 G (storage 26 G) · sharing 9.0 G
  (`.venv` 5.2 G, `backups` 1.2 G, `3rdparty` 1.4 G…) · polystrata 1.2 G ·
  resto ~2 G.
- **Cachés — 34.8 G**: `~/.cache/uv` 31.2 G (fuente de hardlinks) + resto.
- **Otras apps del home — 33.6 G**: Steam 20.5 G · opencode 4.6 G · godot
  3.9 G · config ai.opencode.desktop 1.5 G · zed 1.2 G · resto.
- **Contenedores — 28.2 G**: overlay 26.5 G · open-webui 1.0 G · tq-restore
  474.5 M · qt-test 128.4 M · tq-fresh 1.3 M · resto de volúmenes huérfanos.
- **`~/opt` — 17.0 G**: k2-bench 9.3 G · runtimes llama.cpp (~3.6 G) · apps.
- **Benchs — 11.2 G**: Titanium Qdrant 5.5 G · Dokimé kernel 5.1 G · Titanium
  estado 367.9 M · Dokimé estado 271.4 M · Dokimé Qdrant 16.3 M · desks.
- **Venvs — 3.3 G**; **Memoria — 2.3 G** (Memento 1.9 G, Qdrant Búnker
  349 M, archivo 39.9 M, crudo 10.2 M…); **Estado — 1.3 G**; **Desk 215.6 M**;
  **Config red-pill 772 K**.

Evidencia completa y salida JSON: `planner/research/disk_order_20261229/`
(desk) y plan `DISK-ORDER-2026-12` (propuestas de limpieza/orden, todas
pendientes de OK del Operador).

---

## 5. Anomalías abiertas para decidir en D-07 (sin ejecutar)

1. **Backups de 51.2 G**: `Documents/IA/backups/qdrant` (16 G) y `export`
   (33 G) acumulan snapshots/exportaciones; decidir retención (p. ej. N
   últimos) y si el export cloud se conserva fuera del disco.
2. **`~/.cache/uv` 31.2 G**: podable con `uv cache prune` sin romper venvs;
   medir antes/después.
3. **Contenedores**: overlay 26.5 G y volúmenes huérfanos (`open-webui` 1 G,
   `tq-restore` 474 M, `qt-test` 128 M, `tq-fresh` 1.3 M) a revisar si se usan;
   borrarlos requiere OK.
4. **Dokimé/Titanium**: `kernel/dokime` 5.1 G (`.venv`), Qdrant Titanium 5.5 G
   (¿sigue vivo?), estado Titanium 368 M; decidir si se conservan o archivan.
5. **Modelos**: decidir Dory (4.1 G) y Zaya (5.3 G) — pendiente del Operador — y
   evitar nuevos sabores duplicados; `storage_check.py` debe salir limpio.
6. **Repos**: `frankenswarm/storage` 26 G y `sharing/backups` 1.2 G (Qdrant
   pre-1.18/1.19 duplicados del estado actual): revisar utilidad y archivar o
   purgar con registro.
7. **Config**: podar `.bak-*` antiguos en `~/.config/red-pill/` (dejar el
   último de cada fichero) y `backend` de estado raíz (`soundfonts` 206 M,
   `daemon` 373 M, `state` 545 M) revisar qué es operativo vs residual.
8. **Home no clasificado**: ~120 G fuera del mapa (Steam, godot, zed, datos
   personales); no es del ecosistema pero conviene saberlo antes de crecer.
9. **`pi` y `opencode` en las cajas**: `pi` está en la imagen (`latest` aún
   1.5.2, root-owned → solo lectura para `dokime`, no puede auto-actualizarse);
   `opencode` en `latest` no está en la imagen ni en PATH y vive como copia
   suelta en cada volumen (`home/.opencode/bin/opencode`, v2.3.0, ~250 MB por
   caja, escribible). El `Containerfile` ya fija pi **1.12.0** y opencode
   **2.6.6** (sha256 fijado) y `localhost/dokime:next` está construida y
   validada con turnos reales contra el router local; falta promoverla, recrear
   las cajas y retirar las copias por volumen. Estado en `DISK-ORDER-2026-12`
   §S-01 (pendiente de OK; `latest`, Dokimé y Titanium intactos).
