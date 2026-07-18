import json
import unittest
from datetime import datetime, timedelta, timezone

from bridge.agent_client import AgentRequestError
from bridge.jobs import JobService
from bridge.store import InMemoryJobStore
from function_app import (
    handle_claim_next,
    handle_claim_next_official_figma,
    handle_complete,
    handle_create,
    handle_create_official_figma,
    handle_heartbeat_official_figma_companion,
    handle_generate,
    handle_get_official_figma_companion,
    handle_get_official_figma_job,
    handle_redeem,
)


VALID_COMMAND = {
    "version": 1,
    "name": "Test",
    "variables": [],
    "nodes": [{"type": "TEXT", "content": "Test"}],
}
OFFICIAL_FIGMA_COMMAND = {
    "kind": "official-figma-mcp",
    "request": "Inspect this design",
    "figmaUrl": "https://www.figma.com/design/FILE_KEY/Example",
}


class FakeClock:
    def __init__(self):
        self.current = datetime(2026, 7, 16, tzinfo=timezone.utc)

    def now(self):
        return self.current


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.service = JobService(InMemoryJobStore(), self.clock.now)
        self.service.heartbeat_companion()

    def assert_headers(self, response):
        self.assertEqual("*", response.headers["Access-Control-Allow-Origin"])
        self.assertEqual("no-store", response.headers["Cache-Control"])

    def body(self, response):
        self.assert_headers(response)
        return json.loads(response.get_body())

    def test_create_redeem_and_complete(self):
        created_response = handle_create(VALID_COMMAND, self.service)
        self.assertEqual(201, created_response.status_code)
        created = self.body(created_response)

        redeemed_response = handle_redeem(created["code"], self.service)
        self.assertEqual(200, redeemed_response.status_code)
        redeemed = self.body(redeemed_response)
        self.assertEqual(VALID_COMMAND, redeemed["command"])

        completed_response = handle_complete(
            created["code"],
            {"claimToken": redeemed["claimToken"], "result": {"pageId": "1:2"}},
            self.service,
        )
        self.assertEqual(200, completed_response.status_code)
        self.assertEqual({"status": "completed"}, self.body(completed_response))

    def test_invalid_schema_returns_400(self):
        response = handle_create({"version": 1}, self.service)

        self.assertEqual(400, response.status_code)
        self.assertEqual("invalid_command", self.body(response)["error"]["code"])

    def test_generate_rejects_blank_or_non_string_prompt(self):
        for payload in ({"prompt": "  "}, {"prompt": 42}):
            with self.subTest(payload=payload):
                response = handle_generate(payload, lambda prompt: VALID_COMMAND)

                self.assertEqual(400, response.status_code)
                self.assertEqual("invalid_request", self.body(response)["error"]["code"])

    def test_generate_returns_command(self):
        prompts = []

        response = handle_generate(
            {"prompt": "Create a dashboard"},
            lambda prompt: prompts.append(prompt) or VALID_COMMAND,
        )

        self.assertEqual(200, response.status_code)
        self.assertEqual(VALID_COMMAND, self.body(response))
        self.assertEqual(["Create a dashboard"], prompts)

    def test_generate_maps_agent_failure(self):
        def fail(prompt):
            raise AgentRequestError("upstream secret")

        response = handle_generate({"prompt": "Create a dashboard"}, fail)

        self.assertEqual(502, response.status_code)
        body = self.body(response)
        self.assertEqual("generation_failed", body["error"]["code"])
        self.assertNotIn("upstream secret", body["error"]["message"])

    def test_unknown_returns_404(self):
        response = handle_redeem("AAAAAAAA", self.service)

        self.assertEqual(404, response.status_code)
        self.assertEqual("job_not_found", self.body(response)["error"]["code"])

    def test_redeemed_returns_409(self):
        created = self.service.create(VALID_COMMAND)
        self.service.redeem(created.code)

        response = handle_redeem(created.code, self.service)

        self.assertEqual(409, response.status_code)
        self.assertEqual("job_already_redeemed", self.body(response)["error"]["code"])

    def test_expired_returns_410(self):
        created = self.service.create(VALID_COMMAND)
        self.clock.current += timedelta(minutes=17)

        response = handle_redeem(created.code, self.service)

        self.assertEqual(410, response.status_code)
        self.assertEqual("job_expired", self.body(response)["error"]["code"])

    def test_claim_next_returns_204_for_empty_queue(self):
        response = handle_claim_next(self.service)

        self.assertEqual(204, response.status_code)
        self.assert_headers(response)

    def test_claim_next_returns_pending_job(self):
        created = self.service.create(VALID_COMMAND)

        response = handle_claim_next(self.service)

        self.assertEqual(200, response.status_code)
        body = self.body(response)
        self.assertEqual(created.code, body["code"])
        self.assertEqual(VALID_COMMAND, body["command"])
        self.assertIsInstance(body["claimToken"], str)
        self.assertIn("expiresAt", body)

    def test_official_figma_create_validates_and_claims_job(self):
        invalid_response = handle_create_official_figma(
            {**OFFICIAL_FIGMA_COMMAND, "request": " "}, self.service
        )
        self.assertEqual(400, invalid_response.status_code)
        self.assertEqual("invalid_request", self.body(invalid_response)["error"]["code"])

        created_response = handle_create_official_figma(
            OFFICIAL_FIGMA_COMMAND, self.service
        )
        self.assertEqual(201, created_response.status_code)
        created = self.body(created_response)

        claimed_response = handle_claim_next_official_figma(self.service)
        self.assertEqual(200, claimed_response.status_code)
        claimed = self.body(claimed_response)
        self.assertEqual(created["code"], claimed["code"])
        self.assertEqual(OFFICIAL_FIGMA_COMMAND, claimed["command"])

    def test_official_figma_create_fails_fast_when_companion_is_offline(self):
        service = JobService(InMemoryJobStore(), self.clock.now)

        response = handle_create_official_figma(OFFICIAL_FIGMA_COMMAND, service)

        self.assertEqual(503, response.status_code)
        self.assertEqual("companion_offline", self.body(response)["error"]["code"])
        heartbeat = handle_heartbeat_official_figma_companion(service)
        self.assertEqual({"status": "online"}, self.body(heartbeat))
        self.assertEqual(
            {"status": "online"},
            self.body(handle_get_official_figma_companion(service)),
        )
        self.assertEqual(
            201,
            handle_create_official_figma(OFFICIAL_FIGMA_COMMAND, service).status_code,
        )

    def test_official_figma_status_projects_pending_running_and_completed(self):
        created = self.service.create(OFFICIAL_FIGMA_COMMAND)

        pending = handle_get_official_figma_job(created.code, self.service)
        self.assertEqual({"status": "pending"}, self.body(pending))

        claimed = self.service.claim_next("official-figma-mcp")
        running = handle_get_official_figma_job(created.code, self.service)
        self.assertEqual({"status": "running"}, self.body(running))

        result = {"status": "completed", "output": "Frame 1:2 is a dashboard"}
        self.service.complete(created.code, claimed.claim_token, result)
        completed = handle_get_official_figma_job(created.code, self.service)
        self.assertEqual(
            {"status": "completed", "result": result},
            self.body(completed),
        )

    def test_official_figma_status_rejects_non_official_job(self):
        created = self.service.create(VALID_COMMAND)

        response = handle_get_official_figma_job(created.code, self.service)

        self.assertEqual(400, response.status_code)
        self.assertEqual("invalid_job_kind", self.body(response)["error"]["code"])

    def test_official_figma_status_maps_missing_and_expired_jobs(self):
        missing = handle_get_official_figma_job("AAAAAAAA", self.service)
        self.assertEqual(404, missing.status_code)
        self.assertEqual("job_not_found", self.body(missing)["error"]["code"])

        created = self.service.create(OFFICIAL_FIGMA_COMMAND)
        self.clock.current += timedelta(minutes=17)
        expired = handle_get_official_figma_job(created.code, self.service)
        self.assertEqual(410, expired.status_code)
        self.assertEqual("job_expired", self.body(expired)["error"]["code"])

    def test_plugin_claim_skips_official_figma_job(self):
        self.service.create(OFFICIAL_FIGMA_COMMAND)
        self.clock.current += timedelta(seconds=1)
        plugin_job = self.service.create(VALID_COMMAND)

        response = handle_claim_next(self.service)

        self.assertEqual(plugin_job.code, self.body(response)["code"])


if __name__ == "__main__":
    unittest.main()