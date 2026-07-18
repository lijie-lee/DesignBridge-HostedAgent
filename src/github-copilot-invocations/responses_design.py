import json
import logging
import os
from pathlib import Path
import time

from azure.identity.aio import (
    DefaultAzureCredential as AsyncDefaultAzureCredential,
    get_bearer_token_provider,
)
from jsonschema import Draft202012Validator
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
)


logger = logging.getLogger(__name__)


def _design_generation_timeout() -> float:
    try:
        timeout = float(os.environ.get("DESIGN_GENERATION_TIMEOUT", "900"))
        return timeout if timeout > 0 else 900
    except ValueError:
        return 900


DESIGN_GENERATION_TIMEOUT = _design_generation_timeout()
SCHEMA = json.loads(
    Path(__file__).with_name("design-command.schema.json").read_text(encoding="utf-8")
)
VALIDATOR = Draft202012Validator(SCHEMA)
TOOL_NAME = "create_figma_design_direct"
TOOL = {
    "type": "function",
    "name": TOOL_NAME,
    "description": "Return a complete native Figma design command inline.",
    "parameters": SCHEMA,
    "strict": False,
}
_generator = None


class DesignGenerationError(RuntimeError):
    pass


def validate_composition(command: dict) -> None:
    definition_groups = []
    definitions = {}
    for node in command["nodes"]:
        if node["type"] == "COMPONENT":
            definition_groups.append({node["ref"]})
            definitions[node["ref"]] = node
        elif node["type"] == "COMPONENT_SET":
            variant_refs = {variant["ref"] for variant in node["variants"]}
            definition_groups.append(variant_refs)
            definitions.update({variant["ref"]: variant for variant in node["variants"]})
    if not definition_groups:
        return

    screens = [node for node in command["nodes"] if node["type"] == "FRAME"]
    if not screens:
        raise DesignGenerationError(
            "Component definitions require a composed root frame"
        )

    def instance_refs(node: dict) -> set[str]:
        refs = {node["componentRef"]} if node["type"] == "INSTANCE" else set()
        for child in node.get("children", []):
            refs.update(instance_refs(child))
        return refs

    used_refs = set().union(*(instance_refs(screen) for screen in screens))
    pending_refs = list(used_refs)
    while pending_refs:
        component = definitions.get(pending_refs.pop())
        if component is None:
            continue
        for dependency in instance_refs(component) - used_refs:
            used_refs.add(dependency)
            pending_refs.append(dependency)
    if any(not group.intersection(used_refs) for group in definition_groups):
        raise DesignGenerationError(
            "Every component definition must be used by a root frame"
        )


def openai_base_url(endpoint: str) -> str:
    base = endpoint.rstrip("/")
    if not base.endswith("/openai/v1"):
        base += "/openai/v1"
    return base + "/"


def is_retryable_error(error: Exception) -> bool:
    if isinstance(error, DesignGenerationError):
        return True
    if isinstance(error, (APIConnectionError, APITimeoutError)):
        return True
    if isinstance(error, APIStatusError):
        return error.status_code in {408, 409, 429} or error.status_code >= 500
    return False


class ResponsesDesignGenerator:
    def __init__(self, client, model: str, is_retryable=is_retryable_error):
        self.client = client
        self.model = model
        self.is_retryable = is_retryable

    async def _generate_once(self, prompt: str) -> tuple[dict, str]:
        response = await self.client.responses.create(
            model=self.model,
            instructions=(
                "Create the native Figma design requested by the user. "
                "Emit reusable component definitions as top-level nodes. "
                "Build the requested interface in at least one root FRAME and "
                "compose that screen with nested INSTANCE nodes. Every top-level "
                "component definition must be referenced by a screen INSTANCE; "
                "for a component set, at least one variant must be referenced. "
                "Call create_figma_design_direct exactly once and return no prose."
            ),
            input=prompt,
            tools=[TOOL],
            tool_choice={"type": "function", "name": TOOL_NAME},
            parallel_tool_calls=False,
            store=False,
        )
        calls = [
            item
            for item in response.output
            if item.type == "function_call" and item.name == TOOL_NAME
        ]
        if len(calls) != 1:
            raise DesignGenerationError(
                "Model did not return exactly one design function call"
            )
        try:
            command = json.loads(calls[0].arguments)
        except (TypeError, json.JSONDecodeError) as error:
            raise DesignGenerationError(
                "Model returned malformed function arguments"
            ) from error
        errors = sorted(
            VALIDATOR.iter_errors(command),
            key=lambda item: list(item.path),
        )
        if errors:
            raise DesignGenerationError(
                f"Model returned an invalid design command: {errors[0].message}"
            )
        validate_composition(command)
        return command, response.id

    async def generate(self, prompt: str) -> dict:
        started = time.monotonic()
        for attempt in range(1, 3):
            attempt_started = time.monotonic()
            try:
                command, response_id = await self._generate_once(prompt)
                logger.info(
                    "Direct design generated model=%s response_id=%s attempt=%d "
                    "attempt_ms=%d total_ms=%d",
                    self.model,
                    response_id,
                    attempt,
                    round((time.monotonic() - attempt_started) * 1000),
                    round((time.monotonic() - started) * 1000),
                )
                return command
            except Exception as error:
                retry = attempt == 1 and self.is_retryable(error)
                logger.warning(
                    "Direct design attempt failed model=%s attempt=%d "
                    "duration_ms=%d category=%s retry=%s",
                    self.model,
                    attempt,
                    round((time.monotonic() - attempt_started) * 1000),
                    type(error).__name__,
                    retry,
                )
                if not retry:
                    if isinstance(error, DesignGenerationError):
                        raise
                    raise DesignGenerationError(
                        "Direct design generation failed"
                    ) from error
        raise AssertionError("unreachable")


def get_design_generator() -> ResponsesDesignGenerator:
    global _generator
    if _generator is not None:
        return _generator

    endpoint = os.environ.get("FOUNDRY_PROJECT_ENDPOINT", "")
    model = os.environ.get("AZURE_AI_MODEL_DEPLOYMENT_NAME", "")
    if not endpoint or not model:
        raise DesignGenerationError(
            "FOUNDRY_PROJECT_ENDPOINT and AZURE_AI_MODEL_DEPLOYMENT_NAME "
            "are required"
        )

    started = time.monotonic()
    token_provider = get_bearer_token_provider(
        AsyncDefaultAzureCredential(),
        "https://ai.azure.com/.default",
    )
    client = AsyncOpenAI(
        base_url=openai_base_url(endpoint),
        api_key=token_provider,
        timeout=DESIGN_GENERATION_TIMEOUT,
        max_retries=0,
    )
    _generator = ResponsesDesignGenerator(client, model)
    logger.info(
        "Direct design client initialized model=%s duration_ms=%d",
        model,
        round((time.monotonic() - started) * 1000),
    )
    return _generator


async def generate_design(prompt: str) -> dict:
    return await get_design_generator().generate(prompt)