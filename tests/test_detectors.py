from scrub.detectors import detect_spans, luhn_ok


def cats(text):
    return [(c, text[a:b]) for a, b, c in detect_spans(text)]


def test_credit_cards():
    assert cats("Card 4111 1111 1111 1111.") == [("credit_card", "4111 1111 1111 1111")]
    assert cats("5500-0000-0000-0004") == [("credit_card", "5500-0000-0000-0004")]
    assert cats("amex 378282246310005") == [("credit_card", "378282246310005")]
    assert cats("4111 1111 1111 1112") == []        # fails Luhn
    assert cats("1234 5678 9012 3452") == []        # no network prefix
    assert cats("0000 0000 0000 0000") == []        # masked output is never re-flagged


def test_sin():
    assert cats("130 692 544") == [("sin", "130 692 544")]
    assert cats("130-692-544") == [("sin", "130-692-544")]
    assert cats("130692544") == []                  # bare 9 digits need a label
    assert cats("SIN: 130692544") == [("sin", "130692544")]
    assert cats("130 692 545") == []                # fails Luhn
    assert cats("046 454 286") == []                # leading 0 is never issued
    assert cats("000-000-000") == []


def test_health_card_and_bank_account():
    assert cats("2938-410-657-AB") == [("health_card", "2938-410-657-AB")]
    assert cats("2938410657") == []                 # bare 10 digits, no label/version
    assert cats("OHIP 2938410657") == [("health_card", "2938410657")]
    assert cats("2938-410-658") == []               # fails Luhn
    assert cats("0000-000-000-XX") == []
    assert [c for c, _ in cats("004-12342-1234567")] == ["bank_account"]
    assert [c for c, _ in cats("12342-004-1234567")] == ["bank_account"]
    assert cats("004-12343-1234567") == []          # transit checksum fails
    assert cats("999-12342-1234567") == []          # unknown institution
    assert luhn_ok("4111111111111111")


def test_pdf_end_to_end(tmp_path, persona):
    from conftest import make_pdf, page_text
    from scrub.redact import OK, redact_pdf
    pdf = make_pdf(tmp_path / "d.pdf", ["Card 4111 1111 1111 1111 and SIN 130-692-544 done.",
                                         "Invoice 123456782 total."])
    res = redact_pdf(pdf, persona)
    assert res.status == OK, (res.status, res.findings)
    text = page_text(res.data)
    assert "4111" not in text and "692" not in text
    assert "123456782" in text
    assert {"credit_card", "sin"} <= set(res.counts)


def test_digit_by_digit_spacing():
    assert cats("Card 4 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1.") == \
        [("credit_card", "4 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1")]
    assert cats("SIN 1 3 0 6 9 2 5 4 4") == [("sin", "1 3 0 6 9 2 5 4 4")]
    assert cats("1 3 0 6 9 2 5 4 4") == [("sin", "1 3 0 6 9 2 5 4 4")]   # boxes need no label
    assert cats("Social insurance number (SIN) of the filer: 1 | 3 | 0 | 6 | 9 | 2 | 5 | 4 | 4") \
        == [("sin", "1 | 3 | 0 | 6 | 9 | 2 | 5 | 4 | 4")]
    assert cats("1 3 0 6 9 2 5 4 5") == []          # fails Luhn
    assert cats("12, 345, 678") == []               # wide separators only for single digits
    assert cats("OHIP 2 9 3 8 4 1 0 6 5 7") == [("health_card", "2 9 3 8 4 1 0 6 5 7")]


def test_bare_number_next_to_name_anchor():
    t = "Doe, Jane\n130692544\nPage 1 of 36"
    assert detect_spans(t) == []
    assert [(c, t[a:b]) for a, b, c in detect_spans(t, [(0, 9)])] == [("sin", "130692544")]
    assert detect_spans("x" * 200 + "130692544", [(0, 9)]) == []   # too far from the name
