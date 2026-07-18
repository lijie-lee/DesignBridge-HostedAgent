import asyncio
import json
import os
import time
import urllib.request
from urllib.error import HTTPError, URLError

from azure.identity import DefaultAzureCredential
from copilot.tools import Tool, ToolInvocation, ToolResult


PARAMETERS = {
    "type": "object",
    "properties": {
        "request": {
            "type": "string",
            "minLength": 1,
            "description": "The Figma operation to perform.",
        },
        "figmaUrl": {
            "type": "string",
            "minLength": 1,
            "description": "The target Figma Design, FigJam, Slides, or Make URL.",
        },
    },
    "required": ["request", "figmaUrl"],
    "additionalProperties": False,
}


class OfficialFigmaRequestError(Exception):
    pass


def _result_timeout_seconds() -> int:
    try:
        timeout = int(os.environ.get("FIGMA_MCP_TIMEOUT", "900"))
        return timeout if timeout > 0 else 900
    except ValueError:
        return 900


POLL_INTERVAL_SECONDS = 2
RESULT_TIMEOUT_SECONDS = _result_timeout_seconds()
MAX_ERROR_LENGTH = 500


def _bridge_config() -> tuple[str, dict[str, str]]:
    base_url = os.environ.get("FIGMA_BRIDGE_API_URL", "").rstrip("/")
    if not base_url:
        raise OfficialFigmaRequestError("FIGMA_BRIDGE_API_URL is not configured")
    headers = {"Content-Type": "application/json"}
    scope = os.environ.get("FIGMA_BRIDGE_API_SCOPE")
    if scope:
        token = DefaultAzureCredential().get_token(scope).token
        headers["Authorization"] = f"Bearer {token}"
    return base_url, headers


def _open_json(request: urllib.request.Request) -> dict:
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            result = json.loads(response.read())
    except HTTPError as error:
        if error.code == 503:
            raise OfficialFigmaRequestError(
                "Local Figma companion is offline. Start it and retry."
            ) from error
        raise OfficialFigmaRequestError(
            f"Bridge returned HTTP {error.code}"
        ) from error
    except (URLError, TimeoutError, json.JSONDecodeError) as error:
        raise OfficialFigmaRequestError("Bridge request failed") from error
    if not isinstance(result, dict):
        raise OfficialFigmaRequestError("Bridge returned an invalid response")
    return result


def _create_official_figma_job(
    arguments: dict,
    base_url: str | None = None,
    headers: dict[str, str] | None = None,
) -> dict:
    if base_url is None or headers is None:
        base_url, headers = _bridge_config()

    command = {
        "kind": "official-figma-mcp",
        "request": arguments["request"],
        "figmaUrl": arguments["figmaUrl"],
    }
    request = urllib.request.Request(
        f"{base_url}/api/figma-mcp/jobs",
        data=json.dumps(command, separators=(",", ":")).encode(),
        headers=headers,
        method="POST",
    )
    result = _open_json(request)
    if not isinstance(result.get("code"), str):
        raise OfficialFigmaRequestError("Bridge returned an invalid response")
    return result


def _run_official_figma_job(arguments: dict) -> str:
    base_url, headers = _bridge_config()
    created = _create_official_figma_job(arguments, base_url, headers)
    deadline = time.monotonic() + RESULT_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        request = urllib.request.Request(
            f"{base_url}/api/figma-mcp/jobs/{created['code']}",
            headers=headers,
            method="GET",
        )
        status = _open_json(request)
        if status.get("status") == "completed":
            result = status.get("result")
            if isinstance(result, dict) and result.get("status") == "completed":
                output = result.get("output")
                if isinstance(output, str) and output.strip():
                    return output.strip()
            message = result.get("error") if isinstance(result, dict) else None
            if not isinstance(message, str) or not message.strip():
                message = "Official Figma MCP companion returned an invalid result"
            raise OfficialFigmaRequestError(message.strip()[:MAX_ERROR_LENGTH])
        if status.get("status") not in {"pending", "running"}:
            raise OfficialFigmaRequestError("Bridge returned an invalid job status")
        time.sleep(POLL_INTERVAL_SECONDS)
    raise OfficialFigmaRequestError(
        f"Official Figma MCP companion did not complete within "
        f"{RESULT_TIMEOUT_SECONDS} seconds"
    )


async def _handle_official_figma_job(invocation: ToolInvocation) -> ToolResult:
    try:
        output = await asyncio.to_thread(
            _run_official_figma_job, invocation.arguments
        )
        return ToolResult(text_result_for_llm=output)
    except OfficialFigmaRequestError as error:
        return ToolResult(result_type="failure", error=str(error))


official_figma_job_tool = Tool(
    name="queue_official_figma_job",
    description=(
        "Run an operation through the authenticated official Figma MCP and wait for "
        "its result. Use this for high-fidelity Figma reads and writes when the "
        "local companion is running."
    ),
    parameters=PARAMETERS,
    handler=_handle_official_figma_job,
)