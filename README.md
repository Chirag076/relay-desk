# The missing events

First milestone for the webhook recovery take-home. Run the storage and queue tests with:

```powershell
python -m unittest -v
```

Requires Python 3.10 or newer. The queue uses the standard library and SQLite. Accepting an event commits its raw body and a separate delivery for each destination in one transaction. A worker can claim due deliveries, record outcomes, and retry after a crash using expiring leases. Recovery requeues exhausted deliveries while preserving their attempt history.

Delivery is at least once. A destination should deduplicate with the stable event ID, since it may process an event before its response or the worker's completion record is lost.

## Product direction

The first screen should answer which destination needs attention and which events are still owed to it. The additional feature I would explore is an outage summary by destination, showing the affected time window and outstanding count. It helps Riya choose what to recover without assembling the incident from individual logs.

Hookdeck exposes attempts, retries and replay across connections. Svix exposes endpoint-level recovery and exhausted-attempt notifications. This project will put the affected destination and its outstanding work together on the main screen. See [Hookdeck's events and attempts](https://hookdeck.com/docs/events) and [Svix's retry behavior](https://docs.svix.com/retries).

## Current scope

The queue is callable from Python. HTTP intake, the worker loop, the operator dashboard, the simulated receivers, and a live deployment are pending. A deployment using SQLite will need persistent storage and an always-running worker process.
