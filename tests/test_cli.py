from pathlib import Path

from scrub import cli

from conftest import make_pdf, page_text


def run(capsys, *argv, tmp_path, persona_file):
    code = None
    try:
        cli.main([*argv, "--identity", str(persona_file), "--data-dir", str(tmp_path / "data")])
    except SystemExit as e:
        code = e.code
    cap = capsys.readouterr()
    return code, cap.out, cap.err


def persona_file(tmp_path):
    p = tmp_path / "persona.yaml"
    p.write_text('names: ["Jonathan Q. Testperson"]\ndob: "1984-07-09"\n'
                 'emails: ["jon@example.com"]\n')
    return p


def test_scrub_file_same_name_into_data_scrubbed(tmp_path, capsys):
    (tmp_path / "in").mkdir()
    src = make_pdf(tmp_path / "in" / "statement.pdf")
    code, out, _ = run(capsys, str(src), tmp_path=tmp_path, persona_file=persona_file(tmp_path))
    dest = tmp_path / "data" / "scrubbed" / "statement.pdf"
    assert code == 0 and dest.is_file()
    assert "OK statement.pdf" in out
    assert "testperson" not in page_text(dest).lower()
    assert src.is_file()  # original untouched


def test_directory_layout_mirrored_and_default_incoming(tmp_path, capsys):
    inc = tmp_path / "data" / "incoming"
    (inc / "sub").mkdir(parents=True)
    make_pdf(inc / "a.pdf")
    make_pdf(inc / "sub" / "b.pdf")
    (inc / "notes.txt").write_text("x")
    code, out, _ = run(capsys, tmp_path=tmp_path, persona_file=persona_file(tmp_path))
    assert code == 0
    assert (tmp_path / "data" / "scrubbed" / "a.pdf").is_file()
    assert (tmp_path / "data" / "scrubbed" / "sub" / "b.pdf").is_file()
    assert "1 non-PDF skipped" in out
    assert (inc / "a.pdf").is_file()  # originals stay put


def test_outputs_are_not_rescrubbed(tmp_path, capsys):
    (tmp_path / "data" / "scrubbed").mkdir(parents=True)
    make_pdf(tmp_path / "data" / "scrubbed" / "old.pdf")
    code, out, _ = run(capsys, str(tmp_path / "data"), tmp_path=tmp_path,
                       persona_file=persona_file(tmp_path))
    assert "0 scrubbed" in out


def test_identifier_in_filename_is_masked(tmp_path, capsys):
    src = make_pdf(tmp_path / "Jonathan Testperson statement.pdf")
    code, out, _ = run(capsys, str(src), tmp_path=tmp_path, persona_file=persona_file(tmp_path))
    names = [p.name for p in (tmp_path / "data" / "scrubbed").iterdir()]
    assert names == ["Xxxxxxxx Xxxxxxxxxx statement.pdf"]
    assert "testperson" not in out.lower() and "jonathan" not in out.lower()


def test_failure_writes_nothing_and_exits_nonzero(tmp_path, capsys):
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"nope")
    code, out, _ = run(capsys, str(bad), str(tmp_path / "missing.pdf"), tmp_path=tmp_path,
                       persona_file=persona_file(tmp_path))
    assert code == 1
    assert "FAILED bad.pdf (error)" in out and "argument #2" in out
    assert not list((tmp_path / "data").rglob("*.pdf"))


def test_name_collision_in_one_run(tmp_path, capsys):
    (tmp_path / "x").mkdir()
    (tmp_path / "y").mkdir()
    a = make_pdf(tmp_path / "x" / "same.pdf")
    b = make_pdf(tmp_path / "y" / "same.pdf")
    code, out, _ = run(capsys, str(a), str(b), tmp_path=tmp_path,
                       persona_file=persona_file(tmp_path))
    assert code == 1 and "output name collision" in out


def test_missing_identity_file(tmp_path, capsys):
    code, _, err = run(capsys, tmp_path=tmp_path, persona_file=tmp_path / "nope.yaml")
    assert code == 2 and "identity file not found" in err


def test_explain_on_leak(tmp_path, capsys):
    src = make_pdf(tmp_path / "split.pdf",
                   lines=["Seen by Test-person today", "padding text for the page to count"])
    pf = persona_file(tmp_path)
    code, out, _ = run(capsys, str(src), tmp_path=tmp_path, persona_file=pf)
    assert code == 1 and "FAILED split.pdf (leak: name)" in out and "EXPLAIN" not in out
    code, out, _ = run(capsys, str(src), "--explain", tmp_path=tmp_path, persona_file=pf)
    assert '  EXPLAIN: leftover pg. 1 text: name via normalized check: "Xxxx xx [Xxxx-xxxxxx]' in out
    assert "person" not in out.lower()


def test_scanned_file_ocr_line_and_off(tmp_path, capsys):
    import pytest

    from conftest import rasterize
    from scrub import ocr
    (tmp_path / "in").mkdir()
    scan = rasterize(make_pdf(tmp_path / "s_src.pdf"), tmp_path / "in" / "scan.pdf")
    pf = persona_file(tmp_path)
    code, out, _ = run(capsys, str(scan), "--ocr", "off", tmp_path=tmp_path, persona_file=pf)
    assert code == 1 and "FAILED scan.pdf (needs_ocr)" in out and "HINT:" in out
    assert not (tmp_path / "data" / "scrubbed" / "scan.pdf").exists()
    if not ocr.available():
        pytest.skip("OCR (ocrmac) not available")
    code, out, _ = run(capsys, str(scan), tmp_path=tmp_path, persona_file=pf)
    assert code == 0 and "OK scan.pdf (ocr pg. 1; " in out, out
    assert (tmp_path / "data" / "scrubbed" / "scan.pdf").is_file()
