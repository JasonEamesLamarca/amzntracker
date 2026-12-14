"""Check wishlists, store prices in SQLite and email the changes.

CLI (also works outside Docker):
  python3 -m app.tracker              check all lists now, email any changes
  python3 -m app.tracker --dry-run    check and print the email instead of sending it
  python3 -m app.tracker --test-email send a test email
"""
import argparse
import contextlib
import html
import os
import random
import smtplib
import sqlite3
import ssl
import time
from datetime import datetime
from email.message import EmailMessage

from .wishlist import BlockedError, parse_list_ref, read_list

FAIL_ALERT_AFTER = 3  # failed checks in a row before an email about it
APP_NAME = "amznTracker"


def cfg(key, default=None):
    return os.environ.get(key, default)


def default_env_file():
    """~/.config/amzntracker/.env, or the pre-rename ~/.config/amazontracker/.env if only that exists."""
    new, old = "~/.config/amzntracker/.env", "~/.config/amazontracker/.env"
    if not os.path.exists(os.path.expanduser(new)) and os.path.exists(os.path.expanduser(old)):
        return old
    return new


def load_env(path):
    """Read KEY=VALUE lines into os.environ (variables already set win)."""
    path = os.path.expanduser(path)
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


# ---------- database ----------

SCHEMA = """
CREATE TABLE IF NOT EXISTS lists (
    list_id TEXT PRIMARY KEY, site TEXT, name TEXT, added_at TEXT,
    enabled INTEGER DEFAULT 1, fail_count INTEGER DEFAULT 0, last_ok TEXT, last_error TEXT);
CREATE TABLE IF NOT EXISTS items (
    list_id TEXT, asin TEXT, title TEXT, last_price REAL, available INTEGER,
    first_seen TEXT, last_seen TEXT, removed INTEGER DEFAULT 0, image TEXT,
    PRIMARY KEY (list_id, asin));
CREATE TABLE IF NOT EXISTS prices (asin TEXT, checked_at TEXT, price REAL, list_id TEXT);
CREATE TABLE IF NOT EXISTS runs (
    started_at TEXT, list_id TEXT, list_name TEXT, items INTEGER, status TEXT, changes INTEGER);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
"""


# Versioned migrations (PRAGMA user_version). Each runs once, in one transaction,
# after a copy of the database is saved next to it.
MIGRATIONS = {
    # 1: multi-user. Lists become shared and fetched once; people follow them through
    # subscriptions. Existing lists are given to the first (admin) user.
    1: """
CREATE TABLE users (
    id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE COLLATE NOCASE, display_name TEXT,
    password_hash TEXT, is_admin INTEGER NOT NULL DEFAULT 0, disabled INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL);
CREATE TABLE subscriptions (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    list_id TEXT NOT NULL REFERENCES lists(list_id) ON DELETE CASCADE,
    enabled INTEGER NOT NULL DEFAULT 1, added_at TEXT NOT NULL,
    PRIMARY KEY (user_id, list_id));
CREATE INDEX subscriptions_list ON subscriptions(list_id);
INSERT INTO users (email, display_name, is_admin, created_at) VALUES (:admin_email, 'admin', 1, :now);
INSERT INTO subscriptions (user_id, list_id, enabled, added_at)
    SELECT (SELECT id FROM users WHERE is_admin=1), list_id, enabled, COALESCE(added_at, :now) FROM lists;
UPDATE lists SET enabled=1;
""",
    # 2: sign-in. Only SHA-256 hashes of tokens are stored.
    2: """
CREATE TABLE sessions (
    token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    csrf_token TEXT NOT NULL, created_at TEXT NOT NULL, last_seen TEXT NOT NULL, expires_at TEXT NOT NULL);
CREATE INDEX sessions_user ON sessions(user_id);
CREATE TABLE invites (
    id INTEGER PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE,
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL, email TEXT COLLATE NOCASE,
    created_at TEXT NOT NULL, expires_at TEXT NOT NULL, used_at TEXT,
    used_by INTEGER REFERENCES users(id) ON DELETE SET NULL);
CREATE TABLE password_resets (
    token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL, expires_at TEXT NOT NULL, used_at TEXT);
CREATE TABLE attempts (kind TEXT NOT NULL, key TEXT NOT NULL, at TEXT NOT NULL);
ALTER TABLE users ADD COLUMN last_login TEXT;
CREATE INDEX attempts_lookup ON attempts(kind, key, at);
""",
}
SCHEMA_VERSION = max(MIGRATIONS)


def db_path():
    return os.path.expanduser(cfg("DB_PATH", "prices.db"))


@contextlib.contextmanager
def db():
    c = sqlite3.connect(db_path(), timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    try:
        yield c
        c.commit()
    finally:
        c.close()


def _add_column(c, table, column, decl):
    cols = [r[1] for r in c.execute("PRAGMA table_info(%s)" % table)]
    if column not in cols:
        c.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, column, decl))


def init_db():
    os.makedirs(os.path.dirname(os.path.abspath(db_path())), exist_ok=True)
    with db() as c:
        c.executescript(SCHEMA)
        # Databases from the first proof of concept lack these columns.
        _add_column(c, "prices", "list_id", "TEXT")
        _add_column(c, "runs", "changes", "INTEGER")
        _add_column(c, "items", "image", "TEXT")
        c.execute("UPDATE prices SET list_id=(SELECT list_id FROM items i WHERE i.asin=prices.asin)"
                  " WHERE list_id IS NULL")
        c.execute("CREATE INDEX IF NOT EXISTS prices_item ON prices(list_id, asin, checked_at)")
        now = _now()
        site = cfg("AMAZON_SITE", "amazon.es")
        # Lists from WISHLISTS in .env, plus any list already in the item table.
        refs = [x for x in cfg("WISHLISTS", "").split(",") if x.strip()]
        for ref in refs:
            lid, s = parse_list_ref(ref, site)
            c.execute("INSERT OR IGNORE INTO lists (list_id, site, added_at) VALUES (?,?,?)", (lid, s, now))
        c.execute("INSERT OR IGNORE INTO lists (list_id, site, added_at)"
                  " SELECT DISTINCT list_id, ?, ? FROM items", (site, now))
    migrate()
    # Lists from WISHLISTS in .env are followed by the admin (as before the migration).
    if refs:
        uid = default_user_id()
        with db() as c:
            for ref in refs:
                lid, _ = parse_list_ref(ref, site)
                c.execute("INSERT OR IGNORE INTO subscriptions (user_id, list_id, added_at) VALUES (?,?,?)",
                          (uid, lid, now))


def schema_version():
    with db() as c:
        return c.execute("PRAGMA user_version").fetchone()[0]


def backup_db(suffix):
    """Copy the database to <db>.<suffix> with SQLite's online backup; returns the path."""
    dest = "%s.%s" % (db_path(), suffix)
    src, dst = sqlite3.connect(db_path()), sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return dest


def migrate(log=None):
    """Bring the database to SCHEMA_VERSION. Safe to call on every start."""
    log = log or print
    current = schema_version()
    if current >= SCHEMA_VERSION:
        return
    with db() as c:
        has_data = c.execute("SELECT EXISTS(SELECT 1 FROM items) OR EXISTS(SELECT 1 FROM prices)").fetchone()[0]
    if has_data:
        log("Database copy saved before migration: %s" % backup_db(
            "pre-v%d-%s" % (SCHEMA_VERSION, datetime.now().strftime("%Y%m%d-%H%M%S"))))
    params = {"now": _now(), "admin_email": (cfg("ADMIN_EMAIL") or cfg("MAIL_TO") or "admin@localhost").strip()}
    c = sqlite3.connect(db_path(), timeout=30, isolation_level=None)  # explicit transactions
    c.execute("PRAGMA foreign_keys=ON")
    try:
        for version in range(current + 1, SCHEMA_VERSION + 1):
            c.execute("BEGIN IMMEDIATE")
            try:
                for stmt in _statements(MIGRATIONS[version]):
                    c.execute(stmt, {k: v for k, v in params.items() if ":" + k in stmt})
                c.execute("PRAGMA user_version=%d" % version)
                c.execute("COMMIT")
            except Exception:
                c.execute("ROLLBACK")
                raise
            log("Database migrated to version %d" % version)
    finally:
        c.close()


def _statements(script):
    out, buf = [], ""
    for line in script.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            out.append(buf.strip())
            buf = ""
    if buf.strip():
        raise ValueError("Incomplete SQL statement in migration")
    return out


def default_user_id():
    """The admin user: owner of everything until accounts and sign-in exist."""
    with db() as c:
        r = c.execute("SELECT id FROM users WHERE is_admin=1 ORDER BY id LIMIT 1").fetchone()
    if r is None:
        raise RuntimeError("No admin user in the database")
    return r[0]


def _now():
    return datetime.now().isoformat(timespec="seconds")


def get_setting(key, default):
    with db() as c:
        r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return r[0] if r else cfg(key.upper(), default)


def set_setting(key, value):
    with db() as c:
        c.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, str(value)))


def interval_minutes():
    return max(15, int(float(get_setting("check_interval_min", "60"))))


def min_change_pct():
    return max(0.0, float(get_setting("min_change_pct", "0")))


MAX_LISTS_PER_USER = 10   # lists one person can follow
MAX_LISTS_TOTAL = 50      # lists the service checks in total (keeps Amazon traffic low)


def add_list(user_id, ref):
    """Follow a list; it is fetched once however many people follow it."""
    lid, site = parse_list_ref(ref, cfg("AMAZON_SITE", "amazon.es"))
    now = _now()
    with db() as c:
        if c.execute("SELECT 1 FROM subscriptions WHERE user_id=? AND list_id=?", (user_id, lid)).fetchone():
            raise ValueError("You already follow that list")
        if c.execute("SELECT COUNT(*) FROM subscriptions WHERE user_id=?", (user_id,)).fetchone()[0] \
                >= MAX_LISTS_PER_USER:
            raise ValueError("You can follow at most %d lists" % MAX_LISTS_PER_USER)
        if not c.execute("SELECT 1 FROM lists WHERE list_id=?", (lid,)).fetchone() and \
                c.execute("SELECT COUNT(*) FROM lists").fetchone()[0] >= MAX_LISTS_TOTAL:
            raise ValueError("The tracker is full (%d lists). Ask the admin." % MAX_LISTS_TOTAL)
        c.execute("INSERT OR IGNORE INTO lists (list_id, site, added_at) VALUES (?,?,?)", (lid, site, now))
        c.execute("INSERT OR IGNORE INTO subscriptions (user_id, list_id, added_at) VALUES (?,?,?)",
                  (user_id, lid, now))
    return lid


def remove_list(user_id, list_id):
    """Stop following a list. When nobody follows it any more, drop it and its items."""
    with db() as c:
        if not c.execute("DELETE FROM subscriptions WHERE user_id=? AND list_id=?", (user_id, list_id)).rowcount:
            raise KeyError("You don't follow that list")
        if not c.execute("SELECT 1 FROM subscriptions WHERE list_id=?", (list_id,)).fetchone():
            c.execute("DELETE FROM lists WHERE list_id=?", (list_id,))
            c.execute("DELETE FROM items WHERE list_id=?", (list_id,))


def toggle_list(user_id, list_id):
    """Pause or resume one person's alerts for a list (the list is checked while anyone follows it)."""
    with db() as c:
        if not c.execute("UPDATE subscriptions SET enabled=1-enabled WHERE user_id=? AND list_id=?",
                         (user_id, list_id)).rowcount:
            raise KeyError("You don't follow that list")


def last_run_time():
    with db() as c:
        r = c.execute("SELECT MAX(started_at) FROM runs").fetchone()
    return datetime.fromisoformat(r[0]) if r and r[0] else None


# ---------- checking ----------

def update_list(c, data, now, min_pct):
    """Store one list's prices and return (first_check, changes since the last check)."""
    lid = data["list_id"]
    known = {r["asin"]: r for r in c.execute("SELECT * FROM items WHERE list_id=?", (lid,))}
    first_run = not known
    changes, seen = [], set()
    for it in data["items"]:
        asin, price, title = it["asin"], it["price"], it["title"] or it["asin"]
        if not asin or asin in seen:
            continue
        seen.add(asin)
        c.execute("INSERT INTO prices (asin, checked_at, price, list_id) VALUES (?,?,?,?)",
                  (asin, now, price, lid))
        old = known.get(asin)
        if old is None:
            c.execute("INSERT INTO items (list_id, asin, title, last_price, available, first_seen,"
                      " last_seen, removed, image) VALUES (?,?,?,?,?,?,?,0,?)",
                      (lid, asin, title, price, price is not None, now, now, it.get("image")))
            if not first_run:
                changes.append(("new", it, None))
            continue
        old_price = old["last_price"]
        if old["removed"]:
            changes.append(("new", it, None))
        elif price is None and old["available"]:
            changes.append(("unavailable", it, old_price))
        elif price is not None and not old["available"]:
            changes.append(("back", it, old_price))
        elif price is not None and old_price is not None and price != old_price:
            if abs(price - old_price) / old_price * 100 >= min_pct:
                changes.append(("down" if price < old_price else "up", it, old_price))
            else:
                price = old_price  # below the threshold: keep comparing with the old price
        c.execute("UPDATE items SET title=?, last_price=COALESCE(?, last_price), available=?,"
                  " last_seen=?, removed=0, image=COALESCE(?, image) WHERE list_id=? AND asin=?",
                  (title, price, it["price"] is not None, now, it.get("image"), lid, asin))
    for asin, row in known.items():
        if asin not in seen and not row["removed"]:
            c.execute("UPDATE items SET removed=1 WHERE list_id=? AND asin=?", (lid, asin))
            changes.append(("removed", {"asin": asin, "title": row["title"], "price": row["last_price"]}, None))
    return first_run, changes


def check_all(dry_run=False, log=print):
    """Check every enabled list once; email changes and problems. Returns a summary."""
    dry_run = dry_run or cfg("DRY_RUN") == "1"
    now = _now()
    min_pct = min_change_pct()
    with db() as c:
        lists = [dict(r) for r in c.execute(
            "SELECT * FROM lists l WHERE enabled=1 AND EXISTS (SELECT 1 FROM subscriptions s"
            " WHERE s.list_id=l.list_id AND s.enabled=1) ORDER BY added_at")]
    all_changes, problems, recovered = [], [], []
    summary = {"started_at": now, "lists": []}
    for n, l in enumerate(lists):
        if n:
            time.sleep(random.uniform(5, 15))
        lid, label = l["list_id"], l["name"] or l["list_id"]
        err = None
        try:
            data = read_list(lid, l["site"] or "amazon.es")
            with db() as c:
                had = c.execute("SELECT COUNT(*) FROM items WHERE list_id=? AND removed=0", (lid,)).fetchone()[0]
            if not data["items"] and had:
                # Guard against a page change wiping the list: don't mark everything removed.
                err = "No items found on the page (is the list still shared?)"
        except BlockedError:
            err = "Blocked by Amazon (CAPTCHA)"
        except Exception as e:  # network errors etc.
            err = "%s: %s" % (type(e).__name__, e)
        if err:
            with db() as c:
                c.execute("UPDATE lists SET fail_count=fail_count+1, last_error=? WHERE list_id=?", (err, lid))
                c.execute("INSERT INTO runs VALUES (?,?,?,?,?,?)", (now, lid, label, 0, "error: " + err, 0))
            if l["fail_count"] + 1 == FAIL_ALERT_AFTER:
                problems.append((label, err))
            log("%s: %s" % (label, err))
            summary["lists"].append({"list": label, "error": err})
            continue
        with db() as c:
            first_run, changes = update_list(c, data, now, min_pct)
            c.execute("UPDATE lists SET name=?, site=?, fail_count=0, last_ok=?, last_error=NULL"
                      " WHERE list_id=?", (data["name"], data["site"], now, lid))
            c.execute("INSERT INTO runs VALUES (?,?,?,?,?,?)",
                      (now, lid, data["name"], len(data["items"]), "ok", len(changes)))
        if l["fail_count"] >= FAIL_ALERT_AFTER:
            recovered.append(data["name"])
        log("%s: %d items, %s" % (data["name"], len(data["items"]),
            "first check (baseline saved)" if first_run else "%d change(s)" % len(changes)))
        summary["lists"].append({"list": data["name"], "items": len(data["items"]), "changes": len(changes)})
        if changes:
            all_changes.append((data["name"], data["site"], changes))

    if all_changes or problems or recovered:
        subject, text, body = build_email(all_changes, problems, recovered)
        if dry_run:
            log("--- email (not sent) ---\nSubject: %s\n\n%s" % (subject, text))
        else:
            try:
                send_email(subject, text, body)
                log("Email sent: " + subject)
            except Exception as e:
                log("Email failed: %s" % e)
                summary["email_error"] = str(e)
    return summary


# ---------- email ----------

LABELS = {"down": "Price drop", "up": "Price rise", "unavailable": "Now unavailable",
          "back": "Back in stock", "new": "Added to list", "removed": "Removed from list"}
COLORS = {"down": "#1a7f37", "up": "#cf222e", "unavailable": "#9a6700",
          "back": "#1a7f37", "new": "#0969da", "removed": "#6e7781"}


KEEPA_CODES = {"amazon.com": 1, "amazon.co.uk": 2, "amazon.de": 3, "amazon.fr": 4, "amazon.it": 8, "amazon.es": 9}


def keepa_url(site, asin):
    """Keepa price history page for a product (no account needed)."""
    return "https://keepa.com/#!product/%d-%s" % (KEEPA_CODES.get(site, 9), asin)


def eur(v):
    return "—" if v is None else "{:,.2f} €".format(v).replace(",", "X").replace(".", ",").replace("X", ".")


def build_email(all_changes, problems=(), recovered=()):
    flat = [c for _, _, ch in all_changes for c in ch]
    drops = [c for c in flat if c[0] == "down"]
    if len(flat) == 1:
        kind, it, _ = flat[0]
        subject = "%s: %s – %s" % (APP_NAME, LABELS[kind].lower(), (it["title"] or it["asin"])[:60])
    elif flat:
        subject = "%s: %d changes%s" % (APP_NAME, 
            len(flat), " (%d price drop%s)" % (len(drops), "" if len(drops) == 1 else "s") if drops else "")
    else:
        subject = APP_NAME + ": " + ("problem checking lists" if problems else "checks working again")

    text, rows = [], []
    for label, err in problems:
        text.append("PROBLEM: %s has failed %d checks in a row: %s" % (label, FAIL_ALERT_AFTER, err))
        rows.append('<tr><td colspan="4" style="padding:6px 0;color:#cf222e"><b>Problem:</b> %s has failed '
                    '%d checks in a row: %s</td></tr>' % (html.escape(label), FAIL_ALERT_AFTER, html.escape(err)))
    for label in recovered:
        text.append("OK again: %s" % label)
        rows.append('<tr><td colspan="4" style="padding:6px 0;color:#1a7f37"><b>Working again:</b> %s</td></tr>'
                    % html.escape(label))
    for list_name, site, changes in all_changes:
        text.append("== " + list_name)
        rows.append('<tr><td colspan="4" style="padding:14px 0 4px;font-weight:bold">%s</td></tr>'
                    % html.escape(list_name))
        for kind, it, old in changes:
            url = "https://www.%s/dp/%s" % (site, it["asin"])
            title = it["title"] or it["asin"]
            delta = ""
            if old is not None and it["price"] is not None and old != it["price"]:
                diff = it["price"] - old
                delta = "%s%s (%+.1f%%)" % ("+" if diff > 0 else "", eur(diff), diff / old * 100)
            old_txt = eur(old) if old is not None and kind in ("down", "up", "unavailable", "back") else ""
            kurl = keepa_url(site, it["asin"])
            text.append("%s: %s\n  %s -> %s %s\n  %s\n  History: %s" % (
                LABELS[kind], title, old_txt, eur(it["price"]), delta, url, kurl))
            rows.append(
                '<tr><td style="padding:4px 8px 4px 0;color:{c};font-weight:bold;white-space:nowrap">{l}</td>'
                '<td style="padding:4px 8px"><a href="{u}">{t}</a> '
                '<a href="{k}" style="color:#6e7781;font-size:12px">Keepa</a></td>'
                '<td style="padding:4px 8px;white-space:nowrap;color:#6e7781"><s>{o}</s></td>'
                '<td style="padding:4px 0 4px 8px;white-space:nowrap"><b>{p}</b> {d}</td></tr>'.format(
                    c=COLORS[kind], l=LABELS[kind], u=url, k=kurl, t=html.escape(title[:90]),
                    o=old_txt, p=eur(it["price"]), d=html.escape(delta)))
    dash = cfg("DASHBOARD_URL")
    footer = 'Checked %s%s' % (datetime.now().strftime("%Y-%m-%d %H:%M"),
                               ' · <a href="%s">Dashboard</a>' % html.escape(dash) if dash else "")
    body = ('<div style="font-family:sans-serif;font-size:14px"><table style="border-collapse:collapse">%s</table>'
            '<p style="color:#6e7781;font-size:12px">%s</p></div>') % ("".join(rows), footer)
    if dash:
        text.append("\nDashboard: " + dash)
    return subject, "\n".join(text), body


def send_email(subject, text, body_html=None, to=None):
    user, password = cfg("SMTP_USER"), cfg("SMTP_PASSWORD")
    if not user or not password:
        raise RuntimeError("SMTP_USER / SMTP_PASSWORD not set")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg("MAIL_FROM", user)
    msg["To"] = to or cfg("MAIL_TO", user)
    msg.set_content(text)
    if body_html:
        msg.add_alternative(body_html, subtype="html")
    with smtplib.SMTP_SSL(cfg("SMTP_HOST", "smtp.gmail.com"), int(cfg("SMTP_PORT", "465")),
                          context=ssl.create_default_context(), timeout=30) as s:
        s.login(user, password)
        s.send_message(msg)


def send_test_email():
    send_email(APP_NAME + ": test email", "If you can read this, email alerts work.")
    return cfg("MAIL_TO", cfg("SMTP_USER"))


# ---------- dashboard data ----------

def get_state(user_id):
    """Dashboard data for one person: only the lists they follow."""
    with db() as c:
        lists = [dict(r) for r in c.execute(
            "SELECT l.list_id, l.site, l.name, s.added_at, s.enabled, l.fail_count, l.last_ok, l.last_error,"
            " (SELECT COUNT(*) FROM items i WHERE i.list_id=l.list_id AND i.removed=0) AS item_count"
            " FROM lists l JOIN subscriptions s ON s.list_id=l.list_id AND s.user_id=?"
            " ORDER BY s.added_at", (user_id,))]
        items = []
        for r in c.execute("SELECT i.* FROM items i JOIN subscriptions s ON s.list_id=i.list_id AND s.user_id=?"
                           " WHERE i.removed=0 ORDER BY i.list_id, i.title", (user_id,)):
            pts = c.execute("SELECT checked_at, price FROM prices WHERE list_id=? AND asin=?"
                            " ORDER BY checked_at", (r["list_id"], r["asin"])).fetchall()
            hist = []  # keep only the points where the price changed, plus the latest one
            for t, p in pts:
                if not hist or hist[-1][1] != p:
                    hist.append([t, p])
            if pts and hist[-1][0] != pts[-1][0]:
                hist.append([pts[-1][0], pts[-1][1]])
            known = [p for _, p in pts if p is not None]
            prev = None
            for _, p in reversed(hist[:-1]):
                if p is not None and p != r["last_price"]:
                    prev = p
                    break
            item = dict(r)
            item.update(history=hist, low=min(known) if known else None,
                        high=max(known) if known else None, prev_price=prev, checks=len(pts))
            items.append(item)
        runs = [dict(r) for r in c.execute(
            "SELECT r.started_at, r.list_id, r.list_name, r.items, r.status, r.changes FROM runs r"
            " JOIN subscriptions s ON s.list_id=r.list_id AND s.user_id=?"
            " ORDER BY r.rowid DESC LIMIT 40", (user_id,))]
    return {
        "lists": lists, "items": items, "runs": runs,
        "settings": {
            "check_interval_min": interval_minutes(),
            "min_change_pct": min_change_pct(),
            "mail_to": cfg("MAIL_TO", cfg("SMTP_USER", "")),
            "mail_configured": bool(cfg("SMTP_USER") and cfg("SMTP_PASSWORD")),
            "site": cfg("AMAZON_SITE", "amazon.es"),
        },
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="print the email instead of sending it")
    ap.add_argument("--test-email", action="store_true", help="send a test email and exit")
    a = ap.parse_args()
    load_env(default_env_file())
    if a.test_email:
        print("Test email sent to", send_test_email())
        return
    init_db()
    check_all(dry_run=a.dry_run)


if __name__ == "__main__":
    main()
