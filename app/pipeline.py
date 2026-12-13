import logging
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

import requests
import ydb
from boto3.exceptions import S3UploadFailedError
from botocore.exceptions import BotoCoreError, ClientError
from ydb.credentials import YDB_AUTH_TICKET_HEADER, Credentials

from .ai import YandexAI
from .cloud import JobQueue
from .jobs import DEADLINE_ERROR, JobStore, Stage, Work
from .media import download_video, extract_audio, render_pdf
from .processing import Budget, ProcessingError
from .storage import JobStorage

logger = logging.getLogger(__name__)
_MAX_ATTEMPTS = 3


class Pipeline:
    def __init__(
        self, jobs: JobStore, queue: JobQueue, storage: JobStorage,
        credentials: Credentials, folder_id: str,
    ):
        self.jobs = jobs
        self.queue = queue
        self.storage = storage
        self.credentials = credentials
        self.folder_id = folder_id

    def run(self, job_id: str, stage_version: int) -> None:
        work = self.jobs.claim(job_id, stage_version)
        if work is None:
            return
        if work.attempts > _MAX_ATTEMPTS:
            self.jobs.finish(work, error_message="Исчерпаны попытки обработки задачи.")
            return

        budget = Budget(work.deadline_at)
        try:
            with requests.Session() as http:
                match work.stage:
                    case Stage.PREPARE:
                        self._prepare(work, http, budget)
                    case Stage.SUBMIT:
                        self._submit(work, self._ai(http, budget))
                    case Stage.RECOGNIZE:
                        self._recognize(work, self._ai(http, budget), budget)
                    case Stage.SUMMARIZE:
                        self._summarize(work, self._ai(http, budget), budget)
        except ydb.Error:
            raise
        except ProcessingError as error:
            self._handle_error(work, error)
        except (BotoCoreError, ClientError, S3UploadFailedError) as error:
            logger.warning("Storage call failed for job %s (%s)", job_id, type(error).__name__)
            self._handle_error(work, ProcessingError("Не удалось обработать файлы задачи.", retryable=True))
        except Exception as error:
            logger.error("Job %s failed at %s (%s)", job_id, work.stage, type(error).__name__)
            self.jobs.finish(work, error_message="Не удалось обработать задачу.")

    def _prepare(self, work: Work, http: requests.Session, budget: Budget) -> None:
        with download_video(http, work.source_url, budget) as source:
            video_key = self.storage.upload_temporary(
                work.job_id, work.lease_token, "video.mp4", source, "video/mp4",
            )
        video_url = self.storage.temporary_url(work.job_id, video_key)
        with TemporaryDirectory(prefix="lecture-audio-") as directory:
            keys = []
            for path in extract_audio(video_url, Path(directory), budget):
                budget.remaining()
                with path.open("rb") as audio:
                    keys.append(self.storage.upload_temporary(
                        work.job_id, work.lease_token, path.name, audio, "audio/ogg",
                    ))
                path.unlink()
        work.progress.audio_keys = keys
        self._advance(work, Stage.SUBMIT)

    def _submit(self, work: Work, ai: YandexAI) -> None:
        progress = work.progress
        key = progress.audio_keys[len(progress.operation_ids)]
        operation = ai.start_recognition(self.storage.temporary_uri(work.job_id, key))
        progress.operation_ids.append(operation)
        stage = Stage.SUBMIT if len(progress.operation_ids) < len(progress.audio_keys) else Stage.RECOGNIZE
        self._advance(work, stage, delay=20 if stage == Stage.RECOGNIZE else 0)

    def _recognize(self, work: Work, ai: YandexAI, budget: Budget) -> None:
        progress = work.progress
        operation = progress.operation_ids[len(progress.transcript_keys)]
        if not ai.recognition_ready(operation):
            self._advance(work, Stage.RECOGNIZE, delay=30)
            return
        transcript = ai.transcript(operation).strip()
        budget.remaining()
        key = self.storage.upload_temporary(
            work.job_id, work.lease_token, "transcript.txt", BytesIO(transcript.encode("utf-8")),
            "text/plain; charset=utf-8",
        )
        progress.transcript_keys.append(key)
        stage = (
            Stage.RECOGNIZE if len(progress.transcript_keys) < len(progress.operation_ids) else Stage.SUMMARIZE
        )
        self._advance(work, stage)

    def _summarize(self, work: Work, ai: YandexAI, budget: Budget) -> None:
        fragments = []
        for key in work.progress.transcript_keys:
            budget.remaining()
            fragments.append(self.storage.read_transcript(work.job_id, key))
        transcript = "\n".join(fragments).strip()
        if not transcript:
            raise ProcessingError("В аудиодорожке не удалось распознать речь.")
        summary = ai.summarize(transcript)
        budget.remaining()
        with render_pdf(work.title, summary) as pdf:
            key = self.storage.upload_pdf(work.job_id, work.lease_token, pdf)
        self.jobs.finish(work, pdf_key=key)

    def _ai(self, http: requests.Session, budget: Budget) -> YandexAI:
        budget.remaining()
        try:
            token = dict(self.credentials.auth_metadata())[YDB_AUTH_TICKET_HEADER]
        except (KeyError, ydb.Error, RuntimeError) as error:
            raise ProcessingError("Не удалось авторизоваться в Yandex Cloud.", retryable=True) from error
        return YandexAI(http, budget, token, self.folder_id)

    def _advance(self, work: Work, stage: Stage, *, delay: int = 0, retry: bool = False) -> None:
        version = self.jobs.advance(work, stage, delay=delay, retry=retry)
        if version is not None and not delay:
            self.queue.publish(work.job_id, version)

    def _handle_error(self, work: Work, error: ProcessingError) -> None:
        delay = 10 * (2 ** work.attempts)
        deadline_allows_retry = datetime.now(UTC) + timedelta(seconds=delay) < work.deadline_at
        if error.retryable and work.attempts < _MAX_ATTEMPTS and deadline_allows_retry:
            self._advance(work, work.stage, delay=delay, retry=True)
            return
        message = DEADLINE_ERROR if datetime.now(UTC) >= work.deadline_at else str(error)
        self.jobs.finish(work, error_message=message)
