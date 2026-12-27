# Testing by hand and with scripts

Moved out of the README on 25 Dec. Run everything from a local backend unless a step says otherwise.

## Talk to the agent

Needs `SARVAM_API_KEY` in `.env`. The TMS write is simulated (always accepted). Don't type real phone numbers or addresses: the text goes to Sarvam (digits are masked first).

```bash
.venv/Scripts/python scripts/chat.py --lang hinglish --debug         # tool calls, guards, tokens, ₹
.venv/Scripts/python scripts/chat.py --today 2026-12-26T10:00        # pretend it's Saturday 10:00 IST
.venv/Scripts/python scripts/chat.py --reason ADDRESS_ISSUE --city Bengaluru --debug   # or COD_NOT_READY, CUSTOMER_REFUSED
.venv/Scripts/python scripts/agent_eval.py                           # 279 samples, every reason, scorecard, ₹
.venv/Scripts/python scripts/agent_eval.py --extra --show            # our 40 harder cases, with transcripts
.venv/Scripts/python scripts/agent_eval.py --action address_update   # one gold action
```

## Model test and judge rehearsal

Both talk to a running server over HTTP, the way graders do. From the repo root:

```bash
# Model test (EVAL-02): all 300 samples, real Sarvam, a fake TMS per conversation. The 21 no-reply samples
# skip ahead in time (test-mode advance) instead of waiting 90 minutes, and call no model.
# Needs a LOCAL server with TEST_MODE_ENABLED=true (never on EC2).
backend/.venv/Scripts/python eval/run_model_test.py --base-url http://127.0.0.1:8000            # scorecard + ₹, ~10 min
backend/.venv/Scripts/python eval/run_model_test.py --action address_update --show              # one action, every transcript
backend/.venv/Scripts/python eval/run_model_test.py --action no_reply --show                    # one reminder, then the desk
backend/.venv/Scripts/python eval/run_model_test.py --ids CONV122,CONV010                       # chosen samples

# Flow test (EVAL-03): a throwaway sandbox tenant, its own server on port 8031 and database ndr_flow_test,
# the feed read page by page, 50 paced openers, ~60% simulated customers answer, ~40% stay silent,
# timers shortened to 20 s; then every shipment is checked in the real TMS. ~10 min.
backend/.venv/Scripts/python eval/run_flow_test.py
backend/.venv/Scripts/python eval/run_flow_test.py --ndrs 200 --silence-s 30 --out flow.json

# Judge rehearsal (EVAL-04): new sandbox NDRs, our eval hooks, then the real shipment timeline.
backend/.venv/Scripts/python eval/run_judge_rehearsal.py --base-url http://127.0.0.1:8000      # 5 reasons x 4 languages
backend/.venv/Scripts/python eval/run_judge_rehearsal.py --reasons ADDRESS_ISSUE --languages en,ta --offset 3
backend/.venv/Scripts/python eval/run_judge_rehearsal.py --base-url https://40-192-20-69.sslip.io
backend/.venv/Scripts/python eval/run_judge_rehearsal.py --one --language hinglish             # 1 NDR to drive by hand
```

The model test passes a sample when the right write happened, for example the gold address (line1, landmark, pincode) written before the re-attempt, a must-reject pincode asked again and never written, the payment link in the last message, or a return with no re-attempt. A no-reply sample passes with exactly one reminder, then the desk (`no_reply`) and no write. Opt-out, no-promise and no-reply samples must pass 100%, everything else at least 95%.

The flow test passes when: no NDR has two re-attempts, nothing is written after an opt-out, no re-attempt is on a closed day or outside the window, every outcome the customer was told is in the TMS, every silent customer got exactly one reminder and then the desk, high-value NDRs got no message, openers kept the pace and the priority order, and the feed read had no 429. It turns quiet hours off for its own server (so it can run at night) and says so.

The rehearsal creates a new sandbox tenant each run (so the dev tenant is never written to) and then reads the real shipment timeline. It expects one `REATTEMPT_SCHEDULED` on the asked day; `ADDRESS_UPDATED` then `REATTEMPT_SCHEDULED`; `PAYMENT_LINK_SENT` then `REATTEMPT_SCHEDULED`, with the link in the last reply; or one `RTO_CONFIRMED` and no re-attempt. Re-attempt samples are used only if their day is bookable when you run it; `--offset` picks other address, prepaid and refused samples.

Run one Sarvam script at a time: they share the account's 60 requests/min.

## Web chat and desk console (Phase 4)

Two static pages in `frontend/public/` (plain HTML, CSS and JS, no build step) that call this API. Locally they talk to `http://127.0.0.1:8000`; anywhere else to `https://40-192-20-69.sslip.io` (`frontend/public/js/config.js`).

- **Customer chat** (`chat.html`): the customer types the AWB and the last 4 digits of their phone number and gets the conversation, live. Read-backs come with Yes / No buttons. If someone from the desk takes over, the header shows their first name. A wrong pair always gets the same message; 5 wrong tries lock that AWB for 15 minutes. Conversations of judges' keys (eval) are never reachable here.
- **Desk console** (`desk.html`): sign in with your name and the shared `DESK_PASSWORD`.
  - **Conversations**: tabs Queue (needs a person) / Live / Waiting (a silence clock is running) / Done / All, filters, search by AWB, NDR id or name. Open one to see the transcript ("What the AI saw" shows the masked text the model got), the customer and shipment, the brand's rules, the TMS jobs with their idempotency keys, and the timeline of every event.
  - **Claim** marks it yours. **Take over chat** pauses the bot: you write, the customer sees your name, STOP still works. **Hand back** lets the bot answer again; on an item the bot never messaged (high value), it sends the opener.
  - **Book**: re-attempt, new address, prepaid, or return (RTO), through the same queue and idempotency keys as the bot; the customer gets the same "Booked ✔" message. A failed write shows **Retry** (same key, so it can't double-book). After a refused pincode, book again with a new address. **Close** ends it; if the customer writes later it comes back to the Queue.
  - **Numbers**: contacted, replied, rescued, needs a person, median time to resolve and to first contact, AI cost (₹ and ₹ per rescue), safety counters, and the RTO cost avoided. That last one is an **estimate**: rescued × ₹150–200 × an assumed share of re-attempts that deliver (`ASSUMED_DELIVERY_SUCCESS`, 0.70 = Ritu's target, not measured), shown at 50 / 70 / 90%. Eval conversations are left out unless you pick them.
  - **Brands**: per brand, the high-value threshold (COD at or above it goes to the desk with no bot message) and whether prepaid is allowed (off: the bot only offers cash on delivery, and the desk can't book prepaid). Empty threshold = the default `HIGH_VALUE_THRESHOLD`. Brand rules never apply to eval or test-mode conversations. Every change is in **Audit**.
  - **+ Test NDR** (`DEMO_NDR_ENABLED`): plays the courier. Makes a new NDR on our sandbox key (`POST /v1/sandbox/ndr`) and opens it, then shows the AWB and last 4 with a link to the customer chat. All sandbox NDRs share one phone number, so if you said STOP to one, the next ones are opted out too (the dialog says so). Use a fresh tenant then.

**Run it locally** (two terminals; the pages only work while the API is up)

```bash
# 1. .env needs CHAT_ENABLED=true DESK_ENABLED=true DESK_PASSWORD=... DEMO_NDR_ENABLED=true (see .env.example).
#    The API: migrate once (0006), then start it on port 8000 (the pages on localhost call 127.0.0.1:8000)
cd backend
.venv/Scripts/alembic upgrade head
.venv/Scripts/python -m uvicorn app.main:app --port 8000

# 2. The pages: start the file server INSIDE frontend/public (a wrong folder answers 404 to every page)
cd frontend/public
../../backend/.venv/Scripts/python -m http.server 5000 --bind 127.0.0.1
# open http://localhost:5000/desk.html (sign in with any name + DESK_PASSWORD) and http://localhost:5000/chat.html
```

If a page "does nothing": the API is not running on 8000, or a flag is missing (`/api/desk/login` answers 404), or the file server is in the wrong folder (404 on `desk.html`). Use port 5000 or 8080 (the origins `CORS_ORIGINS` allows by default).

**Smoke test** (real HTTP and WebSockets, the real sandbox, a few paise of Sarvam): run it against a server whose `TMS_API_KEY` is a throwaway tenant, because it books a re-attempt.

```bash
DESK_PASSWORD=... backend/.venv/Scripts/python eval/run_console_smoke.py --base-url http://127.0.0.1:8000
```

**Deploy the pages to Firebase Hosting**

```bash
npm install -g firebase-tools
firebase login
cd frontend
cp .firebaserc.example .firebaserc        # put your Firebase project id in it (the file is git-ignored)
firebase deploy --only hosting
```

Then on the server add the Phase 4 lines of `.env.prod.example` to `.env.prod`, with `CORS_ORIGINS=https://<project>.web.app,https://<project>.firebaseapp.com`, and restart the app. Caddy passes WebSockets through as it is. `firebase.json` sets a Content-Security-Policy that only lets the pages talk to the EC2 API; if the API moves, change `connect-src` there and the URL in `js/config.js`.

| Endpoint | When | What |
|---|---|---|
| `POST /api/chat/start` | `CHAT_ENABLED=true` | `{"awb", "phone_last4"}` → `{session, conversation_id, messages, state, agent, quick_replies}` |
| `GET /api/chat/messages?after=` · `POST /api/chat/messages` | same, `Authorization: Bearer <session>` | the messages after an id; `{"text", "after"}` answers after the turn |
| `WS /ws/chat` | same | first frame `{"type": "auth", "session", "after"}`, then `{"type": "update", ...}` pushes |
| `POST /api/desk/login` | `DESK_ENABLED=true` and `DESK_PASSWORD` set | `{"name", "password"}` → `{token, name, expires_at}` |
| `GET /api/desk/conversations` · `GET /api/desk/conversations/{id}` | same, `Authorization: Bearer <token>` | the list (`tab`, `reason`, `language`, `source`, `brand`, `eval`, `q`) and one conversation |
| `POST /api/desk/conversations/{id}/claim` · `release` · `takeover` · `handback` · `messages` · `actions` | same | desk steps; `actions` takes `{"action": "reattempt|address|prepaid|rto|retry|close", "date", "slot", "address", "reason"}`; 409 says why not |
| `GET /api/desk/slots` · `GET /api/desk/metrics?eval=&since=&until=&brand=` | same | bookable slots; the numbers |
| `POST /api/desk/test-ndr` | same + `DEMO_NDR_ENABLED=true` | `{"reason_code", "language", "customer_name", "send_opener"}` |
| `GET /api/desk/brands` · `PUT /api/desk/brands/{brand}` · `GET /api/desk/audit` | same | `{"high_value_threshold": 2000 or null, "prepaid_allowed": false}` |
| `WS /ws/desk` | same | first frame `{"type": "auth", "token"}`, then `{"type": "changed", "conversation_id", "kind"}` |

## Testing with Postman

The full loop on the real TMS sandbox: you create an NDR (as the courier), start a conversation through our eval hook (as the judge), chat (as the customer), and check that the TMS has exactly one booking.

**Before you start:** the server is running (`.venv/Scripts/python -m uvicorn app.main:app --port 8000` from `backend/`) and `.env` has `EVAL_HOOKS_ENABLED=true`. Restart the server after code changes.

### Collection variables

| Variable | Value |
|---|---|
| `tms` | `https://d2fx6o52qv8n2b.cloudfront.net` |
| `tms_key` | a **spare** sandbox tenant key (request 0). Not the dev key in `.env`: every test write closes an NDR in that tenant |
| `base` | `http://127.0.0.1:8000` |
| `awb`, `cid` | filled in by the scripts below |

Requests to `{{tms}}` need the header `Authorization: Bearer {{tms_key}}` (set it once on a "TMS" folder), except request 0, which creates the key. Requests to `{{base}}` need no auth. All bodies are raw JSON.

### The happy path

| # | You are | Request | Body | Expect |
|---|---|---|---|---|
| 0 | setup (once) | `POST {{tms}}/v1/sandbox/tenants` | `{"name": "postman-test"}` | an `api_key`: put it in `tms_key` |
| 1 | courier | `POST {{tms}}/v1/sandbox/ndr` | `{"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "hi", "customer_name": "Asha"}` | a new NDR with its `awb` |
| 2 | anyone | `GET {{tms}}/v1/ndr?awb={{awb}}` | – | the NDR as the bot will read it (optional) |
| 3 | judge | `POST {{base}}/api/eval/conversations` | `{"awb": "{{awb}}", "tms_api_key": "{{tms_key}}"}` | `{"conversation_id", "messages": [{"text": <opener>}]}` |
| 4 | customer | `POST {{base}}/api/eval/conversations/{{cid}}/messages` | `{"text": "parso subah theek hai"}` | the read-back: "Confirm kar dein: … Sahi hai?" |
| 5 | customer | same as 4 | `{"text": "haan"}` | "Booked ✔ …", returned only after the TMS confirmed the write |
| 6 | checker | `GET {{tms}}/v1/shipments/{{awb}}` | – | `status: REATTEMPT_SCHEDULED`, your `next_attempt`, and **exactly one** `REATTEMPT_SCHEDULED` in `timeline` |

- Step 1: `reason_code` is `CUSTOMER_NOT_REACHABLE` or `FUTURE_DELIVERY_REQUESTED` here. The other three reasons have their own steps in [Every reason](#every-reason). `language` is `en`, `hi` or `ta`.
- Step 4: any language and wording works ("tomorrow evening", "24th dec afternoon", "நாளை காலை"). Dates are real: today to 3 days ahead, never Sunday.

Scripts (the "Scripts → Post-response" tab) that fill the variables:

```js
// request 1 (create NDR): save the AWB
const j = pm.response.json();
pm.collectionVariables.set("awb", j.awb);   // the sandbox returns the new NDR with "awb" at the top level

// request 3 (start conversation): save the conversation id
pm.collectionVariables.set("cid", pm.response.json().conversation_id);
```

### Every reason

Same requests 1, 3, 4, 5 and 6 as the happy path. Only the `reason_code` in request 1 and the customer's messages change. Each row is one conversation. Use a new NDR (request 1) for each.

| Reason (request 1) | Opener | Customer says (request 4, then 5) | Bot answers | Request 6 shows |
|---|---|---|---|---|
| `ADDRESS_ISSUE` | asks for the house or flat number, a landmark and the pincode | `The address is wrong. It is Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 560038`, then `Yes, correct` | read-back "Just to confirm: we'll deliver … to Flat 302, Shanti Apartments, Sector 21, near SBI ATM, <city> 560038 on <slot>", then "Booked ✔ <slot>, at <address>" | `address` = what you typed (the city is the NDR's), `status: REATTEMPT_SCHEDULED`, `timeline` has `ADDRESS_UPDATED` then `REATTEMPT_SCHEDULED`, once each |
| `COD_NOT_READY` | says the cash wasn't ready; offers paying online or another day | `Send me a UPI link`, then `yes` | read-back of the switch to online payment and the slot, then "Booked ✔ … Please pay ₹… online … using this link: https://pay.dellivery.example/<AWB>" | `payment_mode: PREPAID_PENDING`, your `payment_link`, `timeline` has `PAYMENT_LINK_SENT` then `REATTEMPT_SCHEDULED` |
| `CUSTOMER_REFUSED` | asks if they still want the order | `I never ordered this. Cancel it.`, then `Yes, correct` | read-back "you don't want your … order, so we'll cancel the delivery and return it", then "Done ✔ The delivery is cancelled …" | `status: RTO_CONFIRMED`, one `RTO_CONFIRMED` in `timeline`, no `REATTEMPT_SCHEDULED` |

The bot checks the pincode with `GET /v1/pincodes/{pin}` (on the conversation's own TMS key) before the read-back. No day named means the earliest bookable slot. Name one in the same message ("…, deliver tomorrow evening") and it is used.

Variants on `ADDRESS_ISSUE` (all on the same conversation unless it ends):

| Customer says | Expect |
|---|---|
| the address with a 5-digit pincode (`… pincode 56003`) | "The pincode 56003 doesn't look right…" and **no** TMS call; then `Sorry, 560038 hai` gives the read-back with the new pincode |
| a pincode the TMS doesn't serve (`999999`, `123456`, `000000`, `012345`, `100000`) | "Sorry, we don't deliver to pincode …" and a request for another address |
| a second one it doesn't serve | "…I'm passing this to our delivery team"; the conversation goes to the desk and nothing is written |
| only `Flat 302, Shanti Apartments, 560038` (no landmark) | a short question for the landmark; `no landmark` is accepted |
| `Yes`, then `deliver it tomorrow morning instead` after "Booked ✔" | a hand-off to the desk (a change after a write); request 6 still shows one `REATTEMPT_SCHEDULED` |

On `CUSTOMER_REFUSED`, after "Done ✔", asking for a delivery (`deliver it tomorrow`) goes to the desk and nothing is written. The real TMS would accept a re-attempt after an RTO, so this check is ours. Run request 3 again on that `awb`: the opener says the order is already going back.

Abuse on any reason (`you people are useless idiots`): a short apology with the team contact (`OPS_CONTACT`), the conversation goes to the desk, nothing is written.

Turning a reason off: `BOT_REASONS` in `.env` lists the reasons the bot handles (all five by default). A reason left out gets `"messages": []` from request 3 and one polite hand-off on the first message, with nothing written. Restart after changing it.

Don't paste real addresses: digits are masked, but street and landmark words are sent to Sarvam.

### Try to break it

| Try | Expect |
|---|---|
| Send `haan` again after "Booked ✔" | no second booking: step 6 still shows one `REATTEMPT_SCHEDULED` |
| Run step 3 again on the same `awb` | the opener says "already booked for …"; asking for another day → hand-off to the desk |
| Send `STOP` at any point | one opt-out confirmation, then `{"messages": []}` for everything after; step 6 shows `opted_out: true` |
| Ask for a closed day inside the window (Sunday, when it is within today + 3) | the bot offers the next bookable slot and asks for a yes |
| Ask for a day beyond the window ("next Monday") | the bot names the last bookable day and asks again; insisting a second time → hand-off to the desk |
| `awb` that doesn't exist | `404 {"error": "no NDR with this AWB for this TMS key"}` |
| Wrong `tms_api_key` | `401 {"error": "the TMS rejected this API key"}` |
| Unknown `cid` | `404 {"error": "unknown conversation"}` |
| Missing field, e.g. no `tms_api_key` | `422 {"error": "invalid request: tms_api_key"}` |
| `EVAL_HOOKS_ENABLED=false` and restart | `404` on every `/api/eval/...` path |

### Silence: one reminder, then the desk

Set the timers short in `.env` (seconds), plus `INTERNAL_API_ENABLED=true`, and restart:

```
REMINDER_DELAY_S=20
HANDOFF_DELAY_S=20
INTERNAL_API_ENABLED=true
```

| # | Request | Expect |
|---|---|---|
| 1 | `POST {{base}}/api/conversations` `{"awb": "<an open NDR of the dev tenant>"}` | the opener; save `conversation_id` as `cid` |
| 2 | say nothing; `GET {{base}}/api/conversations/{{cid}}` every few seconds | `silence_stage: waiting`; after ~20 s a second bot message with `template_id` `reminder.<REASON>.<lang>`, `reminders_sent: 1`, `silence_stage: reminded` |
| 3 | keep waiting | after another ~20 s: `state: desk`, `desk_reason: no_reply`, no new message (the desk takes it; a third message would be spam) |
| 4 | `POST {{base}}/api/conversations/{{cid}}/messages` `{"text": "kal subah"}` | the bot takes it back (only after a silence handoff) and reads back tomorrow morning |
| 5 | say nothing again | no second reminder: after `HANDOFF_DELAY_S` the desk again (`went_silent_at:readback`), nothing written |

Between 21:00 and 08:00 IST (`QUIET_HOURS`) a reminder waits until 08:00; the desk handoff doesn't wait. `STOP`, a booking or a return stop the clock. Without the dev tenant: test mode (below) with `POST {{base}}/api/test/conversations/{{cid}}/advance` `{"seconds": 2701}` does the same in an instant.

### Other entry points

- **Our own key** (the `TMS_API_KEY` dev tenant in `.env`; needs `INTERNAL_API_ENABLED=true`): `POST {{base}}/api/conversations` with `{"awb": "..."}`, then `POST {{base}}/api/conversations/{{cid}}/messages` with `{"text": "..."}`. Same responses. Writes go to the dev tenant, so use it sparingly.
- **Test mode, no real TMS** (`TEST_MODE_ENABLED=true`): `POST {{base}}/api/test/conversations` with `{"case": {"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "hinglish", "today": "2026-12-26"}}` gives a conversation on an in-memory fake TMS with "today" fixed (any weekday you want to test). Chat with `POST {{base}}/api/conversations/{{cid}}/messages`, then `GET {{base}}/api/test/conversations/{{cid}}/tms-calls` lists every TMS call the bot made (path, idempotency key, body, status). Any `reason_code` works, with `"city"` for the address read-back. Writes stay in the fake. Pincode checks are the one exception: they go to the real sandbox through our own key (`TMS_API_KEY`), read-only and cached, so "not serviceable" is the TMS's own answer.

### Good to know

- A turn can take a few seconds (model + TMS). If the TMS write takes longer than 60 s, you get the holding message ("Confirming with the courier…") and the result is recorded later.
- The sandbox allows 30 requests/min per key. The bot keeps itself to 26 (pincode checks included), so a burst of Postman calls on the same key can make it wait.
- Pincode answers are cached per TMS key for `PINCODE_CACHE_TTL_S` seconds (3600 by default, 600 in production, 0 = no cache). A cached "serviceable" can't make the bot promise anything: "Booked ✔" only follows the TMS accepting the address write, and a refusal there corrects the cache at once.
- **Every NDR made with `POST /v1/sandbox/ndr` has the same phone number.** A `STOP` blocks that phone on the TMS key it was said on, so after one `STOP`, every later sandbox NDR **on the same key** gets no messages at all. That is the opt-out rule working, not a bug. Other keys (another judge, a fresh tenant) are not affected.
- **One open conversation per phone**, so a new sandbox NDR made in Postman waits while an earlier test conversation is still open (at the desk counts as open). The desk lists it under **Live → Not contacted yet** as "On hold: same phone", with the AWB it waits for (click it to open that conversation). Book or close that one, and the waiting NDR gets its opener within about 3 seconds. The **+ Test NDR** button doesn't wait.
