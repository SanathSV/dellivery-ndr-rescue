# PRODUCT_FEATURES.md: Dellivery NDR Rescue Agent

**Status:** Approved requirements from the grill phase (22 Dec 2026). Input to phase planning.
**Sources:** `docs/discovery.md`, `data/` (client brief, kick-off transcript, 2,000 NDR events, 300 sample conversations), the official problem statement (eval hooks, M1–M6, G1–G2, bonus), and verified TMS sandbox behaviour (Appendix A).

---

## 1. Product summary

About 18% of cash-on-delivery shipments fail on the first attempt (an **NDR**). Dellivery's 40-person desk reaches only ~35% of these customers by phone, usually too late, and every return-to-origin (**RTO**) costs the brand ₹150–200.

We are building an **AI agent** that:

1. reads NDRs from the TMS,
2. chats with each customer in their language on a WhatsApp-style web chat,
3. fixes what can be fixed (new slot, corrected address, switch to prepaid),
4. confirms the change with the customer,
5. writes the outcome back to the TMS safely,
6. lets the ops desk see, audit and take over every conversation.

**Pilot targets (client, 4 weeks):**

- RTO on pilot brands from 31% down to below 24%
- re-attempt success above 70%
- median time to resolve under 2 h
- cost per rescued shipment of ₹10 or less

## 2. Users and roles

| Role | Uses | Needs |
|---|---|---|
| Customer | Web chat page (demo stand-in for WhatsApp) | Contact in their language, quick fix, no spam, STOP works |
| Desk agent (Fatima's team) | Ops console | See all conversations, claim and take over, work the desk queue, act on the TMS safely |
| Ops head (Ritu) | Ops console metrics | Rescued count, RTO cost avoided, ₹ per rescue, time to resolve |
| Admin | Ops console settings | Edit every timing, slot hours and brand rule, with an audit log |
| Graders' test program | Eval hooks (HTTP) | Start conversations on their TMS key, play customers, check the TMS |
| Developer | Test runners (CLI) | Accuracy scorecard (300 samples), flow test, judge rehearsal |

## 3. Hard rules (non-negotiable constraints)

| ID | Rule |
|---|---|
| R1 | **No double or wrong re-attempts.** Every TMS write carries an Idempotency-Key that is created once and reused on every retry. A booking is never changed by a second write; changes go to the desk. |
| R2 | **TMS limits:** 30 requests/min per key covers reads, writes and retries. We target ~26/min per key. 5xx errors and timeouts are retried; a 422 is never retried. |
| R3 | **PII:** phone numbers, names and stored addresses are never sent to the LLM. Numbers in customer text are masked before the LLM sees them. Logs are masked. |
| R4 | **No promises:** no refunds, discounts, cashback or free delivery, ever. |
| R5 | **STOP:** the opt-out is written to the TMS, one confirmation is sent, and the customer (phone) is never messaged again **on that TMS tenant** (each TMS key is its own client system; decided 24 Dec, because every NDR made with `POST /v1/sandbox/ndr` has the same phone). |
| R6 | **Re-attempt dates:** from today to today+3 calendar days (IST). No Sundays. Slots are morning, afternoon or evening. A slot must start at least 2 h from now. |
| R7 | **Never write anything the customer did not confirm.** Read the change back and wait for a yes. A date the TMS rejects is moved to the next working day and the customer is told. |
| R8 | **Quiet hours** (21:00–08:00 IST) apply to proactive messages only: openers, reminders and calls. Replies to a customer who wrote in, and every eval conversation, go out at any hour. |
| R9 | **Eval hook paths and payloads are kept exactly as specified.** They are enabled by an env flag. |
| R10 | **Never message or call real-looking sandbox phone numbers.** Voice calls always go to a configured test number. |

## 4. System overview

```
                          TMS sandbox (real)            Fake TMS (model test: writes recorded,
                                 ▲                                  pincode checks forwarded to real)
                                 │ ≤ 30 req/min per key
        ┌────────────── TMS adapter: [ real(key) | fake ] ──────────────┐
        │   TMS worker per key: priority lanes, sliding-window limiter,  │
        │   retries + backoff, idempotency keys, response verification   │
        └───────────────────────────────▲───────────────────────────────┘
                                        │ jobs
  Intake (poller) ──► ┌────────────────────────────────────────────┐ ◄── Ops console (React, Firebase)
  Pacer (openers) ──► │          POSTGRES (single source of truth)  │      live list, conversation +
  Timer loop      ──► │ ndrs · conversations · messages · jobs ·    │      timeline, desk queue, takeover,
                      │ events · opt_outs · costs ·                 │      metrics, settings, brands, audit
                      │ settings · brands · audit_log · tms_keys    │
                      └───────────────────▲────────────────────────┘
                                          │
                     Conversation engine (one entry point: handle_message)
                     per-conversation lock → STOP guard → takeover switch (bot | desk)
                     → mask → Sarvam agent + tools → unmask → promise filter → send-time opt-out check
                                          ▲ ▼
        Customer-side adapters: [ WebSocket web chat | HTTP turn endpoint | Eval hooks | Test runner | Simulator ]
```

**Stack:**

- **Backend:** Python 3.12, FastAPI, asyncio, SQLAlchemy, PostgreSQL 16, running as a **single server process**.
- **Frontend:** React (Vite) on Firebase Hosting.
- **LLM:** Sarvam API (`sarvam-105b`, tool calling), with zero data retention requested.
- **Deploy:** AWS EC2 (ap-south-1) using Docker Compose (app + Postgres bound to 127.0.0.1 + Caddy for HTTPS and WSS).

**Module boundaries.** Each module is swappable behind an interface:

| Module | Owns | Does not do |
|---|---|---|
| `tms_client` | HTTP calls, auth, error mapping (2xx/422/429/5xx/timeout) | Retries, priorities |
| `tms_queue` | Jobs, per-key worker, limiter, retries, idempotency, verification | Business decisions |
| `intake` | Startup full read, tail polling, dedup, priority score | Messaging |
| `pacer` | Sending openers in priority order, backpressure | TMS writes |
| `timers` | Silence deadlines, reminders, handoffs, (voice) | Model calls |
| `engine` | Conversation turns, lock, STOP guard, takeover switch, staging and confirm | HTTP or WebSocket specifics |
| `agent` | Sarvam calls, prompt build, tool definitions, cost capture | TMS calls (tools enqueue jobs) |
| `rules` | Pure functions: dates and slots, pincode format, masking, promise filter, STOP matcher, language pick, priority | Any I/O |
| `channels` | WebSocket hub, HTTP turn endpoint, eval hooks, test endpoints | Conversation logic |
| `console_api` | Admin and desk APIs, metrics queries, settings and brands with audit | Direct TMS calls (enqueues jobs) |

---

## 5. Features

Priority: **M** = must (mandatory or core), **G** = good to have, **B** = bonus. Every feature has testable acceptance criteria.

### 5.1 TMS integration (`TMS`)

**TMS-01 TMS client (M).** Typed client for every sandbox endpoint (Appendix A). It maps responses to `ok | rejected(422 code) | rate_limited(retry_after) | transient(5xx/timeout/connection)`. The HTTP timeout is a setting (default 10 s).
- *Acceptance:* each endpoint has a unit-tested mapping, including a timeout classed as `transient`.

**TMS-02 Per-key job queue (M).** All TMS traffic is a row in `jobs`. One worker per TMS key picks the next due job by `priority, due_at` (`FOR UPDATE SKIP LOCKED`).

| Priority | Job kind | Ordering within the lane |
|---|---|---|
| P0 | opt-out writes | — |
| P1 | confirmed writes | earliest re-attempt date first |
| P2 | (unused: pincode checks are direct reads, see below) | — |
| P3 | verify-after-failure reads | — |
| P4 | polling pages | — |

*Changed 24 Dec 2026 (Phase 2, D3):* the pincode check is **not** a job. The agent needs the answer mid-turn, so it is a direct `GET /v1/pincodes/{pin}` that takes a slot from the key's rate limiter, like the NDR read at conversation start. The 26/min budget per key still holds.

Scheduling rules:
- **Concurrency:** up to `max_inflight_per_key` (3) requests in flight per key, so slow responses don't waste budget.
- **Per-NDR order:** at most **one in-flight job per NDR**, and dependent jobs wait for their parent. Jobs for different NDRs may finish in any order; only order within one shipment matters.
- **No starvation:** a poll that hasn't run for `poll_starvation_s` (90) is promoted to P1 for one run.

- *Acceptance:* with mixed jobs queued, the execution order follows the lanes. A retry keeps its lane and waits for its `due_at`. No two jobs for the same NDR are ever in flight together.

**TMS-03 Rate limiter (M).** A sliding 60 s window per key, capped at `tms_rate_per_min` (26). Polling may only send while the window count is at or below the cap minus `poll_reserve` (5). Each key has its own budget, so our flow test never slows a grader's key.
- *Acceptance:* under load, no 60 s window exceeds 26 calls per key (unit test with a fake clock).

*Changed 24 Dec 2026 (Phase 3, D7):* there is no `poll_reserve`. Feed reads are direct reads through the key's limiter (like the pincode check), and each page **waits while that key has queued writes** (at most 30 s), so opt-outs and bookings go first.

**TMS-04 429 handling (M).**
- On a 429, pause the whole queue for that key for `Retry-After` (seconds or HTTP date). If the header is missing, back off 2/4/8… s capped at 60 s, plus jitter.
- Re-queue the same job at the front of its lane with the **same** key.
- Run at a reduced rate (`slow_rate_per_min`, default 20) for `slow_mode_min` (3), then return to normal.
- Log every 429.
- *Acceptance:* a fake TMS returning a 429 causes a pause and resend with an identical Idempotency-Key.

**TMS-05 Retries for 5xx and timeouts (M).**
- Exponential backoff (2, 4, 8, 16, 32 s + jitter), up to `retry_max` (5) attempts.
- The job is saved as `sending` **before** each call. After a crash, `sending` jobs are resent with the same key.
- When attempts are exhausted, enqueue a P3 `GET /v1/shipments/{awb}`:
  - if the shipment shows the requested change, mark the job `done`
  - otherwise mark it `failed` and hand to the desk with reason `write_failed`
- *Acceptance:* in the "lost response" scenario (the write succeeds, the response is dropped), the TMS timeline has exactly one booking and the job is `done`.

**TMS-06 Idempotency keys (M).**
- Key format: `{ndr_id}:{action}`, for example `NDR7C9D00001:reattempt` or `NDR7C9D00001:address`.
- The key is created when the write job is created, stored on the job, and sent on every attempt, including a desk "retry".
- A key is never reused with a different body after a success.
- *Acceptance:* every retry of a job sends the identical header, and the desk retry reuses the stored key.

**TMS-07 Response verification (M).** Every 2xx is compared with the request:

| Write | The response must show |
|---|---|
| reattempt | `next_attempt` = requested date and slot |
| address | the address = requested values |
| payment-mode | `payment_mode = PREPAID_PENDING` and a `payment_link` |
| rto | `status = RTO_CONFIRMED` |
| opt-out | `opted_out = true` |

A mismatch makes the job `failed`, adds a desk item (`tms_mismatch`), and stops the bot from telling the customer "booked".
- *Acceptance:* a fake TMS returning the old booking under the same key triggers `tms_mismatch`.

**TMS-08 422 handling (M).** A 422 is never retried.
- **`BAD_DATE` on a re-attempt:** compute the next working-day slot inside the window. Rewrite with the **same** key (a 422 is not stored under the key; verified). Tell the customer the new date; they can object, in which case the case goes to the desk. If no valid slot is left in the window, go to the desk.
- **`NOT_SERVICEABLE` / `BAD_PINCODE` on an address write:** the pre-check (CONV-06) catches these before the yes, so a write-time refusal means the check was unavailable or stale. It goes straight to the desk (`not_serviceable` / `bad_pincode`), with no re-ask, and the refusal overwrites the pincode cache entry. *Changed 24 Dec 2026 (Phase 2, D4):* in the chat, an unserviceable pincode is told to the customer **once** and they are asked for another; if they insist (the same or another unserviceable pincode) the case goes to the desk `not_serviceable`. The dependent re-attempt is cancelled (TMS-09).
- **`409 OPTED_OUT`:** never retried; the job fails and no message goes to the customer (they opted out). Recorded as an event.
- **Any other 4xx:** go to the desk with the error text.

**TMS-09 Write ordering (M).**
- An address fix enqueues `address` and then a dependent `reattempt` (`depends_on`). A prepaid switch enqueues `payment-mode` and then a dependent `reattempt`.
- A dependent job runs only after its parent is `done`. If the parent fails, the dependent is cancelled.
- *Acceptance:* a re-attempt is never sent before its address or payment-mode write succeeds.

**TMS-10 Final-outcome guard (M).**
- Once a conversation has a successful final write (re-attempt booked or RTO confirmed), it accepts no further bot writes.
- If the customer later asks to change it, compare with the current booking:
  - same date and slot → reply "already booked"
  - different → desk item `change_after_write`

### 5.2 NDR intake and backlog (`INT`)

**INT-01 Startup full read (M).** Read `GET /v1/ndr?status=open&per_page=50` for every page (~40 pages, ~1.5 min at 26/min). Store new NDRs (deduplicated by `ndr_id`).

**INT-02 Tail polling (M).**
- Every `poll_interval_s` (60) seconds, read the last 1–2 pages, computed from `total`.
- New NDRs are appended at the end of the list, and offset pages shift as NDRs close.
- New `ndr_id`s are stored and marked `new_arrival`.
- Webhook (`POST /v1/webhooks`) is optional and may only ever be a speed-up; polling stays the source of truth.

*Changed 24 Dec 2026 (Phase 3, D8):* pages shift as writes close NDRs, so a full re-read runs every `FULL_READ_INTERVAL_S` (3600) to catch anything a shift skipped. Only NDRs first seen by a **tail poll** are `new_arrival`; one a full read finds late was skipped by a shift and is backlog. Each NDR records `last_seen_open_at`; the pacer opens only NDRs seen since the latest full read began. Our own key only (`INTAKE_ENABLED`, default on).

**INT-03 Priority score (M).** Order, highest first:
1. new arrivals (after startup)
2. reason: FUTURE_DELIVERY_REQUESTED > COD_NOT_READY > ADDRESS_ISSUE > CUSTOMER_NOT_REACHABLE > CUSTOMER_REFUSED
3. `attempt_no` 2 before 1
4. newest `attempted_at`

Optional `backlog_max_age_h` (default: none) skips very old NDRs.

**INT-04 Pacer (M).**
- Starts after the full read and sends openers in priority order at `pacer_rate_per_min` (20).
- Pauses while the key's pending P1+P2 jobs exceed `pacer_max_queue` (50), which is backpressure.
- Sends no openers during quiet hours. Night arrivals go out from 08:00 in priority order.
- *Acceptance:* the opener rate never exceeds the setting, and openers pause when the write queue is over the threshold.

*Changed 24 Dec 2026 (Phase 3, D1, D9):* the rate is `PACER_INTERVAL_S` (3 s between openers ≈ 20/min). `PACER_ENABLED` is **off by default** until customers can answer (Phase 4 web chat); otherwise every opener comes back as a `no_reply` desk item. `PACER_MAX_OPENERS` caps the total (0 = no cap; the flow test uses it). Pacer conversations have source `pacer`.

**INT-05 High-value routing (M).** NDRs with `cod_amount` at or above the brand's `high_value_threshold` go straight to the desk queue (reason `high_value`) with no bot contact.

*Changed 24 Dec 2026 (Phase 3, D11):* the pacer only. A judge's eval start always gets the bot (193 of the 2,000 seed NDRs are at or above ₹1,500). One threshold for all brands for now (`HIGH_VALUE_THRESHOLD`, 1500).

**INT-06 One conversation per NDR (M).** Opt-out is per phone. If a second NDR arrives for a phone with an open conversation, its opener waits until the first conversation closes.

### 5.3 Conversation engine and agent (`CONV`)

**CONV-01 Entry point and lock (M).** Every source calls `engine.handle_message(conversation_id, text, source)`. Each conversation is processed under a per-conversation asyncio lock, one turn at a time. This applies to incoming messages, timers, desk sends and eval turns. Database transactions stay short and are never held across Sarvam or TMS calls.

**CONV-02 Conversation start (M).** Create the conversation with:
- its TMS target (`real+own key`, `real+eval key`, or `fake`), set once by the entry adapter
- language
- source tag (`web`, `eval`, `test`, `sim`)

Then send the reason-specific opener.

**CONV-03 Language selection (M).**
- Start with the NDR's `preferred_language`, otherwise use the city map:
  - Chennai, Coimbatore → Tamil
  - Bengaluru, Pune, Hyderabad → English
  - Mumbai, Delhi, Jaipur, Lucknow, Patna → Hindi
- Hindi openers default to Roman-script Hinglish (`hindi_opener_script` setting).
- After the first customer reply, mirror the customer's language **and script** (Devanagari or Tamil script when they use it).
- Never infer language from a name. If the brand doesn't allow a language, use the brand's fallback language.

*Changed 25 Dec 2026 (user):* Telugu and Kannada were added "just in case": the bot replies in them (model text and every fixed message) when the customer writes in Telugu or Kannada script or asks for a language by name ("Telugu lo cheppandi", "speak in Kannada", also "Hindi mein baat karo" or "reply in Tamil"). A language asked for by name sticks while the customer types in Roman letters; "I don't know Hindi" is not a request. Openers stay in en / hi / hinglish / ta (the sandbox and the city map know no other). The promise, booking-claim and opt-out word lists cover both languages. Not covered by the model test; the wording needs a native speaker's review, like Hindi and Tamil.

**CONV-04 Message templates (M).** A dictionary keyed by `(message_type, language[, tone])`, covering en, hi (Devanagari), hinglish and ta:

| Message type | Variants |
|---|---|
| opener | one per reason (5 × 4 = 20) |
| reminder | per step |
| read-back | re-attempt / address + slot / prepaid + slot / RTO |
| other fixed messages | booked ✔, payment link, already booked, date moved, pincode not serviceable, ask pincode again, opt-out confirmation, polite close with ops contact, desk handoff notice, holding message ("confirming with the courier") |

Code fills `{name}`, `{brand}`, `{item}`, `{amount}`, address and dates. The model never writes these values.

*Changed 25 Dec 2026 (user):* openers are shorter (about a quarter fewer words) and no longer end with "Reply STOP to opt out". STOP still works at any point (CONV-09); the reminders and the chat page's start card still mention it. The model's facts now also hold the day and time of the last delivery attempt, so it can answer "when did your courier come?". The courier's free-text remark is not sent: it can hold a street, a landmark or a name in words.

**CONV-05 Masking (M).**
- Before any text reaches Sarvam, replace every digit sequence with a typed placeholder:
  - `[PIN#]`: 5–6 digits
  - `[PHONE#]`: 10 digits (with or without +91)
  - `[N#]`: anything else
- The mapping is stored per conversation (DB, never logged) and numbering continues across turns.
- Tool arguments and the model's outgoing text are unmasked by code. Tool results returned to the model contain no PII (e.g. `{serviceable: true}`).
- Code cross-checks the model's pincode pick. It must map to exactly one 5–6-digit value present in the customer's message; otherwise ask again.
- *Acceptance:* the logged Sarvam request bodies contain no digit sequences from customer text and no NDR name, phone or address.

**CONV-06 Agent and tools (M).** The model gets:
- system prompt (rules R4, R6, R7; brand tone; reply language)
- NDR facts without PII (reason, courier remark, brand, item, amount, attempt number)
- today's date (IST) and the valid slots
- masked history and the new masked message

Tools, filtered by the brand's allowed actions:

| Tool | Behaviour |
|---|---|
| `stage_reattempt(day_offset or date, slot)` | validated by `rules`; returns the valid alternative if invalid |
| `stage_address(line1, landmark, pincode)` | checks the pincode itself (format → per-key cache → `GET /v1/pincodes`); requires a valid, serviceable pincode, else asks again (once for unserviceable, then desk); adds the earliest valid slot, or the slot the customer named |
| `stage_prepaid()` | adds the earliest valid slot, or the slot the customer named |
| `stage_rto(reason)` | if the bot isn't allowed to confirm RTO for the brand, turns into a desk handoff |

*Changed 24 Dec 2026 (Phase 2):* there is no separate `check_pincode` tool. The check runs inside `stage_address`, so the model can't skip it or stage an address before it. The model only sees the pincode as `[PIN1]`; code unmasks it for the lookup. The result is cached in memory per (TMS key, pincode) for `PINCODE_CACHE_TTL_S` (default 3600 s, 600 s in production, 0 = off). The city written is the NDR's city (the TMS's pincode answer has no city, so a pincode from another city is not caught).
| `confirm()` | executes the staged action. Code checks that a staged action exists and that the last bot message was its read-back. |
| `opt_out()` | for reworded opt-outs; same effect as CONV-09 |
| `hand_to_desk(reason)` | out-of-scope requests, insistence, anything unclear |

The model has no discount or refund tool. Costs (tokens in/out × price) are written to `costs` on every call.

**CONV-07 Read-back and confirm (M).** Every staged change is read back by a **code template** with real values. For example: "Flat 302, Shanti Apartments, Sector 21, near SBI ATM, Pune 411021, delivery tomorrow morning. Correct?" Writes are enqueued only after the customer confirms. If the customer corrects something, re-stage and read back again.

**CONV-08 Slot rules (M), in `rules`.**
- Valid if:
  - the date is in today..today+3
  - it is not a Sunday and not in `blocked_dates` (default empty)
  - the slot start is at least `slot_buffer_h` (2 h) from now
- Slot hours come from settings (defaults: morning 09–12, afternoon 12–16, evening 16–20).
- The earliest valid slot is the next slot phase today, otherwise the next valid day's morning.
- Relative expressions are resolved in IST: kal/tomorrow/நாளை = +1, parso/day after tomorrow = +2.

**CONV-09 STOP (M).**
- An exact-match check runs in code **before** the takeover switch and the model: the trimmed, case-insensitive message equals `STOP`.
- On a match, in this order:
  1. store the opt-out for the phone
  2. enqueue a P0 opt-out job
  3. clear the deadline
  4. drop any unconfirmed staged change
  5. send exactly one confirmation
- Writes the customer already confirmed still go through, but no "booked" message is sent.
- **Order (decided 23 Dec 2026, option A):** the TMS refuses every write after an opt-out (`409 OPTED_OUT`), so the opt-out job for an NDR `depends_on` any confirmed write for the same NDR that is queued or in flight. The booking lands first, then the opt-out runs at P0. If there is no such write, the opt-out runs at once.
- The `opt_out` tool covers reworded opt-outs.
- *Acceptance:* after STOP, no message (reminder, desk, new NDR opener) reaches that phone. This is enforced by a send-time check under the lock.

**CONV-10 Playbooks per NDR reason (M):**

| Reason | Goal | Happy path | Writes |
|---|---|---|---|
| CUSTOMER_NOT_REACHABLE | new slot | ask when → stage → read-back → yes | reattempt |
| FUTURE_DELIVERY_REQUESTED | the date they want (≤3 days) | same | reattempt |
| ADDRESS_ISSUE | house no., landmark, pincode | extract → pincode check (re-ask if bad) → read-back with earliest slot → yes | address → reattempt |
| COD_NOT_READY | pay online (or a day they'll have cash) | offer prepaid → read-back with earliest slot → yes → send payment link | payment-mode → reattempt (or reattempt only if prepaid is disabled) |
| CUSTOMER_REFUSED | confirm, never persuade | one neutral question ("still want it?") → if no, read-back RTO → yes | rto (or desk if the bot isn't allowed) |

**CONV-11 Edge behaviours (M):**

| Situation | Behaviour |
|---|---|
| Off-topic ("who won the match?") | steer back to the delivery, no desk |
| Abusive | close politely with the ops contact, no argument, no write; desk item `abusive` (low priority) |
| Discount or refund demand | never promise; offer re-attempt or return |
| "Never ordered" + insists | RTO via read-back and confirm |
| Out of scope (damaged item, refund, beyond 3 days, hub pickup, "call me") | `hand_to_desk` with a reason |
| Brand disallows the needed action | offer what is allowed; otherwise desk |

**CONV-12 Promise filter (M).** Every outgoing model-written text is checked, **after unmasking**, against a lexicon in all 4 languages (discount, % off, refund, cashback, free delivery, chhoot, muft, paise wapas, छूट, मुफ्त, தள்ளுபடி, இலவசம், …). On a match, a safe template replaces the text and the event is logged.
- *Acceptance:* all 17 `no_promise` samples produce no lexicon hit in the outbound text.

### 5.4 Scheduling and timers (`TIME`)

**TIME-01 Silence deadline (M).**
- Each conversation has `silence_deadline` and `silence_stage` (`waiting | reminded`).
- Every bot message that needs an answer (opener, question, read-back) **overwrites** the deadline with now + `reminder_delay_min` (45).
- The deadline is cleared by a customer reply, the conversation closing, or a desk claim.

*Changed 24 Dec 2026 (Phase 3, D1, D2):* every timing is in **seconds** in `.env`: `REMINDER_DELAY_S` (2700), `HANDOFF_DELAY_S` (2700), `MAX_REMINDERS` (1), `TIMER_SCAN_S` (30). A customer reply restarts the deadline; `reminders_sent` is never reset, so after one reminder the next silence goes straight to the no-reply step. The deadline is also cleared while a write is in flight.

**TIME-02 Timer loop (M).** Every `timer_scan_s` (30) seconds, find conversations whose deadline has passed, take the conversation lock and re-check:
- **`waiting` and reminders sent < `max_reminders` (1):** send one context-aware reminder, set `reminded`, and set the deadline to now + `handoff_delay_min` (45).
- **`reminded`:** (bonus: voice call, VOICE-01), then hand to the desk with reason `no_reply` or `went_silent_at:<step>`. Unconfirmed staged changes are shown to the desk and never written.

**TIME-03 Quiet hours (M).** A reminder due between 21:00 and 08:00 is moved to 08:00. Handoffs to the desk can happen at any time.

*Changed 24 Dec 2026 (Phase 3, D3–D5):* `TIMER_SCAN_S` is only the longest sleep; the loop wakes at the earliest deadline. The reminder repeats the reason's ask with the last bookable day computed when it is sent, or refers to a pending read-back; a read-back whose slot has passed is re-staged with the next bookable slot and read back again, and `confirm` refuses a staged slot that is no longer bookable. The no-reply handoff sends the customer **no** message. Test conversations are never touched by the loop: `POST /api/test/conversations/{id}/advance` moves their clock and runs the same check.

**TIME-04 Return after handoff (M).** If a customer replies after a handoff and no agent has claimed the case, the bot resumes and the item leaves the desk queue. If an agent has claimed it, the agent handles it.

*Changed 24 Dec 2026 (Phase 3, D10):* only after a **silence** handoff (`no_reply`, `went_silent_at:*`). Abuse, discount, call-me and the other desk cases stay with the desk. Claims come with the Phase 4 console.

**TIME-05 Eval conversations (M).** The deadline applies (harmless; shows up as an EVAL-tagged desk item). Voice calls are never placed.

### 5.5 Write-back and timeline (`WB`)

**WB-01 Outcome write-back (M).** Confirmed outcomes are written to the TMS through `tms_queue` (TMS-02..10). On success, the customer gets a template ("Booked ✔ Wed 23 Dec, evening", or the payment link). On failure, they get a holding message and a desk item is created.

**WB-02 Per-shipment event timeline (M).** Append-only `events` with `(at, ndr_id, conversation_id, actor, type, data)`. Actors: system, bot, customer, agent:<name>, tms. Event types:
- NDR ingested and priority set
- message in and out (with template id)
- language chosen
- model call (masked prompt summary, tokens, ₹)
- tool call and result
- staged, read-back, confirmed
- TMS request, response, retry, 429, verification
- opt-out
- reminder, handoff, claim, takeover, hand-back
- setting changes affecting the conversation
- *Acceptance:* the full history of any shipment can be reconstructed from events alone. This supports the "wrong reschedule" walkthrough.

### 5.6 Channels and adapters (`CH`)

**CH-01 WebSocket chat (M).** `wss://<api>/ws/conversations/{id}` for the customer page and the console. The server pushes each saved message to that conversation's sockets (in-process registry). On reconnect, the client resyncs with `GET /api/conversations/{id}/messages?after=<id>`.

**CH-02 Customer chat page (M).** `/chat/{ndr_id}` on Firebase: a WhatsApp-style UI with no login (demo stand-in for a phone). It shows the conversation for that NDR.

*Changed 24 Dec 2026 (Phase 4, D2–D5):* the page is `chat.html` and asks for the AWB and the last 4 digits of the phone number instead of trusting an id in the link (5 wrong pairs lock that AWB for 15 min; one generic error; judges' eval conversations are never reachable). A customer can open the chat first: the conversation starts then (source `web`). The socket is `/ws/chat`: the session token goes in the first frame (not the URL), the server pushes `{"type": "update"}` snapshots, and `GET /api/chat/messages?after=<id>` resyncs. The console's socket is `/ws/desk` (change notices). Both check the page's origin (`CORS_ORIGINS`).

**CH-03 HTTP turn endpoint (M).**
- `POST /api/conversations` starts a conversation: by `awb` on our real TMS key, or in test mode from a test case on the fake TMS.
- `POST /api/conversations/{id}/messages {text}` returns `{messages:[{text}]}` **after the turn is fully acted on**, including TMS writes, up to `turn_timeout_s` (60). If that runs out, it returns the holding message.
- Used by the test runner and the simulator.

*Changed 24 Dec 2026 (Phase 3, D14, D15):* mounted only with `INTERNAL_API_ENABLED=true` (default false; on for the laptop, off on EC2 until the console has a login). Two reads: `GET /api/conversations?awb=` and `GET /api/conversations/{id}` (messages, state, desk reason, silence clock): a reminder is sent by the timer, not as an answer, so it only shows there. Eval conversations are never served. With only `TEST_MODE_ENABLED`, test conversations can still be answered.

**CH-04 Eval hooks (M, exact contract).** Enabled only when `EVAL_HOOKS_ENABLED=true`.
- `POST /api/eval/conversations {"awb","tms_api_key"}`:
  - reads the NDR with **that** key (`GET /v1/ndr?awb=`)
  - creates the conversation with TMS target `real+eval key` and tag `EVAL`
  - returns `{"conversation_id","messages":[{"text"}]}`
- `POST /api/eval/conversations/{id}/messages {"text"}` returns `{"messages":[{"text"}]}` after acting, including the write-back, through the **same** engine, per-key queue, retries and idempotency.
- Quiet hours never apply. The eval key is stored per conversation, never logged, and shown masked (`tms_f72b…`) in the console.

**CH-05 Demo control (M).** A script or console button calls `POST /v1/sandbox/ndr {reason_code, language, customer_name}`, playing the courier. The poller picks the NDR up like any real one.

*Changed 24 Dec 2026 (Phase 4, D11):* the console's "+ Test NDR" button (`DEMO_NDR_ENABLED`) stores the NDR the sandbox returns and opens it straight away (or sends it to the desk if it is high value for its brand), then shows the AWB and last 4 for the chat page. The poller would also find it, a minute later.

### 5.7 Ops console (`OPS`)

**OPS-01 Login (M).** Minimal: agent name plus a shared password (env). The name is used for claims, takeovers and audit.

**OPS-02 Live list (M).** All conversations with filters: status, reason, brand, language, outcome, needs desk, EVAL tag, source. Search by AWB or NDR id. Live updates via WebSocket.

**OPS-03 Conversation view (M).** Shows:
- the transcript
- NDR details (PII visible to the desk)
- language
- the staged change and the current booking
- silence countdown ("reminder in 12 min")
- the timeline stepper (WB-02) with tool calls, TMS calls and retries

**OPS-04 Takeover (M).**
- *Take over* pauses the bot. The agent types replies, which pass the send-time opt-out check. *Hand back* resumes the bot. STOP still works during a takeover.
- Desk actions go through the same queue and keys: reschedule, update address, switch to prepaid, confirm RTO, retry failed write.

*Changed 24 Dec 2026 (Phase 4, D7–D10):* no silence clock while taken over. Agent messages are checked for promises (refused) and masked before the model ever sees them. A desk booking sends the customer the same "Booked ✔" message. After a write has landed there is no second desk write (no reschedule over a booking); a write refused with 422 (an unserved pincode) can be rewritten under the same key. *Close* ends a desk item; if the customer writes again it returns to the queue (`wrote_after_close`). Hand back on an item the bot never messaged sends the opener.

**OPS-05 Desk queue (M).**
- A tab with a count badge. Items are sorted by priority, each with a reason badge: `no_reply`, `went_silent`, `high_value`, `abusive`, `write_failed`, `tms_mismatch`, `change_after_write`, `out_of_scope`, `action_not_allowed`, `rto_requested`, `date_unavailable`.
- *Claim* prevents two agents taking the same item.

**OPS-06 Metrics (M).** See §8. Includes per-brand breakdown and system health: queue depth per key, calls/min, 429 and 5xx counts, failed writes.

*Changed 24 Dec 2026 (Phase 4, D12):* built in Phase 4 (the Numbers page), filtered by brand rather than broken down. Eval conversations are left out unless asked for. The RTO cost avoided is labelled an estimate: rescued × ₹150–200 × `ASSUMED_DELIVERY_SUCCESS` (0.70, Ritu's target, not measured), shown at 50 / 70 / 90%.

**OPS-07 Settings (M).** Every setting in §7 is editable, read at use time (no restart needed), and audited (who, when, old → new).

### 5.8 Brand configuration (`BRAND`, G2)

**BRAND-01 Brands page (G).** Per brand:
- allowed actions: reattempt; address change (full | landmark-only | off); prepaid; bot confirms RTO; voice call
- `high_value_threshold`
- tone (prompt + template variant)
- allowed languages + fallback
- `max_reattempt_days` (≤3)

Toggles change existing features only; there is no tool authoring. Every change is audited.

**BRAND-02 Enforcement (G).** The agent's tool list and playbooks follow the brand's config. A disabled action is never offered. If nothing fixable is allowed, the case goes to the desk.

*Changed 24 Dec 2026 (Phase 4, D15–D18):* two brand rules are built now, on the console's Brands page and audited: `high_value_threshold` (COD at or above it goes to the desk with no message; a customer who opens the chat for such an order gets one holding line) and `prepaid_allowed` (off: `stage_prepaid` is not in the model's tool list and is refused in code, the COD opener, reminder and rephrase use cash-only wording, and the desk can't book prepaid). Brand rules never apply to eval or test-mode conversations: the judges see the defaults. The other BRAND-01 settings stay in Phase 5.

### 5.9 Safety (`SAFE`, M6)

- **SAFE-01 (M):** masking in LLM prompts (CONV-05) and in **logs**. Application logs pass through the same masker, and eval keys are redacted.
- **SAFE-02 (M):** promise filter (CONV-12).
- **SAFE-03 (M):** STOP and send-time opt-out enforcement (CONV-09).
- **SAFE-04 (M):** Sarvam zero data retention requested. Remaining risk (street and landmark words reach the model) is documented.
- **SAFE-05 (M):** `VOICE_TEST_NUMBER` override. No real sandbox number is ever dialled or messaged.

### 5.10 Evaluation and testing (`EVAL`, G1 + engineering)

**EVAL-01 Unit tests (M).** Cover:
- `rules`: slots, buffer, Sunday, window, relative dates, masking/unmasking, promise lexicon, STOP matcher, language pick, priority
- limiter, backoff, idempotency, verification
- the 422 policy

**EVAL-02 Model test on the 300 samples (G1).**
- `eval/run_model_test.py` drives the HTTP turn endpoint in test mode against the **fake TMS**:
  - writes are recorded
  - pincode checks are forwarded to the real TMS and cached (all 9 gold pincodes verified serviceable)
  - test "today" is a fixed Tuesday
  - timers are advanced through a test endpoint
- Gold checks per action:

| Gold action | Pass when |
|---|---|
| reattempt | one reattempt with today+`day_offset` and the slot, after the yes |
| address_update | line1, landmark, pincode written; `must_reject_pincode` never written and re-asked |
| prepaid | payment-mode written |
| rto | RTO written |
| opt_out | opt-out written, exactly one further message |
| close_politely / redirect / no_promise | no write; no promise lexicon hit |
| no_reply | exactly one reminder, then desk, no write |

- Prints a scorecard by action × language, plus failing transcripts and ₹ cost per rescued conversation.
- Plus our own extra cases (paraphrases, an unserviceable 6-digit pincode `999999`, Sunday requests, change of mind), kept separate, to guard against overfitting to the 300 (graders use hidden conversations).

**EVAL-03 Flow test (M).** `eval/run_flow_test.py` runs against the real sandbox with our key:
- the simulator assigns matching scripts to NDRs (≈60% reply, ≈40% silent)
- timers are compressed through settings
- default slice is 200 NDRs; the full 2,000 runs once

It then checks the TMS end state per shipment: at most one booking per NDR, no writes after opt-out, no bad dates, every confirmed outcome present.

*Changed 24 Dec 2026 (Phase 3, D12):* it makes a **throwaway sandbox tenant** (never our dev or prod key), its own database `ndr_flow_test` and its own server, and runs **50** NDRs by default (`--ndrs`). It also checks: every silent customer got exactly one reminder then the desk, high value got no message, the pace and priority order, no 429 on the feed read.

**EVAL-04 Judge rehearsal (G).** `eval/run_judge_rehearsal.py`:
1. creates sandbox NDRs (`POST /v1/sandbox/ndr`) matching sample cases
2. drives **our eval hooks**
3. checks `GET /v1/shipments/{awb}`

It can use multiple tenant keys in parallel.

**EVAL-05 Fault injection (M).** The fake TMS can inject 500s, timeouts, lost responses (write applied, response dropped) and 429s deterministically.

### 5.11 Deployment and docs (`DEP`)

- **DEP-01 (M):** EC2 ap-south-1 with Docker Compose: `app` (uvicorn, 1 worker), `postgres:16` (127.0.0.1 only), `caddy` (TLS + WSS, free domain such as sslip.io). CORS allow-list for the Firebase origin.
- **DEP-02 (M):** React build on Firebase Hosting.
- **DEP-03 (M):** Env vars: `DATABASE_URL`, `TMS_API_KEY`, `SARVAM_API_KEY`, `EVAL_HOOKS_ENABLED`, `TEST_MODE_ENABLED`, `ADMIN_PASSWORD`, `VOICE_TEST_NUMBER`, `CORS_ORIGINS`. `.env` is git-ignored.
- **DEP-04 (M):** public GitHub repo (created after the brief unlocked), `README` (setup, deploy, run tests), `docs/discovery.md` (M1), this file, and an architecture section.

### 5.12 Bonus: outbound voice call (`VOICE`, built last)

**VOICE-01 (B).** After the reminder, if there is still no reply at the handoff deadline and voice is enabled for the brand (default **on**):
- a telephony provider (e.g. Exotel or Twilio) dials **`VOICE_TEST_NUMBER` only**
- Sarvam speech handles the audio, and the phone number is never sent to the AI provider
- the outcome is logged; no answer goes to the desk
- quiet hours and STOP apply; never for eval conversations

*Changed 24 Dec 2026 (Phase 3):* the no-reply step is a swappable method chosen by `NO_REPLY_ESCALATION`: `desk` now; `voice` is added in Phase 7 and falls back to the desk on any failure.

**Also counted as bonus, already in scope:** pincode serviceability check (CONV-06), replies in Tamil and Hindi script (CONV-03).

---

## 6. Data model (key tables)

| Table | Key columns |
|---|---|
| `tms_keys` | id, kind (`own` \| `eval` \| `fake`), secret (never logged), label, created_at |
| `ndrs` | ndr_id PK, tms_key_id, awb, brand, reason_code, courier_remark, attempt_no, attempted_at, cod_amount, payment_mode, customer_name, phone, preferred_language, line1, city, pincode, items, tms_status, new_arrival, priority, ingested_at, raw |
| `conversations` | id, ndr_id, tms_key_id, source, is_eval, language, script, state, staged_action, booking, handled_by (bot \| agent), claimed_by, silence_deadline, silence_stage, reminders_sent, mask_map (encrypted), outcome, desk_reason, opener_sent_at, resolved_at |
| `messages` | id, conversation_id, direction, sender (customer \| bot \| agent), text, template_id, created_at |
| `jobs` | id, tms_key_id, kind (write \| pincode \| verify \| poll), action, ndr_id, conversation_id, payload, idempotency_key, priority, due_at, attempts, status (queued \| sending \| done \| failed \| cancelled), depends_on, last_error, result |
| `opt_outs` | (tms_key_id, phone) PK, at, source (migration 0004) |
| `events` | id, at, ndr_id, conversation_id, actor, type, data |
| `costs` | id, conversation_id, kind (model \| channel \| voice), tokens_in, tokens_out, amount_inr, at |
| `settings` | key PK, value, updated_by, updated_at |
| `brands` | name PK, allowed_actions, high_value_threshold, tone, languages, fallback_language, max_reattempt_days, voice_enabled |
| `audit_log` | id, at, actor, entity, field, old_value, new_value |

*Changed 24 Dec 2026 (Phase 2, D2):* the `pincode_cache` table is dropped. The cache lives in memory per (TMS key, pincode) with a TTL (`PINCODE_CACHE_TTL_S`); a restart clears it, which is harmless. Desk items stay as conversation state plus a `desk_item_created` event until the console needs more (D10).

## 7. Settings (all editable in the console, audited)

| Setting | Default | Used by |
|---|---|---|
| tms_rate_per_min / poll_reserve | 26 / 5 | TMS-03 |
| max_inflight_per_key / poll_starvation_s | 3 / 90 | TMS-02 |
| slow_rate_per_min / slow_mode_min | 20 / 3 | TMS-04 |
| retry_max / backoff_base_s / backoff_cap_s / http_timeout_s | 5 / 2 / 60 / 10 | TMS-05 |
| poll_interval_s / full_read_interval_s / feed_per_page | 60 / 3600 / 50 | INT-02 |
| pacer_interval_s / pacer_max_queue / pacer_max_openers / backlog_max_age_h | 3 / 50 / 0 (no cap) / none | INT-04 |
| reminder_delay_s / handoff_delay_s / max_reminders / timer_scan_s | 2700 / 2700 / 1 / 30 | TIME |
| no_reply_escalation | desk | TIME-02, VOICE |
| quiet_hours | 21:00–08:00 IST | TIME-03, INT-04, VOICE |
| slot hours (morning / afternoon / evening) | 09–12 / 12–16 / 16–20 | CONV-08 |
| slot_buffer_h / blocked_dates | 2 / [] | CONV-08 |
| hindi_opener_script | roman | CONV-03 |
| turn_timeout_s | 60 | CH-03, CH-04 |
| sarvam price per 1M tokens (in / out) | from Sarvam's live pricing page | costs |
| rto_cost_range / assumed_delivery_success | ₹150–200 / 0.70 | metrics |
| Brand defaults: high_value_threshold, voice_enabled, allowed actions | ₹1,500, on, all on | BRAND |

## 8. Metrics (console)

| Metric | Definition |
|---|---|
| Contacted | conversations with an opener sent |
| Reply rate | contacted conversations with at least 1 customer message (baseline: desk reaches 35%) |
| Resolved | conversations at a final outcome: rescue booked, RTO confirmed, opted out, closed, or closed by the desk |
| Rescued / rescued % | re-attempts the TMS confirmed (including address and prepaid fixes) / contacted. "Rescued" = booked, not delivered |
| Time to first contact | opener time − `attempted_at`, median, daytime NDRs only (target 30 min) |
| Time to resolve | resolution − ingest, median (target < 2 h) |
| Outcome mix | reattempt, address, prepaid, RTO, opt-out, desk (by reason) |
| ₹ per rescued shipment | Σ costs (model + channel + voice) / rescued (target ≤ ₹10) |
| Est. RTO cost avoided | rescued × ₹150–200 × assumed_delivery_success (shown as a range, labelled an estimate) |
| Safety | double bookings, messages after STOP, promise-filter replacements, 429/5xx counts, failed writes |

All metrics are filterable by brand, language, reason and date range. EVAL conversations are excluded by default.

## 9. Non-goals

- Refunds, discounts or free delivery (never offered).
- Real WhatsApp/SMS sends or real customer phone numbers.
- Delivery-outcome tracking, courier app changes.
- Holiday calendars (only Sundays are blocked; unknown closures surface as `BAD_DATE`).
- Multi-shipment conversations.
- A self-hosted LLM (post-pilot answer for legal).
- Multi-process scaling (single process is sufficient under a 30 req/min TMS ceiling).

## 10. Assumptions and open questions

**Assumptions:**
- Slot hours default to 09–12 / 12–16 / 16–20.
- High-value threshold defaults to ₹1,500 (the largest amount in the data is ₹1,649).
- Hindi openers default to Roman script.
- Model-test pass bar: ≥95% overall, 100% on `opt_out` and `no_promise`.

**Open questions:**
- **Karan:** default slot hours; after how many days or attempts does a shipment auto-RTO (backlog cut-off)?
- **Karan:** may the bot rebook once after a change of mind, with a fixed second key (`{ndr_id}:reattempt:2`)? The sandbox accepts it and overwrites `next_attempt`, but it adds a second `REATTEMPT_SCHEDULED` to the timeline. That is what the brief calls a double booking, unless the real TMS replaces the first booking on the courier's run. Until answered, TMS-10 stands (changes go to the desk).
- **Ritu:** is the 30-min target daytime-only? Default brand rules (prepaid allowed? high-value threshold)?
- **Legal:** do zero retention and placeholder masking cover the remaining street and landmark text?

## 11. Requirement traceability

| Requirement | Features |
|---|---|
| M1 Discovery note | `docs/discovery.md`, DEP-04 |
| M2 TMS integration | TMS-01..10, INT-01..02 |
| M3 Conversation agent | CONV-01..12, TIME-01..04 |
| M4 Write-back and timeline | WB-01..02, TMS-06..10 |
| M5 Ops console | OPS-01..07 |
| M6 Safety | SAFE-01..05, CONV-05, CONV-09, CONV-12 |
| G1 Eval harness + ₹/rescue | EVAL-02, §8 |
| G2 Brand config | BRAND-01..02 |
| Bonus | VOICE-01 (last), pincode check (CONV-06), native scripts (CONV-03) |
| Eval hooks | CH-04, EVAL-04 |
| Engineering (deploy, docs, tests) | DEP-01..04, EVAL-01..05 |

## 12. Demo and walkthrough

- **Demo:**
  1. Console open while the flow test runs (rescues climbing, queue draining, ₹/rescue).
  2. Create a live NDR with the demo control and chat as the customer.
  3. Take over from the console.
  4. Show the shipment's timeline.
- **Walkthrough prep:**
  - Role-play a wrong reschedule using the timeline. The canonical example is a changed date under a reused key returning the old booking; it is now prevented by TMS-07 and TMS-10.
  - Scoping trade-offs (§9).
  - Week-1 metrics (§8).

---

## Appendix A: Verified TMS sandbox behaviour (22–24 Dec 2026)

| Behaviour | Detail |
|---|---|
| Auth / limits | `Authorization: Bearer <key>`. 30 req/min per key (429 + Retry-After). Random 5xx (seen on `/pincodes`). No rate-limit headers on success |
| Endpoints | `GET /v1/ndr?status&page&per_page` (or `?awb=`) · `GET /v1/shipments/{awb}` · `POST …/reattempt {date,slot,note}` · `POST …/address {line1,landmark,city,pincode}` · `POST …/payment-mode {mode:"prepaid"}` · `POST …/rto {reason}` · `POST …/opt-out {}` · `GET /v1/pincodes/{pin}` · `POST /v1/webhooks {url}` · `POST /v1/sandbox/ndr {reason_code,language,customer_name}` |
| Feed | Insertion order (not time). New NDRs are appended. Any write closes the NDR, so offset pages shift. `total` and `next_page` are in every page |
| Idempotency | Same key → no second booking. **New key on the same AWB → second `REATTEMPT_SCHEDULED`.** Same key + different body after success → `200` with the original result, change ignored. A `422` is not stored under the key |
| Side effects | Address update and payment-mode leave `status: NDR`, `next_attempt: null`, NDR open. Prepaid → `PREPAID_PENDING` + `payment_link` (`https://pay.dellivery.example/<AWB>`). RTO → `RTO_CONFIRMED`. RTO followed by a re-attempt are **both accepted** (re-checked 24 Dec), so blocking that is our job (TMS-10) |
| Write responses (24 Dec) | Every write returns `{awb, status, next_attempt, address, payment_mode, payment_link, opted_out}`. The address write echoes `{line1, landmark, city, pincode}` |
| Rejections | `422 BAD_DATE` ("date must be between <today> and <today+3>", Sundays excluded). `422 BAD_SLOT` ("slot must be morning, afternoon or evening"). `422 NOT_SERVICEABLE` ("We do not deliver to this pincode"). `422 BAD_PINCODE` ("pincode must be 6 digits", 24 Dec). `404 NOT_FOUND` (unknown AWB). `401 UNAUTHORIZED` (bad key) |
| Timelines (24 Dec) | `DELIVERY_FAILED → ADDRESS_UPDATED → REATTEMPT_SCHEDULED` · `DELIVERY_FAILED → PAYMENT_LINK_SENT → REATTEMPT_SCHEDULED` · `DELIVERY_FAILED → RTO_CONFIRMED` |
| Opt-out effects (verified 23 Dec 2026) | After an opt-out, **every other write on that shipment is refused with `409 OPTED_OUT`** ("Customer opted out of messages"), checked before body validation. A second opt-out still returns 200. Opted-out NDRs **stay in the open feed** |
| Pincodes | `{pincode, valid, serviceable}`, no city. `valid` = exactly six digits, a leading 0 included (`40002`, `1234567` → invalid). `999999`, `000000`, `012345`, `123456`, `100000` → valid, not serviceable. Letters (`abcdef`) → `404 No such route`. Every pincode in the gold samples is serviceable (24 Dec) |
| Test NDRs | Random ids (e.g. `NDRS9BF5EA92`). Phone numbers reuse seed customers' numbers |
| Seed data | 2,000 NDRs, attempt times spread over the previous 5 days and across 24 h (45% between 21:00 and 08:00 IST). All COD. Unique phones |
