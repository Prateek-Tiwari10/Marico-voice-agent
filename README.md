# Marico GT Voice Agent

Prototype of a voice telecalling agent for Marico's General Trade channel. The agent calls a
retailer, recommends products from their purchase history, checks distributor stock, captures an
order by voice and writes a structured order record.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

## Data check

```bash
python -m app.data
```

Loads the synthetic workbook in `data/` and prints a summary along with any data issues found.
