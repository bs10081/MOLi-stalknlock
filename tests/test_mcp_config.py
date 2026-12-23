"""Security contract tests for MCP listener address selection."""
import unittest
from unittest.mock import patch

from mcp_server import config


class McpConfigTests(unittest.TestCase):
    def test_explicit_private_address_is_used(self):
        with patch.object(config, "MCP_HOST", "100.72.74.25"):
            self.assertEqual(config.resolve_bind_host(), "100.72.74.25")

    def test_wildcard_addresses_are_rejected(self):
        for host in ("0.0.0.0", "::", "*"):
            with self.subTest(host=host), patch.object(config, "MCP_HOST", host):
                with self.assertRaises(RuntimeError):
                    config.resolve_bind_host()

    def test_missing_interface_does_not_fall_back_to_wildcard(self):
        with (
            patch.object(config, "MCP_HOST", ""),
            patch.object(config, "detect_tailscale_ip", return_value=None),
        ):
            with self.assertRaises(RuntimeError):
                config.resolve_bind_host()


if __name__ == "__main__":
    unittest.main()
