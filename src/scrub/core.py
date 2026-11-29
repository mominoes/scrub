"""Shared core API: every front end (CLI, web app) calls scrub_paths().

No identifier values or matched text ever appear in a FileResult, a progress event or
anything in messages.py.
"""
import os
import re
import shlex
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

# FileResult.status values
OK, NEEDS_OCR, ENCRYPTED, LEAK, ERROR = "ok", "needs_ocr", "encrypted", "leak", "error"
PATH_ERROR, NON_PDF = "path_error", "non_pdf"
FAILED_STATUSES = (NEEDS_OCR, ENCRYPTED, LEAK, ERROR)


@dataclass
class FileResult:
    """One result of scrub_paths. Never carries identifier values.

    status: ok | needs_ocr | encrypted | leak | error  (a processed file)
            path_error   (argument number `arg` did not exist)
            non_pdf      (skipped file)
    output: path of the redacted copy relative to the output dir (ok only). Identifiers
            found in the file name are masked, so this is safe to show.
    source_label: masked input name, safe to show.
    """
    status: str
    output: str | None = None
    counts: dict = field(default_factory=dict)
    findings: list = field(default_factory=list)  # leak/error only: category names
    warnings: list = field(default_factory=list)
    arg: int | None = None                        # path_error only
    source_label: str = ""                        # masked name, for non-ok messages
    ocr_pages: list = field(default_factory=list) # 1-based pages that were OCR'd
    hint: str = ""                                # failures: what to do next
    explain: list = field(default_factory=list)   # --explain: shape-only lines

    def to_dict(self):
        return asdict(self)


@dataclass
class Progress:
    """Event passed to scrub_paths(on_progress=...). Only masked names, never values.

    kind: "file_start" | "page" | "file_done"
    index/total: 1-based position of the file among the files to process.
    page/pages: 1-based page just redacted and the document's page count ("page" only).
    result: the FileResult ("file_done" only).
    """
    kind: str
    index: int
    total: int
    label: str
    page: int | None = None
    pages: int | None = None
    result: FileResult | None = None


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


def safe_name(name: str, identity) -> str:
    """A file or folder name with identifiers masked, safe to show ("(file name)" if it
    cannot be made safe)."""
    safe, _ = _safe_rel(Path(name), identity) if name else (None, {})
    return safe.as_posix() if safe is not None else "(file name)"


def scrub_paths(paths, identity, incoming, out_dir, ocr="auto", explain=False,
                on_progress: Callable[[Progress], None] | None = None) -> list:
    """Redact the PDFs in `paths` (empty = incoming dir) into out_dir. Originals are
    never modified or moved. ocr: auto | off | force. Returns list[FileResult].

    on_progress: optional callback, called with a Progress event before each file, after
    each redacted page and after each file. Exceptions it raises are not swallowed.
    """
    from . import redact
    files, bad_args, skipped = _collect(list(paths), Path(incoming), Path(out_dir))
    out = [FileResult(PATH_ERROR, arg=i) for i in bad_args]
    out += [FileResult(NON_PDF) for _ in range(skipped)]
    written = set()
    total = len(files)

    def emit(kind, idx, label, **kw):
        if on_progress:
            on_progress(Progress(kind, idx, total, label, **kw))

    for idx, (src, rel) in enumerate(files, 1):
        safe, name_counts = _safe_rel(rel, identity)
        if safe is None:
            label = "(file name)"
            emit("file_start", idx, label)
            r = FileResult(ERROR, source_label=label, findings=["name"])
            out.append(r)
            emit("file_done", idx, label, result=r)
            continue
        label = safe.as_posix()
        emit("file_start", idx, label)
        if safe in written:
            r = FileResult(ERROR, source_label=label, findings=["output name collision"])
            out.append(r)
            emit("file_done", idx, label, result=r)
            continue
        res = redact.redact_pdf(
            src, identity, ocr=ocr, explain=explain,
            on_page=(lambda p, n, i=idx, lb=label: emit("page", i, lb, page=p, pages=n))
            if on_progress else None)
        if res.status != redact.OK:
            r = FileResult(res.status, findings=list(res.findings), source_label=label,
                           ocr_pages=list(res.ocr_pages), hint=res.hint,
                           explain=list(res.explain))
            out.append(r)
            emit("file_done", idx, label, result=r)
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
        r = FileResult(OK, output=label, counts=counts, warnings=list(res.warnings),
                       source_label=label, ocr_pages=list(res.ocr_pages),
                       explain=list(res.explain))
        out.append(r)
        emit("file_done", idx, label, result=r)
    return out
