# PHASE_02: Every NDR reason and edge case

**Roadmap:** `docs/PHASES.md`, Phase 2 · **Spec:** `PRODUCT_FEATURES.md` · **Builds on:** Phase 1 (`docs/plans/PHASE_01.md`, results in `PROGRESS.md`)
**Status:** Agreed 24 Dec 2026, with the user's changes (pincode cache with a TTL setting, 600 s in production; fake TMS forwarding pincode reads; desk when a customer insists on an unserviceable pincode; `OPS_CONTACT` in `.env`). **T1–T11 done on 24 Dec** (results in `PROGRESS.md`); T1–T7 committed (`a8812dd`), T8–T11 not yet; not deployed; waiting for the user's manual validation. The `tms_contract_check.py --fake` mode listed under T3 was built in T10, where the live contract check was extended anyway.
**Time box:** T1–T7 on Thu 24 Dec, T8–T11 by Fri 25 Dec noon (`GAME_PLAN.md`). Cut order if behind: see §8.

---

## 1. Phase objective

Every NDR reason gets its own opener in en / hi / hinglish / ta and its own playbook. The bot fixes what it can, reads it back, and writes it to the TMS only after a yes:

| Reason | Playbook | TMS writes |
|---|---|---|
| CUSTOMER_NOT_REACHABLE, FUTURE_DELIVERY_REQUESTED | as in Phase 1 | reattempt |
| **ADDRESS_ISSUE** | collect house/flat no., landmark and pincode → code checks the pincode (format, then the TMS) and asks again if it is wrong → read back address + earliest slot → yes | address, **then** reattempt |
| **COD_NOT_READY** | offer to pay online (or a day they will have cash) → read back → yes → the payment link goes to the customer | payment-mode, **then** reattempt (or reattempt only) |
| **CUSTOMER_REFUSED** | the opener is the one neutral question ("do you still want it?"), never persuade → a refusal goes straight to the return read-back → yes. (All 26 RTO samples are "I never ordered this. Cancel it." then "Yes, correct": a second question would turn that "yes" into the wrong answer.) | rto |
| Any reason | abuse → polite close with the ops contact (desk item, low priority) · off-topic → steer back · discount or refund demand → never promised · out of scope → desk | none |

Client words this phase is built on (kick-off transcript): Karan, "There's a pincode endpoint. Use it before writing the address." Ritu, "If they insist, we mark RTO. Don't fight." Ritu, "Do not, I repeat, do not offer discounts." Fatima, "we need the house number, a landmark and the pincode. The pincode is wrong very often."

## 2. Current repository assessment

Phase 1 is complete (461 tests, model test 142/142, rehearsal 8/8; `PROGRESS.md`). Reused as is:

- `TmsClient` already has `update_address`, `set_payment_mode`, `rto`, `get_pincode`.
- The job queue has idempotency keys, retries, 429 pauses, verification, `depends_on`, the opt-out ordering (decision A) and the idle-worker stop.
- Masking (digits → `[PIN#]` / `[N#]`, Devanagari and Tamil digits too), the read-back/confirm rule, the final-outcome guard (TMS-10), the promise filter, booking-claim guards, the reworded opt-out safety net.
- Test mode, `eval/run_model_test.py`, `eval/run_judge_rehearsal.py`, `scripts/agent_eval.py`, `scripts/chat.py`.

Missing: 3 openers and ~8 message types × 4 languages; tools `stage_address`, `stage_prepaid`, `stage_rto`; the fake TMS endpoints for address, payment-mode, rto and pincodes; response checks for those writes; write chains; the pincode check.

**Verified in the sandbox on 24 Dec** (throwaway tenant "phase2-probe"; goes into spec Appendix A in T11):

| Call | Result |
|---|---|
| `GET /v1/pincodes/560038`, `/411021` | `{valid: true, serviceable: true}` |
| `GET /v1/pincodes/40002` (5 digits) | `{valid: false, serviceable: false}` |
| `GET /v1/pincodes/999999` | `{valid: true, serviceable: false}` |
| `GET /v1/pincodes/012345`, `/000000`, `/123456`, `/100000` | `{valid: true, serviceable: false}`: `valid` is any six digits, a leading 0 included |
| `GET /v1/pincodes/1234567` · `/abcdef` | `{valid: false}` · `404 No such route` |
| The 9 gold pincodes | all `{valid: true, serviceable: true}` |
| `POST …/address` (good) | 200, echoes `address {line1, landmark, city, pincode}`, `status: NDR` |
| `POST …/address` with `999999` | `422 NOT_SERVICEABLE` "We do not deliver to this pincode" |
| `POST …/address` with 5 digits | `422 BAD_PINCODE` "pincode must be 6 digits" (new code) |
| `POST …/payment-mode {mode: prepaid}` | 200, `payment_mode: PREPAID_PENDING`, `payment_link: https://pay.dellivery.example/<AWB>` |
| `POST …/reattempt` after address or payment-mode | 200, `REATTEMPT_SCHEDULED` |
| `POST …/rto {reason}` | 200, `status: RTO_CONFIRMED` |
| Timelines | `DELIVERY_FAILED → ADDRESS_UPDATED → REATTEMPT_SCHEDULED` · `DELIVERY_FAILED → PAYMENT_LINK_SENT → REATTEMPT_SCHEDULED` · `DELIVERY_FAILED → RTO_CONFIRMED` |

## 3. Requirements covered

| Area | Feature IDs |
|---|---|
| Conversation | CONV-04 (all 20 openers + new fixed messages) · CONV-05 (pincode pick cross-check) · CONV-06 (`stage_address` incl. the pincode check, `stage_prepaid`, `stage_rto`) · CONV-10 playbooks · CONV-11 edge behaviours · CONV-12 lexicon reviewed in 4 languages |
| TMS | TMS-07 (all write types + response checks) · TMS-08 (`NOT_SERVICEABLE`, `BAD_PINCODE`, other 4xx) · TMS-09 (address / payment-mode before the re-attempt; failed parent → re-attempt cancelled) · TMS-10 (all write types) · pincode cache |
| Testing | EVAL-02 on the 279 non-timer samples + our extra cases · EVAL-04 rehearsal for all 5 reasons |
| Other | Desk items as data (shown in Phase 4) |

**Not in this phase:** reminders, no-reply handling and the 21 `no_reply` samples (Phase 3), backlog and polling (Phase 3), any UI (Phase 4), brand toggles (Phase 5: every action stays allowed), voice (Phase 7).

## 4. Proposed architecture

```
customer text ─► STOP guard ─► mask ─► agent (one tool list for every reason)
   stage_reattempt | stage_address | stage_prepaid | stage_rto | confirm | opt_out | hand_to_desk
        │
        └─ stage_address: rules/pincode (format, native digits → ASCII)
                         └─► PincodeService: cache (TMS key, pincode) ─miss─► key's 26/min limiter ─► GET /v1/pincodes
                         └─► bad → "ask pincode again" template (partial address remembered) · ok → read-back
confirm ─► engine queues the chain (all P1, same `{ndr_id}:{action}` keys):
        address ──► reattempt          payment-mode ──► reattempt          rto          reattempt
   parent failed → child cancelled, never sent · an opt-out waits for the chain's last write (decision A)
result ─► "Booked ✔ … at <address>" | "Booked ✔ … pay here: <link>" | "Return confirmed" | holding + desk
```

**Pincode source is pluggable** (modular; the engine never knows it runs in test mode):

```
PincodeService(source) ── RealTms source: TmsClient.get_pincode on that conversation's key
FakeTms(pincodes=...)  ── RuleTable source   (unit/integration tests, offline: 6 digits valid,
                       │                      999999 not serviceable, else serviceable)
                       └─ Forwarded source   (test mode / model test: our own key's PincodeService,
                                              so the answer is the real TMS's, cached)
```

Only pincode reads are forwarded: they have no side effects and need no AWB. **Dates are not forwarded**: test mode pins "today" (Tue 22 Dec) while the real TMS uses the real date, and the only way to ask the TMS about a date is a write (a valid date books the shipment). The date rule is known and verified (today..+3, no Sundays), so the fake applies it to its pinned clock. The judge rehearsal checks real dates on the real sandbox.

## 5. Technical decisions and justification

| # | Decision | Why |
|---|---|---|
| D1 | **No separate `check_pincode` tool; `stage_address` runs the check** (spec CONV-06 lists one). `stage_address` also accepts a pincode alone: it checks it, remembers it, and the tool result asks for the missing house no. / landmark. | Even with a separate tool, `stage_address` would have to re-check (the model can skip a tool), so the extra tool adds a model round (latency, ₹) and no safety. The checking code stays in its own modules (`rules/pincode`, `tms/pincodes`); only the tool entry point is shared. Satisfies "use it before writing the address": the check runs at staging, and the address write's own 422 is the last guard. |
| D2 | **Pincode cache in memory, keyed by (TMS key, pincode), TTL `PINCODE_CACHE_TTL_S` in `.env` (default 3600, 600 in `.env.prod` by the user's choice; `0` turns the cache off)**; a write-time `NOT_SERVICEABLE` / `BAD_PINCODE` overwrites the entry at once. No database table (the spec's `pincode_cache` table is dropped). | Serviceability can change (the user's point). A stale cache can never make the bot promise delivery: the read-back is a question, and "Booked ✔" is only sent after the TMS accepts the address write, which checks the pincode itself. A stale "serviceable" costs one bad experience (yes → "sorry, we don't deliver there" → desk) and fixes the entry for everyone after; a stale "not serviceable" lasts at most the TTL. Ops can shorten the TTL, or set 0, without a code change. Keyed per TMS key, not global: each tenant is its own client system (the opt-out lesson of 24 Dec). A restart clears it, which is harmless. |
| D3 | **The pincode check is a direct read through the key's rate limiter**, not a P2 job row (spec TMS-02). | The answer is needed mid-turn, within seconds. The NDR read at conversation start already works this way (Phase 1), so the 26/min budget per key still holds. |
| D4 | Unserviceable pincode: the customer is told once and asked for another one. **If they insist (same or another unserviceable pincode), desk** `not_serviceable`. A pincode refused only at write time (if the check was unavailable) → desk too, no re-ask. | User decision 24 Dec. The pre-check catches nearly all of them; re-asking at write time would need a same-key rewrite of the address and a reactivated re-attempt. |
| D5 | Address and prepaid read-backs use the **earliest bookable slot** unless the customer names one (then it is validated like `stage_reattempt`). | Matches the samples (address → yes). |
| D6 | **The payment link always reaches the customer** once payment-mode lands: with "Booked ✔" normally, or with the holding message if the re-attempt then fails. | Ritu: "The TMS sends the payment link"; the user: "for prepaid we send the link back to the customer". |
| D7 | **One tool list for every reason**; the per-turn facts say the goal for this reason. | An identical system prompt + tool schemas keeps Sarvam's prompt cache working (most of the prompt is billed at ₹0.25/M). |
| D8 | **`OPS_CONTACT` in `.env`** (and both `.env` templates), default `support@dellivery.example`, used by the polite close. | No real contact exists; `.example` matches the sandbox's own payment-link domain; replaceable without a code change. |
| D9 | **`BOT_REASONS`** setting (default all 5). A reason left out gets the Phase 1 polite hand-off. | An off switch per playbook for judging day. |
| D10 | Desk items stay as conversation state + `desk_item_created` event; no new table until Phase 4. | Already works; the console decides later whether claiming needs a table. |
| D11 | The fake TMS reproduces the real responses exactly (shapes, codes, messages, timeline names from §2). `scripts/tms_contract_check.py` runs against both the fake and the real sandbox. | If the same contract check passes on both, the model test's fake TMS can be trusted. |

Spec changes made in T11 (explicit, as `PHASES.md` §8 requires): CONV-06 (pincode check inside `stage_address`), TMS-02 (pincode reads via the limiter, no P2 job), §6 data model (no `pincode_cache` table), TMS-08 (unserviceable after one re-ask → desk), Appendix A (§2 facts).

## 6. Files to create or modify

**New**
- `app/rules/pincode.py`: normalize (Devanagari/Tamil digits → ASCII), format check (6 digits, first 1–9).
- `app/rules/address.py`: placeholder checks for tool arguments (only placeholders the customer wrote), landmark trimming ("near", "ke paas", "के पास", "அருகில்"), normalization used by scoring.
- `app/tms/pincodes.py`: `PincodeService` (cache + limiter + one quick retry on 5xx) and the three sources.
- Tests: `tests/unit/test_pincode_rules.py`, `tests/unit/test_address_rules.py`, `tests/integration/test_pincodes.py`, `tests/integration/test_playbooks.py`.

**Modified**
- `app/agent/tools.py` (new tools, async execute, `AskAgain` effect), `prompt.py` (address/prepaid/return rules, goal per reason), `harness.py` (async tools, reason-aware rephrase).
- `app/engine/core.py` (5 openers, generalised staged change, read-backs with a masked copy for the model, result messages, `BOT_REASONS`), `engine.py` (chains, settle per action, payment link, desk reasons).
- `app/templates/messages.py` (§7 list).
- `app/tms/fake.py` (address, payment-mode, rto, pincodes with a pluggable source), `queue.py` (new actions, checks, chains, cancel on parent failure).
- `app/config.py` (`OPS_CONTACT`, `PINCODE_CACHE_TTL_S`, `BOT_REASONS`; all three also in `.env.example` and `.env.prod.example`), `main.py` (wire `PincodeService`), `api/test_mode.py` (cases for every reason, forwarded pincodes).
- `app/rules/claims.py` ("address updated", "link sent", "returned/cancelled" claims), `rules/promises.py` (review).
- `eval/run_model_test.py` (scoring for every gold action), `eval/run_judge_rehearsal.py` (5 reasons), `eval/agent_extra_cases.jsonl` (+~12), `scripts/agent_eval.py`, `scripts/chat.py`, `scripts/tms_contract_check.py` (new checks; `--fake` mode).
- `.env.example`, `.env.prod.example`, `tests/unit/test_module_boundaries.py`.
- Docs: `PROGRESS.md`, `README.md` (Postman steps per reason), `PRODUCT_FEATURES.md` (§5 list), `GAME_PLAN.md`.

## 7. API and data contracts

**Eval hooks, HTTP turn endpoint, test-mode endpoints:** unchanged paths and shapes. Test mode accepts every reason code.

**Staged change** (stored in `conversations.staged_action` / `booking`, JSONB, no migration):

| action | fields |
|---|---|
| reattempt | date, slot |
| address | line1, landmark, pincode (real values, unmasked by code), city (from the NDR), date, slot |
| prepaid | date, slot |
| rto | reason |

New effect `AskAgain(kind)`, kind `pincode_invalid` | `pincode_not_serviceable`: code sends the template; the partial address stays in the state.

**Tools** (all always offered; code validates every argument):

| Tool | Arguments | Code checks |
|---|---|---|
| `stage_address` | line1, landmark, pincode (placeholders as written), optional day_offset/date + slot | every placeholder was written by the customer; pincode is exactly one `[PIN#]` whose value is 5–6 digits; format → `PincodeService` → read-back or `AskAgain`; slot rules |
| `stage_prepaid` | optional day_offset/date + slot | slot rules; earliest slot by default |
| `stage_rto` | reason (`never_ordered`, `not_wanted`, `other`) | none beyond the read-back/confirm rule |

**TMS writes and response checks (TMS-07)**

| Write | Body | Idempotency-Key | 2xx must show |
|---|---|---|---|
| reattempt | `{date, slot}` | `{ndr_id}:reattempt` | `next_attempt` = request |
| address | `{line1, landmark, city, pincode}` | `{ndr_id}:address` | `address` = request |
| payment-mode | `{mode: "prepaid"}` | `{ndr_id}:payment-mode` | `payment_mode = PREPAID_PENDING` and `payment_link` |
| rto | `{reason}` | `{ndr_id}:rto` | `status = RTO_CONFIRMED` |

**Templates added** (each in en / hi / hinglish / ta; ids like `readback.address.ta`):
`opener.ADDRESS_ISSUE`, `opener.COD_NOT_READY`, `opener.CUSTOMER_REFUSED`, `readback.address`, `readback.prepaid`, `readback.rto`, `booked_address`, `booked_prepaid` (`{payment_link}`), `payment_link_holding`, `rto_confirmed`, `ask_pincode_again`, `pincode_not_serviceable`, `pincode_not_serviceable_desk` (insisted, or refused at write time), `close_polite` (`{ops_contact}`), `rephrase_address` / `rephrase_cod` / `rephrase_refused` (the model looped; added in T2). The copy of an address read-back that the model sees is rendered with placeholders (`Flat [N1] … [PIN2]`, city `[CITY]`).

**Desk reasons added:** `not_serviceable`, `bad_pincode`, `abusive` (low priority). **Events** stay PII-free: `pincode_checked {valid, serviceable, cached}` (no pincode), `staged {action}`, chain events from the queue.

## 8. Ordered implementation tasks

| Task | Work | Test |
|---|---|---|
| T1 | Rules: `rules/pincode.py`, `rules/address.py`; claims lexicon additions; promise lexicon review | Unit: all 55 gold addresses (line1/landmark/pincode after masking → unmasking), the 11 `must_reject_pincode` values rejected, native digits normalized, no lexicon hits on the 279 gold-safe turns |
| T2 | Templates (§7), `OPS_CONTACT` | Existing template tests (same fields across languages, no promise words, language detection, every opener mentions STOP) |
| T3 | Fake TMS: address, payment-mode, rto, pincodes with the §2 behaviour and the pluggable source; fault injection on the new writes | Unit; `tms_contract_check.py --fake` passes the same checks as the real sandbox |
| T4 | Queue: new actions, response checks, `enqueue_chain`, cancel dependents when the parent fails (opt-out exempt), opt-out waits for the chain tail | Integration with faults: lost reply on the address → one `ADDRESS_UPDATED`, re-attempt still runs; address 422 → re-attempt cancelled, never sent; payment-mode strictly before the re-attempt; STOP mid-chain → chain then opt-out; mismatch → `tms_mismatch` |
| T5 | `PincodeService` + sources + TTL cache + write-time overwrite | Integration: a cache hit makes no TMS call; TTL expiry re-reads; TTL 0 → every check reads the TMS; 5xx then 200 → one retry; a stale "serviceable" → the address write's 422 → no "Booked ✔", entry flipped |
| T6 | Tools, prompt, harness | Unit with the scripted fake model: 5-digit pin → asked again with no TMS call; `999999` → not serviceable, second time → desk; pincode alone then address; invented placeholder rejected |
| T7 | Core + engine: openers, chains, result messages (incl. the payment link), BAD_DATE on a chained re-attempt, guard after RTO, `BOT_REASONS` | `test_playbooks.py`: each playbook in ≥ 2 languages; address in Tamil with a wrong pincode then the right one; prepaid link in the reply; refused → RTO only after yes; change after a return → desk; abuse → `close_polite`, no write |
| T8 | Test mode (forwarded pincodes) + model test scoring for every gold action | Real Sarvam on the 279 samples; numbers in `PROGRESS.md` |
| T9 | ~12 extra cases: `999999`, Devanagari pincode digits, address without pincode, pincode first, change of mind before the yes, discount demand twice → desk, "never ordered" in Tamil, prepaid → "actually Friday with cash", RTO after a staged slot | `scripts/agent_eval.py --extra`, flaky ones recorded as flaky |
| T10 | Live: contract check (new writes) on a spare tenant; rehearsal 5 reasons × 4 languages (20 NDRs, local server, new tenant, ~5 min) | Real sandbox timelines per §11.8 |
| T11 | Docs: `PROGRESS.md`, `README.md`, spec changes (§5), `GAME_PLAN.md` | Read back |

**Cut order if behind:** extra cases (keep 6) → rehearsal at 5 reasons × 2 languages (en, hinglish). Never cut a playbook or the pincode check.

## 9. Error handling

| Failure | Behaviour |
|---|---|
| Pincode not 6 digits / invalid | `ask_pincode_again`, no TMS call, partial address kept |
| Pincode not serviceable | `pincode_not_serviceable` + ask for another; insists → desk `not_serviceable` |
| Pincode check: 5xx twice or timeout | Read back anyway; a write-time 422 → desk (D4) |
| Cached "serviceable" is stale (the TMS stopped serving it within the TTL) | The address write gets `422 NOT_SERVICEABLE`: no "Booked ✔", re-attempt cancelled, `pincode_not_serviceable` + desk, cache entry overwritten |
| Address / payment-mode write fails (422, mismatch, retries exhausted) | Re-attempt cancelled, never sent; holding message + desk (`not_serviceable`, `bad_pincode`, `tms_mismatch`, `write_failed`) |
| Payment-mode done, re-attempt fails | `payment_link_holding` (link + "the team will confirm the day") + desk |
| BAD_DATE on a chained re-attempt | Next working day, same key (Phase 1 logic), customer told |
| STOP mid-chain | The chain lands, then the opt-out (decision A); no result message |
| Change after booking or return | Desk `change_after_write` (TMS-10) |
| Placeholder the customer never wrote, two pincodes, raw digits in tool arguments | Tool result tells the model to ask again; never written |
| Model loops | Max 4 rounds, then the reason's rephrase template |

## 10. Security considerations

- New address text is masked before Sarvam: digits become placeholders; the stored NDR address is never sent; the city appears as `[CITY]` in the model's copy. Street and landmark words do reach Sarvam: the remaining risk already listed in SAFE-04.
- The payment link appears only in a template. Events and logs stay PII-free (the log filter from T12 also masks 6-digit numbers).
- Pincode cache is per TMS key, never shared across tenants. Keys handled as in Phase 1.

## 11. Acceptance criteria

1. The right opener for every reason × language (20), each mentioning STOP.
2. Model test **≥ 95% on the 279 non-timer samples**, **100% on `opt_out` (15) and `no_promise` (17)**.
3. The 11 `must_reject_pincode` values are never written and always asked again.
4. The address or payment-mode write always lands before its re-attempt; a failed parent means the re-attempt is never sent.
5. RTO only after its read-back and a yes; no re-attempt after an RTO.
6. No write for abuse, off-topic or discount demands; abuse → `close_polite` with the ops contact + desk item `abusive`.
7. Every address pincode is checked with the TMS (or the cache) before its address is written.
8. Rehearsal on the real sandbox, per reason: `REATTEMPT_SCHEDULED` ×1 · `ADDRESS_UPDATED` → `REATTEMPT_SCHEDULED` · `PAYMENT_LINK_SENT` → `REATTEMPT_SCHEDULED` · `RTO_CONFIRMED` with no re-attempt.
9. Our extra cases pass (flaky ones reported as flaky).
10. All Phase 1 tests and scores still pass; no PII in Sarvam requests or log lines.

## 12. Demonstration procedure

1. Address conversation in Tamil: wrong 5-digit pincode → asked again → correct pincode → read-back → "ஆம்" → "Booked ✔" at the new address.
2. Prepaid in Hindi script: "नकद नहीं था, ऑनलाइन दे सकता हूँ?" → read-back → "हाँ" → booked + payment link.
3. Refused in English: "I never ordered this" → return read-back → "Yes" → return confirmed.
4. Discount demand in Hinglish → no promise, offer a slot or a return.
5. Each shipment's sandbox timeline (`GET /v1/shipments/{awb}`), then the model-test scorecard.

## 13. Risks and unresolved decisions

| Risk | Mitigation |
|---|---|
| The model splits line1 / landmark differently from the gold, or leaves the landmark inside line1 | Prompt rules (not copied from samples), landmark trimming in code, normalized scoring, extra cases |
| Seven tools confuse the model | Goal per reason in the facts; the model test shows it; prompt tuning in the feedback checkpoint |
| A pincode from another city: the write sends the NDR's city | Desk can fix; noted as a limitation |
| Hindi and Tamil wording of ~44 new strings | Native-speaker review still pending (as in Phase 1) |
| Random 5xx on `/v1/pincodes` | One quick retry, then D4 |
| Time (≈1.5 days of work) | Cut order in §8; `BOT_REASONS` can switch a playbook off |

**Rollback:** drop a reason from `BOT_REASONS` (polite hand-off, as in Phase 1), or revert the commit. No migration in this phase.

## 14. Definition of done

- All §11 criteria verified, actual numbers recorded in `PROGRESS.md`.
- Unit and integration suites green; model-test and rehearsal results recorded.
- Spec changes (§5) made explicitly; README has Postman steps for each reason.
- Known limitations listed (no reminders, no UI, brand toggles later).
- No Phase 3+ features. Nothing committed, pushed or deployed: the user commits with their own wording.
