# Dependencias de terceros servidas tal cual

Se versionan en el repositorio para que la mesa de revisión funcione sin red y
con una CSP que solo admite recursos propios (`script-src 'self'`). No se
editan a mano: para actualizar, descargar la versión fijada, verificar el hash
y actualizar esta tabla en el mismo commit.

| Archivo        | Versión | Origen                                                            | sha256                                                             |
|----------------|---------|-------------------------------------------------------------------|--------------------------------------------------------------------|
| `htmx.min.js`  | 2.0.4   | https://cdn.jsdelivr.net/npm/htmx.org@2.0.4/dist/htmx.min.js       | `e209dda5c8235479f3166defc7750e1dbcd5a5c1808b7792fc2e6733768fb447` |

htmx se configura en `templates/base.html` (meta `htmx-config`) con
`allowEval: false` e `includeIndicatorStyles: false`: no evalúa código de
atributos ni inyecta estilos en línea, compatible con la CSP estricta.
