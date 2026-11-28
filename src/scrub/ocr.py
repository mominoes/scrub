"""Local OCR for pages with no text layer.

One engine for now: Apple Vision (`VNRecognizeTextRequest`), via the `ocrmac` package and
the PyObjC Vision bindings it installs. macOS only, runs on-device, no model downloads.
Page images are passed to Vision as in-memory PNG bytes; nothing is written to disk.

Keep the boundary at `ocr_page(pixmap) -> [(text, rect)]` so another engine can be
added later without touching the redactor.
"""
from __future__ import annotations

import re
import sys

DPI = 300
UNAVAILABLE_HINT_MAC = ("OCR engine (ocrmac) is not installed or failed to load; re-run "
                        "setup (setup-scrub) to install it, then scrub again")
UNAVAILABLE_HINT_OTHER = ("this page is scanned (no text layer); OCR is only supported on "
                          "macOS, so scanned pages cannot be redacted here")

_state: dict = {}


def _load():
    """(Vision, Foundation) modules, or None if OCR can't run here. Cached."""
    if "mods" not in _state:
        mods = None
        if sys.platform == "darwin":
            try:
                import ocrmac.ocrmac  # noqa: F401  (declared dependency; pulls in Vision)
                import Foundation
                import Vision
                mods = (Vision, Foundation)
            except Exception:
                mods = None
        _state["mods"] = mods
    return _state["mods"]


def available() -> bool:
    return _load() is not None


def unavailable_hint() -> str:
    return UNAVAILABLE_HINT_MAC if sys.platform == "darwin" else UNAVAILABLE_HINT_OTHER


def ocr_page(pixmap) -> list:
    """Recognize words in a PyMuPDF Pixmap.

    Returns [(word, pymupdf.Rect)] with rects in pixmap pixel coordinates (origin top
    left). Words are whitespace-separated tokens of each recognized line, each with its
    own box from Vision. Raises RuntimeError if OCR is unavailable or fails.
    """
    import pymupdf
    mods = _load()
    if mods is None:
        raise RuntimeError("OCR unavailable")
    Vision, Foundation = mods
    import objc
    png = pixmap.tobytes("png")
    W, H = pixmap.width, pixmap.height
    out = []
    with objc.autorelease_pool():
        data = Foundation.NSData.dataWithBytes_length_(png, len(png))
        req = Vision.VNRecognizeTextRequest.alloc().init()
        req.setRecognitionLevel_(0)            # accurate
        req.setUsesLanguageCorrection_(False)  # don't "correct" names/IDs into words
        handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(data, None)
        ret = handler.performRequests_error_([req], None)
        ok, err = ret if isinstance(ret, tuple) else (bool(ret), None)
        if not ok or err is not None:
            raise RuntimeError("OCR failed")

        def to_rect(bb):
            x, y = bb.origin.x, bb.origin.y
            w, h = bb.size.width, bb.size.height
            return pymupdf.Rect(x * W, (1 - y - h) * H, (x + w) * W, (1 - y) * H)

        for obs in req.results() or []:
            cands = obs.topCandidates_(1)
            if not cands:
                continue
            cand = cands[0]
            line = str(cand.string())
            line_rect = to_rect(obs.boundingBox())
            for m in re.finditer(r"\S+", line):
                rect = None
                try:
                    r = cand.boundingBoxForRange_error_(
                        Foundation.NSMakeRange(m.start(), m.end() - m.start()), None)
                    box = r[0] if isinstance(r, tuple) else r
                    if box is not None:
                        rect = to_rect(box.boundingBox())
                except Exception:
                    rect = None
                if rect is None or rect.is_empty:
                    rect = line_rect  # coarser, but never smaller than the word
                out.append((m.group(0), rect))
    return out


def self_test() -> bool:
    """True if OCR reads a tiny synthetic page correctly (used by setup)."""
    import pymupdf
    if not available():
        return False
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=100)
    page.insert_text((20, 55), "Scrub OCR 4721", fontsize=20)
    pix = page.get_pixmap(dpi=200, alpha=False)
    doc.close()
    try:
        words = [w for w, _ in ocr_page(pix)]
    except RuntimeError:
        return False
    return " ".join(words).replace(" ", "").lower() == "scrubocr4721"
