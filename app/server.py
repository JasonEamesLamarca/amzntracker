"""amznTracker service: hourly wishlist checks plus a small web dashboard.

  python3 -m app.server     (PORT, default 8090)
"""
import base64
import hashlib
import hmac
import json
import os
import random
import re
import threading
import traceback
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import tracker

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
LOG_LINES = []
MAX_BODY = 16 * 1024      # bytes; the dashboard only ever posts tiny JSON
MAX_CONNECTIONS = 32      # requests handled at once; extra connections are dropped
SOCKET_TIMEOUT = 15       # seconds a client may stay idle mid-request

with open(os.path.join(STATIC, "index.html"), "rb") as _f:
    INDEX_HTML = _f.read()
# Allow only the page's own inline script (by hash), so injected scripts can't run.
_SCRIPT_HASHES = " ".join(
    "'sha256-%s'" % base64.b64encode(hashlib.sha256(m).digest()).decode()
    for m in re.findall(rb"<script>(.*?)</script>", INDEX_HTML, re.S))
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src %s; style-src 'unsafe-inline'; "
        "img-src https: data:; connect-src 'self'; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'" % _SCRIPT_HASHES,
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
}


def log(msg, detail=None):
    """Log a line for the dashboard; `detail` (e.g. a traceback) goes only to the container log."""
    line = "%s %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line + ("\n" + detail if detail else ""), flush=True)
    LOG_LINES.append(line)
    del LOG_LINES[:-200]


class Scheduler:
    """Runs a check every N minutes (plus up to 5 random minutes), or when asked."""

    def __init__(self):
        self.wake = threading.Event()
        self.next_run = None
        self.running = False
        self.last_summary = None

    def plan_next(self):
        self.next_run = datetime.now() + timedelta(
            minutes=tracker.interval_minutes(), seconds=random.randint(0, 300))

    def run_check(self):
        self.running = True
        try:
            self.last_summary = tracker.check_all(log=log)
        except Exception as e:
            log("Check failed: %s (details in container log)" % type(e).__name__, traceback.format_exc())
        finally:
            self.running = False

    def loop(self):
        last = tracker.last_run_time()
        interval = timedelta(minutes=tracker.interval_minutes())
        if last is None or datetime.now() - last >= interval:
            self.next_run = datetime.now() + timedelta(seconds=30)
        else:
            self.next_run = last + interval + timedelta(seconds=random.randint(0, 300))
        log("Next check at %s" % self.next_run.strftime("%H:%M:%S"))
        while True:
            asked = self.wake.wait(timeout=20)
            if asked or datetime.now() >= self.next_run:
                self.wake.clear()
                self.run_check()
                self.plan_next()
                log("Next check at %s" % self.next_run.strftime("%H:%M:%S"))


SCHED = Scheduler()


class Handler(BaseHTTPRequestHandler):
    server_version = "amznTracker"
    sys_version = ""  # don't advertise the Python version
    timeout = SOCKET_TIMEOUT

    def log_message(self, fmt, *args):  # keep the container log for checks, not page loads
        pass

    # --- helpers ---
    def end_headers(self):
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        super().end_headers()

    def authorized(self):
        user, pw = os.environ.get("DASHBOARD_USER"), os.environ.get("DASHBOARD_PASSWORD")
        if not pw:
            return True
        want = "Basic " + base64.b64encode(("%s:%s" % (user or "admin", pw)).encode()).decode()
        if hmac.compare_digest(self.headers.get("Authorization", ""), want):
            return True
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="amznTracker"')
        self.end_headers()
        return False

    def send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ValueError("Bad Content-Length")
        if not 0 <= n <= MAX_BODY:
            raise ValueError("Request body too large")
        b = json.loads(self.rfile.read(n)) if n else {}
        if not isinstance(b, dict):
            raise ValueError("Expected a JSON object")
        return b

    # --- routes ---
    def do_GET(self):
        if self.path == "/healthz":
            return self.send(200, {"ok": True})
        if not self.authorized():
            return
        if self.path in ("/", "/index.html"):
            return self.send(200, INDEX_HTML, "text/html")
        if self.path == "/api/state":
            state = tracker.get_state(tracker.default_user_id())
            state["status"] = {
                "running": SCHED.running,
                "next_run": SCHED.next_run.isoformat(timespec="seconds") if SCHED.next_run else None,
                "now": datetime.now().isoformat(timespec="seconds"),
                "log": LOG_LINES[-30:],
            }
            return self.send(200, state)
        self.send(404, {"error": "not found"})

    def do_POST(self):
        if not self.authorized():
            return
        # Browsers can't send this header cross-site without asking first, which blocks
        # other websites from triggering actions here.
        if self.headers.get("X-Requested-With") != "fetch":
            return self.send(403, {"error": "missing X-Requested-With header"})
        try:
            b = self.body()
            parts = self.path.strip("/").split("/")
            if self.path == "/api/check":
                if SCHED.running:
                    return self.send(409, {"error": "A check is already running"})
                SCHED.wake.set()
                return self.send(200, {"ok": True})
            if self.path == "/api/lists":
                lid = tracker.add_list(tracker.default_user_id(), b.get("url", ""))
                log("List added: %s" % lid)
                SCHED.wake.set()
                return self.send(200, {"ok": True, "list_id": lid})
            if len(parts) == 4 and parts[:2] == ["api", "lists"] and parts[3] in ("delete", "toggle"):
                (tracker.remove_list if parts[3] == "delete" else tracker.toggle_list)(tracker.default_user_id(), parts[2])
                log("List %s: %s" % (parts[2], parts[3]))
                return self.send(200, {"ok": True})
            if self.path == "/api/settings":
                if "check_interval_min" in b:
                    v = int(b["check_interval_min"])
                    if not 15 <= v <= 1440:
                        raise ValueError("Interval must be between 15 and 1440 minutes")
                    tracker.set_setting("check_interval_min", v)
                    SCHED.plan_next()
                if "min_change_pct" in b:
                    v = float(b["min_change_pct"])
                    if not 0 <= v <= 100:
                        raise ValueError("Minimum change must be between 0 and 100 %")
                    tracker.set_setting("min_change_pct", v)
                return self.send(200, {"ok": True})
            if self.path == "/api/test-email":
                to = tracker.send_test_email()
                log("Test email sent to %s" % to)
                return self.send(200, {"ok": True, "to": to})
            self.send(404, {"error": "not found"})
        except (ValueError, KeyError) as e:
            self.send(400, {"error": str(e.args[0]) if e.args else type(e).__name__})
        except Exception as e:
            log("Request %s failed: %s (details in container log)" % (self.path, type(e).__name__),
                traceback.format_exc())
            self.send(500, {"error": "Something went wrong; see the container log"})


class Server(ThreadingHTTPServer):
    """Threaded server with a cap on simultaneous requests."""
    daemon_threads = True

    def __init__(self, *a, **kw):
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(*a, **kw)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


def main():
    tracker.load_env(os.environ.get("ENV_FILE") or tracker.default_env_file())
    tracker.init_db()
    port = int(os.environ.get("PORT", "8090"))
    threading.Thread(target=SCHED.loop, daemon=True).start()
    log("amznTracker on port %d, database %s" % (port, tracker.db_path()))
    Server(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
