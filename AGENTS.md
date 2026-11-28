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
| `data/scrubbed/` | redacted copies, same names as the inputs | yes |
| `identity.example.yaml` | committed template | yes |
| `identity.yaml` (real, gitignored) | the user's identifiers | NO |

## 4. Commands

Run via `.venv/bin/scrub` (or `scrub` if the venv is active).

- `scrub [PATH ...]`: redact PDFs. PATH can be files or directories anywhere on disk; with
  no args it processes `data/incoming/`. Writes `data/scrubbed/<same name>.pdf` (directory
  inputs mirror their layout; identifiers found in a file name are masked). `--out DIR`
  overrides the output folder; `--identity PATH` overrides the identity file (tests only).
  Originals are never modified. One line per file:
  - `OK name.pdf (counts)`: redacted and verified clean.
  - `FAILED ... needs_ocr`: page with no text layer (scanned). Nothing written.
  - `FAILED ... encrypted`: password-protected. Nothing written.
  - `FAILED ... leak: <categories>`: the verifier found a leftover identifier. Nothing written.
  - `FAILED ... error`: could not process. Nothing written.
- `scrub fetch-drive-folder URL [--out DIR]`: download a PUBLIC ("anyone with the link")
  Google Drive folder straight to disk (default `data/incoming/`), then run `scrub`.

## 5. How redaction works (`src/scrub/`)

- `identity.py`: loads the identity file and generates match variants (name orderings and
  initials, DOB formats, phone/ID/postal formats).
- `detectors.py`: regexes for email, phone, postal code, ZIP+4, and 8+ digit numbers.
- `redact.py`: finds identifier words, removes them with PyMuPDF redactions (text and the
  pixels of any image underneath), redraws the affected lines with masks, strips links,
  annotations, form fields, metadata, outline and attachments, then re-opens the output and
  re-verifies it with an independent normalized check. Fails closed: no bytes on any problem.
- `cli.py`: path handling and output writing.

Known limits: scanned pages are refused (no OCR yet); text drawn inside images is only
redacted where the page has a text layer for it; identifiers not in the identity file or the
built-in detectors are not caught. Say so when handing results to the user.

## 6. Skills

- `scrub-pdf`: scrub PDFs, then read the redacted copies.
- `setup-scrub`: install and create the identity file.
