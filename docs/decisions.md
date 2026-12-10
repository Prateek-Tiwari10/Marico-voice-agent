# Decisions

Each choice lists the reason, the alternatives considered and why they were not picked.

## Python 3.11+

- **Reason:** fastest language to build in for this problem; the best ecosystem for LLM APIs,
  speech services and data handling.
- **Alternatives:** Node.js / TypeScript.
- **Why not:** would work for the server and voice parts, but the data and recommendation logic
  is simpler with pandas, and one language keeps the project easy to follow.

## Data: pandas + openpyxl, loaded once into memory

- **Reason:** the data is small (100 retailers, 20 SKUs, 1,000 history rows) and arrives as Excel.
  The workbook is read once at startup into plain dictionaries keyed by ID, so every lookup
  during a live call is a dictionary access. Anyone can open the same file to check a result.
- **Alternatives:** SQLite, PostgreSQL, an ORM; querying pandas DataFrames on every lookup.
- **Why not:** a database adds schema, migrations and a load step without changing any behaviour
  at this size. DataFrame filtering per lookup is slower and hides the record shape; typed
  records (`Product`, `Retailer`, `PurchaseRecord`, `StockRecord`) make the rest of the code
  plain Python. All data access goes through `app/data.py`, so replacing the workbook later
  changes one file.

## Data split by size and change rate

| Data | Real-world size | Changes | Prototype | Production |
|---|---|---|---|---|
| Product catalogue + indexes | Hundreds of SKUs | Rarely | RAM at startup | RAM at startup |
| Retailers, preferences, history | Lakhs of outlets | Daily | RAM | Database, fetched per call |
| Distributor inventory | Medium | Often | RAM | Cache per distributor (e.g. Redis), refreshed |

## Prefetched call context; read fast, write safe

- **Reason:** `build_call_context()` gathers the retailer, their distributor's stock and their
  history before the call starts, so the first turns need no lookups and no extra LLM round
  trips. Stock in the context is a snapshot, so the figures quoted stay consistent for the
  call. On confirmation, stock is re-checked against live inventory and deducted with
  `reserve_stock()`, which never lets stock go negative and is guarded by a lock.
- **Alternatives:** look everything up on demand during the call; deduct stock when an item
  is added to the cart.
- **Why not:** on-demand lookups add latency to live turns. Deducting on add would hold stock
  for carts that are never confirmed.

## Data quality is checked, not assumed

- **Reason:** the workbook has known inconsistencies (README row counts, a do-not-call retailer
  used in the sample call, out-of-stock pairs, no box-to-piece conversion). The loader reports
  these on startup instead of failing, and fails only when a sheet or column is missing.
- **Alternatives:** fix the workbook by hand; ignore the issues.
- **Why not:** editing the source data hides problems a real integration would also face;
  ignoring them would let the agent make promises the data cannot back.

## Voice: Sarvam (Saaras STT, Bulbul TTS)

- **Reason:** built for Indian languages and code-mixed speech. Saaras covers all ten retailer
  languages, auto-detects the language per turn (so a Hindi-to-English switch is picked up) and
  accepts brand names as hints. Code-mix mode writes English words in Latin script and Hindi in
  Devanagari, which Bulbul reads back naturally.
- **Alternatives:** browser Web Speech API; Groq Whisper; Google / Azure speech.
- **Why not:** browser speech is free but weak on Hinglish and differs by browser; Whisper is
  fast but less accurate on Indian code-mixed speech and has no Indian voices for output;
  the large clouds work but need more setup for a weaker Indic voice.
- **Known gap:** Bulbul has no Assamese voice. The agent asks Assamese-speaking retailers
  whether Hindi or Bengali is comfortable.

## REST per turn first, streaming later

- **Reason:** one request per turn (audio in; transcript, reply and audio out) is easy to debug,
  and every stage is timed from the first version so each later speed-up is measurable.
- **Alternatives:** streaming STT and TTS over WebSockets from the start.
- **Why not:** more moving parts before the conversation itself is proven.

## LLM: OpenAI gpt-4.1-mini, Groq gpt-oss-120b as a switch

- **Reason:** a phone turn needs reliable tool calls and natural Hinglish. gpt-4.1-mini
  passed all 19 test scenarios and the live demo runs on it. At $0.40 input and $1.60 output
  per million tokens it costs about ₹1.5 per call.
- **Why Groq is still there:** Groq serves gpt-oss-120b in ~0.6 s per request, faster than
  OpenAI, with the same API shape. But its free tier allows 8,000 tokens a minute, and one
  agent turn sends two or three requests of ~2.5k tokens, so a free key throttles to about
  one turn a minute and stalls a live call. On a paid tier it is a good option.
- **Switching is one setting:** `LLM_PROVIDER=openai` or `groq`, with no other code change.
  Each provider has a fallback model (gpt-4o-mini, gpt-oss-20b), and when both of one
  provider's models fail the other provider's are tried, so an OpenAI account with no credit
  left falls back to Groq's free models instead of dropping the call. A provider that reports
  no credit or a refused key is skipped for 10 minutes, so later turns do not wait on it.
- **Alternatives:** larger hosted frontier models; a self-hosted open model.
- **Why not:** larger models are slower and several times the cost per turn for short,
  tool-driven replies; self-hosting adds GPU infrastructure a prototype does not need.

## No agent framework: a hand-written tool-calling loop

- **Reason:** `app/agent.py` is about 150 lines: send messages and tool schemas, run the tool
  calls in Python, append results, repeat (at most four rounds). Every step is visible and
  testable, and the system prompt is rebuilt each round so it can change stage the moment the
  retailer's identity is confirmed.
- **Alternatives:** LangChain / LangGraph, the OpenAI Agents SDK, hosted voice-agent platforms.
- **Why not:** they add abstractions and dependencies for something this small, and make it
  harder to show exactly where a guard is enforced.

## Guarantees in code, not only in the prompt

- **Reason:** models skip instructions now and then. Anything a scenario depends on is
  enforced in Python: identity before data, stock limits, read-back before confirm (with the
  retailer's answer in between), asking instead of guessing, one escalation after a repeated
  misunderstanding, and safety nets that record discount, human and do-not-call requests if
  the model forgets the tool call. There is no discount tool at all.
- **Alternatives:** prompt-only rules; a second model checking the first.
- **Why not:** prompt-only rules failed on several scenarios during testing; a checker model
  doubles latency and is still not a guarantee.

## The model extracts, Python decides

- **Reason:** the LLM returns what the retailer said ("parachute chhoti bottle", 2, "box"),
  never a converted answer. A rule-based matcher (`app/catalog.py`) and unit resolver
  (`app/units.py`) turn that into a SKU and pack count or a clarifying question. The rules
  are deterministic, unit-tested and explainable, and they never guess a box size or convert
  weight to volume.
- **Alternatives:** let the LLM pick SKU IDs and quantities directly; fuzzy string matching; fine-tuning.
- **Why not:** an LLM picking SKUs can silently guess; plain fuzzy matching cannot reason about
  "smallest bottle" or "half litre"; fine-tuning is not justified for a 20-SKU catalogue.

## Server and page: FastAPI + plain HTML/JS

- **Reason:** FastAPI is small, typed and serves the static page too. The call page is one HTML
  file and one script; turn detection is a simple energy threshold on the mic signal with
  barge-in, and a hold-to-talk fallback.
- **Alternatives:** Flask; React; a voice-agent platform (Vapi, Retell).
- **Why not:** Flask needs more glue for uploads and typing; React adds a build step for one page;
  hosted voice platforms hide the turn logic that this prototype needs to show.

## Configuration in `app/config.py` and `.env`

- **Reason:** paths, secrets and thresholds sit in one file with no logic. `.env` is loaded with
  python-dotenv; real environment variables take precedence.
- **Alternatives:** pydantic-settings; hand-written `.env` parsing.
- **Why not:** pydantic-settings adds validation machinery not needed for a handful of values;
  python-dotenv is small, standard and one line to use.

## Fillers while the agent checks

- **Reason:** a product lookup turn takes 2-4 s end to end. If no reply has arrived 700 ms
  after the retailer stops, the call page plays a short acknowledgement ("हम्म", "अच्छा") in
  the call's language; only a reply slower than 2.5 s adds "एक second का समय दीजिए", once.
  A long "let me check" on every turn sounded repetitive in testing. Clips are synthesised
  once at start-up, so they cost nothing per turn.
- **Alternatives:** silence; streaming the reply sentence by sentence.
- **Why not:** silence sounds like a dropped line; streaming is the production answer (see
  `scaling.md`) but needs streaming TTS and more moving parts than the prototype needs.

## Outcomes as JSON files, no database

- **Reason:** orders, callbacks, tickets, samples, insights and transcripts are written as one
  JSON file each under `outputs/`, with unique IDs and atomic writes. Anyone can open them, and
  the dashboard reads them directly.
- **Alternatives:** SQLite or PostgreSQL.
- **Why not:** at prototype volume a database adds schema and setup without changing
  behaviour. `app/outcomes.py` is the one place that would change.

## No fine-tuning

- **Reason:** the catalogue has 20 SKUs and the rules are explicit, so a general model with
  tools and a clear prompt does the job. Matching and quantities are rule-based and tested.
- **Alternatives:** fine-tuning a model on sales-call transcripts.
- **Why not:** there are no real transcripts to train on, and fine-tuning would hide rules
  that must be auditable. It becomes worth testing once real calls exist.

## Tests: pytest

- **Reason:** standard, minimal boilerplate, plain `assert`.
- **Alternatives:** unittest.
- **Why not:** more ceremony for the same result.
