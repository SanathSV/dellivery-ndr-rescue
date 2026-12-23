# Discovery note: Dellivery NDR rescue pilot

**Author:** Forward deployed engineer (5-day placement) · **Date:** 22 Dec 2026
**Inputs:** client brief, kick-off call, 2,000 NDR events, 300 sample conversations, and my own hands-on probing of the TMS sandbox (separate test key, not production data).

## 1. Users

| User | What they need from this pilot |
|---|---|
| Ritu Malhotra, Head of Last-Mile Ops | RTO rate down, a rescued count, and ₹ cost per rescued shipment (above ₹10 needs a story for finance) |
| Fatima, NDR desk lead, plus 40 agents in Gurugram | See every conversation, take over any of them, receive the cases the bot can't close |
| Karan, TMS engineer | Don't break the TMS, never double-book a re-attempt |
| Customers (cash-on-delivery buyers) | Contacted in their own language, a quick fix, no spam |
| Brands | Lower RTO, and no refund or discount promises made in their name |
| Couriers | The outcome on their next run, never the same shipment twice |
| Legal | No phone numbers or addresses in third-party AI logs; STOP is honoured |

## 2. Today's process

About 18% of cash-on-delivery shipments fail the first attempt (an NDR). The desk calls customers from a spreadsheet and reaches about 35% of them, usually after the courier has already marked the shipment for return. Each return (RTO) costs the brand ₹150–200 in two-way freight, and RTO on pilot brands is 31%. **The core problem is speed and reach, not desk skill.**

## 3. What I asked, and what I found

| Question | Finding | Design consequence |
|---|---|---|
| What fails, and how fixable is each kind? | Not reachable 38%, address 23%, later delivery 14%, refused 13%, cash not ready 12%. Rescued in the 300 samples: later delivery 100%, cash 84%, address 79%, not reachable 50%, refused 0% | Priority: new NDRs first, then by reason, then attempt 2 before attempt 1, then newest. Refused go last but are still contacted, since a quick RTO saves a wasted trip. |
| Which language? | 31% have none. Every NDR with one matches its city (Chennai and Coimbatore → Tamil; Bengaluru, Pune and Hyderabad → English; the north → Hindi) | NDR preference, else city, then mirror the customer's reply. Never guess from the name. |
| When do failures happen? | Spread across 24 hours. 45% happen between 21:00 and 08:00 IST | Quiet hours apply to messages we start. Replies to customers who write to us go out at any hour. |
| Does the TMS stop double bookings? | Same Idempotency-Key → one booking. **A new key → a second booking.** Same key with a *different* date after a success → `200` with the **old** booking, and the change is silently ignored. A `422` is not stored under the key | One key per NDR per action, saved before the first try and reused on every retry. Check every `200` against the request. If retries run out, check `GET /shipments/{awb}`: if it matches, mark done, otherwise send to the desk. Changes of mind after a write go to the desk. |
| Does an address fix or a prepaid switch schedule a delivery? | No. Both leave `next_attempt` empty and the NDR open | Every address or prepaid fix also books a re-attempt. The earliest valid slot is included in the read-back. |
| Does the TMS block contradictory writes? | No. An RTO followed by a re-attempt on the same AWB were both accepted | Write immediately after the customer confirms. Any change after a final write goes to the desk. |
| What does the TMS reject? | Dates outside today to today+3 calendar days, or Sundays → `422 BAD_DATE`. Unserved pincodes → `422 NOT_SERVICEABLE`. The pincode endpoint gives no city and can time out | Validate in code first (2-hour buffer, slot hours from admin). On `BAD_DATE`, move to the next working day and tell the customer. On `NOT_SERVICEABLE`, ask again. Other 4xx go to the desk. |
| How does the feed behave? | Ordered by insertion, not time. New NDRs are added at the end. Any write closes the NDR, so pages shift | One full read at startup, then poll the last pages every minute and deduplicate by NDR id |
| Are sandbox test NDRs safe to contact? | Test NDRs reuse real-looking seed phone numbers | Chats are keyed by NDR id. Never message or call sandbox numbers; voice calls go to a test number. |

## 4. Success metrics

**Pilot targets (4 weeks):** RTO on pilot brands from 31% to below 24%, re-attempt success above 70%, median time to resolve under 2 hours.

**Measured from day 1 in the ops console:**

- **Reach:** % contacted within 30 min (daytime), and reply rate against the desk's 35%.
- **Resolution:** % resolved by the bot, outcome mix, median time to resolve, desk queue size.
- **Rescue:** re-attempts confirmed by the TMS, and rescued %. "Rescued" means booked; the sandbox doesn't report delivery.
- **Cost:** ₹ per rescued shipment (model tokens plus channel fees), against the ₹10 limit.
- **Safety (target 0 for each):** double bookings, messages after STOP, promises that reached a customer.
- **Estimated RTO cost avoided:** rescues × ₹150–200 × assumed delivery success.

## 5. Scope

**In scope:**

- **Intake:** NDRs are read by polling (webhook optional) and worked through a prioritised backlog.
- **Chat:** a WhatsApp-style web chat over WebSockets in English, Hindi, Hinglish and Tamil, with an opening message for each failure reason. Scripts (test runner, simulator, graders' eval hooks) use an HTTP turn endpoint. Both doors lead to the same engine.
- **Outcomes:** new slot; address fix (pincode check, landmark) plus a re-attempt; switch to prepaid plus a re-attempt; RTO confirmation; STOP.
- **Follow-up:** one silence deadline per conversation, reset by every bot message that needs an answer. When it passes: one reminder, then hand to the desk. No messages we start between 21:00 and 08:00. Anything out of scope goes to the desk.
- **TMS writes:** one rate-limited, prioritised, idempotent queue per TMS key.
- **Ops console:** live list with filters; conversation view with a per-shipment event timeline; takeover; metrics; desk queue with reason badges; audited per-brand settings (allowed actions, high-value threshold, tone, languages); every timing and slot hour editable.
- **Evaluation:** eval harness on the 300 samples (fake TMS for writes, real pincode checks), plus the eval hooks.
- **Bonus, built last:** outbound voice call for customers who don't reply after the reminder (to a test number only, never for eval conversations).

**Out of scope:**

- Refunds, discounts and free delivery. These are never offered.
- Real WhatsApp/SMS sends to customer numbers.
- Tracking delivery outcomes, and changes to the courier app.
- Holiday calendars. Only Sundays are blocked, per the brief; an unknown closure shows up as `BAD_DATE`.
- Conversations covering several shipments: one conversation per NDR, and the seed data has no shared phones.
- A self-hosted model. This is the post-pilot answer for legal.

## 6. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Double or wrong re-attempt, which gets the courier penalised | Idempotency key per NDR per action, with the same key on every retry. Every `200` is compared with the request. If retries run out, check `GET /shipments/{awb}` before reporting a failure. A later change of booking goes to the desk, never a second write. |
| TMS is slow, returns 500s, loses responses, allows 30/min | One worker per key at ~26/min, with priority (STOP and confirmed writes first, polling last), backoff with jitter, and a full pause on 429. A timeout counts as a 500. Opening messages are paced to what the TMS can absorb. |
| PII reaching the model | Code fills in names, phones and stored addresses. Every number in customer text is swapped for a placeholder before Sarvam and restored after. Zero retention, masked logs. Remaining risk: street and landmark words. |
| False promises | No discount tool. Every reply is checked for refund, discount and free-delivery wording in all 4 languages, and replaced with a template on a match. |
| STOP missed or ignored | Exact-match check in code before the model or desk sees the message, plus an agent tool for rewordings. Opt-out is checked at send time under a per-conversation lock. |

## 7. Open questions for the client

- **Karan:**
  - What hours should the morning, afternoon and evening slots default to? They are editable in admin.
  - After how many days or attempts does a shipment go back to the brand automatically?
  - If a customer changes their mind after we've booked a re-attempt, can we send one more reschedule (with a new key)? Does the second booking replace the first on the courier's run sheet, or does the courier get both? Until we know, changes go to the desk.
- **Ritu:**
  - Is the 30-minute target for daytime only?
  - Default brand rules: is prepaid allowed? Above what order value should a case go to the desk?
- **Legal:** are zero retention and placeholder masking acceptable for street and landmark text that customers type?
