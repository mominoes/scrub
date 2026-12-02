"""Share-the-minimum: mask every line of an ALREADY SCRUBBED pdf except the lines the
reader needs.

The judgment ("which lines does a landlord need?") is made by Claude in the
`minimize-pdf` skill, reading only the scrubbed copy. This module is the deterministic
half: it numbers the lines (`list_lines`) and applies a keep-list (`minimize_pdf`). It
never decides anything itself, and it fails closed: the output is re-opened and every
word that is not a mask or a kept word is a failure.

Line ids are `<page>.<line>`, both 1-based; lines are numbered per page in reading order.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .redact import (FILL, GLYPH_ABOVE, GLYPH_BELOW, _font_for, _span_lookup, mask)

OK, ERROR, BAD_KEEP, IMAGES, ENCRYPTED, NOT_SCRUBBED = (
    "ok", "error", "bad_keep", "images", "encrypted", "not_scrubbed")
_MASK_ONLY = re.compile(r"^[^A-Za-z0-9]*$|^[Xx0\W_]*$")
_TOKEN = re.compile(r"^(\d+)\.(?:(\*)|(\d+)(?:-(\d+))?)$")


@dataclass
class MinResult:
    status: str
    data: bytes = b""
    kept: int = 0
    masked: int = 0
    pages: int = 0
    detail: str = ""
    hint: str = ""
    warnings: list = field(default_factory=list)


def _lines(page) -> list:
    """[(words, text)] per line of the page, reading order. words are PyMuPDF word tuples."""
    groups: dict = {}
    for w in page.get_text("words", sort=True):
        groups.setdefault((w[5], w[6]), []).append(w)
    ordered = sorted(groups.values(), key=lambda ws: (round(min(w[1] for w in ws)),
                                                      min(w[0] for w in ws)))
    return [(ws, " ".join(w[4] for w in sorted(ws, key=lambda w: w[0]))) for ws in ordered]


def list_lines(path) -> list | None:
    """['1.1\\ttext', ...] for every line, or None if the file cannot be read."""
    import pymupdf
    try:
        doc = pymupdf.open(str(path))
    except Exception:
        return None
    try:
        if doc.needs_pass or doc.is_encrypted:
            return None
        return [f"{p.number + 1}.{i}\t{text}" for p in doc
                for i, (_, text) in enumerate(_lines(p), 1)]
    finally:
        doc.close()


def parse_keep(specs, page_line_counts) -> set | str:
    """Keep specs -> {(page, line)}, or an error string. Accepts `2.5`, `2.5-9`, `2.*`,
    comma separated or repeated."""
    keep = set()
    for spec in specs:
        for tok in (t.strip() for t in spec.split(",") if t.strip()):
            m = _TOKEN.match(tok)
            if not m:
                return f"cannot read keep id {tok!r} (use 1.3, 1.3-7 or 2.*)"
            page = int(m.group(1))
            n = page_line_counts.get(page)
            if n is None:
                return f"no page {page}"
            if m.group(2):
                lo, hi = 1, n
            else:
                lo = int(m.group(3))
                hi = int(m.group(4) or lo)
            if lo < 1 or hi > n or lo > hi:
                return f"{tok!r} is outside page {page}, which has lines 1-{n}"
            keep |= {(page, i) for i in range(lo, hi + 1)}
    return keep


def minimize_pdf(path, keep_specs, drop_images=False) -> MinResult:
    """Mask every line of the scrubbed pdf at `path` that is not in keep_specs."""
    import pymupdf
    try:
        doc = pymupdf.open(str(path))
    except Exception:
        return MinResult(ERROR, detail="cannot open")
    try:
        if doc.needs_pass or doc.is_encrypted:
            return MinResult(ENCRYPTED, hint="password protected")
        if doc.page_count == 0:
            return MinResult(ERROR, detail="no pages")
        page_lines = {p.number + 1: _lines(p) for p in doc}
        keep = parse_keep(keep_specs, {k: len(v) for k, v in page_lines.items()})
        if isinstance(keep, str):
            return MinResult(BAD_KEEP, detail=keep, hint="run with --list to see line ids")
        if not keep:
            return MinResult(BAD_KEEP, detail="nothing to keep",
                             hint="pass --keep with at least one line id")
        with_images = [p.number + 1 for p in doc if p.get_images()]
        warnings = []
        if with_images and not drop_images:
            return MinResult(
                IMAGES, detail=f"pg. {', '.join(map(str, with_images))} have images",
                hint="text drawn inside images cannot be minimized; re-run with "
                     "--drop-images to remove every image from the output")
        kept_words: dict = {}
        masked = 0
        for page in doc:
            pno = page.number + 1
            if drop_images:
                rects = [r for img in page.get_images(full=True)
                         for r in page.get_image_rects(img[0])]
                for r in rects:
                    page.add_redact_annot(r)
                if rects:  # images only: text and vector graphics are left alone
                    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_REMOVE,
                                          graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                                          text=pymupdf.PDF_REDACT_TEXT_NONE)
            lines = page_lines[pno]
            kept_words[pno] = {w[4] for i, (ws, _) in enumerate(lines, 1)
                               if (pno, i) in keep for w in ws}
            for link in page.get_links():
                page.delete_link(link)
            for annot in list(page.annots() or []):
                page.delete_annot(annot)
            drop = [(i, ws) for i, (ws, _) in enumerate(lines, 1) if (pno, i) not in keep]
            if not drop:
                continue
            masked += len(drop)
            lookup = _span_lookup(page)
            redraw = []
            for _, ws in drop:
                for w in ws:
                    rect = pymupdf.Rect(w[:4])
                    span, direction = lookup(rect)
                    text = mask(w[4])
                    font = _font_for(span["flags"]) if span else "helv"
                    size = span["size"] if span else rect.height / 1.2
                    width = pymupdf.get_text_length(text, font, size)
                    if width > rect.width * 1.03:
                        size = max(size * rect.width * 1.03 / width, 1)
                    horizontal = span is not None and all(
                        abs(a - b) < 1e-3 for a, b in zip(direction, (1, 0)))
                    if horizontal:
                        base = span["origin"][1]
                        box = pymupdf.Rect(rect.x0, base - GLYPH_ABOVE * span["size"],
                                           rect.x1, base + GLYPH_BELOW * span["size"]) & rect
                        page.add_redact_annot(box if not box.is_empty else rect, fill=FILL)
                        redraw.append(((rect.x0, base), text, font, size))
                    else:
                        page.add_redact_annot(rect, text=text, fontname=font,
                                              fontsize=size, fill=FILL, text_color=(0, 0, 0))
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS)
            for origin, text, font, size in redraw:
                page.insert_text(origin, text, fontsize=size, fontname=font, color=(0, 0, 0))
        doc.set_metadata({})
        doc.del_xml_metadata()
        doc.set_toc([])
        for name in list(doc.embfile_names()):
            doc.embfile_del(name)
        data = doc.tobytes(garbage=4, deflate=True, clean=True)
        pages = doc.page_count
        total = sum(len(v) for v in page_lines.values())
    except Exception:
        return MinResult(ERROR, detail="minimizing failed")
    finally:
        doc.close()

    # Independent check: every word left in the output is a mask or a kept word.
    try:
        out = pymupdf.open(stream=data, filetype="pdf")
        try:
            if drop_images and any(p.get_images() for p in out):
                return MinResult(ERROR, detail="images remain after removal")
            for p in out:
                allowed = kept_words[p.number + 1]
                for w in p.get_text("words"):
                    if w[4] not in allowed and not _MASK_ONLY.match(w[4]):
                        return MinResult(ERROR, detail=f"pg. {p.number + 1} still has a "
                                         "line that was meant to be masked")
            if (any(v for k, v in (out.metadata or {}).items() if k != "format")
                    or out.get_toc()):
                return MinResult(ERROR, detail="metadata remains")
        finally:
            out.close()
    except Exception:
        return MinResult(ERROR, detail="verification failed")
    return MinResult(OK, data=data, kept=total - masked, masked=masked, pages=pages,
                     warnings=warnings)
