// The customer chat (CH-01..05). Open with the AWB and the last 4 digits of the phone; then the
// conversation is live over a WebSocket (polling as a fallback). The session is kept for this tab only.
(function () {
  "use strict";
  var NDR = window.NDR, el = NDR.el;
  var KEY = "ndr.chat";
  var UI = {
    en: { placeholder: "Type a message", typing: "typing…", online: "online", team: "{name} from our team",
          teamBanner: "You're chatting with {name} from our team.", waitBanner: "Someone from our team will reply here soon.",
          stop: "You won't get any more messages from us.", done: "online", reconnecting: "connecting…" },
    hinglish: { placeholder: "Message likhiye", typing: "likh rahe hain…", online: "online", team: "{name}, hamari team se",
          teamBanner: "Aap hamari team ke {name} se baat kar rahe hain.", waitBanner: "Hamari team se koi jald hi yahan reply karega.",
          stop: "Aapko ab hamare messages nahi aayenge.", done: "online", reconnecting: "connect ho raha hai…" },
    hi: { placeholder: "संदेश लिखें", typing: "लिख रहे हैं…", online: "ऑनलाइन", team: "{name}, हमारी टीम से",
          teamBanner: "आप हमारी टीम के {name} से बात कर रहे हैं।", waitBanner: "हमारी टीम से कोई जल्द ही यहाँ जवाब देगा।",
          stop: "अब आपको हमारे संदेश नहीं आएँगे।", done: "ऑनलाइन", reconnecting: "जुड़ रहा है…" },
    ta: { placeholder: "செய்தியை எழுதுங்கள்", typing: "எழுதுகிறார்…", online: "ஆன்லைன்", team: "{name}, எங்கள் குழுவிலிருந்து",
          teamBanner: "நீங்கள் எங்கள் குழுவின் {name} உடன் பேசுகிறீர்கள்.", waitBanner: "எங்கள் குழுவிலிருந்து ஒருவர் விரைவில் இங்கே பதிலளிப்பார்.",
          stop: "இனி எங்களிடமிருந்து செய்திகள் வராது.", done: "ஆன்லைன்", reconnecting: "இணைக்கிறது…" },
    te: { placeholder: "సందేశం రాయండి", typing: "రాస్తున్నారు…", online: "ఆన్లైన్", team: "{name}, మా టీమ్ నుండి",
          teamBanner: "మీరు మా టీమ్ లోని {name} తో మాట్లాడుతున్నారు.", waitBanner: "మా టీమ్ నుండి ఎవరైనా త్వరలో ఇక్కడ జవాబు ఇస్తారు.",
          stop: "ఇకపై మా నుండి సందేశాలు రావు.", done: "ఆన్లైన్", reconnecting: "కనెక్ట్ అవుతోంది…" },
    kn: { placeholder: "ಸಂದೇಶ ಬರೆಯಿರಿ", typing: "ಬರೆಯುತ್ತಿದ್ದಾರೆ…", online: "ಆನ್ಲೈನ್", team: "{name}, ನಮ್ಮ ತಂಡದಿಂದ",
          teamBanner: "ನೀವು ನಮ್ಮ ತಂಡದ {name} ಜೊತೆ ಮಾತನಾಡುತ್ತಿದ್ದೀರಿ.", waitBanner: "ನಮ್ಮ ತಂಡದಿಂದ ಯಾರಾದರೂ ಶೀಘ್ರದಲ್ಲೇ ಇಲ್ಲಿ ಉತ್ತರಿಸುತ್ತಾರೆ.",
          stop: "ಇನ್ನು ಮುಂದೆ ನಮ್ಮಿಂದ ಸಂದೇಶಗಳು ಬರುವುದಿಲ್ಲ.", done: "ಆನ್ಲೈನ್", reconnecting: "ಸಂಪರ್ಕಿಸುತ್ತಿದೆ…" }
  };

  var $ = function (id) { return document.getElementById(id); };
  var session = null, live = null, view = { language: "en", state: "open", agent: null, brand: null };
  var seen = {}, lastId = 0, lastDay = "", lastFrom = "", sending = false, typingRow = null, pending = [];
  var typingTimer = null; // the dots start 400 ms after a send, and only if we are still waiting
  var connection = "live";

  function ui(key) {
    var table = UI[view.language] || UI.en;
    return (table[key] || UI.en[key] || "").replace("{name}", view.agent || "");
  }

  // --- entry ---------------------------------------------------------------------------------

  function showEntry(message) {
    $("entry").hidden = false;
    $("chat").hidden = true;
    $("leave").hidden = true;
    $("title").textContent = "Dellivery";
    $("status").textContent = "delivery help";
    $("avatar").textContent = "D";
    var err = $("start-error");
    err.hidden = !message;
    err.textContent = message || "";
    var awb = new URLSearchParams(window.location.search).get("awb");
    if (awb && !$("awb").value) $("awb").value = awb.slice(0, 64);
    ($("awb").value ? $("last4") : $("awb")).focus();
  }

  $("last4").addEventListener("input", function () { this.value = this.value.replace(/\D/g, "").slice(0, 4); });

  $("start-form").addEventListener("submit", function (ev) {
    ev.preventDefault();
    var awb = $("awb").value.trim(), last4 = $("last4").value.trim();
    if (!awb || last4.length !== 4) {
      showEntry("Enter your tracking number and the last 4 digits of your phone number.");
      return;
    }
    $("start-btn").disabled = true;
    $("start-btn").textContent = "Opening…";
    NDR.request("/api/chat/start", { method: "POST", body: { awb: awb, phone_last4: last4 } }).then(function (r) {
      $("start-btn").disabled = false;
      $("start-btn").textContent = "Open chat";
      if (!r.ok) { showEntry(r.data.error || "Something went wrong. Please try again."); return; }
      session = { token: r.data.session, expires_at: r.data.expires_at, conversation_id: r.data.conversation_id };
      NDR.store.set(KEY, session);
      $("last4").value = "";
      openChat(r.data);
    });
  });

  // --- the conversation ----------------------------------------------------------------------

  function openChat(snap) {
    $("entry").hidden = true;
    $("chat").hidden = false;
    $("leave").hidden = false;
    NDR.clear($("messages"));
    seen = {}; lastId = 0; lastDay = ""; lastFrom = ""; pending = [];
    apply(snap);
    if (live) live.stop();
    live = NDR.live({
      path: "/ws/chat",
      auth: function () { return { type: "auth", session: session.token, after: lastId }; },
      onMessage: function (msg) { if (msg.type === "update") apply(msg); },
      poll: function () { refresh(); },
      onStatus: function (s) { connection = s; header(); },
      onAuthLost: function () { leave("Your chat session has ended. Please open the chat again."); }
    });
    $("text").focus();
  }



  function refresh() {
    if (!session) return;
    NDR.request("/api/chat/messages?after=" + lastId, { token: session.token }).then(function (r) {
      if (r.status === 401) { leave("Your chat session has ended. Please open the chat again."); return; }
      if (r.ok) apply(r.data);
    });
  }

  function apply(snap) {
    if (!snap) return;
    ["language", "state", "agent", "brand"].forEach(function (k) { if (k in snap) view[k] = snap[k]; });
    (snap.messages || []).forEach(add);
    quickReplies(snap.quick_replies || []);
    header();
    banner();
    $("text").placeholder = ui("placeholder");
  }

  function header() {
    $("title").textContent = view.brand ? "Dellivery · " + view.brand : "Dellivery";
    $("avatar").textContent = (view.agent || view.brand || "D").charAt(0).toUpperCase();
    var s = $("status");
    s.classList.toggle("typing", !!typingRow);
    if (connection === "reconnecting") s.textContent = ui("reconnecting");
    else if (typingRow) s.textContent = ui("typing");
    else if (view.agent) s.textContent = ui("team");
    else s.textContent = ui("online");
  }

  function banner() {
    var b = $("banner");
    b.className = "banner";
    if (view.state === "opted_out") { b.textContent = ui("stop"); b.classList.add("stop"); b.hidden = false; }
    else if (view.agent) { b.textContent = ui("teamBanner"); b.classList.add("team"); b.hidden = false; }
    else if (view.state === "team") { b.textContent = ui("waitBanner"); b.classList.add("team"); b.hidden = false; }
    else b.hidden = true;
  }

  function add(m) {
    if (seen[m.id]) return;
    seen[m.id] = true;
    if (m.id > lastId) lastId = m.id;
    if (m.from === "customer") dropPending(m.text);
    if (m.from !== "customer") stopTyping();
    var list = $("messages");
    var day = NDR.day(m.at);
    if (day && day !== lastDay) { list.appendChild(el("div", { class: "daychip", text: day })); lastDay = day; lastFrom = ""; }
    list.insertBefore(bubble(m), typingRow);
    scroll();
  }

  function bubble(m, extra) {
    var out = m.from === "customer";
    var first = lastFrom !== m.from + (m.author || "");
    lastFrom = m.from + (m.author || "");
    var body = el("div", { class: "bubble" }, [
      m.from === "agent" && first ? el("div", { class: "author", text: (m.author || "Team") + " · Dellivery team" }) : null,
      NDR.richText(m.text),
      el("span", { class: "meta" }, [NDR.time(m.at), out ? el("span", { class: "tick", text: extra === "pending" ? "Sending" : "✓✓" }) : null])
    ]);
    return el("div", { class: "row " + (out ? "out" : "in") + (first ? " first" : "") + (extra ? " " + extra : "") }, [body]);
  }

  function dropPending(text) {
    for (var i = 0; i < pending.length; i++) {
      if (pending[i].text === text) { pending[i].node.remove(); pending.splice(i, 1); return; }
    }
  }

  function startTyping() {
    if (typingRow || view.agent || view.state === "team" || view.state === "opted_out") return;
    typingRow = el("div", { class: "row in first" }, [el("div", { class: "bubble typing-bubble" }, [el("i"), el("i"), el("i")])]);
    $("messages").appendChild(typingRow);
    scroll();
    header();
  }

  function stopTyping() {
    if (!typingRow) return;
    typingRow.remove();
    typingRow = null;
    header();
  }

  function scroll() { var l = $("messages"); l.scrollTop = l.scrollHeight; }

  function quickReplies(options) {
    var q = NDR.clear($("quick"));
    q.hidden = options.length === 0;
    options.forEach(function (o) { q.appendChild(el("button", { type: "button", text: o, onclick: function () { send(o); } })); });
  }

  function send(text) {
    text = (text || "").trim();
    if (!text || sending || !session) return;
    sending = true;
    $("send").disabled = true;
    quickReplies([]);
    var p = { text: text, node: bubble({ from: "customer", text: text, at: new Date().toISOString() }, "pending") };
    pending.push(p);
    $("messages").insertBefore(p.node, typingRow);
    scroll();
    // A fast answer (STOP, a desk conversation, an error) used to come back before the 400 ms were up:
    // the dots then started after it and stayed, with nobody typing.
    typingTimer = setTimeout(function () { typingTimer = null; if (sending) startTyping(); }, 400);
    NDR.request("/api/chat/messages", { method: "POST", token: session.token, body: { text: text, after: lastId } })
      .then(function (r) {
        clearTimeout(typingTimer);
        typingTimer = null;
        sending = false;
        $("send").disabled = false;
        if (r.status === 401) { leave("Your chat session has ended. Please open the chat again."); return; }
        if (!r.ok) {
          stopTyping();
          p.node.classList.add("failed");
          p.node.querySelector(".meta").textContent = r.data.error || "not sent";
          return;
        }
        apply(r.data);
        stopTyping();
      });
  }

  $("composer").addEventListener("submit", function (ev) {
    ev.preventDefault();
    var t = $("text");
    var text = t.value;
    t.value = "";
    grow();
    send(text);
  });

  $("text").addEventListener("keydown", function (ev) {
    if (ev.key === "Enter" && !ev.shiftKey) { ev.preventDefault(); $("composer").requestSubmit(); }
  });

  function grow() { var t = $("text"); t.style.height = "auto"; t.style.height = Math.min(t.scrollHeight, 120) + "px"; }
  $("text").addEventListener("input", grow);

  function leave(message) {
    if (live) { live.stop(); live = null; }
    session = null;
    NDR.store.drop(KEY);
    clearTimeout(typingTimer);
    typingTimer = null;
    stopTyping();
    showEntry(message);
  }

  $("leave").addEventListener("click", function () { leave(""); });

  // --- start: an open session in this tab comes back where it was ------------------------------

  var saved = NDR.store.get(KEY);
  if (saved && saved.token && saved.expires_at * 1000 > Date.now()) {
    session = saved;
    NDR.request("/api/chat/messages?after=0", { token: saved.token }).then(function (r) {
      if (r.ok) openChat(r.data);
      else leave(r.status === 401 ? "" : (r.data.error || ""));
    });
  } else {
    showEntry("");
  }
})();
