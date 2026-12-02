"""Built-in detectors for identifiers that have a checkable structure.

These run on every page, with no entry in identity.yaml, and are deliberately strict to
keep false positives down: a digit string is only flagged if its grouping, length,
checksum and (where one exists) issuer/institution prefix all agree.

- credit_card:   13-19 digits, known network prefix + matching length, Luhn.
- bank_account:  institution(3) + transit(5) + account(7-12) in either cheque order,
                 separated by spaces/dashes; known institution number and the CPA
                 transit checksum (weights 3,7,1) must pass.
- health_card:   Ontario 10 digits (+ optional 2-letter version code), Luhn.
- sin:           9 digits, Luhn, first digit 1-7 or 9.
A number typeset one digit per box ("1 3 0 ...", any 9/10 digits passing Luhn) needs no
label, since ordinary numbers are not laid out that way.
Bare (unseparated) SINs and health card numbers are ambiguous (any 9/10 digit number
passes Luhn 1 time in 10), so those also need a nearby label such as "SIN" or "OHIP"
(or, for health cards, a version code).
"""
from __future__ import annotations

import re

CATEGORIES = ("credit_card", "bank_account", "health_card", "sin")

# One separator between digit groups: a single space/newline, dash, en/em dash or dot.
_SEPS = " \t\r\n -–—."
# Digits typeset one per box ("1 | 3 | 0 ...") may have a wider separator (up to 3 non-word
# characters, e.g. box borders); those only count when every group is a single digit.
_CHAIN = re.compile(r"(?<!\d)\d+(?:[^\w]{1,3}\d+)*(?!\d)")
_GROUP = re.compile(r"\d+")
_VERSION = re.compile(r"[ \t\r\n \-–—]?([A-Z]{2})(?![A-Za-z])")
_MAX_GROUPS = 20  # up to one digit per group ("4 5 3 2 ..." typeset digit by digit)
_ANCHOR_GAP = 60  # max characters between a name and a bare number to treat it as labelled
_CONTEXT = 40  # characters before a number searched for a label

_SIN_LABEL = re.compile(r"(?:\bsin|\bs\.i\.n\.?|social\s+insurance(?:\s+n\w+)?|\bnas)\b"
                        r"[^0-9]{0,30}$", re.IGNORECASE)
_HC_LABEL = re.compile(r"(?:health\s*card|health\s+(?:insurance\s+)?n(?:umber|o)\b\.?|ohip"
                       r"|\bhcn|\bohc)[^0-9]{0,30}$", re.IGNORECASE)

# Canadian financial institution numbers (Payments Canada), the common retail ones.
INSTITUTIONS = {
    "001", "002", "003", "004", "006", "010", "016", "030", "039", "117", "127", "177",
    "219", "241", "242", "245", "260", "270", "276", "290", "294", "309", "310", "314",
    "320", "326", "328", "330", "334", "340", "346", "352", "358", "360", "362", "366",
    "370", "372", "374", "377", "378", "400", "432", "453", "460", "465", "497", "507",
    "508", "509", "540", "563", "568", "570", "580", "590", "592", "593", "597", "599",
    "601", "602", "606", "607", "608", "609", "610", "612", "614", "615", "621", "623",
    "624", "625", "626", "627", "628", "629", "630", "631", "632", "633", "634", "635",
    "636", "637", "638", "639", "640", "809", "810", "815", "819", "825", "828", "829",
    "837", "839", "865",
}


def luhn_ok(digits: str) -> bool:
    total = 0
    for i, c in enumerate(reversed(digits)):
        d = int(c)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _repeated(digits: str) -> bool:
    return len(set(digits)) == 1


def _card_ok(d: str) -> bool:
    n = len(d)
    if _repeated(d) or not luhn_ok(d):
        return False
    p2, p3, p4 = int(d[:2]), int(d[:3]), int(d[:4])
    if d[0] == "4":
        return n in (13, 16, 19)                                        # Visa
    if 51 <= p2 <= 55 or 2221 <= p4 <= 2720:
        return n == 16                                                  # Mastercard
    if p2 in (34, 37):
        return n == 15                                                  # Amex
    if p4 == 6011 or 644 <= p3 <= 649 or p2 == 65:
        return 16 <= n <= 19                                            # Discover
    if p2 == 62:
        return 16 <= n <= 19                                            # UnionPay
    if 3528 <= p4 <= 3589:
        return 16 <= n <= 19                                            # JCB
    if 300 <= p3 <= 305 or p2 in (36, 38, 39):
        return n in (14, 16, 19)                                        # Diners
    return False


def _card_groups_ok(g: list) -> bool:
    if len(g) == 1 or set(g) == {1}:
        return True
    if g[:-1] == [4] * (len(g) - 1) and 1 <= g[-1] <= 4:
        return True
    return g in ([4, 6, 5], [4, 6, 4])


def _transit_ok(inst: str, transit: str) -> bool:
    if inst not in INSTITUTIONS:
        return False
    s = "0" + inst + transit
    return sum(int(c) * w for c, w in zip(s, (3, 7, 1) * 3)) % 10 == 0


def _bank_ok(g: list, groups: list) -> bool:
    if len(g) != 3 or not 7 <= g[2] <= 12:
        return False
    a, b, acct = groups
    if g[:2] == [3, 5]:
        ok = _transit_ok(a, b)
    elif g[:2] == [5, 3]:
        ok = _transit_ok(b, a)
    else:
        return False
    return ok and not _repeated(acct)


def _labelled(text: str, start: int, label: re.Pattern) -> bool:
    return bool(label.search(text[max(0, start - _CONTEXT):start]))


def _near_anchor(anchors, start: int, end: int) -> bool:
    return any(-_ANCHOR_GAP <= start - b <= _ANCHOR_GAP or -_ANCHOR_GAP <= a - end <= _ANCHOR_GAP
               for a, b in anchors)


def detect_spans(text: str, anchors=()) -> list:
    """[(start, end, category)] of detected structured identifiers, non-overlapping.

    anchors: [(start, end)] of known personal data in text (the person's name); a bare
    SIN / health card number right next to one counts as labelled, since "Name, First
    123456789" is how footers and headers print them.
    """
    found = []  # (priority, -length, start, end, category)
    for chain in _CHAIN.finditer(text):
        groups = [(m.start() + chain.start(), m.end() + chain.start(), m.group())
                  for m in _GROUP.finditer(chain.group())]
        for i in range(len(groups)):
            for j in range(i, min(len(groups), i + _MAX_GROUPS)):
                win = groups[i:j + 1]
                seps = {text[win[k][1]:win[k + 1][0]] for k in range(len(win) - 1)}
                ones = set(w[2] for w in win) <= set("0123456789") and \
                    all(len(w[2]) == 1 for w in win)
                if not ones and any(len(x) != 1 or x not in _SEPS for x in seps):
                    continue
                if len({"-" if s in ("-", "–", "—") else
                        "." if s == "." else " " for s in seps}) > 1:
                    continue
                lens = [len(w[2]) for w in win]
                digits = "".join(w[2] for w in win)
                start, end = win[0][0], win[-1][1]
                n = len(digits)
                if n < 9 or n > 20:
                    continue
                cat = None
                if n >= 15 and _bank_ok(lens, [w[2] for w in win]):
                    cat = "bank_account"
                elif 13 <= n <= 19 and _card_groups_ok(lens) and _card_ok(digits):
                    cat = "credit_card"
                elif n == 10 and (lens in ([10], [4, 3, 3]) or ones) and \
                        digits[0] != "0" and not _repeated(digits) and luhn_ok(digits):
                    vm = _VERSION.match(text, end)
                    if lens == [4, 3, 3] or ones or vm or _labelled(text, start, _HC_LABEL) \
                            or _near_anchor(anchors, start, end):
                        if vm:
                            end = vm.end()
                        cat = "health_card"
                elif n == 9 and (lens in ([9], [3, 3, 3]) or ones) and \
                        digits[0] in "12345679" and not _repeated(digits) and luhn_ok(digits):
                    if lens == [3, 3, 3] or ones or _labelled(text, start, _SIN_LABEL) \
                            or _near_anchor(anchors, start, end):
                        cat = "sin"
                if cat:
                    found.append((CATEGORIES.index(cat) if cat != "bank_account" else -1,
                                  start - end, start, end, cat))
    found.sort()
    taken, out = [], []
    for _, _, a, b, cat in found:
        if any(a < y and x < b for x, y in taken):
            continue
        taken.append((a, b))
        out.append((a, b, cat))
    return sorted(out)
