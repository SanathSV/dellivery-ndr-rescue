# PHASE_01: Re-attempt rescue, end to end

**Roadmap:** `docs/PHASES.md`, Phase 1 (MVP) · **Spec:** `PRODUCT_FEATURES.md`
**Status:** Approved 22 Dec 2026. Not started.

---

## 1. Phase objective

A judge (or our own script) starts a conversation through `POST /api/eval/conversations` for a **CUSTOMER_NOT_REACHABLE** or **FUTURE_DELIVERY_REQUESTED** NDR. The bot:

1. opens in the right language,
2. collects a day and slot,
3. reads it back,
4. on "yes", books **exactly one** correct re-attempt in the real TMS sandbox, even under 500s, lost responses and 429s,
5. replies "Booked ✔" only after the TMS confirms.

STOP works at any point. No customer digits, names, phone numbers or addresses ever reach Sarvam or the logs. Other NDR reasons get a polite handoff (desk item, no write); they are built in Phase 2.

## 2. Current repository assessment

- **Repo contents:** `PRODUCT_FEATURES.md`, `docs/discovery.md`, `docs/PHASES.md`, `data/` (pilot pack), `.claude/skills/`, `.gitignore`. **No application code.** No `CLAUDE.md`, `AGENTS.md`, `GUARDRAILS.md` or `PROGRESS.md`. This phase is greenfield.
- **Local tooling (checked 22 Dec 2026):** Python 3.12.9, pip 24.3, Node 22.17, npm 10.9, Docker 29.2 with Compose v5.0. `psql` and `uv` are not installed; neither is needed (pip + venv; Postgres runs in Docker).
- **Blockers to clear before coding (task T0):**
  1. Docker Desktop is installed but its daemon is **not running**.
  2. A **Sarvam API key** is needed.
  3. A **fresh TMS development key** is needed (`POST /v1/sandbox/tenants`). Do not reuse the earlier probe key; it contains test writes.
  4. **AWS access** for the EC2 deploy task (T15).

## 3. Requirements covered

| Area | Feature IDs (from `PRODUCT_FEATURES.md`) |
|---|---|
| TMS | TMS-01 client · TMS-02 jobs (P0 opt-out, P1 confirmed writes only) · TMS-03 limiter · TMS-04 basic 429 pause · TMS-05 retries + after-failure check · TMS-06 idempotency keys · TMS-07 response checks (re-attempt, opt-out) · TMS-08 `BAD_DATE` → next working day · TMS-10 final-outcome guard |
| Conversation | CONV-01 lock · CONV-02 start · CONV-03 language · CONV-04 templates (2 reasons × 4 languages + fixed messages) · CONV-05 masking · CONV-06 tools `stage_reattempt`, `confirm`, `opt_out`, `hand_to_desk` · CONV-07 read-back/confirm · CONV-08 slot rules · CONV-09 STOP · CONV-12 basic promise filter |
| Write-back | WB-01 · WB-02 event log (data only, no UI) |
| Channels | CH-03 HTTP turn endpoint · CH-04 eval hooks |
| Safety | SAFE-01 log masking · SAFE-03 STOP enforcement |
| Testing | EVAL-01 unit tests · EVAL-02 on the 112 re-attempt + opt-out samples · EVAL-05 fault injection · small judge rehearsal (EVAL-04 preview) |
| Deployment | DEP-01 (backend only) · DEP-03 environment variables · DEP-04 README skeleton |

**Explicitly not in this phase:**
- address, prepaid and RTO flows; pincode checks (Phase 2)
- backlog, polling, pacer, timers, reminders (Phase 3)
- any UI (Phase 4)
- metrics, settings, brands (Phase 5)
- voice (Phase 7)

## 4. Proposed architecture

```
backend/
  requirements.txt            pinned dependencies (see §5)
  alembic.ini, alembic/       migrations (initial schema)
  app/
    main.py                   FastAPI app factory; lifespan starts/stops the TMS worker(s)
    config.py                 env settings (pydantic-settings)
    clock.py                  now_ist(); test mode can pin "today" per conversation
    db.py                     async engine + session factory
    models.py                 ORM: tms_keys, ndrs, conversations, messages, jobs, opt_outs, events, costs
    rules/                    pure functions, no I/O
      slots.py                window, Sunday, buffer, slot hours, relative days, earliest slot, next working day
      masking.py              mask(text, map) / unmask(text, map); typed placeholders [PIN#] [PHONE#] [N#]
      stop.py                 exact-match STOP detector
      language.py             preferred → city map; detect script/language of a customer reply
      promises.py             promise lexicon check (basic, 4 languages)
    templates/messages.py     (message_type, language) → text with {placeholders}
    tms/
      client.py               httpx calls; maps results to ok | rejected(code) | rate_limited(retry_after) | transient
      fake.py                 in-memory TMS mirroring sandbox semantics + fault injection
      limiter.py              sliding 60 s window per key
      queue.py                enqueue/await jobs, worker per key, retries, idempotency, verification
    agent/
      sarvam.py               chat-completions call with tools; token + ₹ cost capture
      prompt.py               system prompt + PII-free NDR facts + valid slots
      tools.py                tool schemas and executors (call rules/engine, never the TMS directly)
    engine/
      engine.py               start_conversation, handle_message, per-conversation locks, STOP guard, staging/confirm
      events.py               append-only event writer
    api/
      eval.py                 /api/eval/... (flag-gated, exact contract)
      conversations.py        /api/conversations (HTTP turn endpoint)
      test_mode.py            /api/test/... (flag-gated)
  tests/
    unit/                     rules, templates, client mapping, limiter
    integration/              queue + fake TMS, engine + fake LLM + fake TMS, API contract
eval/
  run_model_test.py           300-sample runner (Phase 1 subset)
  run_judge_rehearsal.py      sandbox NDR → our eval hooks → check TMS
docker-compose.yml            app + postgres (Caddy added for EC2)
.env.example
README.md
```

**How a turn flows:**

1. Adapter (eval / HTTP)
2. `engine.handle_message` under the conversation lock
3. STOP guard
4. mask
5. Sarvam + tools (≤ 4 rounds)
6. unmask
7. promise filter
8. send-time opt-out check
9. persist messages + events
10. return replies

On confirm, the engine enqueues a P1 job and **awaits** its completion (≤ `turn_timeout_s`) before replying.

## 5. Technical decisions and justification

| Decision | Justification |
|---|---|
| FastAPI + uvicorn, **single process** | Locks, WebSocket registry (Phase 4) and per-key workers live in memory, as agreed. |
| SQLAlchemy 2 (async) + asyncpg + PostgreSQL 16 in Docker | Agreed DB. Async suits I/O-bound waits on Sarvam and the TMS. |
| **Alembic** | The schema grows over 7 phases and the deployed DB must upgrade safely. This is the only "extra" dependency. |
| **httpx** for both the TMS and Sarvam | One HTTP library. Its `MockTransport` covers client tests, so no mocking library is needed. |
| **No Sarvam SDK** | The API is OpenAI-compatible: `POST https://api.sarvam.ai/v1/chat/completions`, header `api-subscription-key`, `tools` + `tool_choice` supported. Plain httpx is enough. |
| IST as a fixed `+05:30` offset | No daylight saving in India; avoids needing the `tzdata` package on Windows. |
| Hand-written sliding-window limiter | About 15 lines. It must be priority- and reserve-aware, which generic limiters aren't. |
| Fake TMS that mirrors the real sandbox | Same key → original result (a changed body is ignored); new key → second booking; a 422 is not stored under the key; `BAD_DATE` window; fault injection. Tests then prove behaviour against the real quirks (spec Appendix A). |
| pydantic-settings; pytest + pytest-asyncio | Standard and minimal. |
| `create`/upgrade via Alembic at container start | One command to bring a fresh or old DB to the current schema. |

## 6. API and data contracts

**Eval hooks.** Exact contract; enabled only when `EVAL_HOOKS_ENABLED=true`, otherwise `404`.

| Method and path | Request | Response |
|---|---|---|
| `POST /api/eval/conversations` | `{"awb": str, "tms_api_key": str}` | `{"conversation_id": str, "messages": [{"text": str}]}` |
| `POST /api/eval/conversations/{id}/messages` | `{"text": str}` | `{"messages": [{"text": str}]}`, returned after the turn is fully acted on, including any TMS write; holding message after 60 s |

**Internal HTTP turn endpoint.** Same engine, always on:
- `POST /api/conversations {"awb"}` → same response shape (uses our own TMS key)
- `POST /api/conversations/{id}/messages {"text"}` → same response shape

**Test mode.** Enabled only when `TEST_MODE_ENABLED=true`:
- `POST /api/test/conversations {"case": {reason_code, language, city, brand, today?}}` → conversation on the fake TMS with "today" pinned (default: a Tuesday)
- `GET /api/test/conversations/{id}/tms-calls` → list of recorded fake-TMS calls

**Model tools.**

| Tool | Arguments | Behaviour |
|---|---|---|
| `stage_reattempt` | `day_offset?: int`, `date?: "YYYY-MM-DD"`, `slot: morning\|afternoon\|evening` | Validated by `rules/slots.py`. If invalid, returns `{ok:false, nearest_valid:{date,slot}}`. Placeholders in args are unmasked by code. |
| `confirm` | — | Executes the staged action only if one exists **and** the last bot message was its read-back. Otherwise returns `{ok:false}`. |
| `opt_out` | — | Same effect as the STOP guard (for reworded opt-outs). |
| `hand_to_desk` | `reason: str` | Creates a desk item, sends the handoff template, ends bot handling. |

**Key tables (Phase 1 subset of spec §6):**

| Table | Phase 1 columns |
|---|---|
| `tms_keys` | id, kind (`own`\|`eval`\|`fake`), secret, label, created_at |
| `ndrs` | ndr_id PK, tms_key_id, awb, brand, reason_code, courier_remark, attempt_no, attempted_at, cod_amount, payment_mode, customer_name, phone, preferred_language, line1, city, pincode, items, raw, ingested_at |
| `conversations` | id, ndr_id, tms_key_id, source (`eval`\|`http`\|`test`), is_eval, language, script, state, staged_action, booking, mask_map, outcome, desk_reason, today_override, created_at, resolved_at |
| `messages` | id, conversation_id, direction, sender, text, template_id, created_at |
| `jobs` | id, tms_key_id, kind, action, ndr_id, conversation_id, payload, idempotency_key, priority, due_at, attempts, status, last_error, result, created_at, updated_at |
| `opt_outs` | phone PK, at, source |
| `events` | id, at, ndr_id, conversation_id, actor, type, data |
| `costs` | id, conversation_id, kind, tokens_in, tokens_out, amount_inr, at |

**Conversation states:** `active → awaiting_confirm → writing → booked | opted_out | desk | closed`
**Idempotency keys:** `"{ndr_id}:reattempt"`, `"{ndr_id}:opt-out"`
**Job status:** `queued → sending` (persisted before the HTTP call) `→ done | failed`

## 7. Ordered implementation tasks

| # | Task | Proven by |
|---|---|---|
| T0 | Start Docker Desktop. Create a dev TMS key. One manual Sarvam call to confirm: auth header, model id (`sarvam-105b` vs `sarvam-105b-conversations`), tool-call response format, `reasoning_effort` to keep latency low | Recorded manual check in `PROGRESS.md` |
| T1 | Scaffold `backend/` (requirements, config, `.env.example`, `docker-compose.yml` with Postgres, `GET /health`) | `GET /health` → 200 locally |
| T2 | ORM models + initial Alembic migration | `alembic upgrade head` on a fresh DB creates all tables |
| T3 | `rules/slots.py` | Unit tests: window today..+3, Sunday excluded, 2 h buffer, slot hours, kal/parso/நாளை offsets, earliest slot, next working day. Edge cases: Saturday→Monday, 11:55→afternoon rejected, 19:30→next morning |
| T4 | `rules/masking.py`, `stop.py`, `language.py`, `promises.py` | Unit tests over **all 300 samples**: masking leaves no digits and round-trips exactly; STOP matches all 15 `opt_out` samples and no others; city→language map correct; script detection (Devanagari/Tamil/Latin) |
| T5 | `templates/messages.py` (Phase 1 set: openers for 2 reasons, read-back, booked, date moved, opt-out confirmation, handoff, holding; × en/hi/hinglish/ta) | Test: every message type exists for every language, and every `{placeholder}` is filled |
| T6 | `tms/fake.py` with fault injection (500, timeout, lost response, 429) | Its own tests reproduce spec Appendix A (same key / new key / changed body / 422 semantics) |
| T7 | `tms/client.py` | httpx `MockTransport` tests: 2xx→ok, 422→rejected(code), 429→rate_limited(retry_after seconds or date), 5xx/timeout/connect→transient |
| T8 | `tms/limiter.py` + `tms/queue.py`: job rows, enqueue + await, worker per key, P0/P1 ordering, `depends_on` so an NDR's opt-out waits for its confirmed write (decision A, 23 Dec; migration 0002 adds the column), 409 `OPTED_OUT` never retried, `sending` before the call, retries (2/4/8/16/32 s + jitter, max 5) with the same key, 429 pause, after-failure check via `GET /shipments/{awb}`, response verification, restart recovery | Integration tests on the fake TMS: **lost response → exactly one booking, job done**; 500,500,200 → one booking; 429 then 200 → identical key; 422 never retried; mismatching 200 → failed + desk item; restart with a `sending` job → resent with the same key; limiter never > 26 in any 60 s window (fake clock) |
| T9 | `agent/sarvam.py`, `prompt.py`, `tools.py`, `harness.py` (the per-turn loop and guards); cost row per call; Sarvam error → one retry → holding template + desk item. **Done 23 Dec**, plus `engine/core.py` (pure turn logic, used by T10) and `scripts/agent_eval.py` | Contract test against a recorded response; manual live smoke test; live agent eval on the samples and `eval/agent_extra_cases.jsonl` |
| T10 | `engine/engine.py` + `events.py` (full turn flow in §4, staging/confirm rule, P1 job + await, "Booked ✔", final-outcome guard, change-after-write → desk, `BAD_DATE` → next working day + notice, other reasons → polite handoff). **Done 23 Dec**, plus migration `0003` (`messages.safe_text`) | Integration tests with a scripted fake LLM + fake TMS: happy path ×4 languages; STOP mid-flow (staged change dropped, nothing sent after the confirmation); `confirm` with nothing staged ignored; change after booking → desk; failed write → holding message + desk item; non-phase-1 reason → handoff, no write |
| T11 | `api/eval.py`, `api/conversations.py`, `api/test_mode.py`; TMS target fixed per conversation; keys never logged. **Done 23 Dec**, plus `tms/registry.py` (key → client) and `tms/ndrs.py` (store the NDR) | TestClient contract tests: exact JSON shapes; 404 when flags are off; unknown AWB → 404 |
| T12 | Logging config with the masker (SAFE-01). **Done 23 Dec**: `app/logs.py` (one filter on every handler, incl. uvicorn; known keys shown as `tms_0ea7…`; SQLAlchemy engine logs pinned to WARNING; `hide_parameters` on the engine) | Test: logs from a full fake conversation contain no customer digits, no names/phones/addresses, no TMS keys |
| T13 | `eval/run_model_test.py`: subset = `reattempt` (97) + `opt_out` (15); scorecard by action × language; ₹ cost per conversation; other actions reported as "not in phase". **Done 23 Dec**: 97/97 and 15/15 (+ `--extras` 30/30), ₹0.0018 per conversation | Real run with real Sarvam; actual numbers recorded in `PROGRESS.md` |
| T14 | `eval/run_judge_rehearsal.py`: create sandbox NDRs (`POST /v1/sandbox/ndr`) for both reasons × 4 languages → drive **local** eval hooks with matching sample turns → `GET /v1/shipments/{awb}`. **Done 23 Dec**: 8/8 on a fresh database (see PROGRESS: every sandbox-made NDR shares one phone) | Real run: every shipment has exactly one correct `REATTEMPT_SCHEDULED` |
| T15 | Deploy backend to EC2 (Compose: app + Postgres on 127.0.0.1 + Caddy TLS, domain via sslip.io), `EVAL_HOOKS_ENABLED=true`, rerun T14 against the public URL. **Deployed 23 Dec**; the rerun against the public URL was skipped at the user's request (one full eval loop on the server had already passed) | Real run against the public URL. **Blocked without AWS access**; if blocked, record it and carry over to Phase 2 start |

## 8. Error handling

| Failure | Behaviour |
|---|---|
| TMS 5xx / timeout / connection error | Retry with the same key (backoff + jitter, max 5) → `GET /shipments/{awb}` compare → done or failed + desk item |
| TMS 429 | Pause the key's queue for `Retry-After` (or 2/4/8… s, cap 60 s), requeue the same job with the same key |
| TMS 422 `BAD_DATE` | Next working-day slot in the window, rewrite with the same key, tell the customer; none left → desk |
| Other TMS 4xx | Desk item with error text, no retry |
| TMS 200 not matching the request | Job failed, desk item `tms_mismatch`, no "booked" message |
| Sarvam timeout / 5xx | One retry → holding template + desk item |
| Invalid tool arguments | Error returned to the model for one repair round → otherwise ask the customer to rephrase |
| Model loops | Max 4 tool rounds per turn |
| Turn exceeds 60 s | Return the holding message; the job continues and its result is recorded |
| Unknown AWB at start | `404 {"error": ...}` |
| Phone already opted out | Conversation recorded, no messages sent (`messages: []`) |
| Oversized input | Truncate customer text at 2,000 chars |
| Any exception mid-turn | Short DB transactions; no partial staged/confirmed state; error event logged |

## 9. Security considerations

- Eval TMS keys are stored per conversation, never logged, and masked anywhere they are displayed.
- Eval and test-mode endpoints are each behind their own env flag. Test mode is never enabled on EC2.
- Secrets live only in `.env` (git-ignored). `.env.example` has no values.
- Postgres is bound to `127.0.0.1` on EC2. Only Caddy (443) is public.
- PII masking applies to Sarvam requests (CONV-05) and to logs (SAFE-01).
- Request body size limits apply. Input is validated with Pydantic models.
- Sarvam zero data retention is requested on the account (manual step, recorded in `PROGRESS.md`).

## 10. Testing strategy

| Level | What | Where it runs |
|---|---|---|
| Unit | rules, templates, client mapping, limiter | `pytest tests/unit` (no network) |
| Integration | queue + fake TMS with fault injection; engine + scripted fake LLM + fake TMS; API contract | `pytest tests/integration` (Postgres in Docker) |
| Model test | 112 samples, real Sarvam, fake TMS | `python eval/run_model_test.py` |
| End to end | judge rehearsal on the real sandbox via our eval hooks | `python eval/run_judge_rehearsal.py --base-url …` (local, then EC2) |

Actual results are recorded in `PROGRESS.md`. Anything not run is reported as not run, never as passed.

## 11. Acceptance criteria

1. Eval hooks match the exact contract and return 404 when the flag is off.
2. For CUSTOMER_NOT_REACHABLE and FUTURE_DELIVERY_REQUESTED in en / hi / hinglish / ta:
   - the opener is in the right language
   - a read-back precedes any write
   - the sandbox shows **exactly one** `REATTEMPT_SCHEDULED` with the requested date and slot
   - "Booked ✔" is returned only after the TMS confirms
3. With injected 500s, lost responses and 429s: still exactly one booking, and an identical Idempotency-Key on every attempt.
4. `BAD_DATE` → booked on the next working day and the customer is told.
5. STOP (even mid-flow) → opt-out written once, exactly one confirmation, nothing sent afterwards. An unconfirmed staged booking is dropped. A booking the customer already confirmed is written **before** the opt-out (decision A), with no "booked" message.
6. No customer digits, names, phone numbers or addresses in any Sarvam request or log line.
7. Model test: ≥ 95% on `reattempt` samples, 100% on `opt_out` samples, with ₹ cost per conversation reported.
8. Other NDR reasons: polite handoff, desk item, no write, no crash.
9. All unit and integration tests pass.
10. If AWS access is available: judge rehearsal passes against the public EC2 URL.

## 12. Demonstration procedure

1. `docker compose up` (app + Postgres), then `alembic upgrade head`.
2. `python eval/run_judge_rehearsal.py --one --language hinglish` creates a sandbox NDR and prints its AWB.
3. Drive it manually with curl: start → "Main ghar pe nahi tha, parso subah theek hai" → read-back → "Haan sahi hai" → "Booked ✔".
4. `GET /v1/shipments/{awb}` on the sandbox shows one `REATTEMPT_SCHEDULED`.
5. Run `pytest tests/integration -k fault` to show the lost-response, 500 and 429 cases ending in one booking.
6. Run `python eval/run_model_test.py` and show the scorecard and ₹ cost.

## 13. Risks and unresolved decisions

| Risk / decision | Mitigation |
|---|---|
| Sarvam tool calling with masked placeholders, and the latency of its default "thinking" mode | T0 smoke test. Set `reasoning_effort` low. Fallback (no requirement change): the model returns structured JSON and code executes the same tools. |
| `sarvam-105b` vs `sarvam-105b-conversations` (dialogue-tuned) | Compare both in T0 and T13; pick on accuracy, then latency. |
| Overfitting to the 300 samples (graders use hidden conversations) | Own extra cases in Phase 2. Prompts never contain sample texts. |
| Docker daemon, Sarvam key, AWS access not yet available | T0 gate. T15 can slip to the start of Phase 2. |
| Eval turn latency (Sarvam + TMS retries inside one HTTP request) | 60 s cap with a holding message. Per-key queues keep grader keys isolated. |

**Rollback:** Phase 1 is new code. Revert the commit, run `alembic downgrade base`, or set `EVAL_HOOKS_ENABLED=false` to take the endpoints offline instantly.

## 14. Definition of done

- All §11 acceptance criteria verified with actual results recorded in `PROGRESS.md`.
- Unit and integration suites green; model-test and rehearsal reports saved.
- `README.md` explains setup, env vars, running locally, running tests and the deploy steps used.
- Known limitations listed (Phase 2+ reasons handed to the desk, no UI, no timers).
- No Phase 2+ features implemented.
- Changes are not committed, pushed or deployed without the user's go-ahead.
