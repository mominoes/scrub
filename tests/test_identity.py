from scrub.identity import load_identity, normalize
from scrub.redact import mask, mask_text, verify_text

from conftest import PERSONA as ID


def texts(tag=None):
    return {v.text.lower() for v in ID.variants() if tag is None or v.tag == tag}


def test_name_variants():
    t = texts("NAME")
    for want in ["jonathan q. testperson", "testperson, jonathan", "jonathan testperson",
                 "j. q. testperson", "jq testperson", "jonathan", "testperson", "jon"]:
        assert want in t, want
    assert "q" not in t  # single letters are never redacted on their own


def test_dob_variants():
    t = texts("DOB")
    for want in ["1984-07-09", "09/07/1984", "07/09/1984", "09-07-1984", "jul 9, 1984",
                 "july 9, 1984", "9 jul 1984", "19840709", "9/7/1984", "jul 09, 1984"]:
        assert want in t, want


def test_phone_id_postal_address_variants():
    assert {"555-010-0199", "5550100199", "(555) 010-0199", "555.010.0199",
            "+1 555-010-0199"} <= texts("PHONE")
    assert {"1234-567-890-ab", "1234 567 890 ab", "1234567890ab"} <= texts("ID:account")
    a = texts("ADDRESS")
    assert {"123 fake street", "a1b 2c3", "a1b2c3"} <= a


def test_longest_first():
    lens = [len(v.text) for v in ID.variants()]
    assert lens == sorted(lens, reverse=True)


def test_mask():
    assert mask("Jon-Smith, 4.1 A9") == "Xxx-Xxxxx, 0.0 X0"


def test_mask_text_handles_linebreak_markdown_and_case():
    src = ("Name: Jonathan\nQ. Testperson / TESTPERSON, JONATHAN / **Jon** **Testperson**\n"
           "DOB Jul 9, 1984 and 09/07/1984; HC 1234 567 890 AB; call (555) 010-0199; "
           "[mail](mailto:jon@example.com); 123 Fake  Street; Acme Corp")
    out, counts = mask_text(src, ID)
    assert verify_text(out, ID) == []
    for bad in ["jonathan", "testperson", "1984", "1234", "010-0199", "example.com",
                "fake", "acme"]:
        assert bad not in out.lower()
    assert counts["name"] >= 3 and counts["dob"] == 2
    assert counts["account"] == 1 and counts["phone"] == 1 and counts["email"] == 1


def test_untouched_content():
    src = "Total 4.1 units (H). Paid 2016-05-02. Rate 6.0%. Ratio 138/88. Level 60%."
    out, counts = mask_text(src, ID)
    assert out == src and counts == {}


def test_verifier_flags_leftover_without_value():
    findings = verify_text("seen on 9 Jul 1984 by testperson", ID)
    assert "dob" in findings and "name" in findings
    assert all("1984" not in f and "testperson" not in f for f in findings)


def test_verifier_ignores_masks():
    assert verify_text("Xxxxxxxx 0000-00-00 (000) 000-0000 xxxx@xxxxxxx.xxx 00000000000", ID) == []


# ID's phone is +1 555-010-0199, account 1234-567-890-AB
import pytest  # noqa: E402


@pytest.mark.parametrize("text", [
    "Tel 555–010–0199",       # en dash
    "Tel 555—010—0199",       # em dash
    "Tel 555/010/0199",
    "Tel 555 . 010 . 0199",
    "Tel 555-010-0199x12",              # extension glued on
    "Phone555-010-0199",                # label glued on
    "Acct 1234–567–890–AB",
])
def test_redactor_matches_other_separators(text):
    masked, counts = mask_text(text, ID)
    assert counts and masked != text, text
    assert verify_text(masked, ID) == [], masked


@pytest.mark.parametrize("text", ["MRN 20100199 seen", "Ref 2010-0199-77",
                                  "code 155501001990"])
def test_phone_digits_inside_longer_numbers_are_not_identifiers(text):
    from scrub.redact import verify_ocr_text
    assert mask_text(text, ID) == (text, {})
    assert verify_text(text, ID) == []
    assert verify_ocr_text(text, ID) == []


def test_verifier_still_catches_any_separator():
    # the verifier strips all punctuation, so even odd spellings are flagged
    for text in ["Tel 555_010_0199", "Tel 555--010--0199", "Tel (555)010 0199"]:
        assert verify_text(text, ID) == ["phone"], text


def test_only_identity_values_are_redacted():
    # no built-in detectors: numbers, emails etc. not in the identity file are left alone
    text = "a@b.org 416-555-0123 K1A 0B1 12345-6789 123456789 date 2026-01-15"
    assert mask_text(text, ID) == (text, {})
    assert verify_text(text, ID) == []


def test_normalize():
    assert normalize("A1B-2c3 !") == "a1b2c3"


def test_load_identity(tmp_path):
    p = tmp_path / "id.yaml"
    p.write_text("names: ['A B']\ndob: '2000-01-02'\nids:\n  - {label: card no, value: X1}\n")
    i = load_identity(p)
    assert i.names == ["A B"] and i.ids == [("card_no", "X1")] and i.phones == []


def test_numeric_variants_match_digit_by_digit():
    import re
    from scrub.identity import variant_regex
    rx = re.compile(variant_regex("20000101"))
    assert rx.search("DOB 2 0 0 0 0 1 0 1 X")
    assert rx.search("2000-01-01") and rx.search("20000101")
    assert not re.search(variant_regex("2000"), "2 0 0 0")  # short numbers stay chunk-level


def test_people_and_merged_files(tmp_path):
    a = tmp_path / "a.yaml"
    b = tmp_path / "b.yaml"
    a.write_text('names: ["Jonathan Testperson"]\ndob: "1984-07-09"\n')
    b.write_text('people: ["Pat Landlord"]\nids:\n  - {label: parking_spot, value: "P2-114"}\n')
    idt = load_identity([a, b])
    assert idt.names == ["Jonathan Testperson"] and idt.people == ["Pat Landlord"]
    assert idt.dob == "1984-07-09"
    keys = {v.count_key for v in idt.variants()}
    assert {"name", "person", "parking_spot"} <= keys
    assert {"landlord, pat", "pat landlord", "landlord"} <= {
        v.text.lower() for v in idt.variants() if v.count_key == "person"}
    assert verify_text("Pat Landlord parks at P2-114", idt) == ["parking_spot", "person"]
