import unittest
from tiny import calc
from tiny.cart import checkout


class T(unittest.TestCase):
    def test_total_default_has_no_tax(self):
        self.assertEqual(calc.total([1000, 500]), 1500)

    def test_total_with_tax(self):
        self.assertEqual(calc.total([1000, 500], 0.2), 1800)

    def test_checkout_adds_tax(self):
        self.assertEqual(checkout([1000, 500]), 1800)
