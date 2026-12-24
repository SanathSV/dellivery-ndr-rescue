// Where the API lives. The pages are static files (Firebase Hosting); the API is the EC2 server.
// Opened from localhost (python -m http.server / firebase serve) they talk to a local backend.
(function () {
  "use strict";
  var host = window.location.hostname;
  var local = host === "localhost" || host === "127.0.0.1";
  var api = local ? "http://127.0.0.1:8000" : "https://40-192-20-69.sslip.io";
  window.NDR = window.NDR || {};
  window.NDR.config = { api: api, ws: api.replace(/^http/, "ws") };
})();
