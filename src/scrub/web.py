"""Local web front end for scrub (`scrub serve`). Needs the optional [web] extra.

Thin layer over core.scrub_paths and messages.py: no redaction, verification or result
wording lives here. Local-only by design:

- binds 127.0.0.1; every request must carry the session cookie, obtained once by opening
  the launch URL (single-use random token, swapped for an HttpOnly SameSite=Strict cookie);
- Host must be 127.0.0.1:PORT or localhost:PORT; Origin, when sent (and always on POST),
  must be the same; no CORS;
- only redacted copies inside the scrubbed output dir are ever served;
- a pasted public Drive folder link is downloaded (no login, no Google account) into the
  same private temp dir and handled like uploads;
- dropped files are streamed to a private temp dir (0700, outside the repo) and deleted
  as soon as scrubbing finishes or fails, and on startup/shutdown;
- logs carry file statuses only (masked labels, no counts, no text).
"""
import json
import logging
import os
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import uuid
from contextlib import asynccontextmanager
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote, unquote

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse

from . import core
from .messages import result_lines, summary_line

log = logging.getLogger("scrub.web")

STATIC = Path(__file__).resolve().parent / "web_static"
COOKIE = "scrub_session"
MAX_UPLOAD = 200 * 1024 * 1024
OCR_MODES = ("auto", "force", "off")
IDENTITY_MISSING = ("ERROR: identity file missing. Ask Claude to set up scrub (the "
                    "setup-scrub skill); you fill in the identity file in your own editor.")
IDENTITY_BAD = ("ERROR: identity file could not be loaded. Check it in your own editor "
                "(it must be valid YAML), then try again.")
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
       "img-src 'self'; frame-src 'self'; base-uri 'none'; form-action 'none'; "
       "frame-ancestors 'none'")

_PICK_FILES = [
    'set fs to choose file with prompt "Choose PDFs to scrub" of type {"com.adobe.pdf"} '
    'with multiple selections allowed',
    'set out to ""',
    "repeat with f in fs",
    "set out to out & POSIX path of f & linefeed",
    "end repeat",
    "return out",
]
_PICK_FOLDER = ['return POSIX path of (choose folder with prompt "Choose a folder of PDFs '
                'to scrub")']


def default_upload_root() -> Path:
    return Path(tempfile.gettempdir()) / f"scrub-uploads-{os.getuid()}"


def prepare_upload_root(root: Path) -> Path:
    """Create the private upload dir (0700, ours, not a symlink) and empty it, which
    removes uploads left behind by a crash."""
    root = Path(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = os.lstat(root)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise RuntimeError("upload dir is not a private directory owned by this user")
    os.chmod(root, 0o700)
    clean_upload_root(root)
    return root


def clean_upload_root(root: Path):
    for child in Path(root).iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child, ignore_errors=True)
        else:
            child.unlink(missing_ok=True)


def upload_name(raw: str | None) -> str | None:
    """The dropped file's name if it is a plain PDF basename, else None (rejected)."""
    if not raw:
        return None
    name = unquote(raw)
    if (not name or len(name.encode()) > 255 or "/" in name or "\\" in name
            or "\x00" in name or name.startswith(".") or any(ord(c) < 32 for c in name)
            or name.strip() != name or not name.lower().endswith(".pdf")
            or name.lower() == ".pdf"):
        return None
    return name


def _pick_paths(kind: str, runner=subprocess.run):
    """Native macOS picker. osascript gets an argument list, never a shell string.
    Returns a list of absolute paths, or None if cancelled."""
    lines = _PICK_FOLDER if kind == "folder" else _PICK_FILES
    argv = ["osascript"]
    for line in lines:
        argv += ["-e", line]
    p = runner(argv, capture_output=True, text=True, timeout=600)
    if p.returncode != 0:
        return None
    return [s for s in p.stdout.splitlines() if s.strip()]


class _Job:
    def __init__(self):
        self.id = uuid.uuid4().hex
        self.events = []
        self.lines = []
        self.summary = ""
        self.done = False
        self.lock = threading.Lock()

    def add(self, ev):
        with self.lock:
            self.events.append(ev)

    def view(self, after):
        with self.lock:
            return {"events": self.events[after:], "next": len(self.events),
                    "done": self.done, "lines": self.lines if self.done else [],
                    "summary": self.summary if self.done else ""}


def create_app(port=8765, identity_path=None, data_dir=None, upload_root=None,
               max_upload=MAX_UPLOAD, runner=subprocess.run, token=None):
    """Build the app. Keyword args exist for tests; `scrub serve` uses the defaults."""
    from .cli import _repo_root
    root = _repo_root()
    if not identity_path:
        identity_paths = [root / "identity.yaml"]
    elif isinstance(identity_path, (list, tuple)):
        identity_paths = [Path(p) for p in identity_path]
    else:
        identity_paths = [Path(identity_path)]
    data = Path(data_dir) if data_dir else root / "data"
    incoming, out_dir = data / "incoming", data / "scrubbed"
    out_dir.mkdir(parents=True, exist_ok=True)
    uploads = prepare_upload_root(upload_root or default_upload_root())

    state = {"token": token or secrets.token_urlsafe(32), "session": secrets.token_urlsafe(32)}
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    origins = {f"http://{h}" for h in hosts}
    selections, jobs = {}, {}
    pool = ThreadPoolExecutor(max_workers=1)  # one scrub at a time: no output races

    @asynccontextmanager
    async def lifespan(_app):
        yield
        pool.shutdown(wait=True)
        clean_upload_root(uploads)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.launch_url = f"http://127.0.0.1:{port}/?token={state['token']}"
    app.state.upload_root = uploads
    app.state.pool = pool

    def _headers(resp, pdf=False):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        if pdf:
            resp.headers["Content-Security-Policy"] = "frame-ancestors 'self'"
            resp.headers["X-Frame-Options"] = "SAMEORIGIN"
        else:
            resp.headers["Content-Security-Policy"] = CSP
            resp.headers["X-Frame-Options"] = "DENY"
        return resp

    def _deny(code, msg):
        return _headers(JSONResponse({"error": msg}, status_code=code))

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.headers.get("host") not in hosts:
            return _deny(400, "bad host")
        origin = request.headers.get("origin")
        if origin is not None and origin not in origins:
            return _deny(403, "bad origin")
        if request.method not in ("GET", "HEAD") and origin is None:
            return _deny(403, "missing origin")
        if request.headers.get("sec-fetch-site") == "cross-site":
            return _deny(403, "cross-site request")
        cookie = request.cookies.get(COOKIE, "")
        if cookie and secrets.compare_digest(cookie, state["session"]):
            resp = await call_next(request)
            return _headers(resp, pdf=request.url.path.startswith("/files/"))
        tok = request.query_params.get("token", "")
        if (request.url.path == "/" and request.method == "GET" and tok and state["token"]
                and secrets.compare_digest(tok, state["token"])):
            state["token"] = ""  # single use: the printed URL stops working
            resp = RedirectResponse("/", status_code=303)
            resp.set_cookie(COOKIE, state["session"], httponly=True, samesite="strict",
                            path="/")
            log.info("browser session started")
            return _headers(resp)
        return _headers(PlainTextResponse(
            "Not authorized. Ask Claude to open the scrub web app again.", status_code=403))

    def _identity():
        if not all(p.is_file() for p in identity_paths):
            return None, IDENTITY_MISSING
        from .identity import load_identity
        try:
            return load_identity(identity_paths), None
        except Exception:  # never echo the parser message: it can quote file contents
            return None, IDENTITY_BAD

    def _run(job, paths, identity, ocr, explain, cleanup=None):
        """paths: a list, or a callable returning (list, extra_lines) that runs inside the
        worker (used by the Drive download)."""
        def on_progress(ev):
            d = {"kind": ev.kind, "index": ev.index, "total": ev.total, "label": ev.label}
            if ev.kind == "page":
                d.update(page=ev.page, pages=ev.pages)
            if ev.kind == "file_done":
                r = ev.result
                d.update(status=r.status, lines=result_lines(r),
                         preview=f"/files/{quote(r.output)}" if r.output else None,
                         file=r.output or None)
                log.info("file %d/%d %s: %s", ev.index, ev.total, ev.label, r.status)
            job.add(d)
        extra = []
        try:
            if callable(paths):
                paths, extra = paths(job)
            results = core.scrub_paths(paths, identity, incoming, out_dir, ocr=ocr,
                                       explain=explain, on_progress=on_progress)
            lines = [ln for r in results for ln in result_lines(r)] + extra
            summary = summary_line(results, out_dir)
        except _DriveError as e:
            lines, summary = [f"ERROR: {e}"], ""
        except Exception as e:
            log.warning("scrub run failed (%s)", type(e).__name__)
            lines, summary = ["ERROR: could not process; nothing written"], ""
        finally:
            if cleanup is not None:
                shutil.rmtree(cleanup, ignore_errors=True)
        with job.lock:
            job.lines, job.summary, job.done = lines, summary, True

    def _start(paths, identity, ocr, explain, cleanup=None):
        job = _Job()
        jobs[job.id] = job
        pool.submit(_run, job, paths, identity, ocr, explain, cleanup)
        return {"job": job.id}

    def _drive_task(url, identity, tmpdir):
        """Worker-side step: download the public folder into tmpdir (quietly: gdown would
        print raw file names), drop everything that is not a usable PDF, and return the
        folder to scrub plus masked "Skipped" lines for what was dropped."""
        from .drive_fetch import FetchError, fetch_public_folder

        def task(job):
            job.add({"kind": "fetch"})
            try:
                found = fetch_public_folder(url, tmpdir, quiet=True, strict=True)
            except FetchError as e:
                msg = str(e)
                if msg.startswith("could not download folder"):  # raw gdown/requests text
                    msg = ("could not download that Drive folder. Check it is shared "
                           "\"Anyone with the link\".")
                raise _DriveError(msg + "; nothing written") from None
            extra = []
            for f in found:
                if f["status"] == "ready":
                    continue
                rel = Path(f["path"]).relative_to(tmpdir).as_posix()
                extra.append(f"Skipped {core.safe_name(rel, identity)}: "
                             + _DRIVE_SKIP.get(f["status"], "not usable"))
                Path(f["path"]).unlink(missing_ok=True)
            log.info("drive folder fetched: %d file(s), %d skipped", len(found), len(extra))
            return [str(tmpdir)], extra
        return task

    def _options(body):
        ocr = body.get("ocr", "auto")
        return (ocr if ocr in OCR_MODES else None), bool(body.get("explain", False))

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html", media_type="text/html")

    @app.get("/static/{name}")
    def static(name: str):
        files = {"app.js": "text/javascript", "style.css": "text/css"}
        if name not in files:
            return _deny(404, "not found")
        return FileResponse(STATIC / name, media_type=files[name])

    @app.post("/api/pick")
    async def pick(request: Request):
        body = await _json(request)
        kind = body.get("kind")
        if kind not in ("files", "folder"):
            return _deny(400, "kind must be files or folder")
        identity, err = _identity()
        if err:
            return JSONResponse({"error": err, "lines": [err]}, status_code=409)
        from starlette.concurrency import run_in_threadpool
        paths = await run_in_threadpool(_pick_paths, kind, runner)
        if not paths:
            return {"cancelled": True}
        sel = secrets.token_urlsafe(16)
        selections[sel] = paths
        return {"selection": sel, "kind": kind,
                "items": [core.safe_name(Path(p.rstrip("/")).name, identity) for p in paths]}

    @app.post("/api/scrub")
    async def scrub(request: Request):
        body = await _json(request)
        paths = selections.get(str(body.get("selection", "")))
        if paths is None:
            return _deny(400, "unknown selection; choose files again")
        ocr, explain = _options(body)
        if ocr is None:
            return _deny(400, "bad ocr mode")
        identity, err = _identity()
        if err:
            return JSONResponse({"error": err, "lines": [err]}, status_code=409)
        return _start(paths, identity, ocr, explain)

    @app.post("/api/fetch-drive")
    async def fetch_drive(request: Request):
        body = await _json(request)
        url = body.get("url")
        if not isinstance(url, str) or len(url) > 500:
            return _deny(400, "paste a Google Drive folder link")
        from .drive_fetch import FetchError, folder_id
        try:
            folder_id(url, strict=True)
        except FetchError as e:
            return _deny(400, str(e))
        ocr, explain = _options(body)
        if ocr is None:
            return _deny(400, "bad ocr mode")
        identity, err = _identity()
        if err:
            return JSONResponse({"error": err, "lines": [err]}, status_code=409)
        tmpdir = Path(tempfile.mkdtemp(dir=uploads))  # 0700; removed when the run ends
        try:
            return _start(_drive_task(url, identity, tmpdir), identity, ocr, explain,
                          cleanup=tmpdir)
        except BaseException:
            shutil.rmtree(tmpdir, ignore_errors=True)
            raise

    @app.post("/api/upload")
    async def upload(request: Request):
        name = upload_name(request.headers.get("x-scrub-filename"))
        if name is None:
            return _deny(400, "only a plain .pdf file name is accepted")
        ocr, explain = _options({"ocr": request.headers.get("x-scrub-ocr", "auto"),
                                 "explain": request.headers.get("x-scrub-explain") == "1"})
        if ocr is None:
            return _deny(400, "bad ocr mode")
        length = request.headers.get("content-length")
        if length is not None and (not length.isdigit() or int(length) > max_upload):
            return _deny(413, f"file too large for upload (limit {max_upload // 2**20} MB); "
                              "use Choose files instead")
        identity, err = _identity()
        if err:
            return JSONResponse({"error": err, "lines": [err]}, status_code=409)
        tmpdir = Path(tempfile.mkdtemp(dir=uploads))  # 0700
        try:
            dest = tmpdir / name
            fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                         0o600)
            size = 0
            with os.fdopen(fd, "wb") as f:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > max_upload:
                        raise _TooLarge()
                    f.write(chunk)
        except _TooLarge:
            shutil.rmtree(tmpdir, ignore_errors=True)
            return _deny(413, f"file too large for upload (limit {max_upload // 2**20} MB); "
                              "use Choose files instead")
        except BaseException:
            shutil.rmtree(tmpdir, ignore_errors=True)
            raise
        try:
            return _start([str(dest)], identity, ocr, explain, cleanup=tmpdir)
        except BaseException:
            shutil.rmtree(tmpdir, ignore_errors=True)
            raise

    @app.get("/api/jobs/{job_id}")
    def job_status(job_id: str, after: int = 0):
        job = jobs.get(job_id)
        if job is None:
            return _deny(404, "unknown job")
        return job.view(max(0, after))

    @app.post("/api/open-folder")
    def open_folder():
        if sys.platform != "darwin":
            return _deny(501, "opening the folder is only supported on macOS")
        runner(["open", str(out_dir)], check=False, timeout=30)
        return {"ok": True}

    @app.post("/api/open-file")
    async def open_file(request: Request):
        if sys.platform != "darwin":
            return _deny(501, "opening a file is only supported on macOS")
        rel = (await _json(request)).get("file")
        target = _scrubbed_file(out_dir, rel) if isinstance(rel, str) else None
        if target is None:
            return _deny(404, "not found")
        runner(["open", "-a", "Preview", str(target)], check=False, timeout=30)
        return {"ok": True}

    @app.get("/files/{rel:path}")
    def serve_file(rel: str):
        target = _scrubbed_file(out_dir, rel)
        if target is None:
            return _deny(404, "not found")
        return FileResponse(target, media_type="application/pdf",
                            headers={"Content-Disposition": "inline"})

    return app


class _TooLarge(Exception):
    pass


class _DriveError(Exception):
    pass


_DRIVE_SKIP = {
    "skipped_non_pdf": "not a PDF",
    "blocked_by_google": "Google blocked the download (virus-scan or quota page); try again later",
    "empty": "empty file",
}


def _scrubbed_file(out_dir: Path, rel: str) -> Path | None:
    """rel resolved inside out_dir (after following symlinks) and a PDF file, else None."""
    if not rel or "\x00" in rel or rel.startswith("/"):
        return None
    base = out_dir.resolve()
    try:
        target = (base / rel).resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not target.is_relative_to(base) or target == base:
        return None
    if not target.is_file() or target.suffix.lower() != ".pdf":
        return None
    return target


async def _json(request: Request) -> dict:
    try:
        body = json.loads(await request.body() or b"{}")
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def serve(port=8765, open_browser=True, identity_path=None, data_dir=None):
    """Run the app on 127.0.0.1:port until interrupted."""
    import socket
    import webbrowser

    import uvicorn
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            print(f"ERROR: port {port} is already in use (is the web app already running?). "
                  "Stop it or start with --port N.", file=sys.stderr)
            return 1
    logging.basicConfig(level=logging.INFO, format="scrub web: %(message)s")
    app = create_app(port=port, identity_path=identity_path, data_dir=data_dir)
    print(f"scrub web app: {app.state.launch_url}", flush=True)
    print("The link works once; it is swapped for a browser cookie.", flush=True)
    if open_browser:
        threading.Timer(1.0, webbrowser.open, args=(app.state.launch_url,)).start()
    uvicorn.run(app, host="127.0.0.1", port=port, access_log=False, log_level="warning")
    return 0
