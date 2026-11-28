"""scrub command line interface: redact personal information from PDFs."""
import argparse
import os
import re
import shlex
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path


def _repo_root() -> Path:
    env = os.environ.get("SCRUB_ROOT")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[2]


def _load_identity(args):
    from .identity import load_identity
    path = Path(args.identity).expanduser() if args.identity else _repo_root() / "identity.yaml"
    if not path.is_file():
        print("ERROR: identity file not found. Copy identity.example.yaml to identity.yaml "
              "and edit it in your own editor.", file=sys.stderr)
        return None
    return load_identity(path)


def _unescape(s):
    return re.sub(r"\\(.)", r"\1", s)


def _expand_arg(arg):
    """Turn one CLI argument (maybe quoted / backslash-escaped / several pasted paths)
    into a list of Paths, or [] if nothing exists."""
    cands = [[arg]]
    stripped = arg.strip()
    if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in "'\"":
        cands.append([stripped[1:-1]])
    cands.append([_unescape(stripped)])
    try:
        cands.append(shlex.split(stripped))
    except ValueError:
        pass
    for group in cands:
        paths = [Path(os.path.expanduser(p)) for p in group if p]
        if paths and all(p.exists() for p in paths):
            return paths
    return []


def _collect(arg_paths, incoming, out_dir):
    """Return ([(source Path, relative output Path)], bad argument numbers, skipped count).

    A directory argument is walked recursively and its layout is mirrored under the
    output dir; a file argument lands directly in it. Anything already inside the
    output dir is ignored so outputs are never re-scrubbed.
    """
    bad_args, skipped, files, seen = [], 0, [], set()
    roots = []
    if not arg_paths:
        roots = [incoming] if incoming.is_dir() else []
    else:
        for i, a in enumerate(arg_paths, 1):
            found = _expand_arg(str(a))
            if not found:
                bad_args.append(i)
            roots += found
    out_resolved = out_dir.resolve()
    for root in roots:
        if root.is_dir():
            cand = [(p, p.relative_to(root)) for p in sorted(root.rglob("*")) if p.is_file()]
        else:
            cand = [(root, Path(root.name))]
        for p, rel in cand:
            rp = p.resolve()
            if rp in seen or rp.is_relative_to(out_resolved):
                continue
            seen.add(rp)
            if any(part.startswith(".") for part in rel.parts):
                continue
            if p.suffix.lower() != ".pdf":
                skipped += 1
                continue
            files.append((p, rel))
    return files, bad_args, skipped


def format_pages(nums):
    from .redact import format_pages as fp
    return fp(nums)


def _fmt_counts(counts):
    if not counts:
        return "nothing found"
    return ", ".join(f"{k}×{n}" for k, n in counts.items())


@dataclass
class ScrubOutcome:
    """One result of scrub_paths. Never carries identifier values.

    status: ok | needs_ocr | encrypted | leak | error  (a processed file)
            path_error   (argument number `arg` did not exist)
            non_pdf      (skipped file)
    output: path of the redacted copy relative to the output dir (ok only). Identifiers
            found in the file name are masked, so this is safe to show.
    """
    status: str
    output: str | None = None
    counts: dict = field(default_factory=dict)
    findings: list = field(default_factory=list)  # leak only: category names
    warnings: list = field(default_factory=list)
    arg: int | None = None                        # path_error only
    source_label: str = ""                        # masked name, for non-ok messages
    ocr_pages: list = field(default_factory=list) # 1-based pages that were OCR'd
    hint: str = ""                                # failures: what to do next
    explain: list = field(default_factory=list)   # --explain: shape-only lines

    def to_dict(self):
        return asdict(self)


def _safe_rel(rel: Path, identity):
    """Mask identifiers in each component of a relative output path."""
    from .redact import mask_text, verify_text
    parts, counts = [], {}
    for part in rel.parts:
        masked, c = mask_text(part, identity)
        for k, n in c.items():
            counts[k] = counts.get(k, 0) + n
        parts.append(masked)
    safe = Path(*parts)
    if verify_text(str(safe), identity):
        return None, counts
    return safe, counts


def scrub_paths(paths, identity, incoming, out_dir, ocr="auto", explain=False) -> list:
    """Redact the PDFs in `paths` (empty = incoming dir) into out_dir. Originals are
    never modified or moved. ocr: auto | off | force. Returns list[ScrubOutcome]."""
    from . import redact
    files, bad_args, skipped = _collect(list(paths), Path(incoming), Path(out_dir))
    out = [ScrubOutcome("path_error", arg=i) for i in bad_args]
    out += [ScrubOutcome("non_pdf") for _ in range(skipped)]
    written = set()
    for src, rel in files:
        safe, name_counts = _safe_rel(rel, identity)
        if safe is None:
            out.append(ScrubOutcome("error", source_label="(file name)",
                                    findings=["name"]))
            continue
        label = safe.as_posix()
        if safe in written:
            out.append(ScrubOutcome("error", source_label=label,
                                    findings=["output name collision"]))
            continue
        res = redact.redact_pdf(src, identity, ocr=ocr, explain=explain)
        if res.status != redact.OK:
            out.append(ScrubOutcome(res.status, findings=list(res.findings),
                                    source_label=label, ocr_pages=list(res.ocr_pages),
                                    hint=res.hint, explain=list(res.explain)))
            continue
        dest = Path(out_dir) / safe
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".tmp")
        tmp.write_bytes(res.data)
        os.replace(tmp, dest)
        written.add(safe)
        counts = dict(res.counts)
        for k, n in name_counts.items():
            counts[f"filename:{k}"] = n
        out.append(ScrubOutcome("ok", output=label, counts=counts,
                                warnings=list(res.warnings), source_label=label,
                                ocr_pages=list(res.ocr_pages), explain=list(res.explain)))
    return out


def cmd_scrub(args):
    identity = _load_identity(args)
    if identity is None:
        return 2
    data = Path(args.data_dir) if args.data_dir else _repo_root() / "data"
    out_dir = Path(args.out) if args.out else data / "scrubbed"
    outcomes = scrub_paths(args.paths, identity, data / "incoming", out_dir, ocr=args.ocr,
                           explain=args.explain)
    n = {"ok": 0, "failed": 0, "non_pdf": 0, "path_error": 0}
    for o in outcomes:
        if o.status == "path_error":
            n["path_error"] += 1
            print(f"ERROR: argument #{o.arg}: path not found")
        elif o.status == "non_pdf":
            n["non_pdf"] += 1
        elif o.status == "ok":
            n["ok"] += 1
            ocr = f"ocr {format_pages(o.ocr_pages)}; " if o.ocr_pages else ""
            print(f"OK {o.output} ({ocr}{_fmt_counts(o.counts)})")
            for w in o.warnings:
                print(f"  WARNING: {w}")
            for line in o.explain:
                print(f"  EXPLAIN: {line}")
        else:
            n["failed"] += 1
            why = o.status + (": " + ", ".join(o.findings) if o.findings else "")
            print(f"FAILED {o.source_label} ({why}); nothing written")
            for line in o.explain:
                print(f"  EXPLAIN: {line}")
            if o.hint:
                print(f"  HINT: {o.hint}")
    print(f"Summary: {n['ok']} scrubbed into {out_dir}, {n['failed']} failed"
          + (f", {n['non_pdf']} non-PDF skipped" if n["non_pdf"] else "")
          + (f", {n['path_error']} path error(s)" if n["path_error"] else ""))
    return 1 if n["path_error"] or n["failed"] else 0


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


def build_parser():
    p = argparse.ArgumentParser(
        prog="scrub",
        description="Redact personal information from PDFs (letters -> X/x, digits -> 0). "
                    "Writes a redacted copy of each PDF, same file name, to data/scrubbed. "
                    "Originals are never modified. Other command: scrub fetch-drive-folder URL.")
    p.add_argument("paths", nargs="*", help="PDF files or directories; omit for data/incoming")
    p.add_argument("--identity", help="identity YAML (default: ./identity.yaml in repo root)")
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


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "fetch-drive-folder":
        args = build_drive_parser().parse_args(argv[1:])
    else:
        args = build_parser().parse_args(argv)
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
