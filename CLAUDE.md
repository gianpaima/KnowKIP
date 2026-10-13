# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Las reglas de dominio, los comandos operativos y la política de pruebas están en
AGENTS.md y se importan aquí; son vinculantes:

@AGENTS.md

El proyecto está escrito en español (código, docstrings, docs, mensajes de CLI):
se mantiene ese idioma en lo nuevo.

## Desarrollo diario

```bash
uv run pytest tests/unit/test_extractor.py                 # un módulo
uv run pytest tests/unit/test_extractor.py::test_nombre    # una prueba
uv run pytest tests/golden -k "C or N"                     # casos golden por id
uv run pytest tests/invariants                             # las reglas no negociables
uv run ruff format src tests alembic                       # aplicar formato
```

- Las pruebas usan SQLite en memoria y un CAS en directorio temporal
  (`tests/conftest.py`: `ingested_session` ingiere los fixtures A–H;
  `daily_kit` arma un índice sintético y un adaptador sin red para el
  recolector diario). No hace falta Docker para `pytest`.
- Marcadores: `pdf` (requiere el cuadernillo PDF, se omite si falta) y `live`
  (red; nunca en CI).
- CI además parsea todo `ontology/**/*.ttl` y, en un job aparte, corre
  `alembic upgrade head` + `ingest-fixture`/`validate`/`export-rdf` contra
  PostgreSQL 16 real.
- Los golden (`tests/golden/expected/<código>.json`, casos A–P) comparan
  `parser + DeterministicExtractor` con el JSON congelado. El docstring menciona
  un script de regeneración que **no existe**: para actualizar un esperado,
  volcar `_actual_payload(code)` con `json.dumps(..., sort_keys=True,
  ensure_ascii=False)` y revisar el diff a mano antes de commitear.
- Cambios en `adapters/db/models.py` requieren migración Alembic nueva en
  `alembic/versions/`; `tests/integration/test_migrations.py` verifica que
  `upgrade head` cree el conjunto esperado de tablas sobre SQLite.
- Tooling estricto: ruff con `RUF, PIE, RET, PERF, PT, DTZ, ANN` (las pruebas
  quedan exentas de `ANN`) y mypy con `disallow_untyped_defs`. Toda firma en
  `src` va tipada; nada de `noqa` que no suprima algo (RUF100).
- `tests/unit/test_architecture.py` falla si `domain/` importa algo externo, si
  `application/` llega a un adaptador fuera de la lista permitida, o si se
  construye `Assertion`/`EvidenceSpan`/`ReviewTask` fuera de su módulo único.
  No amplíes la lista sin motivo: usa un Protocol o `bootstrap.py`.
- La "fecha de hoy" es `domain/clock.civil_today()` (DTZ prohíbe `date.today()`).

## Arquitectura (visión de conjunto)

Paquete `src/kipu_knowledge`, puertos y adaptadores (detalle en
`docs/architecture.md`, decisiones en `docs/adr/0001`–`0009`).

Flujo vertical de un dispositivo:

```
SourceAdapter.fetch (adapters/sources/elperuano.py; política live + rate limit)
  → ArtifactStore.put_immutable (fs_store / minio_store, CAS sha256)
  → ArtifactVersion
  → ElPeruanoHtmlParser (adapters/parsing/html_parser.py) → ParsedDocument (domain/parsed.py)
  → DeterministicExtractor (adapters/extraction/deterministic.py + patterns.py)
      → ExtractionResult (domain/extraction_models.py, Pydantic estricto)
  → persistencia en application/ingest.py (EvidenceSpan, Mention, PersonnelEvent,
      Assignment, Assertion, ReviewTask)
  → RdfProjection (adapters/rdf/projection.py) → named graphs → pySHACL con ontology/shapes/
```

Piezas que cruzan varios archivos y conviene ubicar antes de tocar algo:

- **Composition root**: `bootstrap.py` (`build_store`, `build_source_adapter`,
  `build_search_backend`); la CLI y `interfaces/api/deps.py` lo usan. Los
  servicios nunca hacen `commit` (solo `flush`): la transacción es
  `session_scope`/`get_db`.
- **Puntos únicos de reglas**: `application/evidence.py` (`new_span`,
  `record_assertion`: regla 2), `application/review_tasks.py`
  (`open_review_task`), `application/reprocess.py` (`Supersession`: regla 9).
  Los tipos polimórficos van con `domain.enums.EntityKind`.
- **`application/ingest.py`** orquesta la ingesta; `_ResultPersister._persist_event`
  está partido por fases. El versionado de capturas es `capture.upsert_version`.
- **Identidad**: `adapters/resolution/resolver.py` propone; las señales
  independientes del nombre viven en `domain/offices.py` (oficios
  unipersonales), `application/corroboration.py` (recital) y los
  `IdentityPrecedent` de `application/review.py`. Cualquier vínculo nuevo debe
  pasar `tests/invariants/test_invariants.py::test_no_person_merge_by_name`.
- **Organizaciones y cargos**: `domain/state_entities.py` (catálogo de
  entidades, jerarquía, fusiones declaradas), `domain/cargos.py` (clasificador
  de cargos), `application/position_org.py` e `application/issuer.py`
  (resolución de la organización del cargo a partir del emisor),
  `application/org_catalog_sync.py`.
- **Fechas**: `domain/legal_effect.py` (regla pura) +
  `application/legal_effect.py` (aplicación/backfill). `effective_from` y
  `legal_effect_from` son columnas distintas por diseño (ADR-0006/0007/0009).
- **Recolección diaria**: `adapters/parsing/listing_parser.py` (índice) +
  `domain/relevance.py` (filtro por sumilla) + `application/daily_ingest.py`
  (corrida, `crawl_item`, `RETRY_PENDING`). `scripts/run-daily-ingest.ps1` es lo
  que ejecuta la tarea programada de Windows (habilita `LIVE_SOURCE_ENABLED`
  solo para ese proceso).
- **Lectura**: `application/queries.py` (todas las consultas de `/v1`; las rutas
  solo dan forma) y `application/person_dossier.py` (expediente, cargado por
  lotes: hay una prueba con tope de consultas). Toda respuesta JSON de la API
  pasa por `interfaces/api/privacy.py` (redacción de DNI/CE, regla 6).
- **Mesa de revisión** (`interfaces/review_ui/`, Jinja2 + htmx): `install(app)`
  monta rutas, estáticos y `security.py` (CSP estricta, CSRF por origen). Sin
  estilos ni scripts en línea —la CSP los bloquearía y
  `test_review_ui_security.py` falla—: clases en `static/css/app.css`,
  comportamiento en `static/js/app.js`. Componentes en `templates/_macros.html`;
  etiquetas de enums en `labels.py`; parciales htmx en `templates/partials/`.
  Las pruebas de UI comparan fragmentos de HTML literales (p. ej.
  `'value="X" data-label='`, `<h2>Documento</h2>`): conserva esas formas.
  htmx está versionado en `static/vendor/` con su sha256 (no editar a mano).
- **Contexto web** (prensa/portales, `docs/web-context-design.md` y
  `docs/source-policy.md`): `domain/web_context.py` + `domain/web_sources.py`,
  `adapters/parsing/web_parser.py`, `application/web_enrich.py`
  (`kipu enrich-person`) y `application/web_claims.py` +
  `adapters/extraction/web_llm.py` (`kipu classify-web-context`, clasificador
  LLM). Es contexto **atribuido** ("X medio afirma…"), separado del registro
  funcional oficial; nunca alimenta la resolución de identidad ni eventos.
- **Configuración**: `config.py` (pydantic-settings, lee `.env`); banderas
  relevantes `LIVE_SOURCE_ENABLED`, `ARTIFACT_STORE` (`fs`|`minio`),
  `LLM_EXTRACTOR_ENABLED`, `DATABASE_URL`.
- **Ontología**: `ontology/*.ttl` + `ontology/shapes/`; versión en
  `ontology/VERSION` y `ontology_version.py`, cambios en
  `ontology/CHANGELOG.md` (gobernanza en `docs/ontology-governance.md`).

## Fixtures

`fixtures/elperuano/<código>.html` son capturas reales congeladas, indexadas
en `fixtures/manifest.json`. Al añadir un caso que revela un hueco del parser o
del extractor, se congela como fixture + golden nuevo (así nacieron I–P).
