import pathlib
import unittest
from tiny import users
from tiny.audit import audit_line
from tiny.profile import profile_line
from tiny.report import report_names


class T(unittest.TestCase):
    def test_new_name_exists(self):
        self.assertEqual(users.get_user_name(1), "Ada")
        self.assertFalse(hasattr(users, "fetch_user_name"))

    def test_callers_still_work(self):
        self.assertEqual(profile_line(2), "Profile: Grace")
        self.assertEqual(report_names([1, 3]), ["Ada", "Linus"])
        self.assertEqual(audit_line(3, "login"), "Linus did login")

    def test_no_old_name_left(self):
        pkg = pathlib.Path(__file__).resolve().parent.parent / "tiny"
        left = [p.name for p in pkg.glob("*.py") if "fetch_user_name" in p.read_text()]
        self.assertEqual(left, [])
