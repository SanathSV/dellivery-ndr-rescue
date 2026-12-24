# Phase 3 implementation plan: reminders, the no-reply step, feed paging, paced openers (small version)

**Roadmap:** `docs/PHASES.md`, Phase 3 · **Spec:** `PRODUCT_FEATURES.md` · **Builds on:** Phases 1–2 (`docs/plans/PHASE_01.md`, `PHASE_02.md`; results in `PROGRESS.md`; Phase 2 committed as `a8812dd` + `22eed30`)
**Status:** Built and tested 24 Dec 2026 (results in §16); waiting for the user's check by hand and commit. Agreed 24 Dec 2026. The user asked for every timing in seconds in `.env`, and for a way to see and answer paced conversations before the web chat exists (D13–D15). Q1–Q4 (D9–D12) follow the recommendations; the user can still change them before T1.
**Time box:** Fri 25 Dec (`GAME_PLAN.md`). Cut order if behind: see §13.

## 1. Objective

- A customer who goes quiet gets **exactly one reminder**. If they stay quiet, **one swappable "no reply" step** runs: today it hands the case to the desk, later it can place a voice call.
- The NDR feed is **read page by page** (M2 pagination), and new NDRs are picked up within about a minute.
- New NDRs get openers **in priority order, at a safe pace, never at night**.
- **Every timing is in seconds in `.env`**, so a test can run the whole silence flow in under a minute.

## 2. Current repository assessment

Reusable:
- `Engine`: per-conversation lock, send-time opt-out check, desk = state + `desk_reason` + `desk_item_created` event, `start_conversation(ndr_pk, source=...)`.
- Test conversations pin "now" in `conversations.clock_override`, so a time advance is just moving it.
- `TmsClient.list_ndrs(status, page, per_page)`; `upsert_ndr` skips duplicates by (TMS key, `ndr_id`).
- The fake TMS already serves the feed with `total` / `next_page` and closes NDRs on writes, so shifting pages can be reproduced.
- The key's `SlidingWindowLimiter` (26/min) already covers direct reads (NDR lookup, pincode check).

Missing:
- The spec's silence columns (`silence_deadline`, `silence_stage`, `reminders_sent`): no migration yet.
- Reminder messages, a quiet-hours rule, any background loop besides the TMS workers.
- Intake: nothing reads the feed; conversations only start through the eval hook, the internal endpoint or test mode.
- The model test skips the 21 `no_reply` samples.
- No way to see a conversation's messages over HTTP (only the database), so a reminder sent by a timer is invisible in Postman.

Found while reading the code:
- **`confirm` does not re-check that the staged slot is still bookable.** Harmless today (the yes comes within minutes). With reminders a yes can come 90 minutes later, e.g. to "today evening" at 19:30; the TMS checks the date only, not the hour (D4).
- **The internal endpoints (`/api/conversations`) are always mounted, also on the public EC2 URL.** Anyone with an AWB can start a chat on our prod tenant and book re-attempts; the seed AWBs are sequential (`DLVSAMPLE100000`…). A read endpoint would also expose transcripts (D15).

## 3. Requirements covered

| Area | In | Cut (`GAME_PLAN.md` cut list) |
|---|---|---|
| Timers | TIME-01 sliding deadline · TIME-02 one reminder, then the no-reply step · TIME-03 quiet hours · TIME-04 return after a silence handoff · TIME-05 eval conversations | — |
| Intake | INT-01 full read · INT-02 tail poll (+ hourly full re-read) · INT-03 priority · INT-04 pacer (rate, quiet hours, backpressure) · INT-05 high value → desk · INT-06 one open conversation per phone | Webhooks |
| TMS | Feed reads through the key's limiter, after queued writes | TMS-02 P2–P4 lanes, 3 in flight per key, poll starvation guard (polling isn't a job); TMS-03 poll reserve (replaced by D7); TMS-04 slow mode |
| Testing | `no_reply` 21/21 via a test-mode time advance · EVAL-03 flow test, 50 NDRs | 200 / 2,000-NDR flow test |
| Voice | VOICE-01: only the swappable step (§4) | The call itself (Phase 7) |
| Channels | Read endpoints for a conversation (D14), the bridge to Phase 4's web chat | The web chat page (Phase 4) |

## 4. Proposed architecture

```
timer loop (engine/timers.py) ── wakes at the earliest silence_deadline, at most TIMER_SCAN_S apart,
   │                             and when the engine sets an earlier one (poke)
   └─ Engine.on_silence(cid): lock → check again → reminder │ escalation.escalate(case) → apply result
feed reader (intake/feed.py) ── full read at startup, last 2 pages every POLL_INTERVAL_S,
                                full re-read every FULL_READ_INTERVAL_S; through the key's limiter;
                                waits while that key has queued writes
pacer (intake/pacer.py) ── every PACER_INTERVAL_S: the next NDR by priority → Engine.start_conversation(source="pacer")
                            skips: quiet hours · write queue over PACER_MAX_QUEUE · high value (→ desk, no message)
                                   · a phone with an open conversation on the same key · cap PACER_MAX_OPENERS
```

The no-reply step (`app/engine/escalation.py`):

```python
class NoReplyEscalation(Protocol):
    async def escalate(self, case: SilentCase) -> EscalationResult: ...

# SilentCase: conversation id, NDR view (no phone), staged change or None, customer ever replied?, is_eval, now
# EscalationResult: desk_reason ("no_reply" | "went_silent_at:readback" | "went_silent_at:chat") + event data
DeskEscalation      # today, chosen by NO_REPLY_ESCALATION=desk
# VoiceEscalation   # later: call VOICE_TEST_NUMBER; no answer → DeskEscalation
```

The engine applies the result (state, events). These checks run **in the engine, before** `escalate()` is called, so a future voice version can't skip them:
1. lock the conversation, then check the deadline again (a reply may have just arrived)
2. the bot is still waiting on the customer (`active` / `awaiting_confirm`)
3. not opted out, also in another conversation on the same tenant
4. not booked or returned, no write in flight
5. quiet hours for reminders (and later calls); a desk handoff can happen any time
6. never a call for an eval conversation

## 5. Technical decisions

| # | Decision | Why |
|---|---|---|
| D1 | **Every timing in seconds in `.env`** (user requirement): `REMINDER_DELAY_S=2700`, `HANDOFF_DELAY_S=2700`, `MAX_REMINDERS=1`, `TIMER_SCAN_S=30`, `POLL_INTERVAL_S=60`, `FULL_READ_INTERVAL_S=3600`, `PACER_INTERVAL_S=3` (≈20/min). Also `PACER_MAX_QUEUE=50`, `PACER_MAX_OPENERS=0` (0 = no cap), `HIGH_VALUE_THRESHOLD=1500`, `QUIET_HOURS=21:00-08:00` (empty = off), `NO_REPLY_ESCALATION=desk`, `INTAKE_ENABLED=true`, `PACER_ENABLED=false`, `INTERNAL_API_ENABLED=false` | Seconds let the flow test and a Postman demo run the silence flow in under a minute. `TIMER_SCAN_S` is only the longest sleep: the loop wakes at the earliest deadline, so `REMINDER_DELAY_S=10` fires about on time |
| D2 | **The silence deadline slides** (TIME-01): set to now + `REMINDER_DELAY_S` after every turn that leaves the bot waiting for the customer (opener, question, read-back); cleared while a write is in flight, after a final outcome, after STOP, at the desk. A customer reply restarts it (`silence_stage = waiting`). `reminders_sent` is never reset: after one reminder, the next silence goes straight to the no-reply step | Ritu: "One reminder. Then it comes to my team. We don't spam." |
| D3 | **Reminder messages:** one per reason (repeats the ask with the *current* last bookable day), one for a pending read-back, one general; 7 types × 4 languages; no name; the STOP line. A reminder due between 21:00 and 08:00 IST waits until 08:00 (the deadline moves; nothing is sent) | TIME-03. The window moves overnight, so the day in the reminder is computed when it is sent |
| D4 | **Stale read-back:** a reminder due for a read-back whose slot is no longer bookable re-stages the next bookable slot and sends a fresh read-back instead. `confirm` refuses a staged slot that is no longer bookable (the tool tells the model to stage again) | Reminders create long gaps between a read-back and its yes; the TMS would accept "today evening" at 19:30 |
| D5 | The silence handoff sends **no message** to the customer | They are silent; a third message is spam |
| D6 | **The timer never touches test conversations.** `POST /api/test/conversations/{id}/advance {"seconds": N}` moves their clock (and their fake TMS's clock) and runs the same `on_silence` check at once | The 21 `no_reply` samples run in seconds, deterministically |
| D7 | **Feed reads are direct reads through the key's limiter** (like the pincode check, PHASE_02 D3), not jobs, and **wait while that key has queued writes** | "Opt-outs and bookings first" without the P2–P4 lanes |
| D8 | **Pagination with shifting offsets** (Appendix A: any write closes an NDR, so pages shift): skip duplicates by `ndr_id`; the tail poll reads the last 2 pages from the latest `total`; a full re-read every `FULL_READ_INTERVAL_S` catches anything a shift skipped. NDRs first seen after the first full read are `new_arrival` and go first | M2 "pagination" done in a way that can't silently lose NDRs |
| D9 | **Pacer off in production** (`PACER_ENABLED=false`) until Phase 4's web chat gives customers a way to answer; on in the flow test | Otherwise 2,000 openers go nowhere and come back ~90 minutes later as ~1,800 `no_reply` desk items (Q1, recommendation taken) |
| D10 | **Return after handoff (TIME-04) only for silence handoffs** (`no_reply`, `went_silent_at:*`): a reply brings the bot back and the item leaves the desk. Abusive, discount, call-me and other desk cases stay with the desk | Resuming the bot after an abusive close would undo the hand-off (Q2) |
| D11 | **High value (INT-05) applies to the pacer only.** A judge's eval start always gets the bot | 193 of the 2,000 seed NDRs are ≥ ₹1,500; refusing a judge's conversation would fail their test (Q3) |
| D12 | **Flow test on 50 NDRs** now; 200 if Friday leaves time | `GAME_PLAN.md`: "Run 50 to prove it works; say so honestly" (Q4) |
| D13 | Pacer conversations have **source `pacer`** and are answered through the internal message endpoint | Kept apart from eval and Postman conversations in metrics |
| D14 | **Two read endpoints:** `GET /api/conversations?awb=…` (find the conversation for a shipment) and `GET /api/conversations/{id}` (messages, state, desk reason, silence deadline). Postman polls the second to watch the reminder arrive and the case move to the desk; Phase 4's web chat and the flow test's simulator use the same endpoint | A reminder is sent by the timer, not as an answer, so Postman never shows it otherwise |
| D15 | **`INTERNAL_API_ENABLED`** (default **false**) mounts `/api/conversations` (start, message, the two reads). On for the laptop's `.env`, off on EC2 until the Phase 4 console has a login. Test mode keeps its message path working when it is on. The eval hooks are unchanged | Closes the open endpoint on the public URL found in §2 |

## 6. Files to create or modify

**New**
- `backend/alembic/versions/0005_*.py`: silence columns, NDR intake columns
- `backend/app/rules/silence.py`: pure rules: next deadline, quiet-hours shift (IST)
- `backend/app/engine/escalation.py`: `NoReplyEscalation`, `SilentCase`, `EscalationResult`, `DeskEscalation`, factory by setting
- `backend/app/engine/timers.py`: the timer loop
- `backend/app/intake/__init__.py`, `feed.py` (full read, tail poll, re-read), `pacer.py`
- `eval/run_flow_test.py`
- Tests: `tests/unit/test_silence.py`, `test_escalation.py`; `tests/integration/test_timers.py`, `test_feed.py`, `test_pacer.py`; additions to `test_api.py`, `test_templates.py`, `test_agent_playbooks.py` (confirm re-check)

**Modified**
- `backend/app/config.py`, `.env.example`, `.env.prod.example` (D1, D15); the laptop's `.env` gets `INTERNAL_API_ENABLED=true`
- `backend/app/models.py`
- `backend/app/engine/engine.py` (deadlines, `on_silence`, resume after a silence handoff), `core.py` (reminder messages, stale read-back)
- `backend/app/agent/tools.py` (`confirm` re-check)
- `backend/app/templates/messages.py` (reminders)
- `backend/app/api/conversations.py` (read endpoints, source `pacer`), `test_mode.py` (`advance`), `main.py` (flag, loops)
- `backend/app/tms/fake.py` (a clock the advance can move)
- `eval/run_model_test.py` (`no_reply` scoring)
- `backend/tests/unit/test_module_boundaries.py` (rules for `app.intake`, `app.engine.timers`, `app.engine.escalation`)
- `README.md`, `PROGRESS.md`, `PRODUCT_FEATURES.md` (spec changes, end of §7), `GAME_PLAN.md`

## 7. API and data contracts

**Migration 0005**
- `conversations`: `silence_deadline timestamptz NULL`, `silence_stage varchar(10) NULL` (`waiting` | `reminded`), `reminders_sent smallint NOT NULL DEFAULT 0`; partial index on `silence_deadline` where it is not null
- `ndrs`: `new_arrival boolean NOT NULL DEFAULT false`, `last_seen_open_at timestamptz NULL`

**Internal API** (only when `INTERNAL_API_ENABLED=true`)
- `GET /api/conversations?awb=DLV…` → `{"conversations": [{"conversation_id", "source", "state", "created_at"}]}` (our own key's conversations only)
- `GET /api/conversations/{id}` → `{"conversation_id", "awb", "state", "outcome", "desk_reason", "silence_deadline", "reminders_sent", "messages": [{"direction", "text", "template_id", "at"}]}`

**Test mode**
- `POST /api/test/conversations/{id}/advance {"seconds": 1..86400}` → `{"now", "state", "desk_reason", "silence_deadline", "messages": [{"text", "template_id"}]}` (only the messages this advance sent). It fires what is due once; the caller reads `silence_deadline` to know how far to advance next.

**Events** (no PII: template ids and counts only): `reminder_sent {template, stage}`, `reminder_deferred {until}`, `silence_escalated {kind, reason}`, `desk_item_created {reason}`, `resumed_after_handoff`, `read_back_restaged {from, to}`, `feed_page_read {page, total, new}`, `feed_read_done {pages, ndrs, new}`, `opener_paced`, `pacer_paused {why}`, `high_value_to_desk`.

**Spec changes made in T10** (explicit, as `PHASES.md` §8 requires): TIME-01 settings in seconds; TIME-04 limited to silence handoffs (D10); INT-04 `pacer_rate_per_min` becomes `PACER_INTERVAL_S`; INT-05 pacer only (D11); TMS-03 poll reserve replaced by "reads wait for queued writes" (D7); CH-03 internal endpoints behind `INTERNAL_API_ENABLED` with the read endpoints (D14, D15); VOICE-01 behind `NO_REPLY_ESCALATION`.

## 8. Ordered implementation tasks

| Task | What | Verified by |
|---|---|---|
| T1 | Settings (D1, D15), migration `0005`, models | Settings tests; migration up/down on a fresh DB |
| T2 | `rules/silence.py`: next deadline, quiet-hours shift | Unit tests incl. 20:59, 21:00, 07:59, 08:00, `QUIET_HOURS` empty |
| T3 | Reminder messages, 7 types × 4 languages | `test_templates.py` (fields, language, STOP line, no promise words) |
| T4 | Engine: set/clear deadlines; `on_silence` with the §4 checks; `DeskEscalation`; resume after a silence handoff (D10); stale read-back (D4); `confirm` re-check | Integration tests with a fake clock: one reminder then desk; reply in between restarts; STOP / write in flight / booked → nothing; read-back slot passed → re-staged; mutation checks |
| T5 | Timer loop (earliest-deadline wake, poke, overdue after restart), started in `main.py` | Integration: a 2 s deadline fires within ~1 s; a restart picks up an overdue deadline once (no double reminder) |
| T6 | `INTERNAL_API_ENABLED` flag + the two read endpoints (D14, D15); test-mode `advance` (D6); `no_reply` scoring in the model test | API tests (flag off → 404; reads show the reminder); **model test `no_reply` 21/21** (no Sarvam calls: they have no customer turns) |
| T7 | Feed reader: full read, tail poll, hourly re-read, waits for queued writes | Integration with the fake feed (2,000 NDRs, NDRs closed mid-read are found by the re-read). **Live** on a throwaway tenant: every page read, count = `total`, 0 × 429 |
| T8 | Pacer: priority, pace, quiet hours, backpressure, high value → desk, one per phone, cap | Integration with a fake clock: never above the pace; pauses over `PACER_MAX_QUEUE`; no opener at 21:30; high value gets no message |
| T9 | `eval/run_flow_test.py`: 50 NDRs, throwaway tenant, timers in seconds, its own server process on a spare port, simulated customers (≈60% reply with a matching sample's turns, ≈40% silent) | Flow-test report (§11.7) |
| T10 | Docs and spec changes; regression: pytest, model test 279 + 21, rehearsal | Read back; numbers in `PROGRESS.md` |

## 9. Error handling

- Feed read 5xx / timeout: retry with backoff like the start lookup; 429: pause the key's limiter; keep the last good `total`.
- One conversation's timer failing is logged (no PII) and skipped; the loop never dies.
- `escalate()` raising → fall back to `DeskEscalation`.
- The reminder and its stage update are saved in one transaction, so a restart can't send it twice.
- A burst of overdue deadlines after downtime: escalations go through at once; reminders still respect quiet hours.

## 10. Security considerations

- Events and logs carry template ids and counts, never customer text, phone, address or link.
- The pacer never messages a phone that opted out on that tenant; the send-time check also covers reminders.
- No calls for eval conversations (TIME-05); quiet hours for anything proactive.
- `INTERNAL_API_ENABLED` and `TEST_MODE_ENABLED` stay off on EC2 (D15).
- The flow test runs only on a throwaway tenant, never on the dev or prod tenant; its key stays in memory.

## 10a. Testing strategy

- **Unit:** silence rules, quiet hours, reminder templates, escalation selection, `confirm` re-check.
- **Integration** (Postgres + fake TMS + scripted model + fake clock): timers, resume after handoff, stale read-back, feed paging with shifting pages, pacer, API flag and reads, `advance`.
- **Model test** (real Sarvam, test mode): the 21 `no_reply` samples + the 279 as regression.
- **Live:** feed read on a throwaway tenant; flow test (50 NDRs); judge rehearsal regression (20/20).
- **Mutation checks** for the reminder count, the lock re-check, quiet hours and the flag.

## 11. Acceptance criteria

1. Silence: exactly one reminder after `REMINDER_DELAY_S`, then the desk after `HANDOFF_DELAY_S`; a reply in between restarts the clock; nothing is sent after STOP, while a write is in flight, or after a booking or return.
2. No reminder or opener between 21:00 and 08:00 IST; due ones go out at 08:00.
3. A 10 s `REMINDER_DELAY_S` fires within about 1 s of its deadline.
4. Model test: `no_reply` 21/21; the other 279 still pass their gates (≥ 95%, opt-out and no-promise 100%).
5. Feed: the full read covers every page, matches `total`, 0 × 429; an NDR made with `POST /v1/sandbox/ndr` is found within `POLL_INTERVAL_S` and goes first.
6. Pacer: never above its pace; pauses when the key has more than `PACER_MAX_QUEUE` queued writes; high value → desk with no message; one open conversation per phone.
7. Flow test (50): at most one booking per NDR, no write after an opt-out, no bad dates, every confirmed outcome in the TMS, every silent customer got one reminder and then the desk.
8. A read-back confirmed after its slot passed is never written as it is.
9. With `INTERNAL_API_ENABLED=false` every `/api/conversations` path is 404; the eval hooks still work.
10. Phase 1–2 suites green; rehearsal still 20/20.

## 12. Demonstration procedure

1. Laptop `.env`: `REMINDER_DELAY_S=20`, `HANDOFF_DELAY_S=20`, `INTERNAL_API_ENABLED=true`. Start a conversation in Postman, say nothing, call `GET /api/conversations/{id}` every few seconds: the reminder at ~20 s, the desk (`no_reply`) at ~40 s. Then reply: the bot takes over again.
2. Test mode: the same with `advance`, in seconds.
3. Pacer on a throwaway tenant (`PACER_ENABLED=true`, `PACER_MAX_OPENERS=20`): openers in priority order at the set pace; `POST /v1/sandbox/ndr` → the new NDR jumps the queue within a minute.
4. The flow-test report.

## 13. Risks and unresolved decisions

- **Sarvam's 60/min limit is per account:** the flow test's simulated replies must not run while judges are testing. Openers and reminders are templates (no model calls).
- **Single process:** locks and the timer live in memory; one container on EC2, as agreed in Phase 1.
- **A stale stored NDR** (closed by someone else after our last read) could get an opener: low risk on our own tenant, and the hourly re-read narrows it.
- **Time:** one day. Cut in this order: flow-test size → one-per-phone and high value → the hourly re-read. Never cut: reminder + no-reply step, feed paging, `no_reply` 21/21, the internal-API flag.
- Q1–Q4 were decided with the recommendations (D9–D12); the user can change any of them before T1.

## 14. Definition of done

Every acceptance criterion in §11 checked with evidence (automated or live, said which); Phase 1–2 regression green; README (new settings, the read endpoints, `advance`, the flow test), spec changes and `PROGRESS.md` updated; the user has checked it by hand. The user commits; nothing is deployed until they decide.

## 15. Implementation notes (24 Dec 2026, before testing)

Built as planned, with these differences, said here rather than changed silently:
- **Feed events:** one `feed_read_done` per full read (pages, NDRs, new, total, 429s), and per tail poll only when it finds new NDRs, instead of `feed_page_read` per page. ~40 events an hour per key otherwise, with nothing in them the full-read event lacks.
- **`new_arrival`** is set only by tail polls (new NDRs are appended at the end). An NDR a full re-read finds late was skipped by a page shift: backlog, not new (D8 said "after the first full read", which would push shift-skipped backlog ahead of everything).
- **High value:** the pacer calls `Engine.start_at_desk` (a desk conversation with no messages, `desk_item_created {reason: high_value}`), not a separate `high_value_to_desk` event. The desk item counts as the phone's open conversation (INT-06). No `opener_paced` event: `conversation_started` with source `pacer` is the same fact.
- **The read-back reminder** points back to the earlier message ("is the change in our last message correct? Reply yes or no"), not the change again: the change is in the read-back right above it.
- **Read endpoints** also return `reason_code` and `language` (the simulator picks a sample of the same reason and language).
- **`INTAKE_ENABLED` defaults to true**, so starting the laptop server reads the dev tenant's feed (~40 pages, ~1.5 min of the key's 26/min, shared with test-mode pincode checks). Set `INTAKE_ENABLED=false` in `.env` while running the model test.

Tests written (run in §16): `tests/unit/test_silence.py`; additions to `test_templates.py`, `test_engine_core.py`, `tests/integration/test_api.py`, `test_health.py`; new `tests/integration/test_timers.py`, `test_feed.py`, `test_pacer.py`; `eval/run_model_test.py` scores the 21 no-reply samples; `eval/run_flow_test.py`.

## 16. Test results (24 Dec 2026, evening)

| Check | Result | Kind |
|---|---|---|
| pytest, unit + integration | **1023 passed** | automated |
| Migration `0005` | applied to the dev database; downgrade to `0004` and upgrade again clean on `ndr_test` | automated |
| Model test (EVAL-02) | **300/300**: re-attempt 97/97, address 55/55, prepaid 31/31, RTO 26/26, opt-out 15/15, no-promise 17/17, redirect 18/18, polite close 20/20, **no-reply 21/21**; ₹1.38 total, ₹0.0046 per conversation; p95 turn 9.8 s | live Sarvam, fake TMS |
| Judge rehearsal (EVAL-04) | **20/20** on a new sandbox tenant | live Sarvam + real TMS |
| Flow test (EVAL-03), 50 NDRs | **PASS**, all 9 checks: feed 40 pages / 2,000 NDRs / 0 × 429; 29 answered → 29 booked, one re-attempt each, all in the TMS; 21 silent → one reminder each, then `no_reply`, nothing written; 5 high value → desk, no message; min gap between openers 3.05 s; 0 out of priority order. ₹0.23, 398 s | live Sarvam + real TMS, throwaway tenant |
| Feed live (criterion 5) | new tenant: full read 40 pages, 2,000 NDRs = `total`, 0 × 429, ≤ 26/min; an NDR made with `POST /v1/sandbox/ndr` found by the next tail poll as `new_arrival`, and it is the pacer's next NDR although its reason ranks last | live real TMS |

Acceptance (§11): 1, 3, 8, 9 by integration tests; 2 (quiet hours) by integration tests only (not live: it was 18:00); 4, 7, 10 live as above; 5 live; 6: pace and high value live, backpressure and one-per-phone by integration tests.

**Limits of the flow test, said plainly:** priority order means all 50 openers were `FUTURE_DELIVERY_REQUESTED` attempt 2 (270 of the 2,000 are), so it exercised re-attempts only: no address, prepaid, RTO or opt-out in that run ("no write after an opt-out" passed with no opt-outs). Those are covered by the model test (fake TMS) and the rehearsal (real TMS). Quiet hours were off for its server.

**Found and fixed while testing:**
- **Timer gap** (real bug): a deadline that passed between the loop's "due" query and its "next deadline" query was skipped until `TIMER_SCAN_S` (30 s). On Windows a sleep can wake ~15 ms early, so it happened often in the 0.6 s loop test. The next deadline is now measured from the due query's own `now`.
- Test mode showed its clock in UTC; now IST.
- A Phase 1 harness test confirmed a slot outside its own "today" window; the stricter `confirm` (D4) refused it. The test now uses the Saturday of its scenario.
- `app.intake` imported `app.engine` as a package; now `app.engine.events` (module boundary test).
