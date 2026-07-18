import asyncio
import json
import os
import unittest
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError

from copilot.tools import ToolInvocation

from official_figma_tool import (
    OfficialFigmaRequestError,
    _create_official_figma_job,
    _result_timeout_seconds,
    _run_official_figma_job,
    official_figma_job_tool,
)


ARGUMENTS = {
    "request": "Inspect this design",
    "figmaUrl": "https://www.figma.com/design/FILE_KEY/Example",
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


class OfficialFigmaToolTests(unittest.TestCase):
    def test_result_timeout_environment_requires_positive_integer(self):
        for value, expected in (("901", 901), ("invalid", 900), ("0", 900)):
            with self.subTest(value=value), patch.dict(
                os.environ, {"FIGMA_MCP_TIMEOUT": value}
            ):
                self.assertEqual(expected, _result_timeout_seconds())

    def test_posts_official_mcp_envelope_to_bridge(self):
        captured = {}

        def open_request(request, timeout):
            captured["request"] = request
            captured["timeout"] = timeout
            return FakeResponse({"code": "ABCD2345", "expiresAt": "soon"})

        with patch.dict(
            os.environ, {"FIGMA_BRIDGE_API_URL": "https://bridge.example"}, clear=True
        ):
            with patch("urllib.request.urlopen", open_request):
                result = _create_official_figma_job(ARGUMENTS)

        self.assertEqual("ABCD2345", result["code"])
        self.assertEqual(
            "https://bridge.example/api/figma-mcp/jobs",
            captured["request"].full_url,
        )
        self.assertEqual(
            {"kind": "official-figma-mcp", **ARGUMENTS},
            json.loads(captured["request"].data),
        )
        self.assertEqual(30, captured["timeout"])

    def test_adds_bearer_token_when_scope_is_configured(self):
        credential = unittest.mock.Mock()
        credential.get_token.return_value.token = "secret-token"

        with patch.dict(
            os.environ,
            {
                "FIGMA_BRIDGE_API_URL": "https://bridge.example",
                "FIGMA_BRIDGE_API_SCOPE": "api://bridge/.default",
            },
            clear=True,
        ):
            with patch(
                "official_figma_tool.DefaultAzureCredential", return_value=credential
            ):
                with patch(
                    "urllib.request.urlopen",
                    side_effect=lambda request, timeout: FakeResponse(
                        {"code": "ABCD2345"}
                    ),
                ) as opened:
                    _create_official_figma_job(ARGUMENTS)

        request = opened.call_args.args[0]
        self.assertEqual("Bearer secret-token", request.get_header("Authorization"))

    def test_failure_does_not_expose_response_body(self):
        error = HTTPError(
            "https://bridge.example/api/figma-mcp/jobs",
            400,
            "Bad Request",
            {},
            BytesIO(b'{"secret":"do-not-expose"}'),
        )
        invocation = ToolInvocation(arguments=ARGUMENTS)

        with patch.dict(
            os.environ, {"FIGMA_BRIDGE_API_URL": "https://bridge.example"}, clear=True
        ):
            with patch("urllib.request.urlopen", side_effect=error):
                result = asyncio.run(official_figma_job_tool.handler(invocation))

        self.assertEqual("failure", result.result_type)
        self.assertNotIn("do-not-expose", result.error or "")

    def test_offline_companion_returns_actionable_error(self):
        error = HTTPError(
            "https://bridge.example/api/figma-mcp/jobs",
            503,
            "Service Unavailable",
            {},
            BytesIO(b'{"secret":"do-not-expose"}'),
        )

        with patch.dict(
            os.environ, {"FIGMA_BRIDGE_API_URL": "https://bridge.example"}, clear=True
        ):
            with patch("urllib.request.urlopen", side_effect=error):
                with self.assertRaisesRegex(
                    OfficialFigmaRequestError,
                    "Local Figma companion is offline. Start it and retry.",
                ):
                    _create_official_figma_job(ARGUMENTS)

    def test_polling_failure_does_not_expose_response_body(self):
        error = HTTPError(
            "https://bridge.example/api/figma-mcp/jobs/ABCD2345",
            500,
            "Server Error",
            {},
            BytesIO(b'{"secret":"do-not-expose"}'),
        )
        invocation = ToolInvocation(arguments=ARGUMENTS)

        with patch.dict(
            os.environ,
            {"FIGMA_BRIDGE_API_URL": "https://bridge.example"},
            clear=True,
        ):
            with patch(
                "urllib.request.urlopen",
                side_effect=[FakeResponse({"code": "ABCD2345"}), error],
            ):
                result = asyncio.run(official_figma_job_tool.handler(invocation))

        self.assertEqual("failure", result.result_type)
        self.assertEqual("Bridge returned HTTP 500", result.error)
        self.assertNotIn("do-not-expose", result.error or "")

    def test_run_waits_for_completed_official_figma_output(self):
        responses = iter(
            [
                FakeResponse({"code": "ABCD2345", "expiresAt": "soon"}),
                FakeResponse({"status": "pending"}),
                FakeResponse({"status": "running"}),
                FakeResponse(
                    {
                        "status": "completed",
                        "result": {
                            "status": "completed",
                            "output": "Frame 1:2 is a dashboard",
                        },
                    }
                ),
            ]
        )

        with patch.dict(
            os.environ,
            {"FIGMA_BRIDGE_API_URL": "https://bridge.example"},
            clear=True,
        ):
            with patch(
                "urllib.request.urlopen",
                side_effect=lambda request, timeout: next(responses),
            ):
                with patch("official_figma_tool.time.sleep") as sleep:
                    output = _run_official_figma_job(ARGUMENTS)

        self.assertEqual("Frame 1:2 is a dashboard", output)
        self.assertEqual(2, sleep.call_count)

    def test_run_returns_sanitized_completed_failure(self):
        responses = iter(
            [
                FakeResponse({"code": "ABCD2345"}),
                FakeResponse(
                    {
                        "status": "completed",
                        "result": {
                            "status": "failed",
                            "error": "Official Figma request failed",
                        },
                    }
                ),
            ]
        )

        with patch.dict(
            os.environ,
            {"FIGMA_BRIDGE_API_URL": "https://bridge.example"},
            clear=True,
        ):
            with patch(
                "urllib.request.urlopen",
                side_effect=lambda request, timeout: next(responses),
            ):
                with self.assertRaisesRegex(
                    OfficialFigmaRequestError,
                    "Official Figma request failed",
                ):
                    _run_official_figma_job(ARGUMENTS)

    def test_run_times_out_after_900_seconds(self):
        with patch.dict(
            os.environ,
            {"FIGMA_BRIDGE_API_URL": "https://bridge.example"},
            clear=True,
        ):
            with patch(
                "urllib.request.urlopen",
                return_value=FakeResponse({"code": "ABCD2345"}),
            ):
                with patch(
                    "official_figma_tool.time.monotonic",
                    side_effect=[0, 900],
                ):
                    with self.assertRaisesRegex(
                        OfficialFigmaRequestError,
                        "did not complete within 900 seconds",
                    ):
                        _run_official_figma_job(ARGUMENTS)

    def test_tool_returns_completed_output_in_same_invocation(self):
        invocation = ToolInvocation(arguments=ARGUMENTS)

        with patch(
            "official_figma_tool._run_official_figma_job",
            return_value="Frame 1:2 is a dashboard",
        ):
            result = asyncio.run(official_figma_job_tool.handler(invocation))

        self.assertEqual("Frame 1:2 is a dashboard", result.text_result_for_llm)
        self.assertIsNone(result.error)


if __name__ == "__main__":
    unittest.main()