import pymupdf
import pytest

from scrub.redact import ENCRYPTED, LEAK, NEEDS_OCR, OK, redact_pdf, verify_text

from conftest import BODY, make_pdf, page_text

SECRETS = ["testperson", "jonathan", "1984", "010-0199", "example.com", "fake street",
           "a1b 2c3", "1234-567", "ref0042", "acme"]


def test_redacts_and_keeps_the_rest(sample_pdf, persona):
    res = redact_pdf(sample_pdf, persona)
    assert res.status == OK, (res.status, res.findings)
    text = page_text(res.data)
    low = text.lower()
    for s in SECRETS:
        assert s not in low, s
    assert verify_text(text, persona) == []
    # same-shape masks, everything else untouched
    # (masks are separate text objects, so check them word by word, not in reading order)
    for want in ["Xxxxxxxx", "X.", "Xxxxxxxxxx", "0000-00-00", "(000)", "000-0000",
                 "xxx@xxxxxxx.xxx", "0000-000-000-XX", "XXX0000"]:
        assert want in text.split(), want
    assert "Total due 4.1 units on 2026-01-15, invoice INV-77." in text
    assert {"name", "dob", "phone", "email", "account", "ref", "term"} <= set(res.counts)


def test_output_is_still_a_pdf_with_same_layout(sample_pdf, persona):
    res = redact_pdf(sample_pdf, persona)
    out = pymupdf.open(stream=res.data, filetype="pdf")
    src = pymupdf.open(str(sample_pdf))
    assert out.page_count == src.page_count == 1
    assert out[0].rect == src[0].rect
    # the untouched last line sits at the same place
    a = src[0].search_for("invoice INV-77")[0]
    b = out[0].search_for("invoice INV-77")[0]
    assert abs(a.y0 - b.y0) < 1 and abs(a.x0 - b.x0) < 1


def test_words_after_an_identifier_do_not_shift(sample_pdf, persona):
    res = redact_pdf(sample_pdf, persona)
    out = pymupdf.open(stream=res.data, filetype="pdf")
    src = pymupdf.open(str(sample_pdf))
    for word in ("or", "Ref", "Employer", "Contact:"):
        a, b = src[0].search_for(word)[0], out[0].search_for(word)[0]
        assert abs(a.x0 - b.x0) < 1 and abs(a.y0 - b.y0) < 1, word


def test_boxes_hug_the_text_and_lines_keep_their_size(sample_pdf, persona):
    res = redact_pdf(sample_pdf, persona)
    out = pymupdf.open(stream=res.data, filetype="pdf")
    fills = [d["rect"] for d in out[0].get_drawings() if d.get("fill")]
    assert fills
    assert all(r.height <= 11 * 1.1 for r in fills), max(r.height for r in fills)  # 11pt text
    # redrawn real words keep the original 11pt size; masks only shrink where the mask is
    # much wider than the word it replaces ("Springfield" is mostly narrow letters)
    spans = [s for b in out[0].get_text("dict")["blocks"]
             for line in b.get("lines", []) for s in line["spans"] if s["text"].strip()]
    is_mask = lambda t: all(c in "Xx0" or not c.isalnum() for c in t)  # noqa: E731
    assert {round(s["size"], 1) for s in spans if not is_mask(s["text"])} == {11.0}
    assert all(s["size"] >= 9 for s in spans)


def test_metadata_cleared(sample_pdf, persona):
    res = redact_pdf(sample_pdf, persona)
    out = pymupdf.open(stream=res.data, filetype="pdf")
    assert not any((out.metadata or {}).get(k) for k in ("author", "title"))


def test_multipage_and_original_untouched(tmp_path, persona):
    p = make_pdf(tmp_path / "multi.pdf", pages=3)
    before = p.read_bytes()
    res = redact_pdf(p, persona)
    assert res.status == OK and res.pages == 3
    assert "testperson" not in page_text(res.data).lower()
    assert p.read_bytes() == before


def test_links_and_annotations_removed(tmp_path, persona):
    p = make_pdf(tmp_path / "links.pdf")
    doc = pymupdf.open(str(p))
    page = doc[0]
    page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(70, 60, 200, 80),
                      "uri": "mailto:jon@example.com"})
    page.add_text_annot((300, 300), "note for Jonathan")
    doc.saveIncr()
    doc.close()
    res = redact_pdf(p, persona)
    assert res.status == OK
    out = pymupdf.open(stream=res.data, filetype="pdf")
    assert out[0].get_links() == [] and list(out[0].annots() or []) == []
    assert b"example.com" not in res.data


def test_image_pixels_under_text_are_blanked(tmp_path, persona):
    p = make_pdf(tmp_path / "img.pdf")
    doc = pymupdf.open(str(p))
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 100, 100))
    pix.clear_with(0)  # black image behind the first line
    doc[0].insert_image(pymupdf.Rect(60, 55, 400, 80), pixmap=pix, overlay=False)
    doc.saveIncr()
    doc.close()
    res = redact_pdf(p, persona, ocr="off")  # with OCR available, auto reads image pages
    assert res.status == OK
    assert any("image" in w for w in res.warnings)


def test_scanned_page_needs_ocr(tmp_path, persona):
    doc = pymupdf.open()
    page = doc.new_page()
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 200, 200))
    pix.clear_with(255)
    page.insert_image(page.rect, pixmap=pix)
    p = tmp_path / "scan.pdf"
    doc.save(str(p))
    res = redact_pdf(p, persona, ocr="off")
    assert res.status == NEEDS_OCR and res.data == b""


def test_encrypted(tmp_path, persona):
    src = make_pdf(tmp_path / "plain.pdf")
    doc = pymupdf.open(str(src))
    enc = tmp_path / "enc.pdf"
    doc.save(str(enc), encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o")
    assert redact_pdf(enc, persona).status == ENCRYPTED


def test_garbage_file_is_error(tmp_path, persona):
    p = tmp_path / "bad.pdf"
    p.write_bytes(b"not a pdf")
    res = redact_pdf(p, persona)
    assert res.status == "error" and res.data == b""


def test_fails_closed_when_verifier_knows_more(sample_pdf, persona):
    from scrub.identity import Identity
    # redactor is unaware of the employer, verifier (full identity) is not
    partial = Identity(names=persona.names, aliases=persona.aliases, dob=persona.dob,
                       addresses=persona.addresses, phones=persona.phones,
                       emails=persona.emails, ids=persona.ids)
    res = redact_pdf(sample_pdf, partial, verify_identity=persona)
    assert res.status == LEAK and res.data == b"" and "term" in res.findings


def test_body_fixture_sanity():
    assert any("Testperson" in line for line in BODY)


@pytest.mark.parametrize("line", ["Name:Jonathan", "Testperson,", "ID:REF0042."])
def test_identifier_glued_to_punctuation(tmp_path, persona, line):
    p = make_pdf(tmp_path / "glue.pdf", lines=[line, "padding text for the page to count"])
    res = redact_pdf(p, persona)
    assert res.status == OK
    low = page_text(res.data).lower()
    assert "jonathan" not in low and "testperson" not in low and "ref0042" not in low


def test_explain_shows_where_and_shape_but_no_values(tmp_path, persona):
    # "Test-person": the redactor's word match misses it, the normalized verifier doesn't
    p = make_pdf(tmp_path / "split.pdf",
                 lines=["Seen by Test-person today", "padding text for the page to count"])
    res = redact_pdf(p, persona)
    assert res.status == LEAK and res.explain == []  # explain is opt-in
    res = redact_pdf(p, persona, explain=True)
    assert res.status == LEAK and res.data == b""
    assert len([x for x in res.explain if x.startswith('leftover')]) == 1
    assert res.explain[0].startswith(
        'leftover pg. 1 text: name via normalized check: "Xxxx xx [Xxxx-xxxxxx] xxxxx')
    joined = " ".join(res.explain).lower()
    assert "test" not in joined and "person" not in joined and "seen" not in joined


def test_explain_redactions_shows_matched_value_shape(tmp_path):
    from scrub.identity import Identity
    ident = Identity(extra_terms=["minutes"])
    p = make_pdf(tmp_path / "t.pdf",
                 lines=["Flashes for 20 minutes in both eyes", "padding text for the page"])
    res = redact_pdf(p, ident, explain=True)
    assert res.status == OK
    assert res.explain == [
        'redacted pg. 1 text: term via exact match on identity value shaped "xxxxxxx", '
        'masks 1 word(s): "Xxxxxxx xxx 00 [xxxxxxx] xx xxxx xxxx x"']
    assert "minutes" not in " ".join(res.explain)
    assert redact_pdf(p, ident).explain == []  # opt-in


def test_explain_flags_words_the_pdf_glued_together():
    from scrub.identity import Identity
    from scrub.redact import _page_hits
    # some PDFs store "20 minutes" as one word; a match on part of it masks all of it
    words = [(0, 0, 1, 1, w, 0, 0, i) for i, w in enumerate(["for", "20 minutes", "in"])]
    lines = []
    hit, _ = _page_hits(words, Identity(extra_terms=["minutes"]), explain=lines, where="pg. 1 text")
    assert hit == {1}
    assert lines[0].endswith('the PDF stores "00·xxxxxxx" as one word, so all of it is masked')
