// Home page: shows whether the server answers, so a visitor knows the pilot is live before trying it.
(function () {
  "use strict";
  var box = document.getElementById("status");
  if (!box || !window.NDR || !window.NDR.config) return;
  var label = box.querySelector("span");
  function show(state, text) { box.className = "status " + state; label.textContent = text; }
  var ctrl = typeof AbortController === "function" ? new AbortController() : null;
  var timer = setTimeout(function () { if (ctrl) ctrl.abort(); }, 8000);
  fetch(window.NDR.config.api + "/health", { cache: "no-store", signal: ctrl ? ctrl.signal : undefined })
    .then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); })
    .then(function (d) { show(d.db === "ok" ? "up" : "down", d.db === "ok" ? "Live: server and database up" : "Server up, database not answering"); })
    .catch(function () { show("down", "The server is not answering right now"); })
    .then(function () { clearTimeout(timer); });
})();
