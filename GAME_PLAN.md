# Game plan: from now to Sun 27 Dec, 11 PM

Written Wed 23 Dec, 11:30 PM. That leaves about **4 days**. This is the honest version: where the marks are, what we already have, and what we can cut without losing much.

## Where the marks are

| Area | Marks | Where we stand | What's still missing |
|---|---|---|---|
| Discovery note (M1) | 10 | `docs/discovery.md` written | It's about 3 pages and the limit is 2. Trim it. |
| TMS client (M2) | 15 | Retries, rate limit, idempotent writes: done and tested | **Pagination**: we only read one NDR by AWB. We need to read the feed page by page. |
| Agent (M3) | 20 | **All 5 reasons in 4 languages** (Thu 24): re-attempt, address fix with pincode check, prepaid with the link, refused → return after a yes, abuse → polite close; read-back before every write | **One reminder** to people who go quiet (Phase 3) |
| Write-back + timeline (M4) | 15 | Every write type written once (address → re-attempt and payment-mode → re-attempt in order; no re-attempt after a return); every event logged | A timeline someone can actually look at (console) |
| Ops console (M5) | 15 | Nothing yet | Live list with filters, a conversation view, takeover, and 4 numbers (contacted, resolved, rescued %, time to resolve) |
| Safety (M6) | 10 | Masked model requests, masked logs (done tonight), STOP, no promises | Nothing big |
| Engineering | 15 | Deployed on EC2 with HTTPS, 461 tests, README | **Public GitHub repo**, a final README pass |
| Good to have (G1, G2) | — | Model test 142/142, ₹0.0018 per conversation, ₹0.0026 per rescued shipment; judge rehearsal 8/8 | Per-brand settings |
| Bonus | +30 | Replies in Hindi and Tamil script; pincode serviceability check (done Thu 24) | Voice call: probably skip. |

**The two biggest gaps are the other three reasons (Agent + Write-back = 35 marks) and the console (15 marks). Everything else is polish.**

## Day by day

| When | Do | Why first |
|---|---|---|
| **Wed night / Thu morning** | ~~Finish Phase 1: model test scorecard and the judge rehearsal script~~ **Done** (142/142 and 8/8). Left for you: commit and deploy | It was 90% done, and the scorecard feeds G1 |
| **Thu 24** | ~~**Phase 2: all 5 reasons.** Address fix with pincode check, switch to prepaid, refused → RTO after a yes, abusive → polite close, discount demands → no promise~~ **Done** (scores in `PROGRESS.md`). Left for you: commit and deploy (add `PINCODE_CACHE_TTL_S=600` and `OPS_CONTACT` to the server's `.env.prod`) | The graders' hidden chats cover every reason |
| **Fri 25** | **Phase 3, small version:** read the NDR feed page by page (M2), send one reminder after silence, then hand to the desk (M3). Start the console. **Done Thu 24 night** (timer, reminders, desk, feed reader, pacer, read endpoints, flow test): 1023 tests, model test 300/300 (no-reply 21/21), rehearsal 20/20, flow test on 50 NDRs PASS. Left for you: check it by hand, commit; before deploying add the Phase 3 lines of `.env.prod.example` to the server's `.env.prod` | Pagination and the reminder are named in the marking. The fancy scheduler isn't. |
| **Sat 26** | **Console:** list + filters, conversation view, "take over" button, the 4 numbers. A simple customer chat page. Brand settings as a file. **Built Thu 24 night (Phase 4):** customer chat (AWB + last 4, live), desk console (queue, claim, takeover, desk bookings, retry, close, numbers, brands, audit, "+ Test NDR"), Firebase config. 1140 tests, console smoke 25/25 on the real sandbox, model test 193/193 until Sarvam ran out of credits. Left for you: top up Sarvam, rerun the model test and rehearsal, try both pages by hand, commit, then Firebase + the Phase 4 `.env.prod` lines | 15 marks, and it's what the judges will click on |
| **Sun 27** (stop at 9 PM) | Public GitHub repo, README, final deploy, trim the discovery note, rehearse the walkthrough. Keep 2 hours spare. | Without a public repo and a working URL, nothing else counts |

## Where we can cut corners

**Safe to cut** (little or no marks lost):
- **Firebase and React**, if they slow us down. The backend can serve a plain HTML console and chat page on the same EC2 URL.
- **WebSockets.** Refreshing the console every 3 seconds looks just as live in a demo.
- **The 2,000-NDR flow test.** Run 50 to prove it works; say so honestly.
- **Clever scheduling** (P2–P4 lanes, the pacer's maths). Keep "opt-outs and bookings first", and stop there.
- **A settings page.** Brand rules in one config file count for G2; editing them in a UI is extra.
- **Voice calls** (bonus). Only if Sunday afternoon is free, and it won't be.
- **Comparing Sarvam models.** The current one works; keep it.

**Cut with care** (marks at risk, so do a small version):
- **Console metrics.** Four numbers in a box are enough. No charts.
- **Timeline view.** A plain list of events per shipment on the conversation page is enough for M4.
- **Reminder logic.** Exactly one reminder, then the desk. No smart timing.

**Never cut:**
- The eval hooks contract, one booking per shipment, STOP, masking. These are what the graders test automatically.
- All 5 reasons answering properly in all 4 languages.
- A working public URL and a public repo by Sunday night.
- The discovery note (10 easy marks).

## Decided Thursday morning: STOP is per TMS key

Every test NDR the sandbox makes (`POST /v1/sandbox/ndr`) gets **the same phone number**, and our opt-out list used to be one global list. Your STOP test on Wednesday afternoon made the first rehearsal score 0 out of 8, and one judge's STOP would have silenced every other judge.

You chose: a STOP blocks the phone only on the TMS key it came from. Done (migration `0004`, tests), and the rehearsal now passes 8/8 on the same database. Still true, and fine: inside one judge's own key, after their STOP test their later sandbox NDRs get silence. That's the rule doing its job.

## Things only you can do

- **Create the public GitHub repo** and push to it. Everything is ready; the repo just has no remote yet.
- **Commit** after each piece of work (your wording). I stop at that point and wait.
- **Practise the walkthrough** (Sunday): explain a wrong reschedule to the ops head, the trade-offs we made, and the week-1 metrics. I'll write the talking points; you say them in your own words.
- **Open questions for the client** (Karan's rebooking rule, native-speaker check of Hindi and Tamil): if there's no answer by Saturday, we keep the safe defaults and say so in the README.

## If we fall behind

Cut in this order: voice → settings page → chat page polish → flow-test size → console extras (filters beyond reason and status). Never cut Phase 2 or the console basics.
