"""amznTracker service: hourly wishlist checks plus a small multi-user web dashboard.

  python3 -m app.server     (PORT, default 8090)

Meant to run behind a TLS reverse proxy (set BASE_URL=https://... and TRUSTED_PROXIES).
"""
import base64
import hashlib
import hmac
import ipaddress
import json
import os
import random
import re
import secrets
import threading
import traceback
import urllib.parse
from datetime import datetime, timedelta
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__, auth, tracker

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
LOG_LINES = []
MAX_BODY = 16 * 1024      # bytes; the dashboard only ever posts tiny JSON
MAX_CONNECTIONS = 32      # requests handled at once; extra connections are dropped
SOCKET_TIMEOUT = 15       # seconds a client may stay idle mid-request
MANUAL_CHECK_GAP = timedelta(minutes=10)  # non-admins can start a check at most this often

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
    "Referrer-Policy": "no-referrer",  # invite/reset tokens live in the URL fragment; send nothing
    "Cross-Origin-Opener-Policy": "same-origin",
}

# Set by main() from the environment; tests set them directly.
CONFIG = {"base_url": "", "trusted_proxies": [], "setup_code": None}


def log(msg, detail=None):
    """Log a line for the admin's dashboard; `detail` (e.g. a traceback) goes only to the container log."""
    line = "%s %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line + ("\n" + detail if detail else ""), flush=True)
    LOG_LINES.append(line)
    del LOG_LINES[:-200]


def parse_proxies(value):
    nets = []
    for part in (value or "").split(","):
        if part.strip():
            nets.append(ipaddress.ip_network(part.strip(), strict=False))
    return nets


def https():
    return CONFIG["base_url"].startswith("https://")


def cookie_name():
    # __Host- cookies must be Secure, Path=/ and have no Domain: browsers enforce it.
    return "__Host-amzntracker" if https() else "amzntracker_session"


class Scheduler:
    """Runs a check every N minutes (plus up to 5 random minutes), or when asked."""

    def __init__(self):
        self.wake = threading.Event()
        self.next_run = None
        self.running = False
        self.last_summary = None
        self.last_manual = None
        self.lock = threading.Lock()
        self.pending = set()   # newly added lists to check right away
        self.full = False      # a full check was asked for

    def request(self, list_id=None):
        """Ask for a check of one new list, or (no argument) of every list."""
        with self.lock:
            if list_id is None:
                self.full = True
            else:
                self.pending.add(list_id)
        self.wake.set()

    def plan_next(self):
        self.next_run = datetime.now() + timedelta(
            minutes=tracker.interval_minutes(), seconds=random.randint(0, 300))

    def run_check(self, only=None):
        self.running = True
        try:
            self.last_summary = tracker.check_all(log=log, only=only)
        except Exception as e:
            log("Check failed: %s (details in container log)" % type(e).__name__, traceback.format_exc())
        finally:
            self.running = False
        try:
            auth.prune()
        except Exception:
            log("Cleanup of old sessions failed (details in container log)", traceback.format_exc())

    def loop(self):
        last = tracker.last_run_time()
        interval = timedelta(minutes=tracker.interval_minutes())
        if last is None or datetime.now() - last >= interval:
            self.next_run = datetime.now() + timedelta(seconds=30)
        else:
            self.next_run = last + interval + timedelta(seconds=random.randint(0, 300))
        log("Next check at %s" % self.next_run.strftime("%H:%M:%S"))
        while True:
            self.wake.wait(timeout=20)
            self.wake.clear()
            with self.lock:
                full, only = self.full, set(self.pending)
                self.full, self.pending = False, set()
            if full or datetime.now() >= self.next_run:
                self.run_check()
                self.plan_next()
                log("Next check at %s" % self.next_run.strftime("%H:%M:%S"))
            elif only:
                self.run_check(only=only)


SCHED = Scheduler()


class HttpError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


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
        if https():
            self.send_header("Strict-Transport-Security", "max-age=31536000")
        super().end_headers()

    def from_proxy(self):
        try:
            peer = ipaddress.ip_address(self.client_address[0])
        except ValueError:
            return False
        return any(peer in net for net in CONFIG["trusted_proxies"])

    def client_ip(self):
        """The visitor's address: the proxy's last X-Forwarded-For hop, but only from a trusted proxy."""
        if self.from_proxy():
            hops = [h.strip() for h in self.headers.get("X-Forwarded-For", "").split(",") if h.strip()]
            if hops:
                return hops[-1][:64]
        return self.client_address[0]

    def redirect_to_https(self):
        """Behind the proxy, answer plain-HTTP requests with a redirect to BASE_URL."""
        if https() and self.from_proxy() and self.headers.get("X-Forwarded-Proto", "").lower() == "http":
            self.send_response(308)
            self.send_header("Location", CONFIG["base_url"].rstrip("/") + self.path)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return True
        return False

    def send(self, code, body, ctype="application/json", cookie=None):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(data)

    def session_cookie(self, token):
        attrs = "Path=/; HttpOnly; SameSite=Lax" + ("; Secure" if https() else "")
        if token is None:
            return "%s=; Max-Age=0; %s" % (cookie_name(), attrs)
        return "%s=%s; Max-Age=%d; %s" % (cookie_name(), token, auth.SESSION_DAYS * 86400, attrs)

    def token(self):
        try:
            jar = SimpleCookie(self.headers.get("Cookie", ""))
        except Exception:
            return None
        m = jar.get(cookie_name())
        return m.value if m else None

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

    def same_origin(self):
        """Browsers send Origin on POST; it must be this site."""
        origin = self.headers.get("Origin")
        if origin is None:
            return True  # not a browser (curl, tests); X-Requested-With and the CSRF token still apply
        if CONFIG["base_url"]:
            u = urllib.parse.urlsplit(CONFIG["base_url"])
            want = "%s://%s" % (u.scheme, u.netloc)
        else:
            want = "http://%s" % self.headers.get("Host", "")
        return hmac.compare_digest(origin.rstrip("/"), want)

    def signed_in(self, token):
        user, csrf = auth.session_user(token)
        if user is None:
            raise HttpError(401, "Please sign in")
        return user, csrf

    def link(self, fragment):
        base = CONFIG["base_url"]
        if not base:
            raise HttpError(503, "BASE_URL is not set, so links can't be emailed")
        return base.rstrip("/") + "/#" + fragment

    # --- routes ---
    def do_GET(self):
        if self.path == "/healthz":
            return self.send(200, {"ok": True})
        if self.redirect_to_https():
            return
        if self.path in ("/", "/index.html"):
            return self.send(200, INDEX_HTML, "text/html")
        try:
            if self.path == "/api/me":
                user, csrf = auth.session_user(self.token())
                if user is None:
                    return self.send(401, {"error": "Please sign in", "setup_needed": auth.admin_needs_setup()})
                return self.send(200, {"user": user, "csrf": csrf})
            if self.path == "/api/state":
                user, _ = self.signed_in(self.token())
                return self.send(200, self.state(user))
            if self.path == "/api/admin":
                user, _ = self.signed_in(self.token())
                if not user["is_admin"]:
                    raise HttpError(403, "Admins only")
                return self.send(200, {"users": auth.list_users(), "invites": auth.list_invites(),
                                       "limits": {"per_user": tracker.MAX_LISTS_PER_USER,
                                                  "total": tracker.MAX_LISTS_TOTAL}})
            self.send(404, {"error": "not found"})
        except HttpError as e:
            self.send(e.code, {"error": str(e)})
        except Exception as e:
            log("Request %s failed: %s (details in container log)" % (self.path, type(e).__name__),
                traceback.format_exc())
            self.send(500, {"error": "Something went wrong; see the container log"})

    def state(self, user):
        state = tracker.get_state(user["id"])
        state["user"] = user
        state["status"] = {
            "running": SCHED.running,
            "next_run": SCHED.next_run.isoformat(timespec="seconds") if SCHED.next_run else None,
            "now": datetime.now().isoformat(timespec="seconds"),
        }
        if user["is_admin"]:
            state["status"]["log"] = LOG_LINES[-30:]
        else:  # alert recipients and mail setup are the admin's business
            state["settings"] = {k: v for k, v in state["settings"].items()
                                 if k in ("check_interval_min", "min_change_pct", "site")}
        return state

    def do_POST(self):
        if self.redirect_to_https():
            return
        # Browsers can't send this header cross-site without asking first (CORS preflight).
        if self.headers.get("X-Requested-With") != "fetch":
            return self.send(403, {"error": "missing X-Requested-With header"})
        if not self.same_origin():
            return self.send(403, {"error": "cross-site request refused"})
        try:
            b = self.body()
            public = PUBLIC_POST.get(self.path)
            if public:
                return public(self, b)
            token = self.token()
            user, csrf = self.signed_in(token)
            if not hmac.compare_digest(self.headers.get("X-CSRF-Token", ""), csrf):
                raise HttpError(403, "Your session token is out of date; reload the page")
            return self.private_post(user, token, b)
        except HttpError as e:
            self.send(e.code, {"error": str(e)})
        except auth.RateLimited as e:
            self.send(429, {"error": str(e)})
        except auth.AuthError as e:
            self.send(400, {"error": str(e)})
        except (ValueError, KeyError) as e:
            self.send(400, {"error": str(e.args[0]) if e.args else type(e).__name__})
        except Exception as e:
            log("Request %s failed: %s (details in container log)" % (self.path, type(e).__name__),
                traceback.format_exc())
            self.send(500, {"error": "Something went wrong; see the container log"})

    # --- signed-out actions ---
    def post_login(self, b):
        token, csrf, user = auth.login(text(b, "email"), text(b, "password"), self.client_ip())
        self.send(200, {"user": user, "csrf": csrf}, cookie=self.session_cookie(token))

    def post_setup(self, b):
        if not auth.admin_needs_setup():
            raise HttpError(409, "Setup is already complete")
        auth.check_setup_code(text(b, "code"), CONFIG["setup_code"], self.client_ip())
        uid = auth.complete_setup(text(b, "password"), text(b, "email") or None)
        CONFIG["setup_code"] = None
        log("Admin account set up")
        token, csrf = auth.create_session(uid)
        self.send(200, {"user": auth.get_user(uid), "csrf": csrf}, cookie=self.session_cookie(token))

    def post_invite_info(self, b):
        self.send(200, auth.invite_info(text(b, "token")))

    def post_invite_accept(self, b):
        token, csrf, user = auth.accept_invite(text(b, "token"), text(b, "email"), text(b, "display_name"),
                                               text(b, "password"))
        log("New account from an invite: user %d" % user["id"])
        self.send(200, {"user": user, "csrf": csrf}, cookie=self.session_cookie(token))

    def post_forgot(self, b):
        email = text(b, "email")
        self.link("")  # fail early if links can't be built
        found = auth.request_reset(email, self.client_ip())
        if found:
            u, token = found
            link = self.link("reset=" + token)
            message = ("Someone (hopefully you) asked to reset your amznTracker password.\n\n"
                    "Choose a new one here (valid for %d hour):\n%s\n\n"
                    "If it wasn't you, ignore this email; your password stays the same." % (auth.RESET_HOURS, link))
            try:
                tracker.send_email("amznTracker: reset your password", message, to=u["email"])
            except Exception as e:
                log("Password reset email failed: %s" % type(e).__name__, traceback.format_exc())
        # Same answer whether or not the account exists.
        self.send(200, {"ok": True})

    def post_reset(self, b):
        token, csrf, user = auth.reset_password(text(b, "token"), text(b, "password"))
        log("Password reset used: user %d" % user["id"])
        self.send(200, {"user": user, "csrf": csrf}, cookie=self.session_cookie(token))

    # --- signed-in actions ---
    def private_post(self, user, token, b):
        uid, admin = user["id"], bool(user["is_admin"])
        path = self.path
        parts = path.strip("/").split("/")
        if path == "/api/logout":
            auth.logout(token, everywhere=bool(b.get("everywhere")))
            return self.send(200, {"ok": True}, cookie=self.session_cookie(None))
        if path == "/api/password":
            new_token, csrf = auth.change_password(uid, text(b, "current"), text(b, "new"), keep_token=True)
            return self.send(200, {"ok": True, "csrf": csrf}, cookie=self.session_cookie(new_token))
        if path == "/api/check":
            if SCHED.running:
                raise HttpError(409, "A check is already running")
            last = tracker.last_run_time()
            recent = max(filter(None, [last, SCHED.last_manual]), default=None)
            if not admin and recent and datetime.now() - recent < MANUAL_CHECK_GAP:
                raise HttpError(429, "The lists were checked less than %d minutes ago"
                                % (MANUAL_CHECK_GAP.seconds // 60))
            SCHED.last_manual = datetime.now()
            SCHED.request()
            return self.send(200, {"ok": True})
        if path == "/api/lists":
            lid = tracker.add_list(uid, text(b, "url"))
            log("List %s followed by user %d" % (lid, uid))
            if tracker.needs_first_check(lid):  # someone else's list is already being checked
                SCHED.request(lid)
            return self.send(200, {"ok": True, "list_id": lid})
        if len(parts) == 6 and parts[:2] == ["api", "lists"] and parts[3] == "items" and parts[5] == "mute":
            muted = tracker.toggle_mute(uid, parts[2], parts[4])
            return self.send(200, {"ok": True, "muted": muted})
        if path == "/api/account":
            name = text(b, "display_name", None) if "display_name" in b else None
            tracker.set_preferences(uid, min_change_pct=b.get("min_change_pct"),
                                    email_alerts=b.get("email_alerts"), display_name=name)
            return self.send(200, {"ok": True, "user": auth.get_user(uid)})
        if len(parts) == 4 and parts[:2] == ["api", "lists"] and parts[3] in ("delete", "toggle"):
            (tracker.remove_list if parts[3] == "delete" else tracker.toggle_list)(uid, parts[2])
            log("List %s: %s by user %d" % (parts[2], parts[3], uid))
            return self.send(200, {"ok": True})
        # Everything below changes the whole service.
        if not admin:
            raise HttpError(403, "Admins only")
        if path == "/api/settings":
            if "check_interval_min" in b:
                try:
                    v = int(b["check_interval_min"])
                except (TypeError, ValueError):
                    raise ValueError("Interval must be a whole number of minutes")
                if not 15 <= v <= 1440:
                    raise ValueError("Interval must be between 15 and 1440 minutes")
                tracker.set_setting("check_interval_min", v)
                SCHED.plan_next()
            return self.send(200, {"ok": True})
        if path == "/api/test-email":
            to = tracker.send_test_email(user["email"])
            log("Test email sent")
            return self.send(200, {"ok": True, "to": to})
        if path == "/api/admin/invites":
            iid, tok = auth.create_invite(uid, text(b, "email") or None)
            log("Invite %d created" % iid)
            return self.send(200, {"ok": True, "id": iid, "link": self.invite_link(tok)})
        if len(parts) == 5 and parts[:3] == ["api", "admin", "invites"] and parts[4] == "revoke":
            auth.revoke_invite(_int(parts[3]))
            return self.send(200, {"ok": True})
        if len(parts) == 5 and parts[:3] == ["api", "admin", "users"] and parts[4] in ("disable", "enable", "delete"):
            target = _int(parts[3])
            if parts[4] == "delete":
                auth.delete_user(uid, target)
            else:
                auth.set_disabled(uid, target, parts[4] == "disable")
            log("User %d: %s" % (target, parts[4]))
            return self.send(200, {"ok": True})
        self.send(404, {"error": "not found"})

    def invite_link(self, token):
        base = CONFIG["base_url"] or "http://%s" % self.headers.get("Host", "localhost")
        return base.rstrip("/") + "/#invite=" + token


def text(b, key, default=""):
    """A JSON field that must be a string (or absent). Anything else is a 400, not a crash."""
    v = b.get(key, default)
    if v is None:
        return default
    if not isinstance(v, str):
        raise ValueError("%s must be text" % key)
    return v


def _int(s):
    try:
        return int(s)
    except ValueError:
        raise KeyError("Bad id")


PUBLIC_POST = {
    "/api/login": Handler.post_login,
    "/api/setup": Handler.post_setup,
    "/api/invite/info": Handler.post_invite_info,
    "/api/invite/accept": Handler.post_invite_accept,
    "/api/password/forgot": Handler.post_forgot,
    "/api/password/reset": Handler.post_reset,
}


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


def configure():
    CONFIG["base_url"] = (tracker.cfg("BASE_URL") or tracker.cfg("DASHBOARD_URL") or "").strip()
    CONFIG["trusted_proxies"] = parse_proxies(tracker.cfg("TRUSTED_PROXIES", ""))
    if auth.admin_needs_setup():
        CONFIG["setup_code"] = "%s-%s" % (secrets.token_hex(3), secrets.token_hex(3))
        # Container log only: never the dashboard log, which other people can see.
        print("SETUP CODE (needed once, to set the admin password at %s/): %s"
              % (CONFIG["base_url"].rstrip("/") or "the dashboard", CONFIG["setup_code"]), flush=True)


def main():
    tracker.load_env(os.environ.get("ENV_FILE") or tracker.default_env_file())
    tracker.init_db()
    configure()
    port = int(os.environ.get("PORT", "8090"))
    host = os.environ.get("BIND", "0.0.0.0")
    threading.Thread(target=SCHED.loop, daemon=True).start()
    log("amznTracker %s on %s:%d, database %s" % (__version__, host, port, tracker.db_path()))
    Server((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()
