"""
Worker-process observability (3.3): the heartbeat thread and the optional metrics port.

The job, sync and webhook metrics are produced in the worker process, so it serves
its own /metrics when WORKER_METRICS_PORT is set (same bearer token as the API's,
METRICS_TOKEN; METRICS_ENABLED must be true). It binds to WORKER_METRICS_HOST
(default 127.0.0.1); expose it only on a private network, never through a public
load balancer.
"""

import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from observability import health, metrics

logger = logging.getLogger("supply_chain_worker")


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 (http.server API)
        if self.path.split("?", 1)[0] != "/metrics" or not metrics.authorized(self.headers.get("Authorization", "")):
            self.send_response(404)
            self.end_headers()
            return

        body = metrics.render()
        self.send_response(200)
        self.send_header("Content-Type", metrics.CONTENT_TYPE)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):  # no access log: paths and clients stay out of the logs
        pass


def start_metrics_server():
    """Start the worker's metrics port if configured. Returns the server (keep a reference) or None."""

    raw = os.getenv("WORKER_METRICS_PORT", "").strip()

    if not raw:
        return None

    try:
        port = int(raw)
    except ValueError:
        raise RuntimeError("WORKER_METRICS_PORT must be a port number.") from None

    if not 1 <= port <= 65535:
        raise RuntimeError("WORKER_METRICS_PORT must be a port number.")

    metrics.validate_env()

    if not metrics.enabled():
        logger.warning("WORKER_METRICS_PORT is set but METRICS_ENABLED is not true; the worker metrics port stays closed.")
        return None

    server = ThreadingHTTPServer((os.getenv("WORKER_METRICS_HOST", "127.0.0.1"), port), _Handler)
    threading.Thread(target=server.serve_forever, name="worker-metrics", daemon=True).start()
    logger.info("Worker metrics on port %s (bearer token required)", port)
    return server


class Heartbeat:
    """Beats every `interval` seconds on a daemon thread, so a long nightly sweep does not look like a dead worker."""

    def __init__(self, interval: int = 30):
        self.interval = interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="worker-heartbeat", daemon=True)

    def _run(self):
        while not self._stop.is_set():
            health.beat()
            self._stop.wait(self.interval)

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
