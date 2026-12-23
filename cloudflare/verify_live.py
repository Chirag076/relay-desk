import argparse
import base64
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

parser = argparse.ArgumentParser(description="Verify a hosted Relay Desk demo using synthetic data.")
parser.add_argument("url")
parser.add_argument("secrets", type=Path)
args = parser.parse_args()
base = args.url.rstrip("/")
access = json.loads(args.secrets.read_text())
basic = "Basic " + base64.b64encode(("demo:" + access["DEMO_PASSWORD"]).encode()).decode()
control = {"Authorization": basic, "X-Dashboard-Action": "1"}
ingress = {"Authorization": "Bearer " + access["INGRESS_TOKEN"]}


def api(path, body=None, headers=None, expected=200):
    merged = dict(headers if headers is not None else control)
    merged["User-Agent"] = "RelayDesk-Demo-Verification/1.0"
    if body is not None:
        merged["Content-Type"] = "application/json"
    req = Request(base + path, None if body is None else json.dumps(body).encode(), merged)
    try:
        response = urlopen(req, timeout=15)
    except HTTPError as error:
        response = error
    with response:
        data = response.read().decode()
        assert response.status == expected, (path, response.status, data[:400])
        return json.loads(data) if response.headers.get("Content-Type", "").startswith("application/json") else data


def wait(check, seconds=45):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(0.75)
    raise AssertionError("Expected live state did not arrive")


def details(event_id):
    return api("/api/events/" + event_id)


def statuses(event_id):
    return {job["destination_id"]: job["state"] for job in details(event_id)["deliveries"]}


assert api("/healthz", headers={}) == {"status": "ok"}
assert "Open the demo" in api("/", headers={})
api("/api/events", headers={}, expected=401)
assert "Delivery desk" in api("/")
api("/app.js")
api("/style.css")
api("/hooks/stripe", {}, headers={}, expected=401)
api("/api/demo/stripe/check", {}, headers={"Authorization": basic}, expected=403)
print("Public HTTPS, dashboard login, assets, and intake auth verified.", flush=True)

try:
    api("/api/destinations/orders/mode", {"mode": "fail"})
    event = api("/api/sample/stripe", {}, expected=202)["id"]
    wait(lambda: statuses(event) == {"ledger": "delivered", "orders": "exhausted"})
    summary = details(event)
    orders = next(job for job in summary["deliveries"] if job["destination_id"] == "orders")
    assert [item["status_code"] for item in orders["attempts"]] == [503] * 4
    api("/api/destinations/orders/mode", {"mode": "ok"})
    assert api("/api/destinations/orders/replay/" + orders["id"], {})["queued"] == 1
    wait(lambda: statuses(event) == {"ledger": "delivered", "orders": "delivered"})
    assert [len(job["attempts"]) for job in details(event)["deliveries"]] == [1, 5]
    print("Live receiver outage: healthy delivery, four 503s, targeted replay, no second healthy attempt.", flush=True)

    api("/api/destinations/orders/mode", {"mode": "slow"})
    slow = api("/api/sample/shopify", {}, expected=202)["id"]
    wait(lambda: any(item["status_code"] is None and item["outcome"] == "failed"
                     for job in details(slow)["deliveries"] if job["destination_id"] == "orders"
                     for item in job["attempts"]))
    api("/api/destinations/orders/mode", {"mode": "ok"})
    wait(lambda: statuses(slow) == {"ledger": "delivered", "orders": "delivered"})
    print("Live timeout recovered automatically.", flush=True)
finally:
    api("/api/destinations/orders/mode", {"mode": "ok"})

start = time.monotonic()
with ThreadPoolExecutor(max_workers=24) as pool:
    ids = list(pool.map(lambda i: api("/hooks/github", {"load_test": i}, ingress, 202)["id"], range(100)))
elapsed = time.monotonic() - start
assert elapsed < 10, elapsed
assert len(set(ids)) == 100
visible = {evt["id"] for offset in range(0, 125, 25) for evt in api("/api/events?offset=" + str(offset))["events"]}
assert set(ids) <= visible
print(f"Live burst: all 100 accepted and persisted in {elapsed:.1f} seconds.", flush=True)

provider_id = api("/api/demo/stripe/missed", {}, expected=201)["provider_id"]
# Leave the manual check untouched to verify the scheduled reconciliation trigger.
recovered = wait(lambda: next((item for item in api("/api/events")["events"]
                               if item["provider_id"] == provider_id), None), 115)
assert recovered["recovered"]
wait(lambda: statuses(recovered["id"]) == {"ledger": "delivered", "orders": "delivered"})
with ThreadPoolExecutor(max_workers=8) as pool:
    retries = list(pool.map(lambda _: api("/hooks/stripe", {"id": provider_id}, ingress, 202)["id"], range(12)))
assert set(retries) == {recovered["id"]}
assert [len(job["attempts"]) for job in details(recovered["id"])["deliveries"]] == [1, 1]
print("Scheduled Stripe recovery worked. Twelve repeats reused one event without extra deliveries.", flush=True)
