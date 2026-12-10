# Business logic

What the agent decides and why, in plain language. All thresholds are in `app/config.py`.
The rule throughout: the model talks, Python decides. Prices, stock, quantities, order
state and who gets called are computed in code; the model only phrases them.

## Who to call today (`app/planner.py`)

- **Never call do-not-call retailers.** They appear in the dashboard's "Do not call" column with the
  reason. A "don't call me again" said on an earlier call counts the same as the flag in
  the data.
- **Due score** = days since the retailer's most recent order ÷ their usual buying cycle
  (`Purchase_Frequency_Days`). A shop that buys every 10 days and last ordered 9 days ago
  scores 0.9.
- **Due** when the score is at least 0.85, which is a little before they would normally
  reorder. On the sample data that is 27 of 100 retailers.
- **Priority** = due score × typical order value. The most overdue, most valuable shops go
  first.
- **Calling window**: each row shows "in window now" or the next window time. Calling
  outside the window is allowed in the demo with a warning; in production the dialler
  would wait for the window.
- Pending callbacks and today's earlier calls show as the row status.

## What to offer and how much (`app/recommender.py`)

**Replenishment comes first.** From the retailer's own history, SKUs that are at least
0.85 of the way through their cycle, ranked by average monthly quantity. The agent leads
with the top three.

- Suggested quantity = average monthly quantity × buying cycle ÷ 30, at least 1, and
  never more than the distributor has.
- The last order quantity is passed to the agent so it can say "pichhli baar 12 liye the".
- Due SKUs that are out of stock are not offered; they are listed separately so the agent
  knows not to promise them.

**Then exactly one suggestion per call.** It is picked in this order:

1. The retailer's `Cross_Sell_Opportunity` tag:
   - Saffola Gold replenishment → Saffola Gold 1 L, or 5 L if they mostly buy 5 L
   - Parachute 200 ml → 500 ml trade-up → Parachute 500 ml, only if they buy the 200 ml
   - Livon / Set Wet cross-sell → first in-stock of Livon Serum 100 ml, Set Wet Gel,
     Set Wet Deodorant that they do not already buy
   - Saffola Oats cross-sell → Saffola Oats 500 g
2. Otherwise a **new product**: one they have never bought, in stock at their
   distributor, and most bought by other shops in the same city.

The suggestion is always in stock and never one of the replenishment items. It is made
once, after the main items, before the read-back, and never during a complaint, after a
refusal or when the retailer is in a hurry (the code removes it from the prompt in those
cases).

**Social proof is counted, not invented.** `peer_count` is the number of other retailers
in the same city whose history contains the product. If that is under 2, the state is
used; if still under 2, there is no social-proof line. The agent then says, for example,
"Lucknow mein 3 aur dukaanein Parachute Hair Cream le rahi hain."

**Samples for new products.** If the product is new for the shop, the agent offers one
free sample so the retailer can see how customers respond. A yes is recorded as a sample
request in `outputs/samples/`. It is not an order line, has no value and does not touch
stock. If they want to buy it, it goes through the normal order flow.

## Taking the order (`app/order.py`, `app/tools.py`)

- Every product the retailer names goes through `find_product`: a rule-based matcher
  (`app/catalog.py`) and unit resolver (`app/units.py`) turn their words into a SKU and a
  whole number of packs, a question to ask, or "unavailable".
- **Never guessed:** boxes and cases (no pieces-per-box data exists), vague amounts
  ("thoda zyada"), weight-for-volume, and packs that do not split evenly all come back as
  a question.
- **Validation:** the SKU must exist, the quantity is a whole number at least the MOQ, and
  the total per SKU cannot exceed distributor stock. Asking for more than stock gets "only
  N available".
- **Same SKU twice:** the retailer is asked whether to add to it or replace it.
- **Value** = quantity × distributor billing price. MRP is reference only.
- **States:** draft → read back → confirmed (or cancelled). Any change after the read-back
  goes back to draft and needs a fresh, full read-back. Confirmation is refused unless the
  read-back happened and the retailer has answered since.
- **Read fast, write safe:** stock quoted during the call comes from a snapshot taken
  when the call starts. On confirmation, live stock is checked again and reserved line by
  line; if another call took the stock in the meantime, the order goes back to draft.

## Unavailable products

When a product is out of stock at the retailer's distributor, or is not a Marico product:

1. The agent says so warmly and mentions one in-stock alternative, if there is one (same
   brand and category first, then same category), without pressure.
2. A follow-up call is booked for **tomorrow at the same time** with an update on that
   product (`outputs/callbacks/`, kind `product_update`).
3. The call is flagged for review.
4. The rest of the order carries on and is completed.

## When a person takes over

A ticket is written to `outputs/tickets/` and a Marico sales colleague calls back when:

| Situation | Ticket kind |
|---|---|
| Retailer asks for a person | escalation |
| Complaint about an earlier order | complaint |
| Discount, extra margin, credit or scheme asked | discount_request (nothing is promised; there is no discount tool) |
| The same item is still unclear after asking twice | escalation |

## Other outcomes

| Retailer says | What happens |
|---|---|
| Busy, call later | Callback at the time they name; no order pushed |
| Don't call again | Do-not-call record; they leave the call plan |
| Not interested | Polite close, nothing recorded as an order |
| Stocked up, mentions a competitor offer | Market insight note in `outputs/insights/` |
| Not the right person | Apology, nothing about the shop is said, call ends |
| Unclear speech | Asked to repeat; no tool is called, nothing is guessed |

## Review flags

Every call's full transcript is saved in `outputs/calls/`. `review_needed` is set, with a
reason, when a product was unavailable, there was a complaint, an escalation or a
discount request, identity could not be verified, or speech was unclear twice in a row.
These appear in the dashboard's "Failed calls" list for the human team, together with
calls that ended as wrong person, escalation or complaint.

## Business impact

Rough figures for one region, to show where the value comes from. They are assumptions to
be replaced with pilot data.

| Measure | Human telecaller | Voice agent |
|---|---|---|
| Calls per day | 80-100 | Limited only by telephony lines; thousands per region |
| Cost per call | ₹25-40 (salary, seat, supervision) | ₹3-6 (speech, LLM, telephony minutes) |
| Calls in the retailer's window | Often missed | Every due retailer, in their window |
| Language coverage | Depends on who is on shift | 10 Indian languages on every call |

- **Conversion:** calling only due retailers, in their window, with their own last order as
  the starting point should convert better than a flat list. The pilot measures orders per
  connected call.
- **Order value uplift:** the one suggestion adds a line to some orders. At a 10-15% take
  rate on a ₹150-300 item, average order value rises by a few percent without pushing.
- **Assortment penetration:** samples of products a shop has never stocked, backed by real
  counts of nearby shops selling them, are a low-risk way to add SKUs per outlet. Samples
  requested, and repeat orders after a sample, are tracked.
- **Cost per order:** cost per call ÷ conversion. At ₹5 a call and 30% conversion, about
  ₹17 per order against ₹100+ with a human team.
- **Lost sales caught:** every unavailable request becomes a next-day follow-up and a
  review item, which also shows the supply team where distributors run short.
