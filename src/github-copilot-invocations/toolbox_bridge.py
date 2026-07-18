import asyncio
import json
import logging
import os
import re

from azure.identity import DefaultAzureCredential
from copilot.tools import Tool, ToolInvocation, ToolResult
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


logger = logging.getLogger(__name__)
TOOLBOX_SCOPE = "https://ai.azure.com/.default"


class ToolboxConfigurationError(RuntimeError):
    pass


class ToolboxBridge:
    def __init__(self, endpoint, credential=None):
        self.endpoint = endpoint
        self.credential = credential or DefaultAzureCredential()

    async def _session(self, operation):
        token = await asyncio.to_thread(
            self.credential.get_token,
            TOOLBOX_SCOPE,
        )
        headers = {"Authorization": f"Bearer {token.token}"}
        async with streamablehttp_client(
            self.endpoint,
            headers=headers,
            terminate_on_close=False,
        ) as (read_stream, write_stream, _):
            async with ClientSession(read_stream, write_stream) as session:
                return await operation(session)

    async def list_tools(self):
        result = await self._session(lambda session: session.list_tools())
        return result.tools

    async def call_tool(self, name, arguments):
        return await self._session(
            lambda session: session.call_tool(name, arguments)
        )


def _copilot_name(name):
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)


def _json_result(result):
    if hasattr(result, "model_dump"):
        result = result.model_dump(mode="json", by_alias=True, exclude_none=True)
    return json.dumps(result, separators=(",", ":"))


def _tool_handler(bridge, mcp_name):
    async def handle(invocation: ToolInvocation):
        try:
            result = await bridge.call_tool(mcp_name, invocation.arguments)
            if getattr(result, "isError", False):
                return ToolResult(
                    result_type="failure",
                    error="The toolbox tool call failed.",
                )
            return ToolResult(text_result_for_llm=_json_result(result))
        except Exception as error:
            logger.warning(
                "Toolbox call failed category=%s",
                type(error).__name__,
            )
            return ToolResult(
                result_type="failure",
                error="The toolbox tool call failed.",
            )

    return handle


async def create_toolbox_tools(bridge_factory=None):
    endpoint = os.environ.get("TOOLBOX_ENDPOINT")
    if not endpoint:
        return []

    bridge = (bridge_factory or ToolboxBridge)(endpoint)
    try:
        mcp_tools = await bridge.list_tools()
    except Exception as error:
        logger.warning(
            "Toolbox discovery failed category=%s",
            type(error).__name__,
        )
        raise ToolboxConfigurationError(
            "Toolbox tool discovery failed."
        ) from None

    tools = []
    names = set()
    for mcp_tool in mcp_tools:
        name = _copilot_name(mcp_tool.name)
        if not name or name in names:
            raise ToolboxConfigurationError(
                "Toolbox returned invalid or duplicate tool names."
            )
        names.add(name)
        tools.append(
            Tool(
                name=name,
                description=mcp_tool.description or "Foundry toolbox tool",
                parameters=mcp_tool.inputSchema,
                handler=_tool_handler(bridge, mcp_tool.name),
                defer="never",
            )
        )
    return tools