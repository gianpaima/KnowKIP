# Arquitectura

## Vista general

Monolito modular (src/kipu_knowledge) con puertos y adaptadores:

```
interfaces/          API (FastAPI) · CLI (Typer) · UI de revisión (Jinja2 + htmx)
        │            bootstrap.py: composition root (elige store, fuente, búsqueda)
application/         ingest · reprocess · capture · daily_ingest · queries ·
        │            review · review_tasks · evidence · person_dossier · export
        │  (usa solo contratos)
domain/              contracts (Protocols) · enums · normalization ·
                     extraction_models (Pydantic estricto) · parsed
        ▲
adapters/            db (SQLAlchemy/Alembic) · storage (FS CAS, MinIO) ·
                     sources (ElPeruano) · parsing (HTML lxml, PDF PyMuPDF) ·
                     extraction (determinista, LLM opcional) · rdf (rdflib,
                     pySHACL) · search (PG FTS / LIKE) · resolution
```

Regla de dependencia: `domain` no importa nada externo al stdlib+pydantic;
`application` importa domain y adapters concretos solo por inyección/factoría;
`interfaces` orquesta. FastAPI, MinIO, Fuseki, OpenSearch y proveedores LLM son
reemplazables sin tocar el núcleo.

La regla se comprueba en `tests/unit/test_architecture.py` (lectura de imports
con `ast`):

- `domain/` solo importa stdlib, pydantic y el propio dominio.
- `application/` llega a `adapters/` solo por una **lista cerrada**. Es una
  excepción consciente y documentada: el ORM (`adapters.db.models`) es el
  modelo de persistencia compartido —no hay repositorios a propósito— y los
  servicios construyen sus adaptadores por defecto cuando no se les inyectan.
  Los constructores se tipan contra los Protocols de `domain/contracts.py`
  (`DeviceFetcher`, `ListingSourceAdapter`, `DocumentParser`, …). Un import
  nuevo hace fallar la prueba y obliga a decidir: Protocol, `bootstrap.py` o
  ampliar la lista con su motivo.
- Ninguna capa bajo `interfaces/` importa FastAPI, Starlette, Typer ni Jinja2.

## Puntos únicos de las reglas

Algunas reglas de AGENTS.md tienen un solo sitio donde se cumplen, y la prueba
de arquitectura impide construir esas filas en otro lugar:

| Regla | Dónde | Qué garantiza |
|---|---|---|
| 2 · evidencia | `application/evidence.py` | `new_span` calcula el sha256 de la cita; `record_assertion` exige `evidence_span_id` por firma. |
| revisión humana | `application/review_tasks.py` | `open_review_task` es el único constructor de `ReviewTask`. |
| 9 · reproceso | `application/reprocess.py` | `Supersession`: supersede (UPDATE, nunca DELETE), desanclaje de spans, reapunte de precedentes, fuentes arrastradas y retirada de huérfanos. |
| 6 · identificadores | `interfaces/api/privacy.py` | `RedactingJSONResponse` enmascara DNI/CE en toda cadena de `/v1`; `serializers.public_text` añade los valores que el documento declaró en tabla. |

Los tipos polimórficos (`review_task.target_type`, `assertion.subject_type` /
`object_type`) usan `domain.enums.EntityKind`: mismos valores que antes en BD,
pero mypy rechaza uno mal escrito.

## Transacciones y logging

- Los servicios de aplicación nunca hacen `commit`: solo `flush`. La unidad de
  trabajo es `adapters/db/session.session_scope` (CLI) y `interfaces/api/deps.get_db`
  (una por request, reutiliza `session_scope`). La corrida diaria aísla cada
  dispositivo en un savepoint (`begin_nested`).
- Motor cacheado por URL con `pool_pre_ping`.
- `logging_config.configure_logging()` se llama desde la CLI y el `lifespan` de
  la API (nivel por `KIPU_LOG_LEVEL`). Una excepción no catalogada en un
  dispositivo es `FAILED` con traza en el log, no `RETRY_PENDING`.

## Flujo vertical (implementado end-to-end)

```
URL / archivo / fixture
  → SourceAdapter.fetch (política live, rate limit, backoff)  [captura SIEMPRE primero]
  → ArtifactStore.put_immutable  → sha256/ab/cd/<hash>         [regla 11]
  → ArtifactVersion (status, headers, ETag, hash, crawler_version)
  → ElPeruanoHtmlParser.parse    → ParsedDocument (secciones tipadas)
  → DeterministicExtractor.extract → ExtractionResult (Pydantic estricto)
  → _ResultPersister             → EvidenceSpans, Mentions, Events, Assignments,
                                   Assertions (con evidencia), ReviewTasks
                                   (`_persist_event` por fases: evento, fecha
                                   legal, mandato, recital, participantes,
                                   asignaciones)
  → RdfProjection.rebuild        → named graphs (source/extraction/candidate/
                                   accepted/ontology) → TTL / JSON-LD / TriG
  → pySHACL                      → validación con ontology/shapes/
  → API v1 / UI de revisión
```

## Decisiones clave (ver docs/adr/)

- ADR-0001 PostgreSQL fuente operativa de verdad.
- ADR-0002 RDF como proyección semántica derivada y reconstruible.
- ADR-0003 separación documento / evento / asignación.
- ADR-0004 HTML para extracción, PDF para respaldo/evidencia.
- ADR-0005 afirmaciones con procedencia (evidencia obligatoria, supersede).
- ADR-0006 no inferencia automática de fechas efectivas.

## Almacenamiento

- **PostgreSQL** (host 5433 vía compose): 27 tablas, migración Alembic
  autogenerada y verificada también sobre SQLite (pruebas/CI).
- **ArtifactStore**: filesystem CAS por defecto (`var/artifacts`), MinIO
  con el mismo layout de claves activando `ARTIFACT_STORE=minio`. Toda versión
  nueva pasa por `application/capture.upsert_version` (ingesta y respaldos).
- **Búsqueda**: PG FTS en español tras la interfaz `SearchBackend`; fallback
  LIKE en SQLite; OpenSearch enchufable (perfil compose `search`).
- **Semántica**: perfil compose `semantic` levanta Fuseki para cargar los
  exports TriG; no es requisito del MVP.

## Extractor LLM opcional (desactivado)

`adapters/extraction/llm.py` define el punto de extensión: salida validada por
los mismos modelos Pydantic, registro de proveedor/modelo/prompt en
ExtractionRun, abstención obligatoria sin evidencia y resultados como
CANDIDATE con revisión humana. No hay proveedor implementado en el MVP y la
bandera `LLM_EXTRACTOR_ENABLED` es false por defecto.

## Reproceso y versionado

`kipu reprocess --publication-code X`: las afirmaciones previas pasan a
SUPERSEDED (nunca se borran; la cadena queda en `assertion` + `extraction_run`);
las filas derivadas deterministas (secciones, eventos, asignaciones) se
reconstruyen desde los bytes originales del artefacto. Los bytes jamás cambian.
La lógica vive en `application/reprocess.py` (ver "Puntos únicos").

## Mesa de revisión (`/review`)

Server-rendered con Jinja2; htmx (versionado en `static/vendor/`, sin CDN) solo
donde ahorra recargas: búsqueda de personas en vivo y despacho en lote. Todo
funciona sin JavaScript.

```
interfaces/review_ui/
  __init__.py      install(app): rutas + /review/static + middleware
  routes.py        vistas (paginación, filtros, PRG tras decidir)
  task_context.py  contexto de la página de tarea y acciones aplicables
  rendering.py     entorno Jinja, static_url con huella, parciales (HX-Request)
  labels.py        códigos de enum → castellano + tono (el código va en title)
  security.py      CSP, cabeceras y CSRF por origen
  templates/       base, _macros, páginas y partials/
  static/          css/app.css, js/app.js, js/theme.js, vendor/htmx.min.js
```

- **CSP estricta** en las páginas propias (`script-src 'self'; style-src 'self'`,
  sin `unsafe-inline` ni `unsafe-eval`): las plantillas no llevan estilos ni
  scripts en línea y htmx se configura con `allowEval: false`. La captura cruda
  (`/review/artifacts/{id}/raw`) conserva su CSP `sandbox` (regla 6).
- **CSRF sin sesiones**: un POST que el navegador declara de otro sitio
  (`Sec-Fetch-Site` u `Origin`) recibe 403.
- **Accesibilidad**: skip link, `aria-current`, nombre accesible en todo control,
  `th scope`, avisos con `role="alert"`/`status`, contraste AA en ambos temas.
- La regla 8 se refleja en la estructura del expediente: cobertura declarada en
  la cabecera y al final, "firma como" y menciones sin atribuir en secciones
  propias, búsqueda que devuelve fichas *candidatas*.

`tests/integration/test_review_ui_security.py` comprueba todo lo anterior.
