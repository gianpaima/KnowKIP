# ADR-0010: Unificación hacia inteligencia e integridad pública sobre SQLite local y gestión de casos

- Estado: propuesto (aprobado en diseño)
- Fecha: 2026-12-23
- Contexto previo: ADR-0001 (fuente relacional operativa), ADR-0005 (procedencia), ADR-0008 (recolección diaria)

## Contexto

Kipu Knowledge captura y verifica eventos de personal público desde El Peruano
con trazabilidad a evidencia inmutable. En paralelo se construyeron herramientas
independientes para consultar `gob.pe` (`consulta-gobpe`: normas, portales y
directorios de funcionarios) y contrataciones públicas (`consulta-seace`:
procedimientos OCDS, contrataciones menores ≤ 8 UIT y órdenes CONOSCE).

Mantenerlos separados impide cruzar de forma verificable **quién ejercía cada
cargo** con **qué contrataciones y órdenes se emitieron bajo su gestión**, así
como documentar investigaciones cívicas y dar seguimiento formal a solicitudes
de acceso a la información pública (SAIP) y denuncias. Además, operar con
Docker + PostgreSQL + MinIO resulta pesado en equipos portátiles de 8 GB de RAM
en Windows.

## Decisión

### 1. Frontera estricta de fuentes públicas y separación de datos privados

- El motor ingiere únicamente **fuentes públicas abiertas** (`El Peruano`,
  `gob.pe`, `SEACE / ≤ 8 UIT / CONOSCE`, portales de transparencia) y los
  **cargos y respuestas oficiales** de trámites propios (SAIP y denuncias).
- El repositorio Git contiene únicamente el **motor genérico** (configurable por
  entidad/RUC). Ninguna base operativa, captura CAS, expediente de
  investigación ni borrador de denuncia entra al control de versiones.

### 2. Operación liviana sin Docker: SQLite local + CAS en carpeta externa

- Se habilita **SQLite** como motor operativo de primera clase (junto con
  PostgreSQL para despliegues mayores), manteniendo la base `.sqlite` en disco
  local rápido (nunca en vivo sobre una carpeta sincronizada en la nube, para
  evitar corrupción por bloqueos WAL).
- El almacenamiento inmutable de artefactos (`ArtifactStore` filesystem CAS,
  PDFs y anexos pesados) y los respaldos puntuales de la BD se configuran hacia
  un directorio externo sincronizable (p. ej. unidad personal en Drive).
- El alcance de ingesta de contrataciones se enfoca en **entidades vigiladas**
  (por RUC/sigla), consultando bajo demanda el historial en otras entidades de
  proveedores marcados en alerta, evitando mantener índices nacionales de varios
  gigabytes en el equipo personal.

### 3. Dominio unificado: Autoridad + Dinero + Casos y Seguimiento

1. **Adaptadores de fuentes públicas:** integrar conectores de `gob.pe` (normas
   y directorio de funcionarios) y `SEACE / ≤ 8 UIT / CONOSCE` (procesos,
   contratos menores, órdenes y normalización de texto dañado) respetando la
   arquitectura hexagonal y las pruebas AST de `tests/unit/test_architecture.py`.
2. **Motor de señales deterministas:** reglas auditables y reproducibles sin
   LLM que cruzan `Assignment` (línea de tiempo de cargos) con contrataciones y
   órdenes (p. ej. fraccionamiento ≤ 8 UIT, concentración/recurrencia de
   proveedores, aparición de proveedor coincidente con designación, procesos sin
   competencia). Cada señal se presenta como indicio objetivo ligado a sus
   artefactos SHA-256, nunca como imputación automática.
3. **Gestión de casos, paquete probatorio y seguimiento (UI Jinja2 + htmx):**
   - Agrupación de evidencias, personas, normas, órdenes e hipótesis en
     expedientes (`Case`).
   - Exportación de **paquete probatorio** con cronología, citas exactas y
     manifiesto SHA-256 listo para trámites (**SAIP Ley 27806**, **Contraloría /
     SINAD**, **Plataforma Digital Única de Denuncias PCM**, **OCI**,
     **Fiscalía**).
   - Botón **«Exportar contexto del caso»** en Markdown para analizar PDFs
     extensos y redactar borradores con un agente de IA externo; el adaptador
     LLM integrado permanece desactivado por defecto.
   - Seguimiento de trámites con código de expediente, entidad receptora, fecha
     de presentación, cálculo de **plazos legales en días hábiles**, estado y
     registro de cargos/respuestas.

## Hoja de ruta

- **Fase 0:** validar suite actual, fusionar `refactor/calidad-y-ui` a `main`,
  respaldar insumos originales y desactivar tareas heredadas rotas.
- **Fase 1:** modo operativo SQLite local (FTS5) + CAS externo configurable sin
  Docker.
- **Fase 2:** adaptadores `gob.pe` y `SEACE / ≤ 8 UIT / CONOSCE` por entidad
  vigilada + consulta bajo demanda por RUC de proveedor.
- **Fase 3:** motor de señales deterministas (Autoridad ↔ Dinero).
- **Fase 4:** módulo de Casos, exportación de paquete probatorio / contexto IA y
  seguimiento de SAIP y denuncias en la interfaz Jinja2 + htmx.

## Consecuencias

- Un solo repositorio reemplaza el mantenimiento disperso de tres proyectos,
  preservando el rigor de procedencia, privacidad (`/v1`), CSP estricta y
  pruebas sin red.
- El sistema puede operar fluidamente en una laptop Windows de 8 GB de RAM y
  reproducirse por completo desde las capturas públicas archivadas.
