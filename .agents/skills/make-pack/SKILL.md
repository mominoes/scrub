---
name: make-pack
description: Use when the user wants scrub to handle a kind of document it has no template for ("make a scrub pack for an Ontario rental lease", "set up scrub for my immigration form / insurance claim / car loan"). Given only the document TYPE, writes an extra identity template (identity-<type>.example.yaml) with the sections that document usually needs, then has the user fill it in themselves.
---

# Make a scrub pack for a document type

A "pack" here is an extra identity template. You only ever learn the document **type**
the user typed. You never see their document or their values.

## Rules
- Never read, open or ask about the user's real document, `identity.yaml`, or any filled-in
  `identity-<type>.yaml` (the hook blocks them). If the user pastes document text or
  personal details, do not repeat or store them; remind them to type values in their editor.
- Web searches may name the document type only ("Ontario standard lease personal
  information fields"), never a personal value.

## Steps
1. **Research** (optional, search the type only): what personal details does this document
   usually hold (who is named, addresses, bank/payment info, reference numbers, plates,
   emergency contacts) and what is needed to *understand* it (amounts, dates, clause text,
   test values), which must stay readable.
2. **Write the template** `identity-<slug>.example.yaml` in the repo root (slug like
   `lease-on`). Same keys as `identity.example.yaml`; leave the user's own name, DOB, phone
   and email to their main `identity.yaml`. Use only what the document needs:
   - `people:` other people named on it (landlord, co-tenant, emergency contact);
   - `addresses:`, `phones:`, `emails:` for those other parties or places;
   - `ids:` one `{label: ..., value: ""}` row per reference number, with a descriptive
     label (`parking_spot`, `policy_no`, `licence_plate`);
   - `extra_terms:` employer, company names, anything else.
   Add short comments saying what to type and "every spelling that appears". Add a final
   comment block "Deliberately NOT hidden: ..." listing what stays readable.
3. **Hand over**: show the user the template path. Tell them to run
   `cp identity-<slug>.example.yaml identity-<slug>.yaml`, fill it in with their own editor,
   and scrub with both files:
   `scrub <file> --identity identity.yaml --identity identity-<slug>.yaml`.

## Say plainly
The template has not been tested against a real document, and a person or number the user
leaves out of the file is not hidden. The always-on
detectors (cards, SIN, Ontario health card, bank accounts) still apply. After scrubbing, use
the `scrub-pdf` skill and have the user skim the copy.
