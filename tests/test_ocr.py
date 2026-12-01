"""OCR path: scanned (image-only) pages are redacted instead of refused."""
import pymupdf
import pytest

from scrub import ocr
from scrub.identity import Identity
from scrub.redact import (LEAK, NEEDS_OCR, OK, format_pages, fuzzy_spans, redact_pdf,
                          verify_ocr_text, verify_text)

from conftest import ocr_text, make_pdf, page_text, rasterize

needs_ocr = pytest.mark.skipif(not ocr.available(), reason="OCR (ocrmac) not available")

SECRETS = ["testperson", "jonathan", "1984-07-09", "010-0199", "jon@example.com",
           "fake street", "a1b 2c3", "1234-567-890", "ref0042", "acme"]


def assert_clean(text, persona):
    low = text.lower()
    for s in SECRETS:
        assert s not in low, s
    assert verify_ocr_text(text, persona) == []


# ------------------------------------------------------------- matching (any platform)

def test_fuzzy_catches_confusables_and_one_edit(persona):
    for text in ["Statement for Testpers0n", "Mr JONATHAN", "Jonathon Q. Testperson",
                 "Testpersn here", "ref: REFOO42", "Acme C0rp"]:
        assert fuzzy_spans(text, persona), text
        assert verify_ocr_text(text, persona), text


def test_fuzzy_spans_point_at_the_original_text(persona):
    text = "Name: Testpers0n, ok"
    (a, b, cat), *_ = [s for s in fuzzy_spans(text, persona) if s[2] == "name"]
    assert text[a:b] == "Testpers0n"


def test_fuzzy_ignores_masks_and_unrelated_text(persona):
    for text in ["Xxxxxxxx X. Xxxxxxxxxx 0000-00-00 xxx@xxxxxxx.xxx",
                 "Total due 4.1 units on 2026-01-15, invoice INV-77.",
                 "The quick brown fox jumps over the lazy dog"]:
        assert verify_ocr_text(text, persona) == [], text


def test_fuzzy_only_accepts_plausible_ocr_misreads():
    ident = Identity(names=["Gomin Xyzzyq"])  # made-up 5-letter given name
    # was a false hit: "20 min" -> "2omin", one substitution from "gomin", across words
    for text in ["Flashes for 20 minutes in both eyes", "for 20minutes", "Seen 2omin ago"]:
        assert fuzzy_spans(text, ident) == [], text
    # real misreads inside one word still match
    for text in ["Dr. G0min", "Gomln", "Gomim said", "G0MIN,"]:
        assert fuzzy_spans(text, ident), text


def test_fuzzy_numbers_reject_unlikely_letters(persona):
    # "555-010-0199": an 'o' can be a misread 0, an 'x' can't
    assert verify_ocr_text("Tel 555-o10-0199", persona) == ["phone"]
    assert verify_ocr_text("Tel 555-x10-0199", persona) == []


def test_fuzzy_short_variants_need_exact_folded_word(persona):
    short = Identity(names=["Jon Li"])
    assert verify_ocr_text("signed J0n", short)
    assert not verify_ocr_text("signed Jan", short)  # no edit distance for short names
    assert not verify_text("signed J0n", short)      # folding is OCR-path only


def test_format_pages():
    assert format_pages([1, 2, 3]) == "pg. 1-3"
    assert format_pages([5, 1, 3, 2]) == "pg. 1-3,5"


def test_ocr_unavailable_keeps_needs_ocr(tmp_path, persona, monkeypatch):
    scan = rasterize(make_pdf(tmp_path / "s.pdf"), tmp_path / "scan.pdf")
    monkeypatch.setattr(ocr, "available", lambda: False)
    res = redact_pdf(scan, persona)
    assert res.status == NEEDS_OCR and res.data == b"" and res.hint


def test_ocr_off_matches_old_behaviour(tmp_path, persona):
    scan = rasterize(make_pdf(tmp_path / "s.pdf"), tmp_path / "scan.pdf")
    res = redact_pdf(scan, persona, ocr="off")
    assert res.status == NEEDS_OCR and res.data == b""
    # text PDFs are unaffected by the setting
    assert redact_pdf(make_pdf(tmp_path / "t.pdf"), persona, ocr="off").status == OK


# ------------------------------------------------------------- real OCR (macOS)

@needs_ocr
def test_self_test():
    assert ocr.self_test()


@needs_ocr
def test_scanned_pdf_is_redacted(tmp_path, persona):
    scan = rasterize(make_pdf(tmp_path / "s.pdf"), tmp_path / "scan.pdf")
    before = scan.read_bytes()
    res = redact_pdf(scan, persona)
    assert res.status == OK, (res.status, res.findings)
    assert res.ocr_pages == [1]
    assert {"name", "dob", "phone", "email", "account", "ref", "term"} <= set(res.counts)
    assert any("OCR used on pg. 1" in w for w in res.warnings)
    seen = ocr_text(res.data)
    assert_clean(seen, persona)
    assert "INV-77" in seen  # non-identifying text survives
    assert scan.read_bytes() == before


@needs_ocr
def test_mixed_text_and_scanned_pages(tmp_path, persona):
    src = make_pdf(tmp_path / "s.pdf", pages=3)
    mixed = rasterize(src, tmp_path / "mixed.pdf", pages={1})
    res = redact_pdf(mixed, persona)
    assert res.status == OK, (res.status, res.findings)
    assert res.ocr_pages == [2]
    assert_clean(page_text(res.data), persona)
    assert_clean(ocr_text(res.data), persona)


@needs_ocr
def test_rotated_scan(tmp_path, persona):
    scan = rasterize(make_pdf(tmp_path / "s.pdf"), tmp_path / "scan.pdf")
    doc = pymupdf.open(str(scan))
    doc[0].set_rotation(90)
    rot = tmp_path / "rot.pdf"
    doc.save(str(rot))
    res = redact_pdf(rot, persona)
    assert res.status == OK, (res.status, res.findings)
    assert_clean(ocr_text(res.data), persona)


@needs_ocr
def test_scan_fails_closed_when_verifier_knows_more(tmp_path, persona):
    scan = rasterize(make_pdf(tmp_path / "s.pdf"), tmp_path / "scan.pdf")
    partial = Identity(names=persona.names, aliases=persona.aliases, dob=persona.dob,
                       addresses=persona.addresses, phones=persona.phones,
                       emails=persona.emails, ids=persona.ids)  # no "Acme Corp"
    res = redact_pdf(scan, partial, verify_identity=persona)
    assert res.status == LEAK and res.data == b"" and "term" in res.findings and res.hint


@needs_ocr
def test_force_ocr_reads_text_inside_images_on_text_pages(tmp_path, persona):
    # a text page plus a picture of an identifier with no text layer behind it
    p = make_pdf(tmp_path / "t.pdf", lines=["Plain text page with enough characters"])
    pic = pymupdf.open()
    pg = pic.new_page(width=300, height=60)
    pg.insert_text((10, 40), "Jonathan Testperson", fontsize=20)
    pix = pg.get_pixmap(dpi=200)
    doc = pymupdf.open(str(p))
    doc[0].insert_image(pymupdf.Rect(72, 200, 372, 260), pixmap=pix)
    img = tmp_path / "img.pdf"
    doc.save(str(img))
    assert redact_pdf(img, persona, ocr="auto").status == OK  # text layer looks clean
    res = redact_pdf(img, persona, ocr="force")
    assert res.status == OK and res.ocr_pages == [1] and res.counts.get("name")
    assert_clean(ocr_text(res.data), persona)
