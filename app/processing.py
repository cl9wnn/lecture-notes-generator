from datetime import UTC, datetime
from time import monotonic

import requests


class ProcessingError(Exception):
    def __init__(self, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


class Budget:
    def __init__(self, deadline_at: datetime):
        task_seconds = (deadline_at - datetime.now(UTC)).total_seconds()
        self._end = monotonic() + min(230, task_seconds)

    def remaining(self) -> float:
        remaining = self._end - monotonic()
        if remaining <= 0:
            raise ProcessingError("Истекло время выполнения этапа.", retryable=True)
        return remaining


def send(
    http: requests.Session,
    budget: Budget,
    method: str,
    url: str,
    error_message: str,
    *,
    read_timeout: int = 20,
    **kwargs,
) -> requests.Response:
    remaining = budget.remaining()
    try:
        return http.request(
            method,
            url,
            timeout=(min(5, remaining), min(read_timeout, remaining)),
            allow_redirects=False,
            **kwargs,
        )
    except requests.RequestException as error:
        raise ProcessingError(error_message, retryable=True) from error


def check_status(response: requests.Response, error_message: str) -> None:
    status = response.status_code
    if not 200 <= status < 300:
        raise ProcessingError(error_message, retryable=status in {408, 429} or status >= 500)


def read_json(response: requests.Response, error_message: str) -> dict:
    check_status(response, error_message)
    try:
        data = response.json()
    except ValueError as error:
        raise ProcessingError(error_message, retryable=True) from error
    if not isinstance(data, dict):
        raise ProcessingError(error_message, retryable=True)
    return data
