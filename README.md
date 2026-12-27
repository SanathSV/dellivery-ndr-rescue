# Dellivery NDR rescue agent

An AI agent that reads failed cash-on-delivery attempts (NDRs) from the Dellivery TMS, chats with each customer in their language, books the fix they confirm (a new slot, an address fix, paying online, or a return) and writes it back to the TMS idempotently under its rate limit. Ops see every conversation live on a desk console and can take over.

## ▶ Live: **https://40-192-20-69.sslip.io**

| Page | Link | How to use it |
|---|---|---|
| **Home** (start here) | https://40-192-20-69.sslip.io | Links to both pages |
| Desk console | https://40-192-20-69.sslip.io/desk | Any name and the desk password **"India26"** |
| Customer chat | https://40-192-20-69.sslip.io/chat | Enter the AWB and the last 4 digits of the phone (the desk's **+ Test NDR** gives you both) |
| API and eval hooks | https://40-192-20-69.sslip.io | `POST /api/eval/conversations`, `POST /api/eval/conversations/{id}/messages` |

The same pages are mirrored at https://india-ai-open.web.app and call the same server.

**Openers go out on their own** (since 26 Dec): the server reads the TMS feed every minute, and each new NDR gets its opener about a minute after the TMS lists it (measured: 51 s), most urgent first, at most 20 a minute. The sandbox's 2,000 sample NDRs are read but left alone (`PACER_NEW_ONLY`), since no one can answer them. No openers or reminders between 21:00 and 08:00 IST; ops can switch this night pause off or move it from the desk's top bar (saved and audited). High-value COD goes to the desk without a bot message.

**Eval hooks** (base URL `https://40-192-20-69.sslip.io`, enabled with `EVAL_HOOKS_ENABLED=true`):

```bash
curl -X POST https://40-192-20-69.sslip.io/api/eval/conversations \
     -H 'Content-Type: application/json' -d '{"awb": "<AWB>", "tms_api_key": "<your sandbox key>"}'
curl -X POST https://40-192-20-69.sslip.io/api/eval/conversations/<conversation_id>/messages \
     -H 'Content-Type: application/json' -d '{"text": "kal shaam ko bhej do"}'
```

**Docs:** [`ARCHITECTURE.md`](ARCHITECTURE.md) (diagram, data model, trade-offs) · discovery note [`docs/discovery.md`](docs/discovery.md) · requirements [`PRODUCT_FEATURES.md`](PRODUCT_FEATURES.md) · testing by hand and with scripts [`docs/TESTING.md`](docs/TESTING.md) · endpoints [`docs/API.md`](docs/API.md) · database queries [`docs/DATABASE.md`](docs/DATABASE.md) · environment variables [`docs/CONFIG.md`](docs/CONFIG.md) · deploy runbook [`docs/DEPLOY.md`](docs/DEPLOY.md) · roadmap [`docs/PHASES.md`](docs/PHASES.md) and plans [`docs/plans/`](docs/plans/) · status [`PROGRESS.md`](PROGRESS.md)

> **Status (25 Dec 2026):** Phases 1–4 built and deployed: all five NDR reasons in four languages (plus Telugu and Kannada replies, added 25 Dec); the TMS client (retries with backoff, rate limit, pagination, idempotent writes checked against the shipment); one reminder after silence, then the desk; the web chat and the desk console (live list, timeline, takeover, desk bookings, metrics, per-brand high-value threshold and prepaid switch). 1,443 automated tests; model test 299/300 on the 300 samples (₹0.005 of AI per conversation); judge rehearsal 20/20 on the real sandbox (25 Dec). Not built: outbound voice calls (bonus) and a settings page (settings are environment variables).

## Feature status

Against the problem statement (M = mandatory, G = good to have). "Done" means it works on the live link.

| Item | Status | Where to see it |
|---|---|---|
| M1 Discovery note | Done | [`docs/discovery.md`](docs/discovery.md) |
| M2 TMS client: retries with backoff, rate limit, pagination, idempotent write-backs | Done | `backend/app/tms/`, `backend/app/limiter.py`; judge rehearsal 20/20 on the real sandbox, one booking each |
| M3 Conversation agent: opener per reason, the customer's language, structured outcome (new slot, address with pincode check and landmark, prepaid), read-back, one reminder, polite close on refusal or abuse | Done | Customer chat; model test 299/300 on the 300 samples |
| M4 Write-back and a per-shipment timeline of every event | Done | Desk → open a conversation → timeline (every TMS request and response, with its idempotency key) |
| M5 Ops console: live list with filters, conversation view, human takeover, metrics (contacted, resolved, rescued %, time to resolve) | Done | Desk console |
| M6 Safety: PII masked in prompts and logs, no refund or discount promises, STOP opts out | Done | `backend/app/rules/` (masking, promises, stop); STOP is matched in code before the model |
| G1 Eval harness on the 300 samples, ₹ cost per rescued shipment | Done | `eval/run_model_test.py`: 299/300, ₹0.0077 of AI per rescued shipment |
| G2 Config per brand: tone, allowed actions, languages | Partial | Desk → Brands, per brand and audited: paying online on/off, the high-value check on/off, and its threshold. Tone and languages per brand are not built |
| Bonus: pincode serviceability check | Done | Asked of the TMS before any address read-back |
| Bonus: replies in Tamil and Hindi script | Done | Also Telugu and Kannada (25 Dec), not covered by the model test |
| Extra: opt-out from the desk (27 Dec) | Done | A conversation's details show an **Opt-out** switch: on when the customer opted out (STOP, the bot's opt-out tool, or the TMS said so), with who and when. Any agent can switch it on when a customer asks in other words or on a call: no message goes out, the phone is blocked on that TMS key and the TMS is told (the same P0 write as STOP). One way only. **Audit → Opt-outs only** lists every opt-out |
| Extra: voice notes in the customer chat (27 Dec) | Done, switched on or off from the desk (off to start, `VOICE_NOTES_ENABLED`) | Mic in the chat → Sarvam speech-to-text (`saaras:v4`) → the text goes to the bot as the customer's message, the same path as typed text, so STOP and masking apply and a mis-heard day is caught by the read-back and yes before any TMS write. A warning before every recording: nothing private, type the address. Speech-to-text runs at Sarvam, not in-house (a speech model of our own would need GPU compute); the next step is an in-house speech model on our own servers, so the audio never leaves us. The recording popup says so in a note for judges. The audio is never stored. The desk can switch voice notes off (and on) from its top bar, with no restart |
| Bonus: outbound voice call | Not built | The no-reply step is one swappable class (`backend/app/engine/escalation.py`); today it hands to the desk |

## How this was built (AI usage)

- **Code:** written with Claude Code (Anthropic's coding agent), phase by phase: about 10,000 lines of application code, 6,500 lines of tests and 2,000 lines of web pages in five days. A project of this scale in that time was possible because of Claude Code.
- **Design:** the architecture follows what I thought through before any code: polling the feed into a prioritised backlog, code decides and the model only talks (tools plus checks), a read-back before every write, one idempotency key per NDR and action, numbers masked before the model, STOP handled in code, one rate-limited write queue per TMS key. Each phase was planned with me first ([`docs/plans/`](docs/plans/)), and the decisions are recorded in [`PRODUCT_FEATURES.md`](PRODUCT_FEATURES.md).
- **Testing:** after each phase I tested it myself, end to end and endpoint by endpoint (Postman against the eval hooks and the TMS sandbox, then the web chat and the desk), on top of the automated tests.
- **In the product:** the customer conversations run on Sarvam (`sarvam-105b`), not on Claude.

## Architecture

See [`ARCHITECTURE.md`](ARCHITECTURE.md) for the diagram, one NDR end to end, the data model and the trade-offs.

[![Hand-drawn system diagram](docs/design-diagram.png)](docs/design-diagram.png)

In short:

- **Code decides, the model talks.** The model only chooses tools (stage a re-attempt, an address, prepaid, a return; confirm; opt out; hand to the desk). Code checks dates, slots and pincodes, writes every fixed message (openers, read-backs, "booked", payment link) from templates in four languages, and blocks any reply that promises a refund or discount.
- **Nothing is written without a yes.** A staged change is read back; only the customer's yes queues the TMS write.
- **Personal data stays home.** Names, phones and stored addresses never go to Sarvam; every number a customer types becomes a placeholder such as `[PIN1]`; logs are masked. When a customer asks "which address do you have?", code answers from the NDR with a template and the model is not called (`backend/app/rules/address_ask.py`); the model's copy of that reply says `[ADDRESS]`, and a model reply containing such a placeholder is rewritten, never sent.
- **STOP** is matched in code before anything else and recorded per TMS key. An agent can also opt a customer out from the desk, but never back in.
- **One server process** (FastAPI, one worker) behind Caddy on EC2, with Postgres in Docker. Caddy also serves the pages, so one link does everything.

**Known limits**
- About 30–40 customer messages a minute: Sarvam calls are capped at `SARVAM_RATE_PER_MIN` (50); bursts wait in line. More needs a higher Sarvam limit.
- One server process: to run several, the conversation lock and live updates must move into Postgres (advisory locks, LISTEN/NOTIFY).
- Street names and numbers written as words ("five six zero ...") still reach Sarvam unmasked.
- Hindi, Tamil, Telugu and Kannada wording awaits a native speaker's review. Telugu and Kannada (added 25 Dec) are not covered by the model test. Other languages get a polite "we can write in English, Hindi, Tamil, Telugu or Kannada" reply.
- Every sandbox test NDR has the same phone, so a STOP in one test chat silences later test NDRs on that tenant. And because a phone has one open conversation at a time, a new test NDR made in Postman gets its opener only once the previous test conversation is booked or closed (the desk's **+ Test NDR** opens its own at once). Meanwhile it shows on the desk under **Live → Not contacted yet**, on hold, with the AWB of the conversation it waits for; NDRs waiting for the night pause show there too.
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
frontend/         the pages: public/index.html (home), chat.html (customer), desk.html (console); served by
                  Caddy on EC2 and mirrored on Firebase Hosting
data/             pilot pack (read only)
docs/             discovery note, TESTING, API, DATABASE, CONFIG, DEPLOY (EC2 runbook), roadmap, phase plans
ARCHITECTURE.md   diagram, one NDR end to end, data model, trade-offs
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
