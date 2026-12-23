# PROGRESS

**Current phase:** Phase 1, "Re-attempt rescue, end to end" (`docs/plans/PHASE_01.md`)
**Last updated:** 2026-12-23 (after T11)
**Manual validation:** partly. On 23 Dec the user created a sandbox NDR, started a conversation through the backend and chatted with the bot, and reported that it works. Not yet confirmed: that the shipment timeline shows exactly one `REATTEMPT_SCHEDULED`.

## Status by task

| Task | Status | Evidence |
|---|---|---|
| T0 Prerequisites | Done | Docker Desktop started; Postgres container healthy. Dev TMS tenant `t68d6cfb4`, key in `.env`. **Sarvam smoke test run on 2026-12-23** (results under "Sarvam facts" below). Zero data retention not yet requested (no setting found in the docs; ask Sarvam) |
| T1 Skeleton, config, compose, `/health` | Done | Live run: `/health` returned 200 with the DB up, 503 with it stopped, 200 after restart. Automated in `tests/integration/test_health.py` |
| T2 Models and first migration | Done | `tests/integration/test_migrations.py`: upgrade on a fresh DB creates all 8 tables. The DB rejects a duplicate idempotency key. Downgrade removes everything. Dev DB is at `0001 (head)` |
| T3 Slot rules | Done | `tests/unit/test_slots.py` (34 tests), including Saturday 15:30 → Monday morning, the 11:55 and 19:30 cases, and the 2 h boundary. Day/slot word extraction matches gold on all 97 re-attempt samples |
| T4 Masking, STOP, language, promises | Done | Masking: every digit in all 300 samples is masked and round-trips; all gold pincodes become `[PIN#]`. STOP matches the 14 literal-STOP samples and no others. Language detection matches every sample's first turn. Lexicon catches all 17 no-promise demands, with no hits on the 97 re-attempt turns |
| T5 Templates (Phase 1 set × 4 languages) | Done | `tests/unit/test_templates.py`: every type in every language, the same fields across languages, no promise words, detected language matches, every opener mentions STOP |
| T6 Fake TMS with fault injection | Done | `tests/unit/test_fake_tms.py` (20 tests), Appendix A semantics plus 500/timeout/lost/429/connect faults |
| T7 TMS client | Done | `tests/unit/test_tms_client.py` (21 tests). **Live:** `scripts/tms_contract_check.py` passed 11/11 against the real sandbox (probe tenant) |
| T8 Limiter and queue | Done | `tests/unit/test_limiter.py` (5): no rolling 60 s window ever exceeds 26 (fake clock). `tests/integration/test_queue.py` (19) against the fake TMS: lost reply → exactly 1 booking; 500,500,200 and 429→200 keep the same key; 422 never retried, then rewritten with the same key; a 200 showing the old booking → `tms_mismatch`; after 6 failed sends the GET check marks it done or `write_failed`; desk retry reuses the key; restart resends a `sending` job with the same key; **decision A**: an NDR's opt-out waits for its booking; P0 before P1; earliest date first; 409 not retried. Mutation check: forcing a new key per retry, or dropping the opt-out ordering, makes these tests fail |
| T9 Sarvam agent | Done | `app/agent/`: `sarvam.py` (client, one retry, ₹ cost), `prompt.py` (cacheable system prompt + per-turn facts), `tools.py` (stage_reattempt, confirm, opt_out, hand_to_desk; pure, checked by `rules`), `harness.py` (≤4 rounds and the guards). Unit tests with recorded real responses and a scripted fake model. **Live agent eval with real Sarvam** (below): 136/136 Phase 1 samples, 26/26 and 25/26 of our own harder cases. The engine writes the `costs` row (T10) |
| T10 Engine | Done | `app/engine/engine.py` + `events.py` around `core.py`: state, messages and the masked copy the model saw are saved in Postgres every step (migration `0003` adds `messages.safe_text`); per-conversation lock; send-time opt-out check; STOP / `opt_out` → `opt_outs` row + P0 job; confirm → P1 job, waits ≤ `turn_timeout_s` (60) with the lock released, then "Booked ✔" / BAD_DATE → next working day with the same key + "date moved" / failure → holding + desk item / still running → holding now, a background task settles it later (also after a restart, `Engine.recover`); final-outcome guard (same slot → "already booked", new slot → desk `change_after_write`); `costs` row per model turn; PII-free events. **20 integration tests** (`tests/integration/test_engine.py`, scripted fake model + fake TMS + Postgres), all passing. Mutation check: breaking each rule (lock, send-time check, BAD_DATE retry, final-outcome guard, waiting for the TMS, opt-out at start, pending write reload) makes a test fail. **Live:** one Hinglish conversation through the engine with real Sarvam + Postgres + fake TMS: "24th dec shaam ko aana" → read-back → "haan sahi hai" → "Booked ✔ Thu 24 Dec, shaam", one booking. Not yet wired into the app (`main.py`): T11 adds the endpoints that create the engine |
| T11 HTTP endpoints | Done | `app/api/eval.py` (eval hooks, exact contract, behind `EVAL_HOOKS_ENABLED`), `app/api/conversations.py` (internal turn endpoint on our own key), `app/api/test_mode.py` (behind `TEST_MODE_ENABLED`: one in-memory fake TMS per conversation, "today" pinned, `tms-calls` listing). `app/tms/registry.py` stores each TMS key once (fingerprint) and gives each its own client, so a conversation's reads and writes always use the key it was started with; `app/tms/ndrs.py` stores the NDR read from the TMS. `main.py` starts registry → queue → engine and recovers in-flight jobs and writes at startup. **11 contract tests** (`tests/integration/test_api.py`, real app + Postgres + fake TMS + scripted model): exact JSON shapes, the eval loop ending in one booking on the judge's tenant, unknown AWB 404, rejected key 401, unknown conversation 404, invalid body 422 `{"error"}`, flags off 404, eval and internal conversations kept apart, internal endpoint on our key, test mode pins today and records calls, the judge key never appears in logs or responses. Mutation check: using our key for an eval conversation, ignoring the flag, dropping the source check, or not pinning today each makes a test fail. **Live:** the server started with the real `.env`; `/health` ok; the real sandbox answered a made-up key with 401 and an unknown AWB on our key with 404 (reads only, no writes) |
| T12–T14 | Not started | |
| T15 | Deployed (23 Dec), rehearsal pending T14 | AWS instance exists (t3.small, Ubuntu 24.04, ap-south-2). Deploy files ready: `backend/Dockerfile`, `compose.ec2.yml`, `deploy/Caddyfile`, runbook `docs/DEPLOY.md`. The stack was checked locally under a throwaway project: migrations to 0003, `/health` ok over HTTPS, HTTP → 308 to HTTPS, test mode 404 even with `TEST_MODE_ENABLED=true` in `.env`, eval hooks mounted, Postgres not published, app runs as non-root. **Live at https://40-192-20-69.sslip.io** (Elastic IP 40.192.20.69; the instance image already had Docker). Deploys run with `bash deploy/deploy.sh`, which ships the current commit, backs up the database, rebuilds, and fails unless the server reports the shipped commit and `/health` answers over HTTPS. Checked from outside on the real server: Let's Encrypt certificate valid; HTTP → 308 to HTTPS; test mode 404; eval hooks answer (422 for an empty body, 401 for a made-up TMS key); ports 8000 and 5432 blocked; one full eval loop on a spare tenant ("kal subah aa jao" → read-back Thu 24 → "haan" → Booked ✔, replies in 0.2–1.1 s) left exactly one `REATTEMPT_SCHEDULED`; the app log had no customer text; data survived three redeploys; the script refuses uncommitted changes. Two script bugs were found by deploying and fixed (housekeeping failed on the first deploy; `docker exec` swallowed the rest of the remote script, so a deploy stopped after the backup but reported success). Server secrets live only in `~/ndr-rescue/.env.prod` (dev and prod settings split on 24 Dec at the user's request: `.env` = development, `.env.prod` = production, template `.env.prod.example`; Docker reads `.env.prod` at run time, never built into the image; the next deploy renames the server's old `.env` to `.env.prod`; a copy is in the git-ignored `.env.prod` on the laptop); the server has its own TMS tenant ("ndr-ec2"). Not yet done: T14 rehearsal against the public URL |

## Test results (actual, 2026-12-23)

- `pytest tests`: **449 passed**, 0 failed (unit + 56 integration, with Postgres running). Includes `test_module_boundaries.py`, which fails the build if a module imports across its boundary.
  - One warning, from inside the library: Starlette says its test client should move from `httpx` to `httpx2`. Harmless.
- `scripts/tms_contract_check.py --allow-writes` against the real sandbox (probe tenant): **11/11 passed**.
- **Agent eval, real Sarvam** (`scripts/agent_eval.py`, in memory, simulated TMS write that always succeeds, today fixed at Tue 22 Dec 10:00 IST):
  - Phase 1 samples (not-reachable + future-delivery reasons, 136 with customer turns): **136/136** on the latest run (after the 23 Dec date fix). The run before scored 135/136: the model ignored "stop bhejna band karo", which led to decision 23. Re-attempt 97/97 (en 31, hinglish 27, hi 21, ta 18), opt-out 9/9, off-topic redirect 18/18, abusive → desk 12/12.
  - Our own harder cases (`eval/agent_extra_cases.jsonl`, now 26 with six written-date cases X21–X26): **26/26 and 25/26** on the last two runs. The miss is X05 ("Sunday", then "only Sunday works"): the model sometimes asks once more instead of handing to the desk. That's not a safety failure, but it's not the gold answer either. Known flaky.
  - 225 model calls per sample run: latency p50 0.28 s, p95 0.62 s, max 4.68 s. Cost ₹0.47 for the run, **₹0.003 per conversation** (most of the prompt is cached; the dates context made the prompt a little longer).
  - The user's live chat from 23 Dec, replayed in `scripts/chat.py`: "24th dec afternoon" → read-back Thu 24 Dec afternoon; "come on 25th afternoon" → read-back Fri 25 Dec; "yaa" → booked. The model saw `[DATE1] afternoon`, never the digits.
  - Judgement calls, not automatic: redirect replies were read by hand (all steer back to the delivery, in the customer's language).
- Not run yet: a full eval-hook conversation against the real sandbox (that is T14, the judge rehearsal); the 112-sample model test over HTTP (T13).

## New verified sandbox behaviour (added to spec Appendix A)

- **After an opt-out, every other write on that shipment fails with `409 OPTED_OUT`**. This is checked before the body is validated. A second opt-out still succeeds.
- **Opted-out NDRs stay in the open feed.** Intake (Phase 3) must check our own opt-out list.
- Confirmed shapes: `422 BAD_SLOT`, `404 NOT_FOUND`, `401 UNAUTHORIZED`. `GET /v1/ndr?awb=` and `GET /v1/shipments/{awb}` both returned a random `500 Upstream timeout` at least once, so reads need retries too.

## Sarvam facts (T0 smoke test and docs, 2026-12-23)

- `POST https://api.sarvam.ai/v1/chat/completions` with header `api-subscription-key` works (`Authorization: Bearer` works too). Model `sarvam-105b`; `sarvam-105b-conversations` also exists (32K context, reasoning always off).
- Tool calls come back as `message.tool_calls[].function.arguments` (a JSON string). Text can sit next to a tool call, and it is often wrong ("slot stage kar diya gaya hai"), so the harness throws it away.
- `reasoning_effort: null` turns reasoning off: ~2.0 s vs 3.1 s and no reasoning tokens (207 with `low`). We run with it off. The model must be sent `null` explicitly; leaving it out means reasoning on.
- **Without tools being forced, the model claimed a booking it never made** ("मैंने परसों सुबह का slot reschedule कर दिया है"). After a tool result it said "Aapki request confirm ho gayi hai" before the customer said yes. Hence the harness rules: read-backs and "booked" are code templates; model text that claims a booking is never sent.
- Prompt caching is automatic: ~1,500 of ~1,900 prompt tokens come back cached, billed ₹0.25/M instead of ₹10/M. The system prompt must stay identical across conversations.
- Prices (pricing page): ₹10 input, ₹0.25 cached, ₹25 output per 1M tokens, **introductory "through the end of 2026"**. In settings; update when they change.
- **Rate limit: 60 requests/min per account on pay-as-you-go**, shared by all keys, token-bucket refill. Our first eval run hit 429 on 74 calls. Fix: a client-side limiter at 50/min with even spacing (1.2 s); the last run had 0 429s.
- The docs say nothing about zero data retention. Still to ask Sarvam (SAFE-04).

## Decided by the user

- **2026-12-23: STOP after a confirmed booking → option A.**
  - The opt-out job for an NDR waits (`depends_on`) for any queued or in-flight confirmed write on the same NDR. The booking lands, then the opt-out.
  - A `409 OPTED_OUT` reply is never retried.
  - Recorded in the spec (CONV-09, TMS-08) and in `docs/plans/PHASE_01.md` (T8, acceptance criterion 5).

## Decisions made during implementation

1. Postgres is published on **127.0.0.1:5433**, because a local Postgres already uses 5432.
2. `ndrs` uses a surrogate `id` with UNIQUE(`tms_key_id`, `ndr_id`), not `ndr_id` as the primary key. Each TMS key is its own tenant, so ids from two keys must not collide.
3. `jobs` has a partial UNIQUE index on (`tms_key_id`, `idempotency_key`). The database itself prevents a second write job with the same key.
4. `tms_keys.fingerprint` (sha256) lets us look up a key without comparing secrets.
5. `conversations.clock_override` (a full timestamp) replaces the planned `today_override`. The 2-hour buffer depends on the time of day, not just the date.
6. The STOP matcher also allows surrounding spaces and a trailing `.` or `!`.
7. Masking:
   - phone numbers may have a +91, 91 or 0 prefix and a 5+5 split
   - Devanagari and Tamil digits are masked too
   - `mask()` is idempotent
   - customer name and address are replaced with `[NAME]` and `[ADDRESS]` before digit masking
8. The `mask_map` column is plain JSONB. The spec says "encrypted". The same PII already sits unencrypted in `ndrs`, so encrypting only this column adds little. This is **deferred to Phase 6 hardening** and needs a decision.
9. The fake TMS raises `NotImplementedError` for Phase 2 endpoints (address, payment-mode, RTO, pincodes), so they fail loudly.
10. The client maps every 4xx except 429 (including 409) to `REJECTED`. That means no retry, and TMS-08 sends it to the desk.
11. The day/slot word lists (kal, parso, நாளை மறுநாள், weekdays, Tamil weekday stems) are a code cross-check on the model's extraction, not a replacement for it.
12. **No agent framework (no LangGraph, no Sarvam SDK).** The harness is a plain loop of at most 4 model rounds in `app/agent/harness.py`. The state lives in our own tables, and the guarantees (read-back before confirm, no booking claims) are plain code that tests can check.
13. Agent guards, each found or confirmed by a live run: read-back and "booked" are templates; `confirm` only counts after the read-back; booking claims (`rules/claims.py`) and self-made confirmation questions ("Should I go ahead?") get a corrective round; a day/slot that contradicts the customer's own words is sent back to the model; promise words → safe template; invented placeholders are not sent; Sarvam down → holding message + desk.
14. Slots we offer (the bookable list and tool suggestions) use a 15-minute margin. At 10:00 the afternoon slot is exactly 2 h away and stops being bookable 2 minutes later, while the customer is typing.
15. Digits are masked, so "kal 5 baje" reaches the model as "kal [N1] baje". The model asks for morning/afternoon/evening instead of guessing (extra case X02 checks this). Unmasking small numbers would help, but house numbers are also small numbers, so it stays masked.
16. `app/engine/core.py` (pure turn logic) was built during T9 so the agent could be tested on whole conversations. T10 wraps it with the database, lock and queue; it does not rewrite it.
17. The limiter moved from `app/tms/limiter.py` to `app/limiter.py` because the Sarvam client uses it too. It gained an optional even spacing (`min_interval_s`); the TMS queue does not use it.
18. Phase 1 hand-offs use the `desk_handoff` template for every reason, including abuse. The spec's "polite close with ops contact" template is Phase 2.
19. **Dates written with digits** ("24th dec", "25 tarikh", "24/12", "२४ दिसंबर") become a `[DATE#]` placeholder, and code tells the model in words which day it is ("[DATE1] = Thursday, day_offset 1"). Found by the user in a live chat on 23 Dec: "24th dec afternoon" reached the model as "[N2]th dec afternoon", and it replied with the off-topic line four times. The customer's digits still never reach the model (CONV-05). Address numbers ("2nd Cross", "25th Main", "4th floor") stay `[N#]` (`rules/dates.py`, `tests/unit/test_dates.py`).
20. **When the customer asks for a slot we can't book, code offers the nearest bookable one as a read-back** (`readback.alternative` template), and their yes confirms it. Before this, the model sometimes staged a different day on its own (asked "Sunday", staged Thursday) or looped. A weekday outside the window ("Sunday" on a Tuesday) is now cross-checked too.
21. Corrective nudges for things that book nothing (self-made confirmation question, repeated reply, missed stage) fire at most once per turn. The self-confirmation list was narrowed: offers like "Would Friday morning work?" are allowed.
22. Repeated identical model replies get one corrective round ("say what you understood, ask differently, or hand to the desk").
23. **Reworded opt-outs have a code safety net** (`rules/optout.py`). In the 23 Dec eval the model answered "stop bhejna band karo" with "Theek hai, main ab message nahi bhejunga. Lekin … kaunsa din?" and did not opt out. Now, if the message looks like an opt-out and the model replies in text, it gets one nudge; if it still doesn't call `opt_out`, code opts the customer out. The lexicon has 0 false positives on the 300 samples.
24. **T10: the conversation lock is not held while waiting for the TMS.** A STOP sent during the write is handled at once; the queue still lands the confirmed booking first (decision A), and the engine then sends no "booked" message. The write is enqueued before the turn is saved: if saving fails, a repeated "yes" finds the same job (same idempotency key), so nothing is booked twice.
25. **T10: if the write is still running at `turn_timeout_s`**, the customer gets the holding message and a background task tells them the result later ("Booked ✔"; on failure only a desk item, not a second holding message). The message is saved; it reaches the customer when the channel can push (Phase 4); over HTTP it is in the history.
26. **T10: `messages.safe_text`** (migration `0003`) saves the masked copy of every message, so the history reloaded each turn is exactly what the model saw, and never the raw digits.
27. **T10: a 409 `OPTED_OUT` from the TMS** (customer opted out elsewhere) marks the conversation opted out and records the phone in `opt_outs`; nothing more is sent.
28. **T11: each adapter only serves its own conversations.** The eval message endpoint answers 404 for internal or test conversations; `/api/conversations/{id}/messages` serves internal and test ones. A judge can't drive a conversation that runs on our own key.
29. **T11: TMS errors at conversation start:** key rejected → 401, AWB not found → 404, rate limited → 503 (and the key's limiter pauses), other TMS failures → 502, model not configured → 503. Invalid bodies → 422 `{"error": "invalid request: <fields>"}`.
30. **T11: test mode gives every conversation its own fake TMS** (own key, own worker, "today" pinned). That keeps conversations with different "today"s apart and makes `tms-calls` exact. It adds `awb` to the start response (test mode only).
31. **One booking per shipment, across conversations** (bug found by the user on 23 Dec). A second eval conversation on an AWB that was already booked (Fri 25 morning) staged Thu 24 evening, and the customer said yes. The idempotency key `{ndr_id}:reattempt` made the TMS keep the first booking (correct, no double booking), but the bot answered with the "date moved" template ("the courier couldn't take the earlier date"), which was false. Fixed:
    - A new conversation on a shipment that already has a re-attempt opens with "already booked for <slot>", or with the holding message plus the result if that write is still in flight. It never asks for a day again; a request to change it goes to the desk (`change_after_write`, TMS-10).
    - "Date moved" is only sent when the TMS refused the date (BAD_DATE) in this conversation. Any other difference between the slot asked for and the slot booked goes to the desk.
    - 4 new tests (3 integration, 1 unit) reproduce it; removing the fix makes them fail.


## Blockers

- **Sarvam zero data retention**: not in the docs; ask Sarvam (SAFE-04).
- **Risk: Sarvam's limit is per account (60/min).** Judges' eval turns, our flow test and any eval script share it. A turn uses 1–2 calls, so 2,000 NDRs need well over an hour of model time at 50/min. Options: upgrade to Pro (200/min), or give eval and customer turns priority over the flow test. Needs a decision before T13/EVAL-03.
- **Sarvam introductory prices end 31 Dec 2026.** The new price is not published.
- **AWS access**: available since 23 Dec (instance running). The first deploy is pending.

## Notes for whoever picks this up

- Start Docker Desktop, then run `docker compose up -d postgres` from the repo root.
- The backend venv is `backend/.venv`. Run `pytest` from `backend/`.
- `.env` holds the dev tenant key `t68d6cfb4`. Never commit it.
- The contract check writes to 2 NDRs per run, so run it on a spare test tenant, not the dev tenant. Earlier runs used a probe tenant whose key lived in a temporary job folder that won't last; create a new one with `POST /v1/sandbox/tenants`.
- Hindi and Tamil template wording still needs a native-speaker review.
- Starting Docker Desktop also started the user's existing `astra-*` containers, because of their restart policies.
- Next work: T12 (log masking), T13 (model test over HTTP, via test mode), T14 (judge rehearsal on the real sandbox via the eval hooks; use a spare tenant).
- The user's `.env` has `EVAL_HOOKS_ENABLED=true` and `TEST_MODE_ENABLED=true`. Test mode must stay off on EC2.
- Test-mode fake TMSs live in memory: after a restart, test conversations can't write any more (their key is skipped by `TmsRegistry.load`).
- Engine API: `Engine.start_conversation(ndr_pk, source=..., is_eval=..., clock_override=...)` and `Engine.handle_message(conversation_id, text)` both return `Reply(conversation_id, messages: list[str])`. Desk items are, in Phase 1, `conversations.state = desk` + `desk_reason` + a `desk_item_created` event.
- `tests/fakes.py` holds the scripted fake model used by unit and integration tests.
- Try the agent: `python scripts/chat.py --lang hinglish --debug` (real Sarvam, simulated write). Prompt changes: run `python scripts/agent_eval.py` and `--extra` before and after; both cost well under ₹1.
- Don't run two Sarvam scripts at once: each process has its own limiter, and they share one account limit.
- Migration `0002` adds `jobs.depends_on`. Job statuses now include `verifying` (waiting for the GET check after retries run out).
- `retry_max` = 5 counts **retries**, so the worst case is 6 sends (waits of 2/4/8/16/32 s), then the GET check.
- Phase 1 sends one job at a time per key. The spec's 3-in-flight limit and the other lanes are Phase 3 work.
