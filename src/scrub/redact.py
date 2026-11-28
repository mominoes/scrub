"""Redact identifiers inside a PDF, keeping the original layout.

Deterministic code only; no LLM ever sees the input. Each identifier word is removed
from the PDF (text, and pixels of any image underneath) and replaced by a same-shape
mask: letters -> X/x, digits -> 0, everything else unchanged. The result is re-opened
and independently verified; anything not "ok" carries no output bytes (fails closed).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import detectors
from .identity import Identity, compile_replacer, normalize, variant_regex

MIN_PAGE_CHARS = 20
# Normalized variants at least this long are searched as substrings of the normalized
# text; shorter ones (e.g. a 4-letter first name) use a word-bounded regex instead, to
# avoid false "leaks" from concatenated unrelated text.
MIN_SUBSTRING_LEN = 5
FILL = (0.85, 0.85, 0.85)

OK, NEEDS_OCR, ENCRYPTED, LEAK, ERROR = "ok", "needs_ocr", "encrypted", "leak", "error"


@dataclass
class Result:
    status: str
    data: bytes = b""                 # redacted PDF bytes; only when status == "ok"
    counts: dict = field(default_factory=dict)    # category -> redaction count
    findings: list = field(default_factory=list)  # leak only: category names (never values)
    warnings: list = field(default_factory=list)
    pages: int = 0
    detail: str = ""


def mask(s: str) -> str:
    """Letters -> X/x (case kept), digits -> 0, everything else unchanged."""
    return "".join("X" if c.isupper() else "x" if c.islower() else "0" if c.isdigit() else c
                   for c in s)


def find_spans(text: str, identity: Identity) -> list:
    """Merged [(start, end, category)] of everything to redact in text (no overlaps)."""
    spans = []
    rx, variants = compile_replacer(identity)
    if rx is not None:
        spans += [(m.start(), m.end(), variants[m.lastindex - 1].count_key)
                  for m in rx.finditer(text)]
    spans += detectors.find(text)
    spans.sort(key=lambda s: (s[0], -s[1]))
    merged: list = []
    for s in spans:
        if merged and s[0] < merged[-1][1]:
            if s[1] > merged[-1][1]:
                merged[-1] = (merged[-1][0], s[1], merged[-1][2])
        else:
            merged.append(s)
    return merged


def mask_text(text: str, identity: Identity):
    """Mask identifiers inside a short string (used for output filenames)."""
    out, last, counts = [], 0, {}
    for a, b, cat in find_spans(text, identity):
        out += [text[last:a], mask(text[a:b])]
        counts[cat] = counts.get(cat, 0) + 1
        last = b
    out.append(text[last:])
    return "".join(out), counts


def verify_text(text: str, identity: Identity) -> list:
    """Independent leak check. Returns category names that still match (empty = clean).

    Normalizes (lowercase, strip non-alphanumerics) and searches for every normalized
    variant, then re-runs the detectors. Build `identity` from the FULL identity file,
    not from whatever the redactor used.
    """
    findings = set()
    norm = normalize(text)
    low = text.lower()
    for v in identity.variants():
        n = normalize(v.text)
        if not n:
            continue
        if len(n) >= MIN_SUBSTRING_LEN:
            if n in norm:
                findings.add(v.count_key)
        elif re.search(variant_regex(v.text), low, re.IGNORECASE):
            findings.add(v.count_key)
    findings.update(f"auto:{d}" for d in detectors.scan(text))
    return sorted(findings)


def _page_hits(words, identity: Identity):
    """({word index: masked?}, [category per match]) for the words on one page."""
    joined, bounds = "", []
    for w in words:
        bounds.append((len(joined), len(joined) + len(w[4])))
        joined += w[4] + " "
    hit, cats = set(), []
    for a, b, cat in find_spans(joined, identity):
        cats.append(cat)
        hit.update(i for i, (s, e) in enumerate(bounds) if s < b and e > a)
    return hit, cats


def _font_for(flags: int) -> str:
    """Closest built-in PDF font for a span's flags (serif 4, mono 8, italic 2, bold 16)."""
    family = "cour" if flags & 8 else "tiro" if flags & 4 else "helv"
    style = (1 if flags & 16 else 0) + (2 if flags & 2 else 0)
    return {("helv", 0): "helv", ("helv", 1): "hebo", ("helv", 2): "heit", ("helv", 3): "hebi",
            ("tiro", 0): "tiro", ("tiro", 1): "tibo", ("tiro", 2): "tiit", ("tiro", 3): "tibi",
            ("cour", 0): "cour", ("cour", 1): "cobo", ("cour", 2): "coit",
            ("cour", 3): "cobi"}[(family, style)]


def _span_lookup(page):
    spans = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            spans += [(s["bbox"], s) for s in line["spans"]]

    def lookup(rect):
        cx, cy = (rect.x0 + rect.x1) / 2, (rect.y0 + rect.y1) / 2
        for (x0, y0, x1, y1), s in spans:
            if x0 <= cx <= x1 and y0 <= cy <= y1:
                return s
        return None
    return lookup


def _redact_page(page, identity: Identity, counts: dict):
    """Remove every word on any line holding an identifier, then redraw the line.

    MuPDF's text removal drops the advance of deleted glyphs, so the rest of the same
    text run shifts left. Redrawing every word of an affected line at its original
    position (identifiers masked) keeps the layout; other lines are not touched.
    """
    import pymupdf
    for link in page.get_links():
        page.delete_link(link)
    for annot in list(page.annots() or []):
        page.delete_annot(annot)
    for widget in list(page.widgets() or []):
        page.delete_widget(widget)
    words = page.get_text("words")
    hit, cats = _page_hits(words, identity)
    for c in cats:
        counts[c] = counts.get(c, 0) + 1
    if not hit:
        return
    lines = {(words[i][5], words[i][6]) for i in hit}
    lookup = _span_lookup(page)
    for i, w in enumerate(words):
        if (w[5], w[6]) not in lines:
            continue
        rect = pymupdf.Rect(w[:4])
        span = lookup(rect)
        if i in hit:
            text, fill, color = mask(w[4]), FILL, (0, 0, 0)
        else:
            text, fill, color = w[4], None, pymupdf.sRGB_to_pdf(span["color"]) if span else (0, 0, 0)
        font = _font_for(span["flags"]) if span else "helv"
        size = span["size"] if span else rect.height / 1.2
        width = pymupdf.get_text_length(text, font, size)
        if width > rect.width:
            size = max(size * rect.width / width * 0.97, 1)
        page.add_redact_annot(rect, text=text, fontname=font, fontsize=size,
                              fill=fill, text_color=color)
    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS)


def _all_text(doc) -> list:
    """Every string that could carry an identifier: page text, metadata, outline."""
    out = [p.get_text() for p in doc]
    out += [str(v) for v in (doc.metadata or {}).values() if v]
    out += [str(t[1]) for t in doc.get_toc()]
    out += list(doc.embfile_names())
    return out


def redact_pdf(path, identity: Identity, verify_identity: Identity | None = None) -> Result:
    """Redact one PDF. Fails closed: anything but status 'ok' carries no bytes."""
    import pymupdf
    try:
        doc = pymupdf.open(str(path))
    except Exception:
        return Result(ERROR, detail="cannot open")
    counts: dict = {}
    warnings = []
    try:
        if doc.needs_pass or doc.is_encrypted:
            return Result(ENCRYPTED)
        if doc.page_count == 0:
            return Result(NEEDS_OCR, detail="no pages")
        for page in doc:
            if len(page.get_text().strip()) < MIN_PAGE_CHARS:
                return Result(NEEDS_OCR, detail=f"page {page.number + 1}")
        n_images = sum(len(page.get_images()) for page in doc)
        if n_images:
            warnings.append(f"{n_images} image(s): text drawn inside images is only "
                            "redacted where the page has a text layer for it")
        for page in doc:
            _redact_page(page, identity, counts)
        doc.set_metadata({})
        doc.del_xml_metadata()
        doc.set_toc([])
        for name in list(doc.embfile_names()):
            doc.embfile_del(name)
        data = doc.tobytes(garbage=4, deflate=True, clean=True)
        pages = doc.page_count
    except Exception:
        return Result(ERROR, detail="redaction failed")
    finally:
        doc.close()

    try:
        out = pymupdf.open(stream=data, filetype="pdf")
        try:
            texts = _all_text(out)
        finally:
            out.close()
    except Exception:
        return Result(ERROR, detail="verification failed")
    vid = verify_identity or identity
    findings = sorted({f for t in texts for f in verify_text(t, vid)})
    if findings:
        return Result(LEAK, counts=counts, findings=findings)
    return Result(OK, data=data, counts=counts, warnings=warnings, pages=pages)
