# Scaling to 5 lakh calls a day

The prototype runs one call at a time in one process. This is how the same design grows to
about 5,00,000 retailer calls a day.

## Load

- 5,00,000 calls over a ~9-hour calling day ≈ 55,000 calls an hour ≈ 15 calls starting
  every second.
- At ~2.5 minutes a call, that is roughly **2,300-2,600 calls in progress at once**, more
  at the peaks of popular calling windows.
- Each call turn is speech-to-text, one to three LLM requests and text-to-speech, so the
  speech and model providers see tens of thousands of requests a minute.

## What changes

### 1. Call plans built before the window

The planner and recommender are pure functions of data that changes daily. A nightly or
early-morning batch job computes, for every retailer due that day: due score, priority,
replenishment list, suggestion with peer counts, and the prompt summary. The results go in
a table keyed by retailer and date. A call then starts with one read, as in the prototype's
prefetched `CallContext`.

### 2. Dialler and call workers

- A **queue** (SQS, Pub/Sub, Redis streams) holds today's calls, ordered by priority and
  released when each retailer's calling window opens.
- **Dialler workers** take calls from the queue and place them through telephony, keeping
  to per-region concurrency limits and retry rules (no answer → retry later, max attempts).
- **Call workers** are stateless processes, each handling many concurrent calls with async
  I/O. The call session moves from server memory to a fast store (Redis) so any worker can
  pick up a turn and a crash loses at most one turn.
- Horizontal scaling: ~2,600 concurrent calls at ~50-100 calls per worker is 30-50 workers
  plus headroom.

### 3. Telephony

- A SIP trunk from an Indian provider (Exotel, Plivo, Knowlarity, Ozonetel) with numbers
  registered for commercial calling.
- Phone audio is 8 kHz narrowband. Speech-to-text runs on 8 kHz audio (Saaras supports it)
  and text-to-speech is generated at 8 kHz, so nothing is resampled per turn.
- Streaming both ways over WebSockets: partial transcripts during speech, voice activity
  detection for end of turn, TTS streamed sentence by sentence so the first words play
  within a few hundred milliseconds. Barge-in stops playback, as on the call page today.
- The filler clips ("हम्म", "एक second") are prepared once per language and played from
  the worker, as now.

### 4. Inventory and order systems

- **Inventory cache per distributor** (Redis), refreshed from the DMS every few minutes.
  During the call the agent reads the cache; on confirmation, stock is reserved atomically
  in the cache (the prototype's `reserve_stock`) and the order is written to the DMS. If
  the DMS write fails, the reservation is released and the order is retried from an outbox
  table, keyed by `order_id` so a retry never duplicates.
- **Retailers, preferences and history** move from the workbook to a database (PostgreSQL),
  with the daily batch reading from a replica. `app/data.py` is the only module that
  changes.
- Outcomes (orders, callbacks, tickets, samples, insights, transcripts) go to tables and an
  event stream instead of JSON files, so the sales team's tools and dashboards consume them
  directly.

### 5. Per-language voice routing

- The call starts in the retailer's preferred language; the session follows the language
  detected on each turn, as in the prototype.
- Speech capacity is reserved per language according to the day's plan (Hindi and Tamil
  heavy, Assamese light).
- Where the main speech provider has no voice (Assamese today), the call routes to a
  fallback voice or to a human team for that region.

### 6. LLM capacity and cost

- Short prompts: the full retailer context is ~2.5k tokens and is identical for every turn
  of a call, so provider-side prompt caching cuts input cost and latency.
- Two models per provider: a fast default and a fallback; a second provider (Groq and
  OpenAI are both wired in) for failover.
- Rate limits are planned per region and calling window; the dialler slows down before the
  model provider throttles.

## Consent and compliance

- **TRAI / DLT:** commercial calls only from registered headers and numbers; the scrub
  against the National Customer Preference Register (DND) runs in the daily batch.
- **Consent:** retailers onboarded with explicit consent to be called; every "don't call
  me again" is written to the do-not-call table immediately and honoured from the next plan.
- Calls only inside each retailer's calling window and legal calling hours.
- Disclosure: the agent says it is Marico's automated assistant when asked; transcripts
  and audio are stored with retention limits and access control.
- Identity before data: no purchase history or prices until the owner is confirmed, as now.

## Monitoring and human review

- Per-turn latency (STT, LLM, TTS, total) and per-call outcome are already logged; in
  production they go to metrics with alerts on p95 latency, error rate and provider
  throttling.
- Daily funnel: planned → dialled → connected → verified → order → confirmed, by region,
  language and distributor.
- Every call flagged `review_needed` (unavailable product, complaint, escalation, discount
  request, unclear speech) goes to a human review queue with the transcript. A random
  sample of unflagged calls is reviewed too.
- Scenario tests (`scripts/run_scenarios.py`) run on every prompt or model change before
  release, plus a recorded-audio regression set per language.

## Cost per call and per order

Assumptions for a 2.5-minute call with ~8 retailer turns:

| Item | Estimate |
|---|---|
| Telephony (~2.5 min outbound) | ₹1.5-2.5 |
| Speech-to-text (~1.5 min of retailer audio) | ₹0.5-1 |
| Text-to-speech (~1 min of agent audio, ~800 characters) | ₹0.5-1 |
| LLM: gpt-4.1-mini, ~20 requests × ~3k tokens ($0.40 / $1.60 per million in / out) | ₹1-2.5 (≈ ₹1.5 with caching) |
| Infrastructure and storage | ₹0.2 |
| **Per call** | **≈ ₹4-7** |

At 30% conversion that is about ₹13-23 per order. At 5 lakh calls a day, about ₹20-35
lakh a day, to be compared with the telecalling team that would otherwise make these calls.

## Build vs buy

Hosted voice-agent platforms (Vapi, Retell, Bolna) provide telephony, streaming and turn
taking out of the box and are a reasonable way to start a pilot quickly. The parts that
carry the business value stay in-house either way: the call plan, recommendations,
order rules, stock reservation and outcome records (`app/planner.py`, `recommender.py`,
`order.py`, `tools.py`). These are exposed to the platform as tool endpoints. At this
volume, owning the media pipeline usually costs less per minute and gives control over
Indic speech quality and latency, so the roadmap moves it in-house once the pilot proves
the flow.

## Roadmap

1. **Pilot (1 region, 1-2 languages, ~1,000 calls/day):** telephony integration, streaming
   STT/TTS, sessions in Redis, outcomes in a database, human review of every call.
2. **Scale-out (5-10 regions, all languages, ~50,000 calls/day):** daily batch plans, DMS
   inventory cache and order write-back, dialler with window-aware queueing, DND scrub,
   dashboards per region.
3. **National (~5 lakh calls/day):** multi-provider failover for speech and LLM, capacity
   planning per language, sampled review, A/B tests on the suggestion and call timing.
