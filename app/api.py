"""Health endpoint (Flask). Reports facts that matter; HTTP 200 only means the assistant is up, not that business actions worked."""
import time
from datetime import datetime, timezone

from flask import Flask, jsonify


def create_app(store, started_at=None):
    app = Flask(__name__)
    started_at = started_at or time.time()

    @app.get("/health")
    def health():
        try:
            pending_out = store.pending_outbound()
            pending_writes = store.pending_intents()
            with store._conn() as c:
                c.execute("SELECT 1")
            oldest = min((r["created_utc"] for r in pending_out), default=None)
            status = "degraded" if (len(pending_out) > 20 or len(pending_writes) > 20) else "ok"
            return jsonify(status=status, db=True, uptime_s=int(time.time() - started_at),
                           pending_outbox=len(pending_out), oldest_pending_outbox=oldest,
                           pending_write_intents=len(pending_writes),
                           now=datetime.now(timezone.utc).isoformat())
        except Exception as e:
            return jsonify(status="error", db=False, error=type(e).__name__), 503
    return app
