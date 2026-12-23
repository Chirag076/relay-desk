"""Synthetic Stripe history. It can be written while Relay Desk is stopped."""

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from time import time
from uuid import uuid4


def payment_event():
    return {
        "id": "evt_" + uuid4().hex,
        "type": "payment_intent.succeeded",
        "created": int(time()),
        "data": {"object": {"id": "pi_example", "amount": 259900, "currency": "inr"}},
    }


class StripeHistory:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS stripe_events (
                    position INTEGER PRIMARY KEY AUTOINCREMENT,
                    provider_id TEXT NOT NULL UNIQUE,
                    payload BLOB NOT NULL
                )
            """)

    def record(self):
        event = payment_event()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO stripe_events (provider_id, payload) VALUES (?, ?)",
                       (event["id"], json.dumps(event).encode()))
        return event

    def after(self, position):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("""
                SELECT position, provider_id, payload FROM stripe_events
                WHERE position > ? ORDER BY position LIMIT 100
            """, (position,)).fetchall()

    def get(self, provider_id):
        with closing(sqlite3.connect(self.path)) as db:
            entry = db.execute("SELECT payload FROM stripe_events WHERE provider_id = ?", (provider_id,))
            row = entry.fetchone()
            return row[0] if row else None

    def reconcile(self, store):
        batch = self.after(store.checkpoint("stripe"))
        for position, provider_id, payload in batch:
            store.accept("stripe", payload, provider_id=provider_id, recovery_position=position)
        return len(batch)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="stripe-history.sqlite3", help="Independent fake Stripe database")
    args = parser.parse_args()
    print(json.dumps(StripeHistory(args.db).record()))


if __name__ == "__main__":
    main()
