import unittest
from tiny.invoice import render_line
from tiny.money import format_cents


class T(unittest.TestCase):
    def test_format(self):
        self.assertEqual(format_cents(1250), "$12.50")
        self.assertEqual(format_cents(5), "$0.05")

    def test_line(self):
        self.assertEqual(render_line("Tea", 1250), "Tea: $12.50")
