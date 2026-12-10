# Architecture

## Layers

```
 Browser                         Server (FastAPI, one process)
 ───────                         ─────────────────────────────
 index.html  dashboard ───────►  GET /api/call-plan, /api/outcomes, /api/retailers/{id}, /api/calls/{id}
 call.html   retailer's phone ─► POST /api/calls, /api/calls/{id}/turn, /api/calls/{id}/end
   mic, turn detection,               │
   barge-in, filler clip              ▼
                                 voice.py ─────────── Sarvam: Saaras STT, Bulbul TTS
                                      │
                                 agent.py ─ prompts.py ── llm.py ── Groq or OpenAI
                                      │  (tool calls)
                                 tools.py ── session.py (one CallSession per live call)
                                      │
                 ┌────────────────────┼─────────────────────┐
            planner.py          recommender.py          order.py      catalog.py, units.py
                 └────────────────────┼─────────────────────┘
                                 data.py (in-memory DataStore)     outcomes.py (JSON under outputs/)
                                      │
                          data/marico_synthetic_data.xlsx
```

Each layer only calls the one below it. `data.py` is the only module that knows the data is
an Excel file, `voice.py` the only one that knows about Sarvam, and `llm.py` the only one
that knows about Groq or OpenAI.

| Module | Job |
|---|---|
| `planner.py` | Who to call today, in what order, and who not to call |
| `recommender.py` | Due products with quantities; the one suggestion with social proof |
| `catalog.py`, `units.py` | Retailer's words → SKU and whole packs, or a question |
| `order.py` | The cart: validation, read-back, confirmation with stock reservation |
| `session.py` | One call's state: context, cart, transcript, flags |
| `tools.py`, `tool_schemas.py` | What the model can do, each step validated in Python |
| `prompts.py` | Two-stage system prompt (identity first, then full context) |
| `agent.py` | The tool-calling loop |
| `outcomes.py` | Orders, callbacks, tickets, samples, insights, transcripts as JSON files |
| `fillers.py` | Short acknowledgement and "ek second" clips, synthesised once at start-up |

## One call

1. **Start** (`POST /api/calls`). Do-not-call is refused. A `CallSession` is created: the
   retailer, their distributor's stock snapshot and their history are gathered
   (`build_call_context`, under 1 ms), and the replenishment list and suggestion are
   computed. Everything the call needs is ready before the first word.
2. **Greeting.** Hindi and English greetings are fixed lines, so the first words need no
   model call, only TTS. Other languages get one short model call.
3. **Identity.** Until the person confirms they are the owner, the system prompt holds only
   the shop name and language, and only five tools are offered (verify, callback,
   do-not-call, escalate, end). Other tools refuse with `identity_not_verified`.
   `verify_retailer(true)` switches the prompt to the full context in the same turn.
4. **Each turn** (`POST /api/calls/{id}/turn`), timed per stage:

   | Stage | What happens | Measured |
   |---|---|---|
   | STT | Saaras transcribes the clip, detects the language | ~0.4 s |
   | Agent | Model replies or calls tools; tools run in Python; repeat (max 4 rounds) | 1-3 s ¹ |
   | TTS | Bulbul speaks the reply in the language of its script | 1.1-1.7 s |

   ¹ One model request is ~0.6-1 s; a turn that looks up a product and adds it makes two
   or three. Measured on the scenario runs; see the README for how to reproduce.

   Empty or unclear speech never reaches the model's tools: the agent asks to repeat.
5. **Filler.** If the reply has not arrived 700 ms after the retailer stops, the call page
   plays a short acknowledgement ("हम्म", "अच्छा", "जी") in the call's language. Only if the
   wait passes 2.5 s, usually a product lookup, it adds "एक second का समय दीजिए", at most once
   a turn. The real reply follows. Short clips with no words in them are treated as
   background noise and ignored rather than answered with "please repeat".
6. **End.** When the model calls `end_call`, or the operator presses End, the transcript,
   outcome and flags are written to `outputs/calls/`. The dashboard picks them up.

## Prefetch, then read fast and write safe

- Everything about the retailer is fetched once, at call start, into the session. During
  the call no turn waits on a lookup.
- Stock quoted during the call comes from that snapshot, so the numbers stay consistent.
- Confirmation re-checks **live** stock and reserves it under a lock, line by line. If a
  line fails because another call took the stock, earlier lines are released, the order
  goes back to draft and the agent says what is now available.

## Guarantees enforced in code, not in the prompt

| Guarantee | Where |
|---|---|
| No history, prices or products before identity is confirmed | `prompts.system_prompt`, `tools.run_tool` |
| No out-of-stock SKU and no quantity above stock in an order | `order.Order._check`, `Order.confirm` |
| No confirmation without a full read-back and an answer from the retailer after it | `order.Order.confirm`, `tools.confirm_order` |
| Any change after read-back needs a new read-back | `order.Order._changed` |
| Box/case, vague or uneven quantities are asked, never converted | `units.resolve` |
| Same item unclear twice → a person takes over | `tools._clarify` |
| Unclear speech → ask again, no tool call | `agent._ask_to_repeat` |
| Unavailable product → next-day follow-up and review flag | `tools.report_unavailable` |
| No discount can be applied | no discount tool exists; requests become tickets |
| Suggestion made at most once, never after complaint, refusal or busy | `prompts._suggestion_text` |
