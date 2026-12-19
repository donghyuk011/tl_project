"""Durable Alertmanager inbox, one recovery worker and a read-only incident feed."""
import logging
import os
import sqlite3
import threading
import time
from contextlib import contextmanager

from flask import Flask, Response, jsonify, request

from actions import POLICY, recover

log = logging.getLogger("gunicorn.error")
COOLDOWN = 300


class Inbox:
    def __init__(self, path, enabled):
        self.path = path
        self.enabled = enabled
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS incidents (
                fingerprint TEXT, started TEXT, alert TEXT, service TEXT,
                result TEXT, received INTEGER, attempted INTEGER, resolved INTEGER,
                PRIMARY KEY (fingerprint, started))""")
            # The worker may have exited between a Docker action and its verification.
            db.execute("UPDATE incidents SET result='escalated',attempted=? WHERE result='running'",
                       (int(time.time()),))

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def accept(self, items):
        now = int(time.time())
        with self.connect() as db:
            for item in items:
                labels = item["labels"]
                key = (item["fingerprint"], item["startsAt"])
                alert = labels["alertname"]
                service = labels.get("service", labels.get("job", "unknown"))
                if not all(isinstance(s, str) and 0 < len(s) < 128
                           for s in (*key, alert, service)):
                    raise ValueError("invalid alert fields")
                status = item["status"]
                if status not in ("firing", "resolved"):
                    raise ValueError("invalid status")
                db.execute("INSERT OR IGNORE INTO incidents VALUES (?,?,?,?,?,?,NULL,NULL)",
                           (*key, alert, service, "pending", now))
                if status == "resolved":
                    db.execute("""UPDATE incidents SET resolved=?,
                               result=CASE WHEN result='pending' THEN 'skipped' ELSE result END
                               WHERE fingerprint=? AND started=?""", (now, *key))
            db.execute("DELETE FROM incidents WHERE resolved < ?", (now - 30 * 86400,))

    def process_one(self):
        now = int(time.time())
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT rowid,* FROM incidents WHERE result='pending'
                             ORDER BY CASE service WHEN 'db' THEN 1 WHEN 'file' THEN 2
                             WHEN 'web-app' THEN 3 ELSE 4 END, rowid LIMIT 1""").fetchone()
            if not row:
                return False
            previous = db.execute("""SELECT 1 FROM incidents
                                  WHERE service=? AND attempted>? LIMIT 1""",
                                  (row["service"], now - COOLDOWN)).fetchone()
            db.execute("UPDATE incidents SET result='running' WHERE rowid=?", (row["rowid"],))

        alert, service = row["alert"], row["service"]
        try:
            if previous and (alert, service) in POLICY and self.enabled:
                result = "cooldown"
            else:
                result = recover(alert, service, self.enabled)
        except Exception:
            log.exception("recovery failed for %s %s", service, alert)
            result = "escalated"

        attempted = int(time.time()) if result in ("escalated", "restarted", "cleaned") else None
        with self.connect() as db:
            db.execute("UPDATE incidents SET result=?,attempted=? WHERE rowid=?",
                       (result, attempted, row["rowid"]))
        log.warning("service=%s alert=%s result=%s", service, alert, result)
        return True

    def worker(self):
        while True:
            try:
                if self.process_one():
                    continue
            except sqlite3.Error:
                log.exception("cannot process incident")
            time.sleep(1)


def create_app(path="/data/incidents.sqlite", start_worker=True):
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 256 * 1024
    inbox = Inbox(path, os.getenv("RECOVERY_ENABLED") == "true")
    if start_worker:
        threading.Thread(target=inbox.worker, daemon=True).start()

    @app.post("/alerts")
    def alerts():
        body = request.get_json()
        if not isinstance(body, dict) or not isinstance(body.get("alerts"), list):
            return "", 400
        try:
            inbox.accept(body["alerts"])
        except (ValueError, KeyError, TypeError, AttributeError):
            return "", 400
        return "", 202

    @app.get("/events")
    def events():
        with inbox.connect() as db:
            rows = db.execute("""SELECT alert,service,result,received,resolved FROM incidents
                              ORDER BY rowid DESC LIMIT 100""")
            return jsonify(enabled=inbox.enabled, incidents=[dict(row) for row in rows])

    @app.get("/metrics")
    def metrics():
        with inbox.connect() as db:
            counts = db.execute("""SELECT result, count(*) FROM incidents
                                  WHERE resolved IS NULL GROUP BY result""")
            lines = [f'noshut_recovery_open{{result="{result}"}} {count}'
                     for result, count in counts]
        lines.append(f"noshut_recovery_enabled {int(inbox.enabled)}")
        return Response("\n".join(lines) + "\n", content_type="text/plain; version=0.0.4")

    return app
