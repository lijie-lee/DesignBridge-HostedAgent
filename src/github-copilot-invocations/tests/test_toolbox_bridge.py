import asyncio
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from copilot.tools import ToolInvocation
from toolbox_bridge import create_toolbox_tools


class ToolboxBridgeTests(unittest.TestCase):
    @patch.dict(os.environ, {}, clear=True)
    def test_missing_endpoint_disables_toolbox(self):
        bridge_factory = Mock()

        tools = asyncio.run(create_toolbox_tools(bridge_factory=bridge_factory))

        self.assertEqual([], tools)
        bridge_factory.assert_not_called()

    @patch.dict(os.environ, {"TOOLBOX_ENDPOINT": "https://toolbox.example/mcp"})
    def test_discovers_and_forwards_tool(self):
        schema = {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        }
        bridge = SimpleNamespace(
            list_tools=AsyncMock(
                return_value=[
                    SimpleNamespace(
                        name="github/search",
                        description="Search GitHub",
                        inputSchema=schema,
                    )
                ]
            ),
            call_tool=AsyncMock(
                return_value={"content": [{"type": "text", "text": "found"}]}
            ),
        )

        tools = asyncio.run(
            create_toolbox_tools(bridge_factory=lambda endpoint: bridge)
        )
        result = asyncio.run(
            tools[0].handler(
                ToolInvocation(
                    tool_name="github_search",
                    arguments={"query": "designbridge"},
                )
            )
        )

        self.assertEqual("github_search", tools[0].name)
        self.assertEqual("Search GitHub", tools[0].description)
        self.assertEqual(schema, tools[0].parameters)
        bridge.call_tool.assert_awaited_once_with(
            "github/search", {"query": "designbridge"}
        )
        self.assertEqual("found", json.loads(result.text_result_for_llm)["content"][0]["text"])

    @patch.dict(os.environ, {"TOOLBOX_ENDPOINT": "https://toolbox.example/mcp"})
    def test_call_failure_is_sanitized(self):
        bridge = SimpleNamespace(
            list_tools=AsyncMock(
                return_value=[
                    SimpleNamespace(
                        name="tool_search",
                        description="Find a tool",
                        inputSchema={"type": "object"},
                    )
                ]
            ),
            call_tool=AsyncMock(side_effect=RuntimeError("Bearer private-token")),
        )

        tools = asyncio.run(
            create_toolbox_tools(bridge_factory=lambda endpoint: bridge)
        )
        result = asyncio.run(
            tools[0].handler(ToolInvocation(arguments={"query": "repositories"}))
        )

        self.assertEqual("failure", result.result_type)
        self.assertEqual("The toolbox tool call failed.", result.error)
        self.assertNotIn("private-token", result.error)


if __name__ == "__main__":
    unittest.main()