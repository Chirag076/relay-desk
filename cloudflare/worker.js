import { DurableObject } from "cloudflare:workers";
import { hasSession, loginPage, signIn } from "./login.js";
import { destinations, fixture, json, leaseMs, providerId, retryDelays, schema, sources } from "./model.js";

const encode = (value) => new TextEncoder().encode(JSON.stringify(value));
const origin = "https://internal.invalid";
const receiverPath = (key) => "/receiver/" + key;

function internal(env, name, path, options) {
  return env.DESK.getByName(name).fetch(origin + path, options);
}

async function readPayload(request) {
  const reader = request.body?.getReader();
  const bytes = new Uint8Array(65536);
  let used = 0;
  while (reader) {
    const chunk = await reader.read();
    if (chunk.done) break;
    if (used + chunk.value.byteLength > bytes.byteLength) {
      await reader.cancel();
      return null;
    }
    bytes.set(chunk.value, used);
    used += chunk.value.byteLength;
  }
  return bytes.slice(0, used);
}

export class RelayDesk extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.sql = ctx.storage.sql;
    this.dispatching = false;
  }

  row(query, ...args) {
    return this.sql.exec(query, ...args).toArray()[0];
  }

  setup() {
    if (this.ready) return;
    for (const statement of schema) this.sql.exec(statement);
    for (const key of Object.keys(destinations)) this.sql.exec("INSERT OR IGNORE INTO modes VALUES (?, 'ok')", key);
    this.ready = true;
  }

  accept(source, bytes, type, id = null, position = null) {
    return this.ctx.storage.transactionSync(() => {
      const existing = id && this.row("SELECT id FROM events WHERE provider_id = ?", id);
      if (position !== null) {
        this.sql.exec(`INSERT INTO checkpoint VALUES (1, ?) ON CONFLICT(id)
                       DO UPDATE SET position = MAX(checkpoint.position, excluded.position)`, position);
      }
      if (existing) return existing.id;
      const key = crypto.randomUUID().replaceAll("-", "");
      const now = Date.now();
      this.sql.exec("INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?)",
        key, source, bytes, type, now / 1000, id, Number(position !== null));
      for (const destination of Object.keys(destinations)) {
        this.sql.exec(`INSERT INTO deliveries (id, event_id, destination_id, run_at) VALUES (?, ?, ?, ?)`,
          crypto.randomUUID(), key, destination, now);
      }
      return key;
    });
  }

  async arm(at) {
    await this.ctx.blockConcurrencyWhile(async () => {
      const current = await this.ctx.storage.getAlarm();
      if (current === null || at < current) await this.ctx.storage.setAlarm(at);
    });
  }

  async reconcile() {
    const after = this.row("SELECT position FROM checkpoint WHERE id = 1")?.position ?? 0;
    const response = await internal(this.env, "stripe-history", "/history?after=" + after);
    if (!response.ok) throw new Error("Stripe history is unavailable");
    const batch = await response.json();
    for (const item of batch) this.accept("stripe", encode(item.event), "application/json", item.event.id, item.position);
    if (batch.length) await this.arm(Date.now() + 50);
    return batch.length;
  }

  claim() {
    const now = Date.now();
    return this.ctx.storage.transactionSync(() => {
      this.sql.exec(`UPDATE attempts SET outcome = 'interrupted', finished_at = ? WHERE outcome = 'running'
        AND delivery_id IN (SELECT id FROM deliveries WHERE state = 'running' AND lease_until <= ?)`, now / 1000, now);
      this.sql.exec(`UPDATE deliveries SET state = 'pending', run_at = ?, lease_until = NULL
        WHERE state = 'running' AND lease_until <= ?`, now, now);
      const selected = [];
      for (const destination of Object.keys(destinations)) {
        const active = this.row("SELECT COUNT(*) AS count FROM deliveries WHERE destination_id = ? AND state = 'running'", destination).count;
        const jobs = this.sql.exec(`SELECT d.*, e.payload, e.content_type FROM deliveries d JOIN events e ON e.id = d.event_id
          WHERE d.state = 'pending' AND d.destination_id = ? AND d.run_at <= ? ORDER BY d.run_at, d.id LIMIT ?`,
          destination, now, Math.max(0, 2 - active)).toArray();
        for (const job of jobs) {
          const attempt = crypto.randomUUID();
          this.sql.exec("UPDATE deliveries SET state = 'running', lease_until = ? WHERE id = ?", now + leaseMs, job.id);
          this.sql.exec("INSERT INTO attempts (id, delivery_id, started_at) VALUES (?, ?, ?)", attempt, job.id, now / 1000);
          selected.push({ ...job, attempt });
        }
      }
      return selected;
    });
  }

  async dispatch(job) {
    let status = null;
    let preview;
    let timer;
    const mode = this.row("SELECT mode FROM modes WHERE destination = ?", job.destination_id).mode;
    try {
      const sending = internal(this.env, "receiver-" + job.destination_id, receiverPath(job.destination_id), {
        method: "POST", body: job.payload,
        headers: { "content-type": job.content_type, "x-event-id": job.event_id, "x-demo-mode": mode },
      });
      const timeout = new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error("Receiver response exceeded 2 seconds")), 2000);
      });
      const response = await Promise.race([sending, timeout]);
      status = response.status;
      preview = (await response.text()).slice(0, 4096);
    } catch (error) {
      preview = error.message;
    } finally {
      clearTimeout(timer);
    }
    const now = Date.now();
    this.ctx.storage.transactionSync(() => {
      const active = this.row(`SELECT a.id FROM attempts a JOIN deliveries d ON d.id = a.delivery_id
        WHERE a.id = ? AND a.outcome = 'running' AND d.lease_until > ?`, job.attempt, now);
      if (!active) return;
      const delivered = status >= 200 && status < 300;
      const delay = retryDelays[job.attempts_in_cycle];
      const state = delivered ? "delivered" : delay ? "pending" : "exhausted";
      this.sql.exec("UPDATE attempts SET outcome = ?, finished_at = ?, status_code = ?, response_preview = ? WHERE id = ?",
        delivered ? "succeeded" : "failed", now / 1000, status, preview, job.attempt);
      this.sql.exec(`UPDATE deliveries SET state = ?, run_at = ?, lease_until = NULL,
                    attempts_in_cycle = attempts_in_cycle + 1 WHERE id = ?`, state, now + (delay ?? 0), job.id);
    });
  }

  async alarm() {
    if (this.row("SELECT 1 FROM sqlite_master WHERE name = 'stripe_history'")) {
      const result = await internal(this.env, "relay", "/api/demo/stripe/check", { method: "POST" });
      if (!result.ok) throw new Error("Could not trigger Stripe recovery");
      return;
    }
    this.setup();
    await this.arm(Date.now() + leaseMs);
    if (this.dispatching) return;
    this.dispatching = true;
    try {
      for (let round = 0; round < 12; round++) {
        const jobs = this.claim();
        if (!jobs.length) break;
        await Promise.all(jobs.map((job) => this.dispatch(job)));
      }
    } finally {
      this.dispatching = false;
      const next = this.row(`SELECT MIN(CASE WHEN state = 'running' THEN lease_until ELSE run_at END) AS at
                            FROM deliveries WHERE state IN ('pending', 'running')`).at;
      if (next !== null) await this.arm(Math.max(Date.now() + 50, next));
      else await this.ctx.blockConcurrencyWhile(async () => {
        const pending = this.row("SELECT 1 FROM deliveries WHERE state IN ('pending', 'running') LIMIT 1");
        if (!pending) await this.ctx.storage.deleteAlarm();
      });
    }
  }

  eventList(offset) {
    const rows = this.sql.exec(`SELECT e.id, e.source, e.received_at, e.provider_id, e.recovered,
      d.destination_id, d.state, d.run_at FROM
      (SELECT id, source, received_at, provider_id, recovered FROM events
       ORDER BY received_at DESC, id DESC LIMIT 26 OFFSET ?) e
      JOIN deliveries d ON d.event_id = e.id ORDER BY e.received_at DESC, e.id DESC, d.destination_id`, offset);
    const items = new Map();
    for (const { destination_id, state, run_at, ...event } of rows) {
      if (!items.has(event.id)) items.set(event.id, { ...event, deliveries: [] });
      items.get(event.id).deliveries.push({ destination: destination_id, state, next_attempt: run_at / 1000 });
    }
    const status = Object.fromEntries(this.sql.exec("SELECT * FROM modes").toArray()
      .map(({ destination, mode }) => [destination, { name: destinations[destination], mode, counts: {}, oldest: null }]));
    for (const row of this.sql.exec(`SELECT d.destination_id, d.state, COUNT(*) AS total, MIN(e.received_at) AS oldest
       FROM deliveries d JOIN events e ON d.event_id = e.id GROUP BY d.destination_id, d.state`)) {
      status[row.destination_id].counts[row.state] = row.total;
      if (row.state === "exhausted") status[row.destination_id].oldest = row.oldest;
    }
    return json({ events: [...items.values()].slice(0, 25), more: items.size > 25, destinations: status });
  }

  eventDetail(id) {
    const event = this.row("SELECT * FROM events WHERE id = ?", id);
    if (!event) return json({ error: "Event not found." }, 404);
    const deliveries = this.sql.exec("SELECT * FROM deliveries WHERE event_id = ? ORDER BY destination_id", id).toArray();
    return json({ ...event, payload: new TextDecoder().decode(event.payload), deliveries: deliveries.map((delivery) => ({
      ...delivery, url: "Simulated receiver " + receiverPath(delivery.destination_id), run_at: delivery.run_at / 1000,
      attempts: this.sql.exec("SELECT * FROM attempts WHERE delivery_id = ? ORDER BY started_at DESC", delivery.id).toArray(),
    })) });
  }

  async fetch(request) {
    const url = new URL(request.url);
    const path = url.pathname;
    if (path.startsWith("/receiver/")) {
      const mode = request.headers.get("x-demo-mode");
      if (mode === "fail") return json({ error: "Simulated outage" }, 503);
      if (mode === "slow") await new Promise((resolve) => setTimeout(resolve, 3000));
      return json({ accepted: request.headers.get("x-event-id") });
    }
    if (path.startsWith("/history")) return this.history(request, url);
    this.setup();
    if (request.method === "GET") {
      if (path === "/healthz") return json({ status: "ok" });
      if (path === "/api/events") {
        const offset = Number(url.searchParams.get("offset") ?? 0);
        return Number.isInteger(offset) && offset >= 0 && offset <= 100000
          ? this.eventList(offset) : json({ error: "Invalid page offset." }, 400);
      }
      if (path.startsWith("/api/events/")) return this.eventDetail(path.split("/").at(-1));
    } else if (request.method === "POST") {
      const incoming = path.match(/^\/(hooks|api\/sample)\/(stripe|shopify|github)$/);
      if (incoming) {
        const [, channel, source] = incoming;
        const sample = channel === "api/sample";
        const body = sample ? encode(fixture(source)) : await readPayload(request);
        if (!body) return json({ error: "Payload exceeds 64 KiB." }, 413);
        const contentType = sample ? "application/json" : request.headers.get("content-type") || "application/octet-stream";
        await this.arm(Date.now() + 200);
        return json({ id: this.accept(source, body, contentType, source === "stripe" ? providerId(body) : null) }, 202);
      }

      const destination = path.match(/^\/api\/destinations\/(ledger|orders)\/(mode|replay)(?:\/([\w-]+))?$/);
      if (destination) {
        const [, key, action, id] = destination;
        if (action === "mode" && !id) {
          const { mode } = await request.json().catch(() => ({})) ?? {};
          if (!["ok", "fail", "slow"].includes(mode)) return json({ error: "Invalid receiver mode." }, 400);
          this.sql.exec("UPDATE modes SET mode = ? WHERE destination = ?", mode, key);
          return json({ mode });
        }
        if (action === "replay") {
          await this.arm(Date.now() + 200);
          const updated = this.sql.exec(`UPDATE deliveries SET state = 'pending', attempts_in_cycle = 0, run_at = ?
            WHERE state = 'exhausted' AND destination_id = ? AND (? IS NULL OR id = ?) RETURNING id`, Date.now(), key, id ?? null, id ?? null);
          return json({ queued: updated.toArray().length });
        }
      }

      if (path === "/api/demo/stripe/missed") return internal(this.env, "stripe-history", "/history", { method: "POST" });
      if (path === "/api/demo/stripe/check") return json({ checked: await this.reconcile() });
      if (path.startsWith("/api/demo/stripe/retry/")) {
        const result = await internal(this.env, "stripe-history", "/history/" + path.split("/").at(-1));
        if (!result.ok) return result;
        const event = await result.json();
        await this.arm(Date.now() + 200);
        return json({ id: this.accept("stripe", encode(event), "application/json", event.id) }, 202);
      }
    }
    return json({ error: "Route not found." }, 404);
  }

  async history(request, url) {
    this.sql.exec(`CREATE TABLE IF NOT EXISTS stripe_history (
      position INTEGER PRIMARY KEY AUTOINCREMENT, provider_id TEXT UNIQUE, payload TEXT NOT NULL
    )`);
    if (request.method === "POST") {
      await this.arm(Date.now() + 15000);
      const event = fixture("stripe");
      this.sql.exec("INSERT INTO stripe_history (provider_id, payload) VALUES (?, ?)", event.id, JSON.stringify(event));
      return json({ provider_id: event.id }, 201);
    }
    if (url.pathname === "/history") {
      const after = Number(url.searchParams.get("after") ?? 0);
      return json(this.sql.exec("SELECT position, payload FROM stripe_history WHERE position > ? ORDER BY position LIMIT 100", after)
        .toArray().map(({ position, payload }) => ({ position, event: JSON.parse(payload) })));
    }
    const row = this.row("SELECT payload FROM stripe_history WHERE provider_id = ?", url.pathname.split("/").at(-1));
    return row ? json(JSON.parse(row.payload)) : json({ error: "Provider event not found." }, 404);
  }
}

function headerMatches(provided, expected) {
  let difference = provided.length ^ expected.length;
  for (let i = 0; i < expected.length; i++) difference |= (provided.charCodeAt(i) || 0) ^ expected.charCodeAt(i);
  return difference === 0;
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const path = url.pathname;
    const auth = request.headers.get("Authorization") || "";
    if (!env.DEMO_PASSWORD || !env.INGRESS_TOKEN) return json({ error: "Demo credentials are being configured." }, 503);
    let response;
    if (path === "/style.css" && request.method === "GET") {
      response = await env.ASSETS.fetch(request);
    } else if (path === "/login" && request.method === "GET") {
      response = loginPage();
    } else if (path === "/login" && request.method === "POST") {
      const origin = request.headers.get("Origin");
      if (origin && origin !== url.origin) return json({ error: "Invalid sign-in origin." }, 403);
      const body = await readPayload(request);
      const password = body && new URLSearchParams(new TextDecoder().decode(body)).get("password");
      response = password && headerMatches(password, env.DEMO_PASSWORD)
        ? await signIn(env.DEMO_PASSWORD) : loginPage(true);
    } else if (path === "/healthz" && request.method === "GET") {
      response = await env.DESK.getByName("relay").fetch(request);
    } else if (path.startsWith("/hooks/")) {
      if (!headerMatches(auth, "Bearer " + env.INGRESS_TOKEN)) return json({ error: "Unauthorized." }, 401);
      response = await env.DESK.getByName("relay").fetch(request);
    } else {
      const authorized = headerMatches(auth, "Basic " + btoa("demo:" + env.DEMO_PASSWORD))
        || await hasSession(request, env.DEMO_PASSWORD, headerMatches);
      if (!authorized) {
        response = path === "/" && request.method === "GET" ? loginPage() : json({ error: "Sign in to open the demo." }, 401);
      } else if (path.startsWith("/api/")) {
        if (request.method === "POST" && request.headers.get("X-Dashboard-Action") !== "1") {
          return json({ error: "Dashboard action required." }, 403);
        }
        response = await env.DESK.getByName("relay").fetch(request);
      } else {
        response = await env.ASSETS.fetch(request);
      }
    }
    const outgoing = new Response(response.body, response);
    outgoing.headers.set("Cache-Control", "no-store");
    outgoing.headers.set("X-Content-Type-Options", "nosniff");
    outgoing.headers.set("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'");
    return outgoing;
  },
  async scheduled(_event, env) {
    const result = await internal(env, "relay", "/api/demo/stripe/check", { method: "POST" });
    if (!result.ok) throw new Error("Stripe reconciliation failed");
  },
};
