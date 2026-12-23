import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class HttpRecoveryTests(unittest.TestCase):
    def setUp(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self.base = f"http://127.0.0.1:{port}"
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.history_path = os.path.join(scratch.name, "fake-stripe.sqlite3")
        self.env = dict(os.environ, PORT=str(port), BIND="127.0.0.1",
                        DB_PATH=os.path.join(scratch.name, "test.sqlite3"),
                        STRIPE_HISTORY_PATH=self.history_path, DEMO_FAST_RETRIES="1",
                        INGRESS_TOKEN="test", DEMO_PASSWORD="", ORDERS_TARGET="", LEDGER_TARGET="")
        self.addCleanup(self.stop_server)
        self.start_server()

    def start_server(self):
        self.server = subprocess.Popen([sys.executable, "app.py"], env=self.env)
        self.wait_for(lambda: self.api("/healthz")["status"] == "ok", 10)

    def stop_server(self):
        self.server.terminate()
        self.server.wait(timeout=10)

    def api(self, path, body=None, headers=None):
        if body is not None:
            headers = {**(headers or {}), "Content-Type": "application/json"}
        req = Request(self.base + path, None if body is None else json.dumps(body).encode(), headers or {})
        with urlopen(req, timeout=12) as response:
            return json.load(response)

    @staticmethod
    def wait_for(predicate, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if predicate():
                    return
            except URLError:
                pass
            time.sleep(0.15)
        raise AssertionError("Timed out waiting for expected state")

    def test_http_outage_and_recovery(self):
        control = {"X-Dashboard-Action": "1"}
        ingress = {"Authorization": "Bearer test"}
        with self.assertRaises(HTTPError) as error:
            self.api("/hooks/stripe", {})
        self.assertEqual(error.exception.code, 401)
        error.exception.close()
        self.api("/api/destinations/orders/mode", {"mode": "fail"}, control)
        started = time.monotonic()
        with ThreadPoolExecutor(max_workers=16) as pool:
            accepted = list(pool.map(lambda index: self.api("/hooks/stripe", {"index": index}, ingress), range(100)))
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(len({event["id"] for event in accepted}), 100)
        visible = []
        for offset in range(0, 100, 25):
            visible.extend(self.api(f"/api/events?offset={offset}")["events"])
        self.assertCountEqual([event["id"] for event in visible], [event["id"] for event in accepted])

        def count(destination, state):
            return self.api("/api/events")["destinations"][destination]["counts"].get(state, 0)

        self.wait_for(lambda: count("ledger", "delivered") == 100)
        self.wait_for(lambda: count("orders", "exhausted") == 100, 75)
        self.api("/api/destinations/orders/mode", {"mode": "ok"}, control)
        self.assertEqual(self.api("/api/destinations/orders/replay", {}, control)["queued"], 100)
        self.wait_for(lambda: count("orders", "delivered") == 100)
        detail = self.api("/api/events/" + accepted[0]["id"])
        deliveries = {item["destination_id"]: item for item in detail["deliveries"]}
        self.assertEqual(json.loads(detail["payload"]), {"index": 0})
        self.assertEqual([item["status_code"] for item in deliveries["orders"]["attempts"]],
                         [200, 503, 503, 503, 503])
        self.assertEqual(len(deliveries["ledger"]["attempts"]), 1)

        self.api("/api/destinations/orders/mode", {"mode": "slow"}, control)
        sample = self.api("/api/sample/shopify", {}, control)
        def sample_attempts():
            result = self.api("/api/events/" + sample["id"])
            return next(item["attempts"] for item in result["deliveries"] if item["destination_id"] == "orders")
        self.wait_for(lambda: any(attempt["outcome"] == "failed" for attempt in sample_attempts()))
        self.api("/api/destinations/orders/mode", {"mode": "ok"}, control)
        self.wait_for(lambda: any(attempt["status_code"] == 200 for attempt in sample_attempts()))

    def test_stripe_history_recovers_after_relay_restarts_without_duplicate_delivery(self):
        ingress = {"Authorization": "Bearer test"}
        control = {"X-Dashboard-Action": "1"}
        first = self.api("/api/demo/stripe/missed", {}, control)
        self.api("/api/demo/stripe/check", {}, control)
        self.assertEqual(self.api("/api/events")["events"][0]["provider_id"], first["provider_id"])

        self.stop_server()
        self.assertIsNotNone(self.server.poll())
        missed = json.loads(subprocess.check_output([
            sys.executable, "stripe_history.py", "--db", self.history_path,
        ]))
        self.start_server()

        def recovered_event():
            return next((event for event in self.api("/api/events")["events"]
                         if event["provider_id"] == missed["id"]), None)

        self.wait_for(lambda: recovered_event() is not None, 10)
        recovered = recovered_event()
        self.assertTrue(recovered["recovered"])
        self.wait_for(lambda: all(item["state"] == "delivered"
                                  for item in recovered_event()["deliveries"]), 10)
        with ThreadPoolExecutor(max_workers=8) as pool:
            responses = list(pool.map(lambda _: self.api("/hooks/stripe", missed, ingress), range(12)))
        self.assertEqual({response["id"] for response in responses}, {recovered["id"]})
        self.assertEqual(self.api("/api/demo/stripe/check", {}, control)["checked"], 0)
        self.stop_server()
        self.start_server()
        entries = self.api("/api/events")["events"]
        self.assertCountEqual([entry["provider_id"] for entry in entries], [first["provider_id"], missed["id"]])
        details = self.api("/api/events/" + recovered["id"])
        self.assertEqual(json.loads(details["payload"]), missed)
        self.assertEqual(len(details["deliveries"]), 2)
        for delivery in details["deliveries"]:
            self.assertEqual([attempt["status_code"] for attempt in delivery["attempts"]], [200])


if __name__ == "__main__":
    unittest.main()

