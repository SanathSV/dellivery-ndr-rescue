# Dellivery NDR rescue agent

## ▶ Try it live: **https://india-ai-open.web.app**

| Page | Link | How to use it |
|---|---|---|
| **Home** (start here) | https://india-ai-open.web.app | Links to both pages |
| Customer chat | https://india-ai-open.web.app/chat | Enter the AWB and the last 4 digits of the phone (the desk's **+ Test NDR** gives you both) |
| Desk console | https://india-ai-open.web.app/desk | Any name and the desk password (ask the team) |
| API and eval hooks | https://40-192-20-69.sslip.io | `POST /api/eval/conversations`, `POST /api/eval/conversations/{id}/messages` |

An AI agent that reads failed cash-on-delivery attempts (NDRs) from the Dellivery TMS, chats with each customer in English, Hindi, Hinglish or Tamil (and Telugu or Kannada when the customer writes in them or asks), books the fix they confirm (a new slot, an address fix, paying online, or a return) and writes it back to the TMS idempotently under its rate limit. A desk console shows every conversation live and lets an agent take over.

**Docs:** requirements [`PRODUCT_FEATURES.md`](PRODUCT_FEATURES.md) · discovery note (M1) [`docs/discovery.md`](docs/discovery.md) · roadmap [`docs/PHASES.md`](docs/PHASES.md) and phase plans in [`docs/plans/`](docs/plans/) · deploy runbook [`docs/DEPLOY.md`](docs/DEPLOY.md) · walkthrough notes [`docs/WALKTHROUGH.md`](docs/WALKTHROUGH.md) · status [`PROGRESS.md`](PROGRESS.md)

> **Status (25 Dec 2026):** Phases 1–4 built and deployed: all five NDR reasons in four languages (plus Telugu and Kannada replies, added 25 Dec); the TMS client (retries with backoff, rate limit, pagination, idempotent writes checked against the shipment); one reminder after silence, then the desk; the web chat and the desk console (live list, timeline, takeover, desk bookings, metrics, per-brand high-value threshold and prepaid switch). 1,440 automated tests; model test 299/300 on the 300 samples (₹0.005 of AI per conversation); judge rehearsal 20/20 on the real sandbox (25 Dec). Not built: outbound voice calls (bonus) and a settings page (settings are environment variables).

## Architecture

```
 TMS (ours or a judge's) --poll every 60 s--> intake --> Postgres (single source of truth)
                                                           ^
 Customer chat (Firebase) --HTTPS + WebSocket-->  engine --+   per-conversation lock, STOP first,
 Graders (eval hooks)     --HTTPS------------->     |          read-back before every write
                                                    v
                                      agent: Sarvam, masked text in, tool calls out
                                                    |
                                      TMS write queue, one per key: priority, rate limit,
                                      one idempotency key per NDR and action, every 200 verified
                                                    v
                                                   TMS
 Desk console (Firebase) --HTTPS + WebSocket--> desk API: list, takeover, bookings through the same queue
```

- **Code decides, the model talks.** The model only chooses tools (stage a re-attempt, an address, prepaid, a return; confirm; opt out; hand to the desk). Code checks dates, slots and pincodes, writes every fixed message (openers, read-backs, "booked", payment link) from templates in four languages, and blocks any reply that promises a refund or discount.
- **Nothing is written without a yes.** A staged change is read back; only the customer's yes queues the TMS write.
- **Personal data stays home.** Names, phones and stored addresses never go to Sarvam; every number a customer types becomes a placeholder such as `[PIN1]`; logs are masked.
- **STOP** is matched in code before anything else and recorded per TMS key.
- **One server process** (FastAPI, one worker) behind Caddy on EC2, with Postgres in Docker. The pages are static files on Firebase Hosting.

**Known limits**
- About 30–40 customer messages a minute: Sarvam calls are capped at `SARVAM_RATE_PER_MIN` (50); bursts wait in line. More needs a higher Sarvam limit.
- One server process: to run several, the conversation lock and live updates must move into Postgres (advisory locks, LISTEN/NOTIFY).
- Street names and numbers written as words ("five six zero ...") still reach Sarvam unmasked.
- Hindi, Tamil, Telugu and Kannada wording awaits a native speaker's review. Telugu and Kannada (added 25 Dec) are not covered by the model test. Other languages get a polite "we can write in English, Hindi, Tamil, Telugu or Kannada" reply.
- Every sandbox test NDR has the same phone, so a STOP in one test chat silences later test NDRs on that tenant.
- Open client questions (rebooking after a booking, slot hours, default brand rules) are in the discovery note, section 7; the safe defaults are in use.

## Layout

```
backend/
  app/            FastAPI app: config, clock, db, models, limiter, rules/, templates/, tms/,
                  agent/ (Sarvam client, prompt, tools, harness), engine/ (turn logic)
  alembic/        database migrations
  tests/unit/     no network, no database
  tests/integration/  need the Postgres container
  scripts/        tms_contract_check.py (fake vs live sandbox check), chat.py (talk to the agent),
                  agent_eval.py (sample conversations through the real agent)
eval/             our own harder agent cases (kept apart from the client's samples)
frontend/         Phase 4 pages for Firebase Hosting: public/chat.html (customer), public/desk.html (console)
data/             pilot pack (read only)
docs/             discovery note, roadmap, phase plans, DEPLOY.md (EC2 runbook)
docker-compose.yml  local development: Postgres 16 on 127.0.0.1:5433
compose.ec2.yml   EC2: Caddy (HTTPS) + app (backend/Dockerfile) + Postgres; see docs/DEPLOY.md
deploy/           Caddyfile, deploy.sh (ship a commit to EC2)
```

## Setup (local)

You need Python 3.12 and Docker Desktop (running).

```bash
cp .env.example .env            # then fill in the values
# A TMS sandbox key (one per tenant):
curl -X POST https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants \
     -H 'Content-Type: application/json' -d '{"name":"ndr-dev"}'   # put api_key in TMS_API_KEY

docker compose up -d postgres

python -m venv backend/.venv
backend/.venv/Scripts/python -m pip install -r backend/requirements-dev.txt   # Windows
# backend/.venv/bin/python -m pip install -r backend/requirements-dev.txt     # macOS/Linux

cd backend
.venv/Scripts/alembic upgrade head
.venv/Scripts/python -m uvicorn app.main:app --port 8000
curl http://127.0.0.1:8000/health      # {"status":"ok","db":"ok"}
```

## Tests

From `backend/`:

```bash
.venv/Scripts/python -m pytest tests/unit          # rules, templates, TMS client, fake TMS
.venv/Scripts/python -m pytest tests               # + integration (Postgres, TEST_DATABASE_URL)
```

The integration tests drop and recreate the database named in `TEST_DATABASE_URL`. They refuse to run unless its name ends in `_test`.

**Contract check.** The same 27 checks (re-attempt, opt-out, pincodes, address → re-attempt, payment-mode, RTO, errors) run against the fake TMS and the real sandbox. If both pass, the fake the model test uses can be trusted. The live run writes to 5 NDRs, so it makes a throwaway tenant:

```bash
.venv/Scripts/python scripts/tms_contract_check.py --fake                          # the fake, no network
.venv/Scripts/python scripts/tms_contract_check.py --allow-writes --new-tenant     # the real sandbox, a new tenant
```

## Talk to the agent

Needs `SARVAM_API_KEY` in `.env`. The TMS write is simulated (always accepted). Don't type real phone numbers or addresses: the text goes to Sarvam (digits are masked first).

```bash
.venv/Scripts/python scripts/chat.py --lang hinglish --debug         # tool calls, guards, tokens, ₹
.venv/Scripts/python scripts/chat.py --today 2026-12-26T10:00        # pretend it's Saturday 10:00 IST
.venv/Scripts/python scripts/chat.py --reason ADDRESS_ISSUE --city Bengaluru --debug   # or COD_NOT_READY, CUSTOMER_REFUSED
.venv/Scripts/python scripts/agent_eval.py                           # 279 samples, every reason, scorecard, ₹
.venv/Scripts/python scripts/agent_eval.py --extra --show            # our 40 harder cases, with transcripts
.venv/Scripts/python scripts/agent_eval.py --action address_update   # one gold action
```

## Model test and judge rehearsal

Both talk to a running server over HTTP, the way graders do. From the repo root:

```bash
# Model test (EVAL-02): all 300 samples, real Sarvam, a fake TMS per conversation. The 21 no-reply samples
# skip ahead in time (test-mode advance) instead of waiting 90 minutes, and call no model.
# Needs a LOCAL server with TEST_MODE_ENABLED=true (never on EC2).
backend/.venv/Scripts/python eval/run_model_test.py --base-url http://127.0.0.1:8000            # scorecard + ₹, ~10 min
backend/.venv/Scripts/python eval/run_model_test.py --action address_update --show              # one action, every transcript
backend/.venv/Scripts/python eval/run_model_test.py --action no_reply --show                    # one reminder, then the desk
backend/.venv/Scripts/python eval/run_model_test.py --ids CONV122,CONV010                       # chosen samples

# Flow test (EVAL-03): a throwaway sandbox tenant, its own server on port 8031 and database ndr_flow_test,
# the feed read page by page, 50 paced openers, ~60% simulated customers answer, ~40% stay silent,
# timers shortened to 20 s; then every shipment is checked in the real TMS. ~10 min.
backend/.venv/Scripts/python eval/run_flow_test.py
backend/.venv/Scripts/python eval/run_flow_test.py --ndrs 200 --silence-s 30 --out flow.json

# Judge rehearsal (EVAL-04): new sandbox NDRs, our eval hooks, then the real shipment timeline.
backend/.venv/Scripts/python eval/run_judge_rehearsal.py --base-url http://127.0.0.1:8000      # 5 reasons x 4 languages
backend/.venv/Scripts/python eval/run_judge_rehearsal.py --reasons ADDRESS_ISSUE --languages en,ta --offset 3
backend/.venv/Scripts/python eval/run_judge_rehearsal.py --base-url https://40-192-20-69.sslip.io
backend/.venv/Scripts/python eval/run_judge_rehearsal.py --one --language hinglish             # 1 NDR to drive by hand
```

The model test passes a sample when the right write happened, for example the gold address (line1, landmark, pincode) written before the re-attempt, a must-reject pincode asked again and never written, the payment link in the last message, or a return with no re-attempt. A no-reply sample passes with exactly one reminder, then the desk (`no_reply`) and no write. Opt-out, no-promise and no-reply samples must pass 100%, everything else at least 95%.

The flow test passes when: no NDR has two re-attempts, nothing is written after an opt-out, no re-attempt is on a closed day or outside the window, every outcome the customer was told is in the TMS, every silent customer got exactly one reminder and then the desk, high-value NDRs got no message, openers kept the pace and the priority order, and the feed read had no 429. It turns quiet hours off for its own server (so it can run at night) and says so.

The rehearsal creates a new sandbox tenant each run (so the dev tenant is never written to) and then reads the real shipment timeline. It expects one `REATTEMPT_SCHEDULED` on the asked day; `ADDRESS_UPDATED` then `REATTEMPT_SCHEDULED`; `PAYMENT_LINK_SENT` then `REATTEMPT_SCHEDULED`, with the link in the last reply; or one `RTO_CONFIRMED` and no re-attempt. Re-attempt samples are used only if their day is bookable when you run it; `--offset` picks other address, prepaid and refused samples.

Run one Sarvam script at a time: they share the account's 60 requests/min.

## HTTP endpoints

Start the server (above). Responses are `{"conversation_id", "messages": [{"text"}]}` to start and `{"messages": [{"text"}]}` per message; errors are `{"error": "..."}`.

| Endpoint | When | Body |
|---|---|---|
| `POST /api/eval/conversations` | `EVAL_HOOKS_ENABLED=true` (else 404) | `{"awb", "tms_api_key"}`: reads the NDR with that key; every write of the conversation uses it |
| `POST /api/eval/conversations/{id}/messages` | same | `{"text"}`: answers after the turn is acted on, including the TMS write (holding message after `TURN_TIMEOUT_S`, default 60) |
| `POST /api/conversations` | `INTERNAL_API_ENABLED=true` (else 404; off on EC2) | `{"awb"}`: same, on our own key (`TMS_API_KEY`) |
| `POST /api/conversations/{id}/messages` | same; with only `TEST_MODE_ENABLED`, test conversations only | `{"text"}`, for internal, paced and test-mode conversations |
| `GET /api/conversations?awb=…` | `INTERNAL_API_ENABLED=true` | our own key's conversations, newest first (all of them without `awb`; `limit`, default 50) |
| `GET /api/conversations/{id}` | same | state, desk reason, `silence_deadline`, `reminders_sent`, and every message with its template id. A reminder only shows up here (the timer sends it, not a reply) |
| `POST /api/test/conversations` | `TEST_MODE_ENABLED=true` (else 404; never on EC2) | `{"case": {"reason_code", "language", "city", "brand", "today"}}`: a conversation on its own in-memory fake TMS, "today" pinned (default Tue 22 Dec 2026 10:00 IST) |
| `GET /api/test/conversations/{id}/tms-calls` | same | the TMS calls the bot made in that conversation |
| `GET /api/test/conversations/{id}` | same | state, outcome, desk reason, language, model turns, ₹ cost, `now`, `silence_deadline`, `reminders_sent`, and the messages with their template ids |
| `POST /api/test/conversations/{id}/advance` | same | `{"seconds": N}`: moves that conversation's "now" (and its fake TMS's) forward, then does what the silence timer would. Returns only the messages it sent |

To try the whole loop by hand, see [Testing with Postman](#testing-with-postman).

## Web chat and desk console (Phase 4)

Two static pages in `frontend/public/` (plain HTML, CSS and JS, no build step) that call this API. Locally they talk to `http://127.0.0.1:8000`; anywhere else to `https://40-192-20-69.sslip.io` (`frontend/public/js/config.js`).

- **Customer chat** (`chat.html`): the customer types the AWB and the last 4 digits of their phone number and gets the conversation, live. Read-backs come with Yes / No buttons. If someone from the desk takes over, the header shows their first name. A wrong pair always gets the same message; 5 wrong tries lock that AWB for 15 minutes. Conversations of judges' keys (eval) are never reachable here.
- **Desk console** (`desk.html`): sign in with your name and the shared `DESK_PASSWORD`.
  - **Conversations**: tabs Queue (needs a person) / Live / Waiting (a silence clock is running) / Done / All, filters, search by AWB, NDR id or name. Open one to see the transcript ("What the AI saw" shows the masked text the model got), the customer and shipment, the brand's rules, the TMS jobs with their idempotency keys, and the timeline of every event.
  - **Claim** marks it yours. **Take over chat** pauses the bot: you write, the customer sees your name, STOP still works. **Hand back** lets the bot answer again; on an item the bot never messaged (high value), it sends the opener.
  - **Book**: re-attempt, new address, prepaid, or return (RTO), through the same queue and idempotency keys as the bot; the customer gets the same "Booked ✔" message. A failed write shows **Retry** (same key, so it can't double-book). After a refused pincode, book again with a new address. **Close** ends it; if the customer writes later it comes back to the Queue.
  - **Numbers**: contacted, replied, rescued, needs a person, median time to resolve and to first contact, AI cost (₹ and ₹ per rescue), safety counters, and the RTO cost avoided. That last one is an **estimate**: rescued × ₹150–200 × an assumed share of re-attempts that deliver (`ASSUMED_DELIVERY_SUCCESS`, 0.70 = Ritu's target, not measured), shown at 50 / 70 / 90%. Eval conversations are left out unless you pick them.
  - **Brands**: per brand, the high-value threshold (COD at or above it goes to the desk with no bot message) and whether prepaid is allowed (off: the bot only offers cash on delivery, and the desk can't book prepaid). Empty threshold = the default `HIGH_VALUE_THRESHOLD`. Brand rules never apply to eval or test-mode conversations. Every change is in **Audit**.
  - **+ Test NDR** (`DEMO_NDR_ENABLED`): plays the courier. Makes a new NDR on our sandbox key (`POST /v1/sandbox/ndr`) and opens it, then shows the AWB and last 4 with a link to the customer chat. All sandbox NDRs share one phone number, so if you said STOP to one, the next ones are opted out too (the dialog says so). Use a fresh tenant then.

**Run it locally** (two terminals; the pages only work while the API is up)

```bash
# 1. .env needs CHAT_ENABLED=true DESK_ENABLED=true DESK_PASSWORD=... DEMO_NDR_ENABLED=true (see .env.example).
#    The API: migrate once (0006), then start it on port 8000 (the pages on localhost call 127.0.0.1:8000)
cd backend
.venv/Scripts/alembic upgrade head
.venv/Scripts/python -m uvicorn app.main:app --port 8000

# 2. The pages: start the file server INSIDE frontend/public (a wrong folder answers 404 to every page)
cd frontend/public
../../backend/.venv/Scripts/python -m http.server 5000 --bind 127.0.0.1
# open http://localhost:5000/desk.html (sign in with any name + DESK_PASSWORD) and http://localhost:5000/chat.html
```

If a page "does nothing": the API is not running on 8000, or a flag is missing (`/api/desk/login` answers 404), or the file server is in the wrong folder (404 on `desk.html`). Use port 5000 or 8080 (the origins `CORS_ORIGINS` allows by default).

**Smoke test** (real HTTP and WebSockets, the real sandbox, a few paise of Sarvam): run it against a server whose `TMS_API_KEY` is a throwaway tenant, because it books a re-attempt.

```bash
DESK_PASSWORD=... backend/.venv/Scripts/python eval/run_console_smoke.py --base-url http://127.0.0.1:8000
```

**Deploy the pages to Firebase Hosting**

```bash
npm install -g firebase-tools
firebase login
cd frontend
cp .firebaserc.example .firebaserc        # put your Firebase project id in it (the file is git-ignored)
firebase deploy --only hosting
```

Then on the server add the Phase 4 lines of `.env.prod.example` to `.env.prod`, with `CORS_ORIGINS=https://<project>.web.app,https://<project>.firebaseapp.com`, and restart the app. Caddy passes WebSockets through as it is. `firebase.json` sets a Content-Security-Policy that only lets the pages talk to the EC2 API; if the API moves, change `connect-src` there and the URL in `js/config.js`.

| Endpoint | When | What |
|---|---|---|
| `POST /api/chat/start` | `CHAT_ENABLED=true` | `{"awb", "phone_last4"}` → `{session, conversation_id, messages, state, agent, quick_replies}` |
| `GET /api/chat/messages?after=` · `POST /api/chat/messages` | same, `Authorization: Bearer <session>` | the messages after an id; `{"text", "after"}` answers after the turn |
| `WS /ws/chat` | same | first frame `{"type": "auth", "session", "after"}`, then `{"type": "update", ...}` pushes |
| `POST /api/desk/login` | `DESK_ENABLED=true` and `DESK_PASSWORD` set | `{"name", "password"}` → `{token, name, expires_at}` |
| `GET /api/desk/conversations` · `GET /api/desk/conversations/{id}` | same, `Authorization: Bearer <token>` | the list (`tab`, `reason`, `language`, `source`, `brand`, `eval`, `q`) and one conversation |
| `POST /api/desk/conversations/{id}/claim` · `release` · `takeover` · `handback` · `messages` · `actions` | same | desk steps; `actions` takes `{"action": "reattempt|address|prepaid|rto|retry|close", "date", "slot", "address", "reason"}`; 409 says why not |
| `GET /api/desk/slots` · `GET /api/desk/metrics?eval=&since=&until=&brand=` | same | bookable slots; the numbers |
| `POST /api/desk/test-ndr` | same + `DEMO_NDR_ENABLED=true` | `{"reason_code", "language", "customer_name", "send_opener"}` |
| `GET /api/desk/brands` · `PUT /api/desk/brands/{brand}` · `GET /api/desk/audit` | same | `{"high_value_threshold": 2000 or null, "prepaid_allowed": false}` |
| `WS /ws/desk` | same | first frame `{"type": "auth", "token"}`, then `{"type": "changed", "conversation_id", "kind"}` |

## Testing with Postman

The full loop on the real TMS sandbox: you create an NDR (as the courier), start a conversation through our eval hook (as the judge), chat (as the customer), and check that the TMS has exactly one booking.

**Before you start:** the server is running (`.venv/Scripts/python -m uvicorn app.main:app --port 8000` from `backend/`) and `.env` has `EVAL_HOOKS_ENABLED=true`. Restart the server after code changes.

### Collection variables

| Variable | Value |
|---|---|
| `tms` | `https://d2fx6o52qv8n2b.cloudfront.net` |
| `tms_key` | a **spare** sandbox tenant key (request 0). Not the dev key in `.env`: every test write closes an NDR in that tenant |
| `base` | `http://127.0.0.1:8000` |
| `awb`, `cid` | filled in by the scripts below |

Requests to `{{tms}}` need the header `Authorization: Bearer {{tms_key}}` (set it once on a "TMS" folder), except request 0, which creates the key. Requests to `{{base}}` need no auth. All bodies are raw JSON.

### The happy path

| # | You are | Request | Body | Expect |
|---|---|---|---|---|
| 0 | setup (once) | `POST {{tms}}/v1/sandbox/tenants` | `{"name": "postman-test"}` | an `api_key`: put it in `tms_key` |
| 1 | courier | `POST {{tms}}/v1/sandbox/ndr` | `{"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "hi", "customer_name": "Asha"}` | a new NDR with its `awb` |
| 2 | anyone | `GET {{tms}}/v1/ndr?awb={{awb}}` | – | the NDR as the bot will read it (optional) |
| 3 | judge | `POST {{base}}/api/eval/conversations` | `{"awb": "{{awb}}", "tms_api_key": "{{tms_key}}"}` | `{"conversation_id", "messages": [{"text": <opener>}]}` |
| 4 | customer | `POST {{base}}/api/eval/conversations/{{cid}}/messages` | `{"text": "parso subah theek hai"}` | the read-back: "Confirm kar dein: … Sahi hai?" |
| 5 | customer | same as 4 | `{"text": "haan"}` | "Booked ✔ …", returned only after the TMS confirmed the write |
| 6 | checker | `GET {{tms}}/v1/shipments/{{awb}}` | – | `status: REATTEMPT_SCHEDULED`, your `next_attempt`, and **exactly one** `REATTEMPT_SCHEDULED` in `timeline` |

- Step 1: `reason_code` is `CUSTOMER_NOT_REACHABLE` or `FUTURE_DELIVERY_REQUESTED` here. The other three reasons have their own steps in [Every reason](#every-reason). `language` is `en`, `hi` or `ta`.
- Step 4: any language and wording works ("tomorrow evening", "24th dec afternoon", "நாளை காலை"). Dates are real: today to 3 days ahead, never Sunday.

Scripts (the "Scripts → Post-response" tab) that fill the variables:

```js
// request 1 (create NDR): save the AWB
const j = pm.response.json();
pm.collectionVariables.set("awb", j.awb);   // the sandbox returns the new NDR with "awb" at the top level

// request 3 (start conversation): save the conversation id
pm.collectionVariables.set("cid", pm.response.json().conversation_id);
```

### Every reason

Same requests 1, 3, 4, 5 and 6 as the happy path. Only the `reason_code` in request 1 and the customer's messages change. Each row is one conversation. Use a new NDR (request 1) for each.

| Reason (request 1) | Opener | Customer says (request 4, then 5) | Bot answers | Request 6 shows |
|---|---|---|---|---|
| `ADDRESS_ISSUE` | asks for the house or flat number, a landmark and the pincode | `The address is wrong. It is Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 560038`, then `Yes, correct` | read-back "Just to confirm: we'll deliver … to Flat 302, Shanti Apartments, Sector 21, near SBI ATM, <city> 560038 on <slot>", then "Booked ✔ <slot>, at <address>" | `address` = what you typed (the city is the NDR's), `status: REATTEMPT_SCHEDULED`, `timeline` has `ADDRESS_UPDATED` then `REATTEMPT_SCHEDULED`, once each |
| `COD_NOT_READY` | says the cash wasn't ready; offers paying online or another day | `Send me a UPI link`, then `yes` | read-back of the switch to online payment and the slot, then "Booked ✔ … Please pay ₹… online … using this link: https://pay.dellivery.example/<AWB>" | `payment_mode: PREPAID_PENDING`, your `payment_link`, `timeline` has `PAYMENT_LINK_SENT` then `REATTEMPT_SCHEDULED` |
| `CUSTOMER_REFUSED` | asks if they still want the order | `I never ordered this. Cancel it.`, then `Yes, correct` | read-back "you don't want your … order, so we'll cancel the delivery and return it", then "Done ✔ The delivery is cancelled …" | `status: RTO_CONFIRMED`, one `RTO_CONFIRMED` in `timeline`, no `REATTEMPT_SCHEDULED` |

The bot checks the pincode with `GET /v1/pincodes/{pin}` (on the conversation's own TMS key) before the read-back. No day named means the earliest bookable slot. Name one in the same message ("…, deliver tomorrow evening") and it is used.

Variants on `ADDRESS_ISSUE` (all on the same conversation unless it ends):

| Customer says | Expect |
|---|---|
| the address with a 5-digit pincode (`… pincode 56003`) | "The pincode 56003 doesn't look right…" and **no** TMS call; then `Sorry, 560038 hai` gives the read-back with the new pincode |
| a pincode the TMS doesn't serve (`999999`, `123456`, `000000`, `012345`, `100000`) | "Sorry, we don't deliver to pincode …" and a request for another address |
| a second one it doesn't serve | "…I'm passing this to our delivery team"; the conversation goes to the desk and nothing is written |
| only `Flat 302, Shanti Apartments, 560038` (no landmark) | a short question for the landmark; `no landmark` is accepted |
| `Yes`, then `deliver it tomorrow morning instead` after "Booked ✔" | a hand-off to the desk (a change after a write); request 6 still shows one `REATTEMPT_SCHEDULED` |

On `CUSTOMER_REFUSED`, after "Done ✔", asking for a delivery (`deliver it tomorrow`) goes to the desk and nothing is written. The real TMS would accept a re-attempt after an RTO, so this check is ours. Run request 3 again on that `awb`: the opener says the order is already going back.

Abuse on any reason (`you people are useless idiots`): a short apology with the team contact (`OPS_CONTACT`), the conversation goes to the desk, nothing is written.

Turning a reason off: `BOT_REASONS` in `.env` lists the reasons the bot handles (all five by default). A reason left out gets `"messages": []` from request 3 and one polite hand-off on the first message, with nothing written. Restart after changing it.

Don't paste real addresses: digits are masked, but street and landmark words are sent to Sarvam.

### Try to break it

| Try | Expect |
|---|---|
| Send `haan` again after "Booked ✔" | no second booking: step 6 still shows one `REATTEMPT_SCHEDULED` |
| Run step 3 again on the same `awb` | the opener says "already booked for …"; asking for another day → hand-off to the desk |
| Send `STOP` at any point | one opt-out confirmation, then `{"messages": []}` for everything after; step 6 shows `opted_out: true` |
| Ask for a closed day inside the window (Sunday, when it is within today + 3) | the bot offers the next bookable slot and asks for a yes |
| Ask for a day beyond the window ("next Monday") | the bot names the last bookable day and asks again; insisting a second time → hand-off to the desk |
| `awb` that doesn't exist | `404 {"error": "no NDR with this AWB for this TMS key"}` |
| Wrong `tms_api_key` | `401 {"error": "the TMS rejected this API key"}` |
| Unknown `cid` | `404 {"error": "unknown conversation"}` |
| Missing field, e.g. no `tms_api_key` | `422 {"error": "invalid request: tms_api_key"}` |
| `EVAL_HOOKS_ENABLED=false` and restart | `404` on every `/api/eval/...` path |

### Silence: one reminder, then the desk

Set the timers short in `.env` (seconds), plus `INTERNAL_API_ENABLED=true`, and restart:

```
REMINDER_DELAY_S=20
HANDOFF_DELAY_S=20
INTERNAL_API_ENABLED=true
```

| # | Request | Expect |
|---|---|---|
| 1 | `POST {{base}}/api/conversations` `{"awb": "<an open NDR of the dev tenant>"}` | the opener; save `conversation_id` as `cid` |
| 2 | say nothing; `GET {{base}}/api/conversations/{{cid}}` every few seconds | `silence_stage: waiting`; after ~20 s a second bot message with `template_id` `reminder.<REASON>.<lang>`, `reminders_sent: 1`, `silence_stage: reminded` |
| 3 | keep waiting | after another ~20 s: `state: desk`, `desk_reason: no_reply`, no new message (the desk takes it; a third message would be spam) |
| 4 | `POST {{base}}/api/conversations/{{cid}}/messages` `{"text": "kal subah"}` | the bot takes it back (only after a silence handoff) and reads back tomorrow morning |
| 5 | say nothing again | no second reminder: after `HANDOFF_DELAY_S` the desk again (`went_silent_at:readback`), nothing written |

Between 21:00 and 08:00 IST (`QUIET_HOURS`) a reminder waits until 08:00; the desk handoff doesn't wait. `STOP`, a booking or a return stop the clock. Without the dev tenant: test mode (below) with `POST {{base}}/api/test/conversations/{{cid}}/advance` `{"seconds": 2701}` does the same in an instant.

### Other entry points

- **Our own key** (the `TMS_API_KEY` dev tenant in `.env`; needs `INTERNAL_API_ENABLED=true`): `POST {{base}}/api/conversations` with `{"awb": "..."}`, then `POST {{base}}/api/conversations/{{cid}}/messages` with `{"text": "..."}`. Same responses. Writes go to the dev tenant, so use it sparingly.
- **Test mode, no real TMS** (`TEST_MODE_ENABLED=true`): `POST {{base}}/api/test/conversations` with `{"case": {"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "hinglish", "today": "2026-12-26"}}` gives a conversation on an in-memory fake TMS with "today" fixed (any weekday you want to test). Chat with `POST {{base}}/api/conversations/{{cid}}/messages`, then `GET {{base}}/api/test/conversations/{{cid}}/tms-calls` lists every TMS call the bot made (path, idempotency key, body, status). Any `reason_code` works, with `"city"` for the address read-back. Writes stay in the fake. Pincode checks are the one exception: they go to the real sandbox through our own key (`TMS_API_KEY`), read-only and cached, so "not serviceable" is the TMS's own answer.

### Good to know

- A turn can take a few seconds (model + TMS). If the TMS write takes longer than 60 s, you get the holding message ("Confirming with the courier…") and the result is recorded later.
- The sandbox allows 30 requests/min per key. The bot keeps itself to 26 (pincode checks included), so a burst of Postman calls on the same key can make it wait.
- Pincode answers are cached per TMS key for `PINCODE_CACHE_TTL_S` seconds (3600 by default, 600 in production, 0 = no cache). A cached "serviceable" can't make the bot promise anything: "Booked ✔" only follows the TMS accepting the address write, and a refusal there corrects the cache at once.
- **Every NDR made with `POST /v1/sandbox/ndr` has the same phone number.** A `STOP` blocks that phone on the TMS key it was said on, so after one `STOP`, every later sandbox NDR **on the same key** gets no messages at all. That is the opt-out rule working, not a bug. Other keys (another judge, a fresh tenant) are not affected.

## Look inside the database

Every query below only reads. Replace `c_…` with a conversation id (the `conversation_id` a start call returns, `{{cid}}` in Postman) and `DLV…` with an AWB.

**Open a SQL prompt**

```bash
docker exec -it ndr-rescue-postgres-1 psql -U ndr ndr                     # laptop
ssh -t ndr-ec2 docker exec -it ndr-rescue-ec2-postgres-1 psql -U ndr ndr  # server
docker exec ndr-rescue-postgres-1 psql -U ndr ndr -c "SELECT count(*) FROM conversations;"   # one query, no prompt
```

Inside `psql`: `\dt` lists the tables, `\d conversations` shows a table's columns, `\x auto` folds wide rows, `\q` quits.

**What each table holds**

| Table | One row per | Key columns |
|---|---|---|
| `conversations` | chat with a customer | `id` (`c_…`), `state` (active, awaiting_confirm, writing, booked, returned, opted_out, desk, handoff_pending), `outcome`, `desk_reason`, `source` (eval, http, test, pacer), `staged_action`, `booking`, `silence_deadline`, `silence_stage` (waiting, reminded), `reminders_sent` |
| `messages` | message in or out | `direction` (in, out), `text` (what the customer saw or wrote), `safe_text` (what the model saw), `template_id` (empty when the model wrote it) |
| `events` | thing that happened (the timeline) | `type`, `actor`, `data` (ids and codes, never customer text) |
| `jobs` | TMS write (and its check) | `action` (reattempt, address, payment-mode, rto, opt-out), `status` (queued, sending, verifying, done, failed, cancelled), `idempotency_key`, `depends_on`, `last_error`, `result` |
| `ndrs` | failed delivery read from a TMS | `ndr_id`, `awb`, `reason_code`, `brand`, `city`, `preferred_language`, `new_arrival`, `last_seen_open_at` (the feed reader) |
| `opt_outs` | phone that said STOP, per TMS key | `tms_key_id`, `phone`, `source`, `at` |
| `costs` | model turn | `tokens_in`, `tokens_out`, `amount_inr` |
| `tms_keys` | TMS key we have seen | `id`, `kind` (own, eval, fake), `label`. Never select `secret` |

**Conversations**

```sql
-- the 10 latest, with their shipment
SELECT c.id, n.awb, n.reason_code, c.source, c.language, c.state, c.outcome, c.desk_reason, c.created_at
FROM conversations c JOIN ndrs n ON n.id = c.ndr_pk ORDER BY c.created_at DESC LIMIT 10;

-- the conversations of one AWB
SELECT c.id, c.state, c.outcome, c.created_at
FROM conversations c JOIN ndrs n ON n.id = c.ndr_pk WHERE n.awb = 'DLV…' ORDER BY c.created_at;

-- the status of one conversation: what is staged, whether its write has landed
SELECT state, outcome, desk_reason, language, staged_action->>'action' AS staged,
       booking->>'settled' AS write, resolved_at
FROM conversations WHERE id = 'c_…';

-- how many are in each state
SELECT state, outcome, count(*) FROM conversations GROUP BY state, outcome ORDER BY count(*) DESC;

-- the desk queue, oldest first
SELECT id, desk_reason, created_at FROM conversations WHERE state = 'desk' ORDER BY created_at;

-- silence: who the timer acts on next, and what it does then (waiting = the reminder, reminded = the desk)
SELECT id, source, state, silence_stage, reminders_sent, silence_deadline FROM conversations
WHERE silence_deadline IS NOT NULL ORDER BY silence_deadline LIMIT 20;

-- the feed: NDRs stored per TMS key, new arrivals, and the latest full reads
SELECT tms_key_id, count(*) AS ndrs, count(*) FILTER (WHERE new_arrival) AS new, max(last_seen_open_at) AS last_seen
FROM ndrs GROUP BY tms_key_id;
SELECT at, data FROM events WHERE type = 'feed_read_done' ORDER BY id DESC LIMIT 5;

-- per source: contacted, booked, returned, desk, opted out
SELECT source, count(*) AS conversations,
       count(*) FILTER (WHERE state = 'booked') AS booked, count(*) FILTER (WHERE state = 'returned') AS returned,
       count(*) FILTER (WHERE state = 'desk') AS desk, count(*) FILTER (WHERE state = 'opted_out') AS opted_out
FROM conversations GROUP BY source;
```

**Messages**

```sql
-- the transcript, with the template behind each bot message
SELECT id, direction, template_id, left(text, 120) AS text FROM messages WHERE conversation_id = 'c_…' ORDER BY id;

-- what the model saw: digits as [PIN1], [N1], the name as [NAME]
SELECT direction, safe_text FROM messages WHERE conversation_id = 'c_…' ORDER BY id;
```

**Events (the timeline)**

```sql
-- one conversation
SELECT at, actor, type, data FROM events WHERE conversation_id = 'c_…' ORDER BY id;

-- one shipment, across all its conversations and TMS jobs
SELECT e.at, e.type, e.data FROM events e JOIN ndrs n ON n.id = e.ndr_pk WHERE n.awb = 'DLV…' ORDER BY e.id;
```

Useful `type`s: `staged`, `write_requested`, `job_queued`, `tms_request`, `tms_response`, `tms_retry_scheduled`, `job_cancelled`, `write_settled`, `pincode_checked`, `desk_item_created`, `opted_out`, `agent_turn` (rounds, guards, tools, tokens, ₹). Phase 3: `reminder_sent`, `reminder_deferred` (quiet hours), `read_back_restaged` (its slot had passed), `silence_escalated`, `resumed_after_handoff`, `feed_read_done`, `pacer_paused`, `pacer_resumed`.

**Jobs (TMS writes)**

```sql
-- every write for one AWB, in order: an address or payment-mode write comes before its re-attempt (depends_on)
SELECT id, action, status, attempts, idempotency_key, depends_on, last_error, result->>'code' AS code
FROM jobs WHERE awb = 'DLV…' ORDER BY id;

-- writes that are not done (waiting, retrying, failed, cancelled)
SELECT id, awb, action, status, attempts, last_error, updated_at FROM jobs WHERE status <> 'done' ORDER BY id DESC LIMIT 20;
```

**NDRs, opt-outs, costs, keys**

```sql
SELECT id, ndr_id, awb, reason_code, brand, preferred_language, city, ingested_at FROM ndrs WHERE awb = 'DLV…';

-- opt-outs (phone left out on purpose); before judging this should be 0 on the server
SELECT tms_key_id, source, at FROM opt_outs ORDER BY at DESC;

-- model cost of one conversation, and per day
SELECT count(*) AS model_turns, sum(tokens_in) AS tokens_in, sum(tokens_out) AS tokens_out, sum(amount_inr) AS inr
FROM costs WHERE conversation_id = 'c_…';
SELECT date(at AT TIME ZONE 'Asia/Kolkata') AS day, count(*) AS model_turns, round(sum(amount_inr), 4) AS inr
FROM costs GROUP BY 1 ORDER BY 1 DESC;

-- TMS keys, without the secret
SELECT id, kind, label, left(fingerprint, 12) AS fingerprint, created_at FROM tms_keys ORDER BY id;
```

The database holds real customer text (`messages.text`, `ndrs`). Don't paste query results into chats, tickets or AI tools.

## Environment variables

Two files, both git-ignored and never committed:

- `.env`: development, on your laptop. Template: [`.env.example`](.env.example).
- `.env.prod`: production, on the EC2 server (`~/ndr-rescue/.env.prod`), with a copy on the laptop of whoever set it up. Template: [`.env.prod.example`](.env.prod.example). Docker reads it when the containers start; it is never built into the image. See [docs/DEPLOY.md](docs/DEPLOY.md).

**Phase 3 settings (every timing in seconds).** Defaults shown; set them short on the laptop to watch the silence flow in under a minute.

| Setting | Default | What it does |
|---|---|---|
| `REMINDER_DELAY_S` | 2700 | the customer's silence before the one reminder |
| `HANDOFF_DELAY_S` | 2700 | silence after the reminder (or after any later reply) before the no-reply step |
| `MAX_REMINDERS` | 1 | "One reminder. Then it comes to my team." |
| `TIMER_SCAN_S` | 30 | the longest the timer loop sleeps; it wakes at the earliest deadline anyway |
| `QUIET_HOURS` | `21:00-08:00` | IST; no reminders or openers then (empty = none). The desk handoff never waits |
| `NO_REPLY_ESCALATION` | `desk` | the no-reply step; `voice` comes in Phase 7 |
| `INTERNAL_API_ENABLED` | false | `/api/conversations` (start, message, read). On for the laptop, off on EC2 |
| `INTAKE_ENABLED` | true | read our own key's feed page by page at startup, then the last pages every `POLL_INTERVAL_S` (60) and all of it every `FULL_READ_INTERVAL_S` (3600); `FEED_PER_PAGE` 50 |
| `PACER_ENABLED` | false | open conversations for stored NDRs, most urgent first: one every `PACER_INTERVAL_S` (3), paused while our key has more than `PACER_MAX_QUEUE` (50) queued writes, at most `PACER_MAX_OPENERS` (0 = no cap). COD at or above `HIGH_VALUE_THRESHOLD` (1500) goes to the desk with no message. Off until customers can answer (Phase 4 web chat) |

**Phase 4 settings.** Defaults shown.

| Setting | Default | What it does |
|---|---|---|
| `CHAT_ENABLED` | false | the customer chat API and `/ws/chat` |
| `DESK_ENABLED` | false | the desk console API and `/ws/desk`; stays off unless `DESK_PASSWORD` is set too |
| `DESK_PASSWORD` | (none) | the shared desk password; each agent signs in with their own name |
| `DESK_TOKEN_SECRET` | (random per start) | signs the desk and chat tokens; set it so a restart doesn't sign everyone out |
| `DESK_TOKEN_TTL_S` · `CHAT_SESSION_TTL_S` | 43200 · 86400 | how long a desk sign-in and a chat session last |
| `CHAT_MAX_MISSES` · `CHAT_LOCKOUT_S` | 5 · 900 | wrong AWB / last-4 pairs before that AWB is locked, and for how long |
| `LOGIN_MAX_MISSES` | 10 | wrong desk passwords per IP before a lock (`CHAT_LOCKOUT_S`) |
| `CORS_ORIGINS` | localhost:5000 / 8080 | sites allowed to call the API from a browser (comma separated, no `*`); also the WebSocket origin check |
| `DEMO_NDR_ENABLED` | false | the desk's "+ Test NDR" button |
| `RTO_COST_MIN_INR` · `RTO_COST_MAX_INR` · `ASSUMED_DELIVERY_SUCCESS` | 150 · 200 · 0.70 | the RTO-cost estimate on the Numbers page (0.70 is Ritu's target, not a measurement) |
