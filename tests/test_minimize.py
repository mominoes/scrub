import pymupdf

from scrub import cli
from scrub.minimize import OK, list_lines, minimize_pdf

from conftest import make_pdf, page_text

STATEMENT = [
    "Payroll ACME Corp .. +$3,150.00",
    "LCBO ............. -$62.40",
    "Payroll ACME Corp .. +$3,150.00",
    "Online casino .... -$200.00",
    "Pharmacy ......... -$38.10",
]


def test_list_numbers_lines(tmp_path):
    src = make_pdf(tmp_path / "s.pdf", STATEMENT)
    lines = list_lines(src)
    assert lines[0] == "1.1\tPayroll ACME Corp .. +$3,150.00"
    assert len(lines) == 5


def test_keep_payroll_masks_rest(tmp_path):
    src = make_pdf(tmp_path / "s.pdf", STATEMENT)
    r = minimize_pdf(src, ["1.1,1.3"])
    assert r.status == OK and (r.kept, r.masked) == (2, 3)
    text = page_text(r.data)
    assert text.count("Payroll ACME Corp") == 2
    for gone in ("LCBO", "casino", "Pharmacy", "62.40", "200.00", "38.10"):
        assert gone not in text
    assert "Xxxx" in text and "-$00.00" in text and "Xxxxxx xxxxxx" in text
    meta = pymupdf.open(stream=r.data, filetype="pdf").metadata
    assert not any(v for k, v in meta.items() if k != "format")


def test_range_and_page_wildcard(tmp_path):
    src = make_pdf(tmp_path / "s.pdf", STATEMENT, pages=2)
    r = minimize_pdf(src, ["1.*", "2.2-3"])
    assert r.status == OK and r.kept == 7
    assert "casino" in page_text(r.data) and "Pharmacy" in page_text(r.data)


def test_bad_keep_fails_closed(tmp_path):
    src = make_pdf(tmp_path / "s.pdf", STATEMENT)
    for specs in (["9.1"], ["1.9"], ["nope"], []):
        r = minimize_pdf(src, specs)
        assert r.status == "bad_keep" and r.data == b""


def test_images_refused_unless_dropped(tmp_path):
    src = tmp_path / "img.pdf"
    d = pymupdf.open()
    page = d.new_page()
    page.insert_text((72, 72), "Keep me", fontsize=11)
    page.insert_text((72, 100), "Secret stuff", fontsize=11)
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 10, 10), False)
    page.insert_image(pymupdf.Rect(200, 200, 260, 260), pixmap=pix)
    d.save(str(src))
    assert minimize_pdf(src, ["1.1"]).status == "images"
    r = minimize_pdf(src, ["1.1"], drop_images=True)
    assert r.status == OK and "Secret" not in page_text(r.data)
    assert not any(p.get_images() for p in pymupdf.open(stream=r.data, filetype="pdf"))


def test_cli_only_on_scrubbed_copies(tmp_path, capsys):
    data = tmp_path / "data"
    (data / "scrubbed").mkdir(parents=True)
    raw = make_pdf(tmp_path / "raw.pdf", STATEMENT)
    assert cli_run(["minimize", str(raw), "--list"], data) == 2
    done = make_pdf(data / "scrubbed" / "s.pdf", STATEMENT)
    capsys.readouterr()
    assert cli_run(["minimize", str(done), "--list"], data) == 0
    assert "1.2\tLCBO" in capsys.readouterr().out
    assert cli_run(["minimize", str(done), "--keep", "1.1,1.3"], data) == 0
    out = data / "scrubbed" / "minimized" / "s.pdf"
    assert "LCBO" not in page_text(out) and "Payroll" in page_text(out)
    assert cli_run(["minimize", str(done), "--keep", "7.7"], data) == 1


def cli_run(argv, data):
    try:
        cli.main([*argv, "--data-dir", str(data)])
    except SystemExit as e:
        return e.code
