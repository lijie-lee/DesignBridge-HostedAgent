import json
import os
import unittest
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError

from bridge.agent_client import AgentRequestError, generate_design


COMMAND = {
    "version": 1,
    "name": "Test",
    "variables": [],
    "nodes": [{"type": "TEXT", "content": "Test"}],
}


class FakeResponse:
    def __init__(self, body):
        self.body = json.dumps(body).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.body


class AgentClientTests(unittest.TestCase):
    def test_requires_endpoint(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(AgentRequestError, "not configured"):
                generate_design("Create a dashboard")

    def test_posts_authenticated_design_request(self):
        credential = unittest.mock.Mock()
        credential.get_token.return_value.token = "secret-token"
        captured = {}

        def open_request(request, timeout):
            captured["request"] = request
            captured["timeout"] = timeout
            return FakeResponse(COMMAND)

        with patch.dict(os.environ, {"FIGMA_AGENT_ENDPOINT": "https://agent.example/invoke"}, clear=True):
            with patch("bridge.agent_client.DefaultAzureCredential", return_value=credential):
                with patch("urllib.request.urlopen", open_request):
                    result = generate_design("Create a dashboard")

        self.assertEqual(COMMAND, result)
        credential.get_token.assert_called_once_with("https://ai.azure.com/.default")
        self.assertEqual("Bearer secret-token", captured["request"].get_header("Authorization"))
        self.assertEqual(
            {"input": "Create a dashboard", "mode": "design"},
            json.loads(captured["request"].data),
        )
        self.assertEqual(900, captured["timeout"])

    def test_rejects_invalid_command(self):
        credential = unittest.mock.Mock()
        credential.get_token.return_value.token = "secret-token"

        with patch.dict(os.environ, {"FIGMA_AGENT_ENDPOINT": "https://agent.example/invoke"}, clear=True):
            with patch("bridge.agent_client.DefaultAzureCredential", return_value=credential):
                with patch("urllib.request.urlopen", return_value=FakeResponse({"version": 1})):
                    with self.assertRaisesRegex(AgentRequestError, "invalid design command"):
                        generate_design("Create a dashboard")

    def test_agent_timeout_uses_positive_environment_override(self):
        credential = unittest.mock.Mock()
        credential.get_token.return_value.token = "secret-token"

        with patch.dict(
            os.environ,
            {
                "FIGMA_AGENT_ENDPOINT": "https://agent.example/invoke",
                "FIGMA_AGENT_TIMEOUT": "901",
            },
            clear=True,
        ):
            with patch(
                "bridge.agent_client.DefaultAzureCredential",
                return_value=credential,
            ), patch("urllib.request.urlopen", return_value=FakeResponse(COMMAND)) as opened:
                generate_design("Create a dashboard")

        self.assertEqual(901, opened.call_args.kwargs["timeout"])

    def test_invalid_agent_timeout_uses_default(self):
        credential = unittest.mock.Mock()
        credential.get_token.return_value.token = "secret-token"

        with patch.dict(
            os.environ,
            {
                "FIGMA_AGENT_ENDPOINT": "https://agent.example/invoke",
                "FIGMA_AGENT_TIMEOUT": "invalid",
            },
            clear=True,
        ):
            with patch(
                "bridge.agent_client.DefaultAzureCredential",
                return_value=credential,
            ), patch("urllib.request.urlopen", return_value=FakeResponse(COMMAND)) as opened:
                generate_design("Create a dashboard")

        self.assertEqual(900, opened.call_args.kwargs["timeout"])

    def test_transport_failure_does_not_expose_response_body(self):
        credential = unittest.mock.Mock()
        credential.get_token.return_value.token = "secret-token"
        upstream = HTTPError(
            "https://agent.example/invoke",
            500,
            "Server Error",
            {},
            BytesIO(b'{"secret":"do-not-expose"}'),
        )

        with patch.dict(os.environ, {"FIGMA_AGENT_ENDPOINT": "https://agent.example/invoke"}, clear=True):
            with patch("bridge.agent_client.DefaultAzureCredential", return_value=credential):
                with patch("urllib.request.urlopen", side_effect=upstream):
                    with self.assertRaises(AgentRequestError) as raised:
                        generate_design("Create a dashboard")

        self.assertNotIn("do-not-expose", str(raised.exception))


if __name__ == "__main__":
    unittest.main()