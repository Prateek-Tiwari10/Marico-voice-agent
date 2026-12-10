// Operator dashboard: today's call queue, results so far, and calls a person should check.

const el = (id) => document.getElementById(id);
const rupees = (value) => `₹${Math.round(Number(value) || 0).toLocaleString("en-IN")}`;
const words = (text) => String(text || "").replaceAll("_", " ");

function cell(row, value, className) {
  const td = document.createElement("td");
  if (value instanceof Node) td.append(value);
  else td.textContent = value ?? "";
  if (className) td.className = className;
  row.append(td);
  return td;
}

function pill(text, kind) {
  const span = document.createElement("span");
  span.className = `pill ${kind || ""}`;
  span.textContent = text;
  return span;
}

function link(text, onClick) {
  const a = document.createElement("a");
  a.href = "#";
  a.textContent = text;
  a.addEventListener("click", (event) => {
    event.preventDefault();
    onClick();
  });
  return a;
}

function emptyRow(body, columns, text) {
  const row = document.createElement("tr");
  const td = cell(row, text, "muted");
  td.colSpan = columns;
  body.append(row);
}

function renderTiles(summary, plan) {
  const tiles = [
    ["Planned today", plan.due.length],
    ["Calls done", summary.calls_done],
    ["Orders", summary.orders],
    ["Order value", rupees(summary.order_value)],
    ["Callbacks", summary.callbacks],
    ["Escalations", summary.escalations + summary.complaints],
    ["Samples", summary.samples],
    ["Needs review", summary.needs_review],
  ];
  el("tiles").replaceChildren(
    ...tiles.map(([label, value]) => {
      const tile = document.createElement("div");
      tile.className = "tile";
      tile.innerHTML = `<div class="tile-value"></div><div class="tile-label"></div>`;
      tile.querySelector(".tile-value").textContent = value;
      tile.querySelector(".tile-label").textContent = label;
      return tile;
    }),
  );
}

function statusKind(status) {
  if (status.startsWith("called today: order")) return "good";
  if (/wrong_person|escalated|complaint/.test(status)) return "bad";
  if (status.startsWith("callback") || status.startsWith("called today")) return "warn";
  return "";
}

// One card in a side list: a bold first line and a muted second line.
function card(title, meta, kind) {
  const li = document.createElement("li");
  li.className = `card ${kind || ""}`;
  const head = document.createElement("div");
  head.className = "card-title";
  head.append(title);
  const body = document.createElement("div");
  body.className = "card-meta muted";
  body.textContent = meta;
  li.append(head, body);
  return li;
}

function emptyCard(list, text) {
  const li = document.createElement("li");
  li.className = "muted";
  li.textContent = text;
  list.append(li);
}

function retailerLink(id, name) {
  return link(`${name} · ${id}`, () => showRetailer(id));
}

// Due shops grouped by calling window (earliest first), highest priority first inside each.
function renderWindows(due) {
  const box = el("windows");
  box.replaceChildren();
  el("queue-count").textContent = due.length;
  if (!due.length) {
    box.textContent = "Nobody is due today";
    return;
  }
  const groups = new Map();
  for (const row of due) {
    if (!groups.has(row.calling_window)) groups.set(row.calling_window, []);
    groups.get(row.calling_window).push(row);
  }
  const order = [...groups.keys()].sort((a, b) => (a === "any time") - (b === "any time") || a.localeCompare(b));
  for (const window of order) {
    const rows = groups.get(window);
    const group = document.createElement("div");
    group.className = "window-group";
    const head = document.createElement("h3");
    const label = document.createElement("span");
    label.textContent = `${window.replace("-", " – ")} · ${rows.length} shop${rows.length > 1 ? "s" : ""} · ` +
      `expected ${rupees(rows.reduce((sum, row) => sum + row.expected_value, 0))}`;
    const first = rows[0];
    const when = first.in_window ? "calling now" : first.window_status.endsWith("tomorrow") ? "window over for today" : first.window_status;
    head.append(label, pill(when, first.in_window ? "good" : ""));
    const table = document.createElement("table");
    table.innerHTML = `<thead><tr><th class="num">#</th><th>Retailer</th><th>Language</th><th class="num">Due</th>
      <th class="num">Priority</th><th class="num">Expected</th><th>Suggestion</th><th>Status</th><th></th></tr></thead>`;
    const body = document.createElement("tbody");
    rows.forEach((row, index) => {
      const tr = document.createElement("tr");
      cell(tr, index + 1, "num muted");
      const who = cell(tr, retailerLink(row.retailer_id, row.name));
      const city = document.createElement("div");
      city.className = "muted small";
      city.textContent = row.city;
      who.append(city);
      cell(tr, row.language);
      cell(tr, row.due_score.toFixed(2), "num");
      cell(tr, Math.round(row.priority).toLocaleString("en-IN"), "num");
      cell(tr, rupees(row.expected_value), "num");
      cell(tr, row.suggestion || "—");
      cell(tr, pill(row.status, statusKind(row.status)));
      const button = document.createElement("a");
      button.className = "button primary";
      button.href = `call.html?retailer=${row.retailer_id}`;
      button.textContent = "Call";
      cell(tr, button);
      body.append(tr);
    });
    table.append(body);
    const scroll = document.createElement("div");
    scroll.className = "scroll";
    scroll.append(table);
    group.append(head, scroll);
    box.append(group);
  }
}

function renderDnc(rows) {
  const list = el("dnc");
  list.replaceChildren();
  el("dnc-count").textContent = rows.length;
  if (!rows.length) emptyCard(list, "Nobody");
  for (const row of rows) list.append(card(retailerLink(row.retailer_id, row.name), `${row.city} · ${row.reason}`, "bad"));
}

function renderNotDue(rows) {
  const body = el("not-due");
  body.replaceChildren();
  el("not-due-count").textContent = rows.length;
  for (const row of rows) {
    const tr = document.createElement("tr");
    cell(tr, retailerLink(row.retailer_id, row.name));
    cell(tr, row.city);
    cell(tr, row.due_score.toFixed(2), "num");
    cell(tr, row.reason);
    body.append(tr);
  }
}

function renderFailed(failed) {
  const list = el("failed");
  list.replaceChildren();
  el("failed-count").textContent = failed.length;
  if (!failed.length) emptyCard(list, "No failed calls");
  for (const call of [...failed].reverse()) {
    const title = link(`${call.retailer_name} · ${call.started_at.slice(11, 16)}`, () => showTranscript(call.call_id));
    list.append(card(title, [words(call.outcome), call.review_reason].filter(Boolean).join(" · "), "bad"));
  }
}

function renderFollowups(data) {
  const list = el("followups");
  list.replaceChildren();
  const rows = [
    ...data.callbacks.filter((c) => c.status === "pending").map((c) => [
      c.kind === "product_update" ? "Product update" : "Callback",
      c.retailer_name,
      [c.due_at ? c.due_at.replace("T", " ").slice(0, 16) : c.when_text, c.reason],
    ]),
    ...data.samples.map((s) => ["Sample", s.retailer_name, [s.product, `via ${s.distributor_id}`]]),
    ...data.tickets.map((t) => [words(t.kind), t.retailer_name, [t.details]]),
    ...data.insights.map((i) => ["Market insight", i.retailer_name, [i.city, i.note]]),
  ];
  el("followup-count").textContent = rows.length;
  if (!rows.length) emptyCard(list, "No follow-ups yet");
  for (const [type, name, details] of rows) {
    const title = document.createElement("span");
    title.textContent = `${type} · ${name}`;
    list.append(card(title, details.filter(Boolean).join(" · "), "warn"));
  }
}

async function showTranscript(callId) {
  const view = el("transcript-view");
  const call = await getJson(`/api/calls/${callId}`);
  view.hidden = false;
  view.replaceChildren();
  const title = document.createElement("h3");
  title.textContent = `${call.retailer_name} · ${words(call.outcome)} · ${call.review_reason || ""}`;
  const list = document.createElement("ol");
  list.className = "transcript";
  for (const turn of call.turns) {
    const item = document.createElement("li");
    item.className = `line ${turn.speaker}`;
    item.innerHTML = `<div class="meta"></div><div class="text"></div>`;
    item.querySelector(".meta").textContent = `${turn.speaker === "agent" ? "Agent" : "Retailer"} · ${turn.language || ""}`;
    item.querySelector(".text").textContent = turn.text;
    list.append(item);
  }
  view.append(title, list);
  view.scrollIntoView({ behavior: "smooth", block: "start" });
}

async function showRetailer(retailerId) {
  const data = await getJson(`/api/retailers/${retailerId}`);
  const r = data.retailer;
  const recs = data.recommendations;
  const panel = el("detail");
  panel.hidden = false;
  const suggestion = recs.suggestion
    ? `${recs.suggestion.product} (${words(recs.suggestion.source)}${recs.suggestion.is_new ? ", new for this shop" : ""})` +
      (recs.suggestion.proof_line ? ` — ${recs.suggestion.proof_line}` : "")
    : "none";
  panel.innerHTML = `
    <h2><span></span><a class="button primary" href="call.html?retailer=${r.retailer_id}">Call</a></h2>
    <p class="muted facts"></p>
    <div class="two-col">
      <div><h3>Suggested order</h3><table><thead><tr><th>Product</th><th class="num">Qty</th><th class="num">Last</th><th class="num">Value</th></tr></thead><tbody class="suggested"></tbody></table>
        <p class="suggestion"></p></div>
      <div><h3>Purchase history</h3><table><thead><tr><th>Product</th><th class="num">Last</th><th class="num">Avg/month</th><th class="num">Days since</th><th class="num">Stock</th></tr></thead><tbody class="history"></tbody></table></div>
    </div>`;
  panel.querySelector("h2 span").textContent = `${r.retailer_id} · ${r.name}`;
  panel.querySelector(".facts").textContent =
    `${r.outlet_type}, ${r.city}, ${r.state} · ${r.language} · distributor ${r.distributor_id} · buys every ` +
    `${r.purchase_frequency_days} days · typical ${rupees(r.typical_order_value)} · window ${r.calling_window} ` +
    `(${r.window_status}) · due score ${r.due_score}` + (r.do_not_call ? " · DO NOT CALL" : "");
  const suggested = panel.querySelector(".suggested");
  for (const item of recs.replenish) {
    const tr = document.createElement("tr");
    cell(tr, item.product);
    cell(tr, item.suggested_qty, "num");
    cell(tr, item.last_qty, "num");
    cell(tr, rupees(item.suggested_qty * item.price), "num");
    suggested.append(tr);
  }
  if (!recs.replenish.length) emptyRow(suggested, 4, "Nothing due");
  panel.querySelector(".suggestion").textContent =
    `Suggestion: ${suggestion}` + (recs.unavailable.length ? ` · Unavailable today: ${recs.unavailable.join(", ")}` : "");
  const history = panel.querySelector(".history");
  for (const item of data.history) {
    const tr = document.createElement("tr");
    cell(tr, item.product);
    cell(tr, item.last_qty, "num");
    cell(tr, item.avg_monthly_qty, "num");
    cell(tr, item.days_since, "num");
    cell(tr, item.stock ? item.stock : pill("out", "bad"), "num");
    history.append(tr);
  }
  panel.scrollIntoView({ behavior: "smooth", block: "start" });
}

async function getJson(url) {
  const response = await fetch(url);
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail || response.statusText);
  return data;
}

async function refresh() {
  try {
    const [plan, data] = await Promise.all([getJson("/api/call-plan"), getJson("/api/outcomes")]);
    el("error").hidden = true;
    renderTiles(data.summary, plan);
    renderWindows(plan.due);
    renderFailed(data.failed);
    renderFollowups(data);
    renderDnc(plan.not_calling.filter((row) => row.status === "do not call"));
    renderNotDue(plan.not_calling.filter((row) => row.status !== "do not call"));
    el("updated").textContent = `Updated ${new Date().toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" })}`;
  } catch (error) {
    el("error").textContent = `Could not load the dashboard: ${error.message}`;
    el("error").hidden = false;
  }
}

el("refresh").addEventListener("click", refresh);
document.addEventListener("visibilitychange", () => document.visibilityState === "visible" && refresh());
refresh();
