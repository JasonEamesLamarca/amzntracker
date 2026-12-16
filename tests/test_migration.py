"""Schema migration to multi-user (v1) and per-user list access."""
import glob
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from app import tracker

# The proof-of-concept schema: no prices.list_id, runs.changes or items.image columns.
LEGACY_SCHEMA = """
CREATE TABLE lists (list_id TEXT PRIMARY KEY, site TEXT, name TEXT, added_at TEXT,
    enabled INTEGER DEFAULT 1, fail_count INTEGER DEFAULT 0, last_ok TEXT, last_error TEXT);
CREATE TABLE items (list_id TEXT, asin TEXT, title TEXT, last_price REAL, available INTEGER,
    first_seen TEXT, last_seen TEXT, removed INTEGER DEFAULT 0, PRIMARY KEY (list_id, asin));
CREATE TABLE prices (asin TEXT, checked_at TEXT, price REAL);
CREATE TABLE runs (started_at TEXT, list_id TEXT, list_name TEXT, items INTEGER, status TEXT);
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT);
INSERT INTO lists (list_id, site, name, added_at, enabled) VALUES
    ('LISTAAAA01', 'amazon.es', 'Gifts', '2026-01-01T00:00:00', 1),
    ('LISTBBBB02', 'amazon.de', 'Paused', '2026-01-02T00:00:00', 0);
INSERT INTO items VALUES
    ('LISTAAAA01', 'B000000001', 'One', 10.0, 1, '2026-01-01', '2026-01-03', 0),
    ('LISTBBBB02', 'B000000002', 'Two', 20.0, 1, '2026-01-02', '2026-01-03', 0);
INSERT INTO prices VALUES ('B000000001', '2026-01-01T00:00:00', 12.0), ('B000000001', '2026-01-02T00:00:00', 10.0),
    ('B000000002', '2026-01-02T00:00:00', 20.0);
INSERT INTO runs VALUES ('2026-01-02T00:00:00', 'LISTAAAA01', 'Gifts', 1, 'ok');
INSERT INTO settings VALUES ('min_change_pct', '2');
"""


def counts(path):
    c = sqlite3.connect(path)
    try:
        return {t: c.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0]
                for t in ("lists", "items", "prices", "runs", "settings")}
    finally:
        c.close()


class Base(unittest.TestCase):
    env = {}

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = d.name
        self.path = os.path.join(d.name, "prices.db")
        env = {"DB_PATH": self.path, "WISHLISTS": "", "AMAZON_SITE": "amazon.es", "DRY_RUN": "",
               "ADMIN_EMAIL": "", "MAIL_TO": "owner@example.com"}
        env.update(self.env)
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        for target in ("builtins.print", "app.tracker.time.sleep"):
            patcher = mock.patch(target)
            patcher.start()
            self.addCleanup(patcher.stop)

    def q(self, sql, *args):
        c = sqlite3.connect(self.path)
        try:
            return c.execute(sql, args).fetchall()
        finally:
            c.close()


class MigrateLegacy(Base):
    def setUp(self):
        super().setUp()
        c = sqlite3.connect(self.path)
        c.executescript(LEGACY_SCHEMA)
        c.close()
        self.before = counts(self.path)

    def test_keeps_all_data_and_gives_lists_to_admin(self):
        tracker.init_db()
        self.assertEqual(self.q("PRAGMA user_version"), [(tracker.SCHEMA_VERSION,)])
        self.assertEqual(counts(self.path), self.before)
        self.assertEqual(self.q("SELECT id, email, is_admin, password_hash FROM users"),
                         [(1, "owner@example.com", 1, None)])
        self.assertEqual(self.q("SELECT user_id, list_id, enabled FROM subscriptions ORDER BY list_id"),
                         [(1, "LISTAAAA01", 1), (1, "LISTBBBB02", 0)])
        self.assertEqual(self.q("SELECT DISTINCT enabled FROM lists"), [(1,)])
        self.assertEqual(self.q("SELECT value FROM settings WHERE key='min_change_pct'"), [("2",)])
        # old prices got their list_id filled in
        self.assertEqual(self.q("SELECT COUNT(*) FROM prices WHERE list_id IS NULL"), [(0,)])

    def test_saves_a_copy_first(self):
        tracker.init_db()
        copies = glob.glob(self.path + ".pre-v*")
        self.assertEqual(len(copies), 1)
        self.assertEqual(counts(copies[0]), self.before)
        c = sqlite3.connect(copies[0])
        self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 0)
        c.close()

    def test_idempotent(self):
        tracker.init_db()
        tracker.init_db()
        self.assertEqual(len(glob.glob(self.path + ".pre-v*")), 1)
        self.assertEqual(self.q("SELECT COUNT(*) FROM users"), [(1,)])
        self.assertEqual(self.q("SELECT COUNT(*) FROM subscriptions"), [(2,)])

    def test_dashboard_unchanged_for_admin(self):
        tracker.init_db()
        state = tracker.get_state(tracker.default_user_id())
        self.assertEqual([(l["list_id"], l["enabled"], l["item_count"]) for l in state["lists"]],
                         [("LISTAAAA01", 1, 1), ("LISTBBBB02", 0, 1)])
        self.assertEqual(sorted(i["asin"] for i in state["items"]), ["B000000001", "B000000002"])
        self.assertEqual(len(state["runs"]), 1)

    def test_paused_list_is_not_checked(self):
        tracker.init_db()
        data = {"site": "amazon.es", "list_id": "LISTAAAA01", "name": "Gifts", "pages": 1,
                "items": [{"asin": "B000000001", "price": 10.0, "title": "One"}]}
        with mock.patch("app.tracker.read_list", return_value=data) as read, \
             mock.patch("app.tracker.send_email"):
            tracker.check_all(log=lambda *a: None)
        self.assertEqual([c.args[0] for c in read.call_args_list], ["LISTAAAA01"])

    def test_prices_get_site(self):
        tracker.init_db()
        self.assertEqual(self.q("SELECT DISTINCT asin, site FROM prices ORDER BY asin"),
                         [("B000000001", "amazon.es"), ("B000000002", "amazon.de")])

    def test_orphan_readings_get_default_site(self):
        c = sqlite3.connect(self.path)
        c.execute("INSERT INTO prices VALUES ('B000000009', '2026-01-01T00:00:00', 5.0)")
        c.commit()
        c.close()
        with mock.patch.dict(os.environ, {"AMAZON_SITE": "amazon.fr"}):
            tracker.init_db()
        self.assertEqual(self.q("SELECT site FROM prices WHERE asin='B000000009'"), [("amazon.fr",)])
        self.assertEqual(self.q("SELECT COUNT(*) FROM prices WHERE site IS NULL"), [(0,)])

    def test_list_without_site_gets_amazon_es(self):
        c = sqlite3.connect(self.path)
        c.execute("UPDATE lists SET site=NULL WHERE list_id='LISTBBBB02'")
        c.commit()
        c.close()
        with mock.patch.dict(os.environ, {"AMAZON_SITE": "amazon.fr"}):
            tracker.init_db()
        self.assertEqual(self.q("SELECT DISTINCT site FROM prices WHERE asin='B000000002'"), [("amazon.es",)])

    def test_duplicate_readings_dropped(self):
        c = sqlite3.connect(self.path)
        c.execute("INSERT INTO prices VALUES ('B000000001', '2026-01-01T00:00:00', 12.0)")
        c.commit()
        c.close()
        tracker.init_db()
        self.assertEqual(self.q("SELECT COUNT(*) FROM prices WHERE asin='B000000001'"), [(2,)])

    def test_failed_migration_rolls_back(self):
        bad = dict(tracker.MIGRATIONS)
        bad[1] = tracker.MIGRATIONS[1] + "\nINSERT INTO no_such_table VALUES (1);\n"
        with mock.patch.object(tracker, "MIGRATIONS", bad):
            with self.assertRaises(sqlite3.OperationalError):
                tracker.init_db()
        self.assertEqual(self.q("PRAGMA user_version"), [(0,)])
        self.assertEqual(self.q("SELECT name FROM sqlite_master WHERE name IN ('users', 'subscriptions')"), [])


class FreshInstall(Base):
    env = {"MAIL_TO": "", "WISHLISTS": "https://www.amazon.es/hz/wishlist/ls/LISTAAAA01"}

    def test_admin_and_env_lists(self):
        tracker.init_db()
        self.assertEqual(glob.glob(self.path + ".pre-*"), [])  # nothing worth copying
        self.assertEqual(self.q("SELECT email, is_admin FROM users"), [("admin@localhost", 1)])
        self.assertEqual(self.q("SELECT user_id, list_id, enabled FROM subscriptions"), [(1, "LISTAAAA01", 1)])


class MultiUser(Base):
    def setUp(self):
        super().setUp()
        tracker.init_db()
        self.a = tracker.default_user_id()
        c = sqlite3.connect(self.path)
        c.execute("INSERT INTO users (email, created_at) VALUES ('b@example.com', '2026-01-01')")
        c.commit()
        c.close()
        self.b = self.q("SELECT id FROM users WHERE email='b@example.com'")[0][0]

    def data(self, lid):
        return {"site": "amazon.es", "list_id": lid, "name": lid, "pages": 1,
                "items": [{"asin": "B00000000" + lid[-1], "price": 1.0, "title": "x"}]}

    def test_shared_list_fetched_once(self):
        tracker.add_list(self.a, "LISTAAAA01")
        tracker.add_list(self.b, "https://www.amazon.es/hz/wishlist/ls/LISTAAAA01")
        tracker.add_list(self.b, "LISTBBBB02")
        with mock.patch("app.tracker.read_list", side_effect=lambda lid, site: self.data(lid)) as read, \
             mock.patch("app.tracker.send_email"):
            tracker.check_all(log=lambda *a: None)
        self.assertEqual(sorted(c.args[0] for c in read.call_args_list), ["LISTAAAA01", "LISTBBBB02"])

    def test_people_see_only_their_lists(self):
        tracker.add_list(self.a, "LISTAAAA01")
        tracker.add_list(self.b, "LISTBBBB02")
        with mock.patch("app.tracker.read_list", side_effect=lambda lid, site: self.data(lid)), \
             mock.patch("app.tracker.send_email"):
            tracker.check_all(log=lambda *a: None)
        a, b = tracker.get_state(self.a), tracker.get_state(self.b)
        self.assertEqual([l["list_id"] for l in a["lists"]], ["LISTAAAA01"])
        self.assertEqual({i["list_id"] for i in a["items"]}, {"LISTAAAA01"})
        self.assertEqual({r["list_id"] for r in a["runs"]}, {"LISTAAAA01"})
        self.assertEqual([l["list_id"] for l in b["lists"]], ["LISTBBBB02"])
        self.assertEqual({i["list_id"] for i in b["items"]}, {"LISTBBBB02"})

    def test_cannot_change_someone_elses_list(self):
        tracker.add_list(self.a, "LISTAAAA01")
        with self.assertRaises(KeyError):
            tracker.toggle_list(self.b, "LISTAAAA01")
        with self.assertRaises(KeyError):
            tracker.remove_list(self.b, "LISTAAAA01")
        self.assertEqual(self.q("SELECT enabled FROM subscriptions WHERE list_id='LISTAAAA01'"), [(1,)])

    def test_pause_is_per_person(self):
        tracker.add_list(self.a, "LISTAAAA01")
        tracker.add_list(self.b, "LISTAAAA01")
        tracker.toggle_list(self.a, "LISTAAAA01")
        self.assertEqual(tracker.get_state(self.a)["lists"][0]["enabled"], 0)
        self.assertEqual(tracker.get_state(self.b)["lists"][0]["enabled"], 1)
        with mock.patch("app.tracker.read_list", side_effect=lambda lid, site: self.data(lid)) as read, \
             mock.patch("app.tracker.send_email"):
            tracker.check_all(log=lambda *a: None)
        self.assertEqual(read.call_count, 1)  # still followed (and not paused) by b

    def test_list_dropped_when_last_follower_leaves(self):
        tracker.add_list(self.a, "LISTAAAA01")
        tracker.add_list(self.b, "LISTAAAA01")
        with mock.patch("app.tracker.read_list", side_effect=lambda lid, site: self.data(lid)), \
             mock.patch("app.tracker.send_email"):
            tracker.check_all(log=lambda *a: None)
        tracker.remove_list(self.a, "LISTAAAA01")
        self.assertEqual(self.q("SELECT COUNT(*) FROM items WHERE list_id='LISTAAAA01'"), [(1,)])
        tracker.remove_list(self.b, "LISTAAAA01")
        self.assertEqual(self.q("SELECT COUNT(*) FROM lists WHERE list_id='LISTAAAA01'"), [(0,)])
        self.assertEqual(self.q("SELECT COUNT(*) FROM items WHERE list_id='LISTAAAA01'"), [(0,)])

    def test_deleting_a_user_removes_their_subscriptions(self):
        tracker.add_list(self.b, "LISTBBBB02")
        c = sqlite3.connect(self.path)
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("DELETE FROM users WHERE id=?", (self.b,))
        c.commit()
        c.close()
        self.assertEqual(self.q("SELECT COUNT(*) FROM subscriptions WHERE user_id=?", self.b), [(0,)])


if __name__ == "__main__":
    unittest.main()
