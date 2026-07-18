import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from responses_design import (
    DesignGenerationError,
    ResponsesDesignGenerator,
    _design_generation_timeout,
    openai_base_url,
)


COMMAND = {
    "version": 1,
    "name": "Test",
    "variables": [],
    "nodes": [{"type": "FRAME", "name": "Root"}],
}


class TimeoutConfigurationTests(unittest.TestCase):
    def test_design_timeout_environment_requires_positive_number(self):
        for value, expected in (("901.5", 901.5), ("invalid", 900), ("0", 900)):
            with self.subTest(value=value), patch.dict(
                os.environ, {"DESIGN_GENERATION_TIMEOUT": value}
            ):
                self.assertEqual(expected, _design_generation_timeout())


class FakeResponses:
    def __init__(self, *results):
        self.results = list(results)
        self.requests = []

    async def create(self, **request):
        self.requests.append(request)
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class FakeClient:
    def __init__(self, *results):
        self.responses = FakeResponses(*results)


def function_response(arguments=COMMAND, response_id="resp-1"):
    return SimpleNamespace(
        id=response_id,
        output=[SimpleNamespace(
            type="function_call",
            name="create_figma_design_direct",
            arguments=json.dumps(arguments),
        )],
    )


class ResponsesDesignTests(unittest.IsolatedAsyncioTestCase):
    def test_normalizes_project_endpoint(self):
        expected = (
            "https://example.services.ai.azure.com/"
            "api/projects/demo/openai/v1/"
        )
        self.assertEqual(
            expected,
            openai_base_url(
                "https://example.services.ai.azure.com/api/projects/demo"
            ),
        )
        self.assertEqual(expected, openai_base_url(expected))

    async def test_forces_one_design_function_and_returns_command(self):
        client = FakeClient(function_response())
        generator = ResponsesDesignGenerator(client, "gpt-5.4-mini")

        result = await generator.generate("Create a dashboard")

        self.assertEqual(COMMAND, result)
        request = client.responses.requests[0]
        self.assertEqual("gpt-5.4-mini", request["model"])
        self.assertEqual(
            {"type": "function", "name": "create_figma_design_direct"},
            request["tool_choice"],
        )
        self.assertFalse(request["parallel_tool_calls"])
        self.assertFalse(request["store"])
        self.assertEqual("Create a dashboard", request["input"])
        self.assertEqual(1, len(request["tools"]))
        self.assertIn("component definitions as top-level nodes", request["instructions"])
        self.assertIn("INSTANCE", request["instructions"])
        self.assertIn("root FRAME", request["instructions"])
        self.assertIn("must be referenced", request["instructions"])

    async def test_retries_invalid_command_once(self):
        client = FakeClient(
            function_response({"version": 1}),
            function_response(COMMAND, "resp-2"),
        )
        generator = ResponsesDesignGenerator(client, "gpt-5.4-mini")

        result = await generator.generate("Create a dashboard")

        self.assertEqual(COMMAND, result)
        self.assertEqual(2, len(client.responses.requests))

    async def test_retries_empty_design_once(self):
        empty_command = {**COMMAND, "nodes": []}
        client = FakeClient(
            function_response(empty_command),
            function_response(COMMAND, "resp-2"),
        )
        generator = ResponsesDesignGenerator(client, "gpt-5.4-mini")

        result = await generator.generate("Create a dashboard")

        self.assertEqual(COMMAND, result)
        self.assertEqual(2, len(client.responses.requests))

    async def test_retries_standalone_components_without_a_composed_screen(self):
        standalone = {
            "version": 1,
            "name": "Standalone components",
            "variables": [],
            "nodes": [
                {"type": "COMPONENT", "ref": "card", "name": "Card"},
                {"type": "COMPONENT", "ref": "button", "name": "Button"},
            ],
        }
        composed = {
            **standalone,
            "nodes": [
                *standalone["nodes"],
                {
                    "type": "FRAME",
                    "name": "Screen",
                    "children": [
                        {"type": "INSTANCE", "componentRef": "card"},
                        {"type": "INSTANCE", "componentRef": "button"},
                    ],
                },
            ],
        }
        client = FakeClient(
            function_response(standalone),
            function_response(composed, "resp-2"),
        )
        generator = ResponsesDesignGenerator(client, "gpt-5.4-mini")

        result = await generator.generate("Create a dashboard")

        self.assertEqual(composed, result)
        self.assertEqual(2, len(client.responses.requests))

    async def test_accepts_components_used_transitively_by_a_screen(self):
        command = {
            "version": 1,
            "name": "Nested components",
            "variables": [],
            "nodes": [
                {"type": "COMPONENT", "ref": "icon", "name": "Icon"},
                {
                    "type": "COMPONENT",
                    "ref": "card",
                    "name": "Card",
                    "children": [
                        {"type": "INSTANCE", "componentRef": "icon"},
                    ],
                },
                {
                    "type": "FRAME",
                    "name": "Screen",
                    "children": [
                        {"type": "INSTANCE", "componentRef": "card"},
                    ],
                },
            ],
        }
        client = FakeClient(function_response(command))
        generator = ResponsesDesignGenerator(client, "gpt-5.4-mini")

        self.assertEqual(command, await generator.generate("Create a dashboard"))
        self.assertEqual(1, len(client.responses.requests))

    async def test_retries_retryable_api_failure_once(self):
        class RetryableFailure(Exception):
            pass

        client = FakeClient(RetryableFailure(), function_response())
        generator = ResponsesDesignGenerator(
            client,
            "gpt-5.4-mini",
            is_retryable=lambda error: isinstance(error, RetryableFailure),
        )

        self.assertEqual(
            COMMAND,
            await generator.generate("Create a dashboard"),
        )
        self.assertEqual(2, len(client.responses.requests))

    async def test_maps_terminal_api_failure_without_retry(self):
        class TerminalFailure(Exception):
            pass

        client = FakeClient(TerminalFailure("secret upstream detail"))
        generator = ResponsesDesignGenerator(
            client,
            "gpt-5.4-mini",
            is_retryable=lambda error: False,
        )

        with self.assertRaisesRegex(
            DesignGenerationError,
            "Direct design generation failed",
        ) as raised:
            await generator.generate("Create a dashboard")

        self.assertIsInstance(raised.exception.__cause__, TerminalFailure)
        self.assertEqual(1, len(client.responses.requests))

    async def test_logs_response_id_without_prompt(self):
        client = FakeClient(function_response())
        generator = ResponsesDesignGenerator(client, "gpt-5.4-mini")

        with self.assertLogs("responses_design", level="INFO") as logs:
            await generator.generate("Private dashboard request")

        output = "\n".join(logs.output)
        self.assertIn("response_id=resp-1", output)
        self.assertIn("attempt=1", output)
        self.assertIn("total_ms=", output)
        self.assertNotIn("Private dashboard request", output)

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
    @patch("responses_design.AsyncOpenAI")
    @patch("responses_design.get_bearer_token_provider")
    @patch("responses_design.AsyncDefaultAzureCredential")
    def test_builds_lazy_authenticated_generator(
        self,
        credential,
        token_provider,
        openai_client,
    ):
        import responses_design

        responses_design._generator = None
        token_provider.return_value = object()

        generator = responses_design.get_design_generator()

        token_provider.assert_called_once_with(
            credential.return_value,
            "https://ai.azure.com/.default",
        )
        openai_client.assert_called_once_with(
            base_url=(
                "https://example.services.ai.azure.com/"
                "api/projects/demo/openai/v1/"
            ),
            api_key=token_provider.return_value,
            timeout=900,
            max_retries=0,
        )
        self.assertEqual("gpt-5.4-mini", generator.model)
        responses_design._generator = None


if __name__ == "__main__":
    unittest.main()