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
