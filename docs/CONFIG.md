# Environment variables

Moved out of the README on 25 Dec.

## Environment variables

Two files, both git-ignored and never committed:

- `.env`: development, on your laptop. Template: [`.env.example`](../.env.example).
- `.env.prod`: production, on the EC2 server (`~/ndr-rescue/.env.prod`), with a copy on the laptop of whoever set it up. Template: [`.env.prod.example`](../.env.prod.example). Docker reads it when the containers start; it is never built into the image. See [docs/DEPLOY.md](DEPLOY.md).

**Phase 3 settings (every timing in seconds).** Defaults shown; set them short on the laptop to watch the silence flow in under a minute.

| Setting | Default | What it does |
|---|---|---|
| `REMINDER_DELAY_S` | 2700 | the customer's silence before the one reminder |
| `HANDOFF_DELAY_S` | 2700 | silence after the reminder (or after any later reply) before the no-reply step |
| `MAX_REMINDERS` | 1 | "One reminder. Then it comes to my team." |
| `TIMER_SCAN_S` | 30 | the longest the timer loop sleeps; it wakes at the earliest deadline anyway |
| `QUIET_HOURS` | `21:00-08:00` | IST; no reminders or openers then (empty = none). The desk handoff never waits. The starting value: once someone changes the night pause in the desk (top bar), the saved value in the `settings` table wins, also after a restart |
| `NO_REPLY_ESCALATION` | `desk` | the no-reply step; `voice` comes in Phase 7 |
| `INTERNAL_API_ENABLED` | false | `/api/conversations` (start, message, read). On for the laptop, off on EC2 |
| `INTAKE_ENABLED` | true | read our own key's feed page by page at startup, then the last pages every `POLL_INTERVAL_S` (60) and all of it every `FULL_READ_INTERVAL_S` (3600); `FEED_PER_PAGE` 50 |
| `PACER_NEW_ONLY` | false | with `PACER_ENABLED`: open only NDRs that arrive after the first full read and leave the backlog alone (the demo server: the sandbox's 2,000 sample NDRs). An NDR that arrives during a restart counts as backlog |
| `PACER_ENABLED` | false | open conversations for stored NDRs, most urgent first: one every `PACER_INTERVAL_S` (3), paused while our key has more than `PACER_MAX_QUEUE` (50) queued writes, at most `PACER_MAX_OPENERS` (0 = no cap). COD at or above `HIGH_VALUE_THRESHOLD` (1500) goes to the desk with no message. Off until customers can answer (Phase 4 web chat) |

**Phase 4 settings.** Defaults shown.

| Setting | Default | What it does |
|---|---|---|
| `CHAT_ENABLED` | false | the customer chat API and `/ws/chat` |
| `DESK_ENABLED` | false | the desk console API and `/ws/desk`; stays off unless `DESK_PASSWORD` is set too |
| `DESK_PASSWORD` | (none) | the shared desk password; each agent signs in with their own name |
| `DESK_TOKEN_SECRET` | (random per start) | signs the desk and chat tokens; set it so a restart doesn't sign everyone out |
| `DESK_TOKEN_TTL_S` · `CHAT_SESSION_TTL_S` | 43200 · 86400 | how long a desk sign-in and a chat session last |
| `CHAT_MAX_MISSES` · `CHAT_LOCKOUT_S` | 5 · 900 | wrong AWB / last-4 pairs before that AWB is locked, and for how long |
| `LOGIN_MAX_MISSES` | 10 | wrong desk passwords per IP before a lock (`CHAT_LOCKOUT_S`) |
| `CORS_ORIGINS` | localhost:5000 / 8080 | sites allowed to call the API from a browser (comma separated, no `*`); also the WebSocket origin check |
| `DEMO_NDR_ENABLED` | false | the desk's "+ Test NDR" button |
| `VOICE_NOTES_ENABLED` | false | the **starting value** of the desk's Voice notes switch (the desk's choice wins once made). The mic in the customer chat: a voice note (25 s at most) goes to Sarvam speech-to-text (`SARVAM_API_KEY`), and the text goes to the bot as the customer's message (the same path as typed text). The audio is not stored and can't be masked, so the page warns before every recording; set the Sarvam workspace to 0-day retention first |
| (desk) Voice notes on/off | `VOICE_NOTES_ENABLED` | wherever the chat is on and `SARVAM_API_KEY` is set, the desk's top bar has a **Voice notes** switch: on shows the mic in every chat; off hides the mic in every chat at its next refresh and refuses notes at once. Saved in the `settings` table (key `voice_notes`), audited as `voice_notes_changed` |
| `STT_MODEL` / `STT_MODE` | `saaras:v4` / `transcribe` | Sarvam's speech model, and the script of the text (`transcribe`: native script; `translit`: Latin; `codemix`: mixed) |
| `VOICE_NOTE_MAX_BYTES` | 1500000 | larger recordings are refused (413) |
| `RTO_COST_MIN_INR` · `RTO_COST_MAX_INR` · `ASSUMED_DELIVERY_SUCCESS` | 150 · 200 · 0.70 | the RTO-cost estimate on the Numbers page (0.70 is Ritu's target, not a measurement) |
