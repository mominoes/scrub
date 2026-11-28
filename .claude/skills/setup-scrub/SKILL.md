---
name: setup-scrub
description: Use right after cloning this repo, or when the user says "set this up", "get started", "install", or when `scrub` is missing or fails with command not found / ModuleNotFoundError, or when the identity file does not exist yet. Installs dependencies and gets the user to create their identity file themselves.
---

# Set up scrub

1. Create the environment and install (run these yourself):
   - `python3 -m venv .venv`
   - `.venv/bin/pip install -e '.[dev]'`
2. Verify: `.venv/bin/scrub --help` and `.venv/bin/pytest -q`. Then check OCR (used for
   scanned PDFs; macOS only, installed by step 1 via `ocrmac`):
   `.venv/bin/python -c "from scrub import ocr; print('OCR ok' if ocr.self_test() else 'OCR unavailable')"`
   It reads a tiny synthetic image in memory. If it prints `OCR unavailable` on macOS, run
   `.venv/bin/pip install ocrmac` and check again. On other platforms, tell the user scanned
   PDFs are not supported (text PDFs still work).
3. Identity file. Tell the user to run `cp identity.example.yaml identity.yaml` and edit
   `identity.yaml` in their own editor (names, DOB, addresses, phones, emails, account
   numbers, extra terms). Do not read, create, or fill it in, and do not ask for the values
   in chat. Wait for them to say it's done.
4. Explain handing over files: drag a PDF into the terminal (pastes its path), type the
   path, or drop it in `data/incoming/` and say so. Never `@`-mention or attach a PDF.
5. Next: use the `scrub-pdf` skill.
