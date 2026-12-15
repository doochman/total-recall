import unittest
from tiny.stats import mean


class T(unittest.TestCase):
    def test_mean(self):
        self.assertEqual(mean([1, 2, 3]), 2)

    def test_mean_empty(self):
        self.assertEqual(mean([]), 0.0)
