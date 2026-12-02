---
name: minimize-pdf
description: Use when the user wants to share a document with a person (landlord, lender, employer, agency) and show only what that reader needs ("proof of income for my landlord", "only the payroll lines", "hide everything except X", "share the minimum"). Works on a copy that `scrub` already redacted: you read it, choose which lines the reader needs, and `scrub minimize` masks all the others.
---

# Show only what's needed

`scrub` hides who you are. This skill hides *everything the reader doesn't need*. You (the
LLM) make the judgment call; `scrub minimize` applies it deterministically and re-checks
the result. You only ever see the **already scrubbed** copy in `data/scrubbed/`, never the
original.

## Steps

1. **Need.** Get from the user (a) who the reader is and (b) what they need to see, in
   plain words ("landlord, proof of income"). If vague, ask one short question. Never ask
   for personal values.
2. **Scrub first.** The file must be an `OK` copy in `data/scrubbed/`. If the user only has
   the original, run the `scrub-pdf` skill first (pass the path unread). Never open the
   original or `data/incoming/`.
3. **List the lines:** `.venv/bin/scrub minimize data/scrubbed/<name>.pdf --list`
   prints `<page>.<line><TAB><text>`. This is the scrubbed text; read it.
   If it says `FAILED`, relay that; nothing else can be done.
4. **Choose what to keep.** Keep the smallest set that lets the reader do their job:
   - lines that *are* the evidence (e.g. every payroll deposit);
   - what makes them readable: title, column headings, statement period, and the totals or
     balances only if the reader needs them;
   - when unsure whether a line is needed, mask it. Over-masking is recoverable;
     over-sharing is not.
   Each line is all-or-nothing, so a line mixing needed and unneeded information is masked
   unless the needed part can't be separated, in which case say so to the user.
5. **Apply:** `.venv/bin/scrub minimize data/scrubbed/<name>.pdf --keep 1.1-3,1.9,2.*`
   Ids: `1.3` one line, `1.3-7` a range on page 1, `2.*` a whole page; comma separated or
   repeat `--keep`. Everything not listed is masked in the same shape (letters `X`/`x`,
   digits `0`). Output: `data/scrubbed/minimized/<name>.pdf`.
   - `FAILED (images ...)`: the page has images whose text can't be minimized. Tell the
     user, and re-run with `--drop-images` only if they agree to lose the images.
   - `FAILED (bad_keep ...)`: fix the ids using `--list`.
6. **Show your work.** Tell the user in one short list what you kept and why, and what you
   masked as a category (e.g. "kept 4 payroll deposits; masked 31 other transactions"). Open
   `data/scrubbed/minimized/<name>.pdf` with Read to confirm it looks right, then point them
   at that file.

## Say plainly
- The choice of lines is an LLM judgment: have the user look at the minimized copy before
  sending it. It is only a *minimum-disclosure* aid, not a guarantee of what a reader can
  infer (for example, kept totals can imply masked lines).
- It starts from a scrubbed copy, so everything `scrub` can't catch (see AGENTS.md "Known
  limits") still applies.
- The deterministic part fails closed: the output is re-opened and any unmasked word that
  isn't in a kept line fails the run (nothing is written).
