# AI working notes

Draft for candidate review. Codex was used to read the brief, build the prototype, and verify the queue and dashboard.

## Product and architecture

> you keep building the project tell me when everying is ready

The preceding milestone was a SQLite queue. Continuing from that code meant wiring the queue into real HTTP requests and a small dashboard, with one transaction for intake and fan-out. The operator can reset a failed receiver and replay just that receiver’s deliveries.

## A mistake caught by testing

The first HTTP suite could accept 100 events and deliver them to the healthy endpoint, but timed out waiting for the failing receiver’s 100 deliveries to exhaust. The worker checked for finished attempts only every 250 ms. Reducing the polling interval to 50 ms took the complete suite from a timeout to a verified pass in under 45 seconds, with the two-claim destination cap intact.

## A check that needed reframing

The first browser assertion timed out waiting for the retry button, because the simulated retry schedule itself took about 18 seconds. Inspecting the live state after the retries showed the expected exhausted delivery. The next check restored the destination, used bulk retry, and checked the stored response sequence from HTTP 503 to HTTP 200.

## Steering and tools

Chirag picked Railway for the live demo. The app was packaged as a single Docker service with a durable volume and embedded worker. Codex used PowerShell, Git, Python unit tests, an HTTP integration test and a browser walkthrough.

## Session and report

The source session begins with the first LinkedIn assignment request and is recorded in the local Codex session history. Review and redact the export before putting it in the shared repository. The Paxel report is pending. The brief permits providing the redacted sessions alone if Paxel is skipped.
