"""Accounts: passwords, sessions, invites, password resets and login rate limits.

Standard library only. Tokens are random (secrets.token_urlsafe) and only their SHA-256
is stored, so a copy of the database can't be used to sign in or accept an invite.
"""
import base64
import hashlib
import hmac
import secrets
import threading
from datetime import datetime, timedelta

from . import tracker

# scrypt cost (OWASP minimum: N=2**17, r=8, p=1, about 128 MiB per hash). Tests lower SCRYPT_N.
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 17, 8, 1
PASSWORD_MIN, PASSWORD_MAX = 12, 256
# Each hash needs 128 MiB. Without a cap, 32 simultaneous sign-in requests (the connection
# limit) could take 4 GiB; with it, at most HASH_SLOTS run and the rest wait their turn.
HASH_SLOTS = 2
_hash_gate = threading.BoundedSemaphore(HASH_SLOTS)


def _scrypt(password, salt, n, r, p):
    with _hash_gate:
        return hashlib.scrypt(password, salt=salt, n=n, r=r, p=p, maxmem=256 * 1024 * 1024, dklen=32)

SESSION_DAYS = 30
SESSION_TOUCH = timedelta(hours=1)  # how often last_seen/expiry are refreshed
INVITE_DAYS = 7
RESET_HOURS = 1

# Failed sign-ins allowed per window before answering 429.
LOGIN_WINDOW = timedelta(minutes=15)
LOGIN_MAX_PER_IP = 20
LOGIN_MAX_PER_ACCOUNT = 5
# Password-reset requests per window.
RESET_WINDOW = timedelta(hours=1)
RESET_MAX_PER_IP = 5
RESET_MAX_PER_ACCOUNT = 3


class AuthError(Exception):
    """A refusal to show to the user (bad password, expired link...)."""


class RateLimited(Exception):
    """Too many attempts; try again later."""


def _now():
    return datetime.now()


def _iso(dt):
    return dt.isoformat(timespec="seconds")


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def new_token():
    return secrets.token_urlsafe(32)


# ---------- passwords ----------

def check_password_rules(password, email=""):
    if not isinstance(password, str) or len(password) < PASSWORD_MIN:
        raise AuthError("Use at least %d characters for the password" % PASSWORD_MIN)
    if len(password) > PASSWORD_MAX:
        raise AuthError("The password is too long (at most %d characters)" % PASSWORD_MAX)
    if email and password.strip().lower() == email.strip().lower():
        raise AuthError("The password can't be your email address")


def hash_password(password):
    salt = secrets.token_bytes(16)
    n, r, p = SCRYPT_N, SCRYPT_R, SCRYPT_P
    h = _scrypt(password.encode(), salt, n, r, p)
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    return "scrypt$%d$%d$%d$%s$%s" % (n, r, p, b64(salt), b64(h))


def verify_password(password, stored):
    try:
        alg, n, r, p, salt, want = stored.split("$")
        if alg != "scrypt":
            return False
        got = _scrypt(password.encode(), base64.b64decode(salt), int(n), int(r), int(p))
    except (AttributeError, ValueError):
        return False
    return hmac.compare_digest(got, base64.b64decode(want))


# A hash to compare against when the account doesn't exist, so timing doesn't reveal it.
_DUMMY_HASH = None


def _dummy_verify(password):
    global _DUMMY_HASH
    if _DUMMY_HASH is None or "$%d$" % SCRYPT_N not in _DUMMY_HASH:
        _DUMMY_HASH = hash_password(secrets.token_urlsafe(16))
    verify_password(password, _DUMMY_HASH)


def set_password(user_id, password):
    """Set a new password and end every session of that user."""
    with tracker.db() as c:
        email = c.execute("SELECT email FROM users WHERE id=?", (user_id,)).fetchone()[0]
    check_password_rules(password, email)
    h = hash_password(password)
    with tracker.db() as c:
        c.execute("UPDATE users SET password_hash=? WHERE id=?", (h, user_id))
        c.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))


# ---------- users ----------

def normalize_email(email):
    email = (email or "").strip()
    if len(email) > 254 or email.count("@") != 1 or any(ch.isspace() for ch in email):
        raise AuthError("Enter a valid email address")
    local, domain = email.split("@")
    if not local or "." not in domain or domain.startswith(".") or domain.endswith("."):
        raise AuthError("Enter a valid email address")
    return email


def get_user(user_id):
    with tracker.db() as c:
        r = c.execute("SELECT id, email, display_name, is_admin, disabled, created_at, min_change_pct,"
                      " email_alerts, password_hash IS NOT NULL AS has_password FROM users WHERE id=?",
                      (user_id,)).fetchone()
    return dict(r) if r else None


def admin_needs_setup():
    """True while the admin account has no password yet (first start after install/migration)."""
    with tracker.db() as c:
        r = c.execute("SELECT password_hash FROM users WHERE is_admin=1 ORDER BY id LIMIT 1").fetchone()
    return r is not None and r[0] is None


def complete_setup(password, email=None):
    """Give the admin its first password (and optionally a new email). Returns the admin's user id."""
    if not admin_needs_setup():
        raise AuthError("Setup is already complete")
    uid = tracker.default_user_id()
    if email:
        email = normalize_email(email)
        with tracker.db() as c:
            if c.execute("SELECT 1 FROM users WHERE email=? AND id<>?", (email, uid)).fetchone():
                raise AuthError("There is already an account with that email")
            c.execute("UPDATE users SET email=? WHERE id=?", (email, uid))
    set_password(uid, password)
    return uid


def check_setup_code(code, expected, ip):
    """Compare the one-time setup code (printed in the container log), with the login rate limit."""
    since = _now() - LOGIN_WINDOW
    with tracker.db() as c:
        if _attempts(c, "setup-ip", ip, since) >= LOGIN_MAX_PER_ACCOUNT:
            raise RateLimited("Too many wrong setup codes. Try again in 15 minutes.")
    if not expected:
        raise AuthError("No setup code is active; restart the service to get one")
    if not hmac.compare_digest((code or "").strip().lower().encode(), expected.lower().encode()):
        with tracker.db() as c:
            _record(c, "setup-ip", ip)
        raise AuthError("The setup code is not correct")


def list_users():
    with tracker.db() as c:
        rows = c.execute(
            "SELECT u.id, u.email, u.display_name, u.is_admin, u.disabled, u.created_at,"
            " (SELECT COUNT(*) FROM subscriptions s WHERE s.user_id=u.id) AS lists,"
            " MAX(COALESCE((SELECT MAX(last_seen) FROM sessions x WHERE x.user_id=u.id), ''),"
            "     COALESCE(u.last_login, '')) AS last_seen"
            " FROM users u ORDER BY u.id").fetchall()
    return [dict(r) for r in rows]


def set_disabled(admin_id, user_id, disabled):
    if admin_id == user_id:
        raise AuthError("You can't disable your own account")
    with tracker.db() as c:
        if not c.execute("UPDATE users SET disabled=? WHERE id=?", (1 if disabled else 0, user_id)).rowcount:
            raise KeyError("No such user")
        if disabled:
            c.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))


def delete_user(admin_id, user_id):
    """Delete an account, its sessions and subscriptions; drop lists nobody follows any more."""
    if admin_id == user_id:
        raise AuthError("You can't delete your own account")
    with tracker.db() as c:
        lists = [r[0] for r in c.execute("SELECT list_id FROM subscriptions WHERE user_id=?", (user_id,))]
        if not c.execute("DELETE FROM users WHERE id=?", (user_id,)).rowcount:
            raise KeyError("No such user")
        for lid in lists:
            if not c.execute("SELECT 1 FROM subscriptions WHERE list_id=?", (lid,)).fetchone():
                c.execute("DELETE FROM lists WHERE list_id=?", (lid,))
                c.execute("DELETE FROM items WHERE list_id=?", (lid,))


# ---------- rate limiting ----------

def _attempts(c, kind, key, since):
    return c.execute("SELECT COUNT(*) FROM attempts WHERE kind=? AND key=? AND at>=?",
                     (kind, key, _iso(since))).fetchone()[0]


def _record(c, kind, key):
    c.execute("INSERT INTO attempts (kind, key, at) VALUES (?,?,?)", (kind, key, _iso(_now())))


def prune():
    """Delete expired sessions, invites, reset links and old attempt records."""
    now = _iso(_now())
    old = _iso(_now() - max(LOGIN_WINDOW, RESET_WINDOW) - timedelta(hours=1))
    with tracker.db() as c:
        c.execute("DELETE FROM sessions WHERE expires_at<?", (now,))
        c.execute("DELETE FROM password_resets WHERE expires_at<? OR used_at IS NOT NULL", (now,))
        c.execute("DELETE FROM attempts WHERE at<?", (old,))


# ---------- sign in / sessions ----------

def login(email, password, ip):
    """Check credentials. Returns (session token, csrf token, user). Raises AuthError or RateLimited."""
    key = (email or "").strip().lower()[:254]
    since = _now() - LOGIN_WINDOW
    with tracker.db() as c:
        if (_attempts(c, "login-ip", ip, since) >= LOGIN_MAX_PER_IP
                or _attempts(c, "login-user", key, since) >= LOGIN_MAX_PER_ACCOUNT):
            raise RateLimited("Too many failed sign-ins. Try again in 15 minutes.")
        u = c.execute("SELECT id, password_hash, disabled FROM users WHERE email=?", (key,)).fetchone()
    ok = False
    if u is None or u["password_hash"] is None:
        _dummy_verify(password or "")
    else:
        ok = verify_password(password or "", u["password_hash"])
    if not ok or u["disabled"]:
        with tracker.db() as c:
            _record(c, "login-ip", ip)
            _record(c, "login-user", key)
        raise AuthError("Wrong email or password" if not ok else "This account is disabled")
    with tracker.db() as c:
        c.execute("DELETE FROM attempts WHERE kind='login-user' AND key=?", (key,))
    token, csrf = create_session(u["id"])
    return token, csrf, get_user(u["id"])


def create_session(user_id):
    token, csrf = new_token(), new_token()
    now = _now()
    with tracker.db() as c:
        c.execute("UPDATE users SET last_login=? WHERE id=?", (_iso(now), user_id))
        c.execute("INSERT INTO sessions (token_hash, user_id, csrf_token, created_at, last_seen, expires_at)"
                  " VALUES (?,?,?,?,?,?)", (token_hash(token), user_id, csrf, _iso(now), _iso(now),
                                            _iso(now + timedelta(days=SESSION_DAYS))))
    return token, csrf


def session_user(token):
    """Return (user dict, csrf token) for a valid session token, or (None, None)."""
    if not token or len(token) > 100:
        return None, None
    th = token_hash(token)
    now = _now()
    with tracker.db() as c:
        r = c.execute("SELECT s.user_id, s.csrf_token, s.last_seen, s.expires_at, u.disabled FROM sessions s"
                      " JOIN users u ON u.id=s.user_id WHERE s.token_hash=?", (th,)).fetchone()
        if r is None:
            return None, None
        if r["disabled"] or r["expires_at"] < _iso(now):
            c.execute("DELETE FROM sessions WHERE token_hash=?", (th,))
            return None, None
        if datetime.fromisoformat(r["last_seen"]) + SESSION_TOUCH < now:
            c.execute("UPDATE sessions SET last_seen=?, expires_at=? WHERE token_hash=?",
                      (_iso(now), _iso(now + timedelta(days=SESSION_DAYS)), th))
    return get_user(r["user_id"]), r["csrf_token"]


def logout(token, everywhere=False):
    with tracker.db() as c:
        if everywhere:
            r = c.execute("SELECT user_id FROM sessions WHERE token_hash=?", (token_hash(token),)).fetchone()
            if r:
                c.execute("DELETE FROM sessions WHERE user_id=?", (r[0],))
        else:
            c.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash(token),))


def change_password(user_id, current, new, keep_token=None):
    """Change a password after checking the current one; other sessions are signed out."""
    with tracker.db() as c:
        stored = c.execute("SELECT password_hash FROM users WHERE id=?", (user_id,)).fetchone()[0]
    if not stored or not verify_password(current or "", stored):
        raise AuthError("The current password is not correct")
    set_password(user_id, new)
    if keep_token:  # set_password ended all sessions; give the caller a fresh one
        return create_session(user_id)
    return None


# ---------- invites ----------

def create_invite(admin_id, email=None):
    """Return (invite id, token). The token is shown once; only its hash is stored."""
    email = normalize_email(email) if email else None
    with tracker.db() as c:
        if email and c.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
            raise AuthError("There is already an account with that email")
    token, now = new_token(), _now()
    with tracker.db() as c:
        cur = c.execute("INSERT INTO invites (token_hash, created_by, email, created_at, expires_at)"
                        " VALUES (?,?,?,?,?)", (token_hash(token), admin_id, email, _iso(now),
                                                _iso(now + timedelta(days=INVITE_DAYS))))
        return cur.lastrowid, token


def list_invites():
    with tracker.db() as c:
        rows = c.execute(
            "SELECT i.id, i.email, i.created_at, i.expires_at, i.used_at, u.email AS used_by_email"
            " FROM invites i LEFT JOIN users u ON u.id=i.used_by ORDER BY i.id DESC LIMIT 50").fetchall()
    now = _iso(_now())
    out = []
    for r in rows:
        d = dict(r)
        d["status"] = "used" if d["used_at"] else "expired" if d["expires_at"] < now else "open"
        out.append(d)
    return out


def revoke_invite(invite_id):
    with tracker.db() as c:
        if not c.execute("DELETE FROM invites WHERE id=? AND used_at IS NULL", (invite_id,)).rowcount:
            raise KeyError("No open invite with that id")


def invite_info(token):
    """What the invite page needs to know (the fixed email, if any). Raises AuthError if unusable."""
    with tracker.db() as c:
        r = c.execute("SELECT email, expires_at, used_at FROM invites WHERE token_hash=?",
                      (token_hash(token or ""),)).fetchone()
    if r is None or r["used_at"] or r["expires_at"] < _iso(_now()):
        raise AuthError("This invite link is not valid any more. Ask for a new one.")
    return {"email": r["email"]}


def accept_invite(token, email, display_name, password):
    """Create the account and sign it in. Returns (session token, csrf, user)."""
    info = invite_info(token)
    email = normalize_email(info["email"] or email)
    display_name = (display_name or "").strip()[:60] or email.split("@")[0]
    check_password_rules(password, email)
    h = hash_password(password)
    th, now = token_hash(token), _iso(_now())
    with tracker.db() as c:
        if c.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
            raise AuthError("There is already an account with that email. Sign in instead.")
        # Claim the invite first, so two simultaneous requests can't both use it.
        if not c.execute("UPDATE invites SET used_at=? WHERE token_hash=? AND used_at IS NULL AND expires_at>=?",
                         (now, th, now)).rowcount:
            raise AuthError("This invite link is not valid any more. Ask for a new one.")
        uid = c.execute("INSERT INTO users (email, display_name, password_hash, created_at) VALUES (?,?,?,?)",
                        (email, display_name, h, now)).lastrowid
        c.execute("UPDATE invites SET used_by=? WHERE token_hash=?", (uid, th))
    token_s, csrf = create_session(uid)
    return token_s, csrf, get_user(uid)


# ---------- password reset ----------

def request_reset(email, ip):
    """Return (user, token) to email, or None if there is no such active account.

    The caller answers the same way in both cases, so this can't be used to find accounts.
    """
    key = (email or "").strip().lower()[:254]
    since = _now() - RESET_WINDOW
    with tracker.db() as c:
        if (_attempts(c, "reset-ip", ip, since) >= RESET_MAX_PER_IP
                or _attempts(c, "reset-user", key, since) >= RESET_MAX_PER_ACCOUNT):
            raise RateLimited("Too many reset requests. Try again later.")
        _record(c, "reset-ip", ip)
        _record(c, "reset-user", key)
        u = c.execute("SELECT id, email, display_name FROM users WHERE email=? AND disabled=0",
                      (key,)).fetchone()
    if u is None:
        return None
    token, now = new_token(), _now()
    with tracker.db() as c:
        c.execute("DELETE FROM password_resets WHERE user_id=?", (u["id"],))  # only the newest link works
        c.execute("INSERT INTO password_resets (token_hash, user_id, created_at, expires_at) VALUES (?,?,?,?)",
                  (token_hash(token), u["id"], _iso(now), _iso(now + timedelta(hours=RESET_HOURS))))
    return dict(u), token


def reset_password(token, password):
    """Set a new password from a reset link and sign in. Returns (session token, csrf, user)."""
    th, now = token_hash(token or ""), _iso(_now())
    with tracker.db() as c:
        r = c.execute("SELECT r.user_id FROM password_resets r JOIN users u ON u.id=r.user_id"
                      " WHERE r.token_hash=? AND r.used_at IS NULL AND r.expires_at>=? AND u.disabled=0",
                      (th, now)).fetchone()
    if r is None:
        raise AuthError("This reset link is not valid any more. Ask for a new one.")
    set_password(r[0], password)  # checks the rules first; raises before the link is used up
    with tracker.db() as c:
        c.execute("UPDATE password_resets SET used_at=? WHERE token_hash=?", (now, th))
    token_s, csrf = create_session(r[0])
    return token_s, csrf, get_user(r[0])
