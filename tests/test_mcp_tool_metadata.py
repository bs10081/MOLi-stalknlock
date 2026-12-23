"""Regression tests for ChatGPT-facing MCP tool safety metadata."""
import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

try:
    from mcp_server.server import backend, door_set_mode, mcp
except ModuleNotFoundError as exc:
    if exc.name != "mcp":
        raise
    mcp = None


@unittest.skipIf(mcp is None, "MCP SDK is installed in the separate MCP environment")
class McpToolMetadataTests(unittest.TestCase):
    def test_server_instructions_forbid_unverified_success_claims(self):
        self.assertIn("Never claim", mcp.instructions)
        self.assertIn("door_set_mode.verified=true", mcp.instructions)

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

    def test_weekday_mode_overrides_uses_an_object_schema(self):
        tools = {tool.name: tool for tool in mcp._tool_manager.list_tools()}
        schema = tools["door_set_mode"].parameters["properties"]["weekday_mode_overrides"]
        variants = schema.get("anyOf", [schema])

        self.assertTrue(any(variant.get("type") == "object" for variant in variants))
        self.assertFalse(any(variant.get("type") == "string" for variant in variants))

    def test_door_set_mode_serializes_object_and_verifies_live_status(self):
        overrides = {day: None for day in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")}
        status = {
            "default_access_mode": "first_scan_hold",
            "weekday_mode_overrides": overrides,
            "schedule_lock_time": "19:00",
            "schedule_first_unlock_time": "07:00",
        }

        with (
            patch("mcp_server.server._rate_limited", return_value=False),
            patch.object(backend, "put", AsyncMock(return_value={"message": "updated"})) as put,
            patch.object(backend, "get", AsyncMock(return_value=status)),
        ):
            result = asyncio.run(door_set_mode(
                access_mode="first_scan_hold",
                weekday_mode_overrides=overrides,
                daily_lock_time="19:00",
                first_unlock_time="07:00",
            ))

        payload = put.await_args.kwargs["data"]
        self.assertEqual(json.loads(payload["weekday_mode_overrides"]), overrides)
        self.assertTrue(result["verified"])
        self.assertTrue(all(result["verification_checks"].values()))


if __name__ == "__main__":
    unittest.main()
