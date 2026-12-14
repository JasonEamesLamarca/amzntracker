"""Per-person alerts (migration v3): thresholds, muting, on/off, pauses, problem emails."""
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from app import tracker


def item(asin, price):
    return {"asin": asin, "price": price, "title": "Item " + asin, "image": None}


class Alerts(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        env = {"DB_PATH": os.path.join(d.name, "t.db"), "WISHLISTS": "", "MAIL_TO": "a@example.com",
               "ADMIN_EMAIL": "", "AMAZON_SITE": "amazon.es", "DRY_RUN": "", "BASE_URL": ""}
        for p in (mock.patch.dict(os.environ, env), mock.patch("builtins.print"),
                  mock.patch("app.tracker.time.sleep")):
            p.start()
            self.addCleanup(p.stop)
        tracker.init_db()
        self.a = tracker.default_user_id()
        with tracker.db() as c:
            self.b = c.execute("INSERT INTO users (email, created_at) VALUES ('b@example.com', 'x')").lastrowid
            self.c = c.execute("INSERT INTO users (email, created_at) VALUES ('c@example.com', 'x')").lastrowid
        tracker.set_preferences(self.b, min_change_pct=5)
        tracker.add_list(self.a, "LISTAAAA01")
        tracker.add_list(self.b, "LISTAAAA01")
        self.pages = {"LISTAAAA01": [item("X", 100.0), item("Y", 50.0)]}

    def check(self, **kw):
        """One check; returns {email: [(kind, asin, old, new), ...]} from the emails sent."""
        sent = {}

        def capture(subject, text, html=None, to=None):
            sent.setdefault(to, []).append(text)

        def read(lid, site):
            if isinstance(self.pages.get(lid), Exception):
                raise self.pages[lid]
            return {"site": site, "list_id": lid, "name": lid, "pages": 1, "items": list(self.pages[lid])}

        with mock.patch("app.tracker.read_list", side_effect=read) as r, \
             mock.patch("app.tracker.send_email", side_effect=capture):
            tracker.check_all(log=lambda *a: None, **kw)
        self.fetched = [c.args[0] for c in r.call_args_list]
        return {k: "\n".join(v) for k, v in sent.items()}

    def test_first_check_sends_nothing(self):
        self.assertEqual(self.check(), {})

    def test_each_person_has_their_own_threshold(self):
        self.check()
        self.pages["LISTAAAA01"][0] = item("X", 99.0)
        sent = self.check()
        self.assertEqual(list(sent), ["a@example.com"])           # 1 % change: only a (0 %)
        self.assertIn("100,00 € -> 99,00 €", sent["a@example.com"])
        self.pages["LISTAAAA01"][0] = item("X", 96.0)
        self.assertEqual(list(self.check()), ["a@example.com"])   # b: 4 % below 100, still quiet
        self.pages["LISTAAAA01"][0] = item("X", 94.0)
        sent = self.check()
        self.assertEqual(sorted(sent), ["a@example.com", "b@example.com"])
        self.assertIn("100,00 € -> 94,00 €", sent["b@example.com"])  # small steps added up
        self.assertIn("96,00 € -> 94,00 €", sent["a@example.com"])

    def test_mute_item(self):
        self.check()
        self.assertTrue(tracker.toggle_mute(self.a, "LISTAAAA01", "X"))
        self.pages["LISTAAAA01"] = [item("X", 10.0), item("Y", 40.0)]
        sent = self.check()
        self.assertNotIn("Item X", sent["a@example.com"])
        self.assertIn("Item Y", sent["a@example.com"])
        self.assertIn("Item X", sent["b@example.com"])
        self.assertFalse(tracker.toggle_mute(self.a, "LISTAAAA01", "X"))  # unmute
        state = tracker.get_state(self.a)
        self.assertEqual({i["asin"]: i["muted"] for i in state["items"]}, {"X": False, "Y": False})

    def test_mute_requires_following(self):
        self.check()
        with self.assertRaises(KeyError):
            tracker.toggle_mute(self.c, "LISTAAAA01", "X")
        with self.assertRaises(KeyError):
            tracker.toggle_mute(self.a, "LISTAAAA01", "NOPE")

    def test_email_alerts_off_and_paused(self):
        self.check()
        tracker.set_preferences(self.a, email_alerts=False)
        tracker.toggle_list(self.b, "LISTAAAA01")
        self.pages["LISTAAAA01"][0] = item("X", 10.0)
        self.assertEqual(self.check(), {})
        self.assertEqual(self.fetched, ["LISTAAAA01"])  # still checked: a follows it (alerts off)

    def test_added_and_removed_items_go_to_followers(self):
        self.check()
        self.pages["LISTAAAA01"] = [item("X", 100.0), item("Z", 5.0)]
        sent = self.check()
        for who in ("a@example.com", "b@example.com"):
            self.assertIn("Added to list: Item Z", sent[who])
            self.assertIn("Removed from list: Item Y", sent[who])

    def test_back_in_stock_resets_baseline(self):
        self.check()
        self.pages["LISTAAAA01"][0] = item("X", None)
        self.assertIn("Now unavailable", self.check()["a@example.com"])
        self.pages["LISTAAAA01"][0] = item("X", 80.0)
        sent = self.check()
        self.assertIn("Back in stock", sent["a@example.com"])
        self.assertNotIn("Price drop", sent["a@example.com"])  # no double alert
        self.pages["LISTAAAA01"][0] = item("X", 79.0)
        self.assertIn("80,00 € -> 79,00 €", self.check()["a@example.com"])

    def test_problem_emails_go_to_followers_and_admin(self):
        tracker.add_list(self.c, "LISTBBBB02")
        self.pages["LISTBBBB02"] = [item("Q", 1.0)]
        self.check()
        self.pages["LISTBBBB02"] = tracker.BlockedError("x")
        for _ in range(tracker.FAIL_ALERT_AFTER - 1):
            self.check()
        sent = self.check()
        self.assertEqual(sorted(sent), ["a@example.com", "c@example.com"])  # admin + follower, not b
        self.assertIn("PROBLEM", sent["c@example.com"])

    def test_only_checks_the_given_lists(self):
        tracker.add_list(self.c, "LISTBBBB02")
        self.pages["LISTBBBB02"] = [item("Q", 1.0)]
        self.check(only={"LISTBBBB02"})
        self.assertEqual(self.fetched, ["LISTBBBB02"])
        self.assertTrue(tracker.needs_first_check("LISTAAAA01"))
        self.assertFalse(tracker.needs_first_check("LISTBBBB02"))

    def test_unfollow_clears_baselines_and_mutes(self):
        self.check()
        tracker.toggle_mute(self.b, "LISTAAAA01", "X")
        tracker.remove_list(self.b, "LISTAAAA01")
        with tracker.db() as c:
            left = [c.execute("SELECT COUNT(*) FROM %s WHERE user_id=?" % t, (self.b,)).fetchone()[0]
                    for t in ("alert_baseline", "muted_items")]
        self.assertEqual(left, [0, 0])

    def test_preferences_validated(self):
        with self.assertRaises(ValueError):
            tracker.set_preferences(self.a, min_change_pct=101)
        tracker.set_preferences(self.a, min_change_pct=2.5, email_alerts=False, display_name="  Me ")
        with tracker.db() as c:
            r = c.execute("SELECT min_change_pct, email_alerts, display_name FROM users WHERE id=?",
                          (self.a,)).fetchone()
        self.assertEqual(tuple(r), (2.5, 0, "Me"))


class MigrationV3(unittest.TestCase):
    def test_global_threshold_and_baselines_carried_over(self):
        from tests.test_migration import LEGACY_SCHEMA
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "p.db")
            c = sqlite3.connect(path)
            c.executescript(LEGACY_SCHEMA)  # settings: min_change_pct = 2; items X=10, Y=20
            c.close()
            with mock.patch.dict(os.environ, {"DB_PATH": path, "WISHLISTS": "", "MAIL_TO": "o@example.com"}), \
                 mock.patch("builtins.print"):
                tracker.init_db()
            c = sqlite3.connect(path)
            self.assertEqual(c.execute("SELECT min_change_pct, email_alerts FROM users").fetchall(), [(2.0, 1)])
            self.assertEqual(sorted(c.execute("SELECT list_id, asin, price FROM alert_baseline").fetchall()),
                             [("LISTAAAA01", "B000000001", 10.0), ("LISTBBBB02", "B000000002", 20.0)])
            c.close()


if __name__ == "__main__":
    unittest.main()
