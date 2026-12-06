# Deprecations Register

> **Rule:** a deprecated symbol survives **one release**. It is registered here on
> the release that deprecates it and removed on the next one. There are no
> open-ended deprecations: if it can be removed now, remove it now (without an
> alias). The release bump makes the suite enforce this: `tests/test_deprecations.py`
> fails when a row's **Remove in** is at or below the current version, so forgetting
> is not possible.

A deprecation is registered when at least one of these is true:

- a config key / environment variable is kept only so an older `.env` does not break;
- a CLI flag or parameter is kept as an alias;
- a public function/class is kept with a shim.

Each entry declares the **replacement**, so the removal commit is mechanical.

---

## Active

| Symbol | Kind | Deprecated in | Remove in | Replacement | Marker |
| :--- | :--- | :--- | :--- | :--- | :--- |
| _(none)_ | | | | | |

The code carries the same data near the symbol:

```python
# DEPRECATED(8.7): <motivo> — remove in 8.8 (docs/CORE/DEPRECATIONS.md)
```

A compatibility shim for a **pinned consumer** (e.g. an older kernel image that
still reads the old key) is **not** a deprecation: it has no removal date and
lives where the consumer is configured, with a comment naming the consumer. It
must not appear in this table.

---

## Removed

| Symbol | Kind | Removed in | Notes |
| :--- | :--- | :--- | :--- |
| `EMBEDDING_LOCAL_FILES_ONLY` | config key | 8.7 | Sustituido por `HF_OFFLINE`; sin lectores tras migrar embeddings a la política única. No se dejó alias: el `.env` del operador no lo usaba y `extra="ignore"` evita romper configs viejas. |
| `affect fondo` | CLI alias | 8.5 | Alias de una release de `affect mood` (LANGUAGE_POLICY §2). |

---

## Legacy debt (pre-register)

Marcadores `# DEPRECATED` anteriores a este registro (RFC-OLV-001, AD-108, etc.)
no tienen fecha de retirada y **no** están en la tabla. Se retiran cuando se toque
su área; al hacerlo, se anotan en **Removed**. Este registro empieza a contar en
8.7.
