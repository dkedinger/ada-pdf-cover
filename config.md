# Accessibility Cover Page — Configuration

Fill in the value after each colon, then save this file as `config.md` next to
`add_accessibility_cover.py`. The script loads these values automatically on
startup, so you won't have to type them into the menu each run.

How it works:
- Edit only the text **after** the colon on each `- Field:` line.
- Leave an optional field blank to omit it from the cover page.
- Organization Name, Header Color, and Text Color fall back to built-in
  defaults if you leave them blank.
- You can still change anything later from the **Configure** menu.
- Lines starting with `#` or `>` are notes and are ignored by the loader.

## Organization & Contact

- Organization Name: Louisiana Office of Student Financial Assistance
- Contact Name / Department: Louisiana Board of Regents Communications
- Contact Email: communications@laregents.edu
- Contact Phone: (225) 342-4253
- Online Request URL: https://www.laregents.edu/web-accessibility-statement/

> Mailing Address: use a single ` | ` (space-pipe-space) to separate each line,
> e.g.  123 Main Street | Suite 100 | Springfield, ST 00000
- Mailing Address: P.O. Box 3677, Baton Rouge, LA 70821-3677

## Branding

> Logo URL: leave blank to use a local `logo.svg` placed next to the script.
- Logo URL:

> Full Color Logo: "yes" keeps the SVG's native colors (no recolor).
> "no" tints the logo to the single Logo Color below.
- Full Color Logo: yes

> Logo Color: only used when Full Color Logo is "no". Hex value, e.g. #FFFFFF
- Logo Color:

- Header Color: #0E4C8F
- Text Color: #00395e
