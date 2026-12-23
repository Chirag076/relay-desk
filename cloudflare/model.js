export const schema = [
  `CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY, source TEXT NOT NULL, payload BLOB NOT NULL, content_type TEXT NOT NULL,
    received_at REAL NOT NULL, provider_id TEXT UNIQUE, recovered INTEGER NOT NULL DEFAULT 0
  )`,
  `CREATE TABLE IF NOT EXISTS deliveries (
    id TEXT PRIMARY KEY, event_id TEXT NOT NULL REFERENCES events(id), destination_id TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending', run_at INTEGER NOT NULL, lease_until INTEGER,
    attempts_in_cycle INTEGER NOT NULL DEFAULT 0, UNIQUE(event_id, destination_id)
  )`,
  `CREATE INDEX IF NOT EXISTS queue ON deliveries(state, run_at)`,
  `CREATE INDEX IF NOT EXISTS event_time ON events(received_at DESC, id DESC)`,
  `CREATE TABLE IF NOT EXISTS attempts (
    id TEXT PRIMARY KEY, delivery_id TEXT NOT NULL REFERENCES deliveries(id), started_at REAL NOT NULL,
    finished_at REAL, outcome TEXT NOT NULL DEFAULT 'running', status_code INTEGER, response_preview TEXT
  )`,
  `CREATE INDEX IF NOT EXISTS attempt_history ON attempts(delivery_id, started_at DESC)`,
  `CREATE TABLE IF NOT EXISTS modes (destination TEXT PRIMARY KEY, mode TEXT NOT NULL)`,
  `CREATE TABLE IF NOT EXISTS checkpoint (id INTEGER PRIMARY KEY, position INTEGER NOT NULL)`,
];

export const destinations = { ledger: "Finance ledger", orders: "Order fulfillment" };
export const sources = { stripe: "payment_intent.succeeded", shopify: "orders/updated", github: "deployment_status" };
export const retryDelays = [2000, 5000, 10000];
export const leaseMs = 15000;

export function providerId(payload) {
  try {
    const id = JSON.parse(new TextDecoder().decode(payload)).id;
    return typeof id === "string" && id.length > 4 && id.length <= 255 && id.startsWith("evt_") ? id : null;
  } catch {
    return null;
  }
}

export function fixture(source) {
  return {
    id: "evt_" + crypto.randomUUID().replaceAll("-", ""),
    type: sources[source],
    created: Math.floor(Date.now() / 1000),
    data: { object: source === "stripe" ? { id: "pi_example", amount: 259900, currency: "inr" } : { id: "sample" } },
  };
}

export const json = (body, status = 200) => Response.json(body, { status });
