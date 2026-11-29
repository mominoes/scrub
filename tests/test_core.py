import dataclasses
import json

import pymupdf

from scrub import core
from scrub.core import FileResult, Progress, scrub_paths
from scrub.messages import exit_code, result_lines, summary_line

from conftest import make_pdf, rasterize


def run(tmp_path, persona, paths, **kw):
    return scrub_paths(paths, persona, tmp_path / "inbox", tmp_path / "out", **kw)


def assert_no_values(results):
    blob = json.dumps([r.to_dict() for r in results]) + "\n".join(
        line for r in results for line in result_lines(r))
    for secret in ("Testperson", "1984", "jon@example.com", "1234-567", "REF0042", "Acme"):
        assert secret not in blob


def test_ok(tmp_path, persona):
    src = make_pdf(tmp_path / "statement.pdf")
    (r,) = run(tmp_path, persona, [src])
    assert (r.status, r.output, r.source_label) == ("ok", "statement.pdf", "statement.pdf")
    assert {"name", "dob", "email"} <= set(r.counts)
    assert (tmp_path / "out" / "statement.pdf").is_file()
    assert result_lines(r)[0].startswith("OK statement.pdf (")
    assert_no_values([r])
    assert r.to_dict()["status"] == "ok"


def test_encrypted(tmp_path, persona):
    enc = tmp_path / "enc.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "hello")
    doc.save(str(enc), encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o")
    (r,) = run(tmp_path, persona, [enc])
    assert r.status == "encrypted" and r.hint and r.output is None
    assert not (tmp_path / "out" / "enc.pdf").exists()
    lines = result_lines(r)
    assert lines[0] == "FAILED enc.pdf (encrypted); nothing written"
    assert lines[1].startswith("  HINT: ")


def test_needs_ocr(tmp_path, persona):
    scan = rasterize(make_pdf(tmp_path / "s.pdf"), tmp_path / "scan.pdf")
    (r,) = run(tmp_path, persona, [scan], ocr="off")
    assert r.status == "needs_ocr" and r.hint
    assert not (tmp_path / "out" / "scan.pdf").exists()
    assert result_lines(r)[0] == "FAILED scan.pdf (needs_ocr); nothing written"


def test_leak(tmp_path, persona, monkeypatch):
    from scrub import redact
    # the verifier knows an identifier the redactor does not
    real = redact.verify_hits
    monkeypatch.setattr(redact, "verify_hits",
                        lambda t, i: real(t, i) + ([("phone", 0, 1)] if "INV-77" in t else []))
    (r,) = run(tmp_path, persona, [make_pdf(tmp_path / "a.pdf")])
    assert r.status == "leak" and r.findings == ["phone"] and r.hint
    assert not (tmp_path / "out" / "a.pdf").exists()
    assert result_lines(r)[0] == "FAILED a.pdf (leak: phone); nothing written"
    assert_no_values([r])


def test_error_unreadable_file(tmp_path, persona):
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"not a pdf")
    (r,) = run(tmp_path, persona, [bad])
    assert r.status == "error" and not (tmp_path / "out" / "bad.pdf").exists()
    assert result_lines(r)[0].startswith("FAILED bad.pdf (error")


def test_names_with_identifiers_are_masked(tmp_path, persona):
    d = tmp_path / "docs"
    d.mkdir()
    make_pdf(d / "Jonathan Testperson.pdf")
    rs = run(tmp_path, persona, [d])
    assert_no_values(rs)
    assert all("Testperson" not in (r.output or "") for r in rs)


def test_path_error_and_non_pdf(tmp_path, persona):
    d = tmp_path / "docs"
    d.mkdir()
    (d / "notes.txt").write_text("x")
    rs = run(tmp_path, persona, [tmp_path / "missing.pdf", d])
    by = {r.status: r for r in rs}
    assert by["path_error"].arg == 1
    assert result_lines(by["path_error"]) == ["ERROR: argument #1: path not found"]
    assert result_lines(by["non_pdf"]) == []
    assert exit_code(rs) == 1


def test_summary_and_exit_code(tmp_path, persona):
    good = make_pdf(tmp_path / "a.pdf")
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"x")
    rs = run(tmp_path, persona, [good, bad])
    assert summary_line(rs, "OUT") == "Summary: 1 scrubbed into OUT, 1 failed"
    assert exit_code(rs) == 1
    assert exit_code([r for r in rs if r.status == "ok"]) == 0


def test_every_status_serializes():
    names = {f.name for f in dataclasses.fields(FileResult)}
    assert {"status", "output", "counts", "ocr_pages", "hint"} <= names
    for s in (core.OK, core.NEEDS_OCR, core.ENCRYPTED, core.LEAK, core.ERROR,
              core.PATH_ERROR, core.NON_PDF):
        json.dumps(FileResult(s).to_dict())


def test_progress_events(tmp_path, persona):
    a = make_pdf(tmp_path / "a.pdf", pages=3)
    b = tmp_path / "b.pdf"
    b.write_bytes(b"x")
    events = []
    run(tmp_path, persona, [a, b], on_progress=events.append)
    assert all(isinstance(e, Progress) and e.total == 2 for e in events)
    kinds = [(e.kind, e.index) for e in events]
    assert kinds == [("file_start", 1), ("page", 1), ("page", 1), ("page", 1),
                     ("file_done", 1), ("file_start", 2), ("file_done", 2)]
    assert [(e.page, e.pages) for e in events if e.kind == "page"] == [(1, 3), (2, 3), (3, 3)]
    assert [e.result.status for e in events if e.kind == "file_done"] == ["ok", "error"]


def test_progress_label_is_masked(tmp_path, persona):
    src = make_pdf(tmp_path / "Jonathan Testperson.pdf")
    events = []
    run(tmp_path, persona, [src], on_progress=events.append)
    assert events and all("Testperson" not in e.label for e in events)


def test_no_progress_callback_is_fine(tmp_path, persona):
    assert run(tmp_path, persona, [make_pdf(tmp_path / "a.pdf")])[0].status == "ok"
