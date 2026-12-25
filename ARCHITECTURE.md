# Architecture

One link serves everything: **https://40-192-20-69.sslip.io** (home, `/chat`, `/desk`, the API and the eval hooks). The same pages are mirrored on Firebase Hosting (https://india-ai-open.web.app) and call the same server.

## 1. The picture

```mermaid
flowchart LR
  subgraph TMS["Dellivery TMS sandbox (our key or a judge's)"]
    FEED["NDR feed (paginated)"]
    WRITES["Writes: re-attempt, address, payment mode, RTO, opt-out"]
    PINS["Pincode check"]
  end
  subgraph EC2["EC2 server"]
    CADDY["Caddy: HTTPS, pages + API"]
    subgraph APP["FastAPI app (one process)"]
      INTAKE["Intake: full read, tail poll every 60 s, dedupe by NDR id"]
      ENGINE["Engine: lock per conversation, STOP first, masking, language"]
      AGENT["Agent harness: model + tools + checks"]
      QUEUE["Write queue per TMS key: priority, 26/min, idempotency key, verify"]
      TIMERS["Silence timer: one reminder, then the desk"]
      DESK["Desk API: list, takeover, bookings, metrics, brands"]
      HUB["Live hub (WebSocket pushes)"]
    end
    PG[("Postgres")]
  end
  SARVAM["Sarvam sarvam-105b"]
  CUST["Customer chat page"] --> CADDY
  OPS["Desk console page"] --> CADDY
  GRADER["Graders: /api/eval/*"] --> CADDY
  CADDY --> ENGINE
  CADDY --> DESK
  FEED --> INTAKE
  INTAKE --> PG
  ENGINE --> AGENT
  AGENT -- "masked text, no PII" --> SARVAM
  AGENT --> PINS
  ENGINE --> QUEUE
  DESK --> QUEUE
  QUEUE --> WRITES
  TIMERS --> ENGINE
  ENGINE --> PG
  QUEUE --> PG
  ENGINE --> HUB
  HUB --> CUST
  HUB --> OPS
```

My first design sketch (21 Dec), before any code:

![First design sketch](docs/design-sketch.png)

What changed from the sketch while building: openers are fixed messages per reason and language (code, not the model); a silent customer gets one reminder before the desk; the outcomes include a return to the seller (RTO); and the safety steps (masking, STOP in code, the promise filter, a read-back before every write) sit between the customer and the model.

## 2. One NDR, end to end (paths under `backend/app/`)

| Step | What happens | Code |
|---|---|---|
| 1. Read | A full read of the feed at start, then the last pages every 60 s and a full re-read every hour. Each NDR is saved once per key (`ndrs` unique on key + NDR id). | `intake/` |
| 2. Start | A conversation opens (eval hook, the customer's chat page, or the desk's Test NDR). High-value COD goes straight to the desk. The opener is a template for the NDR's reason, in its language (preference, else city). | `engine/engine.py`, `engine/core.py`, `templates/messages.py` |
| 3. Customer writes | Under the conversation's lock: STOP is matched in code first; numbers become placeholders (`[PIN1]`, `[N1]`, `[DATE1]`) and the name `[NAME]`; the reply language follows the customer. | `rules/stop.py`, `rules/masking.py`, `rules/language.py` |
| 4. Agent | Sarvam gets the masked text, PII-free facts and the tools. It may only call tools (stage a re-attempt, address, prepaid or return; confirm; opt out; hand to the desk) or write a short reply. Code checks every reply: promises, false "booked" claims, invented numbers, missed tool calls. | `agent/harness.py`, `agent/tools.py`, `rules/promises.py`, `rules/claims.py` |
| 5. Read-back | A staged change is checked in code (slot window, 2-hour buffer, Sundays, pincode with the TMS) and read back from a template. | `rules/slots.py`, `tms/pincodes.py` |
| 6. Yes → write | Only the customer's yes queues the write: one job per NDR and action, idempotency key `{ndr_id}:{action}`. | `tms/queue.py` |
| 7. TMS | One worker per key, under 26 of the 30 requests a minute. 5xx and timeouts: retry with the same key (2, 4, 8, 16, 32 s plus jitter). 429: pause the key. Every 2xx is compared with the request. When retries run out, a `GET /shipments/{awb}` decides whether the write landed. | `tms/queue.py`, `tms/client.py`, `limiter.py` |
| 8. Tell | "Booked ✔" (or the payment link, or the return) only after the TMS confirmed it; otherwise a holding message and the desk. | `engine/core.py` |
| 9. Silence | No reply: one reminder (never between 21:00 and 08:00), then the desk with a reason. A late reply brings the bot back. | `rules/silence.py`, `engine/escalation.py` |
| 10. Desk | Every step is an event; the desk shows the list, the timeline and the metrics live, and an agent can take over or book through the same queue. | `api/desk.py`, `desk/metrics.py`, `live/` |

## 3. Data model (Postgres)

| Table | One row per | Key columns and rules |
|---|---|---|
| `tms_keys` | TMS tenant key: ours, a judge's, the fake | `kind`, `fingerprint` (sha256, unique). The secret stays on the server, is never logged, and is shown masked |
| `ndrs` | NDR read from the feed, per key | unique (`tms_key_id`, `ndr_id`); `awb`, `reason_code`, `cod_amount`, customer fields, `raw` JSON; `new_arrival` and `last_seen_open_at` drive the backlog |
| `conversations` | Conversation about one NDR | `state` (active → awaiting_confirm → writing → booked / returned / opted_out / desk / closed), `language`, `staged_action`, `booking`, `mask_map`, `desk_reason`, `silence_deadline`, `reminders_sent`, `claimed_by`, `taken_over_by`, `is_eval` |
| `messages` | Message in or out | `sender` (customer / bot / agent), `text`, `safe_text` (exactly what the model saw), `template_id`, `author` |
| `jobs` | TMS write or verify read | unique (`tms_key_id`, `idempotency_key`); `priority` (0 opt-out, 1 confirmed write, 3 verify), `status`, `attempts`, `depends_on` (a re-attempt waits for its address or payment-mode write), `result` |
| `opt_outs` | Phone that said STOP, per tenant | primary key (`tms_key_id`, `phone`): per tenant, because every sandbox test NDR has the same phone |
| `events` | Timeline entry (append-only) | `ndr_pk`, `conversation_id`, `actor`, `type`, `data`; never updated or deleted |
| `costs` | Model call | `tokens_in`, `tokens_out`, `amount_inr`: ₹ per conversation and per rescue |
| `brands` | Brand with its own rules | `high_value_threshold`, `prepaid_allowed`, `updated_by` (changes are also events) |

## 4. Trade-offs

| Chose | Over | Why, and what it costs |
|---|---|---|
| Code decides, the model talks (tools + checks) | The model writing everything | Dates, amounts and "booked" must be exact and safe in 4+ languages. Cost: fixed messages read less naturally |
| A read-back and a yes before every write | Writing as soon as the model understood | A wrong booking costs a trip and a courier penalty. Cost: one more message |
| One idempotency key per NDR and action | A new key per attempt | Retries can never double-book. Cost: the TMS replays the first booking for that key, so a change after a booking goes to the desk |
| Postgres as the job queue | Redis or Celery | Durable and crash-safe (a job is saved as `sending` before each call), one less service. Cost: one worker per key |
| Polling (tail every minute, hourly full read) | Webhooks only | The feed shifts as NDRs close; polling can't miss one silently. Cost: about 115k reads a month, within limits |
| One server process | Several from day 1 | The conversation lock and the live hub live in memory: simple and correct. Cost: about 30–40 customer messages a minute (Sarvam's limit is the real cap); more needs Postgres advisory locks and LISTEN/NOTIFY |
| Sarvam with masking | A self-hosted model | Fast to pilot, Indian languages. Cost: street words and numbers written as words still reach Sarvam; self-hosting is the post-pilot answer for legal |
| A WhatsApp-style web chat | Real WhatsApp | No real sends to customer numbers in a pilot |
| Staying under limits (26/30 TMS, 50/60 Sarvam) | Using the full limit | Headroom for retries and other callers. Cost: slightly slower bursts |
| TMS keys in Postgres on the server | Encrypted at rest | The database isn't reachable from outside and keys are never logged. Encrypting them is the next step |

## 5. Deployment

- **EC2** (`compose.ec2.yml`): Caddy (HTTPS certificates, the pages, a proxy for `/api`, `/ws` and `/health`), the app (`backend/Dockerfile`, one uvicorn worker, migrations on start) and Postgres (not exposed).
- **Release:** `bash deploy/deploy.sh` ships the committed code, backs up the database first and checks health from outside. Secrets stay in the server's own `.env.prod`. See [`docs/DEPLOY.md`](docs/DEPLOY.md).
- **Flags:** `EVAL_HOOKS_ENABLED`, `CHAT_ENABLED`, `DESK_ENABLED`, `DEMO_NDR_ENABLED`; test mode is forced off on EC2.
