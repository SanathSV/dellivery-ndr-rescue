# Dellivery NDR rescue agent

An AI agent that reads failed cash-on-delivery attempts (NDRs) from the Dellivery TMS, chats with each customer in English, Hindi, Hinglish or Tamil, books a fix they confirm (a new slot first), and writes it back to the TMS idempotently under the 30 requests/min limit.

- Requirements: [`PRODUCT_FEATURES.md`](PRODUCT_FEATURES.md)
- Discovery note (M1): [`docs/discovery.md`](docs/discovery.md)
- Roadmap: [`docs/PHASES.md`](docs/PHASES.md) · current plan: [`docs/plans/PHASE_01.md`](docs/plans/PHASE_01.md)
- Status and handover: [`PROGRESS.md`](PROGRESS.md)

> **Status:** Phase 1: every task done, waiting for sign-off. Built and tested: database, slot rules, masking, STOP, language, templates, TMS client, fake TMS, the rate-limited TMS job queue, the Sarvam agent, the conversation engine (state in Postgres, confirmed bookings written through the queue) and the HTTP endpoints: eval hooks, internal turn endpoint, test mode. Also done: log masking (T12), the model test over HTTP (T13: 142/142 with real Sarvam, ₹0.0018 per conversation) and the judge rehearsal on the real sandbox (T14: 8/8, one booking each). Deployed at https://40-192-20-69.sslip.io. Next: Phase 2, all five NDR reasons (see `GAME_PLAN.md`).

## Layout

```
backend/
  app/            FastAPI app: config, clock, db, models, limiter, rules/, templates/, tms/,
                  agent/ (Sarvam client, prompt, tools, harness), engine/ (turn logic)
  alembic/        database migrations
  tests/unit/     no network, no database
  tests/integration/  need the Postgres container
  scripts/        tms_contract_check.py (live sandbox check), chat.py (talk to the agent),
                  agent_eval.py (sample conversations through the real agent)
eval/             our own harder agent cases (kept apart from the client's samples)
data/             pilot pack (read only)
docs/             discovery note, roadmap, phase plans, DEPLOY.md (EC2 runbook)
docker-compose.yml  local development: Postgres 16 on 127.0.0.1:5433
compose.ec2.yml   EC2: Caddy (HTTPS) + app (backend/Dockerfile) + Postgres; see docs/DEPLOY.md
deploy/           Caddyfile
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

**Live check against the real sandbox.** This confirms the fake TMS still matches reality. It writes to 2 NDRs, so use a spare test tenant:

```bash
TMS_API_KEY=<test-tenant-key> .venv/Scripts/python scripts/tms_contract_check.py --allow-writes
```

## Talk to the agent

Needs `SARVAM_API_KEY` in `.env`. The TMS write is simulated (always accepted). Don't type real phone numbers or addresses: the text goes to Sarvam (digits are masked first).

```bash
.venv/Scripts/python scripts/chat.py --lang hinglish --debug         # tool calls, guards, tokens, ₹
.venv/Scripts/python scripts/chat.py --today 2026-12-26T10:00        # pretend it's Saturday 10:00 IST
.venv/Scripts/python scripts/chat.py --reason ADDRESS_ISSUE --city Bengaluru --debug   # or COD_NOT_READY, CUSTOMER_REFUSED
.venv/Scripts/python scripts/agent_eval.py                           # 136 Phase 1 samples, scorecard, ₹
.venv/Scripts/python scripts/agent_eval.py --extra --show            # our 20 harder cases, with transcripts
```

## Model test and judge rehearsal

Both talk to a running server over HTTP, the way graders do. From the repo root:

```bash
# Model test (EVAL-02): 112 samples, real Sarvam, a fake TMS per conversation.
# Needs a LOCAL server with TEST_MODE_ENABLED=true (never on EC2).
backend/.venv/Scripts/python eval/run_model_test.py --base-url http://127.0.0.1:8000            # scorecard + ₹
backend/.venv/Scripts/python eval/run_model_test.py --extras --show                             # + redirect, abusive

# Judge rehearsal (EVAL-04): new sandbox NDRs, our eval hooks, then the real shipment timeline.
backend/.venv/Scripts/python eval/run_judge_rehearsal.py --base-url http://127.0.0.1:8000      # 2 reasons x 4 languages
backend/.venv/Scripts/python eval/run_judge_rehearsal.py --base-url https://40-192-20-69.sslip.io
backend/.venv/Scripts/python eval/run_judge_rehearsal.py --one --language hinglish             # 1 NDR to drive by hand
```

The rehearsal creates a new sandbox tenant each run (so the dev tenant is never written to) and only uses samples whose day is bookable at the moment you run it.

Run one Sarvam script at a time: they share the account's 60 requests/min.

## HTTP endpoints

Start the server (above). Responses are `{"conversation_id", "messages": [{"text"}]}` to start and `{"messages": [{"text"}]}` per message; errors are `{"error": "..."}`.

| Endpoint | When | Body |
|---|---|---|
| `POST /api/eval/conversations` | `EVAL_HOOKS_ENABLED=true` (else 404) | `{"awb", "tms_api_key"}`: reads the NDR with that key; every write of the conversation uses it |
| `POST /api/eval/conversations/{id}/messages` | same | `{"text"}`: answers after the turn is acted on, including the TMS write (holding message after `TURN_TIMEOUT_S`, default 60) |
| `POST /api/conversations` | always | `{"awb"}`: same, on our own key (`TMS_API_KEY`) |
| `POST /api/conversations/{id}/messages` | always | `{"text"}`, for internal and test-mode conversations |
| `POST /api/test/conversations` | `TEST_MODE_ENABLED=true` (else 404; never on EC2) | `{"case": {"reason_code", "language", "city", "brand", "today"}}`: a conversation on its own in-memory fake TMS, "today" pinned (default Tue 22 Dec 2026 10:00 IST) |
| `GET /api/test/conversations/{id}/tms-calls` | same | the TMS calls the bot made in that conversation |
| `GET /api/test/conversations/{id}` | same | state, outcome, desk reason, language, model turns, ₹ cost, and the messages with their template ids |

To try the whole loop by hand, see [Testing with Postman](#testing-with-postman).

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

### Other entry points

- **Our own key** (the `TMS_API_KEY` dev tenant in `.env`): `POST {{base}}/api/conversations` with `{"awb": "..."}`, then `POST {{base}}/api/conversations/{{cid}}/messages` with `{"text": "..."}`. Same responses. Writes go to the dev tenant, so use it sparingly.
- **Test mode, no real TMS** (`TEST_MODE_ENABLED=true`): `POST {{base}}/api/test/conversations` with `{"case": {"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "hinglish", "today": "2026-12-26"}}` gives a conversation on an in-memory fake TMS with "today" fixed (any weekday you want to test). Chat with `POST {{base}}/api/conversations/{{cid}}/messages`, then `GET {{base}}/api/test/conversations/{{cid}}/tms-calls` lists every TMS call the bot made (path, idempotency key, body, status). Any `reason_code` works, with `"city"` for the address read-back. Writes stay in the fake. Pincode checks are the one exception: they go to the real sandbox through our own key (`TMS_API_KEY`), read-only and cached, so "not serviceable" is the TMS's own answer.

### Good to know

- A turn can take a few seconds (model + TMS). If the TMS write takes longer than 60 s, you get the holding message ("Confirming with the courier…") and the result is recorded later.
- The sandbox allows 30 requests/min per key. The bot keeps itself to 26 (pincode checks included), so a burst of Postman calls on the same key can make it wait.
- Pincode answers are cached per TMS key for `PINCODE_CACHE_TTL_S` seconds (3600 by default, 600 in production, 0 = no cache). A cached "serviceable" can't make the bot promise anything: "Booked ✔" only follows the TMS accepting the address write, and a refusal there corrects the cache at once.
- **Every NDR made with `POST /v1/sandbox/ndr` has the same phone number.** A `STOP` blocks that phone on the TMS key it was said on, so after one `STOP`, every later sandbox NDR **on the same key** gets no messages at all. That is the opt-out rule working, not a bug. Other keys (another judge, a fresh tenant) are not affected.

## Environment variables

Two files, both git-ignored and never committed:

- `.env`: development, on your laptop. Template: [`.env.example`](.env.example).
- `.env.prod`: production, on the EC2 server (`~/ndr-rescue/.env.prod`), with a copy on the laptop of whoever set it up. Template: [`.env.prod.example`](.env.prod.example). Docker reads it when the containers start; it is never built into the image. See [docs/DEPLOY.md](docs/DEPLOY.md).
