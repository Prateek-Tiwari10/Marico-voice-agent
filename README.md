# Marico GT Voice Agent

Prototype of a voice telecalling agent for Marico's General Trade channel. Each day it works
out which kirana and general stores are due to reorder, calls them in their own language,
reminds them of their last order, takes the order by voice, checks it against the
distributor's stock, reads it back, gets a clear yes and writes an order record. It
handles callbacks, complaints, discount requests, out-of-stock items, wrong numbers and
do-not-call requests, and offers one relevant new product per call with a free sample.

The model handles the conversation; Python decides every price, stock check, quantity and
order state.

## Live demo

URL: https://marico-voice-agent.onrender.com

- The access code is shared separately. The page asks for it once and remembers it in
  that browser, for both the dashboard and the call page. A link ending in `?code=...`
  skips the question.
- Use Chrome and headphones, as for a local run.
- Data resets when the service restarts: call outcomes, transcripts and stock changes are
  kept only while the service is running. The free plan also sleeps when idle, so the first
  request after a pause takes up to a minute.

## Setup

Python 3.11+.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Fill in `.env`:

| Variable | Needed for |
|---|---|
| `SARVAM_API_KEY` | Speech-to-text and text-to-speech (voice calls) |
| `OPENAI_API_KEY` + `LLM_PROVIDER=openai` | The LLM: OpenAI gpt-4.1-mini (tested on all 19 scenarios) |
| `GROQ_API_KEY` | Optional: Groq gpt-oss-120b instead, with `LLM_PROVIDER=groq` |

A free Groq key is limited to 8,000 tokens a minute, which is about one agent turn a minute.
Use OpenAI or a paid Groq tier for real calls and for the scenario run.

## Run

```bash
uvicorn app.server:app --reload
```

Open http://127.0.0.1:8000 in Chrome. Use headphones so the agent's voice does not reach
the microphone.

- **Dashboard** (`/`): three columns. In the middle, every shop due today grouped by its
  calling window (10–12, 12–2, 3–5, 5–7), highest priority first inside each window. On the
  left, failed calls (wrong person, escalation, complaint or flagged for review; click for
  the transcript) and follow-ups (callbacks, next-day product updates, samples, tickets,
  market insights). On the right, the do-not-call shops with the reason. Shops not yet due
  are in a folded list under the queue. Click a retailer's name for their history,
  suggested order and suggestion.
- **Call** (`/call.html?retailer=R011`): press **Call** on a dashboard row. The browser plays
  the shop owner's phone: speak, pause, and the agent replies. The live order panel shows
  items, quantities and value; the outcome and order record appear when the call ends.

## Deploy on Render

Create a **Web Service** from this repository (Python runtime; `.python-version` pins 3.11).

| Setting | Value |
|---|---|
| Build command | `pip install -r requirements.txt` |
| Start command | `uvicorn app.server:app --host 0.0.0.0 --port $PORT` |
| Health check path | `/api/health` |

Environment variables:

| Variable | Value |
|---|---|
| `SARVAM_API_KEY` | Sarvam key (speech) |
| `OPENAI_API_KEY` | OpenAI key, with `LLM_PROVIDER=openai` |
| `LLM_PROVIDER` | `openai`, or leave unset and set `GROQ_API_KEY` for Groq |
| `GROQ_API_KEY` | Only if using Groq |
| `DEMO_ACCESS_CODE` | Any code; every `/api/*` call except `/api/health` must send it |

Render builds whatever is on `main` when the deploy starts. `outputs/` is created at start-up
on the service's temporary disk.

## Demo flow

1. Open the dashboard. 27 retailers are due today, grouped by calling window; the three
   do-not-call retailers are on the right and those not yet due are folded below.
2. Click a retailer to see their last orders, the suggested quantities and the one
   suggestion with its social proof ("3 other shops in Lucknow buy ...").
3. Press **Call** (R041 Jaipur is a good one: its distributor is out of Saffola Gold).
4. Confirm you are the owner: "Haan ji, main hi bol raha hoon."
5. Order something: "Parachute 500 ml 10 piece bhej dijiye."
6. Ask for an unavailable product: "Saffola Gold 1 litre 5 piece." The agent says it is not
   available, offers one alternative, and books an update call for tomorrow at the same time.
7. Say you need nothing else. The agent pitches one new product with the count of nearby
   shops selling it and offers a free sample. Accept or refuse.
8. The agent reads back the full order with the total. Correct something, or say "haan, confirm".
9. Back on the dashboard: the order, the next-day follow-up and the sample request are
   there, and the call is under failed calls on the left because it needs review.

## Tests

```bash
pytest                            # data, planner, recommender, order, tools, guards (no keys)
python scripts/run_scenarios.py   # the 19 call scenarios CS01-CS19 against the live model
python scripts/run_scenarios.py --only CS03,CS17 -v   # selected scenarios, with transcripts
```

The scenario runner plays scripted retailer lines for each scenario and checks the final
state (orders, callbacks, tickets, flags, samples), not the wording. Each scenario writes
to its own scratch folder and starts from fresh stock. Model replies vary between runs; the
guards that the pass criteria depend on are in code, so runs are 19/19 or close to it.

## Terminal chat

```bash
python scripts/chat.py            # calls the top retailer in today's plan
python scripts/chat.py R041 -v    # a given retailer, showing tool calls
```

Same agent, tools and prompts as a voice call, typed instead of spoken.

## Other checks

```bash
python -m app.data                     # load the workbook, print a summary and data issues
python -m app.planner                  # print today's call plan
python scripts/match_test.py --text    # product and quantity understanding on written lines
python scripts/match_test.py           # the same on recorded audio in tests/audio/
```

## Outputs

Everything a call produces is written as JSON under `outputs/` (not committed):
`orders/`, `callbacks/`, `tickets/`, `samples/`, `do_not_call/`, `insights/`, and `calls/`
with the full transcript of every call and whether it needs review.

## Docs

- [Architecture](docs/architecture.md): layers, one call through the system, timings
- [Business logic](docs/business_logic.md): who to call, what to offer, order rules,
  escalation, review flags, business impact
- [Decisions](docs/decisions.md): every stack choice, the alternatives and why not
- [Scaling](docs/scaling.md): from this prototype to 5 lakh calls a day
