import os
import re
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from xml.sax.saxutils import escape, quoteattr

import requests
from markdown_it import MarkdownIt
from markdown_it.tree import SyntaxTreeNode
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    Flowable,
    HRFlowable,
    ListFlowable,
    ListItem,
    Paragraph,
    Preformatted,
    SimpleDocTemplate,
)
from urllib3.exceptions import HTTPError

from .processing import Budget, ProcessingError, check_status, read_json, send

_DISK_API = "https://cloud-api.yandex.net/v1/disk/public/resources"
_DISK_HOSTS = {"yadi.sk", "disk.yandex.ru", "disk.yandex.com", "disk.yandex.kz", "disk.yandex.by"}
_DOWNLOAD_SUFFIXES = (".yandex.ru", ".yandex.net", ".yandex.com", ".yandex.kz", ".yandex.by")
_DISK_ERROR = "Не удалось получить видео с Яндекс Диска."
_UNAVAILABLE = "Файл по ссылке недоступен."
_INVALID_LINK = "Некорректная ссылка на видеофайл."
_MAX_LOCAL_AUDIO = 384 * 1024 * 1024
_MARKDOWN = MarkdownIt("commonmark", {"html": False})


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
    font, mono = _register_pdf_fonts()
    title_style = ParagraphStyle(
        "LectureTitle", fontName=font, fontSize=20, leading=27,
        textColor=colors.HexColor("#17243b"), spaceAfter=18,
    )
    body = ParagraphStyle("LectureBody", fontName=font, fontSize=11, leading=17, spaceAfter=9)
    heading = ParagraphStyle(
        "LectureHeading", parent=body, fontSize=14, leading=20, spaceBefore=7, keepWithNext=True,
    )
    code = ParagraphStyle("LectureCode", parent=body, fontName=mono, fontSize=9, leading=13)
    tree = _parse_summary(summary)
    content = [Paragraph(escape(_clean_pdf_text(title)), title_style)]
    content.extend(_pdf_blocks(tree.children, body, heading, code))
    output = BytesIO()
    SimpleDocTemplate(output, pagesize=A4, title=title).build(content)
    return output


def _parse_summary(summary: str) -> SyntaxTreeNode:
    source = _clean_pdf_text(summary).replace("\r\n", "\n").replace("\r", "\n")
    code_lines = {
        line
        for token in _MARKDOWN.parse(source)
        if token.type in {"fence", "code_block"} and token.map is not None
        for line in range(*token.map)
    }
    lines = source.split("\n")
    for number, line in enumerate(lines):
        if number in code_lines or not line.startswith(("**", "__")):
            continue
        inline = SyntaxTreeNode(_MARKDOWN.parseInline(line)).children[0]
        parts = [child for child in inline.children if child.type != "text" or child.content.strip()]
        if len(parts) == 1 and parts[0].type == "strong":
            # The model can write a section title immediately after a list item.
            lines[number] = f"\n## {line.rstrip()}\n"
    return SyntaxTreeNode(_MARKDOWN.parse("\n".join(lines)))


def _register_pdf_fonts() -> tuple[str, str]:
    font = "LectureSans"
    path = Path(os.environ.get("PDF_FONT_PATH", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"))
    pdfmetrics.registerFont(TTFont(font, str(path)))
    faces = {}
    variants = {"bold": "-Bold", "italic": "-Oblique", "boldItalic": "-BoldOblique", "mono": "Mono"}
    for variant, suffix in variants.items():
        variant_path = path.with_stem(path.stem + suffix)
        if variant_path.is_file():
            name = f"{font}-{variant}"
            pdfmetrics.registerFont(TTFont(name, str(variant_path)))
            faces[variant] = name
    bold = faces.get("bold", font)
    italic = faces.get("italic", font)
    pdfmetrics.registerFontFamily(
        font, normal=font, bold=bold, italic=italic,
        boldItalic=faces.get("boldItalic", faces.get("bold", italic)),
    )
    return font, faces.get("mono", font)


def _pdf_blocks(
    nodes: list[SyntaxTreeNode], body: ParagraphStyle, heading: ParagraphStyle, code: ParagraphStyle,
) -> Iterator[Flowable]:
    for node in nodes:
        match node.type:
            case "paragraph":
                yield Paragraph(_pdf_inline(node, code.fontName), body)
            case "heading":
                yield Paragraph(f"<b>{_pdf_inline(node, code.fontName)}</b>", heading)
            case "code_block" | "fence":
                yield Preformatted(node.content.rstrip("\n"), code, maxLineLength=68)
            case "bullet_list" | "ordered_list":
                item_style = ParagraphStyle("LectureListItem", parent=body, spaceAfter=5)
                items = [
                    ListItem(list(_pdf_blocks(item.children, item_style, heading, code)))
                    for item in node.children
                ]
                ordered = node.type == "ordered_list"
                yield ListFlowable(
                    items, bulletType="1" if ordered else "bullet",
                    start=node.attrs.get("start", 1) if ordered else "bulletchar",
                    bulletFormat=f"%s{node.markup}" if ordered else None,
                    bulletFontName=body.fontName, bulletFontSize=body.fontSize,
                    leftIndent=25, bulletIndent=8, spaceAfter=body.spaceAfter,
                )
            case "blockquote":
                quote = ParagraphStyle("LectureQuote", parent=body, leftIndent=body.leftIndent + 16)
                yield from _pdf_blocks(node.children, quote, heading, code)
            case "hr":
                yield HRFlowable(width="100%", color=colors.lightgrey, spaceAfter=body.spaceAfter)
            case _:
                yield from _pdf_blocks(node.children, body, heading, code)


def _pdf_inline(node: SyntaxTreeNode, mono: str) -> str:
    if node.type == "text":
        return escape(node.content)
    if node.type == "code_inline":
        return f'<font face="{mono}">{escape(node.content)}</font>'
    if node.type in {"softbreak", "hardbreak"}:
        return "<br/>"

    text = "".join(_pdf_inline(child, mono) for child in node.children)
    if node.type == "strong":
        return f"<b>{text}</b>"
    if node.type == "em":
        return f"<i>{text}</i>"
    if node.type == "link":
        href = str(node.attrs.get("href", ""))
        if href.lower().startswith(("https://", "http://")):
            return f'<a href={quoteattr(href)} color="#194993">{text}</a>'
    return text


def _clean_pdf_text(value: str) -> str:
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", value)
