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
are generated automatically. Email, phone, postal code and 8+ digit numbers are also caught
by built-in detectors.

## Use

```sh
.venv/bin/scrub ~/Downloads/statement.pdf     # -> data/scrubbed/statement.pdf
.venv/bin/scrub ~/Documents/taxes/            # folders are walked; layout is mirrored
.venv/bin/scrub                               # no args: everything in data/incoming/
```

Or just ask Claude Code: "scrub `<drag a PDF in>`". The `scrub-pdf` skill runs the command
without opening the file, then reads the redacted copy.

Handing over files safely: drag the file into the terminal (pastes its path), type the path,
or drop it in `data/incoming/`. Do **not** `@`-mention or attach a PDF in chat; that sends its
contents to the model.

## How it stays safe

- Originals are never modified or moved; nothing is written unless verification passes.
- Matches are removed from the PDF (text, and pixels of images underneath), not just covered.
- Links, annotations, form fields, metadata, outline and attachments are stripped.
- The output is re-opened and checked by an independent normalized matcher; any leftover
  identifier means `FAILED ... leak` and no file.
- Identifiers in a file name are masked in the output name.

## Limits

- Scanned PDFs (no text layer) are refused (`needs_ocr`); OCR is not built in yet.
- Text drawn inside images is only redacted where the page has a text layer for it.
- Only what's in your identity file or the built-in detectors is redacted. Skim the output
  before sharing it more widely.
- Masks keep length and capitalization, so they leak word shape.

## Tests

```sh
.venv/bin/pytest -q
```

Also: `scrub fetch-drive-folder URL` downloads a publicly shared Drive folder into
`data/incoming/`.
