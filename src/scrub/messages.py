"""The one place that words scrub results. The CLI and the web app both render through
here, so a given result reads the same everywhere.

Only FileResult fields are used, so no identifier value or document text can appear.
"""
from .core import NON_PDF, OK, PATH_ERROR, FileResult


def format_pages(nums) -> str:
    from .redact import format_pages as fp
    return fp(nums)


def fmt_counts(counts) -> str:
    if not counts:
        return "nothing found"
    return ", ".join(f"{k}×{n}" for k, n in counts.items())


def result_lines(r: FileResult) -> list:
    """Lines to show for one result ([] for a skipped non-PDF). Sub-lines are indented."""
    if r.status == PATH_ERROR:
        return [f"ERROR: argument #{r.arg}: path not found"]
    if r.status == NON_PDF:
        return []
    if r.status == OK:
        ocr = f"ocr {format_pages(r.ocr_pages)}; " if r.ocr_pages else ""
        lines = [f"OK {r.output} ({ocr}{fmt_counts(r.counts)})"]
        lines += [f"  WARNING: {w}" for w in r.warnings]
        lines += [f"  EXPLAIN: {x}" for x in r.explain]
        return lines
    why = r.status + (": " + ", ".join(r.findings) if r.findings else "")
    lines = [f"FAILED {r.source_label} ({why}); nothing written"]
    lines += [f"  EXPLAIN: {x}" for x in r.explain]
    if r.hint:
        lines.append(f"  HINT: {r.hint}")
    return lines


def tally(results) -> dict:
    n = {"ok": 0, "failed": 0, "non_pdf": 0, "path_error": 0}
    for r in results:
        if r.status == PATH_ERROR:
            n["path_error"] += 1
        elif r.status == NON_PDF:
            n["non_pdf"] += 1
        elif r.status == OK:
            n["ok"] += 1
        else:
            n["failed"] += 1
    return n


def summary_line(results, out_dir) -> str:
    n = tally(results)
    return (f"Summary: {n['ok']} scrubbed into {out_dir}, {n['failed']} failed"
            + (f", {n['non_pdf']} non-PDF skipped" if n["non_pdf"] else "")
            + (f", {n['path_error']} path error(s)" if n["path_error"] else ""))


def exit_code(results) -> int:
    n = tally(results)
    return 1 if n["path_error"] or n["failed"] else 0
