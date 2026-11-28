"""Regex detectors for identifiers that are not (necessarily) in the identity file.

Dates are deliberately not detected: only the DOB (from the identity file) is redacted.
"""
from __future__ import annotations

import re

_PC = r"[ABCEGHJ-NPRSTVXY]\d[ABCEGHJ-NPRSTV-Z]"
_PCT = r"\d[ABCEGHJ-NPRSTV-Z]\d"

# (name, regex); order matters for a single left-to-right pass.
DETECTORS = [
    ("email", r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}"),
    # North American phone: needs separators or parentheses (bare digit runs hit "id").
    ("phone",
     r"(?<!\d)(?:\+?1[ .\-])?(?:\(\d{3}\)[ .\-]?|\d{3}[ .\-])\d{3}[ .\-]\d{4}(?!\d)"),
    ("postal", rf"(?<![A-Za-z0-9]){_PC}[ \-]?{_PCT}(?![A-Za-z0-9])"),
    ("zip4", r"(?<!\d)\d{5}-\d{4}(?!\d)"),
    ("id", r"(?<!\d)\d{8,}(?!\d)"),
]

_COMBINED = re.compile("|".join(f"({rx})" for _, rx in DETECTORS), re.IGNORECASE)
# Our own redaction masks (only x / X / 0 plus punctuation) must not count as leaks.
_MASKED = re.compile(r"[^A-Za-z0-9]*(?:[Xx0][^A-Za-z0-9]*)+")


def find(text: str) -> list:
    """[(start, end, 'auto:<name>')] for every detector match."""
    return [(m.start(), m.end(), f"auto:{DETECTORS[m.lastindex - 1][0]}")
            for m in _COMBINED.finditer(text)]


def scan(text: str) -> list:
    """Names of detector categories that still match in text (no values)."""
    return sorted({DETECTORS[m.lastindex - 1][0] for m in _COMBINED.finditer(text)
                   if not _MASKED.fullmatch(m.group(0))})
