# Dellivery NDR rescue agent

An AI agent that reads failed cash-on-delivery attempts (NDRs) from the Dellivery TMS, chats with each customer in English, Hindi, Hinglish or Tamil, books a fix they confirm (a new slot first), and writes it back to the TMS idempotently under the 30 requests/min limit.

- Requirements: [`PRODUCT_FEATURES.md`](PRODUCT_FEATURES.md)
- Discovery note (M1): [`docs/discovery.md`](docs/discovery.md)
- Roadmap: [`docs/PHASES.md`](docs/PHASES.md) · current plan: [`docs/plans/PHASE_01.md`](docs/plans/PHASE_01.md)
- Status and handover: [`PROGRESS.md`](PROGRESS.md)

> **Status:** Phase 1 in progress. Built and tested: database, slot rules, masking, STOP, language, templates, TMS client, fake TMS, the rate-limited TMS job queue, the Sarvam agent, the conversation engine (state in Postgres, confirmed bookings written through the queue) and the HTTP endpoints: eval hooks, internal turn endpoint, test mode. Next: log masking (T12), the model test over HTTP (T13), the judge rehearsal on the real sandbox (T14).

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
docs/             discovery note, roadmap, phase plans
docker-compose.yml  Postgres 16 on 127.0.0.1:5433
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
.venv/Scripts/python scripts/agent_eval.py                           # 136 Phase 1 samples, scorecard, ₹
.venv/Scripts/python scripts/agent_eval.py --extra --show            # our 20 harder cases, with transcripts
```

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

Closed loop on the real sandbox: `POST {TMS}/v1/sandbox/ndr {"reason_code","language","customer_name"}` (courier) → `POST /api/eval/conversations` with the AWB and the tenant key (judge) → messages (customer) → `GET {TMS}/v1/shipments/{awb}` shows one `REATTEMPT_SCHEDULED`. Use a spare sandbox tenant, not the dev one.

## Environment variables

See [`.env.example`](.env.example). `.env` is git-ignored and must never be committed.
