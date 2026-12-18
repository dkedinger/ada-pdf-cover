# ADA PDF Cover

Adds a branded accessibility cover page to every PDF in a folder tree, helping organizations meet ADA Title II compliance for archived public documents.

## Features

- Interactive menu with dry-run preview before committing changes
- Batch processing with live progress bar
- Configurable header and text colors (hex)
- Logo support: provide a URL, place `logo.svg` next to the script, or omit entirely
- Archives originals to `_old_pdfs/` preserving subfolder structure
- Separates password-protected PDFs to `_encrypted_pdfs/` (encrypted PDFs that open without a password, e.g. print/copy restrictions only, get a cover like any other PDF)
- Copies unreadable/error PDFs to `_failed_pdfs/`
- Replace mode to update cover pages on already-processed PDFs
- Undo mode to remove covers: restores the exact originals from `_old_pdfs/`, or strips the cover page when no original was archived

## Requirements

- Python 3.9+
- Dependencies are auto-installed on first run:
  - `pypdf`
  - `reportlab`
  - `svglib`
  - `rich`
  - `requests`
  - `lxml`

## Usage

```bash
python add_accessibility_cover.py
```

1. Enter the path to the folder containing PDFs
2. Provide contact details for the cover page
3. Choose **Dry Run** to preview, then **Full Run** to apply

### Undoing covers

Choose **Undo Covers** from the menu. It previews first, then on confirmation:

- moves each archived original from `_old_pdfs/` back over the covered file (an exact copy of the original);
- removes page 1 from covered files that have no archived original (the remaining pages are unchanged, but the file isn't byte-identical to the original);
- skips files that have an archived original but no cover, since they may have been replaced since.

Run it from the same top folder the cover run used, because archived originals are stored relative to it. The script warns if a parent folder holds the `_old_pdfs/` archive. Results are logged to `undo_covers_log.txt`.

### Logo

Place a `logo.svg` file next to the script to include your organisation's logo on the cover page. Alternatively, provide a URL to an SVG in the Configure menu. If neither is available, the cover page is generated without a logo.

### Colors

Use the Configure menu to set custom header banner and body text colors via hex codes (e.g. `#043659`).

## License

See [LICENSE](LICENSE) for details.
