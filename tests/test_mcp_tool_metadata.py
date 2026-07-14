"""Regression tests for ChatGPT-facing MCP tool safety metadata."""
import unittest

try:
    from mcp_server.server import mcp
except ModuleNotFoundError as exc:
    if exc.name != "mcp":
        raise
    mcp = None


@unittest.skipIf(mcp is None, "MCP SDK is installed in the separate MCP environment")
class McpToolMetadataTests(unittest.TestCase):
    def test_all_tools_publish_complete_safety_annotations(self):
        tools = mcp._tool_manager.list_tools()
        self.assertEqual(len(tools), 15)

        for tool in tools:
            with self.subTest(tool=tool.name):
                self.assertIsNotNone(tool.annotations)
                self.assertIsNotNone(tool.annotations.readOnlyHint)
                self.assertIsNotNone(tool.annotations.destructiveHint)
                self.assertIsNotNone(tool.annotations.idempotentHint)
                self.assertFalse(tool.annotations.openWorldHint)

    def test_delete_tools_are_marked_destructive(self):
        tools = {tool.name: tool for tool in mcp._tool_manager.list_tools()}

        for name in ("delete_user", "delete_card"):
            with self.subTest(tool=name):
                self.assertTrue(tools[name].annotations.destructiveHint)
                self.assertFalse(tools[name].annotations.readOnlyHint)

    def test_query_tools_are_marked_read_only(self):
        tools = {tool.name: tool for tool in mcp._tool_manager.list_tools()}
        read_only = {
            "door_get_status",
            "door_events",
            "list_users",
            "get_user_cards",
            "list_cards",
            "query_access_logs",
            "get_stats",
        }

        self.assertEqual(
            {name for name, tool in tools.items() if tool.annotations.readOnlyHint},
            read_only,
        )


if __name__ == "__main__":
    unittest.main()
