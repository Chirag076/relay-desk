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
| DEMO_PASSWORD | Dashboard Basic auth password. Username is demo. Required for public binding. |
| INGRESS_TOKEN | Bearer token for intake. Required for public binding. |
| DEMO_FAST_RETRIES | Set to 1 for retries after 2, 5 and 10 seconds. Default delays are 5, 30, 120, 600 and 1200 seconds. |
| ORDERS_TARGET, LEDGER_TARGET | Optional operator-configured HTTP(S) receiver URLs. Otherwise the built-in receivers are used. |

## Deployment and limits

Use one Railway Docker service with a volume mounted at /data, DB_PATH=/data/events.sqlite3, DEMO_FAST_RETRIES=1, and serverless sleeping disabled. Set a stable PORT, set both credentials, and generate an HTTPS domain. The worker runs in the same process as the web server. A second replica cannot share this SQLite deployment safely across hosts.

Authentication and intake are demo-level. Provider signature validation, provider event deduplication, retention, alert integrations, and backup restore are outside this scope. Built-in intake uses a bearer token and expects synthesized payloads. Delivery is at least once. Receivers should deduplicate on X-Event-ID.

See [PRODUCT.md](PRODUCT.md) and [ARCHITECTURE.md](ARCHITECTURE.md).
