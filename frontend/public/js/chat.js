// The customer chat (CH-01..05). Open with the AWB and the last 4 digits of the phone; then the
// conversation is live over a WebSocket (polling as a fallback). The session is kept for this tab only.
(function () {
  "use strict";
  var NDR = window.NDR, el = NDR.el;
  var KEY = "ndr.chat";
  var UI = {
    en: { placeholder: "Type a message", typing: "typing…", online: "online", team: "{name} from our team",
          teamBanner: "You're chatting with {name} from our team.", waitBanner: "Someone from our team will reply here soon.",
          stop: "You won't get any more messages from us.", done: "online", reconnecting: "connecting…",
          voiceTitle: "Before you record",
          voiceBody: "Your voice note goes to our speech-to-text service (Sarvam) to be turned into text. Please don't say anything private: no phone numbers, OTPs, or bank or card details. Type your address instead of saying it.",
          voiceNote: "It's sent as soon as you tap Send. We use Sarvam because running speech-to-text ourselves would need a lot of computing power.",
          voiceOk: "Record", voiceCancel: "Cancel", recCancel: "Cancel", recStop: "Send",
          transcribing: "Listening to your voice note…",
          micDenied: "We couldn't use your microphone. You can type your message instead.",
          tooShort: "That was too short. Please try again.", voiceFailed: "Voice notes aren't working right now. Please type your message." },
    hinglish: { placeholder: "Message likhiye", typing: "likh rahe hain…", online: "online", team: "{name}, hamari team se",
          teamBanner: "Aap hamari team ke {name} se baat kar rahe hain.", waitBanner: "Hamari team se koi jald hi yahan reply karega.",
          stop: "Aapko ab hamare messages nahi aayenge.", done: "online", reconnecting: "connect ho raha hai…",
          voiceTitle: "Record karne se pehle",
          voiceBody: "Aapka voice note text mein badalne ke liye hamari speech-to-text service (Sarvam) ko jaata hai. Kuch bhi private na bolein: phone number, OTP, bank ya card details nahi. Address bolne ki jagah type karein.",
          voiceNote: "Send dabate hi yeh chala jayega. Hum Sarvam use karte hain, kyunki khud speech-to-text chalane mein bahut computing lagti hai.",
          voiceOk: "Record karein", voiceCancel: "Rehne dein", recCancel: "Rehne dein", recStop: "Bhejein",
          transcribing: "Aapka voice note sun rahe hain…",
          micDenied: "Microphone nahi chal paaya. Aap message type kar sakte hain.",
          tooShort: "Recording bahut chhoti thi. Phir se try karein.", voiceFailed: "Voice note abhi nahi chal raha. Kripya message type karein." },
    hi: { placeholder: "संदेश लिखें", typing: "लिख रहे हैं…", online: "ऑनलाइन", team: "{name}, हमारी टीम से",
          teamBanner: "आप हमारी टीम के {name} से बात कर रहे हैं।", waitBanner: "हमारी टीम से कोई जल्द ही यहाँ जवाब देगा।",
          stop: "अब आपको हमारे संदेश नहीं आएँगे।", done: "ऑनलाइन", reconnecting: "जुड़ रहा है…",
          voiceTitle: "रिकॉर्ड करने से पहले",
          voiceBody: "आपका वॉइस नोट टेक्स्ट में बदलने के लिए हमारी स्पीच-टू-टेक्स्ट सेवा (Sarvam) को जाता है। कुछ भी निजी न बोलें: फ़ोन नंबर, OTP, बैंक या कार्ड की जानकारी नहीं। पता बोलने के बजाय टाइप करें।",
          voiceNote: "भेजें दबाते ही यह चला जाएगा। हम Sarvam इस्तेमाल करते हैं, क्योंकि खुद स्पीच-टू-टेक्स्ट चलाने में बहुत कंप्यूटिंग लगती है।",
          voiceOk: "रिकॉर्ड करें", voiceCancel: "रहने दें", recCancel: "रहने दें", recStop: "भेजें",
          transcribing: "आपका वॉइस नोट सुन रहे हैं…",
          micDenied: "माइक्रोफ़ोन नहीं चल पाया। आप संदेश टाइप कर सकते हैं।",
          tooShort: "रिकॉर्डिंग बहुत छोटी थी। फिर से कोशिश करें।", voiceFailed: "वॉइस नोट अभी काम नहीं कर रहा। कृपया संदेश टाइप करें।" },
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
  var session = null, live = null, view = { language: "en", state: "open", agent: null, brand: null, voice: false };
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
    if ("voice_notes" in snap) view.voice = !!snap.voice_notes;
    (snap.messages || []).forEach(add);
    quickReplies(snap.quick_replies || []);
    header();
    banner();
    $("text").placeholder = ui("placeholder");
    micButton();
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
    hint("");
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

  // --- voice notes (27 Dec) -------------------------------------------------------------------
  // The mic asks first, every time: the recording goes to the speech-to-text service as it is (it can't
  // be masked), so nothing private should be said. The text comes back into the message box; the
  // customer reads it, can change it, and sends it like any typed message (STOP, masking, the bot).

  var MAX_REC_S = 25, rec = null;

  function canRecord() {
    return !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.MediaRecorder);
  }

  function micButton() {
    $("mic").hidden = !(view.voice && canRecord() && view.state !== "opted_out");
  }

  function hint(text, bad) {
    var h = $("voice-hint");
    h.textContent = text || "";
    h.hidden = !text;
    h.classList.toggle("bad", !!bad);
  }

  var voiceDlg = $("voice-dialog");
  $("mic").addEventListener("click", function () {
    if (rec || !session) return;
    $("voice-title").textContent = ui("voiceTitle");
    $("voice-body").textContent = ui("voiceBody");
    $("voice-note").textContent = ui("voiceNote");
    $("voice-ok").textContent = ui("voiceOk");
    $("voice-cancel").textContent = ui("voiceCancel");
    voiceDlg.showModal();
  });
  $("voice-cancel").addEventListener("click", function () { voiceDlg.close(); });
  $("voice-ok").addEventListener("click", function () { voiceDlg.close(); startRecording(); });

  function mimeType() {
    var types = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"];
    for (var i = 0; i < types.length; i++) {
      if (window.MediaRecorder.isTypeSupported && window.MediaRecorder.isTypeSupported(types[i])) return types[i];
    }
    return "";
  }

  function startRecording() {
    hint("");
    navigator.mediaDevices.getUserMedia({ audio: true }).then(function (stream) {
      var type = mimeType();
      var recorder = type ? new MediaRecorder(stream, { mimeType: type }) : new MediaRecorder(stream);
      rec = { recorder: recorder, stream: stream, chunks: [], started: Date.now(), cancelled: false, timer: null };
      recorder.ondataavailable = function (e) { if (rec && e.data && e.data.size) rec.chunks.push(e.data); };
      recorder.onstop = finishRecording;
      recorder.start(250); // small chunks: a stop never leaves an empty file
      $("rec-cancel").textContent = ui("recCancel");
      $("rec-stop").textContent = ui("recStop");
      $("rec").hidden = false;
      $("composer").hidden = true;
      tick();
      rec.timer = setInterval(tick, 250);
    }, function () { hint(ui("micDenied"), true); });
  }

  function tick() {
    if (!rec) return;
    var s = Math.floor((Date.now() - rec.started) / 1000);
    $("rec-time").textContent = Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0");
    if (s >= MAX_REC_S) stopRecording(false);
  }

  function stopRecording(cancel) {
    if (!rec || rec.recorder.state === "inactive") return;
    rec.cancelled = cancel;
    rec.recorder.stop();
  }
  $("rec-stop").addEventListener("click", function () { stopRecording(false); });
  $("rec-cancel").addEventListener("click", function () { stopRecording(true); });

  function finishRecording() {
    var r = rec;
    rec = null;
    if (!r) return;
    clearInterval(r.timer);
    r.stream.getTracks().forEach(function (t) { t.stop(); }); // the mic light goes off
    $("rec").hidden = true;
    $("composer").hidden = false;
    if (r.cancelled || !session) return;
    var type = (r.recorder.mimeType || "audio/webm").split(";")[0];
    var blob = new Blob(r.chunks, { type: type });
    if (blob.size < 1000 || Date.now() - r.started < 800) { hint(ui("tooShort"), true); return; }
    hint(ui("transcribing"));
    $("mic").disabled = true;
    fetch(NDR.config.api + "/api/chat/voice", {
      method: "POST", cache: "no-store", body: blob,
      headers: { "Authorization": "Bearer " + session.token, "Content-Type": type },
    }).then(function (res) {
      return res.json().then(function (d) { return { ok: res.ok, status: res.status, data: d }; },
        function () { return { ok: false, status: res.status, data: {} }; });
    }, function () { return { ok: false, status: 0, data: {} }; }).then(function (r2) {
      $("mic").disabled = false;
      if (r2.status === 401) { leave("Your chat session has ended. Please open the chat again."); return; }
      if (r2.status === 404) { view.voice = false; micButton(); hint(ui("voiceFailed"), true); return; } // switched off from the desk
      if (!r2.ok || !r2.data.text) { hint(r2.data.error || ui("voiceFailed"), true); return; }
      // Straight to the bot as the customer's message (27 Dec): the same path as typed text, so STOP,
      // masking and the read-back with a yes before any TMS write all apply. A mis-heard day is caught there.
      hint("");
      if (sending) { var t = $("text"); t.value = r2.data.text; grow(); return; } // a message is still going: theirs to send
      send(r2.data.text);
    });
  }

  function leave(message) {
    if (rec) stopRecording(true);
    hint("");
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
