# Look inside the database

Moved out of the README on 25 Dec.

## Look inside the database

Every query below only reads. Replace `c_…` with a conversation id (the `conversation_id` a start call returns, `{{cid}}` in Postman) and `DLV…` with an AWB.

**Open a SQL prompt**

```bash
docker exec -it ndr-rescue-postgres-1 psql -U ndr ndr                     # laptop
ssh -t ndr-ec2 docker exec -it ndr-rescue-ec2-postgres-1 psql -U ndr ndr  # server
docker exec ndr-rescue-postgres-1 psql -U ndr ndr -c "SELECT count(*) FROM conversations;"   # one query, no prompt
```

Inside `psql`: `\dt` lists the tables, `\d conversations` shows a table's columns, `\x auto` folds wide rows, `\q` quits.

**What each table holds**

| Table | One row per | Key columns |
|---|---|---|
| `conversations` | chat with a customer | `id` (`c_…`), `state` (active, awaiting_confirm, writing, booked, returned, opted_out, desk, handoff_pending), `outcome`, `desk_reason`, `source` (eval, http, test, pacer), `staged_action`, `booking`, `silence_deadline`, `silence_stage` (waiting, reminded), `reminders_sent` |
| `messages` | message in or out | `direction` (in, out), `text` (what the customer saw or wrote), `safe_text` (what the model saw), `template_id` (empty when the model wrote it) |
| `events` | thing that happened (the timeline) | `type`, `actor`, `data` (ids and codes, never customer text) |
| `jobs` | TMS write (and its check) | `action` (reattempt, address, payment-mode, rto, opt-out), `status` (queued, sending, verifying, done, failed, cancelled), `idempotency_key`, `depends_on`, `last_error`, `result` |
| `ndrs` | failed delivery read from a TMS | `ndr_id`, `awb`, `reason_code`, `brand`, `city`, `preferred_language`, `new_arrival`, `last_seen_open_at` (the feed reader) |
| `opt_outs` | phone that opted out, per TMS key | `tms_key_id`, `phone`, `source` (`conversation:<id>` STOP or the bot, `desk:<agent>`, `tms:opted_out`), `at` |
| `costs` | model turn | `tokens_in`, `tokens_out`, `amount_inr` |
| `tms_keys` | TMS key we have seen | `id`, `kind` (own, eval, fake), `label`. Never select `secret` |
| `brands` | brand with its own rules (desk → Brands) | `name`, `high_value_threshold`, `high_value_check`, `prepaid_allowed`, `updated_by` |
| `settings` | setting the desk can change | `key` `quiet_hours` (`value`: `enabled`, `start`, `end`) or `voice_notes` (`value`: `enabled`), `updated_by`. Delete a row to go back to the default (`QUIET_HOURS` in `.env`; voice notes on), then restart the app |

**Conversations**

```sql
-- the 10 latest, with their shipment
SELECT c.id, n.awb, n.reason_code, c.source, c.language, c.state, c.outcome, c.desk_reason, c.created_at
FROM conversations c JOIN ndrs n ON n.id = c.ndr_pk ORDER BY c.created_at DESC LIMIT 10;

-- the conversations of one AWB
SELECT c.id, c.state, c.outcome, c.created_at
FROM conversations c JOIN ndrs n ON n.id = c.ndr_pk WHERE n.awb = 'DLV…' ORDER BY c.created_at;

-- the status of one conversation: what is staged, whether its write has landed
SELECT state, outcome, desk_reason, language, staged_action->>'action' AS staged,
       booking->>'settled' AS write, resolved_at
FROM conversations WHERE id = 'c_…';

-- how many are in each state
SELECT state, outcome, count(*) FROM conversations GROUP BY state, outcome ORDER BY count(*) DESC;

-- the desk queue, oldest first
SELECT id, desk_reason, created_at FROM conversations WHERE state = 'desk' ORDER BY created_at;

-- silence: who the timer acts on next, and what it does then (waiting = the reminder, reminded = the desk)
SELECT id, source, state, silence_stage, reminders_sent, silence_deadline FROM conversations
WHERE silence_deadline IS NOT NULL ORDER BY silence_deadline LIMIT 20;

-- the feed: NDRs stored per TMS key, new arrivals, and the latest full reads
SELECT tms_key_id, count(*) AS ndrs, count(*) FILTER (WHERE new_arrival) AS new, max(last_seen_open_at) AS last_seen
FROM ndrs GROUP BY tms_key_id;
SELECT at, data FROM events WHERE type = 'feed_read_done' ORDER BY id DESC LIMIT 5;

-- per source: contacted, booked, returned, desk, opted out
SELECT source, count(*) AS conversations,
       count(*) FILTER (WHERE state = 'booked') AS booked, count(*) FILTER (WHERE state = 'returned') AS returned,
       count(*) FILTER (WHERE state = 'desk') AS desk, count(*) FILTER (WHERE state = 'opted_out') AS opted_out
FROM conversations GROUP BY source;
```

**Messages**

```sql
-- the transcript, with the template behind each bot message
SELECT id, direction, template_id, left(text, 120) AS text FROM messages WHERE conversation_id = 'c_…' ORDER BY id;

-- what the model saw: digits as [PIN1], [N1], the name as [NAME]
SELECT direction, safe_text FROM messages WHERE conversation_id = 'c_…' ORDER BY id;
```

**Events (the timeline)**

```sql
-- one conversation
SELECT at, actor, type, data FROM events WHERE conversation_id = 'c_…' ORDER BY id;

-- one shipment, across all its conversations and TMS jobs
SELECT e.at, e.type, e.data FROM events e JOIN ndrs n ON n.id = e.ndr_pk WHERE n.awb = 'DLV…' ORDER BY e.id;
```

Useful `type`s: `staged`, `write_requested`, `job_queued`, `tms_request`, `tms_response`, `tms_retry_scheduled`, `job_cancelled`, `write_settled`, `pincode_checked`, `desk_item_created`, `opted_out` (`by`: `stop`, `opt_out_tool` or `desk`), `voice_notes_changed`, `voice_note_transcribed` / `voice_note_failed` (size and language only, never the words), `agent_turn` (rounds, guards, tools, tokens, ₹). Phase 3: `reminder_sent`, `reminder_deferred` (quiet hours), `read_back_restaged` (its slot had passed), `silence_escalated`, `resumed_after_handoff`, `feed_read_done`, `pacer_paused`, `pacer_resumed`.

**Jobs (TMS writes)**

```sql
-- every write for one AWB, in order: an address or payment-mode write comes before its re-attempt (depends_on)
SELECT id, action, status, attempts, idempotency_key, depends_on, last_error, result->>'code' AS code
FROM jobs WHERE awb = 'DLV…' ORDER BY id;

-- writes that are not done (waiting, retrying, failed, cancelled)
SELECT id, awb, action, status, attempts, last_error, updated_at FROM jobs WHERE status <> 'done' ORDER BY id DESC LIMIT 20;
```

**NDRs, opt-outs, costs, keys**

```sql
SELECT id, ndr_id, awb, reason_code, brand, preferred_language, city, ingested_at FROM ndrs WHERE awb = 'DLV…';

-- opt-outs (phone left out on purpose); before judging this should be 0 on the server
SELECT tms_key_id, source, at FROM opt_outs ORDER BY at DESC;

-- model cost of one conversation, and per day
SELECT count(*) AS model_turns, sum(tokens_in) AS tokens_in, sum(tokens_out) AS tokens_out, sum(amount_inr) AS inr
FROM costs WHERE conversation_id = 'c_…';
SELECT date(at AT TIME ZONE 'Asia/Kolkata') AS day, count(*) AS model_turns, round(sum(amount_inr), 4) AS inr
FROM costs GROUP BY 1 ORDER BY 1 DESC;

-- TMS keys, without the secret
SELECT id, kind, label, left(fingerprint, 12) AS fingerprint, created_at FROM tms_keys ORDER BY id;
```

The database holds real customer text (`messages.text`, `ndrs`). Don't paste query results into chats, tickets or AI tools.
