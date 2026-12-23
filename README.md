# Relay Desk

Relay Desk receives webhooks, delivers each event to two destinations independently, and gives an operator a place to recover exhausted deliveries. The built-in receivers make it possible to test the outage workflow with synthetic data.

## Run locally

Requires Python 3.10 or newer.

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
$env:DEMO_FAST_RETRIES = "1"
.\.venv\Scripts\python app.py
```

Open http://127.0.0.1:8080. Set **Order fulfillment** to **Fail (503)**, then click **Send sample event**. The finance ledger should deliver immediately. After about 18 seconds the order delivery needs recovery. Set the receiver back to **Succeed**, retry its failed deliveries and open the event to see the HTTP 503 and HTTP 200 attempts. Choose **Respond slowly** to exercise the two-second socket timeout.

For HTTP intake, POST a synthetic payload to /hooks/stripe, /hooks/shopify, or /hooks/github. The response is HTTP 202 with an event ID after the database transaction commits. When INGRESS_TOKEN is set, send Authorization: Bearer followed by the token.

## Recover a webhook Relay Desk never received

Under **Stripe recovery demo**, click **Create missed payment**. The payment goes into fake Stripe's separate database without sending a webhook. Click **Check Stripe history** or wait for the automatic check. Open the event marked **Recovered from Stripe**, then click **Send original webhook again**. Relay Desk returns the same event ID and keeps one delivery per receiver.

To show a real Relay Desk process outage, stop the server with Ctrl+C, then run:

```powershell
.\.venv\Scripts\python stripe_history.py
.\.venv\Scripts\python app.py
```

The first command creates a payment with the server offline. After the second command, the startup check imports that payment from the separate history database. If you set STRIPE_HISTORY_PATH or a custom DB_PATH, pass the same history path to the first command using `--db`.

The importer is a local simulation of a provider history API. It requires no Stripe account. Existing synthetic Stripe requests with a top-level `evt_...` event ID participate in deduplication. Older records without a recorded provider ID remain visible and retain their delivery history.

Run the queue and HTTP integration tests with:

```powershell
.\.venv\Scripts\python -m unittest -v
```

## Environment

| Variable | Purpose |
| --- | --- |
| PORT | HTTP port. Default 8080. Keep stable across restarts because queued deliveries retain their original URL. |
| BIND | Listening address. Default 127.0.0.1. Docker uses 0.0.0.0. |
| DB_PATH | SQLite file. Defaults to events.sqlite3. Use a mounted persistent volume in deployment. |
| STRIPE_HISTORY_PATH | Independent fake Stripe database. Defaults to stripe-history.sqlite3 beside DB_PATH. |
| DEMO_PASSWORD | Dashboard Basic auth password. Username is demo. Required for public binding. |
| INGRESS_TOKEN | Bearer token for intake. Required for public binding. |
| DEMO_FAST_RETRIES | Set to 1 for retries after 2, 5 and 10 seconds. Default delays are 5, 30, 120, 600 and 1200 seconds. |
| ORDERS_TARGET, LEDGER_TARGET | Optional operator-configured HTTP(S) receiver URLs. Otherwise the built-in receivers are used. |

## Deployment and limits

The hosted demo runs on Cloudflare Workers with SQLite-backed Durable Objects. It uses the same dashboard and synthetic receivers. Alarms wake the delivery queue when work is due and schedule a history check after a simulated missed payment. A one-minute Cron Trigger provides a second way to resume history checks. The live app requires demo credentials. Keep them out of source control.

To deploy this version to your own Workers account, replace or remove the custom domain in `wrangler.jsonc`, create a secrets file with `DEMO_PASSWORD` and `INGRESS_TOKEN`, then run `npx wrangler deploy --secrets-file <path>`. The configuration enables a workers.dev URL and creates an isolated SQLite-backed Durable Object namespace.

Run `python cloudflare/verify_live.py <https-url> <secrets-file>` against a test deployment to verify burst intake, isolation, replay, timeout recovery, and recovery from fake Stripe history. The check creates synthetic events.

Use one Railway Docker service with a volume mounted at /data, DB_PATH=/data/events.sqlite3, DEMO_FAST_RETRIES=1, and serverless sleeping disabled. Set a stable PORT, set both credentials, and generate an HTTPS domain. The worker runs in the same process as the web server. A second replica cannot share this SQLite deployment safely across hosts.

Authentication and intake are demo-level. Provider signature validation, provider event deduplication, retention, alert integrations, and backup restore are outside this scope. Built-in intake uses a bearer token and expects synthesized payloads. Delivery is at least once. Receivers should deduplicate on X-Event-ID.

See [PRODUCT.md](PRODUCT.md) and [ARCHITECTURE.md](ARCHITECTURE.md).
