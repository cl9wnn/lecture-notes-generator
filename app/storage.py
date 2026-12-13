import re
from contextlib import closing
from dataclasses import dataclass
from typing import BinaryIO
from uuid import UUID

from boto3.s3.transfer import TransferConfig
from botocore.client import BaseClient
from botocore.exceptions import ClientError

STORAGE_ENDPOINT = "https://storage.yandexcloud.net"
_TRANSFER = TransferConfig(use_threads=False)
_KEY_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


class InvalidObjectKey(ValueError):
    pass


def _job_prefix(directory: str, job_id: str) -> str:
    try:
        canonical_id = str(UUID(job_id))
    except ValueError as error:
        raise InvalidObjectKey("Invalid job ID") from error
    if job_id != canonical_id:
        raise InvalidObjectKey("Invalid job ID")
    return f"{directory}/{job_id}/"


@dataclass(frozen=True, slots=True)
class JobStorage:
    client: BaseClient
    bucket: str

    def upload_temporary(
        self,
        job_id: str,
        attempt_id: str,
        name: str,
        source: BinaryIO,
        content_type: str,
    ) -> str:
        prefix = _job_prefix("tmp", job_id)
        if not _KEY_PART.fullmatch(attempt_id) or not _KEY_PART.fullmatch(name):
            raise InvalidObjectKey("Invalid temporary object name")
        key = f"{prefix}{attempt_id}/{name}"
        self.client.upload_fileobj(
            source,
            self.bucket,
            key,
            ExtraArgs={"ContentType": content_type},
            Config=_TRANSFER,
        )
        return key

    def upload_pdf(self, job_id: str, attempt_id: str, source: BinaryIO) -> str:
        """Store the complete PDF from a seekable file."""
        prefix = _job_prefix("pdf", job_id)
        if not _KEY_PART.fullmatch(attempt_id):
            raise InvalidObjectKey("Invalid PDF attempt ID")
        key = f"{prefix}{attempt_id}.pdf"
        source.seek(0)
        self.client.put_object(
            Bucket=self.bucket,
            Key=key,
            Body=source,
            ContentType="application/pdf",
        )
        return key

    def download_url(self, job_id: str, key: str) -> str:
        self._check_pdf_key(job_id, key)
        return self.client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self.bucket,
                "Key": key,
                "ResponseContentType": "application/pdf",
                "ResponseContentDisposition": f'attachment; filename="lecture-notes-{job_id}.pdf"',
            },
            ExpiresIn=300,
        )

    def temporary_url(self, job_id: str, key: str) -> str:
        self._check_temporary_key(job_id, key)
        return self.client.generate_presigned_url(
            "get_object", Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=300,
        )

    def temporary_uri(self, job_id: str, key: str) -> str:
        self._check_temporary_key(job_id, key)
        return f"{STORAGE_ENDPOINT}/{self.bucket}/{key}"

    def read_transcript(self, job_id: str, key: str) -> str:
        self._check_temporary_key(job_id, key)
        with closing(self.client.get_object(Bucket=self.bucket, Key=key)["Body"]) as body:
            return body.read().decode("utf-8")

    def clean_job(self, job_id: str, keep_pdf: str | None) -> None:
        if keep_pdf is not None:
            self._check_pdf_key(job_id, keep_pdf)

        temporary_prefix = _job_prefix("tmp", job_id)
        uploads = self.client.get_paginator("list_multipart_uploads")
        incomplete = [
            upload
            for page in uploads.paginate(Bucket=self.bucket, Prefix=temporary_prefix)
            for upload in page.get("Uploads", [])
        ]
        for upload in incomplete:
            try:
                self.client.abort_multipart_upload(
                    Bucket=self.bucket, Key=upload["Key"], UploadId=upload["UploadId"]
                )
            except ClientError as error:
                if error.response["Error"]["Code"] != "NoSuchUpload":
                    raise

        self._delete_prefix(temporary_prefix)
        self._delete_prefix(_job_prefix("pdf", job_id), keep_key=keep_pdf)

    def _delete_prefix(self, prefix: str, *, keep_key: str | None = None) -> None:
        objects = self.client.get_paginator("list_objects_v2")
        keys = [
            item["Key"]
            for page in objects.paginate(Bucket=self.bucket, Prefix=prefix)
            for item in page.get("Contents", [])
            if item["Key"] != keep_key
        ]
        for key in keys:
            self.client.delete_object(Bucket=self.bucket, Key=key)

    @staticmethod
    def _check_pdf_key(job_id: str, key: str) -> None:
        prefix = _job_prefix("pdf", job_id)
        if not key.startswith(prefix) or not key.endswith(".pdf"):
            raise InvalidObjectKey("PDF key does not belong to the job")
        if not _KEY_PART.fullmatch(key[len(prefix) : -len(".pdf")]):
            raise InvalidObjectKey("Invalid PDF object name")

    @staticmethod
    def _check_temporary_key(job_id: str, key: str) -> None:
        prefix = _job_prefix("tmp", job_id)
        parts = key.removeprefix(prefix).split("/")
        if not key.startswith(prefix) or len(parts) != 2 or not all(map(_KEY_PART.fullmatch, parts)):
            raise InvalidObjectKey("Invalid temporary object key")
