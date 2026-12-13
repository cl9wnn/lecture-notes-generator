import os
import re
import subprocess
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from xml.sax.saxutils import escape

import requests
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate
from urllib3.exceptions import HTTPError

from .processing import Budget, ProcessingError, check_status, read_json, send

_DISK_API = "https://cloud-api.yandex.net/v1/disk/public/resources"
_DISK_HOSTS = {"yadi.sk", "disk.yandex.ru", "disk.yandex.com", "disk.yandex.kz", "disk.yandex.by"}
_DOWNLOAD_SUFFIXES = (".yandex.ru", ".yandex.net", ".yandex.com", ".yandex.kz", ".yandex.by")
_DISK_ERROR = "Не удалось получить видео с Яндекс Диска."
_UNAVAILABLE = "Файл по ссылке недоступен."
_INVALID_LINK = "Некорректная ссылка на видеофайл."
_MAX_LOCAL_AUDIO = 384 * 1024 * 1024


class _VideoStream:
    def __init__(self, response: requests.Response, budget: Budget):
        self._stream = response.raw
        self._budget = budget

    def read(self, size: int = -1) -> bytes:
        self._budget.remaining()
        try:
            data = self._stream.read(size)
        except (HTTPError, OSError) as error:
            raise ProcessingError(_DISK_ERROR, retryable=True) from error
        self._budget.remaining()
        return data


@contextmanager
def download_video(http: requests.Session, source_url: str, budget: Budget):
    public_key = source_url.strip()
    try:
        parsed = urlsplit(public_key)
        valid = (
            parsed.scheme in {"http", "https"}
            and parsed.hostname in _DISK_HOSTS
            and parsed.netloc.lower() == parsed.hostname
            and parsed.path not in {"", "/"}
        )
    except ValueError as error:
        raise ProcessingError(_INVALID_LINK) from error
    if not valid:
        raise ProcessingError(_INVALID_LINK)

    params = {"public_key": public_key}
    with send(http, budget, "GET", _DISK_API, _DISK_ERROR, params=params) as response:
        if response.status_code == 400:
            raise ProcessingError(_INVALID_LINK)
        metadata = _disk_json(response)
    if metadata.get("type") != "file" or metadata.get("mime_type") != "video/mp4":
        raise ProcessingError("Ссылка должна вести на видеофайл в формате MP4.")

    with send(http, budget, "GET", f"{_DISK_API}/download", _DISK_ERROR, params=params) as response:
        href = _disk_json(response).get("href")
    if not isinstance(href, str):
        raise ProcessingError(_DISK_ERROR, retryable=True)

    for _ in range(5):
        _check_download_url(href)
        with send(
            http, budget, "GET", href, _DISK_ERROR, stream=True,
            headers={"Accept-Encoding": "identity"},
        ) as response:
            if response.is_redirect:
                href = urljoin(href, response.headers["Location"])
                continue
            if response.status_code in {403, 404, 410}:
                raise ProcessingError(_UNAVAILABLE)
            check_status(response, _DISK_ERROR)
            yield _VideoStream(response, budget)
            return
    raise ProcessingError(_DISK_ERROR, retryable=True)


def _disk_json(response: requests.Response) -> dict:
    if response.status_code in {401, 403, 404, 410}:
        raise ProcessingError(_UNAVAILABLE)
    return read_json(response, _DISK_ERROR)


def _check_download_url(url: str) -> None:
    try:
        parsed = urlsplit(url)
        allowed = (
            parsed.scheme == "https"
            and parsed.hostname is not None
            and parsed.hostname.endswith(_DOWNLOAD_SUFFIXES)
            and parsed.netloc.lower() in {parsed.hostname, f"{parsed.hostname}:443"}
        )
    except ValueError as error:
        raise ProcessingError(_DISK_ERROR) from error
    if not allowed:
        raise ProcessingError(_DISK_ERROR)


def extract_audio(video_url: str, directory: Path, budget: Budget) -> list[Path]:
    command = [
        os.environ.get("FFMPEG_PATH", "ffmpeg"),
        "-nostdin", "-hide_banner", "-loglevel", "error",
        "-rw_timeout", "15000000", "-protocol_whitelist", "file,https,tls,tcp,crypto",
        "-f", "mov", "-i", video_url, "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "48000",
        "-c:a", "libopus", "-b:a", "32k", "-vbr", "off", "-f", "segment",
        "-segment_time", "1800", "-segment_format", "ogg", str(directory / "audio-%06d.ogg"),
    ]
    budget.remaining()
    try:
        process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as error:
        raise ProcessingError("Не удалось запустить FFmpeg.") from error

    try:
        while process.poll() is None:
            try:
                process.wait(timeout=min(1, budget.remaining()))
            except subprocess.TimeoutExpired:
                if sum(path.stat().st_size for path in directory.glob("audio-*.ogg")) >= _MAX_LOCAL_AUDIO:
                    raise ProcessingError("Аудиодорожка превышает доступный объём временных файлов.")
        budget.remaining()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()

    chunks = sorted(path for path in directory.glob("audio-*.ogg") if path.stat().st_size)
    if process.returncode != 0 or not chunks:
        raise ProcessingError("Не удалось извлечь аудиодорожку из видео.")
    if sum(path.stat().st_size for path in chunks) >= _MAX_LOCAL_AUDIO:
        raise ProcessingError("Аудиодорожка превышает доступный объём временных файлов.")
    return chunks


def render_pdf(title: str, summary: str) -> BytesIO:
    font = "LectureSans"
    font_path = os.environ.get("PDF_FONT_PATH", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    pdfmetrics.registerFont(TTFont(font, font_path))
    heading = ParagraphStyle(
        "LectureTitle", fontName=font, fontSize=20, leading=27,
        textColor=colors.HexColor("#17243b"), spaceAfter=18,
    )
    body = ParagraphStyle("LectureBody", fontName=font, fontSize=11, leading=17, spaceAfter=9)
    content = [Paragraph(_pdf_text(title), heading)]
    content.extend(Paragraph(_pdf_text(line), body) for line in summary.splitlines() if line.strip())
    output = BytesIO()
    SimpleDocTemplate(output, pagesize=A4, title=title).build(content)
    return output


def _pdf_text(value: str) -> str:
    return escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", value))
