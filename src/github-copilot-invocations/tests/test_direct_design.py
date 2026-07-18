import asyncio
import json
import os
import unittest
from unittest.mock import AsyncMock, patch

from starlette.requests import Request

from main import (
    _byok_provider,
    _copilot_tools,
    _ensure_session,
    _session_tools,
    _sse_heartbeat_interval,
    _stream_response,
    handle_invoke,
)
from responses_design import DesignGenerationError


COMMAND = {"version": 1, "name": "Test", "variables": [], "nodes": []}


def request_for(payload):
    body = json.dumps(payload).encode()

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    request = Request({"type": "http", "method": "POST", "path": "/", "headers": []}, receive)
    request.state.invocation_id = "invocation-1"
    return request


class DirectDesignTests(unittest.TestCase):
    def test_heartbeat_environment_requires_positive_number(self):
        for value, expected in (("11.5", 11.5), ("invalid", 10), ("0", 10)):
            with self.subTest(value=value), patch.dict(
                os.environ, {"SSE_HEARTBEAT_INTERVAL": value}
            ):
                self.assertEqual(expected, _sse_heartbeat_interval())

    def test_stream_emits_heartbeat_while_session_is_busy(self):
        session = unittest.mock.Mock()
        session.send = AsyncMock()
        session.on.return_value = unittest.mock.Mock()

        async def first_event():
            stream = _stream_response("invocation-1", "Inspect this Figma file")
            try:
                return await anext(stream)
            finally:
                await stream.aclose()

        with patch("main._session", session), patch(
            "main._ensure_session", new=AsyncMock()
        ), patch("main.SSE_HEARTBEAT_INTERVAL", 0.001, create=True):
            event = asyncio.run(first_event())

        self.assertEqual(b": keepalive\n\n", event)

    def test_conversational_figma_surface_only_exposes_official_queue(self):
        self.assertEqual(
            ["queue_official_figma_job"],
            [tool.name for tool in _copilot_tools],
        )

    @patch.dict(
        os.environ,
        {"FOUNDRY_AGENT_SESSION_ID": "session-1"},
        clear=True,
    )
    def test_session_prioritizes_github_mcp_for_github_urls(self):
        client = AsyncMock()
        client.resume_session.return_value = object()

        with patch("main._session", None), patch("main._session_id", None), patch(
            "main._ensure_client",
            new=AsyncMock(return_value=client),
        ), patch("main._byok_provider", return_value=(None, None)), patch(
            "main._session_tools",
            new=AsyncMock(return_value=[]),
        ):
            asyncio.run(_ensure_session())

        system_message = client.resume_session.await_args.kwargs["system_message"]
        self.assertEqual("append", system_message["mode"])
        self.assertIn("github.com", system_message["content"])
        self.assertIn("GitHub MCP", system_message["content"])
        self.assertIn("Do not use web_fetch", system_message["content"])
        self.assertIn("get_file_contents", system_message["content"])

    def test_session_tools_include_toolbox_tools(self):
        toolbox_tool = object()
        original_tools = list(_copilot_tools)

        with patch(
            "main.create_toolbox_tools",
            new=AsyncMock(return_value=[toolbox_tool]),
        ):
            tools = asyncio.run(_session_tools())

        self.assertEqual([*original_tools, toolbox_tool], tools)
        self.assertEqual(original_tools, _copilot_tools)

    @patch.dict(
        os.environ,
        {
            "FOUNDRY_PROJECT_ENDPOINT": (
                "https://example.services.ai.azure.com/api/projects/demo"
            ),
            "AZURE_AI_MODEL_DEPLOYMENT_NAME": "gpt-5.4-mini",
        },
        clear=True,
    )
    @patch("main.ProviderConfig")
    @patch("azure.identity.DefaultAzureCredential")
    def test_byok_provider_uses_openai_endpoint(self, credential, provider_config):
        credential.return_value.get_token.return_value.token = "token"

        _, model = _byok_provider()

        provider_config.assert_called_once_with(
            type="azure",
            base_url=(
                "https://example.services.ai.azure.com/"
                "api/projects/demo/openai/v1/"
            ),
            wire_api="responses",
            bearer_token="token",
        )
        self.assertEqual("gpt-5.4-mini", model)

    def test_design_request_returns_json_response(self):
        with patch("main._generate_design", new=AsyncMock(return_value=COMMAND)):
            response = asyncio.run(handle_invoke(request_for({
                "mode": "design",
                "input": "Create a dashboard",
            })))

        self.assertEqual(200, response.status_code)
        self.assertEqual(COMMAND, json.loads(response.body))

    def test_design_request_does_not_start_copilot_client(self):
        with patch("main._ensure_client", new=AsyncMock()) as ensure_client:
            with patch(
                "main._generate_design",
                new=AsyncMock(return_value=COMMAND),
            ) as generate:
                response = asyncio.run(handle_invoke(request_for({
                    "mode": "design",
                    "input": "Create a dashboard",
                })))

        self.assertEqual(200, response.status_code)
        generate.assert_awaited_once_with("Create a dashboard")
        ensure_client.assert_not_awaited()

    def test_design_request_maps_generation_error(self):
        with patch(
            "main._generate_design",
            new=AsyncMock(
                side_effect=DesignGenerationError("private upstream detail")
            ),
        ):
            response = asyncio.run(handle_invoke(request_for({
                "mode": "design",
                "input": "Create a dashboard",
            })))

        self.assertEqual(502, response.status_code)
        self.assertEqual("generation_failed", json.loads(response.body)["error"])
        self.assertNotIn("private upstream detail", response.body.decode())

    def test_design_request_rejects_blank_input(self):
        response = asyncio.run(handle_invoke(request_for({"mode": "design", "input": ""})))

        self.assertEqual(400, response.status_code)

if __name__ == "__main__":
    unittest.main()