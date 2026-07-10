from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from app.mcp_server import build_mcp_server
from app.service import SignalDeskService


MCP_AVAILABLE = importlib.util.find_spec("mcp") is not None


@unittest.skipUnless(MCP_AVAILABLE, "optional MCP SDK is not installed")
class MCPServerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.service = SignalDeskService(Path(self.directory.name) / "mcp.db")
        self.server = build_mcp_server(self.service)

    def tearDown(self) -> None:
        self.directory.cleanup()

    async def test_tools_are_bounded_and_safely_annotated(self) -> None:
        tools = {tool.name: tool for tool in await self.server.list_tools()}
        self.assertEqual(
            set(tools),
            {
                "get_status",
                "preview_backtest",
                "get_pine_script",
                "list_alerts",
                "update_active_strategy",
            },
        )

        for name in (
            "get_status",
            "preview_backtest",
            "get_pine_script",
            "list_alerts",
        ):
            self.assertTrue(tools[name].annotations.readOnlyHint)
            self.assertFalse(tools[name].annotations.openWorldHint)

        update = tools["update_active_strategy"].annotations
        self.assertFalse(update.readOnlyHint)
        self.assertTrue(update.destructiveHint)
        self.assertFalse(update.idempotentHint)
        self.assertFalse(update.openWorldHint)
        self.assertNotIn(
            "include_series",
            tools["preview_backtest"].inputSchema["properties"],
        )
        self.assertNotIn(
            "config_overrides",
            tools["get_pine_script"].inputSchema.get("properties", {}),
        )

    async def test_preview_is_read_only_and_update_persists(self) -> None:
        preview = await self._structured(
            "preview_backtest",
            {"config_overrides": {"fast_period": 8, "slow_period": 21}},
        )
        self.assertEqual(preview["config"]["fast_period"], 8)

        status = await self._structured("get_status", {})
        self.assertEqual(status["active_config"]["fast_period"], 20)
        self.assertFalse(status["execution_enabled"])
        self.assertFalse(status["openai_api_key_required"])

        updated = await self._structured(
            "update_active_strategy",
            {"config_overrides": {"fast_period": 8, "slow_period": 21}},
        )
        self.assertEqual(updated["config"]["fast_period"], 8)
        status = await self._structured("get_status", {})
        self.assertEqual(status["active_config"]["fast_period"], 8)

    async def test_invalid_asset_is_returned_as_tool_error(self) -> None:
        from mcp.server.fastmcp.exceptions import ToolError

        with self.assertRaisesRegex(ToolError, "美股"):
            await self.server.call_tool(
                "preview_backtest",
                {"config_overrides": {"symbol": "BINANCE:BTCUSDT"}},
            )

    async def test_stdio_transport_initializes_and_calls_tool(self) -> None:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        root = Path(__file__).resolve().parents[1]
        parameters = StdioServerParameters(
            command=sys.executable,
            args=[
                "-m",
                "app.mcp_server",
                "--db",
                str(Path(self.directory.name) / "stdio.db"),
            ],
            cwd=str(root),
        )
        async with stdio_client(parameters) as (read, write):
            async with ClientSession(read, write) as session:
                initialized = await session.initialize()
                tools = await session.list_tools()
                status = await session.call_tool("get_status", {})

        self.assertEqual(initialized.serverInfo.name, "Signal Desk")
        self.assertIn("get_status", {tool.name for tool in tools.tools})
        self.assertFalse(status.isError)
        self.assertFalse(status.structuredContent["execution_enabled"])

    async def _structured(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        _content, structured = await self.server.call_tool(name, arguments)
        self.assertIsInstance(structured, dict)
        return structured


if __name__ == "__main__":
    unittest.main()
