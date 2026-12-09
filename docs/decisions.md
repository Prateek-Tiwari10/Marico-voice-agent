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
  the large clouds work but need more setup for a weaker Indic voice. A side-by-side
  comparison is planned once the business logic is in place.
- **Known gap:** Bulbul has no Assamese voice. The agent asks Assamese-speaking retailers
  whether Hindi or Bengali is comfortable.

## REST per turn first, streaming later

- **Reason:** one request per turn (audio in; transcript, reply and audio out) is easy to debug,
  and every stage is timed from the first version so each later speed-up is measurable.
- **Alternatives:** streaming STT and TTS over WebSockets from the start.
- **Why not:** more moving parts before the conversation itself is proven.

## LLM: Groq, gpt-oss-120b with low reasoning effort

- **Reason:** very low latency, which a phone turn needs; JSON output; cheap per call; an
  OpenAI-compatible API. A fallback model is tried once if the primary call fails.
- **Alternatives:** OpenAI / Anthropic hosted models; a self-hosted open model.
- **Why not:** hosted frontier models are slower per turn for this short-reply task; self-hosting
  adds infrastructure that a prototype does not need.

## The LLM extracts, Python decides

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

## Tests: pytest

- **Reason:** standard, minimal boilerplate, plain `assert`.
- **Alternatives:** unittest.
- **Why not:** more ceremony for the same result.
