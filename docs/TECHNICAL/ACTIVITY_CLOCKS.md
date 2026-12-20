# Activity Clocks — Relojes de actividad para retención y TTL (AD-200 → AD-204)

> **Qué problema resuelven.** Un TTL de calendario cobra edad mientras el Operador
> o el agente están ausentes: la memoria caduca durante unas vacaciones, una
> ventana caliente se vacía porque el equipo estuvo apagado y, al arrancar, una
> purga de mantenimiento borra de golpe lo que "tocaba" en esos días. Un reloj
> de actividad mide la edad en **días del dueño que corresponde**: si el dueño no
> está activo, el objeto no envejece.

La etiqueta de reloj se elige por **origen del dato**, no por la carpeta donde
vive:

- lo que genera o acumula el **sistema** sin intervención → `system`;
- lo que genera la **interacción del agente** (solo o con el Operador) → `agent`;
- la **memoria curada** (sueño/olvido, Memento, engramas) → `operator` por
  decisión del Operador (parametrizable);
- deadlines externos y **timeouts de ejecución** → `natural` (calendario/monótono).

Código: `src/red_pill/core/activity_clocks.py`. Registro de decisiones:
`AD-200` (días activos en el buffer), `AD-201` (cuatro relojes y memoria en
`operator`), `AD-202` (buffers en `agent`), `AD-203` (espejo `agent`, semáforos
`system`) y `AD-204` (ventana caliente del buffer y artefactos operativos por
origen).

---

## 1. Los cuatro relojes

| Etiqueta | Valores de config | Qué avanza el reloj | Dónde se apoya |
|---|---|---|---|
| `operator` | `operator` | Días con actividad real del Operador | `session_mirror` (filas `role='user'` de sesiones cuyo origen no es autónomo/sistema; origen ausente = Operador) + registro explícito en interacciones no autónomas (`handle_interceptor_rp`, Telegram no-awakening). Histórico heredado de `olvido_active_days.json`. |
| `agent` | `agent` | Días en que el agente trabajó (turno, despertar productivo, interacción) | `record_interaction` / pulsos, despertares `worked`/`error`, más `session_mirror` (histórico y primeras siembras). |
| `system` | `system` | Días con el sistema inicializado/arriba | Latido del daemon/telemetría (`redpill-telemetry`, `bunker_telemetry.py`). |
| `natural` | `natural` · vacío · `null` · `None` | Siempre, también con el equipo apagado | No requiere estado: `now - units_days * 86400`. |

Un desconocido en config **falla la validación** (`ValueError`): un typo nunca
degrada en silencio a calendario. Un reloj de actividad sin estado legible o sin
días suficientes devuelve `None` (**fail-closed**): no se decide ni se purga nada
por edad.

### Relación entre relojes

- `natural` siempre avanza.
- Normalmente `operator ⊆ system` y `agent ⊆ system`; `operator` y `agent` se
  solapan cuando el Operador habla con el agente, pero ninguno contiene al otro.
- Con el equipo apagado no avanza ninguno de los tres relojes de actividad.
- Con el equipo encendido y el agente dormido puede avanzar `system` sin
  `agent` ni `operator`.
- Durante awakenings autónomos avanza `agent` (y `system`), no `operator`.
- La **ausencia del Operador** no cobra días al reloj `operator`; la del agente
  no cobra días al reloj `agent`, etc.

---

## 2. Estado persistido y API

Estado en `state/activity_clocks.json` (vía `get_state_dir()`):

```json
{
  "operator": {"epoch": 73, "days": [1795129200.0, "..."], "last_date": "2026-12-20", "started_epoch": 40},
  "agent":    {"epoch": 33, "days": [1796..., "..."], "last_date": "2026-12-20", "started_epoch": 33},
  "system":   {"epoch": 1,  "days": [1797721200.0], "last_date": "2026-12-20", "started_epoch": 1}
}
```

- `days`: medianoches locales (`time.mktime(strptime(YYYY-MM-DD))`) ordenadas,
  máximo 500 días. `last_date` es la fecha local del último día conocido.
- `epoch`: contador monótono de días activos acumulados (no se reinicia si se
  recorta la lista). `started_epoch`: origen para la gracia D-16 de la escalera.
- Escritura atómica (`mkstemp` + `fsync` + `os.replace`) bajo lock entre
  procesos (`fcntl.flock`); un corte a medias no puede mover el reloj.
- **Backfill**: un día con fecha `<= last_date` se ignora; solo suma el día nuevo
  posterior. Un día futuro no se acepta.
- **Migración**: si el reloj `operator` no tiene días y existe
  `state/olvido_active_days.json`, se importa como historia inicial de `operator`
  (solo lectura; no se borra el fichero legado).

Funciones públicas principales:

| Función | Uso |
|---|---|
| `normalize_clock(value, *, strict=False)` | Normaliza etiqueta; con `strict=True` rechaza desconocidos. |
| `resolve_memory_clock(override=None)` | `MEMORY_CLOCK` / override de plugin. |
| `resolve_buffer_clock(override=None)` | `BUFFER_CLOCK` / override. |
| `resolve_session_mirror_clock(override=None)` | `SESSION_MIRROR_CLOCK` / override. |
| `resolve_situation_clock(override=None)` | `SITUATION_CLOCK` / override. |
| `resolve_system_ops_clock(override=None)` | `SYSTEM_OPS_CLOCK` / override. |
| `resolve_agent_ops_clock(override=None)` | `AGENT_OPS_CLOCK` / override. |
| `read_clock(clock, now=None)` | Lectura pura; snapshot sintético para `natural`; `None` si ilegible. |
| `refresh_clock(clock, now=None)` | Avanza desde `session_mirror` (operator/agent) y persiste. Usado por `forgetting.active_day_clock`. |
| `record_day(clock, ts=None)` | Marca el día de `ts` (idempotente; siembra `agent` desde `session_mirror` la primera vez). |
| `cutoff_for(clock, units_days, now=None)` | Timestamp de corte para una edad de `units_days` en el reloj. |
| `cutoff_from_snapshot(snapshot, units_days, now=None)` | Igual sobre un snapshot ya leído. |
| `memory_cutoff` / `buffer_cutoff` | Atajos con la configuración vigente (y override). |
| `status(now=None)` | Resumen legible: relojes configurados, días conocidos, epoch, última fecha. |

### Semántica del corte

- `natural`: `now - units_days * 86400` exacto (no requiere histórico).
- Relojes de actividad: `required = max(1, ceil(units_days))`; si hay al menos
  `required` días en `days`, el corte es `days[-required]` (inicio del día activo
  número N desde el final); si no hay días suficientes o el estado no es legible,
  `None` (fail-closed).
- Un objeto con `timestamp < cutoff` ha cumplido la edad en el reloj; uno igual o
  posterior no. La resolución es de **día entero** (por eso `12 h` exige 1 día
  activo; un TTL en días `N` usa `days[-N]`).
- Los ids a borrar conservan su tipo nativo (UUID/int) para Qdrant.

---

## 3. Asignación actual (parametrizable por `.env`)

Todas las claves están en `RedPillConfig` con validación estricta; cualquier
plugin janitor acepta además `clock` en su bloque de `~/.config/red-pill/janitor.yaml`.

| Clave `.env` | Default | Consume | Qué envejece con ese reloj |
|---|---|---|---|
| `MEMORY_CLOCK` | `operator` | `forgetting`, `maintenance`, `interaction_ttl`* | Escalera del olvido (`work/social`), reaper de ramas sin hojas, erosión de hubs, contador `active_days_at_recall` (con identidad `active_days_clock` en el payload), Memento/engramas curados. |
| `BUFFER_CLOCK` | `agent` | `interaction_ttl`, `queue_purge_rendered` | Ventana caliente del buffer, aviso y tope duro de `interaction_memories`; margen de `memory_queue`. El buffer contiene turnos `USER/ASSISTANT` de interacción del agente. |
| `SESSION_MIRROR_CLOCK` | `agent` | `session_mirror_purge` | Retención de almas muertas, stub de resultados de tools y presupuesto del espejo canónico de turnos. |
| `SITUATION_CLOCK` | `system` | `evict_situation` | Evicción de `situation_memories` (semáforos derivados por el metabolismo del sistema). |
| `SYSTEM_OPS_CLOCK` | `system` | `events_db_purge`, `log_rotation`, `session_liveness`, `queue_hygiene` | Eventos caducados, logs rotados, latidos de sesión y edad de tareas COMPLETED/FRUSTRATED de la cola. |
| `AGENT_OPS_CLOCK` | `agent` | `awakening_logs`, `scratch_purge`, `harness_scratch_purge`, `state_artifacts_purge` | Logs de despertar, scratch del arnés, resultados/archivo de estado de turnos y jobs. |

\* `interaction_ttl` lee su reloj de `BUFFER_CLOCK` (no de `MEMORY_CLOCK`); la
ventana caliente usa el mismo reloj que aviso y tope duro.

**No usan esta etiqueta** (siguen en reloj natural/monótono por diseño):
timeouts de ejecución y comunicación, watchdog de `PROCESSING` en
`queue_hygiene`, leases (`lease_sweep`), `expire_pending_turns` (marca
`aborted`, no borra contenido), `hf_model_refresh` y cualquier deadline externo.
Un job colgado debe poder caducar aunque el Operador o el agente estén ausentes.

### Flip de política

Cambiar de política es una línea de `.env` (recargar/reiniciar servicios para
que el nuevo valor entre en los procesos largos):

```dotenv
MEMORY_CLOCK=operator     # operator | agent | system | natural
BUFFER_CLOCK=agent
SESSION_MIRROR_CLOCK=agent
SITUATION_CLOCK=system
SYSTEM_OPS_CLOCK=system
AGENT_OPS_CLOCK=agent
```

Override puntual por plugin en `janitor.yaml`:

```yaml
plugins:
  session_mirror_purge:
    clock: operator
  queue_purge_rendered:
    clock: agent
```

El cambio no requiere migrar datos: los índices guardados con otro reloj se
ignoran (se mide por timestamp en el reloj nuevo) y los relojes de actividad
empiezan a acumular días desde su estado actual.

---

## 4. Garantía de ausencia y retorno

Si el equipo se apaga una semana (p. ej. del 20 al 27 de diciembre):

1. No se añaden días a `operator`, `agent` ni `system`. Los cortes de todos los
   TTLs anteriores no se mueven durante la ausencia.
2. Al arrancar, la telemetría registra como máximo **un día `system`**
   (el del arranque); `operator` y `agent` siguen sin moverse hasta que el
   Operador interactúe o el agente trabaje.
3. Si al volver trabaja alguno, su reloj suma **un día activo real** (un eslabón
   de la lista activa), nunca los 8 días de calendario de golpe.
4. Los relojes de actividad no acreditan días si no hay evidencia; sin reloj
   legible todos los consumidores omiten la purga por edad (fail-closed).
5. Lo que **ya estaba vencido antes de salir** sigue su mantenimiento normal al
   reanudar: no es deuda causada por la ausencia. Ejemplo de auditoría (estado
   del 20-dic congelado a 27-dic): 0 turnos sin renderizar a punto de caducar;
   mismo conjunto de copias renderizadas elegibles para el gate; misma cola,
   mismo espejo y misma situación; escalera y reaper idénticos; la rampa del
   nocturno (50/pasada) continúa su curso si había backlog previo.

Auditoría reproducible en vivo (solo lectura):

```python
import time
from red_pill.core import activity_clocks as clocks

now = time.time(); ret = now + 7 * 86400
for name, units in (("operator", (30, 0.5)), ("agent", (3, 7, 30)), ("system", (30, 7, 14, 2))):
    for u in units:
        assert clocks.cutoff_for(name, u, now) == clocks.cutoff_for(name, u, ret)
assert clocks.cutoff_for("natural", 30, ret) - clocks.cutoff_for("natural", 30, now) == 7 * 86400
print("los relojes de actividad no envejecen por ausencia; natural sí")
```

---

## 5. Cómo añadir un TTL nuevo (checklist)

1. **Pregunta el origen del dato**: ¿lo genera el sistema, la interacción del
   agente, el Operador, o es un deadline externo?
2. Elige la etiqueta (`system` / `agent` / `operator` / `natural`) y hazla
   parametrizable si corresponde (clave en `config.py` con
   `normalize_clock(v, strict=True)` o `plugin_cfg.get("clock")`).
3. En el consumidor usa `clocks.cutoff_for(clock_name, units_days)` (o
   `cutoff_from_snapshot`) **nunca** `time.time() - days*86400` para retención
   de datos. Si `cutoff is None`: fail-closed (no purgar, no borrar, no marcar).
4. No uses relojes de actividad para timeouts de ejecución o protocolo: esos
   caducan con reloj natural/monótono.
5. Añade un test hermético con: reloj congelado 8 días (mismo corte antes y
   después), retorno que suma un día activo y fail-closed sin reloj. La fixture
   autouse `_memory_clock_operador_activo` de `tests/conftest.py` siembra los
   tres relojes con 60 días diarios en estado aislado para no romper las
   expectativas de calendario heredadas; los tests de ausencia la sobreescriben.
6. Si es memoria o un TTL operativo del janitor, actualiza
   `docs/ENV_REFERENCE.md`, `CHANGELOG.md` y añade un `AD-NNN` en
   `docs/TECHNICAL/DECISION_LOG.md`.

### Notas de implementación y límites

- La granularidad es de día local; un TTL en horas usa `ceil(hours/24)` días
  activos. Si en el futuro hace falta precisión de horas, `cutoff_from_snapshot`
  es el punto único a cambiar.
- `operator` se refresca en el ciclo nocturno (`forgetting.active_day_clock`) y
  se registra explícitamente en interacciones no autónomas; `agent` en cada
  `record_interaction`/despertar productivo; `system` en el latido de
  telemetría (30 s). Un día registrado de forma explícita cuenta aunque el
  proceso nocturno no haya corrido.
- El estado es un único fichero con lock: la coordinación entre procesos es
  best-effort ante un `fcntl` no disponible, pero la escritura atómica evita
  corrupción. En plataformas sin `fcntl` el lock se omite sin romper la API.
- `session_mirror` conserva el reloj natural en `purge()/stub_tool_results()`
  cuando se llaman sin `clock` (compatibilidad de llamadas de bajo nivel y
  tests); el plugin productivo siempre pasa `clock`.
