# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A single-file, interactive Python CLI (`add_accessibility_cover.py`) that prepends a branded ADA Title II accessibility cover page to every PDF in a folder tree. It is run by hand against WordPress uploads folders (often under `~/Local Sites/<site>/app/public/wp-content/uploads`), so real paths frequently contain spaces.

## Running

```bash
python3 add_accessibility_cover.py
```

- Dependencies are auto-installed on first run by `_ensure_deps()` (the `REQUIRED_PACKAGES` dict). Add any new third-party import there, or it will fail on machines that don't already have it. `cryptography` must stay there: pypdf needs it to open AES-encrypted PDFs.
- Several Python interpreters exist on the dev machine (`python` is aliased to `/usr/bin/python3`, which has a different package set than `python3`). When a library error only reproduces for the user, check which interpreter they ran.
- There is no test suite, linter, or build step. `python3 -m py_compile add_accessibility_cover.py` is the syntax check.

### Testing without the interactive menu

`main()` runs only under `__main__`, so the module can be imported and its per-file functions called directly. Always work on copies in a scratch folder, because non-dry runs overwrite PDFs in place:

```python
import importlib.util
spec = importlib.util.spec_from_file_location("m", "add_accessibility_cover.py")
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
cfg = {"org_name": "Test", "contact_name": "", "contact_email": "", "contact_phone": "",
       "mailing_address": "", "online_request_url": "", "logo_url": "", "logo_color": "",
       "header_color": "#000000", "text_color": "#000000"}
m.process_one(pdf_path, root, cfg, None, dry_run=True)   # also sync_one / replace_one
m.normalize_path_input("/Users/me/Local\\ Sites/site")
```

## Architecture

Everything lives in `add_accessibility_cover.py`, in ordered sections: dependency bootstrap → imports/constants → `config.md` loader → logo loading/SVG rendering → cover builder → per-file processors → batch runners → rich UI/summary → `main()` menu loop.

**Settings flow:** `main()` builds a hard-coded default `cfg` dict, then `load_config_template()` merges values from `config.md` next to the script, mapping human labels through `CONFIG_FIELD_MAP`. Blank values omit an optional field from the cover, but the fields in `TEMPLATE_KEEP_DEFAULT` keep their defaults. The Configure menu edits the same dict at runtime. `config.md` is tracked in git and holds the current client's real contact details, so edits to it change what gets printed on covers.

**Cover generation:** `build_cover_page()` draws one letter-size page with reportlab and returns it as a `PdfReader`. The logo comes from `load_logo_bytes()`: it tries the configured URL first, then a local `logo.svg` (gitignored), and otherwise uses no logo. `svg_to_drawing()` optionally recolors every shape to `logo_color`. An empty `logo_color` means keep the SVG's own colors (the "full color" option).

**Four processing modes, each a `*_one()` per-file function plus a `run_*_processing()` batch runner** (batches of `BATCH_SIZE`, with a rich progress bar):
- **Dry/Full Run** (`process_one`, menu 1/2): archive the original to `_old_pdfs/`, then rewrite the file in place as cover + original pages.
- **Replace Covers** (`replace_one`, menu 4): rebuild from the archived originals in `_old_pdfs/`, so covers never stack.
- **Scan & Sync** (`sync_one`, menu 6): idempotent. Adds a cover when one is missing. When a cover exists, it rebuilds from the archive, or, when there's no archive, strips page 1 and archives the remainder first.
- **Undo Covers** (`undo_one`, menu 7): if a file has a cover and an archived original, it moves the archive back with `os.replace`, which gives a byte-identical original and empties `_old_pdfs/`. With a cover but no archive, it strips page 1. With an archive but no cover, it skips the file as a conflict and never overwrites it. `find_ancestor_archive()` warns when the chosen folder is below the folder that holds `_old_pdfs/`.

**Cover detection** (needed for idempotency): `pdf_has_cover()` checks the `COVER_MARKER_KEY` metadata key, then the invisible `COVER_MARKER_TEXT` on page 1. `pdf_has_legacy_cover()` recognizes covers made before markers existed by matching the fixed phrases in `COVER_FOOTER_SIGNATURE` / `COVER_TEXT_SIGNATURES`. If you change the wording that `build_cover_page()` writes, keep these constants in sync, or old covers will be stacked on.

**Output folders** are created inside the target root and mirror its subfolder structure. They're listed in `SKIP_DIRS`, so they're never rescanned:
- `_old_pdfs/`: archived originals.
- `_encrypted_pdfs/`: only PDFs that truly need a password. `needs_password()` tries an empty password first, so owner-password-only PDFs get covered and are written out unencrypted.
- `_failed_pdfs/`: unreadable files. This is usually corrupt source data, such as truncated downloads or non-PDF files named `.pdf`, not a script bug.

Logs (`accessibility_log*.txt`, `replace_covers_log.txt`, `scan_sync_log.txt`, `undo_covers_log.txt`) are also written into the target root.

**Path input:** `normalize_path_input()` accepts plain paths with spaces, Finder-escaped (`\ `), quoted, `file://` and `%20` forms. It returns the first interpretation that exists on disk. Route any new path prompts through it.
