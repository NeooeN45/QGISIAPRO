"""MCP local : aucun QGIS, réseau, secret ou API payante."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from QGISIA2 import mcp_server  # noqa: E402


class HeadlessMcpTests(unittest.IsolatedAsyncioTestCase):
    def test_default_catalog_unchanged(self):
        self.assertEqual(
            [spec["name"] for spec in mcp_server.list_tool_specs()],
            [tool.name for tool in mcp_server.TOOL_CATALOG],
        )

    def test_headless_catalog_only_offline_tools(self):
        specs = mcp_server.list_tool_specs("headless")
        self.assertEqual(
            {spec["name"] for spec in specs},
            {"predictTrend", "parseVoiceIntent"},
        )
        self.assertTrue(all(not s["inputSchema"]["additionalProperties"] for s in specs))

    async def test_native_calls_have_no_bridge_or_network(self):
        with patch.object(mcp_server, "call_bridge", side_effect=AssertionError("HTTP")):
            with patch("urllib.request.urlopen", side_effect=AssertionError("network")):
                result = json.loads(await mcp_server.dispatch_tool_call(
                    "predictTrend", {"points": [[0, 0], [1, 0.1]], "horizon": 2},
                    mode="headless",
                ))
                intent = json.loads(await mcp_server.dispatch_tool_call(
                    "parseVoiceIntent", {"text": "Ajoute un fond de carte"},
                    mode="headless",
                ))
        self.assertTrue(result["ok"])
        self.assertAlmostEqual(result["result"]["trend"]["slope"], 0.1)
        self.assertEqual(len(result["result"]["projection"]), 2)
        self.assertEqual(intent["result"]["action"], "add_basemap")

    async def test_qgis_tool_rejected_before_bridge(self):
        with patch.object(mcp_server, "call_bridge", side_effect=AssertionError("HTTP")):
            with self.assertRaisesRegex(ValueError, "sans bridge QGIS"):
                await mcp_server.dispatch_tool_call("getLayersList", {}, mode="headless")

    async def test_invalid_mode_rejected(self):
        with self.assertRaises(ValueError):
            mcp_server.list_tool_specs("network")
        with self.assertRaises(ValueError):
            await mcp_server.dispatch_tool_call("getLayersList", {}, mode="network")

    async def test_bad_arguments(self):
        bad = [
            {"points": [[0, 1]]},
            {"points": [[0, float("nan")], [1, 2]]},
            {"points": [[0, 1], [1, True]]},
            {"points": [[1, 1], [0, 2]]},
            {"points": [[0, 1], [0, 2]]},
            {"points": [[0, 1], [1, 2]], "horizon": 366},
            {"points": [[0, 1], [1, 2]], "horizon": True},
            {"points": [[0, 1], [1, 2]], "override": "no"},
        ]
        for args in bad:
            with self.subTest(args=args), self.assertRaises(ValueError):
                await mcp_server.dispatch_tool_call("predictTrend", args, mode="headless")
        with self.assertRaises(ValueError):
            await mcp_server.dispatch_tool_call(
                "parseVoiceIntent", {"text": "a" * 4097}, mode="headless",
            )

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "Optional MCP SDK unavailable")
    async def test_actual_stdio_protocol(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "QGISIA2.mcp_server"],
            env={**os.environ, "QGISIA_MCP_MODE": "headless"},
            cwd=str(ROOT),
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                catalogue = await session.list_tools()
                self.assertEqual(
                    {tool.name for tool in catalogue.tools},
                    {"predictTrend", "parseVoiceIntent"},
                )
                result = await session.call_tool(
                    "parseVoiceIntent", {"text": "Ajoute un fond de carte"},
                )
                self.assertFalse(result.isError)
                self.assertEqual(json.loads(result.content[0].text)["result"]["action"], "add_basemap")
                error = await session.call_tool("getLayersList", {})
                self.assertTrue(error.isError)


if __name__ == "__main__":
    unittest.main()
