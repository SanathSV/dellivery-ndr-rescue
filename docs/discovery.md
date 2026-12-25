# Discovery note: Dellivery NDR rescue pilot

**Author:** forward deployed engineer · **Date:** 22 Dec 2026 (scope updated 25 Dec)
**Inputs:** client brief, kick-off call, 2,000 NDR events, 300 sample conversations, hands-on probing of the TMS sandbox with our own test key.

## 1. Users

| User | What they need from the pilot |
|---|---|
| Ritu Malhotra, Head of Last-Mile Ops | RTO down, a rescued count, ₹ per rescued shipment (above ₹10 needs a story for finance) |
| Fatima, desk lead, and 40 agents | See every conversation, take any over, receive what the bot can't close |
| Karan, TMS engineer | Don't break the TMS; never double-book a re-attempt |
| Cash-on-delivery customers | Contact in their language, a quick fix, no spam |
| Brands and couriers | No refund or discount promises; one outcome per shipment |
| Legal | No phone numbers or addresses in third-party AI logs; STOP honoured |

## 2. Today's process

About 18% of COD shipments fail the first attempt. The desk calls from a spreadsheet and reaches about 35% of customers, usually after the courier has marked the shipment for return. Each return costs the brand ₹150–200; RTO on pilot brands is 31%. **The problem is speed and reach, not desk skill.**

## 3. Findings that shaped the design

| Question | Finding | Consequence |
|---|---|---|
| What fails? | Not reachable 38%, address 23%, later delivery 14%, refused 13%, cash not ready 12%. Rescued in the samples: later delivery 100%, cash 84%, address 79%, not reachable 50%, refused 0% | Priority: new NDRs, then reason, then attempt 2, then newest. Refused go last but are still contacted: a quick RTO saves a trip |
| Which language? | 31% have none; every one that has one matches its city | NDR preference, else city, then mirror the customer. Never guess from the name |
| When? | 45% of failures happen 21:00–08:00 IST | Quiet hours for messages we start; replies go out any time |
| Does the TMS stop double bookings? | Same Idempotency-Key → one booking. **A new key → a second booking.** Same key, new date → `200` with the old booking. A `422` isn't stored | One key per NDR per action, saved before the first try. Check every `200` against the request; when retries run out, read the shipment before reporting |
| Does an address or prepaid fix book a delivery? Are contradictory writes blocked? | No to both: `next_attempt` stays empty; RTO then re-attempt were both accepted | Every fix also books a re-attempt, read back first. Changes after a final write go to the desk |
| What does it reject? | Dates outside today..+3 or Sundays (`BAD_DATE`), unserved pincodes (`NOT_SERVICEABLE`) | Validate in code first (2-hour buffer); check the pincode before the read-back |
| How does the feed behave? | Insertion order; new NDRs at the end; writes close NDRs, so pages shift | Full read at start, tail poll every minute, hourly full re-read, dedupe by NDR id |
| Are sandbox NDRs safe to contact? | Test NDRs share one real-looking phone | Chat by AWB + last 4 digits; never message or call sandbox numbers. STOP is per TMS key, so one tenant's STOP can't silence another's |

## 4. Success metrics

**Pilot targets (4 weeks):** RTO 31% → below 24%, re-attempt success above 70%, median time to resolve under 2 hours.

Measured in the console from day 1 (eval conversations excluded):
- **Reach and resolution:** contacted, replied (against the desk's 35%), resolved by the bot, outcome mix, desk queue, median time to resolve.
- **Rescue and cost:** TMS-confirmed re-attempts, rescued %, ₹ AI cost per rescue, and RTO cost avoided (rescues × ₹150–200 × an assumed delivery rate, shown at 50/70/90%: a target, not a measurement).
- **Safety (target 0):** double bookings, messages after STOP, promises that reached a customer.

## 5. Scope

**In scope (built):**
- Intake by polling into a prioritised backlog; openers paced to what the TMS absorbs.
- A WhatsApp-style web chat (WebSockets) in English, Hindi, Hinglish and Tamil, one opener per reason; replies in Telugu or Kannada when the customer writes in them or asks; the graders' eval hooks reach the same engine.
- Outcomes: new slot; address fix with pincode check; prepaid with the payment link; RTO after a yes; STOP. Every write is read back first.
- One reminder after silence, then the desk. Anything out of scope goes to the desk.
- One rate-limited, prioritised, idempotent TMS write queue per key.
- Desk console: live list and filters, conversation view with the shipment timeline, takeover, desk bookings through the same queue, metrics, per-brand high-value threshold and prepaid switch (audited).
- An eval harness on the 300 samples (fake TMS for writes, real pincode checks).

**Out of scope:** refunds, discounts and free delivery (never offered); real WhatsApp or SMS sends; delivery tracking and courier-app changes; holiday calendars (only Sundays blocked); multi-shipment chats; a self-hosted model (the post-pilot answer for legal); outbound voice calls (deferred).

## 6. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Double or wrong re-attempt (courier penalties) | Idempotency key per NDR per action on every retry; each `200` compared with the request; a lost response is settled by reading the shipment. A later change goes to the desk |
| TMS slow, 500s, lost responses, 30/min limit | One worker per key under the limit, STOP and confirmed writes first, backoff with jitter, full pause on 429 |
| Personal data reaching the model | Code fills names and stored addresses; every number customers type becomes a placeholder before Sarvam; logs masked. Remaining: street words and numbers written as words |
| False promises | No discount tool; every reply checked for refund, discount and free-delivery wording in 4 languages and replaced on a match |
| STOP missed | Exact match in code before the model or desk, a tool for rewordings, and a send-time opt-out check under the conversation lock |

## 7. Open questions for the client

- **Karan:** default slot hours? When does a shipment return to the brand automatically? After a booked re-attempt, may we reschedule once more with a new key, and does it replace the first on the run sheet? Until then, changes go to the desk.
- **Ritu:** is the 30-minute target daytime only? Default brand rules (prepaid allowed, desk threshold)? Today: prepaid on, ₹1,500.
- **Legal:** are zero retention and number masking enough for the street and landmark words customers type?
