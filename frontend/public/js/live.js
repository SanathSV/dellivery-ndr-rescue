// A WebSocket that keeps itself alive (CH-01, PHASE_04 D2). The first frame is the auth frame; a
// close with 4401 means the token is no longer valid. Reconnects with backoff (1 s .. 30 s); after
// three failures in a row it also polls every 3 s until the socket is back.
(function () {
  "use strict";
  var NDR = window.NDR;

  NDR.live = function (opts) {
    var ws = null, failures = 0, stopped = false, retryTimer = null, pollTimer = null, pingTimer = null;

    function status(s) { if (opts.onStatus) opts.onStatus(s); }

    function startPolling() {
      if (pollTimer || !opts.poll) return;
      status("polling");
      pollTimer = setInterval(function () { opts.poll(); }, opts.pollMs || 3000);
    }

    function stopPolling() { if (pollTimer) { clearInterval(pollTimer); pollTimer = null; } }

    function connect() {
      if (stopped) return;
      try { ws = new WebSocket(NDR.config.ws + opts.path); } catch (e) { return retry(); }
      ws.onopen = function () {
        ws.send(JSON.stringify(opts.auth()));
        pingTimer = setInterval(function () { if (ws && ws.readyState === 1) ws.send("ping"); }, 25000);
      };
      ws.onmessage = function (ev) {
        var msg;
        try { msg = JSON.parse(ev.data); } catch (e) { return; }
        if (failures || pollTimer) { failures = 0; stopPolling(); }
        status("live");
        if (msg.type !== "pong") opts.onMessage(msg);
      };
      ws.onclose = function (ev) {
        clearInterval(pingTimer);
        ws = null;
        if (stopped) return;
        if (ev.code === 4401) { status("auth"); stopped = true; stopPolling(); if (opts.onAuthLost) opts.onAuthLost(); return; }
        retry();
      };
      ws.onerror = function () { /* onclose follows */ };
    }

    function retry() {
      failures += 1;
      status("reconnecting");
      if (failures >= 3) startPolling();
      var wait = Math.min(30, Math.pow(2, failures - 1)) * 1000;
      retryTimer = setTimeout(connect, wait);
    }

    connect();
    return {
      stop: function () {
        stopped = true;
        clearTimeout(retryTimer);
        clearInterval(pingTimer);
        stopPolling();
        if (ws) { try { ws.close(1000); } catch (e) { /* ignore */ } }
      }
    };
  };
})();
