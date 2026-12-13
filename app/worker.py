import logging
import os
from contextlib import asynccontextmanager
from typing import Literal
from uuid import UUID

import ydb
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import FastAPI, Request, Response
from pydantic import BaseModel, Field, ValidationError

from .cloud import JobQueue, cloud_lifespan
from .jobs import JobStatus, JobStore
from .pipeline import Pipeline
from .storage import InvalidObjectKey, JobStorage

logger = logging.getLogger(__name__)
TIMER_EVENT = "yandex.cloud.events.serverless.triggers.TimerMessage"
QUEUE_EVENT = "yandex.cloud.events.messagequeue.QueueMessage"


class EventMetadata(BaseModel):
    event_type: Literal[
        "yandex.cloud.events.serverless.triggers.TimerMessage",
        "yandex.cloud.events.messagequeue.QueueMessage",
    ]


class QueueMessage(BaseModel):
    body: str


class EventDetails(BaseModel):
    message: QueueMessage | None = None


class EventMessage(BaseModel):
    event_metadata: EventMetadata
    details: EventDetails = Field(default_factory=EventDetails)


class TriggerEvent(BaseModel):
    messages: list[EventMessage] = Field(min_length=1)


class QueueJob(BaseModel):
    job_id: UUID
    stage_version: int = Field(strict=True, ge=1, le=(1 << 64) - 1)


@asynccontextmanager
async def lifespan(app: FastAPI):
    folder_id = os.environ["YC_FOLDER_ID"]
    async with cloud_lifespan(app) as services:
        pipeline = Pipeline(
            services["jobs"], services["queue"], services["storage"], services["credentials"], folder_id,
        )
        yield {**services, "pipeline": pipeline}


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.post("/", status_code=204)
def handle_trigger(request: Request, event: TriggerEvent) -> Response:
    failed = False
    has_timer = any(message.event_metadata.event_type == TIMER_EVENT for message in event.messages)
    if has_timer:
        failed = not _run_maintenance(request.state.jobs, request.state.queue, request.state.storage)

    for event_message in event.messages:
        if event_message.event_metadata.event_type != QUEUE_EVENT:
            continue
        message = event_message.details.message
        if message is None:
            logger.warning("Queue event has no message body")
            continue
        try:
            job = QueueJob.model_validate_json(message.body)
        except ValidationError:
            logger.warning("Ignoring malformed queue message")
            continue
        request.state.pipeline.run(str(job.job_id), job.stage_version)

    return Response(status_code=503 if failed else 204)


def _run_maintenance(jobs: JobStore, queue: JobQueue, storage: JobStorage) -> bool:
    jobs.expire_overdue()
    failed = False
    for job_id, version in jobs.list_due():
        if not queue.publish(job_id, version):
            failed = True

    for job in jobs.list_for_cleanup():
        try:
            keep_pdf = None
            if job.status == JobStatus.SUCCEEDED:
                if not job.pdf_key:
                    raise InvalidObjectKey("Successful job has no PDF key")
                keep_pdf = job.pdf_key
            storage.clean_job(job.job_id, keep_pdf=keep_pdf)
            jobs.mark_files_cleaned(job.job_id)
        except (BotoCoreError, ClientError, ydb.Error, InvalidObjectKey) as error:
            logger.warning("Could not clean job %s (%s)", job.job_id, type(error).__name__)
            failed = True

    return not failed
