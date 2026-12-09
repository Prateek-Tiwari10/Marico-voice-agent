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

## Call page

Add `SARVAM_API_KEY` and `GROQ_API_KEY` to `.env`, then:

```bash
uvicorn app.server:app --reload
```

Open http://127.0.0.1:8000 in Chrome, pick a retailer and press **Start call**. The browser
plays the shop owner's phone: speak, pause, and the agent replies. Hands-free mode ends a
turn after a short silence and lets you interrupt the agent; **Hold to talk** is the
fallback for noisy rooms. Use headphones. Each turn shows what was understood and the
time spent in speech-to-text, the LLM and text-to-speech.

## Tests

```bash
pytest                                # data, product matching, units (no keys needed)
python scripts/match_test.py --text   # extraction and matching on the written test lines
python scripts/match_test.py          # the same on recorded audio in tests/audio/
```

`tests/audio/cases.json` lists each test line, what to say and the expected result. Record
the lines (the call page has a "save clip" link on every turn) and save them under
`tests/audio/` with the file names given.
