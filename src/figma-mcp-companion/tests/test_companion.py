import json
import os
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from companion import CompanionError, CopilotRuntime, main as companion_main, process_once


JOB = {
    "code": "ABCD2345",
    "claimToken": "claim-token",
    "command": {
        "kind": "official-figma-mcp",
        "request": "Inspect this design",
        "figmaUrl": "https://www.figma.com/design/FILE_KEY/Example",
    },
}


class CompanionTests(unittest.IsolatedAsyncioTestCase):
    async def test_main_completes_preflight_before_claiming_queue_job(self):
        events = []
        runtime = SimpleNamespace(
            start=AsyncMock(side_effect=lambda: events.append("start")),
            close=AsyncMock(side_effect=lambda: events.append("close")),
        )
        with patch.dict(os.environ, {}, clear=True), patch(
            "companion.CopilotRuntime", return_value=runtime
        ) as runtime_class:
            with patch(
                "companion.heartbeat", side_effect=lambda *_args: events.append("heartbeat")
            ) as heartbeat:
                with patch(
                    "companion.process_once",
                    AsyncMock(side_effect=lambda *_args: events.append("process")),
                ) as process:
                    exit_code = await companion_main(
                        ["--bridge-url", "https://bridge.example", "--once"]
                    )

        self.assertEqual(0, exit_code)
        runtime.start.assert_awaited_once()
        self.assertEqual(900, runtime_class.call_args.kwargs["timeout"])
        heartbeat.assert_called_once_with("https://bridge.example", None)
        process.assert_awaited_once_with("https://bridge.example", runtime, None)
        runtime.close.assert_awaited_once()
        self.assertEqual(["start", "heartbeat", "process", "close"], events)

    async def test_main_invalid_timeout_environment_uses_default(self):
        runtime = SimpleNamespace(start=AsyncMock(), close=AsyncMock())

        with patch.dict(
            os.environ, {"FIGMA_MCP_TIMEOUT": "invalid"}, clear=True
        ), patch("companion.CopilotRuntime", return_value=runtime) as runtime_class:
            with patch("companion.heartbeat"), patch(
                "companion.process_once", new=AsyncMock(return_value=None)
            ):
                exit_code = await companion_main(
                    ["--bridge-url", "https://bridge.example", "--once"]
                )

        self.assertEqual(0, exit_code)
        self.assertEqual(900, runtime_class.call_args.kwargs["timeout"])

    async def test_main_reports_preflight_failure_without_claiming_job(self):
        runtime = SimpleNamespace(
            start=AsyncMock(side_effect=CompanionError("preflight failed")),
            close=AsyncMock(),
        )
        with patch("companion.CopilotRuntime", return_value=runtime):
            with patch("companion.process_once", AsyncMock()) as process:
                with patch("sys.stderr"):
                    exit_code = await companion_main(
                        ["--bridge-url", "https://bridge.example", "--once"]
                    )

        self.assertEqual(1, exit_code)
        process.assert_not_awaited()
        runtime.close.assert_awaited_once()

    async def test_empty_queue_does_not_invoke_runtime(self):
        runtime = SimpleNamespace(run=AsyncMock())
        with patch("companion.claim_next", return_value=None):
            processed = await process_once("https://bridge.example", runtime)

        self.assertIsNone(processed)
        runtime.run.assert_not_awaited()

    async def test_successful_job_is_completed(self):
        runtime = SimpleNamespace(
            run=AsyncMock(
                return_value={"status": "completed", "output": "Updated node 1:2"}
            )
        )
        with patch("companion.claim_next", return_value=JOB):
            with patch("companion.complete_job") as complete:
                processed = await process_once("https://bridge.example", runtime)

        self.assertEqual(
            {"code": "ABCD2345", "status": "completed", "output": "Updated node 1:2"},
            processed,
        )
        complete.assert_called_once_with(
            "https://bridge.example",
            "ABCD2345",
            "claim-token",
            {"status": "completed", "output": "Updated node 1:2"},
            None,
        )

    async def test_failed_copilot_job_completes_with_bounded_error(self):
        long_error = "x" * 2000
        runtime = SimpleNamespace(
            run=AsyncMock(return_value={"status": "failed", "error": long_error})
        )
        with patch("companion.claim_next", return_value=JOB):
            with patch("companion.complete_job") as complete:
                processed = await process_once("https://bridge.example", runtime)

        result = complete.call_args.args[3]
        self.assertEqual("failed", result["status"])
        self.assertLessEqual(len(result["error"]), 500)
        self.assertEqual("ABCD2345", processed["code"])
        self.assertEqual("failed", processed["status"])


class CopilotRuntimeTests(unittest.IsolatedAsyncioTestCase):
    def completed(self, output="Updated node 1:2", returncode=0):
        stdout = "\n".join(
            json.dumps(event, separators=(",", ":"))
            for event in (
                {
                    "type": "session.mcp_servers_loaded",
                    "data": {
                        "servers": [
                            {"name": "OfficialFigma", "status": "connected"}
                        ]
                    },
                },
                {
                    "type": "assistant.message",
                    "data": {"phase": "final_answer", "content": output},
                },
                {"type": "result", "exitCode": returncode},
            )
        )
        return subprocess.CompletedProcess([], returncode, stdout, "")

    async def test_run_uses_only_restricted_figma_mcp(self):
        runner = Mock(return_value=self.completed())
        runtime = CopilotRuntime(
            copilot_bin="/usr/local/bin/copilot",
            timeout=123,
            max_ai_credits=30,
            runner=runner,
        )

        result = await runtime.run(JOB["command"])

        self.assertEqual(
            {"status": "completed", "output": "Updated node 1:2"}, result
        )
        command = runner.call_args.args[0]
        self.assertEqual("/usr/local/bin/copilot", command[0])
        self.assertIn("-p", command)
        self.assertIn("--disable-builtin-mcps", command)
        self.assertIn("--available-tools=OfficialFigma", command)
        self.assertIn("--allow-tool=OfficialFigma", command)
        self.assertIn("--no-custom-instructions", command)
        self.assertIn("--no-ask-user", command)
        self.assertIn("--no-remote", command)
        self.assertIn("--no-remote-export", command)
        self.assertIn("--max-ai-credits=30", command)
        self.assertIn("--output-format=json", command)
        self.assertNotIn("--allow-all", command)
        runner.assert_called_once_with(
            command,
            capture_output=True,
            text=True,
            timeout=123,
            check=False,
        )

    async def test_run_extracts_and_bounds_result(self):
        runner = Mock(return_value=self.completed("x" * 5000))

        result = await CopilotRuntime(runner=runner).run(JOB["command"])

        self.assertEqual("completed", result["status"])
        self.assertEqual(4000, len(result["output"]))

    async def test_run_rejects_malformed_json(self):
        completed = subprocess.CompletedProcess([], 0, "not json", "")
        runtime = CopilotRuntime(runner=Mock(return_value=completed))

        result = await runtime.run(JOB["command"])

        self.assertEqual(
            {"status": "failed", "error": "Copilot returned invalid JSON"}, result
        )

    async def test_run_rejects_missing_result(self):
        completed = subprocess.CompletedProcess([], 0, '{"type":"result","exitCode":0}', "")
        runtime = CopilotRuntime(runner=Mock(return_value=completed))

        result = await runtime.run(JOB["command"])

        self.assertEqual(
            {"status": "failed", "error": "Copilot returned no result"}, result
        )

    async def test_run_rejects_disconnected_figma_server(self):
        stdout = "\n".join(
            (
                '{"type":"session.mcp_servers_loaded","data":{"servers":['
                '{"name":"OfficialFigma","status":"failed"}]}}',
                '{"type":"assistant.message","data":{"phase":"final_answer",'
                '"content":"Could not connect"}}',
            )
        )
        completed = subprocess.CompletedProcess([], 0, stdout, "")
        runtime = CopilotRuntime(runner=Mock(return_value=completed))

        result = await runtime.run(JOB["command"])

        self.assertEqual(
            {"status": "failed", "error": "Official Figma MCP is not connected"},
            result,
        )

    async def test_run_rejects_nonzero_exit(self):
        runtime = CopilotRuntime(runner=Mock(return_value=self.completed(returncode=1)))

        result = await runtime.run(JOB["command"])

        self.assertEqual(
            {"status": "failed", "error": "Copilot exited with code 1"}, result
        )

    async def test_run_handles_timeout(self):
        runtime = CopilotRuntime(
            runner=Mock(side_effect=subprocess.TimeoutExpired("copilot", 300))
        )

        result = await runtime.run(JOB["command"])

        self.assertEqual({"status": "failed", "error": "Copilot timed out"}, result)

    async def test_start_requires_authenticated_figma_mcp(self):
        failures = (
            FileNotFoundError("copilot"),
            self.completed("", returncode=1),
            subprocess.CompletedProcess([], 0, "not json", ""),
        )
        for failure in failures:
            with self.subTest(failure=failure):
                runner = Mock(
                    side_effect=failure
                    if isinstance(failure, Exception)
                    else None,
                    return_value=None
                    if isinstance(failure, Exception)
                    else failure,
                )
                runtime = CopilotRuntime(runner=runner)

                with self.assertRaisesRegex(
                    CompanionError, r"Copilot CLI.*OfficialFigma"
                ):
                    await runtime.start()

                if runner.call_args:
                    prompt = runner.call_args.args[0][-1]
                    self.assertIn("whoami", prompt)
                    self.assertIn("Do not modify", prompt)


if __name__ == "__main__":
    unittest.main()