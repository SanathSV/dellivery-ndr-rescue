// The desk console (OPS-01..06, PHASE_04 D6–D18). Everything the server sends is shown with
// textContent; the engine decides what is allowed, the console only offers what /detail lists.
(function () {
  "use strict";
  const NDR = window.NDR, el = NDR.el, clear = NDR.clear;
  const $ = (id) => document.getElementById(id);
  const KEY = "ndr.desk";

  const STATE = {
    active: ["Bot chatting", "blue"], awaiting_confirm: ["Awaiting yes", "blue"], writing: ["Writing to TMS", "violet"],
    booked: ["Booked", "green"], returned: ["RTO", "red"], opted_out: ["Opted out", "red"], desk: ["At desk", "amber"],
    handoff_pending: ["Hand-off", "amber"], closed: ["Closed", ""],
  };
  const WAITING = { customer: "waiting on customer", tms: "waiting on TMS", desk: "needs a person", agent: "agent replying", done: "done" };
  const REASON = {
    CUSTOMER_NOT_REACHABLE: "Not reachable", FUTURE_DELIVERY_REQUESTED: "Later date", ADDRESS_ISSUE: "Address",
    COD_NOT_READY: "Cash not ready", CUSTOMER_REFUSED: "Refused",
  };
  const DESK_REASON = {
    high_value: "High value", no_reply: "No reply", "went_silent_at:readback": "Silent at read-back",
    "went_silent_at:chat": "Went silent", wrote_after_close: "Wrote after close", not_serviceable: "Pincode not served",
  };
  const LANG = { en: "English", hinglish: "Hinglish", hi: "Hindi", ta: "Tamil", te: "Telugu", kn: "Kannada" };
  const TABS = [["queue", "Queue"], ["live", "Live"], ["waiting", "Waiting"], ["done", "Done"], ["all", "All"]];
  const BOOK = { reattempt: "Re-attempt", address: "New address", prepaid: "Prepaid", rto: "Return (RTO)" };

  let me = null, live = null, view = "inbox", tab = "queue";
  let selected = null, detail = null, slots = null, slotsAt = 0, showSaw = false;
  let drafts = {}; // per conversation: the agent's text and the booking form, kept across live refreshes
  let timers = {};

  // --- small helpers ---------------------------------------------------------------------------

  function toast(text, bad) {
    const t = $("toast");
    t.textContent = text;
    t.className = "toast" + (bad ? " bad" : "");
    t.hidden = false;
    clearTimeout(timers.toast);
    timers.toast = setTimeout(() => { t.hidden = true; }, bad ? 6000 : 3000);
  }

  function later(name, fn, ms) {
    clearTimeout(timers[name]);
    timers[name] = setTimeout(fn, ms);
  }

  function chip(text, color) { return el("span", { class: "chip " + (color || ""), text: text }); }

  function stateChip(state) { const s = STATE[state] || [state, ""]; return chip(s[0], s[1]); }

  function call(path, opts) {
    opts = Object.assign({ token: me && me.token }, opts || {});
    return NDR.request(path, opts).then((r) => {
      if (r.status === 401 && me) { logout("Your session ended. Please sign in again."); }
      return r;
    });
  }

  function draft() {
    if (!selected) return {};
    drafts[selected] = drafts[selected] || { text: "", kind: null, slot: "", line1: "", landmark: "", pincode: "", city: "", reason: "not_wanted" };
    return drafts[selected];
  }

  // --- sign in / out ------------------------------------------------------------------------------

  $("login-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const err = $("login-error");
    err.hidden = true;
    $("login-btn").disabled = true;
    NDR.request("/api/desk/login", { method: "POST", body: { name: $("login-name").value, password: $("login-pass").value } })
      .then((r) => {
        $("login-btn").disabled = false;
        if (!r.ok) { err.textContent = r.data.error || "Could not sign in"; err.hidden = false; return; }
        me = { token: r.data.token, name: r.data.name, expires_at: r.data.expires_at, demo_ndr: !!r.data.demo_ndr };
        NDR.store.set(KEY, me);
        $("login-pass").value = "";
        startApp();
      });
  });

  function logout(message) {
    clearTimeout(timers.progress);
    if (live) { live.stop(); live = null; }
    me = null;
    NDR.store.drop(KEY);
    $("app").hidden = true;
    $("login").hidden = false;
    const err = $("login-error");
    err.textContent = message || "";
    err.hidden = !message;
  }

  $("logout").addEventListener("click", () => logout(""));

  function startApp() {
    $("login").hidden = true;
    $("app").hidden = false;
    $("me").textContent = me.name;
    $("test-ndr-btn").hidden = !me.demo_ndr;
    loadNight();
    if (live) live.stop();
    live = NDR.live({
      path: "/ws/desk",
      auth: () => ({ type: "auth", token: me.token }),
      onMessage: onNotice,
      poll: () => { loadList(); if (selected) loadDetail(); },
      pollMs: 5000,
      onStatus: (s) => {
        const l = $("live");
        l.textContent = s === "live" ? "● live" : s === "polling" ? "● polling" : "● reconnecting";
        l.classList.toggle("off", s !== "live");
      },
      onAuthLost: () => logout("Your session ended. Please sign in again."),
    });
    show(view);
  }

  function onNotice(msg) {
    if (msg.type === "changed" || msg.type === "ndrs_arrived") {
      later("list", loadList, 300);
      if (msg.conversation_id === selected) later("detail", loadDetail, 250);
      if (view === "metrics") later("metrics", loadMetrics, 2000);
    } else if (msg.type === "brands_changed" && view === "brands") {
      later("brands", loadBrands, 300);
    } else if (msg.type === "settings_changed") {
      later("night", loadNight, 300);
      later("list", loadList, 300);
      if (view === "audit") later("audit", loadAudit, 600);
    }
  }

  // --- views ----------------------------------------------------------------------------------

  $("views").addEventListener("click", (ev) => {
    const b = ev.target.closest("button[data-view]");
    if (b) show(b.dataset.view);
  });

  function show(name) {
    clearTimeout(timers.progress);
    view = name;
    document.querySelectorAll("#views button").forEach((b) => b.classList.toggle("active", b.dataset.view === name));
    ["inbox", "metrics", "brands", "audit"].forEach((v) => { $("view-" + v).hidden = v !== name; });
    if (name === "inbox") { loadList(); if (selected) loadDetail(); }
    if (name === "metrics") loadMetrics();
    if (name === "brands") loadBrands();
    if (name === "audit") loadAudit();
  }

  // --- the list --------------------------------------------------------------------------------

  ["f-reason", "f-language", "f-source", "f-eval"].forEach((id) => $(id).addEventListener("change", loadList));
  $("q").addEventListener("input", () => later("q", loadList, 300));

  function loadList() {
    if (!me || view !== "inbox") return;
    const p = new URLSearchParams({ tab: tab, eval: $("f-eval").value });
    [["reason", "f-reason"], ["language", "f-language"], ["source", "f-source"], ["q", "q"]].forEach(([k, id]) => {
      const v = $(id).value.trim();
      if (v) p.set(k, v);
    });
    call("/api/desk/conversations?" + p.toString()).then((r) => {
      if (!r.ok) { if (r.status !== 401) toast(r.data.error || "Could not load the list", true); return; }
      renderTabs(r.data.counts || {});
      renderList(r.data.conversations || [], r.data.waiting_ndrs || []);
    });
  }

  function renderTabs(counts) {
    const box = clear($("tabs"));
    TABS.forEach(([key, label]) => {
      const n = (counts[key] || 0) + (key === "live" || key === "all" ? counts.not_contacted || 0 : 0);
      box.appendChild(el("button", {
        type: "button", class: (key === tab ? "active" : "") + (key === "queue" && n > 0 ? " hot" : ""),
        onclick: () => { tab = key; loadList(); },
      }, [label, el("span", { class: "n", text: String(n) })]));
    });
  }

  // An NDR read from the TMS with no message yet (27 Dec): the pacer opens it when it can. Every sandbox
  // test NDR has the same phone, so a new one waits while an earlier conversation on it is open.
  function waitingRow(w) {
    const b = w.blocked_by;
    const why = w.why === "phone_busy" ? chip("On hold: same phone", "amber")
      : w.why === "night_pause" ? chip("Night pause", "blue") : chip("Opening now", "green");
    const line = b
      ? el("button", { type: "button", class: "held-link", title: "Open the conversation this NDR is waiting for",
        onclick: () => open(b.conversation_id) }, ["Waiting for ", el("b", { text: b.awb }), " · " + b.conversation_id.slice(0, 10) + " (" + ((STATE[b.state] || [b.state])[0]).toLowerCase() + ") →"])
      : el("div", { class: "preview", text: w.why === "night_pause" ? "Opener at " + new Date(w.opener_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", timeZone: "Asia/Kolkata" }) + " IST, when the night pause ends" : "The opener goes out within a few seconds" });
    return el("div", { class: "item held" }, [
      el("div", { class: "l1" }, [
        el("span", { class: "who", text: (w.customer_name || "Customer") + " · " + w.awb }),
        el("span", { class: "when", text: NDR.ago(w.read_at) === "now" ? "just read" : "read " + NDR.ago(w.read_at) + " ago" }),
      ]),
      el("div", { class: "l2" }, [chip("Not sent"), chip(REASON[w.reason_code] || w.reason_code), why]),
      line,
    ]);
  }

  function renderList(rows, waiting) {
    const list = clear($("list"));
    waiting = waiting || [];
    if (waiting.length) {
      list.appendChild(el("div", { class: "list-head", text: "Not contacted yet · " + waiting.length }));
      waiting.forEach((w) => list.appendChild(waitingRow(w)));
      if (rows.length) list.appendChild(el("div", { class: "list-head", text: "Conversations" }));
    }
    if (!rows.length && !waiting.length) {
      list.appendChild(el("div", { class: "empty-list", text: tab === "queue" ? "Nothing needs a person right now." : "No conversations here." }));
      return;
    }
    rows.forEach((c) => {
      const lm = c.last_message;
      const who = lm ? (lm.from === "customer" ? "" : lm.from === "agent" ? "Agent: " : "Bot: ") : "";
      list.appendChild(el("button", {
        type: "button", class: "item" + (c.conversation_id === selected ? " selected" : ""),
        onclick: () => open(c.conversation_id),
      }, [
        el("div", { class: "l1" }, [
          el("span", { class: "who", text: (c.customer_name || "Customer") + " · " + c.awb }),
          el("span", { class: "when", text: NDR.ago(c.last_activity_at) }),
        ]),
        el("div", { class: "l2" }, [
          stateChip(c.state),
          chip(REASON[c.reason_code] || c.reason_code),
          c.desk_reason && ["desk", "handoff_pending"].includes(c.state) ? chip(DESK_REASON[c.desk_reason] || c.desk_reason, "red") : null,
          c.taken_over_by ? chip("Replying: " + c.taken_over_by, "blue") : c.claimed_by ? chip("Claimed: " + c.claimed_by, "violet") : null,
          c.is_eval ? chip("eval", "violet") : null,
          c.source === "web" ? chip("web") : null,
        ]),
        el("div", { class: "preview", text: lm ? who + lm.text : c.brand + " · " + NDR.rupees(c.cod_amount) + " · " + (WAITING[c.waiting_on] || "") }),
      ]));
    });
  }

  // --- one conversation -----------------------------------------------------------------------

  $("toggle-filters").addEventListener("click", (event) => {
    const button = event.currentTarget;
    button.setAttribute("aria-expanded", String(button.getAttribute("aria-expanded") !== "true"));
  });

  function setPane(name) {
    $("view-inbox").dataset.pane = name;
    document.querySelectorAll(".pane-nav button").forEach((button) => {
      button.setAttribute("aria-pressed", String(button.dataset.pane === name));
    });
  }

  document.querySelector(".pane-nav").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-pane]");
    if (button) setPane(button.dataset.pane);
  });

  function open(id) {
    setPane("thread");
    if (id !== selected) { detail = null; }
    selected = id;
    document.querySelectorAll(".item").forEach((n) => n.classList.remove("selected"));
    loadDetail();
    later("list", loadList, 50);
  }

  function loadDetail() {
    if (!selected || view !== "inbox") return;
    const id = selected;
    call("/api/desk/conversations/" + encodeURIComponent(id)).then((r) => {
      if (id !== selected) return;
      if (!r.ok) { if (r.status !== 401) toast(r.data.error || "Could not open the conversation", true); return; }
      detail = r.data;
      renderConv(detail);
      sideLater(detail);
      if (detail.actions.some((a) => BOOK[a])) loadSlots();
    });
  }

  function loadSlots() {
    if (slots && Date.now() - slotsAt < 60000) return;
    call("/api/desk/slots").then((r) => {
      if (!r.ok) return;
      slots = r.data.slots || [];
      slotsAt = Date.now();
      if (detail) sideLater(detail);
    });
  }

  function conversationProgress(d) {
    clearTimeout(timers.progress);
    const atDesk = d.state === "desk" && d.desk_reason === "change_after_write";
    const receipt = atDesk && (d.timeline || []).findLast(event =>
      event.conversation_id === d.conversation_id && event.type === "desk_item_created" &&
      event.data?.reason === "change_after_write");
    const landed = atDesk && d.booking?.settled === "done" && d.booking.landed?.action;
    const writtenOutcome = landed ? (landed === "rto" ? "RTO" : "Reattempt booked") : null;
    const outcome = writtenOutcome || { returned: "RTO", booked: "Reattempt booked", closed: "Closed", opted_out: "Opted out" }[d.state];
    const messages = d.messages;
    let sent, reply, answered;
    for (const message of messages) {
      if (receipt && Date.parse(message.at) > Date.parse(receipt.at)) break;
      if (message.from === "bot" || message.from === "agent") {
        sent = message;
        reply = null;
      } else if (message.from === "customer" && sent && !reply) {
        reply = message;
        answered = { sent, reply };
      }
    }
    // A closing acknowledgement does not start another reply window.
    if ((outcome || atDesk) && !reply && answered) {
      sent = answered.sent;
      reply = answered.reply;
    }
    const waiting = sent && !reply && !outcome && !atDesk && d.waiting_on === "customer";
    const bar = el("ol", { class: "delivery-progress", "aria-label": "Conversation progress" });
    function stage(label, value, status) {
      const caption = el("small", { text: value });
      bar.appendChild(el("li", { class: status, "aria-current": status === "current" ? "step" : null }, [
        el("span", { class: "progress-dot", "aria-hidden": "true" }),
        el("strong", { text: label }), caption,
      ]));
      return caption;
    }
    stage("Sent", sent ? (sent.from === "bot" ? "Bot · " : "Agent · ") + NDR.time(sent.at) : "Pending", sent ? "complete" : "current");
    const wait = stage("Reply wait", "—", reply ? "complete" : waiting ? "current" : "pending");
    stage("Received", reply ? NDR.time(reply.at) : "—", reply ? "complete" : "pending");
    const result = stage("Outcome", outcome || (d.state === "writing" ? "Booking…" : "Pending"), outcome ? "complete" : d.state === "writing" ? "current" : "pending");

    if (outcome === "RTO") result.parentElement.classList.add("rto");
    if (atDesk) {
      bar.classList.add("with-handoff");
      stage("Sent to desk", receipt ? NDR.time(receipt.at) : "Received", "complete desk-receipt");
    }

    function updateWait() {
      const start = Date.parse(sent.at);
      const end = reply ? Date.parse(reply.at) : Date.now();
      if (!Number.isFinite(start) || !Number.isFinite(end)) return;
      const minutes = Math.max(0, Math.floor((end - start) / 60000));
      wait.textContent = minutes ? minutes + " min" : "<1 min";
      if (waiting) {
        const deadline = Date.parse(d.silence_deadline);
        if (Number.isFinite(deadline)) {
          const left = Math.ceil((deadline - end) / 60000);
          if (deadline > start) {
            const used = Math.max(0, (end - start) / (deadline - start));
            wait.parentElement.dataset.band = used >= 0.75 ? "urgent" : used >= 0.5 ? "high" : used >= 0.25 ? "moderate" : "low";
            wait.parentElement.title = Math.floor(used * 100) + "% of the reply window used";
          }
          wait.textContent += left > 0 ? " · " + left + "m left" : " · overdue";
        }
        timers.progress = setTimeout(() => {
          if (bar.isConnected && view === "inbox" && me) updateWait();
        }, 1000);
      }
    }
    if (reply || waiting) updateWait();
    return bar;
  }

  function renderConv(d) {
    $("conv-empty").hidden = true;
    const conv = $("conv");
    conv.hidden = false;
    const oldList = conv.querySelector(".transcript");
    const nearBottom = !oldList || oldList.scrollHeight - oldList.scrollTop - oldList.clientHeight < 80;
    const keepTop = oldList ? oldList.scrollTop : 0;
    const sameConv = conv.dataset.id === d.conversation_id;
    const oldComposer = conv.querySelector(".agent-composer, .composer-note");
    const composerKey = composerMode(d);
    const keepComposer = sameConv && oldComposer && conv.dataset.composer === composerKey;
    if (keepComposer) oldComposer.remove();
    clear(conv);
    conv.dataset.composer = composerKey;
    conv.dataset.id = d.conversation_id;

    const holder = d.taken_over_by ? d.taken_over_by + " is replying" : d.claimed_by ? "Claimed by " + d.claimed_by : "";
    conv.appendChild(el("div", { class: "conv-head" }, [
      el("div", { class: "title" }, [
        el("h2", { text: (d.ndr.customer_name || "Customer") }),
        stateChip(d.state),
        chip(REASON[d.reason_code] || d.reason_code),
        d.desk_reason ? chip(DESK_REASON[d.desk_reason] || d.desk_reason, ["desk", "handoff_pending"].includes(d.state) ? "red" : "") : null,
        d.is_eval ? chip("eval (judges)", "violet") : null,
        d.phone_opted_out && d.state !== "opted_out" ? chip("Phone opted out", "red") : null,
      ]),
      el("div", { class: "sub", text: [d.awb, d.brand, NDR.rupees(d.cod_amount) + " " + (d.ndr.payment_mode || ""), LANG[d.language] || d.language,
        "via " + d.source, WAITING[d.waiting_on]].filter(Boolean).join(" · ") }),
      el("div", { class: "bar-actions" }, actionButtons(d).concat([
        holder ? el("span", { class: "holder", text: holder }) : null,
        el("span", { class: "spacer" }),
        el("label", { class: "check small inline" }, [
          el("input", { type: "checkbox", checked: showSaw, onchange: (e) => { showSaw = e.target.checked; renderConv(detail); } }),
          "What the AI saw",
        ]),
      ])),
    ]));

    conv.querySelector(".conv-head").appendChild(conversationProgress(d));
    const list = el("div", { class: "transcript" });
    list.appendChild(el("div", { class: "sysline" }, [el("span", { text: "Conversation started " + NDR.day(d.created_at) + " " + NDR.time(d.created_at) })]));
    if (!d.messages.length) {
      list.appendChild(el("div", { class: "sysline" }, [el("span", { text: "No messages yet: the bot has not contacted this customer." })]));
    }
    d.messages.forEach((m) => {
      const who = m.from === "customer" ? (d.ndr.customer_name || "Customer") : m.from === "agent" ? (m.author || "Agent") : "Bot";
      list.appendChild(el("div", { class: "msg " + m.from }, [el("div", { class: "b" }, [
        el("div", { class: "who", text: who }),
        NDR.richText(m.text),
        showSaw && m.safe_text && m.safe_text !== m.text ? el("div", { class: "saw", text: "AI saw: " + m.safe_text }) : null,
        showSaw && m.template_id ? el("div", { class: "tpl", text: m.template_id }) : null,
        el("div", { class: "t", text: NDR.time(m.at) }),
      ])]));
    });
    conv.appendChild(list);
    conv.appendChild(keepComposer ? oldComposer : composer(d)); // keep what the agent is typing
    if (nearBottom || !sameConv) list.scrollTop = list.scrollHeight;
    else list.scrollTop = keepTop;
  }

  function actionButtons(d) {
    const a = new Set(d.actions);
    const out = [];
    if (a.has("claim")) out.push(el("button", { type: "button", class: "primary", text: "Claim", onclick: () => step("claim") }));
    if (a.has("takeover")) out.push(el("button", { type: "button", class: "ghost", text: "Take over chat", onclick: () => step("takeover") }));
    if (a.has("handback")) {
      const label = d.messages.length ? "Hand back to bot" : "Let the bot message them";
      out.push(el("button", { type: "button", class: "ghost", text: label, onclick: () => step("handback") }));
    }
    if (a.has("release")) out.push(el("button", { type: "button", class: "ghost", text: "Release", onclick: () => step("release") }));
    if (a.has("close")) out.push(el("button", { type: "button", class: "danger", text: "Close", onclick: () => {
      if (window.confirm("Close this conversation? If the customer writes again it comes back to the queue.")) act({ action: "close" });
    } }));
    return out;
  }

  function composerMode(d) {
    if (d.actions.includes("message")) return "message";
    if (d.phone_opted_out || d.state === "opted_out") return "This customer opted out: no more messages can be sent.";
    if (d.taken_over_by && d.taken_over_by !== me.name) return d.taken_over_by + " is replying to this customer.";
    if (d.claimed_by && d.claimed_by !== me.name) return d.claimed_by + " has claimed this conversation.";
    return "Take over the chat to write to the customer: the bot pauses while you reply.";
  }

  function composer(d) {
    const mode = composerMode(d);
    if (mode !== "message") return el("div", { class: "composer-note", text: mode });
    const dr = draft();
    const box = el("textarea", { maxlength: "2000", placeholder: "Write to " + (d.ndr.customer_name || "the customer") + "…  (no refunds, discounts or free delivery)" });
    box.value = dr.text || "";
    box.addEventListener("input", () => { dr.text = box.value; });
    box.addEventListener("keydown", (ev) => { if (ev.key === "Enter" && !ev.shiftKey) { ev.preventDefault(); send(); } });
    const send = () => {
      const text = box.value.trim();
      if (!text) return;
      call(`/api/desk/conversations/${encodeURIComponent(d.conversation_id)}/messages`, { method: "POST", body: { text: text } })
        .then((r) => {
          if (!r.ok) { toast(r.data.error || "Not sent", true); return; }
          dr.text = "";
          loadDetail();
        });
    };
    setTimeout(() => { if (document.activeElement === document.body || !document.activeElement) box.focus(); }, 0);
    return el("form", { class: "agent-composer", onsubmit: (ev) => { ev.preventDefault(); send(); } }, [
      box, el("button", { type: "submit", class: "primary", text: "Send" }),
    ]);
  }

  function step(name) {
    const id = selected;
    call(`/api/desk/conversations/${encodeURIComponent(id)}/${name}`, { method: "POST" }).then((r) => {
      if (!r.ok) { toast(r.data.error || "Not allowed", true); loadDetail(); return; }
      const done = { claim: "Claimed", release: "Released", takeover: "You have the chat: the bot is paused", handback: "Handed back to the bot" };
      toast(done[name] || "Done");
      loadDetail();
      loadList();
    });
  }

  function act(body) {
    const id = selected;
    toast(body.action === "close" ? "Closing…" : "Writing to the TMS…");
    call(`/api/desk/conversations/${encodeURIComponent(id)}/actions`, { method: "POST", body: body }).then((r) => {
      if (!r.ok) { toast(r.data.error || "Not allowed", true); loadDetail(); return; }
      const st = STATE[r.data.state] ? STATE[r.data.state][0] : r.data.state;
      toast(body.action === "close" ? "Closed" : "Done: " + st);
      if (drafts[id]) drafts[id].kind = null;
      loadDetail();
      loadList();
    });
  }

  // --- details pane ---------------------------------------------------------------------------

  // A live refresh never rebuilds the form the agent is typing in: it waits until focus leaves it.
  function sideLater(d) {
    const side = $("side");
    if (!side.contains(document.activeElement) || side.hidden) { renderSide(d); return; }
    if (side.dataset.waiting) return;
    side.dataset.waiting = "1";
    side.addEventListener("focusout", function again() {
      setTimeout(() => {
        if (side.contains(document.activeElement)) return;
        side.removeEventListener("focusout", again);
        delete side.dataset.waiting;
        if (detail) renderSide(detail);
      }, 150);
    });
  }

  function renderSide(d) {
    const side = clear($("side"));
    side.hidden = false;
    $("view-inbox").classList.remove("no-side");
    const n = d.ndr;
    side.appendChild(sect("Messages to this customer", optOutBox(d)));
    side.appendChild(sect("Customer and shipment", el("dl", { class: "kv" }, kv([
      ["Name", n.customer_name], ["Phone", n.phone], ["AWB", n.awb], ["NDR", n.ndr_id], ["Brand", n.brand],
      ["Amount", NDR.rupees(n.cod_amount) + " " + (n.payment_mode || "")],
      ["Items", (n.items || []).map((i) => (i.qty > 1 ? i.qty + "× " : "") + i.name).join(", ")],
      ["Address", [n.line1, n.city, n.pincode].filter(Boolean).join(", ")],
      ["Courier", n.courier_remark], ["Attempt", n.attempt_no ? "#" + n.attempt_no + " · " + NDR.day(n.attempted_at) : ""],
      ["AI cost", NDR.rupees(d.cost_inr)],
    ]))));

    const br = d.brand_rules || {};
    side.appendChild(sect("Brand rules", br.applies === false
      ? el("p", { class: "hint", text: "Eval conversation: brand rules don't apply (defaults are used)." })
      : el("dl", { class: "kv" }, kv([
        ["High value", br.high_value_check === false ? "off for this brand: the bot handles every amount"
          : br.high_value_threshold !== null && br.high_value_threshold !== undefined ? "COD ≥ " + NDR.rupees(br.high_value_threshold) + " goes to the desk" : "default"],
        ["Prepaid", br.prepaid_allowed ? "allowed" : "not allowed: cash on delivery only"],
      ]))));

    side.appendChild(sect("Book", bookForm(d)));

    if (d.jobs.length) {
      side.appendChild(sect("TMS jobs", el("table", { class: "jobs" }, [
        el("tr", {}, [el("th", { text: "Action" }), el("th", { text: "Status" }), el("th", { text: "Key" })]),
      ].concat(d.jobs.map((j) => el("tr", {}, [
        el("td", { text: j.action + (j.depends_on ? " (after #" + j.depends_on + ")" : "") }),
        el("td", {}, [chip(j.status, j.status === "done" ? "green" : j.status === "failed" ? "red" : j.status === "cancelled" ? "" : "violet"),
          j.code || j.http_status ? el("div", { class: "mono", text: [j.http_status, j.code].filter(Boolean).join(" ") }) : null]),
        el("td", { class: "mono", text: j.idempotency_key || "" }),
      ]))))));
    }

    const tl = el("ul", { class: "timeline" });
    d.timeline.slice().reverse().forEach((e) => {
      const bad = /fail|error|opted|refused|blocked|stop/i.test(e.type);
      const good = /settled|booked|done|confirmed/i.test(e.type);
      tl.appendChild(el("li", { class: (e.actor || "").startsWith("agent:") ? "agent" : bad ? "bad" : good ? "good" : "" }, [
        el("div", {}, [el("span", { class: "ty", text: e.type.replace(/_/g, " ") }), " ",
          el("span", { class: "at", text: NDR.day(e.at) + " " + NDR.time(e.at) + " · " + (e.actor || "") })]),
        e.data && Object.keys(e.data).length ? el("div", { class: "data", text: summary(e.data) }) : null,
      ]));
    });
    side.appendChild(sect("Timeline", tl));
  }

  // Opt-out (27 Dec): on when the phone opted out (STOP, the bot, an agent, or the TMS said so). Any agent
  // can switch it on (the customer asked in other words, or on a call); the desk never switches it off.
  function optOutBox(d) {
    const on = !!d.opt_out || d.state === "opted_out";
    const input = el("input", { type: "checkbox", checked: on, "aria-label": "Opt this customer out" });
    input.disabled = on || !d.can_opt_out;
    input.addEventListener("change", () => {
      if (!input.checked) return;
      const others = d.other_ndrs_same_phone || 0;
      if (!window.confirm("Opt this customer out?\n\nNo more messages go to this phone on this TMS key, and the TMS is told. " +
        (others ? "The phone has " + others + " other NDR" + (others === 1 ? "" : "s") + " on this key: they won't be messaged either. " : "") +
        "This can't be undone from the desk.")) { input.checked = false; return; }
      input.disabled = true;
      call(`/api/desk/conversations/${encodeURIComponent(d.conversation_id)}/actions`, { method: "POST", body: { action: "opt_out" } }).then((r) => {
        if (!r.ok) { toast(r.data.error || "Not saved", true); input.checked = false; input.disabled = false; return; }
        toast("Opted out: no more messages to this customer");
        loadDetail();
        loadList();
      });
    });
    const o = d.opt_out;
    const text = on
      ? "Opted out " + optedBy(o ? o.source : "") + (o ? ", " + NDR.day(o.at) + " " + NDR.time(o.at) : "") + ". Nothing more is sent to this phone on this TMS key."
      : d.can_opt_out ? "Off. Switch it on if the customer asked to stop, in any words or on a call: no more messages, and the TMS is told."
        : d.is_eval ? "Judges' conversation: only the customer's own STOP opts out here." : "Not available for this conversation.";
    return el("div", { class: "optout" + (on ? " on" : "") }, [
      el("label", { class: "optout-row" }, [el("span", { class: "switch" }, [input, el("span")]),
        el("b", { text: on ? "Opted out" : "Opt-out" })]),
      el("p", { class: "hint", text: text }),
      on ? el("p", { class: "hint", text: "One way only: the desk can't switch it back off." }) : null,
    ]);
  }

  function optedBy(source) {
    if (!source) return "";
    if (source.startsWith("desk:")) return "by " + source.slice(5) + " (desk)";
    if (source.startsWith("conversation:")) return "by the customer (STOP)";
    if (source.startsWith("tms:")) return "(the TMS reported it)";
    return "(" + source + ")";
  }

  function summary(data) {
    const s = JSON.stringify(data);
    return s.length > 220 ? s.slice(0, 220) + "…" : s;
  }

  function sect(title, body) { return el("div", { class: "sect" }, [el("h3", { text: title }), body]); }

  function kv(rows) {
    const out = [];
    rows.forEach(([k, v]) => { if (v !== null && v !== undefined && v !== "") { out.push(el("dt", { text: k })); out.push(el("dd", { text: String(v) })); } });
    return out;
  }

  function bookForm(d) {
    const kinds = Object.keys(BOOK).filter((k) => d.actions.includes(k));
    const wrap = el("div");
    if (d.actions.includes("retry")) {
      wrap.appendChild(el("p", { class: "hint", text: "The last write failed or could not be confirmed. Retry sends it again with the same idempotency key, so it can't double-book." }));
      wrap.appendChild(el("button", { type: "button", class: "primary", text: "↻ Retry the write", onclick: () => act({ action: "retry" }) }));
    }
    if (!kinds.length) {
      if (!d.actions.includes("retry")) {
        let why = "Nothing to book from here.";
        if (["booked", "returned"].includes(d.state)) why = "Already written to the TMS: no second write for this shipment.";
        else if (d.state === "writing") why = "A write is in flight: waiting for the TMS.";
        else if (d.phone_opted_out || d.state === "opted_out") why = "Opted out: no writes or messages.";
        else if (!d.actions.includes("claim") && (d.claimed_by || d.taken_over_by)) why = (d.taken_over_by || d.claimed_by) + " has this conversation.";
        wrap.appendChild(el("p", { class: "hint", text: why }));
      }
      return wrap;
    }
    const dr = draft();
    if (!dr.kind || !kinds.includes(dr.kind)) dr.kind = kinds[0];
    if (!dr.city) dr.city = d.ndr.city || "";
    const seg = el("div", { class: "seg" }, kinds.map((k) => el("button", {
      type: "button", class: k === dr.kind ? "active" : "", text: BOOK[k], onclick: () => { dr.kind = k; renderSide(detail); },
    })));
    wrap.appendChild(seg);

    const form = el("form", { class: "form-grid", onsubmit: (ev) => { ev.preventDefault(); submit(); } });
    const field = (label, input) => [el("label", { text: label }), input];
    const bind = (input, key) => { input.value = dr[key] || ""; input.addEventListener("input", () => { dr[key] = input.value; }); return input; };

    if (dr.kind === "rto") {
      const sel = el("select", {}, [["not_wanted", "Doesn't want it"], ["never_ordered", "Never ordered it"], ["other", "Other"]]
        .map(([v, t]) => el("option", { value: v, text: t })));
      sel.value = dr.reason || "not_wanted";
      sel.addEventListener("change", () => { dr.reason = sel.value; });
      field("Reason", sel).forEach((x) => form.appendChild(x));
    } else {
      if (dr.kind === "address") {
        field("Address line", bind(el("input", { maxlength: "300", placeholder: "House, street, area" }), "line1")).forEach((x) => form.appendChild(x));
        field("Landmark", bind(el("input", { maxlength: "200", placeholder: "optional" }), "landmark")).forEach((x) => form.appendChild(x));
        const pin = bind(el("input", { maxlength: "6", inputmode: "numeric", placeholder: "6 digits" }), "pincode");
        const city = bind(el("input", { maxlength: "100" }), "city");
        form.appendChild(el("div", { class: "two" }, [el("div", {}, field("City", city)), el("div", {}, field("Pincode", pin))]));
      }
      const sel = el("select", {}, [el("option", { value: "", text: slots ? "Pick a day and slot" : "Loading slots…" })]
        .concat((slots || []).map((s) => el("option", { value: s.date + "|" + s.slot, text: s.label }))));
      sel.value = dr.slot || "";
      sel.addEventListener("change", () => { dr.slot = sel.value; });
      field("Delivery day and slot", sel).forEach((x) => form.appendChild(x));
      if (dr.kind === "prepaid") form.appendChild(el("p", { class: "hint", text: "Sends the payment link and books the delivery as prepaid." }));
    }
    const label = { reattempt: "Book re-attempt", address: "Save address and book", prepaid: "Switch to prepaid and book", rto: "Return to sender" }[dr.kind];
    form.appendChild(el("button", { type: "submit", class: dr.kind === "rto" ? "danger" : "primary", text: label }));
    form.appendChild(el("p", { class: "hint", text: "Desk bookings use the bot's queue and idempotency keys, and the customer gets the same confirmation." }));
    wrap.appendChild(form);

    function submit() {
      if (dr.kind === "rto") {
        if (window.confirm("Return this order to the sender? This can't be undone.")) act({ action: "rto", reason: dr.reason || "not_wanted" });
        return;
      }
      if (!dr.slot) { toast("Pick a day and slot", true); return; }
      const [date, slot] = dr.slot.split("|");
      const body = { action: dr.kind, date: date, slot: slot };
      if (dr.kind === "address") {
        if (!dr.line1.trim() || !/^\d{6}$/.test(dr.pincode.trim())) { toast("Enter the address line and a 6-digit pincode", true); return; }
        body.address = { line1: dr.line1.trim(), landmark: dr.landmark.trim() || null, pincode: dr.pincode.trim(), city: dr.city.trim() || null };
      }
      act(body);
    }
    return wrap;
  }

  // --- numbers -------------------------------------------------------------------------------

  function loadMetrics() {
    const page = $("view-metrics");
    if (!page.dataset.ready) {
      page.dataset.ready = "1";
      const evalSel = el("select", { id: "m-eval" }, [["exclude", "Our NDRs (no eval)"], ["include", "With eval"], ["only", "Eval only"]]
        .map(([v, t]) => el("option", { value: v, text: t })));
      const brand = el("input", { id: "m-brand", placeholder: "All brands", maxlength: "100" });
      evalSel.addEventListener("change", loadMetrics);
      brand.addEventListener("input", () => later("mbrand", loadMetrics, 400));
      page.appendChild(el("div", { class: "page-head" }, [
        el("div", { class: "grow" }, [el("h2", { text: "Numbers" }), el("div", { class: "muted small", text: "Live from the database. Test-mode conversations are never counted." })]),
        evalSel, brand, el("button", { type: "button", class: "ghost", text: "Refresh", onclick: loadMetrics }),
      ]));
      page.appendChild(el("div", { id: "m-body" }));
    }
    const p = new URLSearchParams({ eval: $("m-eval").value });
    if ($("m-brand").value.trim()) p.set("brand", $("m-brand").value.trim());
    call("/api/desk/metrics?" + p.toString()).then((r) => {
      if (!r.ok) { if (r.status !== 401) toast(r.data.error || "Could not load the numbers", true); return; }
      renderMetrics(r.data);
    });
  }

  function pct(x) { return x === null || x === undefined ? "—" : Math.round(x * 100) + "%"; }
  function mins(x) { return x === null || x === undefined ? "—" : x < 90 ? x.toFixed(1) + " min" : (x / 60).toFixed(1) + " h"; }
  function range(r) { return r ? NDR.rupees(r[0]) + " – " + NDR.rupees(r[1]) : "—"; }

  function renderMetrics(m) {
    const body = clear($("m-body"));
    const rto = m.rto_cost_avoided || {};
    const card = (k, v, s, cls) => el("div", { class: "card " + (cls || "") }, [el("div", { class: "k", text: k }), el("div", { class: "v", text: v }), s ? el("div", { class: "s", text: s }) : null]);
    const sens = el("div", { class: "sens" }, Object.keys(rto.sensitivity || {}).map((p) =>
      el("span", { class: Number(p) === rto.assumed_success ? "on" : "", text: Math.round(Number(p) * 100) + "% → " + range(rto.sensitivity[p]) })));
    body.appendChild(el("div", { class: "cards" }, [
      el("div", { class: "card hero" }, [
        el("div", { class: "k", text: "RTO cost avoided (estimate)" }),
        el("div", { class: "v", text: range(rto.at_assumed) }),
        el("div", { class: "s", text: m.rescued + " rescued × " + range(rto.rto_cost_inr) + " per RTO × " + pct(rto.assumed_success) +
          " delivered — " + (rto.assumption || "") }),
        sens,
      ]),
      card("Contacted", String(m.contacted), m.conversations + " conversations"),
      card("Replied", pct(m.reply_rate), m.replied + " customers wrote back"),
      card("Rescued", String(m.rescued), pct(m.rescued_rate) + " of contacted"),
      card("Needs a person", String(m.at_desk), "at the desk now"),
      card("Time to resolve", mins(m.median_minutes_to_resolve), "median, NDR in → outcome"),
      card("First contact", mins(m.median_minutes_to_first_contact), "median for new NDRs (" + (m.first_contact_sample || 0) + ")"),
      card("AI cost", NDR.rupees(m.cost_inr), m.inr_per_rescue !== null ? NDR.rupees(m.inr_per_rescue) + " per rescue (target ≤ ₹10)" : "per rescue: —"),
    ]));

    const outcomes = m.outcomes || {};
    body.appendChild(el("div", { class: "panel" }, [el("h3", { text: "Outcomes" }), el("table", { class: "table" },
      Object.keys(outcomes).sort((a, b) => outcomes[b] - outcomes[a]).map((k) => el("tr", {}, [
        el("td", { text: k.replace(/_/g, " ") }), el("td", { text: String(outcomes[k]) })])))]));

    const s = m.safety || {};
    const bad = { double_bookings: true, messages_after_stop: true, failed_writes: true };
    body.appendChild(el("div", { class: "panel" }, [el("h3", { text: "Safety" }), el("div", { class: "safety" },
      Object.keys(s).map((k) => el("div", { class: bad[k] && s[k] > 0 ? "bad" : "" }, [el("span", { text: k.replace(/_/g, " ") }), el("b", { text: String(s[k]) })])))]));

    if ((m.health || []).length) {
      body.appendChild(el("div", { class: "panel" }, [el("h3", { text: "TMS keys" }), el("table", { class: "table" }, [
        el("tr", {}, ["Key", "Queued", "In flight", "Failed writes"].map((h) => el("th", { text: h }))),
      ].concat(m.health.map((h) => el("tr", {}, [el("td", { text: h.label || h.key }), el("td", { text: String(h.queued) }),
        el("td", { text: String(h.in_flight) }), el("td", { text: String(h.failed_writes) })]))))]));
    }
  }

  // --- brands ---------------------------------------------------------------------------------

  function loadBrands() {
    call("/api/desk/brands").then((r) => {
      if (!r.ok) { if (r.status !== 401) toast(r.data.error || "Could not load brands", true); return; }
      renderBrands(r.data);
    });
  }

  function renderBrands(data) {
    const page = clear($("view-brands"));
    page.appendChild(el("div", { class: "page-head" }, [el("div", { class: "grow" }, [
      el("h2", { text: "Brand rules" }),
      el("div", { class: "muted small", text: "With the high-value check on, COD orders at or above a brand's threshold go to the desk with no bot message; off, the bot handles every amount. " +
        "With prepaid off, the bot only offers cash on delivery. Default threshold: " + NDR.rupees(data.defaults.high_value_threshold) + ". " + (data.note || "") }),
    ])]));
    const rows = (data.brands || []).map((b) => {
      const th = el("input", { type: "number", min: "0", step: "1", placeholder: "default " + NDR.rupees(data.defaults.high_value_threshold) });
      if (!b.threshold_is_default) th.value = String(b.high_value_threshold);
      const hv = el("input", { type: "checkbox", checked: b.high_value_check !== false });
      hv.addEventListener("change", () => { th.disabled = !hv.checked; });
      th.disabled = !hv.checked;
      const pre = el("input", { type: "checkbox", checked: b.prepaid_allowed });
      const save = el("button", { type: "button", class: "primary", text: "Save", onclick: () => {
        const body = {};
        const v = th.value.trim();
        if (v === "" && !b.threshold_is_default) body.high_value_threshold = null;
        else if (v !== "" && (b.threshold_is_default || Number(v) !== b.high_value_threshold)) body.high_value_threshold = Number(v);
        if (pre.checked !== b.prepaid_allowed) body.prepaid_allowed = pre.checked;
        if (hv.checked !== (b.high_value_check !== false)) body.high_value_check = hv.checked;
        if (!Object.keys(body).length) { toast("Nothing changed"); return; }
        call("/api/desk/brands/" + encodeURIComponent(b.brand), { method: "PUT", body: body }).then((r) => {
          if (!r.ok) { toast(r.data.error || "Not saved", true); return; }
          toast("Saved " + b.brand);
          loadBrands();
        });
      } });
      return el("tr", {}, [
        el("td", {}, [el("b", { text: b.brand })]),
        el("td", { text: String(b.ndrs) }),
        el("td", {}, [el("label", { class: "switch", title: "Send high-value COD orders to the desk" }, [hv, el("span")])]),
        el("td", {}, [th, b.threshold_is_default ? el("span", { class: "muted small", text: "  default" }) : null]),
        el("td", {}, [el("label", { class: "switch" }, [pre, el("span")])]),
        el("td", { class: "small muted", text: b.updated_by ? b.updated_by + " · " + NDR.day(b.updated_at) + " " + NDR.time(b.updated_at) : "—" }),
        el("td", {}, [save]),
      ]);
    });
    page.appendChild(el("div", { class: "panel" }, [el("table", { class: "table" }, [
      el("tr", {}, ["Brand", "NDRs", "High-value check", "High-value threshold (₹)", "Prepaid allowed", "Last changed", ""].map((h) => el("th", { text: h }))),
    ].concat(rows.length ? rows : [el("tr", {}, [el("td", { colspan: "7", class: "muted", text: "No brands yet: they appear once NDRs arrive." })])]))]));
  }

  // --- audit ----------------------------------------------------------------------------------

  let auditOptOuts = false; // the "Opt-outs only" filter (27 Dec)

  function loadAudit() {
    call("/api/desk/audit?limit=200").then((r) => {
      if (!r.ok) { if (r.status !== 401) toast(r.data.error || "Could not load the audit", true); return; }
      const page = clear($("view-audit"));
      page.appendChild(el("div", { class: "page-head" }, [el("div", { class: "grow" }, [
        el("h2", { text: "Audit" }), el("div", { class: "muted small", text: "What agents did (sign-ins, claims, takeovers, messages, bookings, brand changes, the night pause, voice notes on or off), and every opt-out, by the customer or the desk." })]),
        el("label", { class: "audit-filter" }, [el("input", { type: "checkbox", checked: auditOptOuts,
          onchange: (ev) => { auditOptOuts = ev.target.checked; loadAudit(); } }), " Opt-outs only"]),
        el("button", { type: "button", class: "ghost", text: "Refresh", onclick: loadAudit })]));
      const events = (r.data.events || []).filter((e) => !auditOptOuts || e.type === "opted_out");
      if (auditOptOuts && !events.length) page.appendChild(el("p", { class: "muted", text: "No opt-outs yet." }));
      const rows = events.map((e) => el("tr", {}, [
        el("td", { class: "small", text: NDR.day(e.at) + " " + NDR.time(e.at) }),
        el("td", { text: (e.actor || "").startsWith("agent:") ? e.actor.slice(6) : e.type === "opted_out" ? "customer" : e.actor || "" }),
        el("td", {}, [chip(e.type.replace(/_/g, " "), e.type === "opted_out" ? "red" : "blue")]),
        el("td", {}, [e.conversation_id ? el("a", { href: "#", class: "mono", text: e.conversation_id.slice(0, 8), onclick: (ev) => {
          ev.preventDefault(); tab = "all"; show("inbox"); open(e.conversation_id); } }) : null]),
        el("td", { class: "mono", text: summary(e.data || {}) }),
      ]));
      page.appendChild(el("div", { class: "panel" }, [el("table", { class: "table" }, [
        el("tr", {}, ["When", "Who", "What", "Conversation", "Details"].map((h) => el("th", { text: h }))),
      ].concat(rows))]));
    });
  }

  // --- the night pause (26 Dec): quiet hours on or off, and their times -----------------------

  let night = null;

  function minutesOf(hhmm) { const p = String(hhmm).split(":"); return Number(p[0]) * 60 + Number(p[1]); }

  function pausedNow(q) { // the same rule as the server's, on the IST clock
    if (!q || !q.enabled) return false;
    const d = new Date(), m = (d.getUTCHours() * 60 + d.getUTCMinutes() + 330) % 1440;
    const s = minutesOf(q.start), e = minutesOf(q.end);
    return s <= e ? m >= s && m < e : m >= s || m < e;
  }

  function loadNight() {
    call("/api/desk/settings").then((r) => {
      if (!r.ok) return;
      night = r.data.quiet_hours;
      renderNight();
      voiceSet = r.data.voice_notes || null;
      renderVoice();
    });
  }

  function renderNight() {
    const b = $("night-btn");
    if (!night) { b.hidden = true; return; }
    const now = pausedNow(night);
    b.hidden = false;
    b.className = "night" + (!night.enabled ? " off" : now ? " now" : "");
    $("night-label").textContent = !night.enabled ? "Night pause off" : now ? "Paused until " + night.end : "Night pause " + night.start + "–" + night.end;
    b.title = !night.enabled ? "Openers and reminders go out at any hour. Click to change."
      : now ? "Paused now: no openers or reminders to customers until " + night.end + " IST. Click to change."
        : "No openers or reminders from " + night.start + " to " + night.end + " IST. Click to change.";
  }
  setInterval(renderNight, 60000); // the pause starts and ends on the clock, not on a server push

  // Voice notes in the customer chat on or off (27 Dec). Shown wherever the chat is on and a Sarvam key
  // is set; VOICE_NOTES_ENABLED is only the starting value. The audio goes to Sarvam unmasked.
  let voiceSet = null;
  function renderVoice() {
    const b = $("voice-btn");
    if (!voiceSet || !voiceSet.available) { b.hidden = true; return; }
    b.hidden = false;
    b.className = "night voicebtn" + (voiceSet.on ? " on" : " off");
    $("voice-label").textContent = voiceSet.on ? "Voice notes on" : "Voice notes off";
    b.title = (voiceSet.on ? "Customers can send voice notes (Sarvam speech-to-text). Click to switch off."
      : "The chat's mic is hidden. Click to switch voice notes on.") +
      (voiceSet.updated_by ? " Last changed by " + voiceSet.updated_by + "." : "");
  }
  $("voice-btn").addEventListener("click", () => {
    if (!voiceSet) return;
    const on = !voiceSet.on;
    const ask = on ? "Switch voice notes on?\n\nCustomers get a mic in the chat. Their audio goes to Sarvam unmasked to be turned into text (a warning shows before every recording). " +
        "Make sure the Sarvam workspace keeps no data (0-day retention)."
      : "Switch voice notes off?\n\nThe mic disappears from every customer chat. Typed messages work as before.";
    if (!window.confirm(ask)) return;
    $("voice-btn").disabled = true;
    call("/api/desk/settings/voice-notes", { method: "PUT", body: { enabled: on } }).then((r) => {
      $("voice-btn").disabled = false;
      if (!r.ok) { toast(r.data.error || "Not saved", true); return; }
      voiceSet = r.data.voice_notes;
      renderVoice();
      toast(on ? "Voice notes on" : "Voice notes off: the mic is hidden in every chat");
    });
  });

  const nightDlg = $("night-dialog");
  function nightToggle() {
    const on = $("n-on").checked;
    $("n-on-label").textContent = on ? "On: openers and reminders wait for the morning" : "Off: they go out at any hour";
    $("n-start").disabled = $("n-end").disabled = !on;
  }
  $("night-btn").addEventListener("click", () => {
    if (!night) return;
    $("n-on").checked = night.enabled;
    $("n-start").value = night.start;
    $("n-end").value = night.end;
    $("n-error").hidden = true;
    $("n-save").disabled = false;
    const d = night.default || {};
    $("n-meta").textContent = (night.updated_by ? "Last changed by " + night.updated_by + ", " + NDR.day(night.updated_at) + " " + NDR.time(night.updated_at) + ". " : "") +
      "Server default: " + (d.enabled ? d.start + "–" + d.end : "off") + ". Every change is in the Audit.";
    nightToggle();
    nightDlg.showModal();
  });
  $("n-on").addEventListener("change", nightToggle);
  $("n-cancel").addEventListener("click", () => nightDlg.close());
  $("night-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const body = {};
    if ($("n-on").checked !== night.enabled) body.enabled = $("n-on").checked;
    if ($("n-start").value !== night.start) body.start = $("n-start").value;
    if ($("n-end").value !== night.end) body.end = $("n-end").value;
    if (!Object.keys(body).length) { nightDlg.close(); toast("Nothing changed"); return; }
    $("n-save").disabled = true;
    call("/api/desk/settings/quiet-hours", { method: "PUT", body: body }).then((r) => {
      $("n-save").disabled = false;
      if (!r.ok) { $("n-error").textContent = r.data.error || "Not saved"; $("n-error").hidden = false; return; }
      night = r.data.quiet_hours;
      renderNight();
      nightDlg.close();
      toast(night.enabled ? "Night pause on: " + night.start + "–" + night.end + " IST" : "Night pause off: openers go out at any hour");
    });
  });

  // --- the test NDR button (CH-05) ------------------------------------------------------------

  const dlg = $("test-ndr-dialog");
  $("test-ndr-btn").addEventListener("click", () => {
    $("t-result").hidden = true;
    $("t-error").hidden = true;
    $("t-create").disabled = false;
    dlg.showModal();
  });
  $("t-cancel").addEventListener("click", () => dlg.close());
  $("test-ndr-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    $("t-create").disabled = true;
    $("t-error").hidden = true;
    call("/api/desk/test-ndr", { method: "POST", body: {
      reason_code: $("t-reason").value, language: $("t-language").value,
      customer_name: $("t-name").value.trim() || "Asha Verma", send_opener: $("t-opener").checked,
    } }).then((r) => {
      $("t-create").disabled = false;
      if (!r.ok) { $("t-error").textContent = r.data.error || "Could not create the NDR"; $("t-error").hidden = false; return; }
      const d = r.data;
      const res = clear($("t-result"));
      res.hidden = false;
      res.appendChild(el("div", {}, ["AWB ", el("span", { class: "big", text: d.awb }), "   last 4 ", el("span", { class: "big", text: d.phone_last4 || "—" })]));
      res.appendChild(el("div", { class: "small", text: d.brand + " · " + NDR.rupees(d.cod_amount) + " COD · " + d.ndr_id }));
      if (d.high_value) res.appendChild(el("p", { class: "small", text: "High value for this brand: it went to the Queue, no message sent." }));
      if (d.phone_opted_out) res.appendChild(el("p", { class: "error small", text: "This sandbox phone said STOP earlier, so no messages will be sent to it." }));
      res.appendChild(el("p", {}, [
        el("a", { href: "chat.html?awb=" + encodeURIComponent(d.awb), target: "_blank", rel: "noopener", text: "Open the customer chat" }),
        d.conversation_id ? "   " : null,
        d.conversation_id ? el("a", { href: "#", text: "Open in the desk", onclick: (e) => {
          e.preventDefault(); dlg.close(); tab = "all"; show("inbox"); open(d.conversation_id); } }) : null,
      ]));
      loadList();
    });
  });

  // --- start ----------------------------------------------------------------------------------

  const saved = NDR.store.get(KEY);
  if (saved && saved.token && saved.expires_at * 1000 > Date.now()) { me = saved; startApp(); }
  else logout("");
})();
