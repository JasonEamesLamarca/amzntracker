import unittest
from unittest import mock

from app import wishlist
from tests.fixtures import item, page


class ParseListRef(unittest.TestCase):
    def test_url(self):
        self.assertEqual(wishlist.parse_list_ref("https://www.amazon.de/hz/wishlist/ls/ABCDEFGH12?ref_=x"),
                         ("ABCDEFGH12", "amazon.de"))

    def test_bare_id_uses_default_site(self):
        self.assertEqual(wishlist.parse_list_ref(" ABCDEFGH12 ", "amazon.fr"), ("ABCDEFGH12", "amazon.fr"))

    def test_url_without_scheme(self):
        self.assertEqual(wishlist.parse_list_ref("www.amazon.co.uk/hz/wishlist/ls/ABCDEFGH12"),
                         ("ABCDEFGH12", "amazon.co.uk"))

    def test_rejects_other_hosts(self):
        with self.assertRaises(ValueError):
            wishlist.parse_list_ref("https://evil.example/hz/wishlist/ls/ABCDEFGH12")

    def test_rejects_site_named_only_in_path(self):
        with self.assertRaises(ValueError):
            wishlist.parse_list_ref("https://evil.example/www.amazon.es/hz/wishlist/ls/ABCDEFGH12")

    def test_rejects_garbage(self):
        for bad in ("", "abc", "https://www.amazon.es/hz/wishlist/ls/short", "<script>"):
            with self.assertRaises(ValueError, msg=bad):
                wishlist.parse_list_ref(bad)

    def test_unsupported_default_site(self):
        with self.assertRaises(ValueError):
            wishlist.parse_list_ref("ABCDEFGH12", "amazon.example")


class ParseItems(unittest.TestCase):
    def test_fields(self):
        items = wishlist.parse_items(page([item("I1", "B000000001", "Widget &amp; Co", "19.99")]))
        self.assertEqual(items, [{
            "item_id": "I1", "asin": "B000000001", "title": "Widget & Co", "price": 19.99,
            "image": "https://m.media-amazon.com/images/I/example.jpg"}])

    def test_unavailable_prices_become_none(self):
        for raw in ("-Infinity", "Infinity", "NaN", "", "n/a"):
            items = wishlist.parse_items(page([item("I1", "B000000001", "X", raw)]))
            self.assertIsNone(items[0]["price"], raw)

    def test_empty_page(self):
        self.assertEqual(wishlist.parse_items(page([])), [])


class Fetch(unittest.TestCase):
    def _response(self, body, headers=None):
        r = mock.MagicMock()
        r.__enter__.return_value = r
        r.read.return_value = body
        r.headers = headers or {}
        return r

    def test_captcha_raises_blocked(self):
        with mock.patch("urllib.request.urlopen",
                        return_value=self._response(b"<form action='/errors/validateCaptcha'>")):
            with self.assertRaises(wishlist.BlockedError):
                wishlist.fetch("https://www.amazon.es/hz/wishlist/ls/ABCDEFGH12")

    def test_gzip(self):
        import gzip
        body = gzip.compress(b"<html>ok</html>")
        with mock.patch("urllib.request.urlopen",
                        return_value=self._response(body, {"Content-Encoding": "gzip"})):
            self.assertEqual(wishlist.fetch("https://www.amazon.es/x"), "<html>ok</html>")


class ReadList(unittest.TestCase):
    def setUp(self):
        p = mock.patch("app.wishlist.time.sleep")
        p.start()
        self.addCleanup(p.stop)

    def test_follows_show_more_on_same_site(self):
        pages = {
            "https://www.amazon.es/hz/wishlist/ls/ABCDEFGH12":
                page([item("I1", "B000000001", "A", "1.00")], name="Gifts", show_more="/hz/wishlist/slv/items?p=2"),
            "https://www.amazon.es/hz/wishlist/slv/items?p=2":
                page([item("I2", "B000000002", "B", "2.00")], end=True),
        }
        with mock.patch("app.wishlist.fetch", side_effect=lambda u: pages[u]) as f:
            data = wishlist.read_list("ABCDEFGH12", "amazon.es")
        self.assertEqual(f.call_count, 2)
        self.assertEqual(data["name"], "Gifts")
        self.assertEqual(data["pages"], 2)
        self.assertEqual([i["asin"] for i in data["items"]], ["B000000001", "B000000002"])

    def test_ignores_off_site_show_more(self):
        for link in ("//evil.example/x", "https://evil.example/x"):
            first = page([item("I1", "B000000001", "A", "1.00")], show_more=link)
            with mock.patch("app.wishlist.fetch", return_value=first) as f:
                data = wishlist.read_list("ABCDEFGH12", "amazon.es")
            self.assertEqual(f.call_count, 1, link)
            self.assertEqual(len(data["items"]), 1)

    def test_rejects_unsupported_site(self):
        with self.assertRaises(ValueError):
            wishlist.read_list("ABCDEFGH12", "evil.example")


if __name__ == "__main__":
    unittest.main()
