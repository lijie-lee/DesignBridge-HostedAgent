# Copyright (c) Microsoft. All rights reserved.

"""Getting-started: GitHub Copilot SDK with the Foundry invocations protocol.

Supports two auth modes selected automatically by environment variables:
  - GITHUB_TOKEN set → uses the GitHub Copilot model (quickest start)
  - FOUNDRY_PROJECT_ENDPOINT + AZURE_AI_MODEL_DEPLOYMENT_NAME set
        → uses a BYOK Foundry model via Managed Identity (no token needed)
"""

import asyncio
import json
import logging
import os
import pathlib
import sys
import uuid

from dotenv import load_dotenv
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse


from azure.ai.agentserver.invocations import InvocationAgentServerHost
from copilot import CopilotClient, PermissionHandler, ProviderConfig
from copilot.session_events import SessionEventType
from official_figma_tool import official_figma_job_tool
from responses_design import DesignGenerationError, generate_design, openai_base_url
from toolbox_bridge import create_toolbox_tools

load_dotenv(override=False)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def _sse_heartbeat_interval() -> float:
    try:
        interval = float(os.environ.get("SSE_HEARTBEAT_INTERVAL", "10"))
        return interval if interval > 0 else 10
    except ValueError:
        return 10


SSE_HEARTBEAT_INTERVAL = _sse_heartbeat_interval()

app = InvocationAgentServerHost()

_client: CopilotClient | None = None
_session = None
_session_id: str | None = None
_skills_dir = str(pathlib.Path(__file__).parent / "skills")
_copilot_tools = [official_figma_job_tool]
_github_tool_routing_instructions = (
    "For any github.com or raw.githubusercontent.com URL, always use the "
    "authenticated GitHub MCP tools. Do not use web_fetch for GitHub content. "
    "For a repository file URL, parse its owner, repository, ref, and path, then "
    "use Tool Search to find the GitHub get_file_contents tool and call it. Do "
    "not report that GitHub content is inaccessible unless that authenticated "
    "GitHub MCP call fails."
)


# ── BYOK helpers ─────────────────────────────────────────────────────────────


def _byok_provider() -> tuple[ProviderConfig | None, str | None]:
    """Return (provider, model) for BYOK mode, or (None, None) for Copilot mode.

    Uses the FOUNDRY_PROJECT_ENDPOINT directly as a project-level OpenAI
    endpoint (e.g. https://<resource>.services.ai.azure.com/api/projects/<proj>/openai/v1).
    """
    endpoint = os.environ.get("FOUNDRY_PROJECT_ENDPOINT", "")
    model = os.environ.get("AZURE_AI_MODEL_DEPLOYMENT_NAME", "")
    if not endpoint or not model:
        return None, None

    from azure.identity import DefaultAzureCredential
    token = DefaultAzureCredential().get_token(
        "https://ai.azure.com/.default"
    ).token

    provider = ProviderConfig(
        type="azure",
        base_url=openai_base_url(endpoint),
        wire_api="responses",
        bearer_token=token,
    )
    return provider, model


# ── Session management ───────────────────────────────────────────────────────


async def _session_tools():
    return [*_copilot_tools, *await create_toolbox_tools()]


async def _ensure_client() -> CopilotClient:
    global _client
    if _client is not None:
        return _client

    github_token = os.environ.get("GITHUB_TOKEN")
    has_byok = bool(
        os.environ.get("FOUNDRY_PROJECT_ENDPOINT")
        and os.environ.get("AZURE_AI_MODEL_DEPLOYMENT_NAME")
    )
    if has_byok:
        # BYOK mode: Foundry model via Managed Identity — no token needed.
        _client = CopilotClient()
    elif github_token:
        # Copilot mode: use GitHub token.
        _client = CopilotClient(github_token=github_token)
    else:
        raise RuntimeError(
            "Set GITHUB_TOKEN (Copilot model) or "
            "FOUNDRY_PROJECT_ENDPOINT + AZURE_AI_MODEL_DEPLOYMENT_NAME "
            "(BYOK Foundry model)")
    await _client.start()
    return _client


async def _ensure_session():
    """Resume a persisted session or create a new one (lazy, runs once)."""
    global _session, _session_id
    if _session is not None:
        return

    _session_id = os.environ.get("FOUNDRY_AGENT_SESSION_ID")
    if not _session_id:
        _session_id = str(uuid.uuid4())
        logger.warning(
            "FOUNDRY_AGENT_SESSION_ID not set, using: %s", _session_id)

    client = await _ensure_client()
    provider, model = _byok_provider()

    working_dir = str(pathlib.Path.home())

    common = dict(
        on_permission_request=PermissionHandler.approve_all,
        streaming=True,
        system_message={
            "mode": "append",
            "content": _github_tool_routing_instructions,
        },
        skill_directories=[_skills_dir],
        working_directory=working_dir,
        provider=provider,
        model=model,
        tools=await _session_tools(),
    )

    try:
        _session = await client.resume_session(_session_id, **common)
        logger.info("Resumed session: %s", _session_id)
    except Exception:
        _session = await client.create_session(session_id=_session_id, **common)
        logger.info("Created session: %s", _session_id)


_generate_design = generate_design


async def _stream_response(invocation_id: str, input_text: str):
    """Forward Copilot SDK session events as SSE."""
    await _ensure_session()
    queue: asyncio.Queue = asyncio.Queue()

    def on_event(event):
        if event.type == SessionEventType.SESSION_IDLE:
            queue.put_nowait(None)
        elif event.type == SessionEventType.SESSION_ERROR:
            queue.put_nowait(RuntimeError(
                getattr(event.data, "message", "error")))
        else:
            queue.put_nowait(event)

    unsubscribe = _session.on(on_event)
    try:
        await _session.send(input_text)
        while True:
            try:
                item = await asyncio.wait_for(
                    queue.get(), timeout=SSE_HEARTBEAT_INTERVAL
                )
            except asyncio.TimeoutError:
                yield b": keepalive\n\n"
                continue
            if item is None:
                break
            if isinstance(item, Exception):
                yield f"data: {json.dumps({'type': 'error', 'message': str(item)})}\n\n".encode()
                break
            yield f"data: {json.dumps(item.to_dict())}\n\n".encode()

        yield f"event: done\ndata: {json.dumps({'invocation_id': invocation_id, 'session_id': _session_id})}\n\n".encode()
    finally:
        unsubscribe()


@app.invoke_handler
async def handle_invoke(request: Request) -> Response:
    try:
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError("body is not a JSON object")
        input_text = data.get("input")
        if not isinstance(input_text, str) or not input_text.strip():
            raise ValueError('missing or empty "input" field')
    except (json.JSONDecodeError, ValueError):
        return JSONResponse(
            status_code=400,
            content={
                "error": "invalid_request",
                "message": (
                    'Request body must be a JSON object with a non-empty "input" string, '
                    'e.g. {"input": "What can you help me with?"}'
                ),
            },
        )
    if data.get("mode") == "design":
        try:
            command = await _generate_design(input_text)
            return JSONResponse(content=command)
        except DesignGenerationError:
            return JSONResponse(
                status_code=502,
                content={
                    "error": "generation_failed",
                    "message": "The agent did not return a valid design command.",
                },
            )
    return StreamingResponse(
        _stream_response(request.state.invocation_id, input_text),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


if __name__ == "__main__":
    has_token = bool(os.environ.get("GITHUB_TOKEN"))
    has_byok = bool(
        os.environ.get("FOUNDRY_PROJECT_ENDPOINT")
        and os.environ.get("AZURE_AI_MODEL_DEPLOYMENT_NAME")
    )
    if not has_token and not has_byok:
        sys.exit(
            "Error: Set GITHUB_TOKEN (Copilot model) or "
            "FOUNDRY_PROJECT_ENDPOINT + AZURE_AI_MODEL_DEPLOYMENT_NAME "
            "(BYOK Foundry model)")
    app.run()
