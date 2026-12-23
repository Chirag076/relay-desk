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
    @classmethod
    def setUpClass(cls):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        cls.base = f"http://127.0.0.1:{port}"
        scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        env = dict(os.environ, PORT=str(port), BIND="127.0.0.1",
                   DB_PATH=os.path.join(scratch.name, "test.sqlite3"), DEMO_FAST_RETRIES="1",
                   INGRESS_TOKEN="test", DEMO_PASSWORD="", ORDERS_TARGET="", LEDGER_TARGET="")
        cls.server = subprocess.Popen([sys.executable, "app.py"], env=env)
        cls.addClassCleanup(cls.stop_server)
        cls.wait_for(lambda: cls.api("/healthz")["status"] == "ok", 10)

    @classmethod
    def stop_server(cls):
        cls.server.terminate()
        cls.server.wait(timeout=10)

    @classmethod
    def api(cls, path, body=None, headers=None):
        if body is not None:
            headers = {**(headers or {}), "Content-Type": "application/json"}
        req = Request(cls.base + path, None if body is None else json.dumps(body).encode(), headers or {})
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
        self.wait_for(lambda: count("orders", "exhausted") == 100, 45)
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


if __name__ == "__main__":
    unittest.main()

