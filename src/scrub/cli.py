"""scrub command line interface: redact personal information from PDFs."""
import argparse
import os
import sys
from pathlib import Path

from .core import FileResult, scrub_paths
from .messages import exit_code, result_lines, summary_line

ScrubOutcome = FileResult  # old name


def _repo_root() -> Path:
    env = os.environ.get("SCRUB_ROOT")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[2]


def _load_identity(args):
    from .identity import load_identity
    paths = ([Path(a).expanduser() for a in args.identity] if args.identity
             else [_repo_root() / "identity.yaml"])
    missing = [p for p in paths if not p.is_file()]
    if missing:
        print("ERROR: identity file not found. Copy identity.example.yaml to identity.yaml "
              "and edit it in your own editor.", file=sys.stderr)
        return None
    return load_identity(paths)


def cmd_scrub(args):
    identity = _load_identity(args)
    if identity is None:
        return 2
    data = Path(args.data_dir) if args.data_dir else _repo_root() / "data"
    out_dir = Path(args.out) if args.out else data / "scrubbed"
    outcomes = scrub_paths(args.paths, identity, data / "incoming", out_dir, ocr=args.ocr,
                           explain=args.explain)
    for o in outcomes:
        for line in result_lines(o):
            print(line)
    print(summary_line(outcomes, out_dir))
    return exit_code(outcomes)


def cmd_fetch_drive_folder(args):
    from .drive_fetch import FetchError, fetch_public_folder
    data = Path(args.data_dir) if args.data_dir else _repo_root() / "data"
    out_dir = Path(args.out) if args.out else data / "incoming"
    try:
        results = fetch_public_folder(args.url, out_dir, max_files=args.max_files)
    except FetchError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    skipped_dir = out_dir / "_skipped"
    n_ready = n_skip = 0
    for r in results:
        if r["status"] == "ready":
            n_ready += 1
            print(f"READY {r['name']} ({r['size']} bytes)")
        else:
            n_skip += 1
            skipped_dir.mkdir(exist_ok=True)
            Path(r["path"]).rename(skipped_dir / r["path"].name)
            print(f"SKIPPED {r['name']} ({r['status']})")
    print(f"Summary: {n_ready} ready in {out_dir}, {n_skip} skipped")
    if n_ready:
        print(f"Next: scrub {out_dir}")
    return 0


WEB_EXTRA_MISSING = (
    "ERROR: the web app needs the optional [web] extra, which is not installed. "
    "Claude: install it into the venv with `.venv/bin/pip install -e '.[web]'`, then start "
    "`.venv/bin/scrub serve` again (in the background).")


def cmd_serve(args):
    try:
        import fastapi  # noqa: F401
        import uvicorn  # noqa: F401
    except ImportError:
        print(WEB_EXTRA_MISSING, file=sys.stderr)
        return 2
    from .web import serve
    paths = [Path(a).expanduser() for a in args.identity] if args.identity else None
    return serve(port=args.port, open_browser=not args.no_open, identity_path=paths,
                 data_dir=args.data_dir)


def build_parser():
    p = argparse.ArgumentParser(
        prog="scrub",
        description="Redact personal information from PDFs (letters -> X/x, digits -> 0). "
                    "Writes a redacted copy of each PDF, same file name, to data/scrubbed. "
                    "Originals are never modified. Other commands: scrub fetch-drive-folder URL, scrub serve (local web app).")
    p.add_argument("paths", nargs="*", help="PDF files or directories; omit for data/incoming")
    p.add_argument("--identity", action="append", metavar="PATH",
                   help="identity YAML (default: ./identity.yaml in repo root); repeat the "
                        "flag to merge several files, e.g. identity-lease.yaml")
    p.add_argument("--out", help="output directory (default: data/scrubbed)")
    p.add_argument("--ocr", choices=["auto", "off", "force"], default="auto",
                   help="auto: OCR only scanned pages (default); force: OCR every page, "
                        "which also reads text inside images; off: refuse scanned pages")
    p.add_argument("--explain", action="store_true",
                   help="show why each word was redacted (which identity value, by "
                        "category and shape) and, on a leak, where each leftover is; "
                        "shape-only (letters -> X/x, digits -> 0), never values")
    p.add_argument("--data-dir", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_scrub)
    return p


def build_drive_parser():
    p = argparse.ArgumentParser(
        prog="scrub fetch-drive-folder",
        description="Download files from a PUBLIC Google Drive folder (no auth) straight "
                    "to disk; bytes never pass through an LLM.")
    p.add_argument("url", help='Drive folder URL or id; must be shared "Anyone with the link"')
    p.add_argument("--out", help="destination dir (default: data/incoming)")
    p.add_argument("--max-files", type=int, default=50, help="refuse folders larger than this")
    p.add_argument("--data-dir", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_fetch_drive_folder)
    return p


def build_serve_parser():
    p = argparse.ArgumentParser(
        prog="scrub serve",
        description="Start the local web app on 127.0.0.1 (needs the [web] extra). Prints a "
                    "one-time launch link and opens it in the browser.")
    p.add_argument("--port", type=int, default=8765, help="port on 127.0.0.1 (default 8765)")
    p.add_argument("--no-open", action="store_true", help="do not open the browser")
    p.add_argument("--identity", action="append", metavar="PATH",
                   help="identity YAML (default: ./identity.yaml); repeat to merge several, "
                        "e.g. a document pack identity-lease.yaml")
    p.add_argument("--data-dir", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_serve)
    return p


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "fetch-drive-folder":
        args = build_drive_parser().parse_args(argv[1:])
    elif argv and argv[0] == "serve":
        args = build_serve_parser().parse_args(argv[1:])
    else:
        args = build_parser().parse_args(argv)
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
