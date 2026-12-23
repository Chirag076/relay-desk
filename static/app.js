const byId = (id) => document.getElementById(id);
const labels = { pending: "Queued", running: "Sending", delivered: "Delivered", exhausted: "Needs recovery" };
const providers = { stripe: "Stripe", shopify: "Shopify", github: "GitHub" };
const modes = { ok: "Succeed", fail: "Fail (503)", slow: "Respond slowly" };
const date = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit" });
const timestamp = (value) => date.format(value * 1000);
let offset = 0;
let loading = false;
let names = {};
let latest;
let missedStripeId;

function el(tag, value, className) {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = value;
  if (className) node.className = className;
  return node;
}

function action(label, handler) {
  const button = el("button", label);
  button.type = "button";
  button.addEventListener("click", async () => {
    button.disabled = true;
    try { await handler(); }
    catch (error) { notice(error.message, true); }
    finally { button.disabled = false; }
  });
  return button;
}

function notice(message, error = false) {
  byId("notice").textContent = message;
  byId("notice").toggleAttribute("data-error", error);
}

function historyStatus(message) {
  byId("history-status").textContent = message;
}

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Dashboard-Action": "1" },
    body: JSON.stringify(body),
  };
  const response = await fetch(path, options);
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.error || "Could not reach the delivery desk. Try again.");
  }
  return response.json();
}

async function recover(key, deliveryId) {
  const endpoint = "/api/destinations/" + key + "/replay" + (deliveryId ? "/" + deliveryId : "");
  const { queued } = await api(endpoint, {});
  const message = queued ? queued + (queued === 1 ? " delivery queued." : " deliveries queued.") : "No exhausted deliveries to retry.";
  notice(message);
  await refresh();
  if (byId("detail").open) byId("detail-status").textContent = message;
}

function destinationCard(key, destination) {
  const failed = destination.counts.exhausted || 0;
  const pending = (destination.counts.pending || 0) + (destination.counts.running || 0);
  const delivered = destination.counts.delivered || 0;
  const card = el("article", undefined, "destination" + (failed ? " attention" : ""));
  const heading = el("div", undefined, "destination-head");
  const label = failed ? "Needs recovery" : pending ? "Delivery pending" : delivered ? "All delivered" : "Waiting for events";
  heading.append(el("h3", destination.name), el("span", label, "badge " + (failed ? "exhausted" : pending ? "pending" : delivered ? "delivered" : "")));
  const counts = el("dl", undefined, "counts");
  for (const [count, description] of [[delivered, "Delivered"], [pending, "Pending"], [failed, "Exhausted"]]) {
    const entry = el("div");
    entry.append(el("dt", description), el("dd", count));
    counts.append(entry);
  }
  card.append(heading, counts);
  if (failed) card.append(el("p", "Oldest outstanding event: " + timestamp(destination.oldest), "subtle"));
  const controls = el("div", undefined, "controls");
  if (destination.mode !== null) {
    const label = el("label", "Simulate receiver");
    label.htmlFor = "mode-" + key;
    const select = el("select");
    select.id = label.htmlFor;
    select.setAttribute("aria-label", "Simulate " + destination.name);
    for (const [mode, display] of Object.entries(modes)) {
      const option = el("option", display);
      option.value = mode;
      select.append(option);
    }
    select.value = destination.mode;
    select.addEventListener("change", async () => {
      select.disabled = true;
      try {
        await api("/api/destinations/" + key + "/mode", { mode: select.value });
        notice(destination.name + " mock receiver updated.");
        await refresh();
      } catch (error) {
        select.value = destination.mode;
        notice(error.message, true);
      } finally { select.disabled = false; }
    });
    controls.append(label, select);
  }
  if (failed) {
    const button = action("Retry " + failed + " failed", () => recover(key));
    button.id = "retry-" + key;
    controls.append(button);
  }
  card.append(controls);
  return card;
}

function eventRow(event) {
  const row = el("div", undefined, "event-row");
  const meta = el("div", undefined, "event-meta");
  const button = action(providers[event.source] || event.source, () => showEvent(event.id));
  button.id = "event-" + event.id;
  button.setAttribute("aria-label", "Inspect " + button.textContent + " event " + event.id.slice(0, 8));
  meta.append(button, el("code", event.id.slice(0, 8)), el("small", timestamp(event.received_at)));
  if (event.recovered) meta.append(el("span", "Recovered from Stripe", "badge delivered"));
  const states = el("div", undefined, "statuses");
  for (const delivery of event.deliveries) {
    states.append(el("span", names[delivery.destination] + " · " + labels[delivery.state], "badge " + delivery.state));
  }
  row.append(meta, states);
  return row;
}

async function refresh() {
  if (loading) return;
  loading = true;
  try {
    const state = await api("/api/events?offset=" + offset);
    names = Object.fromEntries(Object.entries(state.destinations).map(([key, item]) => [key, item.name]));
    const active = document.activeElement?.id;
    if (JSON.stringify(state.destinations) !== JSON.stringify(latest?.destinations)) {
      byId("destinations").replaceChildren(...Object.entries(state.destinations).map(([key, item]) => destinationCard(key, item)));
    }
    if (JSON.stringify(state.events) !== JSON.stringify(latest?.events)) {
      byId("events").replaceChildren(...(state.events.length ? state.events.map(eventRow) :
        [el("p", "No events yet. Send a sample event to see what each receiver gets.", "empty")]));
    }
    if (active && document.activeElement === document.body) byId(active)?.focus();
    byId("range").textContent = state.events.length ? (offset + 1) + "–" + (offset + state.events.length) : "";
    byId("previous").disabled = offset === 0;
    byId("next").disabled = !state.more;
    latest = state;
  } catch (error) { notice(error.message, true); }
  finally { loading = false; }
}

async function showEvent(id) {
  const entry = await api("/api/events/" + id);
  const content = byId("detail-content");
  const status = el("p", "", "subtle");
  status.id = "detail-status";
  status.setAttribute("role", "status");
  const payload = el("details");
  payload.append(el("summary", "Incoming payload · " + entry.content_type), el("pre", entry.payload));
  payload.open = true;
  const refreshDetail = action("Refresh attempts", () => showEvent(id));
  refreshDetail.id = "refresh-detail";
  const focusedRefresh = document.activeElement?.id === refreshDetail.id;
  content.replaceChildren(el("code", entry.id), el("p", (providers[entry.source] || entry.source) + " · " + timestamp(entry.received_at), "subtle"),
    payload, status, refreshDetail);
  if (entry.provider_id) {
    content.insertBefore(el("p", "Provider event " + entry.provider_id, "provider-id subtle"), payload);
  }
  if (entry.recovered) {
    content.insertBefore(el("span", "Recovered from Stripe history", "badge delivered"), payload);
  }
  for (const delivery of entry.deliveries) {
    const section = el("section", undefined, "delivery");
    section.append(el("h3", names[delivery.destination_id]), el("code", delivery.url),
      el("span", labels[delivery.state], "badge " + delivery.state));
    if (delivery.state === "pending") section.append(el("p", "Next attempt: " + timestamp(delivery.run_at), "subtle"));
    if (delivery.state === "exhausted") {
      section.append(action("Retry this delivery", async () => {
        await recover(delivery.destination_id, delivery.id);
        await showEvent(id);
        byId("detail-status").textContent = byId("notice").textContent;
        byId("refresh-detail").focus();
      }));
    }
    if (!delivery.attempts.length) section.append(el("p", "Waiting for the first attempt.", "subtle"));
    for (const attempt of delivery.attempts) {
      const details = el("details");
      const outcome = attempt.outcome === "interrupted" ? "Worker interrupted" :
        attempt.status_code ? "HTTP " + attempt.status_code :
        attempt.outcome === "failed" ? "Network error or timeout" : "In progress";
      const duration = attempt.finished_at ? " · " + Math.round((attempt.finished_at - attempt.started_at) * 1000) + " ms" : "";
      details.append(el("summary", timestamp(attempt.started_at) + " · " + outcome + duration),
        el("pre", attempt.response_preview || "No response body recorded."));
      section.append(details);
    }
    content.append(section);
  }
  if (!byId("detail").open) byId("detail").showModal();
  if (focusedRefresh) refreshDetail.focus();
}

byId("sample").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.currentTarget.querySelector("button");
  button.disabled = true;
  try {
    const result = await api("/api/sample/" + byId("source").value, {});
    notice("Event " + result.id.slice(0, 8) + " accepted.");
    offset = 0;
    await refresh();
  } catch (error) { notice(error.message, true); }
  finally { button.disabled = false; }
});
byId("previous").addEventListener("click", () => { offset = Math.max(0, offset - 25); refresh(); });
byId("next").addEventListener("click", () => { offset += 25; refresh(); });
const retryStripe = action("Send original webhook again", async () => {
  const result = await api("/api/demo/stripe/retry/" + missedStripeId, {});
  historyStatus("Stripe webhook acknowledged as event " + result.id.slice(0, 8) + ".");
  await refresh();
});
retryStripe.hidden = true;
byId("history-controls").append(
  action("Create missed payment", async () => {
    const result = await api("/api/demo/stripe/missed", {});
    missedStripeId = result.provider_id;
    retryStripe.hidden = false;
    historyStatus("Payment saved in fake Stripe history. No webhook sent.");
  }),
  action("Check Stripe history", async () => {
    const result = await api("/api/demo/stripe/check", {});
    historyStatus(result.checked ? "Stripe history checked. Look for “Recovered from Stripe” in the event log." :
      "Stripe history is up to date. Check the event log for recovered payments.");
    offset = 0;
    await refresh();
  }),
  retryStripe,
);
refresh();
setInterval(() => { if (!document.hidden) refresh(); }, 1750);
