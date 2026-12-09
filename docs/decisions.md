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
