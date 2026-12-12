import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo

import ydb
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from .cloud import JobQueue, PdfStorage, web_services
from .jobs import INITIAL_STAGE_VERSION, JobStatus, JobStore

logger = logging.getLogger(__name__)
templates = Jinja2Templates(directory=Path(__file__).with_name("templates"))

NO_STORE = {"Cache-Control": "no-store"}
MOSCOW = ZoneInfo("Europe/Moscow")
STATUS_LABELS = {
    JobStatus.QUEUED: "В очереди",
    JobStatus.PROCESSING: "В обработке",
    JobStatus.SUCCEEDED: "Успешно завершено",
    JobStatus.FAILED: "Ошибка",
}


def format_creation_time(value: datetime) -> str:
    return value.astimezone(MOSCOW).strftime("%d.%m.%Y %H:%M")


templates.env.filters["creation_time"] = format_creation_time


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[dict[str, JobStore | JobQueue | PdfStorage]]:
    with web_services() as services:
        yield services


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/")
def show_form(request: Request) -> Response:
    return templates.TemplateResponse(request, "form.html", headers=NO_STORE)


@app.post("/jobs")
def create_job(
    request: Request,
    title: Annotated[str, Form()] = "",
    source_url: Annotated[str, Form()] = "",
) -> Response:
    missing_title = not title.strip()
    missing_source = not source_url.strip()
    if missing_title or missing_source:
        return templates.TemplateResponse(
            request,
            "form.html",
            context={
                "title": title,
                "source_url": source_url,
                "missing_title": missing_title,
                "missing_source": missing_source,
                "error": "Заполните название лекции и ссылку на видео.",
            },
            status_code=400,
            headers=NO_STORE,
        )

    jobs: JobStore = request.state.jobs
    queue: JobQueue = request.state.queue
    job_id = jobs.create(title, source_url)
    try:
        queue.publish(job_id, INITIAL_STAGE_VERSION)
    except (BotoCoreError, ClientError) as error:
        # The due stage is already in YDB and can be dispatched by the timer.
        logger.warning("Could not enqueue job %s (%s)", job_id, type(error).__name__)

    return RedirectResponse("/jobs", status_code=303, headers=NO_STORE)


@app.get("/jobs")
def list_jobs(request: Request) -> Response:
    jobs: JobStore = request.state.jobs
    return templates.TemplateResponse(
        request,
        "jobs.html",
        context={"jobs": jobs.list(), "status_labels": STATUS_LABELS},
        headers=NO_STORE,
    )


@app.get("/jobs/{job_id}/pdf")
def download_pdf(request: Request, job_id: UUID) -> Response:
    jobs: JobStore = request.state.jobs
    pdf: PdfStorage = request.state.pdf
    job = jobs.get(str(job_id))
    if job is None or job.status != JobStatus.SUCCEEDED or not job.pdf_key:
        raise HTTPException(404, "Конспект недоступен.", headers=NO_STORE)

    url = pdf.download_url(job.job_id, job.pdf_key)
    return RedirectResponse(url, status_code=303, headers=NO_STORE)


@app.exception_handler(ydb.Error)
async def handle_ydb_error(_: Request, error: ydb.Error) -> PlainTextResponse:
    logger.warning("Could not access jobs in YDB (%s)", type(error).__name__)
    return PlainTextResponse("Хранилище задач временно недоступно.", status_code=503, headers=NO_STORE)
