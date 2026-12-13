import json
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass

import boto3
import ydb
import ydb.iam
from botocore.client import BaseClient
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from ydb.credentials import Credentials

from .jobs import JobStore
from .storage import STORAGE_ENDPOINT, JobStorage

logger = logging.getLogger(__name__)
QUEUE_ENDPOINT = "https://message-queue.api.cloud.yandex.net"


@dataclass(frozen=True, slots=True)
class JobQueue:
    client: BaseClient
    url: str

    def publish(self, job_id: str, stage_version: int) -> bool:
        try:
            self.client.send_message(
                QueueUrl=self.url,
                MessageBody=json.dumps({"job_id": job_id, "stage_version": stage_version}),
            )
        except (BotoCoreError, ClientError) as error:
            logger.warning("Could not enqueue job %s (%s)", job_id, type(error).__name__)
            return False
        return True


@asynccontextmanager
async def cloud_lifespan(
    _: object,
) -> AsyncIterator[dict[str, JobStore | JobQueue | JobStorage | Credentials]]:
    endpoint = os.environ["YDB_ENDPOINT"]
    database = os.environ["YDB_DATABASE"]
    table_name = os.environ["YDB_JOBS_TABLE"]
    queue_url = os.environ["YMQ_QUEUE_URL"]
    bucket_name = os.environ["OBJECT_STORAGE_BUCKET"]
    token = os.environ.get("YDB_TOKEN")
    credentials = (
        ydb.AccessTokenCredentials(token) if token else ydb.iam.MetadataUrlCredentials()
    )

    session = boto3.Session(
        aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
        region_name="ru-central1",
    )
    queue_config = Config(
        connect_timeout=1,
        read_timeout=2,
        retries={"mode": "standard", "total_max_attempts": 1},
    )
    storage_config = Config(
        signature_version="s3v4",
        s3={"addressing_style": "path"},
        connect_timeout=2,
        read_timeout=10,
        retries={"mode": "standard", "total_max_attempts": 2},
        request_checksum_calculation="when_required",
        response_checksum_validation="when_required",
    )

    with (
        ydb.Driver(endpoint=endpoint, database=database, credentials=credentials) as driver,
        ydb.QuerySessionPool(driver) as pool,
        closing(session.client("sqs", endpoint_url=QUEUE_ENDPOINT, config=queue_config)) as queue,
        closing(session.client("s3", endpoint_url=STORAGE_ENDPOINT, config=storage_config)) as storage,
    ):
        driver.wait(timeout=5, fail_fast=True)
        yield {
            "jobs": JobStore(pool, table_name, use_indexes=os.environ.get("YDB_USE_INDEXES") == "true"),
            "queue": JobQueue(queue, queue_url),
            "storage": JobStorage(storage, bucket_name),
            "credentials": credentials,
        }
