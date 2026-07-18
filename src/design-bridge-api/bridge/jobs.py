import os
import secrets
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from hmac import compare_digest
from typing import Any, Callable


CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"


def _default_ttl() -> timedelta:
    try:
        seconds = int(os.environ.get("FIGMA_JOB_TTL_SECONDS", "960"))
        return timedelta(seconds=seconds if seconds > 0 else 960)
    except ValueError:
        return timedelta(seconds=960)


class JobError(Exception):
    pass


class JobNotFound(JobError):
    pass


class JobExpired(JobError):
    pass


class JobAlreadyRedeemed(JobError):
    pass


class JobAlreadyCompleted(JobError):
    pass


class InvalidClaimToken(JobError):
    pass


class ConcurrentUpdate(JobError):
    pass


@dataclass(frozen=True)
class JobRecord:
    code: str
    command: dict[str, Any]
    created_at: datetime
    expires_at: datetime
    claim_token: str | None = None
    claimed_at: datetime | None = None
    completed_at: datetime | None = None
    result: dict[str, Any] | None = None
    version: Any = 0


@dataclass(frozen=True)
class CreatedJob:
    code: str
    expires_at: datetime


@dataclass(frozen=True)
class ClaimedJob:
    code: str
    command: dict[str, Any]
    claim_token: str
    expires_at: datetime


class JobService:
    def __init__(
        self,
        store,
        now: Callable[[], datetime] | None = None,
        ttl: timedelta | None = None,
    ):
        self.store = store
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.ttl = ttl or _default_ttl()

    def heartbeat_companion(self) -> None:
        self.store.set_companion_heartbeat(self.now())

    def companion_online(
        self, max_age: timedelta = timedelta(seconds=15)
    ) -> bool:
        seen_at = self.store.get_companion_heartbeat()
        return seen_at is not None and self.now() - seen_at <= max_age

    def create(self, command: dict[str, Any]) -> CreatedJob:
        created_at = self.now()
        for _ in range(10):
            code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
            job = JobRecord(
                code=code,
                command=command,
                created_at=created_at,
                expires_at=created_at + self.ttl,
            )
            if self.store.create(job):
                return CreatedJob(code, job.expires_at)
        raise ConcurrentUpdate("Could not allocate a unique job code")

    def status(self, code: str) -> JobRecord:
        job = self._get(code)
        self._ensure_active(job)
        return job

    def redeem(self, code: str) -> ClaimedJob:
        job = self._get(code)
        self._ensure_active(job)
        if job.completed_at is not None:
            raise JobAlreadyCompleted()
        if job.claimed_at is not None:
            raise JobAlreadyRedeemed()

        return self._claim(job)

    def claim_next(self, command_kind: str | None = None) -> ClaimedJob | None:
        jobs = sorted(self.store.list_jobs(), key=lambda job: job.created_at)
        for job in jobs:
            if (
                self.now() >= job.expires_at
                or job.claimed_at is not None
                or job.completed_at is not None
            ):
                continue
            job_kind = job.command.get("kind", "design-command")
            if command_kind is not None and job_kind != command_kind:
                continue
            try:
                return self._claim(job)
            except ConcurrentUpdate:
                continue
        return None

    def _claim(self, job: JobRecord) -> ClaimedJob:
        claim_token = secrets.token_urlsafe(24)
        claimed = replace(
            job,
            claim_token=claim_token,
            claimed_at=self.now(),
        )
        self.store.replace(claimed, job.version)
        return ClaimedJob(job.code, job.command, claim_token, job.expires_at)

    def complete(
        self, code: str, claim_token: str, result: dict[str, Any]
    ) -> None:
        job = self._get(code)
        self._ensure_active(job)
        if job.completed_at is not None:
            raise JobAlreadyCompleted()
        if job.claim_token is None or not compare_digest(job.claim_token, claim_token):
            raise InvalidClaimToken()

        completed = replace(job, completed_at=self.now(), result=result)
        self.store.replace(completed, job.version)

    def _get(self, code: str) -> JobRecord:
        job = self.store.get(code.strip().upper())
        if job is None:
            raise JobNotFound()
        return job

    def _ensure_active(self, job: JobRecord) -> None:
        if self.now() >= job.expires_at:
            raise JobExpired()