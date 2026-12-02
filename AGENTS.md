# AGENTS.md

Operating manual for any agent working in this repo. `CLAUDE.md` just imports this file.

## 1. Purpose

`scrub` removes personal information from PDFs with deterministic code, so a redacted copy
can be shared with an LLM. Identifiers are replaced in place with same-shape masks (letters
become `X`/`x`, digits become `0`, punctuation is unchanged). The output is a redacted PDF
with the same layout and file name, not Markdown.

## 2. Privacy rules (non-negotiable)

The core promise: raw PDFs and the identity file are never sent to an LLM. You are an LLM.

- Never read, cat, grep, open, list-and-peek, or print anything under `data/incoming/`, or
  the user's real identity file (`identity.yaml`). Only the `scrub` command touches them.
  (`data/private/` and `data/quarantine/` are legacy dirs from older versions; same rule.)
  A hook in `.claude/hooks/guard_private.py` blocks these, and also any PDF path outside
  `data/scrubbed/`, but do not rely on it; don't try.
- Never open a raw PDF yourself, not even "to check what it is". When the user gives a PDF
  path, pass it **unread** to `scrub`.
- Only PDFs inside `data/scrubbed/` (written by `scrub` after verification) may be read.
- Never ask the user to paste identifiers or document text into chat. Never fill in the
  identity file for them. They edit it in their own editor.
- If the user pastes PII anyway, do not repeat it back or store it anywhere.
- Never put personal values or document text in web searches or fetches.

**Safe ways to hand over files:**
1. Drag the file into the terminal (this pastes its path as plain text).
2. Type the path.
3. Drop the file into `data/incoming/` and say so.

**Unsafe:** `@`-mentioning a PDF, or attaching it in the desktop or web app. Those send the
file's contents to the model before any tool or hook can run. If the user does this, say so
plainly, do not summarize or quote the content, and explain the safe ways above.

## 3. Data layout

| Path | What | Agent may read? |
|------|------|-----------------|
| `data/incoming/` | optional drop folder for raw PDFs (never modified or moved) | NO |
| `data/scrubbed/` | redacted copies, same names as the inputs (`minimized/` holds share-the-minimum copies) | yes |
| `$TMPDIR/scrub-uploads-<uid>/` | web app: files dropped on the page, deleted after scrubbing | NO |
| `identity.example.yaml` | committed template | yes |
| `identity.yaml` (real, gitignored) | the user's identifiers | NO |

## 4. Commands

Run via `.venv/bin/scrub` (or `scrub` if the venv is active).

- `scrub [PATH ...]`: redact PDFs. PATH can be files or directories anywhere on disk; with
  no args it processes `data/incoming/`. Writes `data/scrubbed/<same name>.pdf` (directory
  inputs mirror their layout; identifiers found in a file name are masked). `--out DIR`
  overrides the output folder; `--identity PATH` overrides the identity file (repeat to merge several, e.g. a
  document pack `identity-lease-on.yaml`; those are as private as `identity.yaml`);
  `--ocr auto|force|off` (default `auto`: OCR scanned pages and text pages that contain images; `force`: every page, which
  also reads text inside images; `off`: refuse scanned pages).
  Originals are never modified. One line per file:
  - `OK name.pdf (counts)`: redacted and verified clean. `(ocr pg. 1-3; counts)` means those
    pages were scanned and redacted via OCR.
  - `FAILED ... needs_ocr`: scanned page and OCR is unavailable (not macOS, `ocrmac`
    missing) or `--ocr off`. Nothing written.
  - `FAILED ... encrypted`: password-protected. Nothing written.
  - `FAILED ... leak: <categories>`: the verifier found a leftover identifier. Nothing written.
  - `FAILED ... error`: could not process. Nothing written.
  - Failures may carry an indented `HINT:` line saying what to do next; relay it.
  - `--explain`: adds `EXPLAIN: redacted ...` lines for every redaction (category, check
    (`exact`: the redactor's own match; `ocr-fuzzy`: an OCR misread caught by the fuzzy
    matcher), the shape of the identity value that matched, how many words it masks, masked
    context). Use it when something non-personal was masked: it shows which identity
    entry caused it, so the user can fix that entry. On a leak it also adds
    `EXPLAIN: leftover ...` lines with where the leftover is (`pg. 2 text`,
    `pg. 1 ocr`, `metadata ...`), which verifier check found it (`word`, `normalized`, `ocr-fuzzy`) and
    a shape-only view of it with context, e.g. `phone via normalized check: "Xxx
    [000–000–0000] xx"`. Letters/digits are masked; punctuation is kept because it usually
    explains the miss. Safe to read and relay.
- `scrub minimize FILE --list | --keep IDS [--drop-images] [--out DIR]`: "share the minimum".
  FILE must be an already scrubbed copy inside `data/scrubbed/` (refused elsewhere).
  `--list` prints every line as `<page>.<line><TAB><text>`; `--keep 1.1-3,2.*` masks every
  line not listed (same-shape masks) into `data/scrubbed/minimized/<name>.pdf`, then
  re-verifies. Pages with images fail (`images`) unless `--drop-images`. The choice of
  lines is the `minimize-pdf` skill's job (an LLM reading only the scrubbed copy); this
  command only applies it.
- `scrub fetch-drive-folder URL [--out DIR]`: download a PUBLIC ("anyone with the link")
  Google Drive folder straight to disk (default `data/incoming/`), then run `scrub`.
- `scrub serve [--port 8765] [--no-open] [--identity PATH ...]`: local web app on `127.0.0.1` (needs the `[web]`
  extra; without it, it exits 2 saying to run `.venv/bin/pip install -e '.[web]'`). Run it
  in the background; it prints a one-time launch link and opens the browser. The page
  offers drag-and-drop, the macOS picker, live progress, the same result lines as above,
  previews of redacted copies, and "open scrubbed folder". Dropped files are streamed to a
  private temp dir (`$TMPDIR/scrub-uploads-<uid>`, 0700) and deleted when scrubbing ends;
  never look in it (the hook blocks it). Its log lines are file statuses with masked names.

## 5. How redaction works (`src/scrub/`)

- `identity.py`: loads the identity file and generates match variants (name orderings and
  initials, DOB formats, phone/ID/postal formats).
- `ocr.py`: `ocr_page(pixmap) -> [(word, rect)]` via Apple Vision (`ocrmac`, macOS only).
  Pages are rendered in memory, never written to disk.
- `redact.py`: finds identifier words, removes them with PyMuPDF redactions (text and the
  pixels of any image underneath), redraws the affected lines with masks, strips links,
  annotations, form fields, metadata, outline and attachments, then re-opens the output and
  re-verifies it with an independent normalized check. Scanned pages are OCR'd: identifier
  word boxes are blanked in the image and masks drawn on top; verification re-OCRs the
  output with confusable-aware fuzzy matching. Fails closed: no bytes on any problem.
- `detectors.py`: built-in detectors, always on, no identity entry needed: credit cards
  (network prefix + length + Luhn), Canadian bank accounts (institution + transit + account,
  known institution and transit checksum), Ontario health cards (Luhn, 4-3-3 or labelled or
  version code) and SINs (Luhn, first digit 1-7/9; bare 9 digits need a "SIN" label). Used by
  both redaction (`find_spans`) and verification (`verify_hits`, check name `detector`).
- `core.py` / `messages.py`: `scrub_paths` (shared by every front end) and all result wording.
- `cli.py`: command line front end. `web.py` (+ `web_static/`): the `scrub serve` front end;
  no redaction or wording of its own.

Known limits: OCR is macOS only and misses handwriting, stamps and poor scans; on text
pages, text inside images is only redacted with `--ocr force`; identifiers not in the
identity file are caught only if they are a credit card, SIN, Ontario health card or
Canadian bank account that passes the strict checks (unlabelled bare SIN/health numbers are not). Say so when handing results to the user.

## 6. Skills

- `scrub-pdf`: scrub PDFs, then read the redacted copies.
- `setup-scrub`: install and create the identity file.
- `minimize-pdf`: for sharing with a person: read a scrubbed copy, pick the lines the
  reader needs, mask the rest with `scrub minimize`.
- `make-pack`: given a document type, write an extra identity template
  (`identity-<type>.example.yaml`) and have the user fill it in. Extra files are merged with repeated `--identity` flags.
