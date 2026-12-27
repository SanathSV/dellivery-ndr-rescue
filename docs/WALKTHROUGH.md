# Walkthrough: talking points

Say these in your own words. Each part is short on purpose: lead with the point, then show it.

**The 20-minute AI walkthrough** (in the browser, camera and screen share) checks these. Where each one is answered here:

| They ask about | Section |
|---|---|
| 1. The problem, constraints, expected output, core logic | §0 |
| 2. Code structure and why | §6 |
| 3. Key decisions, trade-offs, edge cases | §3, §5 |
| 4. AI usage: tools, prompts, what needed adjusting | §7 |
| 5. Bugs: how I found them, how they were fixed | §8 |
| 6. Performance and testing | §9 |
| 7. Live demo while sharing the screen | §1, §10 |
| 8. Practice | §11 (questions to answer out loud) |

## 0. The problem in one minute

- **Who:** Dellivery, a courier aggregator. About 18% of cash-on-delivery shipments fail on the first
  attempt (an NDR: customer not reachable, cash not ready, address wrong...). A 40-person desk in Gurugram
  calls customers from a spreadsheet and reaches about 35%, often after the courier has marked the shipment
  for return. Each return (RTO) costs the brand ₹150–200 in two-way freight, and brands are leaving over it.
- **Built:** an agent that reads each NDR from the TMS, chats with the customer in their language, books
  the fix they confirm (re-attempt slot, address fix, pay online, or return), reads it back, writes it to
  the TMS exactly once, and hands hard cases to the desk.
- **Hard rules from the client:** never double-book a re-attempt (couriers get penalised); STOP means no
  more messages; no phone numbers or addresses in third-party AI; never promise refunds or discounts.
- **Core logic in one line:** *code decides, the model only talks.* The model picks a tool; code checks
  it, reads it back, waits for a yes, and writes with one idempotency key per NDR and action.
- **Graded by:** two eval endpoints that judges call with their own TMS key, then they check the TMS.

## 1. The demo (5 minutes)

1. **Desk** (https://40-192-20-69.sslip.io/desk): sign in. "This is Fatima's view: every conversation, live."
2. **+ Test NDR** plays the courier: a failed COD attempt lands in the TMS sandbox. Open the customer chat link it shows.
3. **Customer chat:** enter the last 4 digits. The opener names the brand, item, amount and the reason it failed.
4. Reply like a customer: `kal shaam ko bhej do`. The bot reads back the exact day and slot. Reply `haan`. "Booked" comes only after the TMS confirmed the write.
5. **Back on the desk:** the conversation moved by itself (WebSocket). Open it: transcript, the shipment timeline (every TMS request and response, with the idempotency key), and the booking.
6. **Take over:** the bot pauses; type as the agent; desk bookings go through the same queue and keys as the bot's.
7. **Numbers:** contacted, replied, rescued, time to resolve, AI cost per rescue, RTO cost avoided (labelled as an estimate), safety counters.
8. **Brands:** the high-value threshold (COD at or above it goes to a person, no bot message) and the prepaid switch.

Don't type STOP in a test chat until the very end: every test NDR has the same phone, so later ones would go silent.

## 2. Role-play: a wrong reschedule, explained to Ritu

An example incident for the role-play, not a real one. Structure: facts → impact → cause → what we did →
what changes. Own it; no jargon.

- **Facts:** "AWB X was booked for Friday evening. The customer wanted Thursday. One wasted trip, no double booking."
- **Show the timeline:** the customer wrote "kal shaam" at 00:30. Our read-back said "Friday 25 Dec, evening"; they replied "haan". One write, one key, TMS confirmed it.
- **Cause:** "kal" just after midnight means "today" to many people. The read-back was correct but easy to skim.
- **Done today:** the desk called the customer and rebooked through the desk (one write, audited). The customer got the corrected slot.
- **Changing:** between midnight and 4 AM we treat "kal" as unclear and ask "today (Thursday) or tomorrow (Friday)?". The read-back leads with the weekday. We track "corrections after booking" as a metric.
- **Not doing:** an automatic second booking with a new key. Karan hasn't confirmed whether couriers would get both, so changes after a booking stay with the desk.

## 3. Scoping trade-offs

| We chose | Instead of | Because |
|---|---|---|
| A WhatsApp-style web chat | Real WhatsApp | No real sends to customer numbers in a pilot; legal sign-off first |
| Polling the feed (tail every minute, full re-read hourly) | Webhooks only | The feed shifts as NDRs close; polling can't miss one silently |
| Code for every fixed message and check | Letting the model write everything | Read-backs, dates and "booked" must be exact; the model only picks tools |
| Sarvam with masking | A self-hosted model | Fast to pilot; self-hosting is the post-pilot answer for legal |
| One server process | Several from day 1 | Simple and safe locking; the path to more servers is known |
| Desk for high-value, unclear, abusive and silent cases | The bot handles everything | A person decides where a mistake costs most |
| Cut: voice calls, a settings page, multi-shipment chats | Building them half-done | Four days; the graded flows came first |
| Telugu and Kannada replies, untested by the model test | Waiting for a reviewed rollout | Bengaluru and Hyderabad customers write in them; the safety word lists cover both, the wording still needs a native speaker |

## 4. Week-1 rollout

- **Start small:** two pilot brands, daytime openers only, capped per day; the desk watches the queue.
- **Watch daily:** contacted within 30 minutes (daytime), reply rate against the desk's 35%, resolved by the bot, TMS-confirmed rescues, median time to resolve, desk queue size and age, ₹ per rescue, corrections after booking.
- **Must stay at zero:** double bookings, messages after STOP, promises that reached a customer.
- **Go wider when:** reply rate beats 35%, safety stays at zero, corrections stay under 2%. **Stop the bot** on any double booking or message after STOP, and fix before restarting.

## 5. Likely questions

- **Scale?** About 30–40 customer messages a minute today; the limit is Sarvam's rate, which we queue on purpose. Fine for 2,000 NDRs a day. For more: a higher Sarvam limit, code handling the simple replies, then more servers.
- **Privacy?** Names, phones and stored addresses never reach Sarvam; typed numbers become placeholders; logs are masked. Honest gap: street words and numbers written as words.
- **Cost?** About ₹0.004–0.025 of AI per conversation (measured), so about ₹2,000 a month all-in at pilot scale, mostly the server. One rescue saves ₹150–200.
- **TMS loses a response?** Same idempotency key on every retry; every 200 is compared with what we asked; when retries run out we read the shipment before saying anything.
- **Sarvam down?** The customer gets a holding message and the conversation goes to the desk.

## 6. Code structure: one NDR, file by file (`backend/app/`)

| Step | File | What it does, and why it's separate |
|---|---|---|
| Read | `intake/feed.py` | Full read of the feed, then the last pages every 60 s, a full re-read every hour; skips NDRs it already has (unique per TMS key and NDR id) |
| Pick | `intake/pacer.py` | Every 3 s, the next NDR: new ones first, then by reason. Skips opted-out phones, one open chat per phone, waits during the night pause |
| Hold | `engine/engine.py` | The I/O shell: a lock per conversation, each step saved in one short transaction (never held across a model or TMS call), the opt-out check right before sending |
| Decide | `engine/core.py` | Pure conversation logic: STOP first, in code → mask numbers → mirror the language → "which address?" answered by code → only then the model |
| Talk | `agent/harness.py`, `tools.py`, `prompt.py` | The model can only call tools (stage a slot, an address, prepaid, a return; confirm; opt out; hand to the desk). Code checks every reply: no promises, no invented numbers or placeholders; the read-back is a template |
| Rules | `rules/` | Pure functions, no I/O, unit-tested: `masking`, `stop`, `optout`, `promises`, `slots`, `dates`, `pincode`, `address`, `language` |
| Write | `tms/queue.py` | One queue per TMS key: opt-outs first, 26 calls a minute, key `NDR id:action`, retries after 2/4/8/16/32 s with the same key, then a GET of the shipment |
| Call | `tms/client.py` | HTTP only: backoff, pagination, 429 handling |
| Silence | `engine/timers.py`, `escalation.py` | One reminder, then the desk. The no-reply step is one swappable class: a voice call plugs in there |
| Doors | `api/eval.py`, `chat.py`, `desk.py`, `live/hub.py` | Judges' hooks, customer chat, desk console, WebSocket pushes. Adapters only: they call the engine, never decide |

**The full path, step by step (which file runs, what the database gets, when the WebSocket is used),
and the database schema with the reasons for it:** [`HOW_IT_RUNS.md`](HOW_IT_RUNS.md). Open it on the
screen share: GitHub draws its two diagrams.

**Entry point:** `backend/app/main.py` builds everything at startup (database, TMS registry, queue,
engine, feed, pacer, timers, the desk switches) and starts the background loops.

**Libraries and services:** FastAPI + uvicorn (HTTP and WebSockets), SQLAlchemy async + asyncpg + Alembic
(Postgres 16, 8 migrations), httpx (TMS and Sarvam calls), pydantic-settings (every setting from `.env`),
pytest. No agent framework: the tool loop is about 400 lines in `agent/harness.py`, so every check is
visible. Outside: the Dellivery TMS sandbox API, Sarvam (`sarvam-105b` chat, `saaras:v4` speech-to-text),
Docker + Caddy on EC2 (HTTPS), Firebase Hosting for a copy of the pages. The pages are plain HTML, CSS and
JavaScript, no framework.

**Why this shape:** the parts that must be exact (dates, writes, STOP, masking) are plain code that tests
can pin down; the model is boxed into tools. A test checks the import rules between packages
(`tests/unit/test_module_boundaries.py`), so the API can't reach the TMS directly, for example.

## 7. AI usage: how I built it

- **Tool:** Claude Code (Anthropic's coding agent) wrote the code, with me deciding. The product's own
  conversations run on Sarvam (`sarvam-105b`), and voice notes on Sarvam speech-to-text.
- **How I worked:** first a long Q&A ("grill mode") on the brief and the data before any code → the
  requirements (`PRODUCT_FEATURES.md`) → a plan per phase (`docs/plans/`) → build a phase → I test it by
  hand (Postman on the eval hooks and the TMS sandbox, then the pages) → commit myself → deploy.
- **Prompts that mattered:** "make sure it's modular"; "all reminder timings in seconds in .env" (so the
  silence flow runs in under a minute in tests); "don't mention STOP in the opener"; "add a create-NDR
  button on the desk instead of Postman"; "only new NDRs, keep the marker as it is".
- **Where I changed the AI's direction:**
  - I proposed the sliding silence deadline per conversation; it replaced the first design.
  - I worked out the "check the shipment with a GET after an unclear 5xx" step.
  - A one-way "no reply" method (desk today, voice call later) was my idea.
  - When the pacer started opening chats for the 2,000 old NDRs, I stopped it: now only new NDRs get
    openers (`PACER_NEW_ONLY`).
  - Voice notes: I asked for a warning before every recording, then cut the review step because the
    read-back already catches a mis-heard date.
- **Where the AI's output needed fixing:** a date bug I found by typing "24th dec afternoon" (the 300
  samples have no digit dates, so the automated test missed it); the reason text "customer_unreachable"
  sent NDRs to the desk; one model-test miss (CONV144). Details in §8.

## 8. Bugs: how I found them, how they were fixed

| Bug | How I found it | Cause | Fix |
|---|---|---|---|
| "24th dec afternoon" booked the wrong day (23 Dec) | Testing by hand with a real-looking date | Digit dates weren't parsed; the samples have none | Date parsing for digit dates, plus test cases (`rules/dates.py`) |
| Model test 299/300: CONV144 (prepaid, Hinglish) | The model test report | The bot asked for a day instead of staging prepaid | A check in the harness nudges the model once when the customer asked to pay online and no prepaid was staged |
| Sarvam 429 errors on the first test run (74) | The model test logs | Sarvam allows 60 requests a minute per account | A limiter at 50 a minute, shared by the process |
| NDRs with "customer_unreachable" went to the desk | The live desk queue | The TMS spelled the reason differently | Reason names normalised (`rules/reasons.py`) |
| The pacer opened chats for the 2,000 old NDRs | Watching the live desk | It treated every unread NDR as new | Stopped it; `new_arrival` marker, `PACER_NEW_ONLY=true` on the server |
| A Postman NDR "didn't show up" (23:00) | My own test | The night pause (no openers 21:00–08:00) | A night-pause switch on the desk, saved and audited |
| Another one didn't get an opener (01:00) | My own test | Every sandbox NDR has the same phone, and a phone gets one open chat at a time | The desk lists NDRs on hold and which conversation they wait for |
| The desk said "polling" instead of "live" on the server's own pages | Claude spotted it in the browser checks | The WebSocket refused the server's own address (missing from `CORS_ORIGINS`) | Added the address; documented in the deploy guide |
| `deploy.sh` stopped halfway | The first deploy | The database backup (`docker exec`) read the rest of the remote script as its input | The backup gets no input (`</dev/null`), and the script reads the live version from the server afterwards |

**How I debug:** reproduce it with real-looking input, read the shipment timeline (every TMS request and
response is an event), say "expected X, got Y", fix, then add a test so it can't come back.

## 9. Performance

- **The limits are outside us:** the TMS allows 30 calls a minute per key (we use 26, with a sliding
  window), Sarvam 60 a minute per account (we use 50). So 2,000 NDRs take about 100 minutes to work through,
  urgent ones first; openers go out at most 20 a minute (one every 3 s).
- **Measured:** a new NDR gets its opener about 51 s after the TMS lists it; a bot reply takes 4.3 s
  (median) and 11 s (p95), mostly the model; AI cost ₹0.005 per conversation, ₹0.0077 per rescue.
- **Measured on the live server (27 Dec, read-only requests):** `/health` 38 ms and the desk's conversation
  list 49 ms (median, timed on the server itself, HTTPS included); from my laptop in India the same calls
  take about 270–410 ms, so the rest is the network. The whole test suite (1,561 tests, with Postgres)
  runs in about 65 s.
- **Inside the app:** one process with asyncio, a lock per conversation (no two replies race), short
  transactions, and indexed queries (the pacer's pick is one query every 3 s). The per-message work grows
  only with that conversation's history.
- **Complexity, if asked:** masking and the STOP/opt-out checks are one pass over the message (linear in
  its length); a duplicate NDR is caught by a unique index, not a scan; the prompt grows with the
  conversation's turns (a dozen at most), so a reply costs about the same at NDR 10 and NDR 2,000. Memory:
  per conversation only while its turn runs; everything else is in Postgres.
- **Scaling path:** more Sarvam quota, code answering the simplest replies, then more processes with the
  lock moved into Postgres.

**How I verified correctness** (four layers, cheapest first):

1. **Unit tests** on the pure rules (`rules/`: masking, STOP, dates, slots, promises...): fast, no network.
2. **Integration tests** with a real Postgres and a fake TMS (`tms/fake.py`) that can inject a 500, a
   timeout, a 429, a refused connection and the worst case, **"lost"**: the TMS applies the booking but
   the answer never arrives. The test proves the retry with the same key books once.
3. **Model test** on the 300 sample conversations against the real Sarvam: 299/300 (the miss, CONV144,
   was then fixed), plus the **judge rehearsal** on the real TMS sandbox: 20/20.
4. **By hand:** Postman on the eval hooks, then the chat and the desk. Every bug found by hand became a
   test, so it can't come back. 1,561 tests in all.

## 10. Screen-share run-of-show

Open these before the call, in this order of tabs, so switching is one click:

1. **The live desk**, signed in: https://40-192-20-69.sslip.io/desk
2. **The customer chat** (opened from **+ Test NDR**), in a second window next to the desk.
3. **VS Code** on the repo, with these files open: `engine/core.py`, `agent/harness.py`, `tms/queue.py`,
   `rules/masking.py`, `intake/pacer.py`.
4. **`ARCHITECTURE.md`** on GitHub (the hand-drawn diagram), and this file.
5. **Postman** with the two eval requests ready (your own TMS key).

Narrate while you click: what you're doing, then why. If something fails live, say what you expected,
open the conversation's timeline, and show what happened: that's a good answer too.

## 11. Practise out loud (60 seconds each)

1. Walk me through one NDR, from the TMS feed to "booked".
2. The TMS times out on a re-attempt write. What happens, and why can't it double-book?
3. A customer says "STOP" in the middle of a booking. What happens to the booking, the TMS, the reminder?
4. How do you know Sarvam never sees a phone number or an address? What's the honest gap?
5. Why does the model not write the read-back or the "booked" message?
6. 429 vs 422 vs 500 from the TMS: what does each one make you do?
7. Why polling and not only webhooks? Why not open chats for all 2,000 NDRs at once?
8. What did the AI get wrong, and how did you catch it?
9. What would you change for 10× the volume?
10. The wrong-reschedule role-play (§2), then the week-1 metrics (§4).
