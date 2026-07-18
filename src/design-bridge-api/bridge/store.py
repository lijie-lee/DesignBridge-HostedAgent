import json
import os
import threading
from dataclasses import replace
from datetime import datetime

from .jobs import ConcurrentUpdate, JobRecord


class InMemoryJobStore:
    def __init__(self):
        self._jobs: dict[str, JobRecord] = {}
        self._companion_heartbeat: datetime | None = None
        self._lock = threading.Lock()

    def set_companion_heartbeat(self, seen_at: datetime) -> None:
        with self._lock:
            self._companion_heartbeat = seen_at

    def get_companion_heartbeat(self) -> datetime | None:
        with self._lock:
            return self._companion_heartbeat

    def create(self, job: JobRecord) -> bool:
        with self._lock:
            if job.code in self._jobs:
                return False
            self._jobs[job.code] = job
            return True

    def get(self, code: str) -> JobRecord | None:
        with self._lock:
            return self._jobs.get(code)

    def list_jobs(self) -> list[JobRecord]:
        with self._lock:
            return list(self._jobs.values())

    def replace(self, job: JobRecord, expected_version) -> None:
        with self._lock:
            current = self._jobs.get(job.code)
            if current is None or current.version != expected_version:
                raise ConcurrentUpdate()
            self._jobs[job.code] = replace(job, version=current.version + 1)


class AzureTableJobStore:
    def __init__(self, table_name: str = "figmadesignjobs"):
        from azure.data.tables import TableServiceClient

        endpoint = os.getenv("TABLE_STORAGE_ENDPOINT")
        connection_string = os.getenv("AzureWebJobsStorage")
        if endpoint:
            from azure.identity import DefaultAzureCredential

            service = TableServiceClient(
                endpoint, credential=DefaultAzureCredential()
            )
            self.table = service.get_table_client(table_name)
        elif connection_string:
            service = TableServiceClient.from_connection_string(connection_string)
            self.table = service.create_table_if_not_exists(table_name)
        else:
            raise RuntimeError(
                "TABLE_STORAGE_ENDPOINT or AzureWebJobsStorage must be configured"
            )

    def create(self, job: JobRecord) -> bool:
        from azure.core.exceptions import ResourceExistsError

        try:
            self.table.create_entity(self._to_entity(job))
            return True
        except ResourceExistsError:
            return False

    def set_companion_heartbeat(self, seen_at: datetime) -> None:
        self.table.upsert_entity(
            {
                "PartitionKey": "metadata",
                "RowKey": "official-figma-companion",
                "seen_at": seen_at,
            },
            mode="replace",
        )

    def get_companion_heartbeat(self) -> datetime | None:
        from azure.core.exceptions import ResourceNotFoundError

        try:
            entity = self.table.get_entity(
                "metadata", "official-figma-companion"
            )
        except ResourceNotFoundError:
            return None
        value = entity.get("seen_at")
        return datetime.fromisoformat(value) if isinstance(value, str) else value

    def get(self, code: str) -> JobRecord | None:
        from azure.core.exceptions import ResourceNotFoundError

        try:
            entity = self.table.get_entity("jobs", code)
        except ResourceNotFoundError:
            return None
        return self._from_entity(entity)

    def list_jobs(self) -> list[JobRecord]:
        entities = self.table.query_entities("PartitionKey eq 'jobs'")
        return [self._from_entity(entity) for entity in entities]

    def replace(self, job: JobRecord, expected_version) -> None:
        from azure.core import MatchConditions
        from azure.core.exceptions import HttpResponseError, ResourceModifiedError

        entity = self._to_entity(job)
        try:
            self.table.update_entity(
                entity,
                mode="replace",
                etag=expected_version,
                match_condition=MatchConditions.IfNotModified,
            )
        except (ResourceModifiedError, HttpResponseError) as error:
            raise ConcurrentUpdate() from error

    @staticmethod
    def _to_entity(job: JobRecord) -> dict:
        return {
            "PartitionKey": "jobs",
            "RowKey": job.code,
            "command": json.dumps(job.command, separators=(",", ":")),
            "created_at": job.created_at,
            "expires_at": job.expires_at,
            "claim_token": job.claim_token,
            "claimed_at": job.claimed_at,
            "completed_at": job.completed_at,
            "result": json.dumps(job.result, separators=(",", ":"))
            if job.result is not None
            else None,
        }

    @staticmethod
    def _from_entity(entity: dict) -> JobRecord:
        def timestamp(name):
            value = entity.get(name)
            return datetime.fromisoformat(value) if isinstance(value, str) else value

        return JobRecord(
            code=entity["RowKey"],
            command=json.loads(entity["command"]),
            created_at=timestamp("created_at"),
            expires_at=timestamp("expires_at"),
            claim_token=entity.get("claim_token"),
            claimed_at=timestamp("claimed_at"),
            completed_at=timestamp("completed_at"),
            result=json.loads(entity["result"]) if entity.get("result") else None,
            version=entity.metadata["etag"],
        )