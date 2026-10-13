/* Aplica el tema elegido antes de pintar, para que no parpadee.
   Se carga síncrono en <head> (es diminuto). La preferencia es solo una
   comodidad por navegador: si el almacenamiento falla, manda el sistema. */
(function () {
  "use strict";
  try {
    var saved = window.localStorage.getItem("kipu-theme");
    if (saved === "light" || saved === "dark") {
      document.documentElement.setAttribute("data-theme", saved);
    }
  } catch (_err) {
    /* almacenamiento bloqueado: se sigue la preferencia del sistema */
  }
})();
