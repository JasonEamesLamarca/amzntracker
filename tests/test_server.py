"""HTTP-level tests: a real server on a random local port, temporary database, mocked email/Amazon."""
import http.client
import json
import os
import re
import tempfile
import threading
import unittest
from unittest import mock

from app import auth, server, tracker

PW = "correct horse battery"


class Client:
    def __init__(self, port, ip_headers=None):
        self.port, self.cookie, self.csrf = port, None, ""
        self.extra = ip_headers or {}

    def req(self, method, path, body=None, headers=None, csrf=True, xrw=True):
        h = dict(self.extra)
        if method == "POST":
            h["Content-Type"] = "application/json"
            if xrw:
                h["X-Requested-With"] = "fetch"
            if csrf and self.csrf:
                h["X-CSRF-Token"] = self.csrf
        if self.cookie:
            h["Cookie"] = self.cookie
        h.update(headers or {})
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request(method, path, json.dumps(body or {}) if method == "POST" else None, h)
        r = c.getresponse()
        data = r.read()
        c.close()
        set_cookie = r.getheader("Set-Cookie")
        if set_cookie:
            pair = set_cookie.split(";")[0]
            self.cookie = None if "Max-Age=0" in set_cookie else pair
        try:
            j = json.loads(data)
        except ValueError:
            j = None
        if isinstance(j, dict) and j.get("csrf"):
            self.csrf = j["csrf"]
        r.json = j
        r.set_cookie = set_cookie
        return r

    def get(self, path, **kw):
        return self.req("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.req("POST", path, body, **kw)


class ServerTest(unittest.TestCase):
    base_url = ""
    proxies = ""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        env = {"DB_PATH": os.path.join(d.name, "t.db"), "WISHLISTS": "", "MAIL_TO": "owner@example.com",
               "ADMIN_EMAIL": "", "AMAZON_SITE": "amazon.es", "BASE_URL": self.base_url,
               "DASHBOARD_URL": "", "TRUSTED_PROXIES": self.proxies, "DRY_RUN": "1"}
        for p in (mock.patch.dict(os.environ, env), mock.patch("builtins.print"),
                  mock.patch.object(auth, "SCRYPT_N", 2 ** 10), mock.patch("app.tracker.time.sleep"),
                  mock.patch.object(server.SCHED, "wake"), mock.patch.object(server.SCHED, "running", False)):
            p.start()
            self.addCleanup(p.stop)
        self.sent = []
        p = mock.patch("app.tracker.send_email", side_effect=lambda *a, **kw: self.sent.append((a, kw)))
        p.start()
        self.addCleanup(p.stop)
        tracker.init_db()
        server.configure()
        self.code = server.CONFIG["setup_code"]
        self.srv = server.Server(("127.0.0.1", 0), server.Handler)
        self.port = self.srv.server_address[1]
        t = threading.Thread(target=self.srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def client(self, **kw):
        return Client(self.port, **kw)

    def admin(self):
        a = self.client()
        r = a.post("/api/setup", {"code": self.code, "password": PW})
        self.assertEqual(r.status, 200, r.json)
        return a

    def invite_user(self, admin, email="friend@example.com", password=PW):
        link = admin.post("/api/admin/invites", {"email": email}).json["link"]
        token = link.split("#invite=")[1]
        u = self.client()
        r = u.post("/api/invite/accept", {"token": token, "password": password, "display_name": "Friend"})
        self.assertEqual(r.status, 200, r.json)
        return u, token


class Setup(ServerTest):
    def test_first_start_needs_setup_code(self):
        c = self.client()
        r = c.get("/api/me")
        self.assertEqual((r.status, r.json["setup_needed"]), (401, True))
        self.assertEqual(c.post("/api/setup", {"code": "wrong", "password": PW}).status, 400)
        self.assertEqual(c.post("/api/setup", {"code": self.code, "password": "short"}).status, 400)
        r = c.post("/api/setup", {"code": self.code, "password": PW, "email": "me@example.com"})
        self.assertEqual(r.status, 200)
        self.assertEqual(r.json["user"]["email"], "me@example.com")
        self.assertTrue(c.get("/api/me").json["user"]["is_admin"])
        self.assertEqual(self.client().post("/api/setup", {"code": self.code, "password": PW}).status, 409)
        self.assertEqual(self.client().get("/api/me").json["setup_needed"], False)

    def test_setup_code_never_in_dashboard_log(self):
        self.assertTrue(self.code)
        self.assertFalse(any(self.code in line for line in server.LOG_LINES))

    def test_setup_code_attempts_limited(self):
        c = self.client()
        for _ in range(auth.LOGIN_MAX_PER_ACCOUNT):
            c.post("/api/setup", {"code": "nope", "password": PW})
        self.assertEqual(c.post("/api/setup", {"code": self.code, "password": PW}).status, 429)


class Requests(ServerTest):
    def test_signed_out_is_refused(self):
        c = self.client()
        self.assertEqual(c.get("/api/state").status, 401)
        self.assertEqual(c.post("/api/lists", {"url": "ABCDEFGH12"}).status, 401)
        self.assertEqual(c.get("/").status, 200)
        self.assertEqual(c.get("/healthz").status, 200)

    def test_csrf_and_origin(self):
        a = self.admin()
        self.assertEqual(a.post("/api/lists", {"url": "ABCDEFGH12"}, csrf=False).status, 403)
        self.assertEqual(a.post("/api/lists", {"url": "ABCDEFGH12"}, headers={"X-CSRF-Token": "x"}).status, 403)
        self.assertEqual(a.post("/api/lists", {"url": "ABCDEFGH12"}, xrw=False).status, 403)
        self.assertEqual(a.post("/api/lists", {"url": "ABCDEFGH12"},
                                headers={"Origin": "https://evil.example"}).status, 403)
        self.assertEqual(a.post("/api/lists", {"url": "ABCDEFGH12"},
                                headers={"Origin": "http://127.0.0.1:%d" % self.port}).status, 200)

    def test_cookie_flags_without_https(self):
        r = self.client().post("/api/setup", {"code": self.code, "password": PW})
        self.assertIn("HttpOnly", r.set_cookie)
        self.assertIn("SameSite=Lax", r.set_cookie)
        self.assertNotIn("Secure", r.set_cookie)
        self.assertTrue(r.set_cookie.startswith("amzntracker_session="))

    def test_security_headers(self):
        r = self.client().get("/")
        self.assertIn("script-src 'sha256-", r.getheader("Content-Security-Policy"))
        self.assertEqual(r.getheader("Referrer-Policy"), "no-referrer")
        self.assertIsNone(r.getheader("Strict-Transport-Security"))


class SpoofedForwardedFor(ServerTest):
    def test_forwarded_for_ignored_without_trusted_proxy(self):
        for n in range(auth.LOGIN_MAX_PER_IP):
            c = self.client(ip_headers={"X-Forwarded-For": "198.51.100.%d" % n})
            c.post("/api/login", {"email": "x%d@example.com" % n, "password": "nope"})
        c = self.client(ip_headers={"X-Forwarded-For": "198.51.100.200"})
        self.assertEqual(c.post("/api/login", {"email": "z@example.com", "password": "nope"}).status, 429)


class Login(ServerTest):
    def test_login_logout(self):
        self.admin()
        c = self.client()
        self.assertEqual(c.post("/api/login", {"email": "owner@example.com", "password": "wrong password"}).status, 400)
        self.assertEqual(c.post("/api/login", {"email": "OWNER@example.com", "password": PW}).status, 200)
        self.assertEqual(c.get("/api/state").status, 200)
        stolen = c.cookie
        r = c.post("/api/logout")
        self.assertIn("Max-Age=0", r.set_cookie)
        c.cookie = stolen  # the old token must be dead on the server, not just forgotten by the browser
        self.assertEqual(c.get("/api/state").status, 401)

    def test_unknown_email_same_answer(self):
        self.admin()
        r1 = self.client().post("/api/login", {"email": "nobody@example.com", "password": PW})
        r2 = self.client().post("/api/login", {"email": "owner@example.com", "password": "wrong password"})
        self.assertEqual((r1.status, r1.json), (r2.status, r2.json))

    def test_account_lockout(self):
        self.admin()
        c = self.client()
        for _ in range(auth.LOGIN_MAX_PER_ACCOUNT):
            self.assertEqual(c.post("/api/login", {"email": "owner@example.com", "password": "wrong!"}).status, 400)
        self.assertEqual(c.post("/api/login", {"email": "owner@example.com", "password": PW}).status, 429)

    def test_logout_everywhere(self):
        a = self.admin()
        b = self.client()
        b.post("/api/login", {"email": "owner@example.com", "password": PW})
        a.post("/api/logout", {"everywhere": True})
        self.assertEqual(b.get("/api/state").status, 401)

    def test_change_password(self):
        a = self.admin()
        other = self.client()
        other.post("/api/login", {"email": "owner@example.com", "password": PW})
        self.assertEqual(a.post("/api/password", {"current": "wrong", "new": "another long password"}).status, 400)
        r = a.post("/api/password", {"current": PW, "new": "another long password"})
        self.assertEqual(r.status, 200)
        self.assertEqual(a.get("/api/state").status, 200)        # this device keeps working
        self.assertEqual(other.get("/api/state").status, 401)    # other devices are signed out
        self.assertEqual(self.client().post("/api/login", {"email": "owner@example.com",
                                                           "password": "another long password"}).status, 200)

    def test_expired_session(self):
        a = self.admin()
        tracker_db = tracker.db
        with tracker_db() as c:
            c.execute("UPDATE sessions SET expires_at='2000-01-01T00:00:00'")
        self.assertEqual(a.get("/api/state").status, 401)


class Invites(ServerTest):
    def test_invite_flow(self):
        a = self.admin()
        u, token = self.invite_user(a)
        me = u.get("/api/me").json["user"]
        self.assertEqual((me["email"], me["display_name"], me["is_admin"]), ("friend@example.com", "Friend", 0))
        # single use
        r = self.client().post("/api/invite/accept", {"token": token, "email": "x@example.com", "password": PW})
        self.assertEqual(r.status, 400)
        self.assertEqual(self.client().post("/api/invite/info", {"token": token}).status, 400)
        invites = a.get("/api/admin").json["invites"]
        self.assertEqual((invites[0]["status"], invites[0]["used_by_email"]), ("used", "friend@example.com"))

    def test_open_invite_takes_email_and_rejects_taken_one(self):
        a = self.admin()
        token = a.post("/api/admin/invites", {}).json["link"].split("#invite=")[1]
        self.assertEqual(self.client().post("/api/invite/info", {"token": token}).json, {"email": None})
        r = self.client().post("/api/invite/accept", {"token": token, "email": "owner@example.com", "password": PW})
        self.assertEqual(r.status, 400)
        r = self.client().post("/api/invite/accept", {"token": token, "email": "new@example.com", "password": PW})
        self.assertEqual(r.status, 200)

    def test_revoked_and_expired_invites(self):
        a = self.admin()
        r = a.post("/api/admin/invites", {})
        token = r.json["link"].split("#invite=")[1]
        self.assertEqual(a.post("/api/admin/invites/%d/revoke" % r.json["id"]).status, 200)
        self.assertEqual(self.client().post("/api/invite/info", {"token": token}).status, 400)
        token = a.post("/api/admin/invites", {}).json["link"].split("#invite=")[1]
        with tracker.db() as c:
            c.execute("UPDATE invites SET expires_at='2000-01-01T00:00:00'")
        r = self.client().post("/api/invite/accept", {"token": token, "email": "n@example.com", "password": PW})
        self.assertEqual(r.status, 400)

    def test_only_hashes_stored(self):
        a = self.admin()
        token = a.post("/api/admin/invites", {}).json["link"].split("#invite=")[1]
        with tracker.db() as c:
            rows = c.execute("SELECT token_hash FROM invites UNION ALL SELECT token_hash FROM sessions").fetchall()
        self.assertTrue(rows)
        self.assertFalse(any(token in r[0] for r in rows))
        self.assertFalse(any(a.cookie.split("=", 1)[1] == r[0] for r in rows))


class Permissions(ServerTest):
    def test_non_admin_limits(self):
        a = self.admin()
        u, _ = self.invite_user(a)
        self.assertEqual(u.get("/api/admin").status, 403)
        for path, body in (("/api/settings", {"check_interval_min": 15}), ("/api/test-email", {}),
                           ("/api/admin/invites", {}), ("/api/admin/users/1/disable", {}),
                           ("/api/admin/users/1/delete", {})):
            self.assertEqual(u.post(path, body).status, 403, path)
        state = u.get("/api/state").json
        self.assertNotIn("log", state["status"])
        self.assertNotIn("mail_to", state["settings"])
        self.assertIn("log", a.get("/api/state").json["status"])

    def test_users_cannot_touch_each_others_lists(self):
        a = self.admin()
        u, _ = self.invite_user(a)
        self.assertEqual(a.post("/api/lists", {"url": "LISTAAAA01"}).status, 200)
        self.assertEqual(u.post("/api/lists", {"url": "LISTBBBB02"}).status, 200)
        self.assertEqual([l["list_id"] for l in u.get("/api/state").json["lists"]], ["LISTBBBB02"])
        self.assertEqual(u.post("/api/lists/LISTAAAA01/toggle").status, 400)
        self.assertEqual(u.post("/api/lists/LISTAAAA01/delete").status, 400)
        self.assertEqual(a.get("/api/state").json["lists"][0]["enabled"], 1)

    def test_list_caps(self):
        a = self.admin()
        with mock.patch.object(tracker, "MAX_LISTS_PER_USER", 2):
            a.post("/api/lists", {"url": "LISTAAAA01"})
            self.assertEqual(a.post("/api/lists", {"url": "LISTAAAA01"}).status, 400)  # already followed
            a.post("/api/lists", {"url": "LISTBBBB02"})
            r = a.post("/api/lists", {"url": "LISTCCCC03"})
            self.assertEqual((r.status, r.json["error"]), (400, "You can follow at most 2 lists"))

    def test_manual_check_cooldown_for_non_admins(self):
        a = self.admin()
        u, _ = self.invite_user(a)
        with mock.patch.object(server.SCHED, "last_manual", None):
            self.assertEqual(u.post("/api/check").status, 200)
            self.assertEqual(u.post("/api/check").status, 429)
            self.assertEqual(a.post("/api/check").status, 200)

    def test_disable_and_delete_user(self):
        a = self.admin()
        u, _ = self.invite_user(a)
        uid = u.get("/api/me").json["user"]["id"]
        u.post("/api/lists", {"url": "LISTBBBB02"})
        self.assertEqual(a.post("/api/admin/users/%d/disable" % uid).status, 200)
        self.assertEqual(u.get("/api/state").status, 401)
        r = self.client().post("/api/login", {"email": "friend@example.com", "password": PW})
        self.assertEqual(r.status, 400)
        self.assertEqual(a.post("/api/admin/users/%d/enable" % uid).status, 200)
        self.assertEqual(self.client().post("/api/login", {"email": "friend@example.com", "password": PW}).status, 200)
        self.assertEqual(a.post("/api/admin/users/%d/delete" % uid).status, 200)
        with tracker.db() as c:
            left = [c.execute("SELECT COUNT(*) FROM %s WHERE user_id=?" % t, (uid,)).fetchone()[0]
                    for t in ("sessions", "subscriptions")]
            lists = c.execute("SELECT COUNT(*) FROM lists WHERE list_id='LISTBBBB02'").fetchone()[0]
        self.assertEqual((left, lists), ([0, 0], 0))

    def test_last_seen_survives_sign_out(self):
        a = self.admin()
        u, _ = self.invite_user(a)
        u.post("/api/logout")
        users = {x["email"]: x for x in a.get("/api/admin").json["users"]}
        self.assertTrue(users["friend@example.com"]["last_seen"])

    def test_admin_cannot_lock_themselves_out(self):
        a = self.admin()
        self.assertEqual(a.post("/api/admin/users/1/disable").status, 400)
        self.assertEqual(a.post("/api/admin/users/1/delete").status, 400)


class AlertSettings(ServerTest):
    def seed_items(self):
        with tracker.db() as c:
            c.execute("INSERT INTO items (list_id, asin, title, last_price, available, first_seen, last_seen)"
                      " VALUES ('LISTAAAA01', 'B000000001', 'X', 1.0, 1, 'x', 'x')")

    def test_preferences_and_mute_over_http(self):
        a = self.admin()
        u, _ = self.invite_user(a)
        a.post("/api/lists", {"url": "LISTAAAA01"})
        self.seed_items()
        r = u.post("/api/account", {"min_change_pct": 3, "email_alerts": False, "display_name": "Fr"})
        self.assertEqual((r.status, r.json["user"]["min_change_pct"], r.json["user"]["email_alerts"]), (200, 3.0, 0))
        self.assertEqual(u.post("/api/account", {"min_change_pct": 500}).status, 400)
        self.assertEqual(u.post("/api/lists/LISTAAAA01/items/B000000001/mute").status, 400)  # not following
        r = a.post("/api/lists/LISTAAAA01/items/B000000001/mute")
        self.assertEqual((r.status, r.json["muted"]), (200, True))
        self.assertTrue(a.get("/api/state").json["items"][0]["muted"])

    def test_new_list_checked_alone_once(self):
        a = self.admin()
        u, _ = self.invite_user(a)
        with mock.patch.object(server.SCHED, "request") as req:
            a.post("/api/lists", {"url": "LISTAAAA01"})
            req.assert_called_once_with("LISTAAAA01")
            with tracker.db() as c:
                c.execute("UPDATE lists SET last_ok='2026-01-01T00:00:00'")
            u.post("/api/lists", {"url": "LISTAAAA01"})  # already checked for someone else
            req.assert_called_once()

    def test_settings_no_longer_take_a_global_threshold(self):
        a = self.admin()
        self.assertEqual(a.post("/api/settings", {"check_interval_min": 30, "min_change_pct": 50}).status, 200)
        self.assertEqual(tracker.get_setting("min_change_pct", "unset"), "unset")
        self.assertNotIn("min_change_pct", a.get("/api/state").json["settings"])

    def test_test_email_goes_to_the_admin(self):
        a = self.admin()
        r = a.post("/api/test-email")
        self.assertEqual((r.status, r.json["to"]), (200, "owner@example.com"))
        self.assertEqual(self.sent[-1][1]["to"], "owner@example.com")


class PasswordReset(ServerTest):
    base_url = "http://tracker.test"

    def reset_link(self):
        (subject, text), kw = self.sent[-1]
        self.assertEqual(kw["to"], "friend@example.com")
        return re.search(r"#reset=([A-Za-z0-9_-]+)", text).group(1)

    def test_reset_flow(self):
        a = self.admin()
        u, _ = self.invite_user(a)
        c = self.client()
        self.assertEqual(c.post("/api/password/forgot", {"email": "friend@example.com"},
                                headers={"Origin": "http://tracker.test"}).status, 200)
        token = self.reset_link()
        self.assertEqual(c.post("/api/password/reset", {"token": token, "password": "short"}).status, 400)
        r = c.post("/api/password/reset", {"token": token, "password": "a brand new password"})
        self.assertEqual(r.status, 200)
        self.assertEqual(u.get("/api/state").status, 401)  # old sessions ended
        self.assertEqual(self.client().post("/api/password/reset", {"token": token,
                                                                    "password": "yet another password"}).status, 400)

    def test_unknown_email_looks_the_same_and_sends_nothing(self):
        self.admin()
        r = self.client().post("/api/password/forgot", {"email": "nobody@example.com"})
        self.assertEqual((r.status, r.json), (200, {"ok": True}))
        self.assertEqual(self.sent, [])

    def test_reset_requests_limited(self):
        self.admin()
        c = self.client()
        for _ in range(auth.RESET_MAX_PER_ACCOUNT):
            c.post("/api/password/forgot", {"email": "owner@example.com"})
        self.assertEqual(c.post("/api/password/forgot", {"email": "owner@example.com"}).status, 429)


class BehindProxy(ServerTest):
    base_url = "https://tracker.test"
    proxies = "127.0.0.0/8"

    def test_https_redirect_hsts_and_secure_cookie(self):
        c = self.client(ip_headers={"X-Forwarded-Proto": "http", "X-Forwarded-For": "203.0.113.5"})
        r = c.get("/api/state")
        self.assertEqual((r.status, r.getheader("Location")), (308, "https://tracker.test/api/state"))
        s = self.client(ip_headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "203.0.113.5"})
        r = s.post("/api/setup", {"code": self.code, "password": PW}, headers={"Origin": "https://tracker.test"})
        self.assertEqual(r.status, 200)
        self.assertTrue(r.set_cookie.startswith("__Host-amzntracker="))
        self.assertIn("; Secure", r.set_cookie)
        self.assertEqual(r.getheader("Strict-Transport-Security"), "max-age=31536000")

    def test_rate_limit_uses_forwarded_client_ip(self):
        bad = self.client(ip_headers={"X-Forwarded-For": "1.1.1.1, 203.0.113.9"})
        for _ in range(auth.LOGIN_MAX_PER_IP):
            bad.post("/api/login", {"email": "x%d@example.com" % _, "password": "nope"})
        self.assertEqual(bad.post("/api/login", {"email": "y@example.com", "password": "nope"}).status, 429)
        other = self.client(ip_headers={"X-Forwarded-For": "203.0.113.10"})
        self.assertEqual(other.post("/api/login", {"email": "y@example.com", "password": "nope"}).status, 400)


class SchedulerLoop(unittest.TestCase):
    def test_new_list_alone_then_full_check(self):
        from datetime import datetime
        s = server.Scheduler()
        calls, done = [], threading.Event()

        def fake_run(only=None):
            calls.append(only)
            done.set()

        with mock.patch.object(tracker, "last_run_time", return_value=datetime.now()), \
             mock.patch.object(tracker, "interval_minutes", return_value=60), \
             mock.patch.object(s, "run_check", side_effect=fake_run), mock.patch("builtins.print"):
            threading.Thread(target=s.loop, daemon=True).start()
            s.request("LISTAAAA01")
            self.assertTrue(done.wait(5))
            next_run = s.next_run
            done.clear()
            s.request()
            self.assertTrue(done.wait(5))
        self.assertEqual(calls, [{"LISTAAAA01"}, None])
        self.assertNotEqual(s.next_run, next_run)  # a full check plans the next one; a new-list check doesn't


if __name__ == "__main__":
    unittest.main()
