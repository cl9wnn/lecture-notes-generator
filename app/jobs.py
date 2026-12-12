import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from uuid import uuid4

import ydb

INITIAL_STAGE_VERSION = 1
JOB_TIMEOUT = timedelta(minutes=13)


class JobStatus(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class Job:
    job_id: str
    title: str
    source_url: str
    created_at: datetime
    status: JobStatus
    error_message: str | None
    pdf_key: str | None


class JobStore:
    _columns = "job_id, title, source_url, created_at, status, error_message, pdf_key"

    def __init__(self, pool: ydb.QuerySessionPool, table_name: str):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", table_name):
            raise ValueError("Invalid YDB_JOBS_TABLE name")
        self._pool = pool
        self._table = f"`{table_name}`"
        self._retries = ydb.RetrySettings(
            max_retries=2, idempotent=True, max_session_acquire_timeout=3
        )

    def create(self, title: str, source_url: str) -> str:
        job_id = str(uuid4())
        created_at = datetime.now(UTC)
        # A retry after an uncertain commit must preserve any work already done.
        self._execute(
            f"""
            DECLARE $job_id AS Utf8;
            DECLARE $title AS Utf8;
            DECLARE $source_url AS Utf8;
            DECLARE $created_at AS Timestamp;
            DECLARE $deadline_at AS Timestamp;
            DECLARE $status AS Utf8;
            DECLARE $stage_version AS Uint64;

            INSERT INTO {self._table}
            SELECT
                $job_id AS job_id,
                $title AS title,
                $source_url AS source_url,
                $created_at AS created_at,
                $status AS status,
                "prepare"u AS stage,
                $stage_version AS stage_version,
                0u AS attempts,
                $created_at AS next_run_at,
                $deadline_at AS deadline_at
            WHERE NOT EXISTS (
                SELECT job_id FROM {self._table} WHERE job_id = $job_id
            );
            """,
            {
                "$job_id": job_id,
                "$title": title,
                "$source_url": source_url,
                "$created_at": (created_at, ydb.PrimitiveType.Timestamp),
                "$deadline_at": (created_at + JOB_TIMEOUT, ydb.PrimitiveType.Timestamp),
                "$status": JobStatus.QUEUED.value,
                "$stage_version": (INITIAL_STAGE_VERSION, ydb.PrimitiveType.Uint64),
            },
        )
        return job_id

    def list(self) -> list[Job]:
        results = self._execute(
            f"""
            SELECT {self._columns} FROM {self._table}
            ORDER BY created_at DESC, job_id DESC;
            """,
        )
        return [self._to_job(row) for row in results[0].rows]

    def get(self, job_id: str) -> Job | None:
        results = self._execute(
            f"""
            DECLARE $job_id AS Utf8;

            SELECT {self._columns} FROM {self._table} WHERE job_id = $job_id;
            """,
            {"$job_id": job_id},
        )
        rows = results[0].rows
        return self._to_job(rows[0]) if rows else None

    def _execute(self, query: str, parameters: dict | None = None):
        return self._pool.execute_with_retries(
            query,
            parameters,
            retry_settings=self._retries,
            settings=ydb.BaseRequestSettings().with_timeout(4),
        )

    @staticmethod
    def _to_job(row) -> Job:
        return Job(
            job_id=row.job_id,
            title=row.title,
            source_url=row.source_url,
            created_at=row.created_at.replace(tzinfo=UTC),
            status=JobStatus(row.status),
            error_message=row.error_message,
            pdf_key=row.pdf_key,
        )
