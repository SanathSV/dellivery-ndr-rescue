# PHASES.md: Delivery roadmap, Dellivery NDR Rescue Agent

**Source of truth:** `PRODUCT_FEATURES.md` (feature IDs are used throughout).
**Detailed plans:** `docs/plans/PHASE_XX.md`, written one phase at a time, just before that phase starts.
**Status:** Approved 22 Dec 2026. Phase 1 is planned (`docs/plans/PHASE_01.md`); phases 2–7 are outlined here and will be planned in detail when they start.

---

## 1. Product objective

An AI agent that reads NDRs from the Dellivery TMS and chats with each customer in their language (English, Hindi, Hinglish or Tamil). It fixes what can be fixed (new slot, corrected address, switch to prepaid), confirms the change, and writes it back to the TMS safely: idempotent, rate-limited, and never double-booked. The ops desk can see, audit and take over everything. The pilot target is RTO on pilot brands falling from 31% to below 24%, at ≤ ₹10 per rescued shipment.

## 2. Planning assumptions

- **Stack:** Python 3.12, FastAPI, SQLAlchemy (async), PostgreSQL 16 (Docker), Sarvam API (`sarvam-105b`, OpenAI-compatible tool calling), React (Vite) on Firebase Hosting, AWS EC2 (ap-south-1) with Docker Compose and Caddy.
- **Single server process.** It holds the locks, the WebSocket registry and the per-key TMS workers.
- **Scheduling depth is deferred to Phase 3.** Until then the system has two queues: the TMS job queue (rate-limited, the only door to the TMS) and the NDR backlog (who gets an opener next). Phases 1–2 only use the TMS queue's P0 and P1 lanes.
- **Defaults from spec §10:**
  - slot hours 09–12 / 12–16 / 16–20
  - high-value threshold ₹1,500
  - Hindi openers in Roman script
  - model-test pass bar ≥ 95% overall, 100% for opt-out and no-promise
- **Prerequisites the user provides:**
  - a running Docker Desktop
  - a Sarvam API key
  - a fresh TMS development key
  - AWS access (EC2)
  - later: a Firebase project and a telephony account (Phase 7)
- **Phases are revisable** based on what each completed phase teaches us.

## 3. MVP definition

The **MVP is Phase 1**: the graders' eval hooks run a real "not reachable" or "come later" conversation in any of the 4 languages and book exactly one correct re-attempt in the real sandbox, even under TMS failures. STOP and PII masking work. This is the smallest slice that proves the riskiest parts end to end: Sarvam with masking, the eval contract, and idempotent writes against a flaky TMS.

- **Mandatory-complete** (M1–M6, G1–G2) after Phase 5.
- **Submission-ready** after Phase 6.
- **Bonus** voice call in Phase 7.

## 4. Phases

### Phase 1: Re-attempt rescue, end to end

- **Objective:** a conversation started through the eval hooks rescues a "not reachable" or "come later" NDR with one correct, idempotent re-attempt in the real sandbox.
- **Requirements covered:**

| Area | Features |
|---|---|
| TMS | TMS-01, TMS-02 (P0/P1 lanes), TMS-03, TMS-04 (basic pause), TMS-05, TMS-06, TMS-07 (re-attempt, opt-out), TMS-08 (`BAD_DATE`), TMS-10 |
| Conversation | CONV-01..03, CONV-04 (2 reasons × 4 languages plus fixed messages), CONV-05, CONV-06 (tools: `stage_reattempt`, `confirm`, `opt_out`, `hand_to_desk`), CONV-07..09, CONV-12 (basic lexicon) |
| Write-back | WB-01, WB-02 (event log, no UI) |
| Channels | CH-03, CH-04 |
| Safety | SAFE-01, SAFE-03 |
| Testing | EVAL-01, EVAL-02 (112 re-attempt and opt-out samples), EVAL-05, small judge rehearsal |
| Deployment | DEP-01 (backend only), DEP-03, DEP-04 (README skeleton) |

- **User-visible capabilities:**
  - Graders (or our script) call `POST /api/eval/conversations` and `/messages`, and get replies in the customer's language.
  - The read-back comes before the write.
  - The bot replies "Booked ✔" only after the TMS confirms.
  - STOP works at any point.
- **Scope:**
  - backend skeleton, database and migrations
  - pure rule modules
  - fake TMS with failure injection
  - TMS client, limiter and queue
  - Sarvam agent and engine
  - eval, HTTP-turn and test-mode endpoints
  - log masking
  - model-test runner (subset) and rehearsal script
  - backend deploy to EC2
- **Out of scope:**
  - address, prepaid and RTO flows
  - pincode checks
  - backlog and polling
  - timers and reminders
  - any UI
  - brand configuration
  - metrics
  - voice
- **Dependencies:** none (first phase). Needs Docker running, a Sarvam key, a TMS dev key and AWS access (for the deploy task).
- **Deliverable:** a running backend, locally and on EC2, that passes the acceptance criteria. A model-test scorecard. Rehearsal results.
- **Acceptance criteria:** see `docs/plans/PHASE_01.md` §11. In summary:
  - exact eval contract
  - exactly one correct booking per conversation, including under injected 500s, lost responses and 429s
  - `BAD_DATE` moves to the next working day and the customer is told
  - STOP is written once and nothing is sent afterwards
  - no customer digits or PII in Sarvam requests or logs
  - model test ≥ 95% on re-attempts and 100% on opt-outs
  - other NDR reasons get a polite handoff with no crash
- **Demo:** a sandbox NDR is created and driven through the eval hooks in Hinglish ("parso subah" → "haan" → "Booked ✔"). Then show the single booking in the sandbox timeline, the fault-injection tests and the scorecard.
- **Testing and regression:** unit and integration tests (fake TMS, scripted fake LLM), model test (real Sarvam, fake TMS), judge rehearsal (real sandbox). All become the regression baseline.
- **Feedback checkpoint:** review Sarvam's accuracy and latency with masking (tool calls vs a JSON fallback, `sarvam-105b` vs `sarvam-105b-conversations`) and the per-conversation cost. Adjust Phase 2 if needed.

### Phase 2: Every NDR reason and edge case

- **Objective:** the agent handles all five NDR reasons and every edge behaviour correctly.
- **Requirements covered:**

| Area | Features |
|---|---|
| Conversation | CONV-04 (all 20 openers and every fixed message), CONV-05 (pincode-pick cross-check), CONV-06 (all tools: `check_pincode`, `stage_address`, `stage_prepaid`, `stage_rto`), CONV-10, CONV-11, CONV-12 (full lexicon in 4 languages) |
| TMS | TMS-07 (all write types), TMS-08 (`NOT_SERVICEABLE` and other 4xx), TMS-09 (address/payment-mode before re-attempt), TMS-10 (change after write, all types), pincode cache and the P2 lane |
| Testing | EVAL-02 on the 279 non-timer samples plus our own extra cases (paraphrases, `999999`, Sunday requests, change of mind) |
| Other | Desk items stored in the database (shown in Phase 4) |

- **User-visible capabilities:**
  - address fixes with pincode validation (wrong 5-digit pins re-asked)
  - prepaid switch with the payment link
  - refused shipments → RTO after confirmation
  - abusive customers closed politely with the ops contact
  - off-topic messages steered back
  - discount demands never promised
  - out-of-scope requests handed to the desk
- **Scope:** templates, tools, playbooks, write chains, pincode lane and cache, the full promise filter, the extended model test and rehearsal across all reasons.
- **Out of scope:** timers and no-reply handling, backlog and pacing, any UI, brand toggles (every action is allowed until Phase 5).
- **Dependencies:** Phase 1.
- **Deliverable:** a scorecard across all reasons × languages, and rehearsal passing for all 5 reasons on the sandbox.
- **Acceptance criteria:**
  - model test ≥ 95% overall on 279 samples, and 100% on opt-out and no-promise
  - `must_reject_pincode` is never written and the customer is always re-asked
  - the address or payment-mode write always lands before its re-attempt
  - RTO only after confirmation
  - no write for abuse, off-topic or no-promise
  - our extra cases pass
- **Demo:** an address conversation in Tamil with a wrong pincode then the correct one. A prepaid conversation in Hindi script. A refused "never ordered" in English. A discount demand in Hinglish.
- **Testing and regression:** all Phase 1 tests still pass. New integration tests per playbook. Model test and rehearsal rerun.
- **Feedback checkpoint:** check failure patterns per language, and tune prompts and templates before scaling up the conversation volume.

### Phase 3: Backlog and scheduling

- **Objective:** the system works through the whole NDR backlog on its own, in priority order, within TMS limits, with reminders and handoffs.
- **Requirements covered:**

| Area | Features |
|---|---|
| Intake | INT-01..06 (full read, tail polling, priority, pacer with quiet hours and backpressure, high-value routing, one conversation per phone) |
| Timers | TIME-01..05 (sliding silence deadline, one reminder, handoff, quiet hours, return after handoff) |
| TMS | TMS-02 full (P0–P4 lanes, 3 in flight per key, one in-flight job per NDR, poll starvation guard), TMS-03 poll reserve, TMS-04 slow mode, TMS-05 after-failure check |
| Testing | EVAL-03 flow-test simulator; the 21 `no_reply` samples via a test-mode time advance |

- **User-visible capabilities:**
  - on startup, 2,000 NDRs are read and messaged in priority order
  - new NDRs are picked up within about a minute and messaged first
  - silent customers get one reminder, then go to the desk
  - nothing proactive is sent between 21:00 and 08:00
- **Scope:** intake, pacer, timer loop, full queue lanes, desk items for `no_reply` and `high_value`, the flow-test simulator.
- **Out of scope:** UI (desk items exist only as data), brand toggles, metrics UI, voice.
- **Dependencies:** Phases 1–2.
- **Deliverable:** a flow-test report for 200 NDRs against the real sandbox, and `no_reply` samples passing.
- **Acceptance criteria:**
  - the full read completes with no 429
  - the pacer never exceeds its rate and pauses under backpressure
  - no proactive messages during quiet hours
  - exactly one reminder, then desk
  - flow test: at most one booking per NDR, no writes after opt-out, no bad dates, every confirmed outcome present in the TMS
  - `no_reply` 21/21
- **Demo:** start against a fresh key, watch the backlog drain, then inject a new NDR with `POST /v1/sandbox/ndr` and watch it jump the queue.
- **Testing and regression:** Phase 1–2 suites plus limiter, starvation and backpressure tests with a fake clock.
- **Feedback checkpoint:** tune the pacer rate, backpressure threshold and reminder timings based on the flow-test numbers.

### Phase 4: Web chat and desk console

- **Objective:** customers chat on a web page, and the desk sees, audits and takes over conversations live.
- **Requirements covered:**

| Area | Features |
|---|---|
| Channels | CH-01 (WebSockets), CH-02 (`/chat/{ndr_id}`), CH-05 (demo-control button) |
| Console | OPS-01 (login), OPS-02 (live list and filters), OPS-03 (conversation view, timeline stepper, silence countdown), OPS-04 (take over / hand back, desk actions through the queue with the same keys), OPS-05 (desk queue with reason badges and claim) |
| Deployment | DEP-02 (Firebase Hosting, CORS, WSS via Caddy) |

- **User-visible capabilities:**
  - WhatsApp-style customer chat
  - an ops console listing every conversation, with the full timeline of tool calls, TMS calls and retries
  - takeover and claim
  - a desk queue
  - a demo button that plays the courier
- **Scope:** React app (chat and console), WebSocket hub, console APIs, desk actions.
- **Out of scope:** metrics dashboard, settings and brand pages, voice.
- **Dependencies:** Phases 1–3. Needs a Firebase project.
- **Deliverable:** the deployed chat page and console.
- **Acceptance criteria:**
  - messages appear live on both sides within about 2 s, and reconnecting loses nothing
  - takeover pauses the bot and hand-back resumes it
  - STOP works during a takeover
  - a desk retry of a failed write reuses the stored key
  - a claim prevents double handling
  - a shipment's timeline shows every event
- **Demo:** a live chat on the phone browser while the console watches, the desk takes over mid-conversation, and the timeline shows the "wrong reschedule" story.
- **Testing and regression:** API and WebSocket tests, a basic UI smoke test (manual and scripted), Phase 1–3 suites.
- **Feedback checkpoint:** a usability pass on the console with the desk workflow.
- **As planned on 24 Dec (`docs/plans/PHASE_04.md`):** plain HTML/CSS/JS pages (no React build), the customer enters the AWB and the last 4 digits of the phone (no id in the link), and two pieces moved in from Phase 5: the Numbers page (OPS-06) and two brand rules (high-value threshold, prepaid allowed: BRAND-01/02 in part).

### Phase 5: Metrics, settings and brands

- **Objective:** ops can measure the pilot and control every rule without a deploy.
- **Requirements covered:**

| Area | Features |
|---|---|
| Console | OPS-06 (metrics in spec §8 plus system health), OPS-07 (every setting in §7 editable, read at use time, audited) |
| Brands | BRAND-01 (toggles, threshold, tone, languages), BRAND-02 (enforcement in tools and playbooks) |
| Audit and cost | audit log; G1 ₹ per rescue on the dashboard |

- **User-visible capabilities:**
  - dashboard: contacted, resolved, rescued %, time to resolve, ₹ per rescue, estimated RTO cost avoided, safety counters, queue health
  - settings page
  - brands page
  - audit history
- **Out of scope:** voice, deployment hardening.
- **Dependencies:** Phases 1–4.
- **Deliverable:** a working dashboard and settings/brands pages.
- **Acceptance criteria:**
  - metrics match their §8 definitions when checked against a known flow-test run
  - a settings change takes effect without a restart
  - a brand toggle that is off removes the action from the bot's offers
  - every change appears in the audit log
  - EVAL conversations are excluded from metrics by default
- **Demo:** turn prepaid off for a brand and watch the bot offer a later slot instead. Change the reminder delay live. Read ₹ per rescue after a flow run.
- **Testing and regression:** query tests for metrics, enforcement tests per toggle, all earlier suites.
- **Feedback checkpoint:** review the metric definitions with the "Ritu" view.

### Phase 6: Launch readiness

- **Objective:** submission-ready: deployed, documented, rehearsed at grader scale.
- **Requirements covered:**

| Area | Features |
|---|---|
| Deployment and docs | DEP-01..04 hardened (EC2 Compose with app, Postgres and Caddy; Firebase production build; environment switches; README for setup, deploy and tests; architecture section; final `docs/discovery.md`; public GitHub repo) |
| Testing | EVAL-04 rehearsal at scale (several keys in parallel); full 2,000-NDR flow run |
| Safety | SAFE-04 (Sarvam zero retention confirmed); log PII audit |
| Walkthrough | wrong-reschedule role-play, scoping trade-offs, week-1 metrics |

- **Out of scope:** new features.
- **Dependencies:** Phases 1–5.
- **Deliverable:** a public URL, a public repo, and a rehearsal report.
- **Acceptance criteria:**
  - rehearsal passes for all reasons × languages in parallel against the public URL
  - the full 2,000-NDR run is clean
  - the log audit finds no PII
  - a fresh clone can follow the README to a running system
- **Demo:** the full walkthrough script.
- **Testing and regression:** every suite against the deployed environment.
- **Feedback checkpoint:** a go/no-go review before submission.

### Phase 7: Bonus, outbound voice call (built last)

- **Objective:** non-repliers get a voice call after the reminder.
- **Requirements covered:** VOICE-01.
- **Scope:**
  - the telephony provider dials `VOICE_TEST_NUMBER` only
  - Sarvam speech handles the audio, and the phone number never goes to the AI provider
  - quiet hours, STOP and the brand voice toggle (default on) apply
  - never for eval conversations
  - the outcome is logged; an unanswered call goes to the desk
  - **end-to-end request walkthrough** (added 24 Dec at the user's request): `docs/REQUEST_FLOW.md` follows one conversation from the HTTP request through every backend method and back to the response (eval hook → `api/common` → `Engine.handle_message` → `ConversationCore` → agent harness and tools → job queue → TMS client → the reply), with the request and response at each step and the file and function to open, so the user can trace any request through the code. The same for a timer-sent reminder and the no-reply step
- **Dependencies:** Phases 1–6. A telephony account.
- **Acceptance criteria:**
  - a call only reaches the test number
  - no call to eval conversations, during quiet hours or after STOP
  - an unanswered call becomes a desk item
- **Demo:** a silent customer, then the reminder, then a call to your phone.
- **Feedback checkpoint:** decide whether it is stable enough to show live.

## 5. Phase dependencies

```
P1 ──► P2 ──► P3 ──► P4 ──► P5 ──► P6 ──► P7
 (each phase builds on the previous one; P6 may start deployment work early,
  since P1 already deploys the backend)
```

## 6. Requirement-to-phase mapping

| Requirement | Phases |
|---|---|
| M1 Discovery note | done (`docs/discovery.md`), final polish in P6 |
| M2 TMS integration | P1 core, P2 all write types, P3 full scheduling |
| M3 Conversation agent | P1 re-attempt flow, P2 every reason and edge case, P3 reminder |
| M4 Write-back and timeline | P1 re-attempt and event log, P2 all writes, P4 timeline UI |
| M5 Ops console | P4 list, view, takeover, desk queue; P5 metrics |
| M6 Safety | P1 masking, STOP, basic filter; P2 full filter; P6 audit and zero retention |
| G1 Eval harness + ₹/rescue | P1 subset, P2 full, P3 no-reply, P5 dashboard |
| G2 Brand config | P5 |
| Eval hooks | P1 (kept stable in every later phase) |
| Bonus | P2 pincode check, P1/P2 native-script replies, P7 voice |
| Engineering (deploy, docs, tests) | P1 initial deploy and tests, P6 hardening and docs |

## 7. Deferred features

- TMS webhook ingestion (optional speed-up; only if time allows in P6)
- multi-process scaling
- self-hosted LLM
- real WhatsApp/SMS
- holiday calendars
- multi-shipment conversations

## 8. Feedback and revision strategy

After each phase:

1. Demo it.
2. Record actual test results, open issues and decisions in `PROGRESS.md`.
3. Review it with the user.
4. Revise the next phase's outline before writing its detailed plan in `docs/plans/PHASE_XX.md`.

Every phase reruns the full regression suite (unit, integration, model test, rehearsal) so earlier capabilities keep working. Any change to `PRODUCT_FEATURES.md` is made explicitly and noted here.
