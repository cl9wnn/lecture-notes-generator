from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from uuid import uuid4

import ydb

INITIAL_STAGE_VERSION = 1
JOB_TIMEOUT = timedelta(minutes=13)
WORK_LEASE = timedelta(seconds=330)
DEADLINE_ERROR = "Истекло время обработки задачи."


class JobStatus(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class Stage(StrEnum):
    PREPARE = "prepare"
    SUBMIT = "submit"
    RECOGNIZE = "recognize"
    SUMMARIZE = "summarize"


@dataclass(slots=True)
class Progress:
    audio_keys: list[str] = field(default_factory=list)
    operation_ids: list[str] = field(default_factory=list)
    transcript_keys: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class Work:
    job_id: str
    title: str
    source_url: str
    stage: Stage
    stage_version: int
    lease_token: str
    deadline_at: datetime
    attempts: int
    progress: Progress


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
    _active = 'status IN ("queued"u, "processing"u)'
    _due = """
        next_run_at <= CurrentUtcTimestamp()
        AND deadline_at > CurrentUtcTimestamp()
    """
    _idle = "(lease_until IS NULL OR lease_until <= CurrentUtcTimestamp())"
    _owned = """
        job_id = $job_id AND stage_version = $version AND lease_token = $lease
        AND status = "processing"u AND lease_until > CurrentUtcTimestamp()
        AND deadline_at > CurrentUtcTimestamp()
    """
    _declare_lease = """
        DECLARE $job_id AS Utf8;
        DECLARE $version AS Uint64;
        DECLARE $lease AS Utf8;
    """
    _needs_cleanup = """
        status IN ("succeeded"u, "failed"u)
        AND files_cleaned_at IS NULL
        AND (lease_until IS NULL OR lease_until <= CurrentUtcTimestamp())
    """

    def __init__(self, pool: ydb.QuerySessionPool, table_name: str, *, use_indexes: bool = False):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", table_name):
            raise ValueError("Invalid YDB_JOBS_TABLE name")
        self._pool = pool
        self._table_name = table_name
        self._table = f"`{table_name}`"
        self._use_indexes = use_indexes
        self._retries = ydb.RetrySettings(
            max_retries=2, idempotent=True, max_session_acquire_timeout=3
        )

    def create(self, title: str, source_url: str) -> str:
        job_id = str(uuid4())
        created_at = datetime.now(UTC)
        try:
            self._execute(
                f"""
                DECLARE $job_id AS Utf8;
                DECLARE $title AS Utf8;
                DECLARE $source_url AS Utf8;
                DECLARE $created_at AS Timestamp;
                DECLARE $deadline_at AS Timestamp;
                DECLARE $status AS Utf8;
                DECLARE $stage_version AS Uint64;

                INSERT INTO {self._table} (
                    job_id, title, source_url, created_at, status, stage,
                    stage_version, attempts, next_run_at, deadline_at
                )
                VALUES (
                    $job_id, $title, $source_url, $created_at, $status, "prepare"u,
                    $stage_version, 0u, $created_at, $deadline_at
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
        except ydb.PreconditionFailed:
            # A retry after an uncertain commit can see the row inserted by the first attempt.
            existing = self.get(job_id)
            if (
                existing is None
                or existing.created_at != created_at
                or existing.title != title
                or existing.source_url != source_url
            ):
                raise
        return job_id

    def list(self) -> list[Job]:
        results = self._execute(
            f"""
            SELECT {self._columns} FROM {self._index_view("created")}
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

    def claim(self, job_id: str, version: int) -> Work | None:
        lease_token = str(uuid4())
        until = datetime.now(UTC) + WORK_LEASE
        results = self._execute(
            f"""
            {self._declare_lease}
            DECLARE $until AS Timestamp;

            UPDATE {self._table}
            SET status = "processing"u, lease_token = $lease, lease_until = $until,
                attempts = IF(COALESCE(lease_token = $lease, false), attempts, attempts + 1u)
            WHERE job_id = $job_id AND stage_version = $version AND {self._active}
                AND {self._due} AND ({self._idle} OR lease_token = $lease)
            RETURNING title, source_url, stage, deadline_at, attempts, progress;
            """,
            {
                "$job_id": job_id,
                "$version": (version, ydb.PrimitiveType.Uint64),
                "$lease": lease_token,
                "$until": (until, ydb.PrimitiveType.Timestamp),
            },
        )
        rows = results[0].rows if results else []
        if not rows:
            return None
        row = rows[0]
        return Work(
            job_id=job_id,
            title=row.title,
            source_url=row.source_url,
            stage=Stage(row.stage),
            stage_version=version,
            lease_token=lease_token,
            deadline_at=row.deadline_at.replace(tzinfo=UTC),
            attempts=row.attempts,
            progress=Progress(**json.loads(row.progress)) if row.progress else Progress(),
        )

    def advance(
        self, work: Work, stage: Stage, *, delay: int = 0, retry: bool = False
    ) -> int | None:
        next_run = datetime.now(UTC) + timedelta(seconds=delay)
        results = self._execute(
            f"""
            {self._declare_lease}
            DECLARE $stage AS Utf8;
            DECLARE $progress AS Utf8;
            DECLARE $next_run AS Timestamp;
            DECLARE $retry AS Bool;

            UPDATE {self._table}
            SET stage = $stage, stage_version = stage_version + 1ul, progress = $progress,
                next_run_at = $next_run, attempts = IF($retry, attempts, 0u),
                lease_until = NULL, lease_token = NULL
            WHERE {self._owned}
            RETURNING stage_version;
            """,
            {
                **self._lease_parameters(work),
                "$stage": stage.value,
                "$progress": json.dumps(asdict(work.progress)),
                "$next_run": (next_run, ydb.PrimitiveType.Timestamp),
                "$retry": retry,
            },
        )
        rows = results[0].rows if results else []
        return rows[0].stage_version if rows else None

    def finish(
        self, work: Work, *, pdf_key: str | None = None, error_message: str | None = None
    ) -> None:
        if (pdf_key is None) == (error_message is None):
            raise ValueError("Exactly one of pdf_key and error_message is required")
        status = JobStatus.SUCCEEDED if pdf_key is not None else JobStatus.FAILED
        optional_text = ydb.OptionalType(ydb.PrimitiveType.Utf8)
        self._execute(
            f"""
            {self._declare_lease}
            DECLARE $status AS Utf8;
            DECLARE $pdf AS Optional<Utf8>;
            DECLARE $error AS Optional<Utf8>;

            UPDATE {self._table}
            SET status = $status, pdf_key = $pdf, error_message = $error,
                next_run_at = NULL, lease_until = NULL, lease_token = NULL, progress = NULL
            WHERE {self._owned};
            """,
            {
                **self._lease_parameters(work),
                "$status": status.value,
                "$pdf": (pdf_key, optional_text),
                "$error": (error_message, optional_text),
            },
        )

    def expire_overdue(self) -> None:
        # Preserve the lease so cleanup waits for any in-flight writes to finish.
        self._execute(
            f"""
            DECLARE $error AS Utf8;

            UPDATE {self._table}
            SET status = "failed"u, error_message = $error, next_run_at = NULL, progress = NULL
            WHERE {self._active} AND deadline_at <= CurrentUtcTimestamp();
            """,
            {"$error": DEADLINE_ERROR},
        )

    def list_due(self) -> list[tuple[str, int]]:
        results = self._execute(
            f"""
            SELECT job_id, stage_version FROM {self._index_view("due")}
            WHERE {self._active} AND {self._due} AND {self._idle}
            ORDER BY next_run_at, job_id
            LIMIT 20;
            """,
        )
        return [(row.job_id, row.stage_version) for row in results[0].rows]

    def list_for_cleanup(self) -> list[Job]:
        results = self._execute(
            f"""
            SELECT {self._columns} FROM {self._index_view("cleanup")}
            WHERE {self._needs_cleanup}
            ORDER BY created_at, job_id
            LIMIT 20;
            """,
        )
        return [self._to_job(row) for row in results[0].rows]

    def mark_files_cleaned(self, job_id: str) -> None:
        self._execute(
            f"""
            DECLARE $job_id AS Utf8;

            UPDATE {self._table}
            SET files_cleaned_at = CurrentUtcTimestamp()
            WHERE job_id = $job_id AND {self._needs_cleanup};
            """,
            {"$job_id": job_id},
        )

    def _execute(self, query: str, parameters: dict | None = None):
        return self._pool.execute_with_retries(
            query,
            parameters,
            retry_settings=self._retries,
            settings=ydb.BaseRequestSettings().with_timeout(4),
        )

    def _index_view(self, name: str) -> str:
        if self._use_indexes:
            return f"{self._table} VIEW `{self._table_name}-{name}`"
        return self._table

    @staticmethod
    def _lease_parameters(work: Work) -> dict:
        return {
            "$job_id": work.job_id,
            "$version": (work.stage_version, ydb.PrimitiveType.Uint64),
            "$lease": work.lease_token,
        }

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
