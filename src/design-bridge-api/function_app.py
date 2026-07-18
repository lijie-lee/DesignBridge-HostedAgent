import json
from pathlib import Path
from urllib.parse import urlparse

import azure.functions as func
from jsonschema import Draft202012Validator

from bridge.agent_client import AgentRequestError, generate_design
from bridge.jobs import (
    ConcurrentUpdate,
    InvalidClaimToken,
    JobAlreadyCompleted,
    JobAlreadyRedeemed,
    JobExpired,
    JobNotFound,
    JobService,
)
from bridge.store import AzureTableJobStore


SCHEMA = json.loads(
    Path(__file__).with_name("design-command.schema.json").read_text(encoding="utf-8")
)
VALIDATOR = Draft202012Validator(SCHEMA)
HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Headers": "Authorization, Content-Type",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Cache-Control": "no-store",
}

app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)
_job_service = None


def get_service() -> JobService:
    global _job_service
    if _job_service is None:
        _job_service = JobService(AzureTableJobStore())
    return _job_service


def response(body, status=200) -> func.HttpResponse:
    return func.HttpResponse(
        json.dumps(body, separators=(",", ":")),
        status_code=status,
        mimetype="application/json",
        headers=HEADERS,
    )


def error(code: str, message: str, status: int) -> func.HttpResponse:
    return response({"error": {"code": code, "message": message}}, status)


def map_job_error(exception: Exception) -> func.HttpResponse:
    mappings = {
        JobNotFound: ("job_not_found", "The job code was not found.", 404),
        JobExpired: ("job_expired", "The job code has expired.", 410),
        JobAlreadyRedeemed: (
            "job_already_redeemed",
            "The job code has already been redeemed.",
            409,
        ),
        JobAlreadyCompleted: (
            "job_already_completed",
            "The job has already been completed.",
            409,
        ),
        InvalidClaimToken: (
            "invalid_claim_token",
            "The claim token is invalid.",
            403,
        ),
        ConcurrentUpdate: (
            "concurrent_update",
            "The job changed during this request.",
            409,
        ),
    }
    code, message, status = mappings[type(exception)]
    return error(code, message, status)


def handle_create(payload, service: JobService) -> func.HttpResponse:
    validation_errors = sorted(VALIDATOR.iter_errors(payload), key=lambda item: list(item.path))
    if validation_errors:
        return error("invalid_command", validation_errors[0].message, 400)
    created = service.create(payload)
    return response(
        {"code": created.code, "expiresAt": created.expires_at.isoformat()}, 201
    )


def handle_create_official_figma(payload, service: JobService) -> func.HttpResponse:
    if not isinstance(payload, dict) or payload.get("kind") != "official-figma-mcp":
        return error("invalid_request", "kind must be official-figma-mcp.", 400)
    request = payload.get("request")
    figma_url = payload.get("figmaUrl")
    if not isinstance(request, str) or not request.strip():
        return error("invalid_request", "request must be a non-empty string.", 400)
    if not isinstance(figma_url, str) or not _is_figma_url(figma_url):
        return error("invalid_request", "figmaUrl must be a supported Figma URL.", 400)
    if not service.companion_online():
        return error(
            "companion_offline",
            "Local Figma companion is offline. Start it and retry.",
            503,
        )
    created = service.create(
        {
            "kind": "official-figma-mcp",
            "request": request.strip(),
            "figmaUrl": figma_url.strip(),
        }
    )
    return response(
        {"code": created.code, "expiresAt": created.expires_at.isoformat()}, 201
    )


def handle_heartbeat_official_figma_companion(
    service: JobService,
) -> func.HttpResponse:
    service.heartbeat_companion()
    return response({"status": "online"})


def handle_get_official_figma_companion(service: JobService) -> func.HttpResponse:
    status = "online" if service.companion_online() else "offline"
    return response({"status": status})


def _is_figma_url(value: str) -> bool:
    parsed = urlparse(value.strip())
    parts = [part for part in parsed.path.split("/") if part]
    return (
        parsed.scheme == "https"
        and parsed.hostname in {"figma.com", "www.figma.com"}
        and len(parts) >= 2
        and parts[0] in {"design", "board", "slides", "make"}
    )


def handle_generate(payload, generator) -> func.HttpResponse:
    prompt = payload.get("prompt") if isinstance(payload, dict) else None
    if not isinstance(prompt, str) or not prompt.strip():
        return error("invalid_request", "prompt must be a non-empty string.", 400)
    try:
        return response(generator(prompt.strip()))
    except AgentRequestError:
        return error(
            "generation_failed",
            "The hosted agent could not generate a valid design.",
            502,
        )


def handle_redeem(code: str, service: JobService) -> func.HttpResponse:
    try:
        claimed = service.redeem(code)
    except (JobNotFound, JobExpired, JobAlreadyRedeemed, JobAlreadyCompleted, ConcurrentUpdate) as exception:
        return map_job_error(exception)
    return response(
        {
            "command": claimed.command,
            "claimToken": claimed.claim_token,
            "expiresAt": claimed.expires_at.isoformat(),
        }
    )


def handle_claim_next(service: JobService) -> func.HttpResponse:
    claimed = service.claim_next("design-command")
    return _claim_response(claimed)


def handle_claim_next_official_figma(service: JobService) -> func.HttpResponse:
    claimed = service.claim_next("official-figma-mcp")
    return _claim_response(claimed)


def handle_get_official_figma_job(
    code: str, service: JobService
) -> func.HttpResponse:
    try:
        job = service.status(code)
    except (JobNotFound, JobExpired) as exception:
        return map_job_error(exception)
    if job.command.get("kind") != "official-figma-mcp":
        return error(
            "invalid_job_kind",
            "The job is not an official Figma MCP job.",
            400,
        )
    if job.completed_at is not None:
        return response({"status": "completed", "result": job.result})
    if job.claimed_at is not None:
        return response({"status": "running"})
    return response({"status": "pending"})


def _claim_response(claimed) -> func.HttpResponse:
    if claimed is None:
        return func.HttpResponse(status_code=204, headers=HEADERS)
    return response(
        {
            "code": claimed.code,
            "command": claimed.command,
            "claimToken": claimed.claim_token,
            "expiresAt": claimed.expires_at.isoformat(),
        }
    )


def handle_complete(code: str, payload, service: JobService) -> func.HttpResponse:
    if not isinstance(payload, dict) or not isinstance(payload.get("claimToken"), str):
        return error("invalid_request", "claimToken is required.", 400)
    result = payload.get("result")
    if not isinstance(result, dict):
        return error("invalid_request", "result must be an object.", 400)
    try:
        service.complete(code, payload["claimToken"], result)
    except (
        JobNotFound,
        JobExpired,
        JobAlreadyCompleted,
        InvalidClaimToken,
        ConcurrentUpdate,
    ) as exception:
        return map_job_error(exception)
    return response({"status": "completed"})


def options_response() -> func.HttpResponse:
    return func.HttpResponse(status_code=204, headers=HEADERS)


@app.route(route="designs", methods=["POST", "OPTIONS"])
def generate(req: func.HttpRequest) -> func.HttpResponse:
    if req.method == "OPTIONS":
        return options_response()
    try:
        payload = req.get_json()
    except ValueError:
        return error("invalid_json", "The request body must be valid JSON.", 400)
    return handle_generate(payload, generate_design)


@app.route(route="jobs", methods=["POST", "OPTIONS"])
def create_job(req: func.HttpRequest) -> func.HttpResponse:
    if req.method == "OPTIONS":
        return options_response()
    try:
        payload = req.get_json()
    except ValueError:
        return error("invalid_json", "The request body must be valid JSON.", 400)
    return handle_create(payload, get_service())


@app.route(route="figma-mcp/jobs", methods=["POST", "OPTIONS"])
def create_official_figma_job(req: func.HttpRequest) -> func.HttpResponse:
    if req.method == "OPTIONS":
        return options_response()
    try:
        payload = req.get_json()
    except ValueError:
        return error("invalid_json", "The request body must be valid JSON.", 400)
    return handle_create_official_figma(payload, get_service())


@app.route(route="figma-mcp/companion", methods=["GET", "POST", "OPTIONS"])
def heartbeat_official_figma_companion(req: func.HttpRequest) -> func.HttpResponse:
    if req.method == "OPTIONS":
        return options_response()
    if req.method == "GET":
        return handle_get_official_figma_companion(get_service())
    return handle_heartbeat_official_figma_companion(get_service())


@app.route(route="jobs/next", methods=["GET", "OPTIONS"])
def claim_next_job(req: func.HttpRequest) -> func.HttpResponse:
    if req.method == "OPTIONS":
        return options_response()
    return handle_claim_next(get_service())


@app.route(route="figma-mcp/jobs/next", methods=["GET", "OPTIONS"])
def claim_next_official_figma_job(req: func.HttpRequest) -> func.HttpResponse:
    if req.method == "OPTIONS":
        return options_response()
    return handle_claim_next_official_figma(get_service())


@app.route(route="figma-mcp/jobs/{code}", methods=["GET", "OPTIONS"])
def get_official_figma_job(req: func.HttpRequest) -> func.HttpResponse:
    if req.method == "OPTIONS":
        return options_response()
    return handle_get_official_figma_job(req.route_params["code"], get_service())


@app.route(route="jobs/{code}", methods=["GET", "OPTIONS"])
def redeem_job(req: func.HttpRequest) -> func.HttpResponse:
    if req.method == "OPTIONS":
        return options_response()
    return handle_redeem(req.route_params["code"], get_service())


@app.route(route="jobs/{code}/complete", methods=["POST", "OPTIONS"])
def complete_job(req: func.HttpRequest) -> func.HttpResponse:
    if req.method == "OPTIONS":
        return options_response()
    try:
        payload = req.get_json()
    except ValueError:
        return error("invalid_json", "The request body must be valid JSON.", 400)
    return handle_complete(req.route_params["code"], payload, get_service())


@app.route(route="openapi.json", methods=["GET"])
def openapi_spec(req: func.HttpRequest) -> func.HttpResponse:
    spec = (Path(__file__).parent / "openapi.json").read_text(encoding="utf-8")
    return func.HttpResponse(
        spec, mimetype="application/json", headers=HEADERS, status_code=200
    )


@app.route(route="design-command.schema.json", methods=["GET"])
def design_command_schema(req: func.HttpRequest) -> func.HttpResponse:
    return response(SCHEMA)