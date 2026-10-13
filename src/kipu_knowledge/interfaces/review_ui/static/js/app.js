/* Mejora progresiva de la mesa de revisión.
   Todo funciona sin JavaScript: formularios con envío completo y paneles
   visibles. Con JS se ocultan los bloques que la acción elegida no usa, se
   resume la decisión antes de enviarla, se marca/desmarca en lote y se elige
   tema. Nada de esto decide por el revisor. Sin estilos ni scripts en línea:
   la CSP de /review es `script-src 'self'`. */
(function () {
  "use strict";

  var THEMES = ["system", "light", "dark"];
  var THEME_LABEL = { system: "Tema: sistema", light: "Tema: claro", dark: "Tema: oscuro" };

  function storedTheme() {
    try {
      var value = window.localStorage.getItem("kipu-theme");
      return THEMES.indexOf(value) === -1 ? "system" : value;
    } catch (_err) {
      return "system";
    }
  }

  function applyTheme(theme) {
    var root = document.documentElement;
    if (theme === "system") root.removeAttribute("data-theme");
    else root.setAttribute("data-theme", theme);
    try {
      if (theme === "system") window.localStorage.removeItem("kipu-theme");
      else window.localStorage.setItem("kipu-theme", theme);
    } catch (_err) {
      /* sin almacenamiento la elección dura lo que la página */
    }
    document.querySelectorAll("[data-theme-toggle]").forEach(function (button) {
      button.setAttribute("aria-label", THEME_LABEL[theme] + ". Cambiar tema");
      var label = button.querySelector("[data-theme-label]");
      if (label) label.textContent = THEME_LABEL[theme].replace("Tema: ", "");
    });
  }

  function initThemeToggle() {
    var current = storedTheme();
    applyTheme(current);
    document.querySelectorAll("[data-theme-toggle]").forEach(function (button) {
      button.hidden = false;
      button.addEventListener("click", function () {
        current = THEMES[(THEMES.indexOf(current) + 1) % THEMES.length];
        applyTheme(current);
      });
    });
  }

  /* Formulario de decisión: muestra solo lo que la acción elegida necesita y
     resume en una frase qué va a pasar. Sin JS se ven todos los bloques, que
     sigue siendo correcto. */
  function initDecisionForm(form) {
    var panels = form.querySelectorAll("[data-when]");
    var summary = form.querySelector("[data-summary]");

    function sync() {
      var chosen = form.querySelector("input[name=action]:checked");
      if (!chosen) return;
      var value = chosen.value;
      panels.forEach(function (panel) {
        // Solo se oculta: lo que se envía es lo mismo que sin JS.
        panel.hidden = panel.dataset.when.split(" ").indexOf(value) === -1;
      });
      if (!summary) return;
      var text = chosen.dataset.label || value;
      var entity = form.querySelector("input[name=entity_id]:checked");
      var other = form.querySelector("input[name=entity_id_other]");
      if (value === "LINK_ENTITY") {
        if (other && other.value.trim()) text += " → ficha " + other.value.trim();
        else if (entity) text += " → " + entity.dataset.label;
      }
      var scope = form.querySelector("input[name=precedent_scope]:checked");
      if (scope && !scope.disabled && ["LINK_ENTITY", "CREATE_ENTITY"].indexOf(value) !== -1) {
        text += scope.value === "none"
          ? ". No se registrará precedente."
          : ". Las menciones futuras y las tareas pendientes con la misma clave se resolverán citando esta decisión.";
      }
      summary.textContent = text;
      summary.hidden = false;
    }

    form.addEventListener("change", sync);
    form.addEventListener("input", function (event) {
      if (event.target && event.target.name === "entity_id_other") sync();
    });
    sync();
  }

  /* Casilla "todas": marca/desmarca las filas y refleja el estado parcial. */
  function initSelectAll(master) {
    var name = master.getAttribute("data-select-all");
    var scope = master.closest("form") || document;
    function boxes() { return scope.querySelectorAll('input[type=checkbox][name="' + name + '"]'); }
    function reflect() {
      var all = boxes();
      var checked = Array.prototype.filter.call(all, function (b) { return b.checked; }).length;
      master.checked = all.length > 0 && checked === all.length;
      master.indeterminate = checked > 0 && checked < all.length;
      var counter = scope.querySelector("[data-selected-count]");
      if (counter) counter.textContent = String(checked);
    }
    master.hidden = false;
    master.disabled = false;
    master.addEventListener("change", function () {
      boxes().forEach(function (b) { b.checked = master.checked; });
      reflect();
    });
    scope.addEventListener("change", function (event) {
      if (event.target !== master && event.target.name === name) reflect();
    });
    reflect();
  }

  /* Copiar un identificador sin seleccionarlo a mano. */
  function initCopy(button) {
    button.hidden = false;
    button.addEventListener("click", function () {
      var value = button.getAttribute("data-copy");
      if (!navigator.clipboard) return;
      navigator.clipboard.writeText(value).then(function () {
        var previous = button.textContent;
        button.textContent = "copiado";
        window.setTimeout(function () { button.textContent = previous; }, 1200);
      });
    });
  }

  function enhance(root) {
    root.querySelectorAll("form[data-decision]").forEach(initDecisionForm);
    root.querySelectorAll("[data-select-all]").forEach(initSelectAll);
    root.querySelectorAll("button[data-copy]").forEach(initCopy);
  }

  document.addEventListener("DOMContentLoaded", function () {
    initThemeToggle();
    enhance(document);
  });
  /* Lo que htmx inserta también se mejora (resultados, detalle de corridas). */
  document.addEventListener("htmx:load", function (event) {
    if (event.target && event.target !== document.body) enhance(event.target);
  });
})();
