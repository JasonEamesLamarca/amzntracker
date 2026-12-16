import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from app import tracker
from tests.test_migration import Base


def it(asin, price, title=None):
    return {"asin": asin, "price": price, "title": title or "Item " + asin, "image": None}


class UpdateList(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.c.row_factory = sqlite3.Row
        self.c.executescript(tracker.SCHEMA)
        self.c.execute("ALTER TABLE prices ADD COLUMN site TEXT")  # added by migration 4
        self.addCleanup(self.c.close)

    def run_check(self, items, now="2026-01-01T00:00:00", lid="L1", site=None):
        data = {"list_id": lid, "items": items}
        if site:
            data["site"] = site
        return tracker.update_list(self.c, data, now)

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

    def test_stored_price_is_always_the_real_one(self):
        self.run_check([it("A", 100.0)])
        _, changes = self.run_check([it("A", 99.0)])
        self.assertEqual(self.kinds(changes), [("down", "A")])
        self.assertEqual(self.c.execute("SELECT last_price FROM items").fetchone()[0], 99.0)

    def test_duplicates_and_missing_asin_ignored(self):
        self.run_check([it("A", 1.0)])
        _, changes = self.run_check([it("A", 1.0), it("A", 2.0), {"asin": None, "price": 3.0, "title": "x"}],
                                    now="2026-01-02T00:00:00")
        self.assertEqual(changes, [])
        n = self.c.execute("SELECT COUNT(*) FROM prices").fetchone()[0]
        self.assertEqual(n, 2)

    def test_reading_records_site(self):
        self.run_check([it("A", 1.0)], site="amazon.de")
        self.assertEqual([tuple(r) for r in self.c.execute("SELECT site FROM prices")], [("amazon.de",)])

    def test_reading_without_site_defaults_to_amazon_es(self):
        self.run_check([it("A", 1.0)])
        self.assertEqual([tuple(r) for r in self.c.execute("SELECT site FROM prices")], [("amazon.es",)])

    def test_one_reading_per_product_per_check(self):
        self.run_check([it("A", 1.0)], lid="L1", site="amazon.es")
        self.run_check([it("A", 1.0)], lid="L2", site="amazon.es")
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM prices").fetchone()[0], 1)
        # both lists still track the item
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM items").fetchone()[0], 2)

    def test_same_product_on_other_site_gets_its_own_reading(self):
        self.run_check([it("A", 1.0)], lid="L1", site="amazon.es")
        self.run_check([it("A", 2.0)], lid="L2", site="amazon.de")
        self.assertEqual([tuple(r) for r in self.c.execute("SELECT site, price FROM prices ORDER BY site")],
                         [("amazon.de", 2.0), ("amazon.es", 1.0)])


class Email(unittest.TestCase):
    def test_eur(self):
        self.assertEqual(tracker.eur(1234.5), "1.234,50 €")
        self.assertEqual(tracker.eur(None), "—")

    def test_money_uses_each_sites_currency(self):
        self.assertEqual(tracker.money(1234.5, "amazon.es"), "1.234,50 €")
        self.assertEqual(tracker.money(1234.5, "amazon.de"), "1.234,50 €")
        self.assertEqual(tracker.money(1234.5, "amazon.com"), "$1,234.50")
        self.assertEqual(tracker.money(1234.5, "amazon.co.uk"), "£1,234.50")
        self.assertEqual(tracker.money(1234.5, "amazon.se"), "1 234,50 kr")
        self.assertEqual(tracker.money(1234.5, "amazon.pl"), "1 234,50 zł")
        self.assertEqual(tracker.money(-2.5, "amazon.com"), "-$2.50")
        self.assertEqual(tracker.money(None, "amazon.com"), "—")
        for site in tracker.SITES:  # every supported site has a currency
            self.assertIn(site, tracker.CURRENCIES)

    def test_keepa_url(self):
        self.assertEqual(tracker.keepa_url("amazon.de", "B000000001"), "https://keepa.com/#!product/3-B000000001")
        # No Keepa code known for this site: no link, rather than a link to another site's product.
        self.assertIsNone(tracker.keepa_url("amazon.nl", "B000000001"))

    def test_email_prices_in_the_lists_currency(self):
        changes = [("US list", "amazon.com", [("down", it("A", 8.0, "Thing"), 10.0)]),
                   ("NL list", "amazon.nl", [("up", it("B", 12.0, "Other"), 10.0)])]
        _, text, body = tracker.build_email(changes)
        self.assertIn("$10.00 -> $8.00 -$2.00 (-20.0%)", text)
        self.assertIn("10,00 € -> 12,00 € +2,00 € (+20.0%)", text)
        self.assertIn("<b>$8.00</b>", body)
        self.assertIn("keepa.com/#!product/1-", body)        # .com has a Keepa code
        self.assertEqual(body.count("keepa.com"), 1)          # .nl gets no Keepa link
        self.assertEqual(text.count("History: "), 1)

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


class NoItemsError(Base):
    def test_no_items_error_names_the_page_kind(self):
        tracker.init_db()
        uid = tracker.default_user_id()
        tracker.add_list(uid, "LISTAAAA01")
        full = {"site": "amazon.es", "list_id": "LISTAAAA01", "name": "L", "pages": 1,
                "items": [{"asin": "B000000001", "price": 1.0, "title": "x"}]}
        empty = dict(full, items=[], page_kind="robot check page")
        lines = []
        for data in (full, empty):
            with mock.patch("app.tracker.read_list", return_value=data), mock.patch("app.tracker.send_email"):
                tracker.check_all(log=lines.append)
        err = tracker.get_state(uid)["lists"][0]["last_error"]
        self.assertEqual(err, "No items found on the page (is the list still shared?) [got: robot check page]")
        self.assertTrue(any("[got: robot check page]" in l for l in lines))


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


class ProductHistory(Base):
    """Price history belongs to the product on its site, whichever list it came from."""
    X = "B0000000XX"

    def setUp(self):
        super().setUp()  # temp database + environment
        tracker.init_db()
        self.uid = tracker.default_user_id()

    def check(self, lid, price, when, site="amazon.es"):
        data = {"site": site, "list_id": lid, "name": lid, "pages": 1,
                "items": [{"asin": self.X, "price": price, "title": "X"}]}
        with mock.patch("app.tracker.read_list", return_value=data), \
             mock.patch("app.tracker.send_email"), \
             mock.patch("app.tracker._now", return_value=when):
            tracker.check_all(log=lambda *a: None, only=[lid])

    def items(self):
        return {i["list_id"]: i for i in tracker.get_state(self.uid)["items"]}

    def test_history_follows_product_to_another_list(self):
        tracker.add_list(self.uid, "LISTAAAA01")
        self.check("LISTAAAA01", 10.0, "2026-01-01T00:00:00")
        self.check("LISTAAAA01", 8.0, "2026-01-02T00:00:00")
        tracker.remove_list(self.uid, "LISTAAAA01")
        tracker.add_list(self.uid, "LISTBBBB02")
        self.check("LISTBBBB02", 9.0, "2026-01-03T00:00:00")
        x = self.items()["LISTBBBB02"]
        self.assertEqual(x["checks"], 3)
        self.assertEqual((x["low"], x["high"]), (8.0, 10.0))
        self.assertEqual(x["prev_price"], 8.0)
        self.assertEqual(x["first_seen"], "2026-01-01T00:00:00")

    def test_history_survives_unfollow_and_refollow(self):
        tracker.add_list(self.uid, "LISTAAAA01")
        self.check("LISTAAAA01", 10.0, "2026-01-01T00:00:00")
        tracker.remove_list(self.uid, "LISTAAAA01")
        tracker.add_list(self.uid, "LISTAAAA01")
        self.check("LISTAAAA01", 10.0, "2026-01-05T00:00:00")
        x = self.items()["LISTAAAA01"]
        self.assertEqual(x["first_seen"], "2026-01-01T00:00:00")
        self.assertEqual(x["checks"], 2)

    def test_sites_kept_apart(self):
        tracker.add_list(self.uid, "https://www.amazon.es/hz/wishlist/ls/LISTAAAA01")
        tracker.add_list(self.uid, "https://www.amazon.de/hz/wishlist/ls/LISTBBBB02")
        self.check("LISTAAAA01", 10.0, "2026-01-01T00:00:00", site="amazon.es")
        self.check("LISTBBBB02", 12.0, "2026-01-01T00:00:00", site="amazon.de")
        got = self.items()
        self.assertEqual((got["LISTAAAA01"]["checks"], got["LISTAAAA01"]["low"]), (1, 10.0))
        self.assertEqual((got["LISTBBBB02"]["checks"], got["LISTBBBB02"]["low"]), (1, 12.0))

    def test_product_on_two_lists_shares_history(self):
        tracker.add_list(self.uid, "LISTAAAA01")
        tracker.add_list(self.uid, "LISTBBBB02")
        self.check("LISTAAAA01", 10.0, "2026-01-01T00:00:00")
        self.check("LISTBBBB02", 10.0, "2026-01-01T00:00:00")
        self.check("LISTBBBB02", 7.0, "2026-01-02T00:00:00")
        got = self.items()
        self.assertEqual(got["LISTAAAA01"]["checks"], 2)
        self.assertEqual(got["LISTAAAA01"]["low"], 7.0)


if __name__ == "__main__":
    unittest.main()
