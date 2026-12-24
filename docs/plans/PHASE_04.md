# Phase 4 implementation plan: customer chat page and desk console

**Roadmap:** `docs/PHASES.md`, Phase 4 · **Spec:** `PRODUCT_FEATURES.md` · **Builds on:** Phases 1–3 (`docs/plans/PHASE_01.md`, `PHASE_02.md`, `PHASE_03.md`; Phase 3 built and tested 24 Dec, not yet committed)
**Status:** Agreed 24 Dec 2026. The user chose WebSockets (D2), Firebase Hosting for both pages (D1), a WhatsApp-style customer page, an easy desk, a test-NDR button on the desk (D11), and two brand rules in the desk console now (D15–D18, pulled forward from Phase 5). D12 was changed after the user asked where 70% comes from (§15).
**Time box:** Fri 25 – Sat 26 Dec (`GAME_PLAN.md`). Cut order if behind: §13.

## 1. Objective

- **Customers:** a WhatsApp-style web chat. They open it with their AWB and the last 4 digits of their phone, and can start the conversation themselves.
- **The desk:** a console that shows every conversation live and what each one is waiting on, can claim, take over midway and hand back, books through the same TMS queue and keys, sets two brand rules, and shows the numbers.
- Both pages are **static files on Firebase Hosting**; they call the API on EC2 over HTTPS and WebSockets.

## 2. Current repository assessment

- **Reusable:** the engine (per-conversation lock, write path with chains and BAD_DATE retry, timers), desk states (`desk` + `desk_reason` + `desk_item_created`), the events timeline, the job queue (`{ndr_id}:{action}` keys, `rewrite`), the pincode check, `rules.slots`, the Phase 3 read endpoints, the pacer's high-value check (one global threshold today).
- **Available:** `uvicorn[standard]` includes `websockets` 17.4; Caddy's `reverse_proxy` passes WebSockets through; uvicorn pings sockets every 20 s. Node 22 + npm are installed; the Firebase CLI is not (the user installs it and logs in).
- **Missing:** CORS, any login, claim/takeover columns, agent messages, a sandbox-NDR call in the TMS client, brand rules, any frontend.
- **Order:** commit Phase 3 first. Phases 2–3 are not deployed (the server is at migration `0003`).

## 3. Requirements covered

| Area | Features |
|---|---|
| Channel | CH-01 (WebSockets), CH-02 (chat page), CH-05 (test-NDR button) |
| Console | OPS-01 login, OPS-02 live list + filters, OPS-03 conversation view + timeline + silence countdown, OPS-04 takeover + desk actions, OPS-05 desk queue + claim |
| Metrics (from Phase 5) | the 4 M5 numbers (contacted, resolved, rescued %, time to resolve) + ₹ per rescue + estimated RTO cost avoided (labelled, with sensitivity) + a safety box |
| Brands (from Phase 5, part) | BRAND-01/02 for two rules only: high-value threshold, prepaid allowed |
| Deployment | DEP-02 (Firebase Hosting, CORS, WSS via Caddy) |
| Stays in Phase 5 | settings page, other brand rules (tone, languages, address mode, voice, max days), per-brand metric breakdown |

## 4. Proposed architecture

```
Firebase Hosting: chat.html, desk.html, js/, css/      static, no build, no secrets (config.js = API URL)
      │ HTTPS fetch + WSS
      ▼
Caddy (EC2) ─► FastAPI
   /api/chat/*   customer: AWB + last 4 digits → signed session token
   /api/desk/*   console: agent name + shared password → signed agent token
   /ws/chat  /ws/desk   first frame = token; the server pushes what changed
      │
   Engine (same lock, same write path) ── on_change(conversation_id) ──► live hub (in process) ─► sockets
```

- The WebSocket carries **change notices**: the customer socket gets the new messages after its last id; the desk socket gets `{changed: conversation_id}` and the page fetches what it shows. A reconnect asks for everything after the last id, so nothing is lost.
- If a socket fails 3 times in a row, the page falls back to fetching every 3 s.
- Brand rules are read when used (a conversation starts, a turn runs, the pacer picks an NDR), from a small in-process cache cleared on every change.

## 5. Technical decisions

| # | Decision | Why |
|---|---|---|
| D1 | **Plain HTML, CSS and JavaScript, no build step**, hosted on Firebase (the spec said React) | Deploy is copying files; no npm dependencies; judges can read it; saves about a day. It can still look polished |
| D2 | **WebSockets** (user's choice), one per page, carrying change notices; data comes from the REST endpoints | One source of truth; resync after a reconnect is a normal fetch |
| D3 | **Socket login in the first frame**, not the URL (browsers can't set headers on a WebSocket; URLs end up in access logs). The server closes a socket that doesn't authenticate within 5 s, and refuses an `Origin` not in `CORS_ORIGINS` | Tokens never logged; only our pages connect |
| D4 | **Customer entry: AWB + last 4 digits of the phone.** One generic error for any mismatch; 5 wrong tries lock that AWB for 15 minutes; our own key only; eval conversations are never reachable | An AWB is printed on the parcel label: alone it is no secret |
| D5 | **The customer can start the conversation** (source `web`); pacer conversations open on the same page. A customer-started chat is answered at any hour | Real customers even with the pacer off (D9 of Phase 3) |
| D6 | **Desk login: agent name + shared password** (`DESK_PASSWORD`), a signed token (stdlib HMAC) in the `Authorization` header, 12 h expiry; wrong passwords are rate-limited | OPS-01; a header avoids cross-site cookie trouble between Firebase and EC2 |
| D7 | **Takeover:** the bot stops answering, **STOP still works**, the agent's messages pass the same send-time opt-out check, the silence clock stops; hand back lets the bot answer the next message | OPS-04 |
| D8 | **Claim:** a second agent's claim gets 409. A claimed silence handoff is not handed back to the bot automatically (TIME-04) | OPS-05 |
| D9 | **Desk actions use the bot's own write path:** the same checks (slot window, Sundays, pincode), the same jobs and `{ndr_id}:{action}` keys, the same "Booked ✔" message. Actions: re-attempt, address + re-attempt, prepaid + re-attempt, return, **retry a failed write** (same key; after a TMS refusal the date or address can change first, because a 422 is not stored by the TMS), **close** | "A desk retry reuses the stored key"; one write path to trust |
| D10 | **No desk reschedule after a write has landed.** A new key would add a second `REATTEMPT_SCHEDULED`, which is a double booking (open question for Karan) | "Never double-book" |
| D11 | **Test-NDR button** calls `POST /v1/sandbox/ndr` through our backend (the key never reaches the browser), optionally sends the opener, and shows the AWB, the phone's last 4 digits and the chat link. **On for EC2 too** (`DEMO_NDR_ENABLED`): it is a demo control | Replaces Postman (CH-05) |
| D12 | **Metrics** follow spec §8; eval conversations excluded by default (a toggle includes them). The RTO-cost estimate is **labelled on screen** as an estimate assuming 70% of re-attempts deliver (**Ritu's target, not measured**) and shown at 50/70/90%. Settings `RTO_COST_MIN_INR=150`, `RTO_COST_MAX_INR=200`, `ASSUMED_DELIVERY_SUCCESS=0.70` | §15; a target used as an assumption must not look like a result |
| D13 | **Page safety:** every message is rendered with `textContent` (never `innerHTML`); only `https://` links are made clickable; a Content-Security-Policy in `firebase.json`; the customer API never returns template ids, masked text, the phone or the address | M6; script injection |
| D14 | **Switches:** `CHAT_ENABLED`, `DESK_ENABLED` (off without `DESK_PASSWORD`), `CORS_ORIGINS`, `DEMO_NDR_ENABLED`, `DESK_TOKEN_SECRET` (random per start when empty: everyone logs in again after a restart) | Same pattern as the eval hooks |
| D15 | **A `brands` table** (migration 0006): `high_value_threshold` (₹, empty = `HIGH_VALUE_THRESHOLD`), `prepaid_allowed` (default on), who and when. A brand without a row uses the defaults. A **Brands tab** in the console edits them; every change is an event `brand_rule_changed {brand, field, old, new}` by `agent:<name>` | BRAND-01 (two rules), audited |
| D16 | **Eval conversations ignore brand rules** and always use the defaults (all actions on, no high-value routing) | A judge's hidden test for a brand must not fail because someone flipped a toggle |
| D17 | **High value per brand:** the pacer routes COD ≥ the brand's threshold to the desk with no message (as today); a **customer-started** chat on such an NDR goes to the desk with **one** holding line ("someone from our team will reply here shortly"); **hand back on a conversation with no messages sends the bot's opener** (the desk decides the bot can handle it). A changed threshold applies to new conversations only | INT-05 per brand; a customer is never left staring at an empty chat |
| D18 | **Prepaid off for a brand:** the agent's `stage_prepaid` tool is removed and refused in code if called; the COD-not-ready instructions only offer another day; the opener and the reminder use cash-only templates (4 languages); the desk's prepaid action is hidden. Any logged-in agent can change brand rules (no roles in the pilot), said in the README | BRAND-02; the model test runs again |

## 6. Files to create or modify

**New**
- `backend/alembic/versions/0006_desk.py`: claim/takeover/activity columns, `messages.author`, `brands`
- `backend/app/auth.py`: signed tokens, password check, try limiter
- `backend/app/live/__init__.py`, `hub.py`: in-process publish/subscribe (no app imports)
- `backend/app/api/chat.py` (customer), `desk.py` (console), `live.py` (the two sockets)
- `backend/app/desk/__init__.py`, `metrics.py` (queries + pure maths), `brands.py` (rules with cache)
- `backend/app/rules/identity.py`: the last-4 check
- `frontend/firebase.json`, `frontend/.firebaserc.example`, `frontend/public/index.html`, `chat.html`, `desk.html`, `css/chat.css`, `css/desk.css`, `js/config.js`, `js/api.js`, `js/live.js`, `js/chat.js`, `js/desk.js`
- `eval/run_console_smoke.py`: drives the APIs and sockets the way the pages do
- Tests: `tests/unit/test_auth.py`, `test_identity.py`, `test_metrics.py`; `tests/integration/test_chat.py`, `test_desk.py`, `test_live.py`, `test_brands.py`

**Modified**
- `backend/app/config.py`, `.env.example`, `.env.prod.example`
- `backend/app/models.py` (columns, `Brand`, source `web`, sender `agent`)
- `backend/app/engine/engine.py` (claim, takeover, hand back, agent message, desk action, close, `on_change`, brand rules), `core.py` (the paused turn, cash-only playbook, holding line)
- `backend/app/agent/harness.py`, `tools.py`, `prompt.py` (prepaid allowed or not)
- `backend/app/templates/messages.py` (cash-only opener and reminder, desk holding line)
- `backend/app/tms/client.py`, `fake.py` (`POST /v1/sandbox/ndr`), `queue.py` (requeue a failed job), `backend/app/rules/slots.py` (bookable slots list)
- `backend/app/intake/pacer.py` (threshold per brand), `backend/app/main.py` (CORS, routers, hub), `backend/app/api/common.py`
- `backend/tests/unit/test_module_boundaries.py`, `eval/run_model_test.py` (warn when a brand rule is not the default)
- `README.md`, `PRODUCT_FEATURES.md` (spec changes), `docs/PHASES.md`, `GAME_PLAN.md`

## 7. API and data contracts

**Migration 0006**
- `conversations`: `claimed_by varchar(80)`, `claimed_at`, `taken_over_by varchar(80)`, `taken_over_at`, `last_activity_at` (+ index for the live list)
- `messages`: `author varchar(80)` (the agent's name; `sender = agent`)
- `brands`: `name varchar(80)` PK, `high_value_threshold numeric(10,2)` null, `prepaid_allowed bool default true`, `updated_by`, `updated_at`

**Customer API** (`CHAT_ENABLED`; session token in `Authorization: Bearer`)
- `POST /api/chat/start {awb, phone_last4}` → `{session, conversation_id, messages: [{id, from: bot|customer|agent, author?, text, at}], quick_replies: [..], agent: name|null, state}`; 401 `{"error": "AWB and phone number don't match"}`; 429 after 5 misses
- `GET /api/chat/messages?after=<id>` → `{messages, quick_replies, agent, state}`
- `POST /api/chat/messages {text}` → `{messages}` (the new ones, after the turn is acted on)
- `quick_replies`: Yes / No in the chat's language after a read-back (`readback.*`, `reminder.readback.*`)

**Desk API** (`DESK_ENABLED`; agent token in `Authorization: Bearer`)
- `POST /api/desk/login {name, password}` → `{token, name, expires_at}`
- `GET /api/desk/conversations?tab=queue|live|waiting|done|all&reason&language&source&eval=exclude|include|only&q&limit` → rows `{conversation_id, awb, ndr_id, brand, reason_code, language, source, is_eval, state, outcome, desk_reason, waiting_on, claimed_by, taken_over_by, silence_deadline, reminders_sent, cod_amount, last_message {from, text, at}, last_activity_at}` + `counts` per tab
  - `waiting_on`: `customer` (active / awaiting_confirm), `tms` (writing), `desk` (desk / handoff_pending), `agent` (taken over), `done`
- `GET /api/desk/conversations/{id}` → the NDR (name, phone, address, items, COD), conversation, staged change, booking, messages (with `safe_text`: "what the AI saw"), `timeline` (every event of the shipment), `jobs`, the brand's rules, the allowed desk actions
- `POST /api/desk/conversations/{id}/claim`, `/release`, `/takeover`, `/handback`, `/messages {text}`
- `POST /api/desk/conversations/{id}/actions {action: reattempt|address|prepaid|rto|retry|close, date?, slot?, address?: {line1, landmark, pincode}, reason?}` → `{messages, state}`; 409 with the reason when not allowed
- `GET /api/desk/slots?conversation_id=` → bookable `[{date, slot, label}]`
- `GET /api/desk/metrics?from&to&eval=exclude|include` → §8 numbers, `rto_cost_avoided {assumed_success, at: {"0.5": [lo, hi], "0.7": [..], "0.9": [..]}}`, safety, key health
- `POST /api/desk/test-ndr {reason_code, language, customer_name, send_opener}` → `{awb, ndr_id, phone_last4, chat_url, conversation_id?, high_value, phone_opted_out}`
- `GET /api/desk/brands` → `[{brand, high_value_threshold, prepaid_allowed, is_default, updated_by, updated_at, ndrs}]` + defaults; `PUT /api/desk/brands/{brand} {high_value_threshold?, prepaid_allowed?}`; `GET /api/desk/audit?limit=` (brand changes, claims, takeovers, desk actions)

**Sockets**
- `/ws/chat`: client `{type: auth, session, after}` → server `{type: messages, messages}`, `{type: status, typing, agent, state, quick_replies}`
- `/ws/desk`: client `{type: auth, token}` → server `{type: changed, conversation_id, kind}`, `{type: metrics_stale}`

**Events** (actor `agent:<name>` or `customer`): `chat_started`, `chat_login_failed` (no digits), `desk_claimed`, `desk_released`, `takeover_started`, `handed_back`, `agent_message`, `desk_action`, `desk_closed`, `brand_rule_changed`

## 8. Ordered implementation tasks

| Task | What | Verified by |
|---|---|---|
| T1 | Settings (D14, D12), migration `0006`, models, source `web` | Migration up/down on a fresh DB; settings tests |
| T2 | `auth.py` (tokens, password, try limiter), `rules/identity.py`, CORS | Unit: expiry, tampering, constant-time compare, lockout; CORS preflight test |
| T3 | Live hub, `Engine.on_change`, `/ws/chat`, `/ws/desk` (auth frame, origin check, push) | Integration: a turn and a timer reminder push to both sockets; bad token / bad origin closed |
| T4 | Customer API: start (match, lockout, reuse or start, opted out), messages, quick replies, typing status | Integration with the fake TMS |
| T5 | Engine desk methods: claim, takeover, hand back (opener when no messages), agent message, the paused turn | Integration: bot silent while taken over; STOP opts out and blocks the agent; claimed silence handoff stays |
| T6 | Desk read API: list with tabs, counts, filters; detail with timeline and jobs; slots | Integration |
| T7 | Desk actions through the write path; retry (requeue, same key); rewrite after a 422; close | Integration: one job per key, "Booked ✔" to the customer, 409 after a landed outcome |
| T8 | Metrics (§8 + labelled estimate at 50/70/90% + safety + key health) | Unit maths; integration on known rows |
| T9 | Test NDR: TMS client + fake `POST /v1/sandbox/ndr`, endpoint | Integration; live once on a throwaway tenant |
| T10 | Customer page: WhatsApp-style header (typing…, agent joined), wallpaper, bubbles with tails, times and ticks, day labels, Yes/No chips, safe links, survives a refresh, mobile first | Manual on a phone and a laptop; `node --check` |
| T11 | Desk page: login; top row (6 numbers, "+ Test NDR"); tabs with counts, search, filter chips; conversation pane (header with countdown, transcript, Claim / Take over / Hand back, message box, actions drawer with slot picker); Timeline / NDR / "What the AI saw"; toast for a new desk item | Manual; smoke script |
| T12 | Firebase config (CSP, clean URLs), README (local run, Firebase deploy, desk guide), smoke script | `eval/run_console_smoke.py` on a throwaway tenant |
| T13 | Brands: table, cache, API, Brands tab, audit; threshold per brand in the pacer and the chat start; hand back sends the opener | Integration: threshold change routes the next NDR; eval unaffected |
| T14 | Prepaid off per brand: tools, prompt, cash-only templates, desk action hidden | Integration + extra agent cases; **model test** (defaults) |
| T15 | Spec changes, regression (pytest, model test, rehearsal), manual demo | Numbers recorded in this plan |

## 9. Error handling

- Socket drop: reconnect with backoff (1, 2, 4 … 30 s), then fetch everything after the last id; after 3 failures, fetch every 3 s.
- Expired token: back to login / start, keeping what was typed.
- Agent message without holding the conversation: 409. Desk action not allowed: 409 with the reason.
- TMS down during a desk action: the usual holding message and desk item.
- Sandbox NDR call fails: a clear error; nothing stored.
- A socket handler that fails never affects the turn: `on_change` only enqueues a notice.

## 10. Security considerations

- Desk on a public URL behind one shared password (pilot level; said in the README); login tries limited per client address.
- Tokens: HMAC-SHA256, compared in constant time, never in URLs or logs; `DESK_TOKEN_SECRET` from `.env.prod`.
- Only `CORS_ORIGINS` may call the API or open a socket.
- The customer API returns only that conversation's own messages; eval conversations and other keys are unreachable; a failed login logs no digits.
- XSS: `textContent` only; CSP on the pages; no secrets on Firebase; the TMS key stays on the server (test NDR goes through the backend).
- The internal API stays off on EC2.

## 10a. Testing strategy

- **Unit:** tokens, last-4 normalisation, slot list, metric maths, quick replies, brand-rule defaults.
- **Integration** (Postgres, fake TMS, FastAPI test client incl. WebSockets): every criterion in §11 that does not need a browser.
- **Scripted end to end:** `eval/run_console_smoke.py` against a local server on a throwaway tenant (login, test NDR, chat start, socket push, takeover, agent message, hand back, desk booking, metrics, brand change).
- **Manual:** both pages on a phone and a laptop, local and on Firebase. No browser automation (it would need new dependencies).
- **Regression:** all Phase 1–3 suites; the model test (the message path changes) and the rehearsal.

## 11. Acceptance criteria

1. The right AWB + last 4 opens or starts the chat; a wrong pair gets one generic error; 5 misses lock the AWB; eval conversations are unreachable.
2. Messages show on both pages within about 2 s, including a reminder sent by the timer; a reconnect loses nothing.
3. Takeover silences the bot and hand back resumes it; STOP during a takeover opts out and blocks the agent's next message.
4. A claim prevents double handling.
5. A desk booking writes once with the stored key and the customer gets the confirmation; a retry reuses the key; a shipment with a landed outcome can't be booked again.
6. The timeline shows every event of the shipment.
7. Metrics match §8 on known data; eval conversations excluded by default; the RTO estimate is labelled with its assumption and shown at 50/70/90%.
8. The test-NDR button creates the NDR, and its chat link works.
9. A brand threshold change routes that brand's next NDR to the desk; with prepaid off the bot never offers or writes a payment-mode change for that brand; eval conversations are unaffected; every change is in the audit.
10. Pages served from Firebase work against EC2 over HTTPS and WSS; other origins are refused.
11. Phase 1–3 suites, the model test and the rehearsal still pass.

## 12. Demonstration procedure

1. Log in to the desk; "+ Test NDR" (FUTURE_DELIVERY_REQUESTED, Hinglish, send the opener).
2. Open the chat link on a phone (AWB filled in), type the last 4 digits, chat; the console updates live.
3. Take over, type a message, hand back; the bot reads back and books; the timeline shows the TMS call; the numbers move.
4. Brands tab: set Wakefit's threshold to ₹300; a new Wakefit test NDR (₹399) lands in the desk queue with no bot message; hand back sends the opener.
5. Turn prepaid off for a brand; its COD-not-ready customer is only offered another day.
6. Tell the "wrong reschedule" story from the timeline.

## 13. Risks and unresolved decisions

- The takeover and brand rules change the message path: regression risk, so the model test runs again (defaults on).
- Firebase needs the user's Google project and `firebase login`; until then the pages run locally (`python -m http.server`).
- Every NDR made with `POST /v1/sandbox/ndr` shares one phone: one STOP silences all later test NDRs on that key. The console shows "this phone opted out on this tenant" on the test-NDR result.
- Two days of work. **Cut order if behind:** prepaid toggle (T14) → fetch fallback for sockets → "What the AI saw" tab → rewrite after a refusal (keep plain retry) → safety and health box → address and prepaid desk actions (keep re-attempt, return, retry, close).
- Rollback: every new API is behind a switch; migration `0006` has a downgrade; Firebase keeps earlier releases.
- **Open questions for Ritu:** "31% RTO" of what (it can't be of all COD orders when 18% fail)? Last month's re-attempt success by reason? The cost of one extra attempt? Does ₹150–200 include the forward trip? Karan's rule for a change after a booking.

## 14. Definition of done

Every criterion in §11 checked with evidence (automated or manual, said which); Phase 1–3 regression green; README (local run, Firebase deploy, desk guide), spec changes and this plan updated; the user has tried both pages by hand on a phone. The user commits and decides when to deploy.

## 15. Note: what "money saved" means (asked 24 Dec)

- It is computed live from the conversations in that server's database, polled new NDRs and backlog alike. No 2,000-NDR run is needed for it, and **simulated runs never go to the production database**: the dashboard would show simulated rescues as real. A flow-test report can be shown separately, labelled as simulated.
- `estimated RTO cost avoided = rescued × ₹150–200 × P(delivered)`. The brief gives ₹150–200 per RTO and **targets** "re-attempt success above 70%"; nobody has measured P (the sandbox doesn't report deliveries). So the console labels 70% as Ritu's target, shows 50/70/90%, and week 1 should measure the real P by reason. A failed re-attempt also costs an extra trip, so P matters for the net saving.
- Required by M5: contacted, resolved, rescued %, time to resolve. ₹ per rescue (G1) is already measured: about ₹0.0075 in the model test, against Ritu's ₹10 bar.

## 16. Results (24 Dec, night)

**Built:** T1–T14 as planned, with these changes:
- One socket module (`api/sockets.py`) used by `api/chat.py` and `api/desk.py` instead of `api/live.py`. The chat socket pushes one `{"type": "update"}` snapshot (messages after the last id, state, agent, quick replies) instead of separate `messages` / `status` frames. Metrics take `since` / `until` (not `from` / `to`). The test-NDR answer has no `chat_url`: the console builds the link.
- Test-mode conversations ignore brand rules, like eval ones (instead of the model test warning about them): the model test plays a judge.
- The test-NDR button stores the NDR from the sandbox's 201 answer (it is the full NDR, checked 24 Dec) instead of reading it back.

**Tests (automated):**
- `pytest tests`: **1140 passed** (Phase 3: 1023). New: `test_auth`, `test_identity_and_brands`, `test_phase4_rules` (unit), `test_desk_engine` (16), `test_web` (15, through the app with WebSockets), a pacer brand-threshold test. Migration 0006 up and down in `test_migrations`.
- `eval/run_console_smoke.py` on its own server (port 8020, database `ndr_web_test`, a throwaway sandbox tenant, real Sarvam): **25/25**. The real shipment shows one `REATTEMPT_SCHEDULED` (25 Dec, evening).
- Model test (300 samples, defaults): **193/193 passed** until Sarvam answered `402 insufficient_quota_error` ("No credits available") at 21:15 IST. The remaining 107 got the holding message (94 failed; 13 passed that need no model). Not a code fault, but the regression is not complete.
- Judge rehearsal and flow test: **not run** (both need Sarvam credits).

**Not verified:** the pages in a real browser (no browser here: the scripts, CSP and links were checked, `node --check` passes, every asset loads from a static server); Firebase deploy (needs the user's project and `firebase login`); EC2 with the Phase 4 lines.

