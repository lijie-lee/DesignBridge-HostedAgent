import json
import os
import urllib.request
from pathlib import Path
from urllib.error import HTTPError, URLError

from azure.core.exceptions import AzureError
from azure.identity import DefaultAzureCredential
from jsonschema import Draft202012Validator


SCHEMA = json.loads(
    (Path(__file__).parent.parent / "design-command.schema.json").read_text(
        encoding="utf-8"
    )
)
VALIDATOR = Draft202012Validator(SCHEMA)


class AgentRequestError(Exception):
    pass


def _agent_timeout() -> int:
    try:
        timeout = int(os.environ.get("FIGMA_AGENT_TIMEOUT", "900"))
        return timeout if timeout > 0 else 900
    except ValueError:
        return 900


def generate_design(prompt: str) -> dict:
    endpoint = os.environ.get("FIGMA_AGENT_ENDPOINT", "").strip()
    if not endpoint:
        raise AgentRequestError("FIGMA_AGENT_ENDPOINT is not configured")

    try:
        token = DefaultAzureCredential().get_token(
            "https://ai.azure.com/.default"
        ).token
        request = urllib.request.Request(
            endpoint,
            data=json.dumps(
                {"input": prompt, "mode": "design"}, separators=(",", ":")
            ).encode(),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=_agent_timeout()) as response:
            command = json.loads(response.read())
    except HTTPError as exception:
        raise AgentRequestError(
            f"Hosted agent returned HTTP {exception.code}"
        ) from exception
    except (URLError, TimeoutError, json.JSONDecodeError, AzureError) as exception:
        raise AgentRequestError("Hosted agent request failed") from exception

    errors = sorted(VALIDATOR.iter_errors(command), key=lambda item: list(item.path))
    if errors:
        raise AgentRequestError("Hosted agent returned an invalid design command")
    return command