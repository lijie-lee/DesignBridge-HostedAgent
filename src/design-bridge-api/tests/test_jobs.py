import unittest
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from bridge.jobs import (
    ConcurrentUpdate,
    InvalidClaimToken,
    JobAlreadyCompleted,
    JobAlreadyRedeemed,
    JobExpired,
    JobNotFound,
    JobService,
)
from bridge.store import InMemoryJobStore


VALID_COMMAND = {"version": 1, "name": "Test", "variables": [], "nodes": []}
OFFICIAL_FIGMA_COMMAND = {
    "kind": "official-figma-mcp",
    "request": "Inspect this design",
    "figmaUrl": "https://www.figma.com/design/FILE_KEY/Example",
}


class FakeClock:
    def __init__(self, current):
        self.current = current

    def now(self):
        return self.current


class ConflictingStore(InMemoryJobStore):
    def replace(self, job, expected_version):
        raise ConcurrentUpdate()


class JobLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock(datetime(2026, 7, 16, tzinfo=timezone.utc))
        self.service = JobService(InMemoryJobStore(), self.clock.now)

    def test_create_returns_normalized_eight_character_code(self):
        created = self.service.create(VALID_COMMAND)

        self.assertEqual(8, len(created.code))
        self.assertEqual(created.code.upper(), created.code)
        self.assertEqual(
            self.clock.current + timedelta(minutes=16),
            created.expires_at,
        )

    def test_status_reads_job_without_claiming_it(self):
        created = self.service.create(OFFICIAL_FIGMA_COMMAND)

        job = self.service.status(created.code.lower())

        self.assertEqual(created.code, job.code)
        self.assertIsNone(job.claimed_at)
        self.assertIsNone(job.completed_at)
        self.assertEqual(
            created.code,
            self.service.claim_next("official-figma-mcp").code,
        )

    def test_job_ttl_uses_positive_environment_override(self):
        with patch.dict(os.environ, {"FIGMA_JOB_TTL_SECONDS": "1200"}):
            service = JobService(InMemoryJobStore(), self.clock.now)

        created = service.create(VALID_COMMAND)

        self.assertEqual(
            self.clock.current + timedelta(seconds=1200),
            created.expires_at,
        )

    def test_invalid_job_ttl_uses_default(self):
        with patch.dict(os.environ, {"FIGMA_JOB_TTL_SECONDS": "invalid"}):
            service = JobService(InMemoryJobStore(), self.clock.now)

        created = service.create(VALID_COMMAND)

        self.assertEqual(
            self.clock.current + timedelta(minutes=16),
            created.expires_at,
        )

    def test_companion_heartbeat_expires(self):
        self.assertFalse(self.service.companion_online())

        self.service.heartbeat_companion()

        self.assertTrue(self.service.companion_online())
        self.clock.current += timedelta(seconds=16)
        self.assertFalse(self.service.companion_online())

    def test_unknown_job_is_rejected(self):
        with self.assertRaises(JobNotFound):
            self.service.redeem("AAAAAAAA")

    def test_expired_job_is_rejected(self):
        created = self.service.create(VALID_COMMAND)
        self.clock.current += timedelta(minutes=17)

        with self.assertRaises(JobExpired):
            self.service.redeem(created.code)

    def test_job_can_only_be_redeemed_once(self):
        created = self.service.create(VALID_COMMAND)
        claimed = self.service.redeem(created.code.lower())

        self.assertEqual(VALID_COMMAND, claimed.command)
        with self.assertRaises(JobAlreadyRedeemed):
            self.service.redeem(created.code)

    def test_completion_requires_claim_token(self):
        created = self.service.create(VALID_COMMAND)
        claimed = self.service.redeem(created.code)

        with self.assertRaises(InvalidClaimToken):
            self.service.complete(created.code, "wrong", {"pageId": "1:2"})
        self.service.complete(
            created.code, claimed.claim_token, {"pageId": "1:2"}
        )

    def test_job_can_only_be_completed_once(self):
        created = self.service.create(VALID_COMMAND)
        claimed = self.service.redeem(created.code)
        self.service.complete(created.code, claimed.claim_token, {"pageId": "1:2"})

        with self.assertRaises(JobAlreadyCompleted):
            self.service.complete(
                created.code, claimed.claim_token, {"pageId": "1:3"}
            )

    def test_compare_and_swap_conflict_is_reported(self):
        service = JobService(ConflictingStore(), self.clock.now)
        created = service.create(VALID_COMMAND)

        with self.assertRaises(ConcurrentUpdate):
            service.redeem(created.code)

    def test_claim_next_returns_oldest_active_job(self):
        first = self.service.create(VALID_COMMAND)
        self.clock.current += timedelta(seconds=1)
        second_command = {**VALID_COMMAND, "name": "Second"}
        second = self.service.create(second_command)

        self.assertEqual(first.code, self.service.claim_next().code)
        self.assertEqual(second.code, self.service.claim_next().code)
        self.assertIsNone(self.service.claim_next())

    def test_claim_next_ignores_expired_jobs(self):
        self.service.create(VALID_COMMAND)
        self.clock.current += timedelta(minutes=17)

        self.assertIsNone(self.service.claim_next())

    def test_claim_next_filters_by_command_kind(self):
        plugin_job = self.service.create(VALID_COMMAND)
        self.clock.current += timedelta(seconds=1)
        official_job = self.service.create(OFFICIAL_FIGMA_COMMAND)

        claimed = self.service.claim_next("official-figma-mcp")

        self.assertEqual(official_job.code, claimed.code)
        self.assertEqual(plugin_job.code, self.service.claim_next("design-command").code)


if __name__ == "__main__":
    unittest.main()