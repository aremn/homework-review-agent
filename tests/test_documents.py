import io

import docx
import pytest
from credential_manager import decrypt_password
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from document_parser import DocumentError, is_google_url, is_pdf_url, parse_docx, parse_pdf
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
