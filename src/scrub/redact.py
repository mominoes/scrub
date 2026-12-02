"""Redact identifiers inside a PDF, keeping the original layout.

Deterministic code only; no LLM ever sees the input. Each identifier word is removed
from the PDF (text, and pixels of any image underneath) and replaced by a same-shape
mask: letters -> X/x, digits -> 0, everything else unchanged. The result is re-opened
and independently verified; anything not "ok" carries no output bytes (fails closed).

Pages with no text layer (scans) are OCR'd locally (see ocr.py): identifier words are
blanked in the page image and a mask is drawn on top. Those pages are verified by
re-OCRing the output, with confusable-aware fuzzy matching on top of the normal check.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .detectors import detect_spans
from .identity import Identity, compile_replacer, normalize, variant_regex

MIN_PAGE_CHARS = 20
# Normalized variants at least this long are searched as substrings of the normalized
# text; shorter ones (e.g. a 4-letter first name) use a word-bounded regex instead, to
# avoid false "leaks" from concatenated unrelated text.
MIN_SUBSTRING_LEN = 5
FILL = (0.85, 0.85, 0.85)
# OCR boxes hug the glyphs; grow them (fraction of box height) so no ink survives.
# Less sideways: word gaps are only ~0.25 of the height and neighbours must stay legible.
OCR_PAD_Y, OCR_PAD_X = 0.08, 0.05

OK, NEEDS_OCR, ENCRYPTED, LEAK, ERROR = "ok", "needs_ocr", "encrypted", "leak", "error"
OCR_MODES = ("auto", "off", "force")


@dataclass
class Result:
    status: str
    data: bytes = b""                 # redacted PDF bytes; only when status == "ok"
    counts: dict = field(default_factory=dict)    # category -> redaction count
    findings: list = field(default_factory=list)  # leak only: category names (never values)
    warnings: list = field(default_factory=list)
    pages: int = 0
    detail: str = ""
    ocr_pages: list = field(default_factory=list)  # 1-based page numbers that were OCR'd
    hint: str = ""                    # what to do next (failures only); no values
    explain: list = field(default_factory=list)  # explain=True: shape-only lines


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
    # built-in: cards, SIN, health card, bank accounts; names anchor bare SIN/health numbers
    spans += detect_spans(text, [(a, b) for a, b, c in spans if c == "name"])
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


def _norm_index(text: str):
    """(normalized text, index map): lowercase ASCII letters/digits only, and for each
    normalized char its position in text."""
    keep = [i for i, c in enumerate(text) if len(c.lower()) == 1 and c.lower() in _ALNUM]
    return "".join(text[i].lower() for i in keep), keep


_ALNUM = set("abcdefghijklmnopqrstuvwxyz0123456789")


def _digit_bounded(text: str, a: int, b: int) -> bool:
    """True if text[a:b] is not directly preceded or followed by a digit."""
    return not (a > 0 and text[a - 1].isdigit()) and not (b < len(text) and text[b].isdigit())


def verify_hits(text: str, identity: Identity) -> list:
    """Independent leak check: [(category, check, start, end)], one per matching variant,
    with start/end the first hit's position in text. Never used to build output.

    - long variants ('normalized'): lowercase, strip everything but letters and digits,
      and search as a substring, so any spacing or punctuation is caught. Number-only
      variants (phones, numeric IDs) must not sit inside a longer digit run.
    - short variants ('word'): word-bounded regex, to avoid hits inside unrelated words.
    Build `identity` from the FULL identity file, not from whatever the redactor used.
    """
    hits = []
    norm, keep = _norm_index(text)
    for v in identity.variants():
        n = normalize(v.text)
        if not n:
            continue
        if len(n) >= MIN_SUBSTRING_LEN:
            numeric = n.isdigit()
            p = norm.find(n)
            while p != -1:
                a, b = keep[p], keep[p + len(n) - 1] + 1
                if not numeric or _digit_bounded(text, a, b):
                    hits.append((v.count_key, "normalized", a, b))
                    break
                p = norm.find(n, p + 1)
        else:
            m = re.search(variant_regex(v.text), text, re.IGNORECASE)
            if m:
                hits.append((v.count_key, "word", m.start(), m.end()))
    hits += [(cat, "detector", a, b) for a, b, cat in detect_spans(text)]
    return hits


def verify_text(text: str, identity: Identity) -> list:
    """Category names of identifiers still present in text (empty = clean)."""
    return sorted({h[0] for h in verify_hits(text, identity)})


# ------------------------------------------------------------------ OCR-only matching
# OCR misreads look-alike characters; fold them so "Testpers0n" / "Jonathan" with an
# l-for-I still match. Used only on OCR text: it would over-match on real text layers.
_FOLD = str.maketrans({"0": "o", "1": "l", "i": "l", "|": "l"})
_LETTER_LIKE_DIGITS = set("01")        # can be misread o / l / I
_DIGIT_LIKE_LETTERS = set("oli")       # can be misread 0 / 1


def _fold(s: str) -> str:
    """Lowercase char by char (length kept, so indexes line up) and fold confusables."""
    return "".join(c.lower() if len(c.lower()) == 1 else c for c in s).translate(_FOLD)


def _within_one_edit(a: str, b: str) -> bool:
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la > lb:
        a, b, la, lb = b, a, lb, la
    i = 0
    while i < la and a[i] == b[i]:
        i += 1
    if la == lb:
        return a[i + 1:] == b[i + 1:]       # one substitution
    return a[i:] == b[i + 1:]               # one insertion into a


def _approx_find(hay: str, needle: str, same_length: bool = False):
    """(start, end) of every window of hay within edit distance 1 of needle.
    same_length: substitutions only (no inserted or dropped character).

    One edit can only touch one half of the needle, so the other half occurs exactly:
    find each half with str.find and test the few windows around it.
    """
    L = len(needle)
    h = L // 2
    found = set()
    for part, off in ((needle[:h], 0), (needle[h:], h)):
        p = hay.find(part)
        while p != -1:
            for dl in ((0,) if same_length else (0, -1, 1)):
                if off == 0:
                    starts = [p]
                else:  # part is the tail: the window ends where the part ends
                    starts = [p + len(part) - (L + dl)]
                for st in starts:
                    en = st + L + dl
                    if st >= 0 and en <= len(hay) and _within_one_edit(hay[st:en], needle):
                        found.add((st, en))
                        break
            p = hay.find(part, p + 1)
    return sorted(found)


def fuzzy_spans(text: str, identity: Identity) -> list:
    """[(start, end, category)] of OCR-tolerant matches of identity variants in text."""
    return [(a, b, cat) for a, b, cat, _ in _fuzzy_matches(text, identity)]


def _fuzzy_matches(text: str, identity: Identity) -> list:
    """[(start, end, category, variant text)]; see fuzzy_spans.

    Long variants (>= MIN_SUBSTRING_LEN normalized chars) match with confusables folded
    and up to one edit, across punctuation; short ones match exactly after folding,
    word-bounded. A fuzzy match must look like an OCR misread of the value:
    - a one-word value must match inside one word (no gluing "20 min..." together), and
      any non-number value must match whole words (not the middle of "20minutes");
    - a letters-only value may contain digits only where they look like letters (0, 1),
      and a number-only value may contain letters only where they look like digits.
    """
    folded = _fold(text)
    keep = [i for i, c in enumerate(folded) if c.isascii() and c.isalnum()]
    norm = "".join(folded[i] for i in keep)
    spans = []
    for v in identity.variants():
        n = _fold(normalize(v.text))
        if not n:
            continue
        if len(n) >= MIN_SUBSTRING_LEN:
            raw = normalize(v.text)
            # numbers: substitutions only, so a neighbouring digit can't be pulled in
            numeric = raw.isdigit()
            alpha = raw.isalpha()
            one_word = not any(c.isspace() for c in v.text.strip())
            for a, b in _approx_find(norm, n, same_length=numeric):
                a, b = keep[a], keep[b - 1] + 1
                seen = text[a:b]
                if numeric and not _digit_bounded(text, a, b):
                    continue
                if not numeric and ((a > 0 and text[a - 1].isalnum())
                                    or (b < len(text) and text[b].isalnum())):
                    continue  # must be whole word(s), not the middle of "20minutes"
                if one_word and any(c.isspace() for c in seen):
                    continue
                if alpha and any(c.isdigit() and c not in _LETTER_LIKE_DIGITS for c in seen):
                    continue
                if numeric and any(c.isalpha() and c.lower() not in _DIGIT_LIKE_LETTERS
                                   for c in seen):
                    continue
                spans.append((a, b, v.count_key, v.text))
        else:
            for m in re.finditer(variant_regex(_fold(v.text)), folded, re.IGNORECASE):
                spans.append((m.start(), m.end(), v.count_key, v.text))
    return spans


def verify_ocr_hits(text: str, identity: Identity) -> list:
    """verify_hits plus OCR-tolerant fuzzy matches ('ocr-fuzzy'), same tuple shape."""
    hits = verify_hits(text, identity)
    seen = set()
    for a, b, cat in fuzzy_spans(text, identity):
        if cat not in seen:
            seen.add(cat)
            hits.append((cat, "ocr-fuzzy", a, b))
    return hits


def verify_ocr_text(text: str, identity: Identity) -> list:
    """verify_text plus OCR-tolerant fuzzy matching. Category names only."""
    return sorted({h[0] for h in verify_ocr_hits(text, identity)})


# ------------------------------------------------------------------ leak explanations
EXPLAIN_CONTEXT = 15
MAX_EXPLAIN = 20
MAX_REDACTED = 300


def _shape(s: str) -> str:
    """Stricter than mask(): every letter of any script -> X/x, every digit -> 0.
    Whitespace other than a plain space or newline (e.g. a non-breaking space, which
    PDFs use to glue words together) is shown as '·' so it stays visible."""
    return "".join("0" if c.isdigit() else "X" if c.isupper() else "x" if c.isalnum()
                   else "·" if c.isspace() and c not in " \n\r\t" else c for c in s)


def explain_hit(where: str, cat: str, check: str, text: str, a: int, b: int) -> str:
    """One shape-only line: where, category, which check, the hit in [brackets] with
    some context. Letters and digits are masked, so no values are shown; punctuation and
    spacing are kept because they are usually what explains a miss (e.g. an en dash)."""
    s, e = max(0, a - EXPLAIN_CONTEXT), min(len(text), b + EXPLAIN_CONTEXT)
    shown = _shape(text[s:a]) + "[" + _shape(text[a:b]) + "]" + _shape(text[b:e])
    shown = " ".join(shown.split())
    return f'leftover {where}: {cat} via {check} check: "{shown}"'


def _explain_lines(hits) -> list:
    """Shape-only lines for [(where, text, (cat, check, a, b))], one per distinct spot:
    hits inside another hit of the same category and place are dropped."""
    hits = sorted(hits, key=lambda h: (h[0], h[2][0], h[2][2], -h[2][3]))
    kept = []
    for where, t, (cat, check, a, b) in hits:
        if any(w == where and c == cat and a2 <= a and b <= b2
               for w, _, (c, _, a2, b2) in kept):
            continue
        kept.append((where, t, (cat, check, a, b)))
    return [explain_hit(w, c, k, t, a, b) for w, t, (c, k, a, b) in kept[:MAX_EXPLAIN]]


def _exact_matches(text: str, identity: Identity) -> list:
    """[(start, end, category, variant text)] of the redactor's own matches (unmerged)."""
    rx, variants = compile_replacer(identity)
    if rx is None:
        return []
    return [(m.start(), m.end(), variants[m.lastindex - 1].count_key,
             variants[m.lastindex - 1].text) for m in rx.finditer(text)]


def _page_hits(words, identity: Identity, fuzzy: bool = False, explain=None, where=""):
    """({word index: masked?}, [category per match]) for the words on one page.

    explain: optional list; gets one shape-only line per match saying which identity
    value (by category and shape) matched where, and how many words it masks.
    """
    joined, bounds = "", []
    for w in words:
        bounds.append((len(joined), len(joined) + len(w[4])))
        joined += w[4] + " "
    hit, cats = set(), []
    spans = find_spans(joined, identity)
    extra = []
    if fuzzy:
        # count fuzzy matches only where the exact matcher found nothing
        extra = [s for s in _fuzzy_matches(joined, identity)
                 if not any(a < s[1] and s[0] < b for a, b, _ in spans)]
        spans += [(a, b, cat) for a, b, cat, _ in extra]
    for a, b, cat in spans:
        cats.append(cat)
        hit.update(i for i, (s, e) in enumerate(bounds) if s < b and e > a)
    if explain is not None:
        found = [(m, "exact") for m in _exact_matches(joined, identity)]
        found += [(m, "ocr-fuzzy") for m in extra]
        for (a, b, cat, vtext), check in found:
            masked = [joined[s:e] for s, e in bounds if s < b and e > a]
            s0, e0 = max(0, a - EXPLAIN_CONTEXT), min(len(joined), b + EXPLAIN_CONTEXT)
            ctx = _shape(joined[s0:a]) + "[" + _shape(joined[a:b]) + "]" + _shape(joined[b:e0])
            line = (f'redacted {where}: {cat} via {check} match on identity value shaped '
                    f'"{_shape(vtext)}", masks {len(masked)} word(s): '
                    f'"{" ".join(ctx.split())}"')
            glued = [m for m in masked if any(c.isspace() for c in m)]
            if glued:  # PDFs can join words with non-breaking spaces; all of it is masked
                line += "; the PDF stores " + ", ".join(f'"{_shape(m)}"' for m in glued) + \
                        " as one word, so all of it is masked"
            explain.append(line)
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
    """lookup(rect) -> (span dict, line direction) of the span under rect's centre."""
    spans = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            spans += [(s["bbox"], s, tuple(line.get("dir", (1, 0)))) for s in line["spans"]]

    def lookup(rect):
        cx, cy = (rect.x0 + rect.x1) / 2, (rect.y0 + rect.y1) / 2
        for (x0, y0, x1, y1), s, d in spans:
            if x0 <= cx <= x1 and y0 <= cy <= y1:
                return s, d
        return None, None
    return lookup


# Glyph extent around the baseline, as a fraction of the font size. Word boxes from
# PyMuPDF span the font's full line height (often 1.2x the size or more), which makes
# redaction boxes much taller than the text; these hug ascenders and descenders instead.
GLYPH_ABOVE, GLYPH_BELOW = 0.82, 0.24
_DESCENDERS = set("gjpqy,;()[]{}|/@$")


def _redact_page(page, identity: Identity, counts: dict, explain=None):
    """Remove every word on any line holding an identifier, then redraw the line.

    MuPDF's text removal drops the advance of deleted glyphs, so the rest of the same
    text run shifts left. Redrawing every word of an affected line at its original
    baseline, font and size (identifiers masked) keeps the layout; other lines are not
    touched. Boxes are sized to the glyphs, not the font's line height.
    """
    import pymupdf
    for link in page.get_links():
        page.delete_link(link)
    for annot in list(page.annots() or []):
        page.delete_annot(annot)
    for widget in list(page.widgets() or []):
        page.delete_widget(widget)
    words = page.get_text("words")
    hit, cats = _page_hits(words, identity, explain=explain,
                           where=f"pg. {page.number + 1} text")
    for c in cats:
        counts[c] = counts.get(c, 0) + 1
    if not hit:
        return
    lines = {(words[i][5], words[i][6]) for i in hit}
    lookup = _span_lookup(page)
    redraw = []
    for i, w in enumerate(words):
        if (w[5], w[6]) not in lines:
            continue
        rect = pymupdf.Rect(w[:4])
        span, direction = lookup(rect)
        if i in hit:
            text, fill, color = mask(w[4]), FILL, (0, 0, 0)
        else:
            text, fill = w[4], None
            color = pymupdf.sRGB_to_pdf(span["color"]) if span else (0, 0, 0)
        font = _font_for(span["flags"]) if span else "helv"
        size = span["size"] if span else rect.height / 1.2
        width = pymupdf.get_text_length(text, font, size)
        # Word boxes are a hair narrower than the font's advance width, and a mask can be
        # slightly wider than the word ("X" > most letters); only shrink beyond 3%.
        if width > rect.width * 1.03:
            size = max(size * rect.width * 1.03 / width, 1)
        horizontal = span is not None and all(abs(a - b) < 1e-3
                                              for a, b in zip(direction, (1, 0)))
        if horizontal:
            base = span["origin"][1]
            box = pymupdf.Rect(rect.x0, base - GLYPH_ABOVE * span["size"],
                               rect.x1, base + GLYPH_BELOW * span["size"]) & rect
            page.add_redact_annot(box if not box.is_empty else rect, fill=fill)
            redraw.append(((rect.x0, base), text, font, size, color))
        else:  # rotated / vertical text: let the redaction draw it in the word box
            page.add_redact_annot(rect, text=text, fontname=font, fontsize=size,
                                  fill=fill, text_color=color)
    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS)
    for origin, text, font, size, color in redraw:
        page.insert_text(origin, text, fontsize=size, fontname=font, color=color)


def _ocr_words(page) -> list:
    """OCR one page: [(x0, y0, x1, y1, word)] in page (unrotated) coordinates."""
    import pymupdf

    from . import ocr
    zoom = ocr.DPI / 72
    mat = pymupdf.Matrix(zoom, zoom)
    pix = page.get_pixmap(matrix=mat, alpha=False, colorspace=pymupdf.csRGB)
    inv = ~(page.rotation_matrix * mat)
    ox, oy = pix.x, pix.y  # pixmap origin in device space (usually 0, 0)
    try:
        found = ocr.ocr_page(pix)
    finally:
        del pix  # in memory only; never written anywhere
    out = []
    for text, r in found:
        q = pymupdf.Rect(r.x0 + ox, r.y0 + oy, r.x1 + ox, r.y1 + oy) * inv
        q.normalize()
        out.append((q.x0, q.y0, q.x1, q.y1, text))
    return out


def _redact_ocr_page(page, identity: Identity, counts: dict, explain=None):
    """Blank the pixels of every OCR'd identifier word and draw its mask on top."""
    import pymupdf
    words = _ocr_words(page)
    hit, cats = _page_hits(words, identity, fuzzy=True, explain=explain,
                           where=f"pg. {page.number + 1} ocr")
    for c in cats:
        counts[c] = counts.get(c, 0) + 1
    if not hit:
        return
    for i in sorted(hit):
        x0, y0, x1, y1, _ = words[i]
        # pad in display space (x/y swap on rotated pages), then back to page space
        r = pymupdf.Rect(x0, y0, x1, y1) * page.rotation_matrix
        py, px = r.height * OCR_PAD_Y, r.height * OCR_PAD_X
        r = pymupdf.Rect(r.x0 - px, r.y0 - py, r.x1 + px, r.y1 + py) * page.derotation_matrix
        page.add_redact_annot(r, fill=FILL)
    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS)
    # Masks go where the word was, not over the padded box, so the gap to neighbouring
    # words stays visible (otherwise re-OCR glues them: "or xxx@..." -> "Orxxx@...").
    # Pages may be rotated: draw in the unrotated space, rotated like the page.
    shown = [pymupdf.Rect(w[:4]) * page.rotation_matrix for w in words]  # as displayed
    for i in sorted(hit):
        r = shown[i]
        # The OCR line: words whose vertical centre falls inside this word's box. Word
        # boxes vary (digits have no descenders), so size and baseline come from the line.
        line = [j for j, q in enumerate(shown) if r.y0 <= (q.y0 + q.y1) / 2 <= r.y1] or [i]
        top, bottom = min(shown[j].y0 for j in line), max(shown[j].y1 for j in line)
        line_h = bottom - top
        text = mask(words[i][4])
        # Font size of the line: what each word's width implies in Helvetica, median
        # (Vision boxes run from glyph tops to the baseline, plus descenders only if
        # the line has any, so height alone is a poor estimate). Shrink a mask only if
        # it would not fit its own word.
        def fit(t, width):
            return width / max(pymupdf.get_text_length(t, "helv", 1), 1e-6)
        est = sorted(fit(words[j][4], shown[j].width) for j in line)
        size = min(est[len(est) // 2], line_h * 1.3, fit(text, r.width))
        size = max(size, 1)
        descenders = any(c in _DESCENDERS for j in line for c in words[j][4])
        base_y = bottom - (GLYPH_BELOW * size if descenders else 0)
        base = pymupdf.Point(r.x0, base_y) * page.derotation_matrix
        page.insert_text(base, text, fontsize=size, fontname="helv", color=(0, 0, 0),
                         rotate=page.rotation)


def _all_text(doc) -> list:
    """[(where, text)] for every string that could carry an identifier: page text,
    metadata, outline, attachment names."""
    out = [(f"pg. {p.number + 1} text", p.get_text()) for p in doc]
    out += [(f"metadata {k}", str(v)) for k, v in (doc.metadata or {}).items() if v]
    out += [("outline", str(t[1])) for t in doc.get_toc()]
    out += [("attachment name", n) for n in doc.embfile_names()]
    return out


def format_pages(nums) -> str:
    """[1, 2, 3, 5] -> 'pg. 1-3,5'."""
    nums = sorted(set(nums))
    parts, i = [], 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        parts.append(str(nums[i]) if i == j else f"{nums[i]}-{nums[j]}")
        i = j + 1
    return "pg. " + ",".join(parts)


def redact_pdf(path, identity: Identity, verify_identity: Identity | None = None,
               ocr: str = "auto", explain: bool = False, on_page=None) -> Result:
    """Redact one PDF. Fails closed: anything but status 'ok' carries no bytes.

    ocr: 'auto' OCRs only pages with no text layer, 'force' OCRs every page (also
    catches text inside images on text pages), 'off' refuses scanned pages (needs_ocr).
    explain: fill Result.explain with shape-only lines (no values): one per redaction
    ('redacted ...': which identity value, by category and shape, matched where) and, on
    a leak, one per leftover identifier ('leftover ...').
    on_page: optional callback(page_number_1based, page_count) after each page is redacted.
    """
    import pymupdf

    from . import ocr as ocr_engine
    if ocr not in OCR_MODES:
        raise ValueError(f"ocr must be one of {OCR_MODES}")
    try:
        doc = pymupdf.open(str(path))
    except Exception:
        return Result(ERROR, detail="cannot open")
    counts: dict = {}
    warnings = []
    red_lines: list | None = [] if explain else None
    try:
        if doc.needs_pass or doc.is_encrypted:
            return Result(ENCRYPTED, hint="password protected: ask the user to save an "
                                          "unlocked copy, then scrub that")
        if doc.page_count == 0:
            return Result(NEEDS_OCR, detail="no pages")
        scanned = [p.number for p in doc if len(p.get_text().strip()) < MIN_PAGE_CHARS]
        if ocr == "off" and scanned:
            return Result(NEEDS_OCR, detail=f"page {scanned[0] + 1}",
                          hint="scanned page with no text layer and OCR is off; "
                               "re-run without --ocr off")
        # auto: also OCR text pages that carry images (footers, logos, pasted IDs and
        # stamps are often images or outlines with no text layer); only if OCR is there
        with_images = [p.number for p in doc if p.number not in scanned and p.get_images()]
        if ocr == "force":
            ocr_idx = list(range(doc.page_count))
        elif ocr == "auto" and ocr_engine.available():
            ocr_idx = sorted(scanned + with_images)
        else:
            ocr_idx = scanned
        if [i for i in ocr_idx if i in scanned] and not ocr_engine.available():
            return Result(NEEDS_OCR, detail=f"page {ocr_idx[0] + 1}",
                          hint=ocr_engine.unavailable_hint())
        if ocr == "force" and not ocr_engine.available():
            return Result(NEEDS_OCR, detail="page 1", hint=ocr_engine.unavailable_hint())
        n_images = sum(len(doc[i].get_images()) for i in range(doc.page_count)
                       if i not in ocr_idx)
        if n_images:
            warnings.append(f"{n_images} image(s): text drawn inside images is only "
                            "redacted where the page has a text layer for it "
                            "(--ocr force also reads images)")
        if ocr_idx:
            warnings.append(f"OCR used on {format_pages(i + 1 for i in ocr_idx)}: "
                            "handwriting, stamps and poor-quality scans may not be "
                            "recognized; skim the copy before sharing")
        for page in doc:
            _redact_page(page, identity, counts, red_lines)
            if page.number in ocr_idx:
                _redact_ocr_page(page, identity, counts, red_lines)
            if on_page:
                on_page(page.number + 1, doc.page_count)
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

    vid = verify_identity or identity
    try:
        out = pymupdf.open(stream=data, filetype="pdf")
        try:
            texts = _all_text(out)
            # scanned pages: what a reader would see, re-read by OCR from the output
            ocr_texts = [(f"pg. {i + 1} ocr", " ".join(w[4] for w in _ocr_words(out[i])))
                         for i in ocr_idx]
        finally:
            out.close()
    except Exception:
        return Result(ERROR, detail="verification failed")
    hits = [(where, t, h) for where, t in texts for h in verify_hits(t, vid)]
    hits += [(where, t, h) for where, t in ocr_texts for h in verify_ocr_hits(t, vid)]
    findings = {h[0] for _, _, h in hits}
    ocr_pages = [i + 1 for i in ocr_idx]
    if findings:
        lines = _explain_lines(hits) + (red_lines or [])[:MAX_REDACTED] if explain else []
        return Result(LEAK, counts=counts, findings=sorted(findings), ocr_pages=ocr_pages,
                      explain=lines,
                      hint="an identifier is still readable after redaction; add the "
                           "spelling that appears in the document to the identity file "
                           "(extra_terms), then scrub again")
    return Result(OK, data=data, counts=counts, warnings=warnings, pages=pages,
                  ocr_pages=ocr_pages, explain=(red_lines or [])[:MAX_REDACTED])
