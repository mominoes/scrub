import json
import logging
import os
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

from scrub import cli, web  # noqa: E402

from conftest import make_pdf  # noqa: E402

PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"
ORIGIN = {"Origin": BASE}
CANARIES = ("Testperson", "Jonathan", "1984", "jon@example.com", "1234-567", "REF0042",
            "Acme", "Fake Street", "010-0199")
PERSONA_YAML = """names: ["Jonathan Q. Testperson"]
aliases: ["Jon Testperson"]
dob: "1984-07-09"
addresses: ["123 Fake Street, Springfield, ON A1B 2C3"]
phones: ["+1 555-010-0199"]
emails: ["jon@example.com"]
ids:
  - {label: account, value: "1234-567-890-AB"}
  - {label: ref, value: "REF0042"}
extra_terms: ["Acme Corp"]
"""


class FakeRunner:
    """Stands in for subprocess.run; records argv and answers like osascript."""

    def __init__(self, stdout="", returncode=0):
        self.calls, self.stdout, self.returncode = [], stdout, returncode

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        return SimpleNamespace(returncode=self.returncode, stdout=self.stdout, stderr="")


@pytest.fixture
def env(tmp_path):
    ident = tmp_path / "persona.yaml"
    ident.write_text(PERSONA_YAML)
    return SimpleNamespace(tmp=tmp_path, identity=ident, data=tmp_path / "data",
                           uploads=tmp_path / "uploads", out=tmp_path / "data" / "scrubbed")


def make_app(env, runner=None, **kw):
    kw.setdefault("identity_path", env.identity)
    return web.create_app(port=PORT, data_dir=env.data, upload_root=env.uploads,
                          runner=runner or FakeRunner(), token="launch-token", **kw)


def client(app, login=True):
    c = TestClient(app, base_url=BASE)
    if login:
        r = c.get("/?token=launch-token", follow_redirects=False)
        assert r.status_code == 303, r.text
    return c


def wait(c, job_id, timeout=60):
    events, after, end = [], 0, time.time() + timeout
    while time.time() < end:
        d = c.get(f"/api/jobs/{job_id}?after={after}").json()
        events += d["events"]
        after = d["next"]
        if d["done"]:
            return d, events
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def cli_lines(capsys, env, *paths):
    try:
        cli.main([*map(str, paths), "--identity", str(env.identity),
                  "--data-dir", str(env.tmp / "cli_data")])
    except SystemExit:
        pass
    out = capsys.readouterr().out.splitlines()
    return out[:-1], out[-1]


def upload(c, name, data, **headers):
    return c.post("/api/upload", content=data,
                  headers={**ORIGIN, "X-Scrub-Filename": name, **headers})


def assert_clean(*blobs):
    for i, text in enumerate(blobs):
        for s in CANARIES:
            k = text.find(s)
            assert k < 0, (s, i, text[max(0, k - 80):k + 40])


# --- access control ------------------------------------------------------------------

def test_missing_token_rejected(env):
    with client(make_app(env), login=False) as c:
        assert c.get("/").status_code == 403
        assert c.get("/static/app.js").status_code == 403
        assert c.get("/api/jobs/x").status_code == 403
        assert c.post("/api/pick", json={"kind": "files"}, headers=ORIGIN).status_code == 403
        assert c.get("/?token=wrong").status_code == 403
        assert c.get("/", cookies={web.COOKIE: "forged"}).status_code == 403


def test_valid_token_sets_cookie_once(env):
    with client(make_app(env), login=False) as c:
        r = c.get("/?token=launch-token", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/"
        sc = r.headers["set-cookie"].lower()
        assert "httponly" in sc and "samesite=strict" in sc and "launch-token" not in sc
        page = c.get("/")
        assert page.status_code == 200 and "scrub" in page.text
        assert page.headers["cache-control"] == "no-store"
        assert page.headers["x-content-type-options"] == "nosniff"
        assert "default-src 'none'" in page.headers["content-security-policy"]
        assert "access-control-allow-origin" not in page.headers
        assert c.get("/static/app.js").status_code == 200
    # the launch token is single use
    with TestClient(c.app, base_url=BASE) as c2:
        assert c2.get("/?token=launch-token", follow_redirects=False).status_code == 403


def test_bad_host_rejected(env):
    app = make_app(env)
    with client(app) as c:
        assert c.get("/", headers={"Host": "evil.example:8765"}).status_code == 400
        assert c.get("/", headers={"Host": "127.0.0.1:9999"}).status_code == 400
        assert c.get("/", headers={"Host": "localhost:8765"}).status_code == 200
    with TestClient(app, base_url="http://testserver") as c:
        assert c.get("/?token=launch-token").status_code == 400


def test_foreign_origin_rejected(env):
    with client(make_app(env)) as c:
        bad = {"Origin": "http://evil.example"}
        assert c.get("/", headers=bad).status_code == 403
        assert c.post("/api/pick", json={"kind": "files"}, headers=bad).status_code == 403
        # POST without any Origin is rejected too
        assert c.post("/api/pick", json={"kind": "files"}).status_code == 403
        assert c.post("/api/pick", json={"kind": "files"},
                      headers={**ORIGIN, "Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert c.post("/api/open-folder", headers=bad).status_code == 403


# --- picker flow --------------------------------------------------------------------

def test_picker_uses_argument_list(env):
    runner = FakeRunner(stdout="")
    with client(make_app(env, runner)) as c:
        assert c.post("/api/pick", json={"kind": "files"}, headers=ORIGIN).json() == \
            {"cancelled": True}
        assert c.post("/api/pick", json={"kind": "folder"}, headers=ORIGIN).json() == \
            {"cancelled": True}
        assert c.post("/api/pick", json={"kind": "bogus"}, headers=ORIGIN).status_code == 400
    assert len(runner.calls) == 2
    for argv, kw in runner.calls:
        assert isinstance(argv, list) and argv[0] == "osascript"
        assert all(isinstance(a, str) for a in argv)
        assert argv[1::2] == ["-e"] * (len(argv) // 2)
        assert not kw.get("shell")
    assert "choose file" in runner.calls[0][0][2]
    assert "choose folder" in runner.calls[1][0][2]


def test_picked_folder_same_results_as_cli(env, capsys):
    fx = env.tmp / "fixtures"
    (fx / "sub").mkdir(parents=True)
    make_pdf(fx / "statement.pdf")
    make_pdf(fx / "sub" / "Jonathan Testperson.pdf")
    (fx / "bad.pdf").write_bytes(b"not a pdf")
    (fx / "notes.txt").write_text("Jonathan Testperson")
    runner = FakeRunner(stdout=f"{fx}/\n")
    with client(make_app(env, runner)) as c:
        sel = c.post("/api/pick", json={"kind": "folder"}, headers=ORIGIN)
        assert sel.status_code == 200
        body = sel.json()
        assert body["items"] == ["fixtures"] and "selection" in body
        r = c.post("/api/scrub", json={"selection": body["selection"]}, headers=ORIGIN)
        done, events = wait(c, r.json()["job"])
        want_lines, want_summary = cli_lines(capsys, env, fx)
        assert done["lines"] == want_lines
        assert done["summary"] == want_summary.replace(str(env.tmp / "cli_data"),
                                                       str(env.data))
        assert {e["kind"] for e in events} == {"file_start", "page", "file_done"}
        oks = [e for e in events if e["kind"] == "file_done" and e["status"] == "ok"]
        assert len(oks) == 2
        for e in oks:
            pdf = c.get(e["preview"])
            assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
            assert pdf.headers["content-type"] == "application/pdf"
        assert (env.out / "statement.pdf").is_file()
        assert_clean(sel.text, r.text, json.dumps(done), json.dumps(events))
        assert c.post("/api/scrub", json={"selection": "nope"}, headers=ORIGIN) \
            .status_code == 400
        assert c.post("/api/scrub", json={"selection": body["selection"], "ocr": "x"},
                      headers=ORIGIN).status_code == 400


# --- drag-and-drop upload -------------------------------------------------------------

def test_upload_same_result_as_cli_and_no_temp_left(env, capsys):
    (env.tmp / "src").mkdir()
    src = make_pdf(env.tmp / "src" / "statement.pdf")
    with client(make_app(env)) as c:
        r = upload(c, "statement.pdf", src.read_bytes())
        assert r.status_code == 200, r.text
        done, events = wait(c, r.json()["job"])
        want_lines, _ = cli_lines(capsys, env, src)
        assert done["lines"] == want_lines and want_lines[0].startswith("OK statement.pdf")
        assert (env.out / "statement.pdf").is_file()
        assert list(env.uploads.iterdir()) == []
        assert_clean(r.text, json.dumps(done), json.dumps(events))


def test_upload_name_with_identifiers_is_masked(env):
    data = make_pdf(env.tmp / "x.pdf").read_bytes()
    with client(make_app(env)) as c:
        r = upload(c, "Jonathan%20Testperson.pdf", data)
        done, events = wait(c, r.json()["job"])
        assert done["lines"][0].startswith("OK Xxxxxxxx Xxxxxxxxxx.pdf")
        assert_clean(r.text, json.dumps(done), json.dumps(events))
    assert list(env.uploads.iterdir()) == []


def test_upload_failure_leaves_no_temp(env):
    with client(make_app(env)) as c:
        r = upload(c, "bad.pdf", b"not a pdf at all")
        done, _ = wait(c, r.json()["job"])
        assert done["lines"][0].startswith("FAILED bad.pdf (error")
    assert list(env.uploads.iterdir()) == []
    assert not env.out.joinpath("bad.pdf").exists()


def test_upload_leak_leaves_no_temp(env, monkeypatch):
    from scrub import redact
    real = redact.verify_hits
    monkeypatch.setattr(redact, "verify_hits",
                        lambda t, i: real(t, i) + ([("phone", 0, 1)] if "INV-77" in t else []))
    data = make_pdf(env.tmp / "a.pdf").read_bytes()
    with client(make_app(env)) as c:
        r = upload(c, "a.pdf", data)
        done, _ = wait(c, r.json()["job"])
        assert done["lines"][0] == "FAILED a.pdf (leak: phone); nothing written"
        assert any(ln.startswith("  HINT: ") for ln in done["lines"])
    assert list(env.uploads.iterdir()) == []
    assert not env.out.joinpath("a.pdf").exists()


def test_upload_exception_leaves_no_temp(env, monkeypatch):
    seen = []

    def boom(paths, *a, **kw):
        seen.append(os.path.exists(paths[0]))
        raise RuntimeError("Jonathan Testperson")  # must not reach the response or logs
    monkeypatch.setattr(web.core, "scrub_paths", boom)
    data = make_pdf(env.tmp / "a.pdf").read_bytes()
    with client(make_app(env)) as c:
        r = upload(c, "a.pdf", data)
        done, _ = wait(c, r.json()["job"])
        assert done["lines"] == ["ERROR: could not process; nothing written"]
        assert_clean(json.dumps(done))
    assert seen == [True]
    assert list(env.uploads.iterdir()) == []


def test_stale_uploads_removed_on_startup(env):
    stale = env.uploads / "tmpabc123"
    stale.mkdir(parents=True)
    (stale / "left.pdf").write_bytes(b"%PDF-old")
    (env.uploads / "loose.pdf").write_bytes(b"x")
    app = make_app(env)
    assert list(env.uploads.iterdir()) == []
    assert (os.stat(env.uploads).st_mode & 0o777) == 0o700
    assert app.state.upload_root == env.uploads


def test_upload_root_symlink_refused(env):
    real = env.tmp / "elsewhere"
    real.mkdir()
    env.uploads.symlink_to(real)
    with pytest.raises(RuntimeError):
        make_app(env)


def test_default_upload_root_outside_repo():
    from pathlib import Path
    root = web.default_upload_root().resolve()
    repo = Path(cli.__file__).resolve().parents[2]
    assert not root.is_relative_to(repo)
    assert root.name.startswith("scrub-uploads-")


@pytest.mark.parametrize("name", [
    "../x.pdf", "..%2Fx.pdf", "a/b.pdf", "a%2Fb.pdf", "/etc/x.pdf", "%2Fetc%2Fx.pdf",
    "..\\x.pdf", "x.txt", "x.pdf.exe", "x", ".pdf", ".hidden.pdf", "x%00.pdf", "",
    "a" * 300 + ".pdf",
])
def test_upload_bad_names_rejected(env, name):
    with client(make_app(env)) as c:
        r = upload(c, name, b"%PDF-1.4")
        assert r.status_code == 400
    assert list(env.uploads.iterdir()) == []
    assert not env.out.exists() or list(env.out.iterdir()) == []


def test_upload_without_name_rejected(env):
    with client(make_app(env)) as c:
        r = c.post("/api/upload", content=b"%PDF", headers=ORIGIN)
        assert r.status_code == 400


def test_upload_oversize_rejected(env):
    with client(make_app(env, max_upload=1000)) as c:
        r = upload(c, "big.pdf", b"x" * 1001)
        assert r.status_code == 413

        def chunks():  # no Content-Length: the limit is enforced while streaming
            for _ in range(5):
                yield b"x" * 400
        r = c.post("/api/upload", content=chunks(),
                   headers={**ORIGIN, "X-Scrub-Filename": "big.pdf"})
        assert r.status_code == 413
    assert list(env.uploads.iterdir()) == []


def test_upload_requires_origin_and_cookie(env):
    with client(make_app(env), login=False) as c:
        assert upload(c, "a.pdf", b"%PDF").status_code == 403
    with client(make_app(env)) as c:
        r = c.post("/api/upload", content=b"%PDF", headers={"X-Scrub-Filename": "a.pdf"})
        assert r.status_code == 403
    assert list(env.uploads.iterdir()) == []


# --- serving redacted copies --------------------------------------------------------

def test_serving_only_inside_scrubbed(env):
    app = make_app(env)
    (env.out / "sub").mkdir(parents=True)
    make_pdf(env.out / "ok.pdf")
    make_pdf(env.out / "sub" / "nested.pdf")
    outside = make_pdf(env.tmp / "original.pdf")
    (env.data / "incoming").mkdir(parents=True)
    make_pdf(env.data / "incoming" / "raw.pdf")
    (env.out / "escape.pdf").symlink_to(outside)
    (env.out / "dirlink").symlink_to(env.data / "incoming", target_is_directory=True)
    (env.out / "notes.txt").write_text("x")
    with client(app) as c:
        assert c.get("/files/ok.pdf").status_code == 200
        assert c.get("/files/sub/nested.pdf").status_code == 200
        for bad in ("../incoming/raw.pdf", "..%2Fincoming%2Fraw.pdf", "%2e%2e/original.pdf",
                    "sub/../../incoming/raw.pdf", "escape.pdf", "dirlink/raw.pdf",
                    "notes.txt", "missing.pdf", "", "sub", f"{outside}",
                    "%2F" + str(outside).lstrip("/")):
            r = c.get(f"/files/{bad}")
            assert r.status_code == 404, bad
            assert not r.content.startswith(b"%PDF"), bad


def test_scrubbed_file_helper(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    make_pdf(out / "a.pdf")
    assert web._scrubbed_file(out, "a.pdf") == (out / "a.pdf").resolve()
    assert web._scrubbed_file(out, "../out/a.pdf") == (out / "a.pdf").resolve()
    assert web._scrubbed_file(out, "/abs/a.pdf") is None
    assert web._scrubbed_file(out, "../x.pdf") is None


def test_open_folder_uses_argument_list(env, monkeypatch):
    runner = FakeRunner()
    monkeypatch.setattr(web.sys, "platform", "darwin")
    with client(make_app(env, runner)) as c:
        assert c.post("/api/open-folder", headers=ORIGIN).json() == {"ok": True}
    assert runner.calls[0][0] == ["open", str(env.out)]


def test_open_file_only_opens_scrubbed_pdfs(env, monkeypatch):
    runner = FakeRunner()
    monkeypatch.setattr(web.sys, "platform", "darwin")
    env.out.mkdir(parents=True, exist_ok=True)
    (env.out / "a.pdf").write_bytes(b"%PDF-1.4")
    with client(make_app(env, runner)) as c:
        assert c.post("/api/open-file", json={"file": "a.pdf"},
                      headers=ORIGIN).json() == {"ok": True}
        assert runner.calls[0][0][:3] == ["open", "-a", "Preview"]
        assert runner.calls[0][0][3].endswith("a.pdf")
        n = len(runner.calls)
        for bad in ("../a.pdf", "/etc/passwd", "missing.pdf", 5, None):
            assert c.post("/api/open-file", json={"file": bad},
                          headers=ORIGIN).status_code == 404
        assert c.post("/api/open-file", json={"file": "a.pdf"}).status_code == 403
        assert len(runner.calls) == n


# --- identity file and privacy of responses/logs -------------------------------------

def test_missing_identity_file_plain_error(env):
    data = make_pdf(env.tmp / "a.pdf").read_bytes()
    runner = FakeRunner(stdout=f"{env.tmp / 'a.pdf'}\n")
    with client(make_app(env, runner, identity_path=env.tmp / "nope.yaml")) as c:
        r = upload(c, "a.pdf", data)
        assert r.status_code == 409
        assert "identity file missing" in r.json()["error"]
        assert "setup-scrub" in r.json()["error"]
        r = c.post("/api/pick", json={"kind": "files"}, headers=ORIGIN)
        assert r.status_code == 409 and "identity file missing" in r.json()["error"]
    assert runner.calls == []  # no picker shown without an identity file
    assert list(env.uploads.iterdir()) == []


def test_bad_identity_file_does_not_echo_contents(env):
    env.identity.write_text("names: [Jonathan Testperson\n  : : bad")
    with client(make_app(env)) as c:
        r = upload(c, "a.pdf", b"%PDF")
        assert r.status_code == 409 and "could not be loaded" in r.json()["error"]
        assert_clean(r.text)


def test_logs_and_responses_carry_no_values(env, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    data = make_pdf(env.tmp / "x.pdf").read_bytes()
    fx = env.tmp / "fx"
    fx.mkdir()
    make_pdf(fx / "Jonathan Testperson.pdf")
    runner = FakeRunner(stdout=f"{fx / 'Jonathan Testperson.pdf'}\n")
    blobs = []
    with client(make_app(env, runner)) as c:
        for name in ("Jonathan%20Testperson%20REF0042.pdf", "statement.pdf"):
            r = upload(c, name, data, **{"X-Scrub-Explain": "1"})
            done, events = wait(c, r.json()["job"])
            blobs += [r.text, json.dumps(done), json.dumps(events)]
        r = c.post("/api/pick", json={"kind": "files"}, headers=ORIGIN)
        blobs.append(r.text)
        r2 = c.post("/api/scrub", json={"selection": r.json()["selection"], "explain": True},
                    headers=ORIGIN)
        done, events = wait(c, r2.json()["job"])
        blobs += [r2.text, json.dumps(done), json.dumps(events)]
        for e in events:
            if e.get("preview"):
                blobs.append(c.get(e["preview"]).headers.get("content-disposition", ""))
    cap = capsys.readouterr()
    logs = "\n".join(r.getMessage() for r in caplog.records)
    assert "ok" in logs  # statuses are logged
    assert "×" not in logs  # no per-category counts in logs
    assert_clean(*blobs, logs, cap.out, cap.err)


# --- CLI wiring --------------------------------------------------------------------

def test_serve_without_web_extra(monkeypatch, capsys):
    import builtins
    real_import = builtins.__import__

    def fake_import(name, *a, **kw):
        if name in ("fastapi", "uvicorn"):
            raise ImportError(name)
        return real_import(name, *a, **kw)
    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(SystemExit) as e:
        cli.main(["serve", "--no-open"])
    assert e.value.code == 2
    assert "[web]" in capsys.readouterr().err


def test_serve_args(monkeypatch):
    got = {}
    monkeypatch.setattr(web, "serve", lambda **kw: got.update(kw) or 0)
    with pytest.raises(SystemExit) as e:
        cli.main(["serve", "--port", "9001", "--no-open"])
    assert e.value.code == 0
    assert got["port"] == 9001 and got["open_browser"] is False


# --- paste a public Drive folder link -------------------------------------------------

DRIVE = "https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOp?usp=sharing"


def fake_fetch(files):
    """Stands in for drive_fetch.fetch_public_folder: writes `files` {relpath: bytes}."""
    from scrub import drive_fetch

    def fetch(url, out_dir, max_files=50, quiet=False, strict=False):
        assert quiet and strict
        out = []
        for rel, data in files.items():
            p = out_dir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
            out.append(drive_fetch._classify(p))
        return out
    return fetch


def test_drive_link_scrubs_and_leaves_no_temp(env, monkeypatch):
    src = make_pdf(env.tmp / "labs.pdf")
    monkeypatch.setattr("scrub.drive_fetch.fetch_public_folder", fake_fetch(
        {"sub/labs.pdf": src.read_bytes(), "photo.jpg": b"\xff\xd8\xffjpeg",
         "Jonathan Testperson.pdf": b"<!doctype html><html>quota</html>"}))
    with client(make_app(env)) as c:
        r = c.post("/api/fetch-drive", json={"url": DRIVE}, headers=ORIGIN)
        assert r.status_code == 200, r.text
        done, events = wait(c, r.json()["job"])
        assert events[0]["kind"] == "fetch"
        assert any(ln.startswith("OK sub/labs.pdf") for ln in done["lines"]), done["lines"]
        assert "Skipped photo.jpg: not a PDF" in done["lines"]
        assert any(ln.startswith("Skipped ") and "Google blocked" in ln
                   for ln in done["lines"])
        assert (env.out / "sub" / "labs.pdf").is_file()
        assert list(env.uploads.iterdir()) == []
        assert_clean(json.dumps(done), json.dumps(events))


def test_drive_link_rejects_non_drive_urls(env):
    with client(make_app(env)) as c:
        for bad in ("https://evil.example/drive/folders/1AbCdEfGhIjKlMnOp",
                    "http://localhost:1/x", "not a link", "", 5):
            r = c.post("/api/fetch-drive", json={"url": bad}, headers=ORIGIN)
            assert r.status_code == 400, bad


def test_drive_fetch_failure_is_generic_and_cleans_up(env, monkeypatch):
    from scrub.drive_fetch import FetchError

    def boom(*a, **k):
        raise FetchError("could not download folder: secret-details 1AbCdEfGhIjKlMnOp")
    monkeypatch.setattr("scrub.drive_fetch.fetch_public_folder", boom)
    with client(make_app(env)) as c:
        r = c.post("/api/fetch-drive", json={"url": DRIVE}, headers=ORIGIN)
        done, _ = wait(c, r.json()["job"])
        assert done["lines"][0].startswith("ERROR: could not download that Drive folder")
        assert "secret-details" not in json.dumps(done)
        assert list(env.uploads.iterdir()) == []


def test_drive_link_requires_origin_and_login(env):
    with client(make_app(env), login=False) as c:
        assert c.post("/api/fetch-drive", json={"url": DRIVE}, headers=ORIGIN).status_code == 403


def test_several_identity_files_are_merged(env):
    pack = env.tmp / "pack.yaml"
    pack.write_text('people: ["Pat Landlord"]\n')
    pdf = make_pdf(env.tmp / "lease.pdf", ["Landlord Pat Landlord signs for Jonathan Testperson."])
    with client(make_app(env, identity_path=[env.identity, pack])) as c:
        r = upload(c, "lease.pdf", pdf.read_bytes())
        done, _ = wait(c, r.json()["job"])
    assert any("person×" in line and "name×" in line for line in done["lines"]), done["lines"]
    # one missing file of several is still the plain "missing" error
    with client(make_app(env, identity_path=[env.identity, env.tmp / "nope.yaml"])) as c:
        r = upload(c, "lease.pdf", pdf.read_bytes())
        assert r.status_code == 409 and "identity file missing" in r.json()["error"]
