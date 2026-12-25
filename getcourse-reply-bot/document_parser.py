import asyncio
import io
import ipaddress
import re
import socket

import aiohttp
import docx
import pypdf
from answers_page import Attachment, ExtractedContent
from docx.table import Table

MAX_PDF_BYTES = 5 * 1024 * 1024
MAX_PDF_PAGES = 10
DOWNLOAD_TIMEOUT = aiohttp.ClientTimeout(total=25)
URL_PATTERN = re.compile(r'https?://[^\s<>"]+', re.IGNORECASE)


class DocumentError(Exception):
    """The document cannot be read. The text goes into the prompt, so the model knows why."""


def is_pdf_url(url: str) -> bool:
    # urlparse raises on what students write, such as "https://[my-site]/page".
    return re.split("[?#]", url.lower())[0].endswith(".pdf")


def is_google_url(url: str) -> bool:
    return re.search(r"docs\.google\.com/(document|spreadsheets)/d/", url.lower()) is not None


def parse_pdf(data: bytes, max_pages: int = MAX_PDF_PAGES) -> str:
    try:
        pages = pypdf.PdfReader(io.BytesIO(data)).pages
        text = "\n\n".join(page.extract_text() for page in pages[:max_pages]).strip()
    except Exception as error:  # pypdf raises many types on malformed files
        raise DocumentError("The PDF is damaged") from error
    if not text:
        raise DocumentError("The PDF has no text layer")
    if len(pages) > max_pages:
        text += f"\n\n[Only the first {max_pages} of {len(pages)} pages are shown]"
    return text


def parse_docx(data: bytes) -> str:
    try:
        text = _docx_text(docx.Document(io.BytesIO(data))).strip()
    except Exception as error:  # python-docx raises many types on malformed files
        raise DocumentError("The DOCX is damaged") from error
    if not text:
        raise DocumentError("The DOCX has no text")
    return text


def _docx_text(container) -> str:
    lines = []
    for block in container.iter_inner_content():
        if isinstance(block, Table):
            for row in block.rows:
                lines.append("\t".join(_docx_text(cell) for cell in row.cells))
        else:
            lines.append(block.text)
    return "\n".join(lines)


def public_session() -> aiohttp.ClientSession:
    """A session for links written by students. It cannot connect to the worker's own network."""
    return aiohttp.ClientSession(connector=aiohttp.TCPConnector(socket_factory=_public_socket))


def _public_socket(address_info) -> socket.socket:
    """Called with the resolved address, so redirects and changing DNS records are covered."""
    family, kind, protocol, _, address = address_info
    if not ipaddress.ip_address(address[0]).is_global:
        raise OSError(f"Not a public address: {address[0]}")
    return socket.socket(family, kind, protocol)


async def download_pdf(url: str, session: aiohttp.ClientSession) -> str:
    """A failure that may pass is raised as it is, not as a DocumentError."""
    try:
        async with session.get(url, timeout=DOWNLOAD_TIMEOUT) as response:
            response.raise_for_status()
            chunks, size = [], 0
            async for chunk in response.content.iter_chunked(64 * 1024):
                size += len(chunk)
                if size > MAX_PDF_BYTES:
                    raise DocumentError("The PDF is too large")
                chunks.append(chunk)
    except aiohttp.ClientResponseError as error:
        if error.status >= 500 or error.status in (408, 429):  # a timeout or too many requests
            raise
        raise DocumentError("The PDF could not be downloaded") from error
    return await asyncio.to_thread(parse_pdf, b"".join(chunks))


async def read_pdf_attachment(
    attachment: Attachment, session: aiohttp.ClientSession
) -> ExtractedContent:
    """If the course site is down for a moment, the homework must wait and not be graded unread."""
    return await _extract(
        attachment.url, attachment.filename, "pdf", download_pdf(attachment.url, session)
    )


async def _download_linked_pdf(url: str, session: aiohttp.ClientSession) -> str:
    """A site a student links to may never answer, so its failure must not hold up the review."""
    try:
        return await download_pdf(url, session)
    except (aiohttp.ClientError, TimeoutError) as error:
        raise DocumentError("The PDF could not be downloaded") from error


async def read_links(text: str, session: aiohttp.ClientSession) -> list[ExtractedContent]:
    """Read PDF links from a message. Use `public_session`, which has no cookies."""
    contents = []
    urls = [url.rstrip(".,;:!?…)]}»'“”’") for url in URL_PATTERN.findall(text)]
    for url in dict.fromkeys(urls):
        if is_pdf_url(url):
            contents.append(await _extract(url, None, "pdf", _download_linked_pdf(url, session)))
        elif is_google_url(url):
            contents.append(
                ExtractedContent(
                    source_url=url,
                    content_type="google",
                    error="Google documents are not supported",
                )
            )
    return contents


async def _extract(url: str, filename: str | None, content_type: str, reading) -> ExtractedContent:
    content = ExtractedContent(source_url=url, filename=filename, content_type=content_type)
    try:
        content.text_content = await reading
    except DocumentError as error:
        content.error = str(error)
    return content
