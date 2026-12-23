import sqlite3
from contextlib import closing
from time import time
from uuid import uuid4


SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY, source TEXT NOT NULL, payload BLOB NOT NULL,
    content_type TEXT NOT NULL, received_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS destinations (
    id TEXT PRIMARY KEY, url TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS routes (
    source TEXT NOT NULL, destination_id TEXT NOT NULL REFERENCES destinations(id),
    PRIMARY KEY (source, destination_id)
);
CREATE TABLE IF NOT EXISTS deliveries (
    id TEXT PRIMARY KEY, event_id TEXT NOT NULL REFERENCES events(id),
    destination_id TEXT NOT NULL REFERENCES destinations(id), url TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending', run_at REAL NOT NULL,
    lease_until REAL, attempts_in_cycle INTEGER NOT NULL DEFAULT 0,
    UNIQUE (event_id, destination_id)
);
CREATE INDEX IF NOT EXISTS delivery_queue ON deliveries(state, run_at);
CREATE TABLE IF NOT EXISTS attempts (
    id TEXT PRIMARY KEY, delivery_id TEXT NOT NULL REFERENCES deliveries(id),
    started_at REAL NOT NULL, finished_at REAL,
    outcome TEXT NOT NULL DEFAULT 'running', status_code INTEGER,
    response_preview TEXT
);
CREATE INDEX IF NOT EXISTS attempt_history ON attempts(delivery_id, started_at);
CREATE UNIQUE INDEX IF NOT EXISTS one_live_attempt
    ON attempts(delivery_id) WHERE outcome = 'running';
CREATE TABLE IF NOT EXISTS provider_events (
    source TEXT NOT NULL, provider_id TEXT NOT NULL,
    event_id TEXT NOT NULL REFERENCES events(id), recovered INTEGER NOT NULL,
    PRIMARY KEY (source, provider_id), UNIQUE (event_id)
);
CREATE TABLE IF NOT EXISTS recovery_checkpoints (
    source TEXT PRIMARY KEY, position INTEGER NOT NULL
);
"""

RETRY_DELAYS = (5, 30, 120, 600, 1200)
LEASE_SECONDS = 30


class Store:
    def __init__(self, path, retry_delays=None):
        self.path = path
        self.retry_delays = RETRY_DELAYS if retry_delays is None else retry_delays
        with closing(self.connect()) as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(SCHEMA)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level="IMMEDIATE")
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA synchronous = FULL")
        return db

    def route(self, source, destination_id, url):
        with closing(self.connect()) as db, db:
            db.execute("""
                INSERT INTO destinations VALUES (?, ?)
                ON CONFLICT(id) DO UPDATE SET url = excluded.url
            """, (destination_id, url))
            db.execute("INSERT OR IGNORE INTO routes VALUES (?, ?)", (source, destination_id))

    def accept(self, source, payload, content_type="application/json", *,
               provider_id=None, recovery_position=None):
        event_id, now = uuid4().hex, time()
        with closing(self.connect()) as db, db:
            if provider_id is not None:
                db.execute("BEGIN IMMEDIATE")
                existing = db.execute("""
                    SELECT event_id FROM provider_events WHERE source = ? AND provider_id = ?
                """, (source, provider_id)).fetchone()
                if recovery_position is not None:
                    db.execute("""
                        INSERT INTO recovery_checkpoints VALUES (?, ?)
                        ON CONFLICT(source) DO UPDATE SET
                            position = MAX(recovery_checkpoints.position, excluded.position)
                    """, (source, recovery_position))
                if existing:
                    return existing["event_id"]
            db.execute("INSERT INTO events VALUES (?, ?, ?, ?, ?)",
                       (event_id, source, payload, content_type, now))
            if provider_id is not None:
                db.execute("INSERT INTO provider_events VALUES (?, ?, ?, ?)",
                           (source, provider_id, event_id, int(recovery_position is not None)))
            targets = db.execute("""
                SELECT d.id, d.url FROM routes r JOIN destinations d
                ON r.destination_id = d.id WHERE r.source = ?
            """, (source,)).fetchall()
            if not targets:
                raise ValueError("Source has no destinations")
            db.executemany("""
                INSERT INTO deliveries (id, event_id, destination_id, url, run_at)
                VALUES (?, ?, ?, ?, ?)
            """, [(uuid4().hex, event_id, target["id"], target["url"], now) for target in targets])
        return event_id

    def checkpoint(self, source):
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT position FROM recovery_checkpoints WHERE source = ?", (source,)
            ).fetchone()
            return row["position"] if row else 0

    def claim(self, now=None, per_destination=2):
        now = time() if now is None else now
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                UPDATE attempts SET outcome = 'interrupted', finished_at = ?
                WHERE outcome = 'running' AND delivery_id IN (
                    SELECT id FROM deliveries WHERE state = 'running' AND lease_until <= ?
                )
            """, (now, now))
            db.execute("""
                UPDATE deliveries SET state = 'pending', lease_until = NULL, run_at = ?
                WHERE state = 'running' AND lease_until <= ?
            """, (now, now))
            row = db.execute("""
                SELECT d.*, e.payload, e.content_type FROM deliveries d
                JOIN events e ON e.id = d.event_id
                WHERE d.state = 'pending' AND d.run_at <= ?
                AND (SELECT COUNT(*) FROM deliveries active
                     WHERE active.destination_id = d.destination_id
                     AND active.state = 'running') < ?
                ORDER BY d.run_at, d.id LIMIT 1
            """, (now, per_destination)).fetchone()
            if row is None:
                return None
            attempt_id = uuid4().hex
            db.execute("UPDATE deliveries SET state = 'running', lease_until = ? WHERE id = ?",
                       (now + LEASE_SECONDS, row["id"]))
            db.execute("INSERT INTO attempts (id, delivery_id, started_at) VALUES (?, ?, ?)",
                       (attempt_id, row["id"], now))
            return dict(row, attempt_id=attempt_id)

    def finish(self, attempt_id, status_code, preview, now=None):
        now = time() if now is None else now
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT d.id, d.attempts_in_cycle FROM attempts a JOIN deliveries d
                ON a.delivery_id = d.id WHERE a.id = ? AND a.outcome = 'running'
                AND d.lease_until > ?
            """, (attempt_id, now)).fetchone()
            if row is None:
                return False
            delivered = status_code is not None and 200 <= status_code < 300
            previous = row["attempts_in_cycle"]
            state, run_at = "delivered", now
            if not delivered:
                state = "exhausted"
                if previous < len(self.retry_delays):
                    state, run_at = "pending", now + self.retry_delays[previous]
            db.execute("""
                UPDATE attempts SET outcome = ?, finished_at = ?, status_code = ?,
                    response_preview = ? WHERE id = ?
            """, ("succeeded" if delivered else "failed", now, status_code, preview[:4096], attempt_id))
            db.execute("""
                UPDATE deliveries SET state = ?, run_at = ?, lease_until = NULL,
                    attempts_in_cycle = attempts_in_cycle + 1 WHERE id = ?
            """, (state, run_at, row["id"]))
            return True

    def replay(self, destination_id, delivery_id=None):
        with closing(self.connect()) as db, db:
            return db.execute("""
                UPDATE deliveries SET state = 'pending', attempts_in_cycle = 0, run_at = ?
                WHERE state = 'exhausted' AND destination_id = ?
                AND (? IS NULL OR id = ?)
            """, (time(), destination_id, delivery_id, delivery_id)).rowcount

