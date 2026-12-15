import unittest
from tiny import config


class T(unittest.TestCase):
    def test_timeout(self):
        self.assertEqual(config.DEFAULT_TIMEOUT, 60)
