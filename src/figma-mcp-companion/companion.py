import argparse
import asyncio
import json
import os
import subprocess
import sys
import urllib.request
from urllib.error import HTTPError, URLError

FIGMA_MCP_SERVER = "OfficialFigma"


class CompanionError(Exception):
    pass


def _access_token(scope: str) -> str:
    try:
        completed = subprocess.run(
            [
                "az",
                "account",
                "get-access-token",
                "--scope",
                scope,
                "--output",
                "json",
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        payload = json.loads(completed.stdout) if completed.returncode == 0 else {}
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as error:
        raise CompanionError("Could not acquire the bridge access token") from error
    token = payload.get("accessToken")
    if not isinstance(token, str) or not token:
        raise CompanionError("Could not acquire the bridge access token")
    return token


def _headers(scope: str | None, content_type: bool = False) -> dict[str, str]:
    headers = {"Accept": "application/json"}
    if content_type:
        headers["Content-Type"] = "application/json"
    if scope:
        headers["Authorization"] = f"Bearer {_access_token(scope)}"
    return headers


def claim_next(base_url: str, scope: str | None = None) -> dict | None:
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}/api/figma-mcp/jobs/next",
        headers=_headers(scope),
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            if response.status == 204:
                return None
            payload = json.loads(response.read())
    except HTTPError as error:
        if error.code == 204:
            return None
        raise CompanionError(f"Bridge returned HTTP {error.code}") from error
    except (URLError, TimeoutError, json.JSONDecodeError) as error:
        raise CompanionError("Could not claim a bridge job") from error
    if not isinstance(payload, dict):
        raise CompanionError("Bridge returned an invalid claim")
    return payload


def heartbeat(base_url: str, scope: str | None = None) -> None:
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}/api/figma-mcp/companion",
        data=b"",
        headers=_headers(scope),
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            if response.status != 200:
                raise CompanionError(
                    f"Bridge heartbeat returned HTTP {response.status}"
                )
    except HTTPError as error:
        raise CompanionError(f"Bridge heartbeat returned HTTP {error.code}") from error
    except (URLError, TimeoutError) as error:
        raise CompanionError("Could not heartbeat the bridge") from error


def complete_job(
    base_url: str,
    code: str,
    claim_token: str,
    result: dict,
    scope: str | None = None,
) -> None:
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}/api/jobs/{code}/complete",
        data=json.dumps(
            {"claimToken": claim_token, "result": result}, separators=(",", ":")
        ).encode(),
        headers=_headers(scope, content_type=True),
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            if response.status != 200:
                raise CompanionError(
                    f"Bridge completion returned HTTP {response.status}"
                )
    except HTTPError as error:
        raise CompanionError(f"Bridge completion returned HTTP {error.code}") from error
    except (URLError, TimeoutError) as error:
        raise CompanionError("Could not complete the bridge job") from error


def _validate_command(command: dict) -> str | None:
    if command.get("kind") != "official-figma-mcp":
        return "Unsupported job kind"
    request = command.get("request")
    if not isinstance(request, str) or not request.strip():
        return "Job request is missing"
    figma_url = command.get("figmaUrl")
    if not isinstance(figma_url, str) or not figma_url.strip():
        return "Figma URL is missing"
    return None


def _job_prompt(command: dict) -> str:
    return (
        "Use only the official Figma MCP tools to perform the requested operation. "
        "Target exactly the supplied existing Figma URL. Do not create a new file or "
        "modify another file. Inspect the existing file and design system before "
        "writing. Return a concise factual result.\n\n"
        f"Figma URL: {command['figmaUrl'].strip()}\n"
        f"Request: {command['request'].strip()}"
    )


def _operation_timeout() -> int:
    try:
        timeout = int(os.environ.get("FIGMA_MCP_TIMEOUT", "900"))
        return timeout if timeout > 0 else 900
    except ValueError:
        return 900


class CopilotRuntime:
    def __init__(
        self,
        copilot_bin: str = "copilot",
        timeout: int = 900,
        max_ai_credits: int = 30,
        runner=subprocess.run,
    ):
        self.copilot_bin = copilot_bin
        self.timeout = timeout
        self.max_ai_credits = max_ai_credits
        self._runner = runner

    def _command(self, prompt: str) -> list[str]:
        return [
            self.copilot_bin,
            "--disable-builtin-mcps",
            f"--available-tools={FIGMA_MCP_SERVER}",
            f"--allow-tool={FIGMA_MCP_SERVER}",
            "--no-custom-instructions",
            "--no-ask-user",
            "--no-remote",
            "--no-remote-export",
            f"--max-ai-credits={self.max_ai_credits}",
            "--output-format=json",
            "--no-color",
            "-p",
            prompt,
        ]

    async def _execute(self, prompt: str) -> dict:
        try:
            completed = await asyncio.to_thread(
                self._runner,
                self._command(prompt),
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {"status": "failed", "error": "Copilot timed out"}
        except OSError:
            return {"status": "failed", "error": "Copilot could not be started"}
        if completed.returncode != 0:
            return {
                "status": "failed",
                "error": f"Copilot exited with code {completed.returncode}",
            }
        try:
            events = [
                json.loads(line)
                for line in completed.stdout.splitlines()
                if line.strip()
            ]
        except (AttributeError, TypeError, json.JSONDecodeError):
            return {"status": "failed", "error": "Copilot returned invalid JSON"}

        outputs = [
            event.get("data", {}).get("content")
            for event in events
            if event.get("type") == "assistant.message"
            and event.get("data", {}).get("phase") == "final_answer"
        ]
        output = next(
            (
                value.strip()
                for value in reversed(outputs)
                if isinstance(value, str) and value.strip()
            ),
            None,
        )
        if output is None:
            return {"status": "failed", "error": "Copilot returned no result"}

        figma_statuses = [
            server.get("status")
            for event in events
            if event.get("type") == "session.mcp_servers_loaded"
            for server in event.get("data", {}).get("servers", [])
            if server.get("name") == FIGMA_MCP_SERVER
        ]
        if not figma_statuses or figma_statuses[-1] != "connected":
            return {
                "status": "failed",
                "error": "Official Figma MCP is not connected",
            }
        return {"status": "completed", "output": output[-4000:]}

    async def start(self) -> None:
        result = await self._execute(
            "Use only the configured official Figma MCP whoami tool to verify the "
            "current Figma identity. Do not modify any Figma file. Return a concise "
            "factual result."
        )
        if result.get("status") != "completed":
            raise CompanionError(
                "Copilot CLI or Figma MCP preflight failed. Ensure Copilot CLI can "
                "run a prompt and `OfficialFigma` is configured. Start `copilot` "
                "and invoke `OfficialFigma` whoami to authenticate before restarting "
                "the companion."
            )

    async def run(self, command: dict) -> dict:
        validation_error = _validate_command(command)
        if validation_error:
            return {"status": "failed", "error": validation_error}
        return await self._execute(_job_prompt(command))

    async def close(self) -> None:
        return None


async def process_once(
    base_url: str,
    runtime: CopilotRuntime,
    scope: str | None = None,
) -> dict | None:
    job = claim_next(base_url, scope)
    if job is None:
        return None

    code = job.get("code")
    claim_token = job.get("claimToken")
    command = job.get("command")
    if not all(isinstance(value, str) and value for value in (code, claim_token)):
        raise CompanionError("Bridge returned an invalid claim")
    if not isinstance(command, dict):
        raise CompanionError("Bridge returned an invalid command")

    result = await runtime.run(command)
    if result.get("status") == "failed":
        result["error"] = str(result.get("error", "Figma operation failed"))[-500:]
    complete_job(base_url, code, claim_token, result, scope)
    return {"code": code, **result}


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run official Figma MCP jobs through local GitHub Copilot CLI."
    )
    parser.add_argument(
        "--bridge-url", default=os.environ.get("FIGMA_BRIDGE_API_URL")
    )
    parser.add_argument(
        "--bridge-scope", default=os.environ.get("FIGMA_BRIDGE_API_SCOPE")
    )
    parser.add_argument(
        "--copilot-bin", default=os.environ.get("COPILOT_BIN", "copilot")
    )
    parser.add_argument("--interval", type=float, default=2.0)
    parser.add_argument(
        "--timeout", type=int, default=_operation_timeout()
    )
    parser.add_argument(
        "--max-ai-credits",
        type=int,
        default=int(os.environ.get("FIGMA_MCP_MAX_AI_CREDITS", "30")),
    )
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)

    if not args.bridge_url:
        parser.error("--bridge-url or FIGMA_BRIDGE_API_URL is required")
    if args.interval <= 0:
        parser.error("--interval must be greater than zero")
    if args.timeout <= 0:
        parser.error("--timeout must be greater than zero")
    if args.max_ai_credits < 30:
        parser.error("--max-ai-credits must be at least 30")

    runtime = CopilotRuntime(
        copilot_bin=args.copilot_bin,
        timeout=args.timeout,
        max_ai_credits=args.max_ai_credits,
    )
    try:
        try:
            await runtime.start()
        except CompanionError as error:
            print(f"Companion error: {error}", file=sys.stderr, flush=True)
            return 1
        ready = False
        while True:
            try:
                heartbeat(args.bridge_url, args.bridge_scope)
                if not ready:
                    print("Companion ready", flush=True)
                    ready = True
                result = await process_once(
                    args.bridge_url, runtime, args.bridge_scope
                )
                if result:
                    status = result.get("status", "unknown")
                    detail = result.get("output") or result.get("error") or "No details"
                    print(
                        f"Job {result['code']} {status}: {str(detail)[:500]}",
                        flush=True,
                    )
            except CompanionError as error:
                print(f"Companion error: {error}", file=sys.stderr, flush=True)
                if args.once:
                    return 1
            if args.once:
                return 0
            await asyncio.sleep(args.interval)
    finally:
        await runtime.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))