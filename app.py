import base64
import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hmac import compare_digest
from pathlib import Path
from threading import Event, Thread
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

from flask import Flask, Response, abort, jsonify, request, send_from_directory
from waitress import serve

from store import Store
from stripe_history import StripeHistory, payment_event


DESTINATIONS = {"orders": "Order fulfillment", "ledger": "Finance ledger"}
SAMPLES = {
    "stripe": ("payment_intent.succeeded", {"id": "pi_example", "amount": 259900, "currency": "inr"}),
    "shopify": ("orders/updated", {"id": 1042, "financial_status": "paid"}),
    "github": ("deployment_status", {"environment": "production", "state": "success"}),
}


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def run_delivery(store, job, mock_origin, mock_secret):
    opener = build_opener(NoRedirects(), ProxyHandler({}))
    outgoing = Request(job["url"], job["payload"], {
        "Content-Type": job["content_type"],
        "X-Event-ID": job["event_id"],
        "X-Delivery-ID": job["id"],
    })
    if job["url"].startswith(mock_origin):
        outgoing.add_header("X-Demo-Key", mock_secret)
    status = None
    try:
        try:
            response = opener.open(outgoing, timeout=2)
        except HTTPError as error:
            response = error
        with response:
            status = response.getcode()
            preview = response.read(4096).decode("utf-8", errors="replace")
    except (OSError, URLError) as error:
        status, preview = None, str(error)
    store.finish(job["attempt_id"], status, preview)


def worker(store, stop, mock_origin, mock_secret):
    running = set()
    with ThreadPoolExecutor(max_workers=8) as pool:
        while not stop.is_set():
            try:
                for task in list(running):
                    if task.done():
                        running.remove(task)
                        task.result()
                while len(running) < 8 and (job := store.claim()):
                    running.add(pool.submit(run_delivery, store, job, mock_origin, mock_secret))
            except Exception:
                logging.exception("Delivery worker iteration failed")
            stop.wait(0.05)


def reconcile_stripe(store, history, stop):
    while not stop.is_set():
        try:
            if history.reconcile(store) == 100:
                continue
        except Exception:
            logging.exception("Stripe history check failed")
        stop.wait(15)


def create_app(store, password="", ingress_token="", mock_secret="", targets=None, *, history):
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024
    targets = targets or {}
    with closing(store.connect()) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS demo_modes (destination TEXT PRIMARY KEY, mode TEXT NOT NULL)")
        db.executemany("INSERT OR IGNORE INTO demo_modes VALUES (?, 'ok')",
                       [(key,) for key in DESTINATIONS])

    @app.before_request
    def authorize():
        if request.path == "/healthz":
            return
        if request.path.startswith("/receiver/"):
            if not mock_secret or not compare_digest(
                request.headers.get("X-Demo-Key", "").encode(), mock_secret.encode()
            ):
                abort(404)
            return
        if request.path.startswith("/hooks/"):
            if ingress_token and not compare_digest(
                request.headers.get("Authorization", "").encode(),
                ("Bearer " + ingress_token).encode(),
            ):
                abort(401)
            return
        expected = "Basic " + base64.b64encode(("demo:" + password).encode()).decode()
        if password and not compare_digest(request.headers.get("Authorization", "").encode(), expected.encode()):
            return Response("Sign in to open the demo.", 401,
                            {"WWW-Authenticate": 'Basic realm="Webhook demo"'})
        if request.method == "POST" and request.headers.get("X-Dashboard-Action") != "1":
            abort(403)

    @app.after_request
    def secure_response(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'"
        return response

    @app.errorhandler(400)
    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(413)
    def error_response(error):
        return jsonify(error=error.description), error.code

    @app.get("/healthz")
    def health():
        with closing(store.connect()) as db:
            db.execute("SELECT id FROM events LIMIT 1").fetchone()
        return {"status": "ok"}

    @app.get("/")
    @app.get("/<any(app.js, style.css):asset>")
    def index(asset="index.html"):
        return send_from_directory(Path(__file__).parent / "static", asset)

    @app.post("/hooks/<source>")
    def intake(source):
        if source not in SAMPLES:
            abort(404)
        payload = request.get_data()
        provider_id = None
        if source == "stripe":
            event = request.get_json(silent=True)
            if isinstance(event, dict):
                candidate = event.get("id")
                if isinstance(candidate, str) and candidate.startswith("evt_") and 4 < len(candidate) <= 255:
                    provider_id = candidate
        return {"id": store.accept(source, payload, request.content_type or "application/octet-stream",
                                   provider_id=provider_id)}, 202

    @app.post("/api/sample/<source>")
    def sample(source):
        if source not in SAMPLES:
            abort(404)
        if source == "stripe":
            event = payment_event()
            return {"id": store.accept(source, json.dumps(event).encode(), provider_id=event["id"])}, 202
        event, example = SAMPLES[source]
        body = json.dumps({"type": event, "id": "evt_" + uuid4().hex[:12], "data": example}).encode()
        return {"id": store.accept(source, body)}, 202

    @app.post("/api/demo/stripe/missed")
    def missed_stripe_event():
        return {"provider_id": history.record()["id"]}, 201

    @app.post("/api/demo/stripe/check")
    def check_stripe_history():
        return {"checked": history.reconcile(store)}

    @app.post("/api/demo/stripe/retry/<provider_id>")
    def retry_stripe_event(provider_id):
        payload = history.get(provider_id)
        if payload is None:
            abort(404)
        return {"id": store.accept("stripe", payload, provider_id=provider_id)}, 202

    @app.get("/api/events")
    def events():
        offset = request.args.get("offset", 0, type=int)
        if offset < 0 or offset > 100000:
            abort(400)
        with closing(store.connect()) as db:
            rows = db.execute("""
                SELECT e.id, e.source, e.received_at, d.destination_id, d.state, d.run_at,
                       p.provider_id, p.recovered
                FROM (SELECT id, source, received_at FROM events
                      ORDER BY received_at DESC, id DESC LIMIT 26 OFFSET ?) e
                JOIN deliveries d ON d.event_id = e.id
                LEFT JOIN provider_events p ON p.event_id = e.id
                ORDER BY e.received_at DESC, e.id DESC, d.destination_id
            """, (offset,))
            items = {}
            for row in rows:
                item = items.setdefault(row["id"], {
                    "id": row["id"], "source": row["source"], "received_at": row["received_at"],
                    "provider_id": row["provider_id"], "recovered": bool(row["recovered"]),
                    "deliveries": [],
                })
                item["deliveries"].append(dict(destination=row["destination_id"], state=row["state"],
                                                next_attempt=row["run_at"]))
            modes = dict(db.execute("SELECT destination, mode FROM demo_modes"))
            summaries = db.execute("""
                SELECT destination_id, state, COUNT(*) AS total, MIN(e.received_at) AS oldest
                FROM deliveries d JOIN events e ON d.event_id = e.id
                GROUP BY destination_id, state
            """)
            destinations = {key: {"name": name, "mode": None if key in targets else modes[key],
                                  "counts": {}, "oldest": None}
                            for key, name in DESTINATIONS.items()}
            for row in summaries:
                destination = destinations[row["destination_id"]]
                destination["counts"][row["state"]] = row["total"]
                if row["state"] == "exhausted":
                    destination["oldest"] = row["oldest"]
        return {"events": list(items.values())[:25], "more": len(items) > 25, "destinations": destinations}

    @app.get("/api/events/<event_id>")
    def event_detail(event_id):
        with closing(store.connect()) as db:
            event = db.execute("""
                SELECT e.*, p.provider_id, COALESCE(p.recovered, 0) AS recovered
                FROM events e LEFT JOIN provider_events p ON p.event_id = e.id WHERE e.id = ?
            """, (event_id,)).fetchone()
            if event is None:
                abort(404)
            deliveries = db.execute(
                "SELECT * FROM deliveries WHERE event_id = ? ORDER BY destination_id", (event_id,)
            ).fetchall()
            return {**dict(event), "payload": event["payload"].decode("utf-8", errors="replace"),
                    "deliveries": [dict(delivery, attempts=[dict(attempt) for attempt in db.execute(
                        "SELECT * FROM attempts WHERE delivery_id = ? ORDER BY started_at DESC",
                        (delivery["id"],)
                    )]) for delivery in deliveries]}

    @app.post("/api/destinations/<destination>/mode")
    def set_mode(destination):
        data = request.get_json(silent=True) or {}
        mode = data.get("mode") if isinstance(data, dict) else None
        if destination not in DESTINATIONS or destination in targets or mode not in ("ok", "fail", "slow"):
            abort(400)
        with closing(store.connect()) as db, db:
            db.execute("UPDATE demo_modes SET mode = ? WHERE destination = ?", (mode, destination))
        return {"mode": mode}

    @app.post("/api/destinations/<destination>/replay")
    @app.post("/api/destinations/<destination>/replay/<delivery_id>")
    def replay(destination, delivery_id=None):
        if destination not in DESTINATIONS:
            abort(404)
        return {"queued": store.replay(destination, delivery_id)}

    @app.post("/receiver/<destination>")
    def receiver(destination):
        with closing(store.connect()) as db:
            row = db.execute("SELECT mode FROM demo_modes WHERE destination = ?", (destination,)).fetchone()
        if row is None:
            abort(404)
        if row["mode"] == "fail":
            return {"error": "Simulated outage"}, 503
        if row["mode"] == "slow":
            sleep(3)
        return {"accepted": request.headers.get("X-Event-ID")}

    return app


def main():
    port = int(os.environ.get("PORT", "8080"))
    bind = os.environ.get("BIND", "127.0.0.1")
    password = os.environ.get("DEMO_PASSWORD", "")
    token = os.environ.get("INGRESS_TOKEN", "")
    if bind != "127.0.0.1" and (not password or not token):
        raise SystemExit("Set DEMO_PASSWORD and INGRESS_TOKEN before binding publicly.")
    path = Path(os.environ.get("DB_PATH", "events.sqlite3"))
    history_path = Path(os.environ.get("STRIPE_HISTORY_PATH", path.with_name("stripe-history.sqlite3")))
    if path.resolve() == history_path.resolve():
        raise SystemExit("The fake Stripe history needs its own database file.")
    history = StripeHistory(history_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    store = Store(path, retry_delays=(2, 5, 10) if os.environ.get("DEMO_FAST_RETRIES") == "1" else None)
    mock_secret = uuid4().hex
    targets = {key: os.environ[key.upper() + "_TARGET"] for key in DESTINATIONS
               if os.environ.get(key.upper() + "_TARGET")}
    if any(not url.startswith(("https://", "http://")) for url in targets.values()):
        raise SystemExit("Receiver targets must be HTTP or HTTPS URLs.")
    for source in SAMPLES:
        for key in DESTINATIONS:
            store.route(source, key, targets.get(key, f"http://127.0.0.1:{port}/receiver/{key}"))
    app = create_app(store, password, token, mock_secret, targets, history=history)
    mock_origin = f"http://127.0.0.1:{port}/receiver/"
    stop = Event()
    thread = Thread(target=worker, args=(store, stop, mock_origin, mock_secret), daemon=True)
    reconciliation = Thread(target=reconcile_stripe, args=(store, history, stop), daemon=True)
    thread.start()
    reconciliation.start()
    try:
        serve(app, host=bind, port=port, threads=16, channel_timeout=15,
              max_request_body_size=app.config["MAX_CONTENT_LENGTH"])
    finally:
        stop.set()
        thread.join()
        reconciliation.join()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()



