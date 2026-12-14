import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from app import tracker


def it(asin, price, title=None):
    return {"asin": asin, "price": price, "title": title or "Item " + asin, "image": None}


class UpdateList(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.c.row_factory = sqlite3.Row
        self.c.executescript(tracker.SCHEMA)
        self.addCleanup(self.c.close)

    def run_check(self, items, min_pct=0, now="2026-01-01T00:00:00"):
        return tracker.update_list(self.c, {"list_id": "L1", "items": items}, now, min_pct)

    def kinds(self, changes):
        return sorted((k, i["asin"]) for k, i, _ in changes)

    def test_first_check_is_baseline(self):
        first, changes = self.run_check([it("A", 10.0), it("B", None)])
        self.assertTrue(first)
        self.assertEqual(changes, [])

    def test_price_changes(self):
        self.run_check([it("A", 10.0), it("B", 20.0)])
        first, changes = self.run_check([it("A", 8.0), it("B", 25.0)])
        self.assertFalse(first)
        self.assertEqual(self.kinds(changes), [("down", "A"), ("up", "B")])
        old = {i["asin"]: o for _, i, o in changes}
        self.assertEqual(old, {"A": 10.0, "B": 20.0})

    def test_unavailable_back_added_removed(self):
        self.run_check([it("A", 10.0), it("B", 5.0), it("C", 1.0)])
        _, changes = self.run_check([it("A", None), it("B", 5.0), it("D", 3.0)])
        self.assertEqual(self.kinds(changes), [("new", "D"), ("removed", "C"), ("unavailable", "A")])
        _, changes = self.run_check([it("A", 11.0), it("B", 5.0), it("C", 1.0), it("D", 3.0)])
        self.assertEqual(self.kinds(changes), [("back", "A"), ("new", "C")])

    def test_threshold_keeps_comparing_with_old_price(self):
        self.run_check([it("A", 100.0)])
        _, changes = self.run_check([it("A", 99.0)], min_pct=5)
        self.assertEqual(changes, [])
        _, changes = self.run_check([it("A", 96.0)], min_pct=5)
        self.assertEqual(changes, [])
        _, changes = self.run_check([it("A", 94.0)], min_pct=5)
        self.assertEqual(self.kinds(changes), [("down", "A")])

    def test_duplicates_and_missing_asin_ignored(self):
        self.run_check([it("A", 1.0)])
        _, changes = self.run_check([it("A", 1.0), it("A", 2.0), {"asin": None, "price": 3.0, "title": "x"}])
        self.assertEqual(changes, [])
        n = self.c.execute("SELECT COUNT(*) FROM prices").fetchone()[0]
        self.assertEqual(n, 2)


class Email(unittest.TestCase):
    def test_eur(self):
        self.assertEqual(tracker.eur(1234.5), "1.234,50 €")
        self.assertEqual(tracker.eur(None), "—")

    def test_keepa_url(self):
        self.assertEqual(tracker.keepa_url("amazon.de", "B000000001"), "https://keepa.com/#!product/3-B000000001")
        self.assertEqual(tracker.keepa_url("amazon.nl", "B000000001"), "https://keepa.com/#!product/9-B000000001")

    def test_single_change_subject_and_escaping(self):
        changes = [("Gifts <b>", "amazon.es", [("down", it("A", 8.0, "Cheap <script>"), 10.0)])]
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DASHBOARD_URL", None)
            subject, text, body = tracker.build_email(changes)
        self.assertTrue(subject.startswith("amznTracker: price drop"))
        self.assertIn("https://www.amazon.es/dp/A", text)
        self.assertNotIn("<script>", body)
        self.assertIn("&lt;script&gt;", body)
        self.assertIn("Gifts &lt;b&gt;", body)

    def test_multiple_changes_subject(self):
        changes = [("L", "amazon.es", [("down", it("A", 1.0), 2.0), ("down", it("B", 1.0), 2.0),
                                       ("up", it("C", 3.0), 2.0)])]
        subject, _, _ = tracker.build_email(changes)
        self.assertEqual(subject, "amznTracker: 3 changes (2 price drops)")

    def test_problem_only(self):
        subject, text, _ = tracker.build_email([], problems=[("L", "Blocked by Amazon (CAPTCHA)")])
        self.assertEqual(subject, "amznTracker: problem checking lists")
        self.assertIn("PROBLEM", text)


class CheckAll(unittest.TestCase):
    """End to end on a temporary database, with the network and email mocked."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        env = {"DB_PATH": os.path.join(d.name, "t.db"), "WISHLISTS": "ABCDEFGH12",
               "AMAZON_SITE": "amazon.es", "DRY_RUN": ""}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        for target in ("builtins.print", "app.tracker.time.sleep"):
            patcher = mock.patch(target)
            patcher.start()
            self.addCleanup(patcher.stop)
        tracker.init_db()

    def data(self, items):
        return {"site": "amazon.es", "list_id": "ABCDEFGH12", "name": "Gifts", "pages": 1, "items": items}

    def test_baseline_then_change_sends_one_email(self):
        with mock.patch("app.tracker.read_list", return_value=self.data([it("A", 10.0)])), \
             mock.patch("app.tracker.send_email") as send:
            tracker.check_all(log=lambda *a: None)
            send.assert_not_called()
        with mock.patch("app.tracker.read_list", return_value=self.data([it("A", 7.0)])), \
             mock.patch("app.tracker.send_email") as send:
            summary = tracker.check_all(log=lambda *a: None)
        send.assert_called_once()
        self.assertEqual(summary["lists"], [{"list": "Gifts", "items": 1, "changes": 1}])

    def test_empty_page_does_not_wipe_list(self):
        with mock.patch("app.tracker.read_list", return_value=self.data([it("A", 10.0)])), \
             mock.patch("app.tracker.send_email"):
            tracker.check_all(log=lambda *a: None)
        with mock.patch("app.tracker.read_list", return_value=self.data([])), \
             mock.patch("app.tracker.send_email") as send:
            summary = tracker.check_all(log=lambda *a: None)
        send.assert_not_called()
        self.assertIn("error", summary["lists"][0])
        state = tracker.get_state(tracker.default_user_id())
        self.assertEqual([i["asin"] for i in state["items"]], ["A"])

    def test_problem_email_after_three_failures(self):
        with mock.patch("app.tracker.read_list", side_effect=tracker.BlockedError("x")), \
             mock.patch("app.tracker.send_email") as send:
            for _ in range(3):
                tracker.check_all(log=lambda *a: None)
        send.assert_called_once()
        self.assertIn("problem", send.call_args[0][0])


class DefaultEnvFile(unittest.TestCase):
    def test_new_path_wins_and_old_path_is_fallback(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"HOME": home}):
            self.assertEqual(tracker.default_env_file(), "~/.config/amzntracker/.env")
            os.makedirs(os.path.join(home, ".config/amazontracker"))
            open(os.path.join(home, ".config/amazontracker/.env"), "w").close()
            self.assertEqual(tracker.default_env_file(), "~/.config/amazontracker/.env")
            os.makedirs(os.path.join(home, ".config/amzntracker"))
            open(os.path.join(home, ".config/amzntracker/.env"), "w").close()
            self.assertEqual(tracker.default_env_file(), "~/.config/amzntracker/.env")


if __name__ == "__main__":
    unittest.main()
