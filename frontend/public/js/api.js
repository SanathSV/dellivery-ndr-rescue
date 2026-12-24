// A small fetch wrapper and DOM helpers shared by both pages. Text from the server is only ever
// set with textContent (never innerHTML), and only https links are made clickable (PHASE_04 D13).
(function () {
  "use strict";
  var NDR = window.NDR;

  NDR.request = function (path, opts) {
    opts = opts || {};
    var headers = { "Content-Type": "application/json" };
    if (opts.token) headers.Authorization = "Bearer " + opts.token;
    var init = { method: opts.method || "GET", headers: headers, cache: "no-store" };
    if (opts.body !== undefined) init.body = JSON.stringify(opts.body);
    return fetch(NDR.config.api + path, init).then(function (res) {
      return res.text().then(function (text) {
        var data = {};
        try { data = text ? JSON.parse(text) : {}; } catch (e) { data = { error: "unexpected answer from the server" }; }
        return { ok: res.ok, status: res.status, data: data };
      });
    }, function () {
      return { ok: false, status: 0, data: { error: "Can't reach the server. Check your connection." } };
    });
  };

  NDR.el = function (tag, attrs, children) {
    var node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      var v = attrs[k];
      if (v === null || v === undefined || v === false) return;
      if (k === "text") node.textContent = v;
      else if (k === "class") node.className = v;
      else if (k.slice(0, 2) === "on") node.addEventListener(k.slice(2), v);
      else node.setAttribute(k, v === true ? "" : v);
    });
    (children || []).forEach(function (c) {
      if (c === null || c === undefined || c === false) return;
      node.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
    });
    return node;
  };

  NDR.clear = function (node) { while (node.firstChild) node.removeChild(node.firstChild); return node; };

  // Text with https links made clickable; everything else stays plain text.
  NDR.richText = function (text) {
    var frag = document.createDocumentFragment();
    var re = /https:\/\/[^\s<>"')]+/g, last = 0, m;
    text = String(text || "");
    while ((m = re.exec(text)) !== null) {
      if (m.index > last) frag.appendChild(document.createTextNode(text.slice(last, m.index)));
      var url = m[0].replace(/[.,;:!?]+$/, "");
      var ok = false;
      try { ok = new URL(url).protocol === "https:"; } catch (e) { ok = false; }
      if (ok) frag.appendChild(NDR.el("a", { href: url, target: "_blank", rel: "noopener noreferrer", text: url }));
      else frag.appendChild(document.createTextNode(url));
      last = m.index + url.length;
      re.lastIndex = last;
    }
    if (last < text.length) frag.appendChild(document.createTextNode(text.slice(last)));
    return frag;
  };

  NDR.time = function (iso) {
    var d = new Date(iso);
    return isNaN(d) ? "" : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  };

  NDR.day = function (iso) {
    var d = new Date(iso);
    if (isNaN(d)) return "";
    var today = new Date(), y = new Date(Date.now() - 864e5);
    if (d.toDateString() === today.toDateString()) return "Today";
    if (d.toDateString() === y.toDateString()) return "Yesterday";
    return d.toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" });
  };

  NDR.ago = function (iso) {
    var s = (Date.now() - new Date(iso).getTime()) / 1000;
    if (!isFinite(s)) return "";
    if (s < 60) return "now";
    if (s < 3600) return Math.floor(s / 60) + "m";
    if (s < 86400) return Math.floor(s / 3600) + "h";
    return Math.floor(s / 86400) + "d";
  };

  NDR.rupees = function (n) {
    if (n === null || n === undefined) return "—";
    return "₹" + Number(n).toLocaleString("en-IN", { maximumFractionDigits: 2 });
  };

  NDR.store = {
    get: function (k) { try { return JSON.parse(sessionStorage.getItem(k) || "null"); } catch (e) { return null; } },
    set: function (k, v) { try { sessionStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* private mode */ } },
    drop: function (k) { try { sessionStorage.removeItem(k); } catch (e) { /* ignore */ } }
  };
})();
