# Decisions

Each choice lists the reason, the alternatives considered and why they were not picked.

## Python 3.11+

- **Reason:** fastest language to build in for this problem; the best ecosystem for LLM APIs,
  speech services and data handling.
- **Alternatives:** Node.js / TypeScript.
- **Why not:** would work for the server and voice parts, but the data and recommendation logic
  is simpler with pandas, and one language keeps the project easy to follow.

## Data: pandas + openpyxl on the supplied workbook

- **Reason:** the data is small (100 retailers, 20 SKUs, 1,000 history rows) and arrives as Excel.
  Reading it directly keeps setup at zero and lets anyone open the same file to check a result.
- **Alternatives:** SQLite, PostgreSQL, an ORM.
- **Why not:** a database adds schema, migrations and a load step without changing any behaviour
  at this size. All data access goes through `app/data.py`, so replacing the workbook with a
  database or a live distributor management system later changes one file.

## Data quality is checked, not assumed

- **Reason:** the workbook has known inconsistencies (README row counts, a do-not-call retailer
  used in the sample call, out-of-stock pairs, no box-to-piece conversion). The loader reports
  these on startup instead of failing, and fails only when a sheet or column is missing.
- **Alternatives:** fix the workbook by hand; ignore the issues.
- **Why not:** editing the source data hides problems a real integration would also face;
  ignoring them would let the agent make promises the data cannot back.

## Configuration in `app/config.py` and `.env`

- **Reason:** every threshold (due score, number of recommendations) and every secret sits in one
  place. `.env` is read by a few lines in `config.py`; real environment variables take precedence.
- **Alternatives:** python-dotenv, pydantic-settings.
- **Why not:** both are fine, but reading a handful of `KEY=VALUE` lines does not justify a
  dependency.

## Tests: pytest

- **Reason:** standard, minimal boilerplate, plain `assert`.
- **Alternatives:** unittest.
- **Why not:** more ceremony for the same result.
