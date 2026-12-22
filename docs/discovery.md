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
| What fails, and how fixable is each kind? | NDR mix: not reachable 38%, address 23%, later delivery 14%, refused 13%, cash not ready 12%. Rescue rate in the 300 samples: later delivery 100%, cash 84%, address 79%, not reachable 50%, refused 0% | Work NDRs in priority order: reason first, then attempt 2 before attempt 1, then newest first. New NDRs jump the queue. Refused NDRs go last but are still contacted, because a quick RTO confirmation saves a wasted trip. |
| Which language? | 31% of NDRs have no preferred language. Every NDR that has one matches its city (Chennai and Coimbatore → Tamil; Bengaluru, Pune and Hyderabad → English; northern cities → Hindi) | Language = NDR preference, else city. Then mirror the language and script of the customer's reply. Never guess from the name. |
| When do failures happen? | Spread across 24 hours. 45% happen between 21:00 and 08:00 IST | Quiet hours apply to messages we start. Replies to customers who write to us go out at any hour. |
| Does the TMS stop double bookings? | Same Idempotency-Key → one booking. **A new key on the same AWB → a second booking in the timeline** | One key per NDR per action, saved before the first attempt and reused on every retry, including desk retries |
| Does an address fix or a prepaid switch schedule a delivery? | No. Both leave `next_attempt` empty and the NDR open | Every address or prepaid fix also books a re-attempt. The earliest valid slot is included in the read-back. |
| Does the TMS block contradictory writes? | No. An RTO followed by a re-attempt on the same AWB were both accepted | Write immediately after the customer confirms. Any change after a final write goes to the desk. |
| What does the TMS reject? | Dates outside today to today+3 calendar days, or Sundays → `422 BAD_DATE`. Unserviceable pincodes → `422 NOT_SERVICEABLE`. The pincode endpoint returns valid/serviceable but no city, and can time out | Validate dates and pincodes in code before writing. Never retry a 422. |
| How does the feed behave? | Ordered by insertion, not time. New NDRs are added at the end. Any write closes the NDR, so pages shift | One full read at startup, then poll the last pages every minute and deduplicate by NDR id |
| Are sandbox test NDRs safe to contact? | Test NDRs reuse real-looking seed phone numbers | Chats are keyed by NDR id. Never message or call sandbox numbers; voice calls go to a test number. |

## 4. Success metrics

**Pilot targets (4 weeks):** RTO on pilot brands from 31% to below 24%, re-attempt success above 70%, median time to resolve under 2 hours.

**Measured from day 1 in the ops console:**

- **Reach:** % of NDRs contacted within 30 min (daytime), and reply rate against the desk's 35%.
- **Resolution:** % resolved by the bot, outcome mix, median time to resolve, size of the desk queue.
- **Rescue:** re-attempts confirmed by the TMS, and rescued %.
- **Cost:** ₹ per rescued shipment (model tokens plus channel fees), against the ₹10 limit.
- **Safety (all targets are 0):** double bookings, messages sent after STOP, and promise-filter hits that reached a customer.
- **Estimated RTO cost avoided:** rescues × ₹150–200 × delivery success rate. "Rescued" means a re-attempt was booked, because the sandbox does not report whether delivery succeeded.

## 5. Scope

**In scope:**

- **Intake:** NDRs are read by polling (webhook optional) and worked through a prioritised backlog.
- **Chat:** a WhatsApp-style web chat in English, Hindi, Hinglish and Tamil, with an opening message for each failure reason.
- **Outcomes:**
  - new slot
  - address fix with pincode check and landmark, plus a re-attempt
  - switch to prepaid, plus a re-attempt
  - RTO confirmation
  - STOP
- **Follow-up:** one reminder, then hand to the desk. No messages we start between 21:00 and 08:00.
- **TMS writes:** one rate-limited, prioritised, idempotent queue per TMS key.
- **Ops console:**
  - live list with filters
  - conversation view with a per-shipment event timeline
  - takeover
  - metrics
  - per-brand toggles (audited)
  - every timing editable
- **Evaluation:** eval harness on the 300 samples, plus the eval hooks.
- **Bonus:** outbound voice call for customers who don't reply after the reminder (to a test number only).

**Out of scope:**

- Refunds, discounts and free delivery. These are never offered.
- Real WhatsApp/SMS sends to customer numbers.
- Tracking delivery outcomes, and changes to the courier app.
- Holiday calendars beyond an admin-editable list of blocked dates.
- Conversations covering several shipments: one conversation per NDR, and the seed data has no shared phones.
- A self-hosted model. This is the post-pilot answer for legal.

## 6. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Double re-attempt, which gets the courier penalised | Idempotency key per NDR per action. Same key on every retry. If retries run out, check `GET /shipments/{awb}` before reporting a failure. |
| TMS is slow, returns 500s, loses responses, allows 30/min | One worker per key at ~26/min. Priority order: STOP and confirmed writes first, polling last. Backoff with jitter. The whole queue pauses on a 429. A timeout is treated like a 500. |
| PII reaching the model | Names, phones and stored addresses are filled into templates by code. Every number in customer text becomes a placeholder before Sarvam and is restored afterwards. Zero retention. Logs are masked. Remaining risk: street and landmark words still reach the model. |
| False promises | The model has no discount tool. Every reply is checked for refund, discount and free-delivery wording in all 4 languages, and replaced with a template if it matches. |
| STOP missed or ignored | Exact-match check in code before the model or the desk sees the message, plus an agent tool for reworded opt-outs. The opt-out list is checked at send time, under a per-conversation lock. |
| Backlog floods the TMS | Opening messages are paced at about 15–20 per minute, the rate the TMS can absorb in writes |

## 7. Open questions for the client

- **Karan:**
  - What are the hours of the morning, afternoon and evening slots?
  - Do couriers run on 25 Dec?
  - After how many days or attempts does a shipment go back to the brand automatically?
- **Ritu:**
  - Is the 30-minute target for daytime only?
  - Brand rules: is prepaid allowed? Above what order value should a case go to the desk?
- **Legal:** are zero retention and placeholder masking acceptable for street and landmark text that customers type?
