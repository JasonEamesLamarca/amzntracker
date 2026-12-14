"""Regression tests for the phase 7 security review fixes."""
import threading
import time
import unittest
from unittest import mock

from app import auth, tracker
from tests.test_server import PW, ServerTest


class HashConcurrency(unittest.TestCase):
    def test_at_most_hash_slots_scrypt_calls_at_once(self):
        running, peak, lock = [0], [0], threading.Lock()

        def slow_scrypt(*a, **kw):
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            time.sleep(0.05)
            with lock:
                running[0] -= 1
            return b"x" * 32

        with mock.patch("app.auth.hashlib.scrypt", side_effect=slow_scrypt):
            threads = [threading.Thread(target=auth.hash_password, args=("p" * 12,)) for _ in range(10)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(peak[0], auth.HASH_SLOTS)


class SubjectLineBreaks(unittest.TestCase):
    def test_title_with_line_break_still_gives_a_valid_subject(self):
        from email.message import EmailMessage
        it = {"asin": "B000000001", "title": "Kettle\nBcc: x@example.com", "price": 5.0}
        subject, _, _ = tracker.build_email([("L", "amazon.es", [("down", it, 6.0)])])
        self.assertNotIn("\n", subject)
        EmailMessage()["Subject"] = subject  # raised ValueError before the fix


class WrongJsonTypes(ServerTest):
    def test_non_text_fields_are_400_not_500(self):
        c = self.client()
        self.assertEqual(c.post("/api/login", {"email": ["a"], "password": PW}).status, 400)
        self.assertEqual(c.post("/api/setup", {"code": 1, "password": PW}).status, 400)
        self.assertEqual(c.post("/api/password/forgot", {"email": {"x": 1}}).status, 400)
        a = self.admin()
        self.assertEqual(a.post("/api/lists", {"url": 5}).status, 400)
        self.assertEqual(a.post("/api/account", {"min_change_pct": [1]}).status, 400)
        self.assertEqual(a.post("/api/account", {"display_name": 7}).status, 400)
        self.assertEqual(a.post("/api/settings", {"check_interval_min": {}}).status, 400)


if __name__ == "__main__":
    unittest.main()
