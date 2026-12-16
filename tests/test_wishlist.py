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


def http_error(code, body=b""):
    import io, urllib.error
    return urllib.error.HTTPError("https://www.amazon.es/x", code, "Service Unavailable", {}, io.BytesIO(body))


ROBOT = b"<html><head><title>Amazon.es</title></head><body>To discuss automated access to Amazon data " \
        b"please contact api-services-support@amazon.com.</body></html>"


class DescribePage(unittest.TestCase):
    def test_robot_check(self):
        self.assertEqual(wishlist.describe_page(ROBOT.decode()), "robot check page")
        self.assertEqual(wishlist.describe_page("<form action='/errors/validateCaptcha'>"), "robot check page")

    def test_sign_in(self):
        self.assertEqual(wishlist.describe_page('<form name="signIn"><input id="ap_email"></form>'), "sign-in page")

    def test_list_page_without_items(self):
        self.assertEqual(wishlist.describe_page(page([])), "list page with no items")

    def test_unknown_page_shows_size_and_safe_title(self):
        d = wishlist.describe_page("<html><title>Oops <b>&amp; \"x\"</b>" + "z" * 300 + "</title>" + " " * 2048)
        self.assertTrue(d.startswith("unrecognised page (2 KB, title "), d)
        self.assertNotRegex(d, r"[<>\"]")
        self.assertLess(len(d), 120)

    def test_empty(self):
        self.assertEqual(wishlist.describe_page(""), "empty page")


class FetchRetry(unittest.TestCase):
    URL = "https://www.amazon.es/hz/wishlist/ls/ABCDEFGH12"

    def setUp(self):
        p = mock.patch("app.wishlist.time.sleep")
        self.sleep = p.start()
        self.addCleanup(p.stop)

    def ok(self, body=b"<html>ok</html>"):
        r = mock.MagicMock()
        r.__enter__.return_value = r
        r.read.return_value = body
        r.headers = {}
        return r

    def test_503_then_ok_retries_once_after_a_pause(self):
        with mock.patch("urllib.request.urlopen", side_effect=[http_error(503, ROBOT), self.ok()]) as u:
            self.assertEqual(wishlist.fetch(self.URL), "<html>ok</html>")
        self.assertEqual(u.call_count, 2)
        self.assertEqual(self.sleep.call_count, 1)
        self.assertGreaterEqual(self.sleep.call_args.args[0], 60)
        self.assertLessEqual(self.sleep.call_args.args[0], 120)

    def test_two_503s_fail_with_page_kind(self):
        with mock.patch("urllib.request.urlopen", side_effect=[http_error(503, ROBOT), http_error(503, ROBOT)]) as u:
            with self.assertRaises(wishlist.FetchError) as e:
                wishlist.fetch(self.URL)
        self.assertEqual(u.call_count, 2)
        self.assertEqual(str(e.exception), "HTTP 503 from Amazon, also after a retry (robot check page)")

    def test_429_is_retried_too(self):
        with mock.patch("urllib.request.urlopen", side_effect=[http_error(429), self.ok()]) as u:
            wishlist.fetch(self.URL)
        self.assertEqual(u.call_count, 2)

    def test_other_http_errors_are_not_retried(self):
        import urllib.error
        with mock.patch("urllib.request.urlopen", side_effect=[http_error(404)]) as u:
            with self.assertRaises(urllib.error.HTTPError):
                wishlist.fetch(self.URL)
        self.assertEqual(u.call_count, 1)
        self.sleep.assert_not_called()

    def test_gzipped_error_body_is_read(self):
        import gzip
        err = http_error(503, gzip.compress(ROBOT))
        err.hdrs = {"Content-Encoding": "gzip"}
        with mock.patch("urllib.request.urlopen", side_effect=[err, http_error(503, ROBOT)]):
            with self.assertRaises(wishlist.FetchError) as e:
                wishlist.fetch(self.URL)
        self.assertIn("robot check page", str(e.exception))


class ReadListEmpty(unittest.TestCase):
    def test_empty_list_reports_what_page_came_back(self):
        with mock.patch("app.wishlist.fetch", return_value=ROBOT.decode().replace("api-services", "x")):
            data = wishlist.read_list("ABCDEFGH12", "amazon.es")
        self.assertEqual(data["items"], [])
        self.assertTrue(data["page_kind"].startswith("unrecognised page"), data["page_kind"])

    def test_page_kind_absent_when_items_found(self):
        with mock.patch("app.wishlist.fetch", return_value=page([item("I1", "B000000001", "A", "1.00")])):
            self.assertNotIn("page_kind", wishlist.read_list("ABCDEFGH12", "amazon.es"))


if __name__ == "__main__":
    unittest.main()
