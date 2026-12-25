# HTTP endpoints

Moved out of the README on 25 Dec.

## HTTP endpoints

Start the server (above). Responses are `{"conversation_id", "messages": [{"text"}]}` to start and `{"messages": [{"text"}]}` per message; errors are `{"error": "..."}`.

| Endpoint | When | Body |
|---|---|---|
| `POST /api/eval/conversations` | `EVAL_HOOKS_ENABLED=true` (else 404) | `{"awb", "tms_api_key"}`: reads the NDR with that key; every write of the conversation uses it |
| `POST /api/eval/conversations/{id}/messages` | same | `{"text"}`: answers after the turn is acted on, including the TMS write (holding message after `TURN_TIMEOUT_S`, default 60) |
| `POST /api/conversations` | `INTERNAL_API_ENABLED=true` (else 404; off on EC2) | `{"awb"}`: same, on our own key (`TMS_API_KEY`) |
| `POST /api/conversations/{id}/messages` | same; with only `TEST_MODE_ENABLED`, test conversations only | `{"text"}`, for internal, paced and test-mode conversations |
| `GET /api/conversations?awb=…` | `INTERNAL_API_ENABLED=true` | our own key's conversations, newest first (all of them without `awb`; `limit`, default 50) |
| `GET /api/conversations/{id}` | same | state, desk reason, `silence_deadline`, `reminders_sent`, and every message with its template id. A reminder only shows up here (the timer sends it, not a reply) |
| `POST /api/test/conversations` | `TEST_MODE_ENABLED=true` (else 404; never on EC2) | `{"case": {"reason_code", "language", "city", "brand", "today"}}`: a conversation on its own in-memory fake TMS, "today" pinned (default Tue 22 Dec 2026 10:00 IST) |
| `GET /api/test/conversations/{id}/tms-calls` | same | the TMS calls the bot made in that conversation |
| `GET /api/test/conversations/{id}` | same | state, outcome, desk reason, language, model turns, ₹ cost, `now`, `silence_deadline`, `reminders_sent`, and the messages with their template ids |
| `POST /api/test/conversations/{id}/advance` | same | `{"seconds": N}`: moves that conversation's "now" (and its fake TMS's) forward, then does what the silence timer would. Returns only the messages it sent |

To try the whole loop by hand, see [Testing with Postman](TESTING.md#testing-with-postman).
