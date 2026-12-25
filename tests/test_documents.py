import asyncio
import io
import socket

import aiohttp
import docx
import pytest
from aiohttp import web
from answers_page import Attachment
from credential_manager import decrypt_password
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from document_parser import (
    DocumentError,
    _public_socket,
    is_google_url,
    is_pdf_url,
    parse_docx,
    parse_pdf,
    public_session,
    read_links,
    read_pdf_attachment,
)
from fpdf import FPDF


def encrypt(text, key=b"0" * 32, iv=b"1" * 16):
    padder = padding.PKCS7(128).padder()
    encryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    data = padder.update(text.encode()) + padder.finalize()
    return (encryptor.update(data) + encryptor.finalize()).hex(), iv.hex()


def test_password_round_trip_and_wrong_iv():
    encrypted, iv = encrypt("пароль")
    assert decrypt_password(encrypted, iv) == "пароль"
    with pytest.raises(ValueError):
        decrypt_password(encrypted, "00")


def test_pdf_text_is_limited_to_the_first_pages():
    pdf = FPDF()
    pdf.set_font("Helvetica", size=12)
    for number in range(1, 4):
        pdf.add_page()
        pdf.cell(text=f"answer {number}")
    text = parse_pdf(bytes(pdf.output()), max_pages=2)
    assert "answer 2" in text
    assert "answer 3" not in text


def test_docx_text():
    document, file = docx.Document(), io.BytesIO()
    document.add_paragraph("My answer")
    document.save(file)
    assert parse_docx(file.getvalue()) == "My answer"


@pytest.mark.parametrize("parse", [parse_pdf, parse_docx])
def test_damaged_file_is_reported(parse):
    with pytest.raises(DocumentError, match="damaged"):
        parse(b"not a document")


def test_url_kinds():
    assert is_pdf_url("https://example.com/work.PDF?download=1")
    assert not is_pdf_url("https://example.com/work?file=a.pdf")
    assert is_google_url("https://docs.google.com/document/d/abc/edit")


def test_links_in_a_sentence_and_broken_ones():
    async def read():
        text = (
            "Работа: http://127.0.0.1:1/a.pdf. Ещё (http://127.0.0.1:1/b.pdf), "
            "https://[my-site]/page и https://127.0.0.1:99999/c.pdf"
        )
        async with public_session() as session:
            return await read_links(text, session)

    contents = asyncio.run(read())
    assert [content.source_url[-5:] for content in contents] == ["a.pdf", "b.pdf", "c.pdf"]
    assert {content.error for content in contents} == {"The PDF could not be downloaded"}


def test_docx_tables_are_read_in_place():
    document, file = docx.Document(), io.BytesIO()
    document.add_paragraph("Question")
    document.add_table(rows=1, cols=2).cell(0, 1).text = "My answer"
    document.add_paragraph("End")
    document.save(file)
    text = parse_docx(file.getvalue())
    assert text.index("Question") < text.index("My answer") < text.index("End")


def test_docx_answer_in_a_nested_table_stays_between_cell_paragraphs():
    document, file = docx.Document(), io.BytesIO()
    cell = document.add_table(rows=1, cols=1).cell(0, 0)
    cell.text = "Question"
    table = cell.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Answer"
    table.cell(0, 1).text = "42"
    cell.paragraphs[-1].text = "End"
    document.save(file)

    assert parse_docx(file.getvalue()) == "Question\nAnswer\t42\nEnd"


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::1]"])
def test_student_link_cannot_reach_a_local_service(host):
    async def read():
        requests = []

        async def handle(request):
            requests.append(request.path)
            return web.Response(body=b"internal")

        app = web.Application()
        app.router.add_get("/{name}", handle)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, port=0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        try:
            async with public_session() as session:
                contents = await read_links(f"http://{host}:{port}/a.pdf", session)
        finally:
            await runner.cleanup()
        return contents, requests

    contents, requests = asyncio.run(read())
    assert contents[0].error == "The PDF could not be downloaded"
    assert requests == []


def test_private_addresses_are_refused_and_public_ones_are_not():
    def connect(address):
        return _public_socket((socket.AF_INET, socket.SOCK_STREAM, 0, "", (address, 80)))

    for address in ("10.0.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1"):
        with pytest.raises(OSError, match="Not a public address"):
            connect(address)
    connect("8.8.8.8").close()


@pytest.mark.parametrize(("status", "waits"), [(503, True), (429, True), (404, False)])
def test_homework_is_not_graded_unread_while_the_course_site_is_down(status, waits):
    async def read():
        async def handle(_):
            return web.Response(status=status)

        app = web.Application()
        app.router.add_get("/hw.pdf", handle)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        file = Attachment(type="pdf", url=f"http://127.0.0.1:{port}/hw.pdf", filename="hw.pdf")
        try:
            async with aiohttp.ClientSession() as session:
                return await read_pdf_attachment(file, session)
        finally:
            await runner.cleanup()

    if waits:
        with pytest.raises(aiohttp.ClientResponseError):
            asyncio.run(read())
    else:
        assert asyncio.run(read()).error == "The PDF could not be downloaded"
