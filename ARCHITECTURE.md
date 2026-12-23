# Architecture

```mermaid
flowchart LR
    P[Provider or sample event] --> H[HTTP intake]
    H --> T[SQLite transaction]
    T --> E[Event and one delivery per receiver]
    T --> A[202 acknowledgement]
    E --> W[Worker claims due deliveries]
    W --> O[Order fulfillment]
    W --> F[Finance ledger]
    W --> L[Attempt history and next state]
    L --> W
    L --> D[Recovery dashboard]
    D --> E
```

An event stores its source, original bytes, content type and arrival time. Routes map a source to destinations. The intake transaction creates one delivery per route with a snapshot of its destination URL. Each delivery carries a state, next scheduled time and a per-cycle attempt counter. Each attempt has its own row with start and end times, HTTP status, outcome and a response preview.

SQLite uses WAL and synchronous FULL. Intake acknowledges after both the event and all destination deliveries commit. The worker claims in a write transaction, creates an attempt and acquires a 30-second lease. If it dies, lease recovery records the interrupted attempt and makes the delivery eligible again. A stale worker cannot overwrite the newer result. On a successful HTTP response, the attempt and delivered state commit together.

A receiver can process a request before the worker persists the result. The next attempt can repeat the event, so the receiver should persist X-Event-ID with its business operation. Manual replay keeps the same delivery and event IDs and resets only the retry budget. Interrupted attempts remain visible and leave the retry budget available.

The synthetic Stripe history lives in a separate database that can receive payments even when the Relay Desk process is stopped. The importer scans by increasing record position on startup and every 15 seconds. Each import commits the checkpoint alongside the event ID and deliveries. A webhook retry and the importer share a unique provider event ID, so they resolve to the same event and delivery jobs. This protects against duplicate intake; delivery attempts still use the at-least-once behavior above.

A destination can hold two claims while the worker has eight slots. The number of configured destinations is two. A slow receiver uses its own two slots and does not consume the healthy receiver’s slots. HTTP redirects are treated as failures and the demo uses a two-second socket inactivity timeout.

At 100× traffic, SQLite’s single writer and the shared process become bottlenecks. Move the same event/delivery transaction into Postgres, index due jobs by destination and schedule time, scale independently claimed workers, and add retention and backlog alarms before raising intake limits.

## Hosted demo

Cloudflare serves the same dashboard. Separate Durable Object instances hold the relay queue and fake Stripe history. The queue's SQLite transaction saves the provider ID, event and destination jobs before acknowledgement. An alarm wakes the queue for due work. The fake Stripe instance schedules a reconciliation after a missed payment, with a one-minute Cron Trigger as a fallback. The hosted adapter uses simulated receivers with a two-second timeout and two active claims per receiver. The Python app remains the standalone option with configurable receiver URLs.
