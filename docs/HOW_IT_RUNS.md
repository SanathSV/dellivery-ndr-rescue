# How it runs: one NDR, file by file, and the database

For the walkthrough: what starts when the server starts, which file runs at each step of one
conversation, when the WebSocket is used, and what the database looks like and why. All paths are
under `backend/app/` unless they say otherwise.

## 1. When the server starts

```
Dockerfile CMD: alembic upgrade head        ← brings the database schema up to date (migrations 0001–0008)
             → uvicorn app.main:app          ← one process, one worker
             → main.py create_app() → lifespan()
```

`main.py` `lifespan()` builds one of each, then starts the background loops:

| Built | File | Why it exists |
|---|---|---|
| Database pool | `db.py` | SQLAlchemy async + asyncpg |
| TMS key registry | `tms/registry.py` | One HTTP client per TMS key (ours and each judge's) |
| Write queue | `tms/queue.py` `JobQueue` | One worker per TMS key; `recover()` picks up jobs left from before a restart |
| Pincode checks | `tms/pincodes.py` | Cached `GET /v1/pincodes/{pin}` |
| The model | `agent/factory.py` → `agent/sarvam.py` + `agent/harness.py` | Sarvam `sarvam-105b` with tools |
| Engine | `engine/engine.py` | Runs every conversation |
| Desk switches | `desk/brands.py`, `desk/quiet_hours.py`, `desk/voice_notes.py` | Read from the `brands` and `settings` tables |
| Live hub | `live/hub.py` | In-memory publish/subscribe for the WebSockets |
| **Loop: silence timer** | `engine/timers.py` `SilenceTimers` | Wakes at the earliest `silence_deadline` (reminder, then the desk) |
| **Loop: feed reader** | `intake/feed.py` `FeedReader` | Reads the TMS feed every 60 s (needs `INTAKE_ENABLED`) |
| **Loop: pacer** | `intake/pacer.py` `Pacer` | Opens one conversation every 3 s (needs `PACER_ENABLED`) |

Then the routers are mounted, each only if its flag is on (otherwise its paths answer 404): `api/eval.py`
(`EVAL_HOOKS_ENABLED`), `api/chat.py` (`CHAT_ENABLED`), `api/desk.py` (`DESK_ENABLED` + a password),
`api/conversations.py` (`INTERNAL_API_ENABLED`), `api/test_mode.py` (`TEST_MODE_ENABLED`, never on EC2).

**On EC2,** Caddy (`deploy/Caddyfile`) sits in front: `/api/*`, `/ws/*` and `/health` go to the app on
port 8000; every other path is a static page from `frontend/public` (`/desk`, `/chat`).

## 2. One NDR, end to end

```mermaid
sequenceDiagram
    participant TMS as TMS sandbox
    participant Feed as intake/feed.py
    participant Pacer as intake/pacer.py
    participant Eng as engine/engine.py + core.py
    participant Bot as agent/harness.py → Sarvam
    participant Q as tms/queue.py
    participant DB as Postgres
    participant Hub as live/hub.py
    participant Chat as chat page (chat.js)
    participant Desk as desk page (desk.js)

    Feed->>TMS: GET /v1/ndr?status=open&page=… (every 60 s)
    Feed->>DB: INSERT ndrs (new_arrival = true)
    Feed->>Hub: ndrs_arrived → desk list refreshes
    Pacer->>DB: next NDR (one query, every 3 s)
    Pacer->>Eng: start_conversation(ndr, source=pacer)
    Eng->>DB: INSERT conversations, messages (opener), events
    Chat->>Eng: POST /api/chat/start (AWB + last 4 digits)
    Chat->>Hub: WebSocket /ws/chat (subscribe to this conversation)
    Chat->>Eng: POST /api/chat/messages "kal shaam ko bhej do"
    Eng->>Bot: masked text + history
    Bot-->>Eng: tool call stage_reattempt(day, slot)
    Eng-->>Chat: read-back written by code: "Friday 25 Dec, evening. Shall I book it?"
    Chat->>Eng: POST /api/chat/messages "haan"
    Bot-->>Eng: tool call confirm
    Eng->>DB: INSERT jobs (key NDR id:reattempt)
    Q->>TMS: POST /v1/shipments/{awb}/reattempt + Idempotency-Key
    TMS-->>Q: 200 → compared with what we asked
    Q->>DB: job done, events tms_response
    Eng->>DB: state booked
    Eng-->>Chat: "Booked: Friday 25 Dec, evening"
    Eng->>Hub: changed(conversation)
    Hub-->>Desk: notice → desk re-reads the conversation
```

### Step 0. An NDR is created

Two ways in the pilot:

- **The desk's "+ Test NDR" button:** `desk.js` → `POST /api/desk/test-ndr` → `api/desk.py` `test_ndr()` →
  `tms/client.py` `create_sandbox_ndr()` → TMS `POST /v1/sandbox/ndr`. The answer is saved at once
  (`tms/ndrs.py` `upsert_ndr()`), and the engine opens the conversation straight away (`source = web`),
  without waiting for the feed or the pacer.
- **Postman, straight to the TMS** (`POST /v1/sandbox/ndr`): our server only learns about it from the
  feed (step 1). In production, this is the courier marking a failed attempt.

### Step 1. The feed reader finds it (polling)

`intake/feed.py` `FeedReader._run()` loops forever:

1. Once an hour, `full_read()`: every page of `GET /v1/ndr?status=open`. Otherwise `tail_poll()`: only the
   last pages, where new NDRs are added, every 60 s.
2. `_page()` → `tms/client.py` `list_ndrs()`: it takes a slot from the key's rate limit first, and steps
   aside while writes are queued (opt-outs and bookings go first).
3. `_store()` → `tms/ndrs.py` `store_seen()`: `INSERT ... ON CONFLICT (tms_key_id, ndr_id) DO UPDATE`
   into `ndrs`. The unique index makes a duplicate impossible, so re-reading a page is harmless: a known
   NDR only gets its fields and `last_seen_open_at` refreshed (`xmax = 0` tells us whether the row was
   new). NDRs first seen after the first full read get `new_arrival = true`.
4. If anything was new, `on_new` → `hub.publish("desk", ndrs_arrived)`, and the desk's "Not contacted
   yet" count updates.

### Step 2. The pacer opens a conversation

`intake/pacer.py` `Pacer.tick()`, every 3 s:

1. Stops if: the night pause is on (`desk/quiet_hours.py`), or too many writes are queued (backpressure).
2. `next_ndr()`: **one SQL query**. Our key, `new_arrival` (on EC2, `PACER_NEW_ONLY`), still in the open
   feed, no conversation yet, phone not opted out, no other open conversation on the same phone. Order:
   new first, then the reason's urgency, then attempt number.
3. High-value COD (brand threshold) → `engine.start_at_desk()`: no bot message, a person handles it.
4. Otherwise → `engine.start_conversation(ndr, source="pacer")`.

### Step 3. The engine creates the conversation

`engine/engine.py` `start_conversation()`, **in one database transaction**:

1. Reads the NDR, and checks an earlier conversation didn't already book this shipment (`_prior_write`).
2. `engine/core.py` `start()` → the opener from `templates/messages.py` `render()` (brand, item, amount,
   reason, in the customer's language). Code writes it, not the model.
3. If the phone opted out on this TMS key: no opener at all.
4. `INSERT conversations` (id `c_…`), `messages` (the opener), `events` (`conversation_started`).
5. After the commit: `_poke()` sets the silence timer; `_changed()` → `hub.changed(cid)`: the desk's list
   moves by itself.

**No WebSocket is opened here.** The server never connects to a customer: the opener is saved in
`messages`. The customer's **browser** opens the socket when they open the chat page (step 5). With real
WhatsApp, this is where the message would be sent through the WhatsApp API.

### Step 4. The customer opens the chat link

`https://40-192-20-69.sslip.io/chat?awb=DLV…`

1. Caddy serves `frontend/public/chat.html`, a static file. Nothing on the server runs yet.
2. `js/config.js` picks the API address; `js/chat.js` reads `awb` from the URL and asks for the last 4
   digits of the phone.
3. `POST /api/chat/start {awb, phone_last4}` → Caddy → FastAPI → `api/chat.py` `start()`:
   - try limits per AWB and per IP (`auth.py` `TryLimiter`): 5 wrong tries lock that AWB for 15 minutes;
   - `_find_ndr()`: our stored NDR, else one read from the TMS;
   - `rules/identity.py` `matches()`: the last 4 digits;
   - `_conversation_for()`: the pacer's conversation, or a new one (`source = web`);
   - `auth.py` `Signer.sign()`: a signed session token (HMAC) that names this conversation only;
   - `snapshot()`: the messages so far (the opener), the state, quick replies.

### Step 5. The page opens its WebSocket

`chat.js` `openChat()` → `js/live.js` `NDR.live()` → `new WebSocket("wss://…/ws/chat")`:

1. The first frame is `{type: "auth", session, after: <last message id>}`.
2. `api/chat.py` `chat_socket()`: `api/sockets.py` `accept()` checks the Origin (`CORS_ORIGINS`), the token
   is verified, then `hub.subscribe("conv:c_…")`.
3. From then on, every `hub.changed(cid)` puts a small notice in this socket's queue; `push()` reads the
   new messages from the database (`snapshot(after=…)`) and sends them.
4. If the socket fails 3 times in a row, the page polls `GET /api/chat/messages?after=…` every 3 s until it
   is back (`live.js`).

### Step 6. The customer writes: "kal shaam ko bhej do"

`chat.js` `send()` → `POST /api/chat/messages {text, after}` with `Authorization: Bearer <session>` →
`api/chat.py` `send()`: session check, at most N messages a minute per conversation, then
`engine.handle_message(cid, text)`.

`engine/engine.py` `handle_message()`:

1. Takes **the lock for this conversation** (an `asyncio.Lock`): two messages from the same customer never
   race; other customers are not blocked.
2. `_load()`: the conversation, its NDR, its messages, whether the phone opted out.
3. `engine/core.py` `handle()`, in this order:
   1. `rules/masking.py` `mask()`: digits and dates become `[PIN1]`, `[DATE1]`, `[N1]`; the name becomes
      `[NAME]`. The real values stay in `conversations.mask_map`, in our database.
   2. `rules/stop.py` / `rules/optout.py`: STOP (or "don't message me") → the opt-out template, **no model**.
   3. `rules/language.py` `mirror()`: reply in the language they wrote in.
   4. Taken over by a desk agent → the bot stays silent.
   5. `rules/address_ask.py`: "which address do you have?" → answered by code from the database; the
      address never goes to the model.
   6. Only now `agent/harness.py` `run_turn()`:
      - `agent/prompt.py`: the system prompt, the NDR's facts (no phone, no address, no name), the
        masked history;
      - `agent/sarvam.py` `SarvamClient.chat()`: one HTTPS call to Sarvam with the tool list (at most
        50 a minute for the whole process);
      - the model calls `stage_reattempt(day, slot)` → `agent/tools.py` `execute()` checks it
        (`rules/dates.py`, `rules/slots.py`: no Sundays, a slot that starts at least 2 hours from now, within the next 3 days);
      - the **read-back is a template** ("Friday 25 Dec, evening. Shall I book it?"); the model's own text
        is checked for promises (`rules/promises.py`), invented placeholders and false claims.
4. `_persist()`, **one transaction**: `messages` (in and out, with `text` and `safe_text`), the
   conversation's state (`awaiting_confirm`, `staged_action`), `events` (tools called, checks that
   fired), `costs` (tokens and ₹ for this turn).
5. `_changed()` → hub → the desk updates. The customer's page gets the reply **in the HTTP response**.

### Step 7. The customer says "haan": the TMS write

The same path to the model; this time it calls `confirm`. Then:

1. `engine._enqueue()` → `tms/queue.py` `enqueue_write(action="reattempt", ...)`:
   `INSERT jobs` with `idempotency_key = "<ndr_id>:reattempt"`. A unique index on
   `(tms_key_id, idempotency_key)` means a second booking for the same NDR **cannot exist**, even with a
   bug in our code.
2. `_persist()` saves the state `writing`, then the engine lets go of the lock and waits for the job
   (`_await_write`, up to 60 s).
3. The key's worker, `JobQueue._worker()`:
   - `_pick()`: `SELECT ... FOR UPDATE SKIP LOCKED`, by priority (opt-outs first); status `sending` is
     saved **before** the call; event `tms_request`;
   - `limiter.py` `SlidingWindowLimiter.acquire()`: at most 26 calls a minute on this key;
   - `_send()` → `tms/client.py` `reattempt()` → `POST /v1/shipments/{awb}/reattempt` with the
     `Idempotency-Key` header;
   - `_handle()`:

| TMS answer | What we do |
|---|---|
| 200 | `matches_request()`: is the shipment what we asked for? Then `done`, event `tms_response` |
| 500 / 503 / timeout | Unknown outcome: retry **with the same key** after 2, 4, 8, 16, 32 s; then a `GET /v1/shipments/{awb}` to check before saying anything |
| 422 | Our request was wrong: never retried; the conversation goes to the desk |
| 429 | Pause the key for `Retry-After`, then carry on |

4. Back in the engine, `_settle()`: lock again → `core.after_write()` → the "Booked: Friday 25 Dec,
   evening" template → state `booked`, `booking.settled = done`, `resolved_at` → `hub.changed()`.
5. The customer sees "Booked" in the same HTTP response. If the TMS took longer than 60 s, they get a
   "we're confirming it" message now, and "Booked" arrives later **through the WebSocket**
   (`_settle_in_background`).

### Step 8. The desk sees all of it, live

`desk.js` opens its own socket, `/ws/desk` (`api/desk.py` `desk_socket()`, a desk token). Every
`hub.changed(cid)` also goes to the `desk` topic; the console re-reads its list
(`GET /api/desk/conversations`) and the open conversation (`GET /api/desk/conversations/{id}`), whose
timeline is the `events` rows: every TMS request and answer, with its idempotency key.

### If the customer goes quiet

`engine/timers.py` `SilenceTimers` sleeps until the earliest `silence_deadline` (an index makes that
query cheap) → `engine.on_silence()` → one reminder (template) → saved → `hub.changed()` → **pushed to the
open chat page through the WebSocket**. Still quiet at the next deadline → `engine/escalation.py` → the
desk (`desk_item_created`). A voice call would replace that one step.

### The judges' path

`POST /api/eval/conversations {awb, tms_api_key}` → `api/eval.py` `start()` → the judge's key is stored
(`tms/registry.py`, a fingerprint, the secret never logged) → `api/common.py` `lookup_ndr()`
(`GET /v1/ndr?awb=` with **their** key) → `engine.start_conversation(source="eval")`. Then
`POST /api/eval/conversations/{id}/messages {text}` → the same `engine.handle_message()` as the chat. The
only difference is the door: the engine, the checks and the queue are the same code.

## 3. HTTP or WebSocket?

| What happens | How it reaches the page |
|---|---|
| The customer writes, and the bot replies to that | **HTTP**: the reply is the response of `POST /api/chat/messages` |
| A reminder, "Booked" after a slow write, a desk agent's message, a takeover | **WebSocket**: the customer didn't ask, so the server pushes it |
| Anything on the desk | **WebSocket** notice, then the desk re-reads over HTTP |

**Why a notice carries no data:** the hub only says "conversation X changed"; the socket handler reads
the database itself. So a dropped notice costs nothing (the next one, or a reconnect with `after`,
catches up), and no customer data sits in memory queues.

## 4. The database

**How many:** one Postgres 16 server (the `postgres` container), with one database for the app: **`ndr`**.
The automated tests use a second one, **`ndr_test`**, which they drop and recreate (they refuse to touch a
database whose name doesn't end in `_test`). `postgres` is Postgres's own admin database. Locally, the
same layout runs in Docker.

**How the schema is made:** Alembic migrations `backend/alembic/versions/0001`–`0008`, run on every start
(`alembic upgrade head` in the Dockerfile). The server's schema always matches the code that runs.

**Size on the live server (27 Dec):** 14 MB. `ndrs` 2,014 · `events` 206 · `messages` 70 · `costs` 29 ·
`jobs` 7 · `conversations` 5 · `tms_keys` 5 · `settings` 2 · `brands` 0 · `opt_outs` 0.

```mermaid
erDiagram
    tms_keys ||--o{ ndrs : "reads"
    tms_keys ||--o{ conversations : "tenant"
    tms_keys ||--o{ jobs : "writes with"
    tms_keys ||--o{ opt_outs : "per tenant"
    ndrs ||--o{ conversations : "has"
    ndrs ||--o{ jobs : "for"
    ndrs ||--o{ events : "timeline"
    conversations ||--o{ messages : "has"
    conversations ||--o{ events : "timeline"
    conversations ||--o{ costs : "model turns"
    conversations ||--o{ jobs : "booked by"
    jobs ||--o| jobs : "depends_on"

    tms_keys {
        int id PK
        string kind "own | eval | fake"
        text secret "never logged or printed"
        string fingerprint UK "sha256"
        string label
    }
    ndrs {
        bigint id PK
        int tms_key_id FK
        string ndr_id "UK with tms_key_id"
        string awb
        string reason_code
        string brand
        numeric cod_amount
        string phone
        text line1
        string pincode
        bool new_arrival
        timestamptz last_seen_open_at
        jsonb raw "the TMS row as received"
    }
    conversations {
        string id PK "c_..."
        bigint ndr_pk FK
        int tms_key_id FK
        string source "eval | web | pacer | test"
        bool is_eval
        string language
        string state
        jsonb staged_action
        jsonb booking
        jsonb mask_map "placeholder to real value"
        timestamptz silence_deadline
        string taken_over_by
    }
    messages {
        bigint id PK
        string conversation_id FK
        string direction "in | out"
        string sender "customer | bot | agent"
        text text "what the customer saw or wrote"
        text safe_text "what the model saw"
        string template_id "empty if the model wrote it"
    }
    jobs {
        bigint id PK
        int tms_key_id FK
        string kind "write | verify"
        string action "reattempt | address | payment-mode | rto | opt-out"
        string idempotency_key "UK with tms_key_id"
        smallint priority "0 = first"
        timestamptz due_at
        int attempts
        string status "queued | sending | verifying | done | failed | cancelled"
        bigint depends_on FK
        jsonb payload
        jsonb result
    }
    events {
        bigint id PK
        timestamptz at
        bigint ndr_pk FK
        string conversation_id FK
        string actor
        string type
        jsonb data "ids and codes, never customer text"
    }
    opt_outs {
        int tms_key_id PK
        string phone PK
        string source "conversation | desk | tms"
        timestamptz at
    }
    costs {
        bigint id PK
        string conversation_id FK
        int tokens_in
        int tokens_out
        numeric amount_inr
    }
    brands {
        string name PK
        numeric high_value_threshold
        bool high_value_check
        bool prepaid_allowed
    }
    settings {
        string key PK "quiet_hours | voice_notes"
        jsonb value
        string updated_by
    }
```

### Each table, and why it's shaped that way

| Table | One row per | The choice, and what it buys |
|---|---|---|
| `tms_keys` | TMS key we've seen (ours, each judge's) | Each key is its own **tenant**: a judge's NDRs, opt-outs and writes never mix with ours. Found by a sha256 `fingerprint`, so we never compare or log the secret |
| `ndrs` | Failed delivery read from a TMS | Our own `id`, plus **unique `(tms_key_id, ndr_id)`**: the same NDR id under two keys doesn't collide, and the feed can re-read pages safely. `raw` keeps the TMS's row as it came |
| `conversations` | Chat with a customer | The whole state in one row: `state`, `staged_action` (what's waiting for a yes), `booking` (what was written), `mask_map`, the silence timer, the desk's claim and takeover. Loading a turn is one row |
| `messages` | Message in or out | **`text` and `safe_text` side by side**: what the customer saw vs what the model saw. That proves the masking, and reloads the history exactly as the model saw it. `template_id` shows which messages code wrote |
| `jobs` | TMS write (or its check) | **The write queue is a table**, not Redis or RabbitMQ: it survives a restart, and `FOR UPDATE SKIP LOCKED` lets a worker take a job safely. **Unique `(tms_key_id, idempotency_key)`** makes a double booking impossible at the database level. `depends_on`: an address fix before the re-attempt; an opt-out after a confirmed booking |
| `events` | Thing that happened | **Append-only**, never updated or deleted: the audit trail, the desk's timeline and the numbers on the desk. `data` holds ids and codes, never what the customer wrote |
| `opt_outs` | Phone that opted out, per TMS key | Primary key `(tms_key_id, phone)`: checked before every message we send. Per tenant, because every sandbox NDR has the same phone: one judge's STOP must not silence another's tests |
| `costs` | Model turn | Tokens and ₹, so the desk can show AI ₹ per rescue |
| `brands` | Brand with its own rules | Threshold and prepaid switch, changed on the desk. No row = the defaults |
| `settings` | Desk setting | `quiet_hours`, `voice_notes`: kept across restarts. No row = the value in `.env` |

### Why Postgres, and these choices (the pros to say)

1. **Transactions:** one turn's messages, state, events and costs are saved together or not at all, so a
   crash halfway can't leave "booked" without its write.
2. **The database enforces the hard rules,** not only the code: no duplicate NDR, no second booking for
   the same NDR and action.
3. **One system instead of three:** the queue, the audit log and the app data are all Postgres. Nothing
   else to run, back up or keep in sync (no Redis, no message broker).
4. **JSONB where the shape varies** (a slot, an address, a payment change): no table per action, still
   queryable.
5. **Indexes for the real queries:** `ix_jobs_pick (tms_key_id, status, priority, due_at)` for the
   worker; a partial index on `silence_deadline` for the timer; `(conversation_id, at)` for timelines;
   `last_activity_at` for the desk list.
6. **Privacy by design:** customer details live only in `ndrs` and `conversations.mask_map`; the model's
   view is `safe_text`; `events` never hold customer text.

### What is not in the database, and why

Per-conversation locks, the hub's socket queues, the rate-limit windows and the login try counters live
in memory, because the pilot runs one process. That keeps it simple and fast. The cost: a second server
process would need them shared. The path: Postgres advisory locks and `LISTEN/NOTIFY` (or Redis) for the
hub.

**Honest gaps:** TMS key secrets are stored in plain text in `tms_keys.secret` (never logged or printed;
the next step is encryption at rest). Customer phones and addresses are stored as the TMS sent them, as
our own operating data.

### Look at it yourself

```bash
ssh -t ndr-ec2 docker exec -it ndr-rescue-ec2-postgres-1 psql -U ndr ndr
\dt                  -- the tables
\d conversations     -- one table's columns and indexes
```

More read-only queries: [`DATABASE.md`](DATABASE.md). Never `SELECT secret FROM tms_keys`, and don't show
phone or address columns on a screen share.
