import json
from types import SimpleNamespace

import docx
from credential_manager import decrypt_password
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from document_parser import _parse_pdf_bytes_sync, is_google_doc_url, is_pdf_url
from fpdf import FPDF
from getcourse_client import AsyncGetCourseClient


def encrypt(text, key=b"0" * 32, iv=b"1" * 16):
    padder = padding.PKCS7(128).padder()
    encryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    data = padder.update(text.encode()) + padder.finalize()
    return (encryptor.update(data) + encryptor.finalize()).hex(), iv.hex()


def test_password_round_trip_and_wrong_iv():
    encrypted, iv = encrypt("пароль")
    assert decrypt_password(encrypted, iv) == "пароль"
    assert decrypt_password(encrypted, "00") is None


def test_pdf_text_is_limited_to_the_first_pages():
    pdf = FPDF()
    pdf.set_font("Helvetica", size=12)
    for number in range(1, 4):
        pdf.add_page()
        pdf.cell(text=f"answer {number}")
    text = _parse_pdf_bytes_sync(bytes(pdf.output()), max_pages=2)
    assert "answer 2" in text
    assert "answer 3" not in text


def test_url_kinds():
    assert is_pdf_url("https://example.com/work.PDF?download=1")
    assert not is_pdf_url("https://example.com/work?file=a.pdf")
    assert is_google_doc_url("https://docs.google.com/document/d/abc/edit")


def test_cookies_are_stored_as_json(tmp_path):
    path = tmp_path / "cookies.json"
    cookies = [{"name": "session", "value": "x", "domain": ".school.example.com"}]
    added = []
    client = SimpleNamespace(
        _driver=SimpleNamespace(
            get_cookies=lambda: cookies, get=lambda _: None, add_cookie=added.append
        ),
        _cookies_loaded=False,
        cookie_file_path=str(path),
        subdomain="school",
        base_url="https://school.example.com",
    )
    AsyncGetCourseClient._sync_save_cookies(client)
    assert json.loads(path.read_text(encoding="utf-8")) == cookies
    assert AsyncGetCourseClient._sync_load_cookies(client)
    assert added[0]["name"] == "session"


def test_docx_dependency_is_installed():
    assert docx.Document
