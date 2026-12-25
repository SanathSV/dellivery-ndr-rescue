# Walkthrough: talking points

Say these in your own words. Each part is short on purpose: lead with the point, then show it.

## 1. The demo (5 minutes)

1. **Desk** (https://india-ai-open.web.app/desk): sign in. "This is Fatima's view: every conversation, live."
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
