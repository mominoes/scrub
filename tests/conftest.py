from pathlib import Path

import pymupdf
import pytest

from scrub.identity import Identity

PERSONA = Identity(
    names=["Jonathan Q. Testperson"], aliases=["Jon Testperson"], dob="1984-07-09",
    addresses=["123 Fake Street, Springfield, ON A1B 2C3"], phones=["+1 555-010-0199"],
    emails=["jon@example.com"],
    ids=[("account", "1234-567-890-AB"), ("ref", "REF0042")],
    extra_terms=["Acme Corp"],
)

BODY = [
    "Statement for Jonathan Q. Testperson",
    "Date of birth: 1984-07-09",
    "Address: 123 Fake Street, Springfield, ON A1B 2C3",
    "Contact: (555) 010-0199 or jon@example.com",
    "Account 1234-567-890-AB   Ref REF0042   Employer Acme Corp",
    "Total due 4.1 units on 2026-01-15, invoice INV-77.",
]


def make_pdf(path: Path, lines=BODY, pages=1, author="Jonathan Testperson") -> Path:
    doc = pymupdf.open()
    for _ in range(pages):
        page = doc.new_page()
        y = 72
        for line in lines:
            page.insert_text((72, y), line, fontsize=11)
            y += 20
    doc.set_metadata({"author": author, "title": "Statement Testperson"})
    doc.save(str(path))
    doc.close()
    return path


def rasterize(src: Path, dest: Path, pages=None, dpi=200) -> Path:
    """Image-only copy of src (a 'scan'): selected pages (0-based; default all) become
    a single full-page picture with no text layer, others are copied as they are."""
    doc = pymupdf.open(str(src))
    out = pymupdf.open()
    for p in doc:
        if pages is None or p.number in pages:
            page = out.new_page(width=p.rect.width, height=p.rect.height)
            page.insert_image(page.rect, pixmap=p.get_pixmap(dpi=dpi))
        else:
            out.insert_pdf(doc, from_page=p.number, to_page=p.number)
    out.save(str(dest))
    out.close()
    doc.close()
    return dest


def ocr_text(data: bytes) -> str:
    """Everything a reader could see in a PDF, read back by OCR (all pages)."""
    from scrub.redact import _ocr_words
    doc = pymupdf.open(stream=data, filetype="pdf")
    try:
        return "\n".join(" ".join(w[4] for w in _ocr_words(p)) for p in doc)
    finally:
        doc.close()


def page_text(data_or_path) -> str:
    doc = (pymupdf.open(stream=data_or_path, filetype="pdf") if isinstance(data_or_path, bytes)
           else pymupdf.open(str(data_or_path)))
    try:
        return "\n".join(p.get_text() for p in doc)
    finally:
        doc.close()


@pytest.fixture
def persona():
    return PERSONA


@pytest.fixture
def sample_pdf(tmp_path):
    return make_pdf(tmp_path / "statement.pdf")
