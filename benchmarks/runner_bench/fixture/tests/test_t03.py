import unittest
from tiny.status import is_retryable


class T(unittest.TestCase):
    def test_retryable(self):
        for code in (500, 502, 503, 504):
            self.assertTrue(is_retryable(code), code)
        self.assertFalse(is_retryable(404))
        self.assertFalse(is_retryable(200))
