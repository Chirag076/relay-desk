import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import time

from store import LEASE_SECONDS, RETRY_DELAYS, Store


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "events.sqlite3"
        self.store = Store(self.path)
        self.store.route("orders", "healthy", "http://localhost:8000/healthy")
        self.store.route("orders", "flaky", "http://localhost:8000/flaky")

    def test_burst_persists_events_and_both_deliveries(self):
        started = time()
        with ThreadPoolExecutor(max_workers=12) as pool:
            ids = list(pool.map(lambda n: self.store.accept("orders", str(n).encode()), range(100)))
        self.assertLess(time() - started, 10)
        reopened = Store(self.path)
        db = reopened.connect()
        self.addCleanup(db.close)
        self.assertEqual(len(set(ids)), 100)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM events").fetchone()[0], 100)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0], 200)

    def test_failure_is_isolated_and_replay_keeps_history(self):
        self.store.accept("orders", b'{}')
        now = time()
        deliveries = {}
        for _ in range(2):
            delivery = self.store.claim(now)
            deliveries[delivery["destination_id"]] = delivery
        healthy, flaky = deliveries["healthy"], deliveries["flaky"]
        self.assertTrue(self.store.finish(healthy["attempt_id"], 204, "", now))
        for delay in (*RETRY_DELAYS, 0):
            self.assertTrue(self.store.finish(flaky["attempt_id"], 503, "Unavailable", now))
            if delay:
                self.assertIsNone(self.store.claim(now + delay - 1))
                now += delay
                flaky = self.store.claim(now)
        self.assertEqual(self.store.replay("healthy"), 0)
        self.assertEqual(self.store.replay("flaky", flaky["id"]), 1)
        recovered = self.store.claim(now)
        self.assertEqual(recovered["id"], flaky["id"])
        self.assertTrue(self.store.finish(recovered["attempt_id"], 200, "Recovered", now))
        db = self.store.connect()
        self.addCleanup(db.close)
        outcomes = db.execute("SELECT outcome FROM attempts WHERE delivery_id = ?", (flaky["id"],))
        self.assertCountEqual([item[0] for item in outcomes], ["failed"] * 6 + ["succeeded"])

    def test_restarted_worker_reclaims_lease_and_fences_stale_completion(self):
        self.store.accept("orders", b'{}')
        now = time()
        first, second = self.store.claim(now), self.store.claim(now)
        self.store.finish(second["attempt_id"], 200, "OK", now)
        reopened = Store(self.path)
        self.assertIsNone(reopened.claim(now + LEASE_SECONDS - 1))
        renewed_at = now + LEASE_SECONDS
        renewed = reopened.claim(renewed_at)
        self.assertEqual(first["id"], renewed["id"])
        self.assertFalse(self.store.finish(first["attempt_id"], 200, "Late", renewed_at))
        self.assertTrue(reopened.finish(renewed["attempt_id"], 200, "OK", renewed_at))


if __name__ == "__main__":
    unittest.main()
