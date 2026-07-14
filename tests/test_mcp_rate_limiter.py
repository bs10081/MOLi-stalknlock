"""Contract tests for the MCP per-action rate limiter.

These define exactly what `RateLimiter.is_allowed` must do. They use an injected
clock via the `now` kwarg so the tests are fast and deterministic.
"""
import unittest

from mcp_server.rate_limiter import RateLimiter, WINDOW_SECONDS


class RateLimiterContractTests(unittest.TestCase):
    def setUp(self):
        self.rl = RateLimiter()

    def test_allows_up_to_limit(self):
        for i in range(3):
            self.assertTrue(self.rl.is_allowed("unlock", 3, now=100.0 + i))

    def test_denies_when_over_limit(self):
        for i in range(3):
            self.rl.is_allowed("unlock", 3, now=100.0 + i)
        self.assertFalse(self.rl.is_allowed("unlock", 3, now=103.0))

    def test_denied_calls_are_not_recorded(self):
        # Fill the budget at t=0
        self.assertTrue(self.rl.is_allowed("unlock", 2, now=0.0))
        self.assertTrue(self.rl.is_allowed("unlock", 2, now=0.0))
        # Over-limit denials at t=10 must NOT consume the window
        for _ in range(5):
            self.assertFalse(self.rl.is_allowed("unlock", 2, now=10.0))
        # Once the two original hits (t=0) leave the 60s window, full budget is back.
        # If denials had been recorded at t=10 they'd still be in [1, 61] and reduce this.
        self.assertTrue(self.rl.is_allowed("unlock", 2, now=61.0))
        self.assertTrue(self.rl.is_allowed("unlock", 2, now=61.0))
        self.assertFalse(self.rl.is_allowed("unlock", 2, now=61.0))

    def test_window_slides(self):
        self.assertTrue(self.rl.is_allowed("unlock", 1, now=0.0))
        self.assertFalse(self.rl.is_allowed("unlock", 1, now=30.0))   # still within 60s
        self.assertTrue(self.rl.is_allowed("unlock", 1, now=WINDOW_SECONDS + 0.1))

    def test_actions_are_independent(self):
        self.assertTrue(self.rl.is_allowed("unlock", 1, now=0.0))
        self.assertFalse(self.rl.is_allowed("unlock", 1, now=0.0))
        self.assertTrue(self.rl.is_allowed("settings", 1, now=0.0))

    def test_zero_limit_always_denies(self):
        self.assertFalse(self.rl.is_allowed("unlock", 0, now=0.0))


if __name__ == "__main__":
    unittest.main()
