"""Structure of the dashboard page (app/static/index.html)."""
import unittest
from html.parser import HTMLParser
from pathlib import Path

PAGE = (Path(__file__).resolve().parent.parent / "app" / "static" / "index.html").read_text(encoding="utf-8")
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr",
        "path", "rect"}  # path/rect are self-closed SVG elements in the page


class Tree(HTMLParser):
    """Records, for every element with an id, the ids of its ancestors; and any unbalanced tags."""

    def __init__(self):
        super().__init__()
        self.stack, self.ancestors, self.errors = [], {}, []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        el_id = a.get("id")
        if el_id:
            self.ancestors[el_id] = [i for _, i in self.stack if i]
        if tag in VOID:
            return
        # Remember admin-only containers too, under a name no id can have.
        mark = el_id or (".admin-only" if "admin-only" in (a.get("class") or "").split() else None)
        self.stack.append((tag, mark))

    def handle_startendtag(self, tag, attrs):
        el_id = dict(attrs).get("id")
        if el_id:
            self.ancestors[el_id] = [i for _, i in self.stack if i]

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        if not self.stack or self.stack[-1][0] != tag:
            self.errors.append("unexpected </%s> at line %d" % (tag, self.getpos()[0]))
            return
        self.stack.pop()


def parse():
    t = Tree()
    body = PAGE[PAGE.index("<body"):PAGE.index("<script>")]  # the markup; the script builds HTML in strings
    t.feed(body)
    return t


class DashboardStructureTest(unittest.TestCase):
    def test_markup_is_balanced(self):
        t = parse()
        self.assertEqual(t.errors, [])
        self.assertEqual([tag for tag, _ in t.stack], ["body"])  # </body> comes after the script

    def test_signed_in_content_is_inside_app(self):
        # Signing out hides #app; anything outside it would stay on screen under the sign-in form.
        t = parse()
        for el_id in ("lists", "listRows", "runs", "acctInfo", "prefName", "inviteRows", "inviteLink",
                      "userRows", "limitsInfo", "log", "mailInfo", "interval", "who", "status"):
            with self.subTest(el_id=el_id):
                self.assertIn(el_id, t.ancestors, "element #%s missing" % el_id)
                self.assertIn("app", t.ancestors[el_id], "#%s is outside #app" % el_id)

    def test_admin_controls_are_admin_only(self):
        # The server refuses these to non-admins; the page shouldn't offer them either.
        t = parse()
        for el_id in ("interval", "saveSettings", "testEmail", "mailInfo", "makeInvite", "inviteRows",
                      "userRows", "log"):
            with self.subTest(el_id=el_id):
                self.assertIn(".admin-only", t.ancestors[el_id])
        for el_id in ("newList", "addList", "prefName", "savePrefs", "logoutAll"):
            with self.subTest(el_id=el_id):
                self.assertNotIn(".admin-only", t.ancestors[el_id])


if __name__ == "__main__":
    unittest.main()
