# scrub

Redact personal information from PDFs **with plain code, before an LLM ever sees them**.

`scrub` takes a PDF and writes a redacted copy with the same layout and file name, like
Preview's redaction but replacing text with same-shape masks: letters become `X`/`x`, digits
become `0`, punctuation is left alone.

```
Statement for Jonathan Q. Testperson      ->   Statement for Xxxxxxxx X. Xxxxxxxxxx
Born 1984-07-09, tel (555) 010-0199             Born 0000-00-00, tel (000) 000-0000
```

The point is the trust boundary: the original PDF and your identity file are only ever opened
by the `scrub` script. Claude (or any agent) works only with the verified redacted copy in
`data/scrubbed/`. A hook blocks agent tool calls that touch raw inputs.

## Setup

```sh
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
cp identity.example.yaml identity.yaml   # then edit identity.yaml in your own editor
```

`identity.yaml` (gitignored) lists what to redact: names, DOB, addresses, phones, emails,
account numbers, extra terms. Variants (name orderings, initials, date and phone formats)
are generated automatically. Credit cards, Canadian bank accounts, Ontario health cards and
SINs are also caught by built-in checksum detectors without an identity entry (a bare 9-digit
SIN needs a "SIN" label nearby). List every other sensitive number (member IDs, other account
numbers) under `ids`.

## Use

```sh
.venv/bin/scrub ~/Downloads/statement.pdf     # -> data/scrubbed/statement.pdf
.venv/bin/scrub ~/Documents/taxes/            # folders are walked; layout is mirrored
.venv/bin/scrub                               # no args: everything in data/incoming/
```

Scanned pages (no text layer) are OCR'd on-device with Apple Vision (macOS; installed with
everything else). The result line says so: `OK scan.pdf (ocr pg. 1-3; name×2, dob×1)`.
`--ocr force` OCRs every page, which also catches identifiers drawn inside images on text
pages; `--ocr off` refuses scanned pages as before.

Or just ask Claude Code: "scrub `<drag a PDF in>`". The `scrub-pdf` skill runs the command
without opening the file, then reads the redacted copy.

Handing over files safely: drag the file into the terminal (pastes its path), type the path,
or drop it in `data/incoming/`. Do **not** `@`-mention or attach a PDF in chat; that sends its
contents to the model.

## Web app (optional)

Ask Claude to "open the web app". Claude installs the optional `[web]` extra if needed and
starts `scrub serve` in the background, which opens a page on `http://127.0.0.1:8765`. There
you can drop PDFs on the page or use **Choose files** / **Choose folder** (the macOS picker),
watch per-file and per-page progress, read the same result lines and hints as the terminal,
preview each redacted copy and open the `data/scrubbed/` folder. It calls the same code as
the CLI; no LLM is involved.

- Only this computer can reach it: it listens on `127.0.0.1`, the launch link carries a
  one-time token that is swapped for a browser cookie, and requests from other sites are
  refused (`Host`/`Origin` checks, no CORS).
- Browsers don't reveal a dropped file's path, so a dropped file is copied to a private
  temporary folder (only your user can read it, outside the repo), scrubbed, and deleted as
  soon as scrubbing finishes or fails; leftovers from a crash are deleted on the next start.
  Uploads are limited to 200 MB; use the picker for larger files (it reads them in place).
- The page only ever receives redacted copies from `data/scrubbed/`, never an original.
  Logs list file statuses only.

## How it stays safe

- Originals are never modified or moved; nothing is written unless verification passes.
- Matches are removed from the PDF (text, and pixels of images underneath), not just covered.
- Links, annotations, form fields, metadata, outline and attachments are stripped.
- The output is re-opened and checked by an independent normalized matcher; any leftover
  identifier means `FAILED ... leak` and no file. Add `--explain` to see where each leftover
  is, as a shape-only mask (`phone via normalized check: "Xxx [000–000–0000] xx"`).
  Number-only values (phones, numeric IDs) don't count when they sit inside a longer
  number, and any punctuation between their digit groups matches (`–`, `/`, `.`). OCR'd pages are rendered again and
  re-OCR'd, and that check also tolerates look-alike characters (`0`/`O`, `1`/`l`/`I`) and
  one-character misreads.
- Page images for OCR stay in memory; nothing is written to disk.
- Identifiers in a file name are masked in the output name.

### Architecture

```mermaid
flowchart LR
    subgraph USER["You"]
        ID["identity.yaml<br/>(typed by you)"]
        REQ["&quot;scrub ~/lab.pdf&quot;"]
    end

    subgraph LLM["Claude Code (LLM)"]
        RULES["AGENTS.md rules"]
        SKILL["Skill: scrub-pdf"]
        READ["Read scrubbed copy<br/>and answer"]
    end

    HOOK{{"guard_private.py hook<br/>blocks raw files,<br/>identity files,<br/>PDFs outside data/scrubbed"}}

    subgraph LOCAL["Your Mac (plain Python, no LLM)"]
        SCRUB["scrub"]
        MATCH["Match variants<br/>+ checksum detectors<br/>(+ on-device OCR)"]
        REDACT["Delete text + pixels,<br/>redraw masks,<br/>strip metadata"]
        VERIFY{"Independent<br/>verify"}
        OUT[("data/scrubbed/lab.pdf")]
        FAIL["FAILED: leak<br/>nothing written"]
        WEB["Web app<br/>(scrub serve)"]
    end

    REQ --> RULES --> SKILL
    SKILL -- "path passed unread" --> HOOK
    HOOK -- "allowed: scrub &lt;path&gt;" --> SCRUB
    ID --> SCRUB
    WEB --> SCRUB
    SCRUB --> MATCH --> REDACT --> VERIFY
    VERIFY -- "clean" --> OUT
    VERIFY -- "leftover" --> FAIL
    OUT --> READ

    classDef input fill:#e9d5ff,stroke:#7c3aed
    classDef safe fill:#bbf7d0,stroke:#15803d
    classDef refused fill:#fecaca,stroke:#b91c1c
    class ID,REQ input
    class OUT,READ safe
    class FAIL,HOOK refused
```

Purple: your inputs. Green: safe to share. Red: blocked or refused, nothing written.

## Limits

- OCR is macOS only. Elsewhere, scanned pages are refused (`needs_ocr`).
- OCR misses handwriting, stamps, and very poor or skewed scans; an identifier OCR cannot
  read cannot be redacted (or flagged).
- On text pages, text drawn inside images is only redacted where the page has a text layer
  for it, unless you use `--ocr force`.
- Only what's in your identity file, plus the built-in detectors above, is redacted. Other numbers, and other people's
  emails, phones and addresses, are left as they are. Skim the output before sharing it
  more widely.
- Masks keep length and capitalization, so they leak word shape.

## Tests

```sh
.venv/bin/pytest -q
```

Also: `scrub fetch-drive-folder URL` downloads a publicly shared Drive folder into
`data/incoming/`.
