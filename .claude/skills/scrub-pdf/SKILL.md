---
name: scrub-pdf
description: Use when the user wants to redact, scrub, anonymize, or de-identify a PDF (or a folder of PDFs), or gives a PDF path and wants it shared with, summarized by, or analyzed by Claude. Runs the trusted `scrub` command, which writes a redacted copy of each PDF to data/scrubbed; then read only that copy.
---

# Scrub PDFs

`scrub` replaces personal identifiers in PDFs with same-shape masks (letters -> `X`/`x`,
digits -> `0`, punctuation unchanged) and writes a redacted PDF with the same file name to
`data/scrubbed/`. It is plain code; no LLM sees the original.

## Steps

1. Get the path(s) from the user **without opening them**. A dragged-in path, a typed path,
   or "what's in `data/incoming`" are all fine. Never Read, cat, or open the original PDF,
   and never open `data/incoming/`. If the user `@`-mentioned or attached a PDF, tell them
   plainly that the content already reached the model, do not quote it, and explain the
   safe ways to hand over a file.
2. Check that an identity file exists in the repo root (`ls` the root; do not read it). If
   missing, run the `setup-scrub` skill. The user fills it in themselves in their editor;
   never ask for their details in chat and never write the file for them.
3. Run it, passing the path unread:
   - `.venv/bin/scrub /path/to/file.pdf` (files or folders; several allowed)
   - `.venv/bin/scrub` with no arguments processes `data/incoming/`
   - `--out DIR` changes the output folder.
   - `--ocr force` also OCRs text pages, catching identifiers drawn inside images (e.g. a
     scanned ID pasted into a text PDF). Suggest it when a result has an image WARNING.
     `--ocr off` refuses scanned pages.
4. Read the summary lines:
   - `OK name.pdf (name×2, phone×1, ...)`: redacted copy written to `data/scrubbed/name.pdf`.
     Counts are per category; `WARNING` lines mention images the scrubber can't read.
   - `OK name.pdf (ocr pg. 1-3; ...)`: those pages were scans, redacted via on-device OCR.
     Tell the user OCR can miss handwriting, stamps and poor scans.
   - `FAILED ... needs_ocr`: scanned page and OCR is unavailable. On macOS, run the
     `setup-scrub` skill again (it installs OCR), then retry. Elsewhere, scanned PDFs are
     not supported.
   - Failures may have an indented `HINT:` line; relay it in plain language.
   - If the user says ordinary text was masked, re-run with `--explain`. The
     `EXPLAIN: redacted ...` line for that spot names the category (name, dob, term, an
     id label), the check (`exact`, or `ocr-fuzzy` for an OCR misread) and the shape of the identity value that matched (e.g. `"Xxx"` or
     `"00"`). Tell the user which entry to fix in their identity file; don't ask for it.
   - `FAILED ... encrypted`: password protected; ask the user to save an unlocked copy.
   - `FAILED ... leak: <categories>`: the verifier still found an identifier; nothing was
     written. Re-run the same command with `--explain` to see where it is and its shape
     (e.g. `phone via normalized check: "Xxx [000–000–0000] xx"`; letters/digits masked,
     punctuation kept). Use that to tell the user which spelling or format to add to
     the identity file (`extra_terms` or another `ids` entry). Never ask for the value.
   - `FAILED ... error`: could not process.
   Nothing is written for any failed file, so there is nothing to read.
5. For `OK` files, open the redacted copy with the Read tool at `data/scrubbed/<name>.pdf`
   and do whatever the user asked with it. Tell them redaction is pattern-based: identifiers
   not in their identity file are NOT removed, except credit cards, Canadian bank accounts,
   Ontario health cards and SINs, which built-in detectors catch (so other unlisted
   numbers and other people's emails, phones and addresses stay), and on text pages text
   inside images is only handled with `--ocr force`, so they should skim the copy before sharing it elsewhere.

## Web app

If the user asks to "open the web app" (or wants to drag PDFs onto a page instead):

1. Start it yourself in the background (Bash with `run_in_background`):
   `.venv/bin/scrub serve` (add `--identity identity.yaml --identity identity-<type>.yaml` to include a document pack). Do not ask the user to run it.
2. If it exits saying the `[web]` extra is missing, run `.venv/bin/pip install -e '.[web]'`
   and start it again. If the port is in use it is probably already running; tell the user
   to switch to that browser tab, or start with `--port 8766`.
3. It opens the page in the browser. Tell the user they can drop PDFs on the page or use
   Choose files / Choose folder, and that results, previews and "Open scrubbed folder"
   are on the page. Redacted copies still land in `data/scrubbed/`, so you can read them
   afterwards like any other `OK` result. The printed launch link works once (for the
   browser); don't fetch it yourself. If the page says "Not authorized", stop the
   background task and start it again.
4. The server's output lists file statuses with masked names; relay failures and hints as
   above. Never look in the upload temp folder. Stop the background task when the user is
   done.

## Notes

- Originals are never modified or moved. Output file names match the input names, except
  that identifiers found in a name are masked.
- Re-running overwrites the previous redacted copy.
- Do not put identifiers (from the user or from documents) in web searches or fetches.
