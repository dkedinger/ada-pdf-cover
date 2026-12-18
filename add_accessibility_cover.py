#!/usr/bin/env python3
from __future__ import annotations
"""
add_accessibility_cover.py
──────────────────────────────────────────────────────────────────────────────
Adds a branded accessibility cover page to every PDF in a folder tree.

• Auto-installs all required dependencies on first run
• Pre-fills settings from config.md (if present alongside the script)
• Interactive menu — configure, dry-run, then commit
• Batch processing with live progress bar + per-batch status
• Embeds the logo (reads logo.svg alongside the script,
  falls back to downloading from url if provided, or continues without logo if neither is available)
• Originals archived to  _old_pdfs/    (same subfolder structure)
• Password-protected PDFs copied to  _encrypted_pdfs/
  (encrypted PDFs that open without a password are covered normally)
• Unreadable / error PDFs copied to  _failed_pdfs/
• Undo Covers restores originals from _old_pdfs/ (or strips the cover page)
──────────────────────────────────────────────────────────────────────────────

Copyright (C) 2026  Daniel Kedinger

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""

# ═══════════════════════════════════════════════════════════════════════════════
# STEP 0 — Auto-install missing dependencies
# ═══════════════════════════════════════════════════════════════════════════════

import importlib.util, subprocess, sys

REQUIRED_PACKAGES = {
    "pypdf":     "pypdf",
    "reportlab": "reportlab",
    "svglib":    "svglib",
    "rich":      "rich",
    "requests":  "requests",
    "lxml":      "lxml",
    # pypdf needs this to open AES-encrypted PDFs (otherwise it raises
    # "cryptography>=3.1 is required for AES algorithm" on open).
    "cryptography": "cryptography",
}

def _ensure_deps():
    missing = [
        pip for mod, pip in REQUIRED_PACKAGES.items()
        if importlib.util.find_spec(mod) is None
    ]
    if not missing:
        return
    print(f"\n📦  Installing: {', '.join(missing)}")
    subprocess.check_call(
        [sys.executable, "-m", "pip", "install", "--quiet", *missing],
        stdout=subprocess.DEVNULL,
    )
    print("✅  Done — continuing.\n")

_ensure_deps()

# ═══════════════════════════════════════════════════════════════════════════════
# STEP 1 — Imports
# ═══════════════════════════════════════════════════════════════════════════════

import io, os, re, shlex, shutil, time, textwrap
from pathlib import Path
from urllib.parse import unquote, urlparse

import requests
import lxml.etree as ET
from svglib.svglib import SvgRenderer
from reportlab.graphics import renderPDF
from reportlab.lib.pagesizes import letter
from reportlab.lib.units import inch
from reportlab.pdfgen import canvas as rl_canvas
from pypdf import PdfReader, PdfWriter, PasswordType
from pypdf.errors import PdfReadError

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.prompt import Prompt, Confirm
from rich.progress import (
    Progress, SpinnerColumn, BarColumn,
    TextColumn, TimeElapsedColumn, MofNCompleteColumn,
)
from rich.text import Text
from rich import box
from rich.rule import Rule

# ═══════════════════════════════════════════════════════════════════════════════
# CONSTANTS
# ═══════════════════════════════════════════════════════════════════════════════

DEFAULT_HEADER_COLOR = "#000000"
DEFAULT_TEXT_COLOR   = "#000000"
DEFAULT_LOGO_COLOR   = "#FFFFFF"   # blank string = keep SVG's native colors
WHITE      = (1.0, 1.0, 1.0)
LIGHT_BG   = (0.95, 0.97, 0.99)


def normalize_path_input(raw: str) -> str:
    """Turn whatever the user typed/pasted/dragged into a filesystem path.

    Accepts, for example:
      /Users/me/Local Sites/site            (plain, unescaped spaces)
      /Users/me/Local\\ Sites/site           (Finder drag-and-drop / shell escaped)
      "/Users/me/Local Sites/site"          (quoted)
      file:///Users/me/Local%20Sites/site   (file URL, percent-encoded)
      /Users/me/Local%20Sites/site          (percent-encoded path)

    The first candidate that exists on disk wins; if none exist, the most
    "cleaned" interpretation is returned so the error message is readable.
    """
    raw = raw.strip()
    if not raw:
        return raw

    if raw.lower().startswith("file://"):
        return unquote(urlparse(raw).path)

    candidates = []
    # Literal text (minus one pair of wrapping quotes). Spaces kept as-is.
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
        candidates.append(raw[1:-1])
    candidates.append(raw)

    # Shell-unescaped form: handles "Local\\ Sites" and partial quoting.
    try:
        tokens = shlex.split(raw, posix=True)
        if tokens:
            candidates.append(" ".join(tokens))
    except ValueError:  # e.g. an unmatched apostrophe in a folder name
        pass

    # Percent-encoded spaces etc. (%20)
    candidates += [unquote(c) for c in list(candidates) if "%" in c]

    for c in candidates:
        if Path(c).expanduser().exists():
            return c
    return candidates[-1]


def hex_to_rgb(hex_str: str) -> tuple:
    """Convert '#RRGGBB' or 'RRGGBB' to an (r, g, b) tuple with 0-1 floats."""
    h = hex_str.lstrip("#")
    if len(h) != 6:
        raise ValueError(f"Invalid hex color: {hex_str}")
    return (int(h[0:2], 16) / 255, int(h[2:4], 16) / 255, int(h[4:6], 16) / 255)

ARCHIVE_DIR   = "_old_pdfs"
ENCRYPTED_DIR = "_encrypted_pdfs"
FAILED_DIR    = "_failed_pdfs"
BATCH_SIZE    = 50

# Markers stamped onto every cover the tool creates, so a later scan can tell
# which PDFs already carry one. Two independent signals for robustness:
#   • document metadata key (fast, checked first)
#   • an invisible text string on the cover page (survives metadata stripping)
COVER_MARKER_KEY   = "/ADAAccessibilityCover"
COVER_MARKER_VALUE = "1"
COVER_MARKER_TEXT  = "ADA-ACCESSIBILITY-COVER-PAGE-V1"

# Fixed phrases build_cover_page writes onto every cover, regardless of config.
# Used to recognise covers created before the hidden marker existed.
COVER_FOOTER_SIGNATURE = "This accessibility notice was added automatically"
COVER_TEXT_SIGNATURES  = (
    "Alternative Format Available Upon Request",   # banner subtitle
    "About This Document",                         # first section heading
    "Request an Accessible Format",                # contact section heading
)

LOCAL_LOGO_NAME   = "logo.svg"
CONFIG_TEMPLATE_NAME = "config.md"

console = Console()

# ═══════════════════════════════════════════════════════════════════════════════
# CONFIG TEMPLATE LOADER
# ═══════════════════════════════════════════════════════════════════════════════

# Maps the human labels in config.md (lower-cased) to internal cfg keys.
CONFIG_FIELD_MAP = {
    "organization name":          "org_name",
    "organisation name":          "org_name",
    "contact name / department":  "contact_name",
    "contact name":               "contact_name",
    "contact email":              "contact_email",
    "contact phone":              "contact_phone",
    "mailing address":            "mailing_address",
    "online request url":         "online_request_url",
    "logo url":                   "logo_url",
    "logo color":                 "logo_color",
    "header color":               "header_color",
    "text color":                 "text_color",
}

# Fields that must always have a value — a blank in the template keeps the
# built-in default instead of wiping it. Everything else may be blanked to omit.
TEMPLATE_KEEP_DEFAULT = {"org_name", "header_color", "text_color"}


def load_config_template(cfg: dict) -> bool:
    """
    If config.md exists next to the script, parse its 'Field: value' lines and
    merge them into cfg (in place). Markdown bullets/bold and '#'/'>' lines are
    ignored. Returns True if the template was found and applied.
    """
    path = Path(__file__).parent / CONFIG_TEMPLATE_NAME
    if not path.exists():
        return False

    full_color = None      # tri-state: None = not specified in template
    applied    = 0
    try:
        raw_text = path.read_text(encoding="utf-8")
    except Exception as exc:
        console.print(f"  [yellow]⚠ Could not read {path.name}: {exc}[/yellow]")
        return False

    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith(">"):
            continue
        # Strip a leading markdown bullet and any bold markers.
        line = line.lstrip("-*").strip().replace("**", "")
        if ":" not in line:
            continue
        label, value = line.split(":", 1)   # only the first colon separates
        label = label.strip().lower()
        value = value.strip()

        if label in ("full color logo", "full-color logo", "use full color logo"):
            if value:
                full_color = value.lower() in ("yes", "true", "y", "1", "on")
            continue

        key = CONFIG_FIELD_MAP.get(label)
        if key is None:
            continue
        if key in TEMPLATE_KEEP_DEFAULT and not value:
            continue                         # leave the default in place
        cfg[key] = value
        applied += 1

    # An explicit full-color choice wins over the Logo Color field.
    if full_color is True:
        cfg["logo_color"] = ""
    elif full_color is False and not cfg.get("logo_color"):
        cfg["logo_color"] = DEFAULT_LOGO_COLOR

    if applied or full_color is not None:
        console.print(
            f"  [dim green]✓ Loaded configuration from {path.name}[/dim green]"
        )
        return True
    return False

# ═══════════════════════════════════════════════════════════════════════════════
# LOGO HELPERS
# ═══════════════════════════════════════════════════════════════════════════════

def load_logo_bytes(logo_url: str) -> bytes | None:
    """
    If logo_url is provided, download from the URL.
    Otherwise look for logo.svg next to the script.
    If neither is available, return None (no logo).
    """
    script_dir = Path(__file__).parent

    # 1. If a URL was provided, download it
    if logo_url:
        try:
            console.print(f"  [dim]Downloading logo → {logo_url}[/dim]")
            r = requests.get(logo_url, timeout=12)
            r.raise_for_status()
            console.print("  [dim green]✓ Logo downloaded.[/dim green]")
            return r.content
        except Exception as exc:
            console.print(
                f"  [yellow]⚠ Logo download failed ({exc}).[/yellow]"
            )
            # Fall through to local file check

    # 2. Look for logo.svg next to the script
    local = script_dir / LOCAL_LOGO_NAME
    if local.exists():
        console.print(f"  [dim]Logo loaded from {local.name}[/dim]")
        return local.read_bytes()

    if logo_url:
        console.print("  [yellow]⚠ No local logo.svg fallback — continuing without logo.[/yellow]")
    else:
        console.print("  [dim]No logo URL set and no logo.svg found — continuing without logo.[/dim]")
    return None


def _local_tag(el) -> str:
    """Return element's local tag name, or '' for comments / PIs / non-elements."""
    tag = el.tag
    if not isinstance(tag, str):
        return ""
    return tag.split("}", 1)[-1] if "}" in tag else tag


def svg_to_drawing(svg_bytes: bytes, max_w: float, max_h: float,
                   fill_color: str | None = None):
    """
    Parse SVG → scaled reportlab Drawing, or None on failure.
    If fill_color is given (e.g. 'white' or '#FFFFFF'), all shape elements are
    recoloured before rendering — useful for placing dark logos on coloured
    backgrounds. Pass None / empty string to keep the SVG's native colours.
    """
    try:
        tree = ET.fromstring(svg_bytes)

        if fill_color:
            # <style> CSS rules win over the fill="..." attribute we set below,
            # so strip them before recoloring.
            for el in list(tree.iter()):
                if _local_tag(el) == "style":
                    parent = el.getparent()
                    if parent is not None:
                        parent.remove(el)

            SHAPE_TAGS = {"path", "polygon", "polyline", "rect",
                          "circle", "ellipse", "line", "g"}
            for el in tree.iter():
                if _local_tag(el) not in SHAPE_TAGS:
                    continue
                el.set("fill", fill_color)
                el.attrib.pop("stroke", None)
                el.attrib.pop("class", None)
                # Inline style also outranks the fill attribute — drop any
                # fill/stroke declarations from it.
                if "style" in el.attrib:
                    style = re.sub(r"(?i)\b(fill|stroke)\s*:\s*[^;]+;?",
                                   "", el.attrib["style"])
                    style = style.strip().strip(";").strip()
                    if style:
                        el.set("style", style)
                    else:
                        el.attrib.pop("style", None)

        renderer = SvgRenderer("")
        drawing  = renderer.render(tree)
        if drawing is None or drawing.width == 0 or drawing.height == 0:
            return None
        scale = min(max_w / drawing.width, max_h / drawing.height)
        drawing.width  *= scale
        drawing.height *= scale
        drawing.transform = (scale, 0, 0, scale, 0, 0)
        return drawing
    except Exception as exc:
        console.print(f"  [yellow]⚠ Logo render failed: {exc}[/yellow]")
        return None


# ═══════════════════════════════════════════════════════════════════════════════
# COVER-PAGE BUILDER
# ═══════════════════════════════════════════════════════════════════════════════

def build_cover_page(cfg: dict, logo_bytes, filename: str = "") -> PdfReader:
    buf  = io.BytesIO()
    W, H = letter          # 612 × 792 pt
    c    = rl_canvas.Canvas(buf, pagesize=letter)

    header_rgb = hex_to_rgb(cfg["header_color"])
    text_rgb   = hex_to_rgb(cfg["text_color"])

    margin_l = 0.75 * inch
    margin_r = W - 0.75 * inch
    text_w   = margin_r - margin_l

    # ── White background ──────────────────────────────────────────────────────
    c.setFillColorRGB(*WHITE)
    c.rect(0, 0, W, H, stroke=0, fill=1)

    # ── Header banner ─────────────────────────────────────────────────────────
    banner_h = 100
    c.setFillColorRGB(*header_rgb)
    c.rect(0, H - banner_h, W, banner_h, stroke=0, fill=1)

    # Logo — recoloured per cfg["logo_color"] (blank = keep native colors)
    if logo_bytes:
        drawing = svg_to_drawing(
            logo_bytes, 200, 70,
            fill_color=(cfg.get("logo_color") or None),
        )
        if drawing:
            lx = W - margin_l - drawing.width
            ly = H - banner_h + (banner_h - drawing.height) / 2
            renderPDF.draw(drawing, c, lx, ly)

    # Banner text (left side)
    c.setFillColorRGB(*WHITE)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(margin_l, H - 28, cfg["org_name"].upper())
    c.setFont("Helvetica-Bold", 22)
    c.drawString(margin_l, H - 58, "Accessibility Notice")
    c.setFont("Helvetica", 8.5)
    c.drawString(margin_l, H - 78,
                 "Archived Document  —  Alternative Format Available Upon Request")

    # ── Body helpers ──────────────────────────────────────────────────────────
    def wrap_text(text, x, y, font, size, leading=0):
        c.setFillColorRGB(*text_rgb)
        c.setFont(font, size)
        if not leading:
            leading = size + 5
        char_w = size * 0.52
        for line in textwrap.wrap(text, width=max(1, int(text_w / char_w))):
            c.drawString(x, y, line)
            y -= leading
        return y

    def section_head(label, y):
        """Section heading: top padding, bold label, small bottom gap — no lines."""
        y -= 18                          # space ABOVE heading
        c.setFillColorRGB(*text_rgb)
        c.setFont("Helvetica-Bold", 13)
        c.drawString(margin_l, y, label)
        return y - 10                   # tight gap BELOW heading

    # ── Filename ──────────────────────────────────────────────────────────────
    y = H - banner_h - 22
    if filename:
        display = filename
        if len(display) > 80:
            display = display[:77] + "..."
        c.setFillColorRGB(*text_rgb)
        c.setFont("Helvetica-Bold", 10)
        label = "Filename: "
        c.drawString(margin_l, y, label)
        label_w = c.stringWidth(label, "Helvetica-Bold", 10)
        c.setFont("Helvetica", 10)
        c.drawString(margin_l + label_w, y, display)
        y -= 8

    # ── Section 1: About ──────────────────────────────────────────────────────
    y = section_head("About This Document", y)
    y -= 6                              # extra spacing after heading

    y = wrap_text(
        "This document is part of an archived public record library. We are committed "
        "to making all information accessible to everyone, including people with "
        "disabilities. Some archived documents may not fully conform to current Web "
        "Content Accessibility Guidelines (WCAG 2.1 Level AA) or applicable ADA "
        "Title II requirements.",
        margin_l, y, "Helvetica", 10, leading=16,
    )
    y -= 10

    y = wrap_text(
        "We are actively reviewing and remediating our document library. If you "
        "encounter any barriers accessing this content, please contact us using the "
        "information below and we will provide the information in an alternative "
        "accessible format as promptly as possible.",
        margin_l, y, "Helvetica", 10, leading=16,
    )

    # ── Section 2: Contact ────────────────────────────────────────────────────
    # Each row is included only if its underlying field is filled.
    rows = []
    if cfg.get("contact_name", "").strip():
        rows.append(("Contact", cfg["contact_name"].strip()))
    if cfg.get("contact_email", "").strip():
        rows.append(("Email", cfg["contact_email"].strip()))
    if cfg.get("contact_phone", "").strip():
        rows.append(("Phone", cfg["contact_phone"].strip()))
    if cfg.get("mailing_address", "").strip():
        addr_lines = [
            ln.strip() for ln in cfg["mailing_address"].split("|") if ln.strip()
        ]
        if addr_lines:
            rows.append(("Mailing Address", addr_lines))
    if cfg.get("online_request_url", "").strip():
        rows.append(("Online Request", cfg["online_request_url"].strip()))
    if cfg.get("contact_phone", "").strip():
        rows.append(("TTY / TDD", "Please use your preferred relay service"))

    if rows:
        y = section_head("Request an Accessible Format", y)

        row_h  = 22
        line_h = 14
        pad    = 14

        def _row_height(val):
            return row_h + line_h * (len(val) - 1) if isinstance(val, list) else row_h

        box_h = sum(_row_height(v) for _, v in rows) + pad * 2
        box_y = y - box_h

        c.setFillColorRGB(*LIGHT_BG)
        c.roundRect(margin_l, box_y, text_w, box_h, radius=6, stroke=0, fill=1)

        # Thin left accent bar
        c.setFillColorRGB(*header_rgb)
        c.rect(margin_l, box_y, 3, box_h, stroke=0, fill=1)

        value_x = margin_l + 130
        cy = y - pad - 8
        for label, val in rows:
            c.setFont("Helvetica-Bold", 10)
            c.setFillColorRGB(*text_rgb)
            c.drawString(margin_l + 14, cy, f"{label}:")
            c.setFont("Helvetica", 10)
            if isinstance(val, list):
                line_y = cy
                for line in val:
                    c.drawString(value_x, line_y, line)
                    line_y -= line_h
                cy -= row_h + line_h * (len(val) - 1)
            else:
                c.drawString(value_x, cy, val)
                cy -= row_h

        y = box_y - 10

    # ── Footer note ───────────────────────────────────────────────────────────
    c.setFont("Helvetica", 7.5)
    c.setFillColorRGB(0.5, 0.5, 0.5)
    c.drawCentredString(
        W / 2, 36,
        "This accessibility notice was added automatically. "
        "The original archived document begins on the following page.",
    )

    # ── Hidden detection marker ────────────────────────────────────────────────
    # Drawn in invisible text render mode so the tool can recognise its own
    # cover on a later scan — even if the _old_pdfs archive is gone.
    c.saveState()
    marker = c.beginText(margin_l, 18)
    marker.setTextRenderMode(3)        # 3 = invisible (no fill, no stroke)
    marker.setFont("Helvetica", 1)
    marker.textLine(COVER_MARKER_TEXT)
    c.drawText(marker)
    c.restoreState()

    c.save()
    buf.seek(0)
    return PdfReader(buf)


# ═══════════════════════════════════════════════════════════════════════════════
# FILE PROCESSING
# ═══════════════════════════════════════════════════════════════════════════════

SKIP_DIRS = {ARCHIVE_DIR, ENCRYPTED_DIR, FAILED_DIR}

def collect_pdfs(root: Path) -> list:
    return sorted(
        p for p in root.rglob("*.pdf")
        if not any(d in p.parts for d in SKIP_DIRS)
        and p.stat().st_size > 0
    )


def _copy_to(pdf_path: Path, root: Path, dest_folder: str) -> Path:
    """Copy a PDF into a mirrored subfolder under root."""
    dest = root / dest_folder / pdf_path.relative_to(root)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(pdf_path, dest)
    return dest


def needs_password(reader: PdfReader) -> bool:
    """True only if the PDF cannot be opened without a password.

    Many "encrypted" PDFs have only an owner password (restrictions such as
    no printing/copying) and open for anyone with an empty user password.
    Those are decrypted here and processed like any other PDF; the rewritten
    file is saved without the old encryption.
    """
    if not reader.is_encrypted:
        return False
    try:
        return reader.decrypt("") == PasswordType.NOT_DECRYPTED
    except Exception:
        return True


def process_one(pdf_path: Path, root: Path, cfg: dict, logo_bytes,
                dry_run: bool) -> dict:
    r = {"path": pdf_path, "status": "ok", "pages": 0, "msg": ""}
    try:
        reader = PdfReader(str(pdf_path))

        if needs_password(reader):
            if not dry_run:
                _copy_to(pdf_path, root, ENCRYPTED_DIR)
            r["status"] = "encrypted"
            r["msg"]    = (f"Password-protected — copied to {ENCRYPTED_DIR}/"
                           if not dry_run else f"Password-protected — would copy to {ENCRYPTED_DIR}/")
            return r

        r["pages"] = len(reader.pages)

        if dry_run:
            r["msg"] = f"Would add cover to {r['pages']}-page document"
            return r

        # Archive original
        _copy_to(pdf_path, root, ARCHIVE_DIR)

        # Build cover with this file's name embedded
        cover = build_cover_page(cfg, logo_bytes, filename=pdf_path.name)

        # Write new PDF (cover + original pages)
        writer = PdfWriter()
        writer.add_page(cover.pages[0])
        for page in reader.pages:
            writer.add_page(page)
        writer.add_metadata({COVER_MARKER_KEY: COVER_MARKER_VALUE})
        with open(pdf_path, "wb") as f:
            writer.write(f)

        r["msg"] = f"Cover added — {r['pages']} original page(s) archived"

    except PdfReadError as e:
        r["status"] = "failed"
        r["msg"]    = f"Unreadable PDF: {e}"
        if not dry_run:
            try:
                _copy_to(pdf_path, root, FAILED_DIR)
                r["msg"] += f" — copied to {FAILED_DIR}/"
            except Exception:
                pass

    except PermissionError as e:
        r["status"] = "failed"
        r["msg"]    = f"Permission denied: {e}"

    except Exception as e:
        r["status"] = "failed"
        r["msg"]    = f"Unexpected error: {e}"
        if not dry_run:
            try:
                _copy_to(pdf_path, root, FAILED_DIR)
                r["msg"] += f" — copied to {FAILED_DIR}/"
            except Exception:
                pass

    return r


def run_batch_processing(pdfs: list, root: Path, cfg: dict, logo_bytes,
                         dry_run: bool) -> dict:
    totals  = {"ok": 0, "encrypted": 0, "failed": 0,
               "enc_files": [], "fail_files": []}
    batches = [pdfs[i:i + BATCH_SIZE] for i in range(0, len(pdfs), BATCH_SIZE)]
    tag     = "[dim][DRY RUN][/dim] " if dry_run else ""

    with Progress(
        SpinnerColumn(),
        TextColumn("[bold #000000]{task.description}"),
        BarColumn(bar_width=36, style="#000000", complete_style="green"),
        MofNCompleteColumn(),
        TimeElapsedColumn(),
        console=console,
        transient=False,
    ) as progress:
        task = progress.add_task(f"{tag}Processing PDFs…", total=len(pdfs))

        for b_num, batch in enumerate(batches, 1):
            b_ok = b_enc = b_fail = 0
            for pdf in batch:
                res = process_one(pdf, root, cfg, logo_bytes, dry_run)
                s   = res["status"]
                totals[s if s in totals else "failed"] += 1
                if s == "ok":
                    b_ok += 1
                elif s == "encrypted":
                    b_enc += 1
                    totals["enc_files"].append(res)
                else:
                    b_fail += 1
                    totals["fail_files"].append(res)
                progress.advance(task)

            # Per-batch status line
            parts = [f"[dim]Batch {b_num}/{len(batches)}[/dim]",
                     f"[green]✓ {b_ok} processed[/green]"]
            if b_enc:
                parts.append(f"[yellow]🔒 {b_enc} encrypted[/yellow]")
            if b_fail:
                parts.append(f"[red]✗ {b_fail} failed[/red]")
            console.print("  " + "  ".join(parts))

    return totals



def collect_archived_pdfs(root: Path) -> list:
    """
    Return (original, main_path) pairs for every PDF in _old_pdfs/ that still
    has a live counterpart — these are ready for cover replacement.
    """
    archive_root = root / ARCHIVE_DIR
    if not archive_root.exists():
        return []
    results = []
    for orig in sorted(archive_root.rglob("*.pdf")):
        rel       = orig.relative_to(archive_root)
        main_path = root / rel
        if main_path.exists():
            results.append((orig, main_path))
    return results


def replace_one(orig_path: Path, main_path: Path,
                cfg: dict, logo_bytes, dry_run: bool) -> dict:
    """
    Rebuild main_path from the clean orig_path with the updated cover page.
    Uses the archived original so there is never any risk of double-stacking.
    """
    r = {"orig": orig_path, "path": main_path,
         "status": "ok", "pages": 0, "msg": ""}
    try:
        reader     = PdfReader(str(orig_path))
        r["pages"] = len(reader.pages)

        if dry_run:
            r["msg"] = f"Would replace cover on {r['pages']}-page document"
            return r

        cover = build_cover_page(cfg, logo_bytes, filename=main_path.name)
        writer = PdfWriter()
        writer.add_page(cover.pages[0])
        for page in reader.pages:
            writer.add_page(page)
        writer.add_metadata({COVER_MARKER_KEY: COVER_MARKER_VALUE})
        with open(main_path, "wb") as f:
            writer.write(f)
        r["msg"] = f"Cover replaced — {r['pages']} page(s)"

    except PdfReadError as e:
        r["status"] = "failed"; r["msg"] = f"Unreadable original: {e}"
    except PermissionError as e:
        r["status"] = "failed"; r["msg"] = f"Permission denied: {e}"
    except Exception as e:
        r["status"] = "failed"; r["msg"] = f"Unexpected error: {e}"

    return r


def run_replace_processing(pairs: list, cfg: dict, logo_bytes,
                           dry_run: bool) -> dict:
    """Batch-replace covers using archived originals as the source."""
    totals  = {"ok": 0, "failed": 0, "fail_files": []}
    batches = [pairs[i:i + BATCH_SIZE] for i in range(0, len(pairs), BATCH_SIZE)]
    tag     = "[dim][DRY RUN][/dim] " if dry_run else ""

    with Progress(
        SpinnerColumn(),
        TextColumn("[bold #000000]{task.description}"),
        BarColumn(bar_width=36, style="#000000", complete_style="green"),
        MofNCompleteColumn(),
        TimeElapsedColumn(),
        console=console,
        transient=False,
    ) as progress:
        task = progress.add_task(f"{tag}Replacing covers…", total=len(pairs))

        for b_num, batch in enumerate(batches, 1):
            b_ok = b_fail = 0
            for orig, main in batch:
                res = replace_one(orig, main, cfg, logo_bytes, dry_run)
                if res["status"] == "ok":
                    totals["ok"] += 1; b_ok += 1
                else:
                    totals["failed"] += 1; b_fail += 1
                    totals["fail_files"].append(res)
                progress.advance(task)

            parts = [f"[dim]Batch {b_num}/{len(batches)}[/dim]",
                     f"[green]✓ {b_ok} replaced[/green]"]
            if b_fail:
                parts.append(f"[red]✗ {b_fail} failed[/red]")
            console.print("  " + "  ".join(parts))

    return totals


# ═══════════════════════════════════════════════════════════════════════════════
# SCAN & SYNC  —  detect existing covers, then add or update as needed
# ═══════════════════════════════════════════════════════════════════════════════

def pdf_has_cover(reader: PdfReader) -> bool:
    """
    True if this PDF already carries a cover the tool produced. Checks the
    document metadata marker first (cheap), then falls back to the invisible
    text marker on the first page (survives metadata stripping).
    """
    try:
        meta = reader.metadata
        if meta and meta.get(COVER_MARKER_KEY):
            return True
    except Exception:
        pass

    try:
        if len(reader.pages):
            text = reader.pages[0].extract_text() or ""
            if COVER_MARKER_TEXT in text:
                return True
    except Exception:
        pass

    return False


def pdf_has_legacy_cover(reader: PdfReader, org_name: str = "") -> bool:
    """
    Heuristic detection for covers created before the hidden marker existed.
    Reads the first page's text and matches the fixed phrases the cover builder
    always writes — optionally strengthened by the configured organisation name.

    The footer line is highly specific, so its presence alone is conclusive;
    otherwise we require "Accessibility Notice" plus a second fixed signature
    (or the org name) to avoid false positives on ordinary document pages.
    """
    try:
        if not len(reader.pages):
            return False
        text = reader.pages[0].extract_text() or ""
    except Exception:
        return False

    if not text:
        return False

    if COVER_FOOTER_SIGNATURE in text:
        return True

    if "Accessibility Notice" not in text:
        return False

    if any(sig in text for sig in COVER_TEXT_SIGNATURES):
        return True
    if org_name.strip() and org_name.upper() in text.upper():
        return True

    return False


def sync_one(pdf_path: Path, root: Path, cfg: dict, logo_bytes,
             dry_run: bool) -> dict:
    """
    Idempotently bring one PDF up to date:
      • no cover yet     → add one and archive the original
      • cover present    → rebuild the cover from the clean original
                           (archived copy preferred; otherwise strip page 1)
    """
    rel = pdf_path.relative_to(root)
    r = {"path": pdf_path, "status": "ok", "action": "", "pages": 0, "msg": ""}
    try:
        reader = PdfReader(str(pdf_path))

        if needs_password(reader):
            if not dry_run:
                _copy_to(pdf_path, root, ENCRYPTED_DIR)
            r["status"] = "encrypted"
            r["action"] = "skip"
            r["msg"]    = (f"Password-protected — copied to {ENCRYPTED_DIR}/"
                           if not dry_run else f"Password-protected — would copy to {ENCRYPTED_DIR}/")
            return r

        archived_orig = root / ARCHIVE_DIR / rel
        has_archive   = archived_orig.exists()
        covered       = (has_archive
                         or pdf_has_cover(reader)
                         or pdf_has_legacy_cover(reader, cfg.get("org_name", "")))

        # ── No cover yet → add one ─────────────────────────────────────────────
        if not covered:
            r["action"] = "add"
            r["pages"]  = len(reader.pages)
            if dry_run:
                r["msg"] = f"Would add cover to {r['pages']}-page document"
                return r

            _copy_to(pdf_path, root, ARCHIVE_DIR)
            cover  = build_cover_page(cfg, logo_bytes, filename=pdf_path.name)
            writer = PdfWriter()
            writer.add_page(cover.pages[0])
            for page in reader.pages:
                writer.add_page(page)
            writer.add_metadata({COVER_MARKER_KEY: COVER_MARKER_VALUE})
            with open(pdf_path, "wb") as f:
                writer.write(f)
            r["msg"] = f"Cover added — {r['pages']} original page(s) archived"
            return r

        # ── Cover present → update it from the clean original ──────────────────
        r["action"] = "update"

        if has_archive:
            source = PdfReader(str(archived_orig))
            r["pages"] = len(source.pages)
            if dry_run:
                r["msg"] = f"Would update cover on {r['pages']}-page document (from archive)"
                return r
        else:
            # No archive: the live file's first page is our cover. Rebuild the
            # original by dropping page 1, archiving it, then reading it back so
            # we never read and overwrite the same file in one pass.
            r["pages"] = max(0, len(reader.pages) - 1)
            if dry_run:
                r["msg"] = f"Would update cover on {r['pages']}-page document (strip + rebuild)"
                return r

            archived_orig.parent.mkdir(parents=True, exist_ok=True)
            stripper = PdfWriter()
            for page in reader.pages[1:]:
                stripper.add_page(page)
            with open(archived_orig, "wb") as f:
                stripper.write(f)
            source = PdfReader(str(archived_orig))

        cover  = build_cover_page(cfg, logo_bytes, filename=pdf_path.name)
        writer = PdfWriter()
        writer.add_page(cover.pages[0])
        for page in source.pages:
            writer.add_page(page)
        writer.add_metadata({COVER_MARKER_KEY: COVER_MARKER_VALUE})
        with open(pdf_path, "wb") as f:
            writer.write(f)
        r["msg"] = f"Cover updated — {r['pages']} original page(s)"
        return r

    except PdfReadError as e:
        r["status"] = "failed"; r["action"] = r["action"] or "skip"
        r["msg"] = f"Unreadable PDF: {e}"
        if not dry_run:
            try:
                _copy_to(pdf_path, root, FAILED_DIR)
                r["msg"] += f" — copied to {FAILED_DIR}/"
            except Exception:
                pass
    except PermissionError as e:
        r["status"] = "failed"; r["action"] = r["action"] or "skip"
        r["msg"] = f"Permission denied: {e}"
    except Exception as e:
        r["status"] = "failed"; r["action"] = r["action"] or "skip"
        r["msg"] = f"Unexpected error: {e}"
        if not dry_run:
            try:
                _copy_to(pdf_path, root, FAILED_DIR)
                r["msg"] += f" — copied to {FAILED_DIR}/"
            except Exception:
                pass

    return r


def run_sync_processing(pdfs: list, root: Path, cfg: dict, logo_bytes,
                        dry_run: bool) -> dict:
    """Batch scan + add/update covers as needed, with live progress."""
    totals = {"added": 0, "updated": 0, "encrypted": 0, "failed": 0,
              "enc_files": [], "fail_files": []}
    batches = [pdfs[i:i + BATCH_SIZE] for i in range(0, len(pdfs), BATCH_SIZE)]
    tag     = "[dim][DRY RUN][/dim] " if dry_run else ""

    with Progress(
        SpinnerColumn(),
        TextColumn("[bold #000000]{task.description}"),
        BarColumn(bar_width=36, style="#000000", complete_style="green"),
        MofNCompleteColumn(),
        TimeElapsedColumn(),
        console=console,
        transient=False,
    ) as progress:
        task = progress.add_task(f"{tag}Scanning & syncing…", total=len(pdfs))

        for b_num, batch in enumerate(batches, 1):
            b_add = b_upd = b_enc = b_fail = 0
            for pdf in batch:
                res = sync_one(pdf, root, cfg, logo_bytes, dry_run)
                if res["status"] == "encrypted":
                    totals["encrypted"] += 1; b_enc += 1
                    totals["enc_files"].append(res)
                elif res["status"] == "failed":
                    totals["failed"] += 1; b_fail += 1
                    totals["fail_files"].append(res)
                elif res["action"] == "add":
                    totals["added"] += 1; b_add += 1
                else:
                    totals["updated"] += 1; b_upd += 1
                progress.advance(task)

            parts = [f"[dim]Batch {b_num}/{len(batches)}[/dim]",
                     f"[green]+{b_add} added[/green]",
                     f"[cyan]↻{b_upd} updated[/cyan]"]
            if b_enc:
                parts.append(f"[yellow]🔒 {b_enc} encrypted[/yellow]")
            if b_fail:
                parts.append(f"[red]✗ {b_fail} failed[/red]")
            console.print("  " + "  ".join(parts))

    return totals


# ═══════════════════════════════════════════════════════════════════════════════
# UNDO COVERS  —  put originals back, removing the tool's cover page
# ═══════════════════════════════════════════════════════════════════════════════

def find_ancestor_archive(root: Path) -> Path | None:
    """
    If root has no _old_pdfs/ but a parent folder does, return that parent.
    Archive paths are relative to the folder a run was started in, so undoing
    from a subfolder would miss them and fall back to the lossier page strip.
    """
    if (root / ARCHIVE_DIR).is_dir():
        return None
    for parent in root.parents:
        if (parent / ARCHIVE_DIR).is_dir():
            return parent
    return None


def undo_one(pdf_path: Path, root: Path, org_name: str, dry_run: bool) -> dict:
    """
    Remove the tool's cover from one live PDF:
      • cover + archived original → move the original back (byte-identical)
      • cover, no archive         → drop page 1 (pages intact, not byte-identical)
      • archive, but no cover     → skip as a conflict: the live file may have
                                    been replaced since, so don't overwrite it
      • neither                   → nothing to undo
    Actions: "restore" | "strip" | "conflict" | "none"
    """
    rel = pdf_path.relative_to(root)
    archived_orig = root / ARCHIVE_DIR / rel
    has_archive = archived_orig.is_file()
    r = {"path": pdf_path, "status": "ok", "action": "none", "pages": 0, "msg": ""}
    try:
        reader = PdfReader(str(pdf_path))
        # The tool never writes encrypted output, so a locked file has no cover.
        covered = (not needs_password(reader)) and (
            pdf_has_cover(reader) or pdf_has_legacy_cover(reader, org_name))

        if covered and has_archive:
            r["action"] = "restore"
            if dry_run:
                r["msg"] = f"Would restore original from {ARCHIVE_DIR}/"
                return r
            os.replace(archived_orig, pdf_path)
            r["msg"] = f"Original restored from {ARCHIVE_DIR}/"
            return r

        if covered:
            r["pages"] = len(reader.pages) - 1
            if r["pages"] < 1:
                r["status"] = "failed"; r["action"] = "strip"
                r["msg"] = "Only page is the cover and no original was archived — left as is"
                return r
            r["action"] = "strip"
            if dry_run:
                r["msg"] = f"Would remove cover page (no archive) — {r['pages']} page(s) kept"
                return r
            writer = PdfWriter()
            for page in reader.pages[1:]:
                writer.add_page(page)
            tmp = pdf_path.with_name(pdf_path.name + ".undo-tmp")
            with open(tmp, "wb") as f:
                writer.write(f)
            os.replace(tmp, pdf_path)
            r["msg"] = f"Cover page removed (no archive) — {r['pages']} page(s) kept"
            return r

        if has_archive:
            r["action"] = "conflict"
            r["msg"] = (f"Archived original exists but this file has no cover — "
                        f"it may have been replaced since; skipped")
            return r

        r["msg"] = "No cover — nothing to undo"
        return r

    except PdfReadError as e:
        r["status"] = "failed"; r["msg"] = f"Unreadable PDF: {e}"
    except PermissionError as e:
        r["status"] = "failed"; r["msg"] = f"Permission denied: {e}"
    except Exception as e:
        r["status"] = "failed"; r["msg"] = f"Unexpected error: {e}"
    return r


def remove_empty_archive_dirs(root: Path) -> None:
    """Delete folders under _old_pdfs/ (and _old_pdfs/ itself) left empty."""
    archive_root = root / ARCHIVE_DIR
    if not archive_root.is_dir():
        return
    for d in sorted((p for p in archive_root.rglob("*") if p.is_dir()),
                    key=lambda p: len(p.parts), reverse=True):
        try:
            d.rmdir()          # only succeeds when empty
        except OSError:
            pass
    try:
        archive_root.rmdir()
    except OSError:
        pass


def run_undo_processing(pdfs: list, root: Path, org_name: str,
                        dry_run: bool) -> dict:
    """Batch undo with live progress."""
    totals = {"restore": 0, "strip": 0, "conflict": 0, "none": 0, "failed": 0,
              "strip_files": [], "conflict_files": [], "fail_files": []}
    batches = [pdfs[i:i + BATCH_SIZE] for i in range(0, len(pdfs), BATCH_SIZE)]
    tag     = "[dim][DRY RUN][/dim] " if dry_run else ""

    with Progress(
        SpinnerColumn(),
        TextColumn("[bold #000000]{task.description}"),
        BarColumn(bar_width=36, style="#000000", complete_style="green"),
        MofNCompleteColumn(),
        TimeElapsedColumn(),
        console=console,
        transient=False,
    ) as progress:
        task = progress.add_task(f"{tag}Undoing covers…", total=len(pdfs))

        for b_num, batch in enumerate(batches, 1):
            b = {"restore": 0, "strip": 0, "conflict": 0, "failed": 0}
            for pdf in batch:
                res = undo_one(pdf, root, org_name, dry_run)
                if res["status"] == "failed":
                    key = "failed"
                    totals["fail_files"].append(res)
                else:
                    key = res["action"]
                    if key == "strip":
                        totals["strip_files"].append(res)
                    elif key == "conflict":
                        totals["conflict_files"].append(res)
                totals[key] += 1
                if key in b:
                    b[key] += 1
                progress.advance(task)

            parts = [f"[dim]Batch {b_num}/{len(batches)}[/dim]",
                     f"[green]↺{b['restore']} restored[/green]",
                     f"[cyan]✂{b['strip']} stripped[/cyan]"]
            if b["conflict"]:
                parts.append(f"[yellow]⚠ {b['conflict']} skipped[/yellow]")
            if b["failed"]:
                parts.append(f"[red]✗ {b['failed']} failed[/red]")
            console.print("  " + "  ".join(parts))

    if not dry_run:
        remove_empty_archive_dirs(root)
    return totals


def print_undo_table(totals: dict, elapsed: float, dry_run: bool) -> None:
    w = "Would " if dry_run else ""
    title = "Undo Covers Preview — Complete" if dry_run else "Undo Covers — Complete"
    console.print()
    console.print(Rule(f"[bold #000000]{title}[/bold #000000]"))
    t = Table(box=box.SIMPLE, show_header=False, padding=(0, 4))
    t.add_column("", style="bold", min_width=26)
    t.add_column("")
    t.add_row(f"↺  {w}restore original" if dry_run else "↺  Restored original",
              f"[green]{totals['restore']}[/green]")
    t.add_row(f"✂  {w}strip cover page" if dry_run else "✂  Stripped cover page",
              f"[cyan]{totals['strip']}[/cyan]")
    t.add_row("⚠  Skipped (conflict)", f"[yellow]{totals['conflict']}[/yellow]")
    t.add_row("·  No cover",           f"[dim]{totals['none']}[/dim]")
    t.add_row("✗  Failed",             f"[red]{totals['failed']}[/red]")
    t.add_row("⏱  Time",               f"[dim]{elapsed:.1f}s[/dim]")
    console.print(t)
    for key, label, color in [("conflict_files", "Skipped (archive exists, no cover):", "yellow"),
                              ("fail_files", "Failed:", "red")]:
        if totals[key]:
            console.print(f"\n[bold {color}]{label}[/bold {color}]")
            for r in totals[key]:
                console.print(f"  [{color}]•[/{color}] [dim]{r['path']}[/dim]  — {r['msg']}")


# ═══════════════════════════════════════════════════════════════════════════════
# MENU SYSTEM
# ═══════════════════════════════════════════════════════════════════════════════

def print_banner():
    console.print()
    console.print(Panel(
        Text.assemble(
            ("  Accessibility Cover Page Tool\n\n", "bold white"),
            ("  Follow the steps below to programmatically\n", "bold white"),
            ("  add an accessibility cover page to every\n", "bold white"),
            ("  PDF in a folder tree recursively.\n", "bold white"),
        ),
        style="bold on #000000",
        padding=(1, 4),
        expand=False,
    ))
    console.print()


def print_config_table(cfg: dict):
    t = Table(box=box.ROUNDED, show_header=False,
              border_style="dim #000000", padding=(0, 2), expand=False)
    t.add_column("", style="bold #000000", width=18)
    t.add_column("", style="white")
    t.add_row("Organisation",  cfg["org_name"])
    t.add_row("Contact",       cfg["contact_name"] or "[dim]—[/dim]")
    t.add_row("Email",         cfg["contact_email"] or "[dim]—[/dim]")
    t.add_row("Phone",         cfg["contact_phone"] or "[dim]—[/dim]")
    addr = cfg.get("mailing_address", "").strip()
    if addr:
        addr_display = "\n".join(ln.strip() for ln in addr.split("|") if ln.strip())
        t.add_row("Mailing address", addr_display)
    else:
        t.add_row("Mailing address", "[dim]—[/dim]")
    t.add_row("Online request",
              cfg.get("online_request_url") or "[dim]—[/dim]")
    t.add_row("Logo",          cfg["logo_url"] or "[dim]local logo.svg (if present)[/dim]")
    if cfg.get("logo_color"):
        t.add_row("Logo color",
                  f"[{cfg['logo_color']}]██[/{cfg['logo_color']}] {cfg['logo_color']}")
    else:
        t.add_row("Logo color", "[dim]native (no recolor)[/dim]")
    t.add_row("Header color", f"[{cfg['header_color']}]██[/{cfg['header_color']}] {cfg['header_color']}")
    t.add_row("Text color",   f"[{cfg['text_color']}]██[/{cfg['text_color']}] {cfg['text_color']}")
    console.print(t)


def print_dir_stats(root: Path, pdfs: list):
    console.print(
        f"\n  📁 [bold]Directory:[/bold] [cyan]{root}[/cyan]\n"
        f"  📄 [bold]PDFs found:[/bold] "
        + ("[green]" + str(len(pdfs)) + " file(s)[/green]"
           if pdfs else "[yellow]none found[/yellow]")
    )


def print_summary(totals: dict, root: Path, dry_run: bool, elapsed: float):
    console.print()
    console.print(Rule(
        f"[bold #000000]{'Dry Run' if dry_run else 'Full Run'}"
        f" — Complete[/bold #000000]"
    ))

    t = Table(box=box.SIMPLE, show_header=False, padding=(0, 4))
    t.add_column("", style="bold", min_width=20)
    t.add_column("")
    t.add_row("✓  Processed",   f"[green]{totals['ok']}[/green]")
    t.add_row("🔒  Encrypted",  f"[yellow]{totals['encrypted']}[/yellow]")
    t.add_row("✗  Failed",      f"[red]{totals['failed']}[/red]")
    t.add_row("⏱  Time",        f"[dim]{elapsed:.1f}s[/dim]")
    if not dry_run:
        if totals["ok"]:
            t.add_row("📦  Originals",  f"[dim]{root / ARCHIVE_DIR}[/dim]")
        if totals["encrypted"]:
            t.add_row("🔒  Encrypted",  f"[dim]{root / ENCRYPTED_DIR}[/dim]")
        if totals["failed"]:
            t.add_row("⚠  Failed",     f"[dim]{root / FAILED_DIR}[/dim]")
    console.print(t)

    if totals["enc_files"]:
        console.print("\n[bold yellow]Encrypted files:[/bold yellow]")
        for r in totals["enc_files"]:
            console.print(f"  [yellow]🔒[/yellow] [dim]{r['path']}[/dim]")

    if totals["fail_files"]:
        console.print("\n[bold red]Failed files:[/bold red]")
        for r in totals["fail_files"]:
            console.print(f"  [red]✗[/red] [dim]{r['path']}[/dim]")
            console.print(f"     {r['msg']}")

    # Write log
    log_name = f"accessibility_log{'_dryrun' if dry_run else ''}.txt"
    with open(root / log_name, "w") as lf:
        lf.write(f"Run: {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
        lf.write(f"Mode: {'DRY RUN' if dry_run else 'LIVE'}\n")
        lf.write(f"Target: {root}\n")
        lf.write(f"Processed: {totals['ok']}  "
                 f"Encrypted: {totals['encrypted']}  "
                 f"Failed: {totals['failed']}\n\n")
        for key, label in [("enc_files", "ENCRYPTED"), ("fail_files", "FAILED")]:
            if totals[key]:
                lf.write(f"{label}:\n")
                for r in totals[key]:
                    lf.write(f"  {r['path']}\n  → {r['msg']}\n\n")
    console.print(f"\n  [dim]Log → {root / log_name}[/dim]")


def configure_settings(cfg: dict) -> dict:
    console.print(
        "\n[bold #000000]Configure[/bold #000000]  "
        "[dim]Press Enter to keep the current value.[/dim]\n"
    )
    cfg["org_name"]      = Prompt.ask("  Organisation name",   default=cfg["org_name"])
    cfg["contact_name"]  = Prompt.ask("  Contact name / dept [dim](blank to omit)[/dim]", default=cfg["contact_name"])
    cfg["contact_email"] = Prompt.ask("  Contact email        [dim](blank to omit)[/dim]", default=cfg["contact_email"])
    cfg["contact_phone"] = Prompt.ask("  Contact phone        [dim](blank to omit)[/dim]", default=cfg["contact_phone"])
    cfg["mailing_address"] = Prompt.ask(
        "  Mailing address     [dim](use | to separate lines, blank to omit)[/dim]",
        default=cfg.get("mailing_address", ""),
    )
    cfg["online_request_url"] = Prompt.ask(
        "  Online request URL  [dim](blank to omit)[/dim]",
        default=cfg.get("online_request_url", ""),
    )
    cfg["logo_url"]      = Prompt.ask(
        "  Logo SVG URL [dim](blank = use logo.svg from script folder)[/dim]",
        default=cfg["logo_url"],
    )
    full_color = Confirm.ask(
        "  Use full-color logo? [dim](keep the SVG's native colors, no recolor)[/dim]",
        default=not cfg.get("logo_color"),
    )
    if full_color:
        cfg["logo_color"] = ""
    else:
        # Re-tinting to a single color — don't seed the prompt with a blank
        # default, or Enter would silently fall back to full-color.
        cfg["logo_color"] = Prompt.ask(
            "  Logo color (hex)",
            default=cfg["logo_color"] or DEFAULT_LOGO_COLOR,
        )
    cfg["header_color"]  = Prompt.ask("  Header color (hex)",   default=cfg["header_color"])
    cfg["text_color"]    = Prompt.ask("  Text color (hex)",     default=cfg["text_color"])
    console.print()
    return cfg


# ═══════════════════════════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════════════════════════

def main():
    print_banner()

    raw = Prompt.ask("  [bold]Path to PDF folder[/bold]", default=str(Path.cwd()))
    root = Path(normalize_path_input(raw)).expanduser().resolve()
    if not root.is_dir():
        console.print(f"\n[red]✗ Not a valid directory:[/red] {root}\n")
        sys.exit(1)

    cfg = {
        "org_name":          "XYZ State Agency",
        "contact_name":      "Accessibility Coordinator",
        "contact_email":     "accessibility@state.gov",
        "contact_phone":     "(555) 555-5555",
        "mailing_address":   "",
        "online_request_url": "",
        "logo_url":          "",
        "logo_color":        DEFAULT_LOGO_COLOR,
        "header_color":      DEFAULT_HEADER_COLOR,
        "text_color":        DEFAULT_TEXT_COLOR,
    }

    console.print()
    load_config_template(cfg)   # pre-fill from config.md if present
    logo_bytes = load_logo_bytes(cfg["logo_url"])

    while True:
        pdfs = collect_pdfs(root)
        print_dir_stats(root, pdfs)
        console.print()
        print_config_table(cfg)
        console.print()

        pairs = collect_archived_pdfs(root)   # for replace-cover mode

        console.print("  [bold]What would you like to do?[/bold]\n")
        console.print("  [bold cyan][1][/bold cyan]  Dry Run        "
                      "[dim]— preview which files would be processed (safe)[/dim]")
        console.print("  [bold green][2][/bold green]  Full Run       "
                      "[dim]— add cover pages and archive originals[/dim]")
        console.print("  [bold #5f87ff][6][/bold #5f87ff]  Scan & Sync    "
                      "[dim]— detect existing covers, then add or update each as needed[/dim]")
        console.print("  [bold magenta][4][/bold magenta]  Replace Covers "
                      f"[dim]— update cover on already-processed PDFs "
                      f"({len(pairs)} found)[/dim]")
        console.print("  [bold #d75f00][7][/bold #d75f00]  Undo Covers    "
                      "[dim]— remove covers and put the original PDFs back[/dim]")
        console.print("  [bold yellow][3][/bold yellow]  Configure      "
                      "[dim]— update org name, contact details, colors, or logo URL[/dim]")
        console.print("  [bold blue][5][/bold blue]  Change Folder  "
                      "[dim]— switch to a different PDF directory[/dim]")
        console.print("  [bold red][0][/bold red]  Exit\n")

        choice = Prompt.ask("  Choice", choices=["0","1","2","3","4","5","6","7"], default="1")
        console.print()

        if choice == "0":
            console.print("[dim]Goodbye.[/dim]\n")
            break

        elif choice == "3":
            old_url = cfg["logo_url"]
            cfg = configure_settings(cfg)
            if cfg["logo_url"] != old_url:
                logo_bytes = load_logo_bytes(cfg["logo_url"])

        elif choice == "5":
            raw = Prompt.ask("  [bold]New path to PDF folder[/bold]",
                             default=str(root))
            new_root = Path(normalize_path_input(raw)).expanduser().resolve()
            if new_root.is_dir():
                root = new_root
                console.print(f"  [green]✓ Switched to:[/green] [cyan]{root}[/cyan]\n")
            else:
                console.print(f"  [red]✗ Not a valid directory:[/red] {new_root}\n")

        elif choice in ("1", "2"):
            dry_run = (choice == "1")

            if not pdfs:
                console.print(
                    "[yellow]⚠ No processable PDFs found.[/yellow]\n"
                )
                continue

            if not dry_run:
                console.print(
                    f"  ⚠  [bold]This will modify "
                    f"[green]{len(pdfs)}[/green] file(s).[/bold]\n"
                    f"     Originals → [cyan]{root / ARCHIVE_DIR}[/cyan]\n"
                    f"     Encrypted → [cyan]{root / ENCRYPTED_DIR}[/cyan]\n"
                    f"     Failed    → [cyan]{root / FAILED_DIR}[/cyan]\n"
                )
                if not Confirm.ask("  Proceed with Full Run?", default=False):
                    console.print("[dim]  Cancelled — no files were changed.[/dim]\n")
                    continue

            mode = "Dry Run" if dry_run else "Full Run"
            console.print(f"  [bold #000000]Starting {mode}…[/bold #000000]\n")

            start   = time.time()
            totals  = run_batch_processing(pdfs, root, cfg, logo_bytes, dry_run)
            elapsed = time.time() - start

            print_summary(totals, root, dry_run, elapsed)

            if dry_run and totals["ok"] > 0:
                console.print(
                    "\n  [dim]Satisfied? Choose [bold]2[/bold] "
                    "to apply for real.[/dim]\n"
                )

        elif choice == "4":
            # ── Replace covers on already-processed PDFs ──────────────────
            if not pairs:
                console.print(
                    f"[yellow]⚠ No previously processed PDFs found.\n"
                    f"  Run a Full Run first to archive originals, then "
                    f"use Replace Covers to update them.[/yellow]\n"
                )
                continue

            dry_run = True   # always preview first
            console.print(
                f"  Found [green]{len(pairs)}[/green] previously processed "
                f"PDF(s) in [cyan]{root / ARCHIVE_DIR}[/cyan]\n"
                f"  Originals will be used as the source — "
                f"only the cover page will change.\n"
            )

            # Dry run preview
            console.print("  [bold #000000]Starting Dry Run…[/bold #000000]\n")
            start  = time.time()
            totals = run_replace_processing(pairs, cfg, logo_bytes, dry_run=True)
            elapsed = time.time() - start

            console.print()
            console.print(Rule("[bold #000000]Replace Preview — Complete[/bold #000000]"))
            t = Table(box=box.SIMPLE, show_header=False, padding=(0, 4))
            t.add_column("", style="bold", min_width=20)
            t.add_column("")
            t.add_row("✓  Would replace", f"[green]{totals['ok']}[/green]")
            t.add_row("✗  Would fail",    f"[red]{totals['failed']}[/red]")
            t.add_row("⏱  Time",          f"[dim]{elapsed:.1f}s[/dim]")
            console.print(t)
            console.print()

            if totals["ok"] == 0:
                console.print("[yellow]Nothing to replace.[/yellow]\n")
                continue

            if not Confirm.ask(
                f"  Apply new cover to {totals['ok']} PDF(s)?", default=False
            ):
                console.print("[dim]  Cancelled — no files were changed.[/dim]\n")
                continue

            # Live run
            console.print("\n  [bold #000000]Replacing covers…[/bold #000000]\n")
            start   = time.time()
            totals  = run_replace_processing(pairs, cfg, logo_bytes, dry_run=False)
            elapsed = time.time() - start

            console.print()
            console.print(Rule("[bold #000000]Replace Covers — Complete[/bold #000000]"))
            t = Table(box=box.SIMPLE, show_header=False, padding=(0, 4))
            t.add_column("", style="bold", min_width=20)
            t.add_column("")
            t.add_row("✓  Replaced",  f"[green]{totals['ok']}[/green]")
            t.add_row("✗  Failed",    f"[red]{totals['failed']}[/red]")
            t.add_row("⏱  Time",      f"[dim]{elapsed:.1f}s[/dim]")
            console.print(t)

            if totals["fail_files"]:
                console.print("\n[bold red]Failed:[/bold red]")
                for r in totals["fail_files"]:
                    console.print(f"  [red]✗[/red] [dim]{r['path']}[/dim]  — {r['msg']}")

            # Log
            log_path = root / "replace_covers_log.txt"
            with open(log_path, "w") as lf:
                lf.write(f"Replace run: {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
                lf.write(f"Target: {root}\n")
                lf.write(f"Replaced: {totals['ok']}  Failed: {totals['failed']}\n\n")
                if totals["fail_files"]:
                    lf.write("FAILED:\n")
                    for r in totals["fail_files"]:
                        lf.write(f"  {r['path']}\n  → {r['msg']}\n\n")
            console.print(f"\n  [dim]Log → {log_path}[/dim]\n")

        elif choice == "6":
            # ── Scan & Sync — add covers where missing, update where present ───
            if not pdfs:
                console.print("[yellow]⚠ No processable PDFs found.[/yellow]\n")
                continue

            console.print(
                f"  Scanning [green]{len(pdfs)}[/green] PDF(s) — each is detected "
                f"as already-covered or not, then handled accordingly:\n"
                f"    [green]+[/green] no cover yet  → add one, archive original\n"
                f"    [cyan]↻[/cyan] cover present  → rebuild from the clean original\n"
                f"  [dim]Covers added by older versions are recognised by their "
                f"text, so they're updated too.[/dim]\n"
            )

            # Dry-run preview first (no changes)
            console.print("  [bold #000000]Starting Dry Run…[/bold #000000]\n")
            start   = time.time()
            totals  = run_sync_processing(pdfs, root, cfg, logo_bytes, dry_run=True)
            elapsed = time.time() - start

            console.print()
            console.print(Rule("[bold #000000]Scan & Sync Preview — Complete[/bold #000000]"))
            t = Table(box=box.SIMPLE, show_header=False, padding=(0, 4))
            t.add_column("", style="bold", min_width=22)
            t.add_column("")
            t.add_row("+  Would add",     f"[green]{totals['added']}[/green]")
            t.add_row("↻  Would update",  f"[cyan]{totals['updated']}[/cyan]")
            t.add_row("🔒  Encrypted",     f"[yellow]{totals['encrypted']}[/yellow]")
            t.add_row("✗  Would fail",    f"[red]{totals['failed']}[/red]")
            t.add_row("⏱  Time",          f"[dim]{elapsed:.1f}s[/dim]")
            console.print(t)
            console.print()

            if totals["added"] == 0 and totals["updated"] == 0:
                console.print("[yellow]Nothing to add or update.[/yellow]\n")
                continue

            console.print(
                f"  ⚠  [bold]This will modify "
                f"[green]{totals['added'] + totals['updated']}[/green] file(s).[/bold]\n"
                f"     Originals → [cyan]{root / ARCHIVE_DIR}[/cyan]\n"
            )
            if not Confirm.ask("  Proceed with Scan & Sync?", default=False):
                console.print("[dim]  Cancelled — no files were changed.[/dim]\n")
                continue

            # Live run
            console.print("\n  [bold #000000]Scanning & syncing…[/bold #000000]\n")
            start   = time.time()
            totals  = run_sync_processing(pdfs, root, cfg, logo_bytes, dry_run=False)
            elapsed = time.time() - start

            console.print()
            console.print(Rule("[bold #000000]Scan & Sync — Complete[/bold #000000]"))
            t = Table(box=box.SIMPLE, show_header=False, padding=(0, 4))
            t.add_column("", style="bold", min_width=22)
            t.add_column("")
            t.add_row("+  Added",     f"[green]{totals['added']}[/green]")
            t.add_row("↻  Updated",   f"[cyan]{totals['updated']}[/cyan]")
            t.add_row("🔒  Encrypted", f"[yellow]{totals['encrypted']}[/yellow]")
            t.add_row("✗  Failed",    f"[red]{totals['failed']}[/red]")
            t.add_row("⏱  Time",      f"[dim]{elapsed:.1f}s[/dim]")
            console.print(t)

            if totals["fail_files"]:
                console.print("\n[bold red]Failed:[/bold red]")
                for r in totals["fail_files"]:
                    console.print(f"  [red]✗[/red] [dim]{r['path']}[/dim]  — {r['msg']}")

            # Log
            log_path = root / "scan_sync_log.txt"
            with open(log_path, "w") as lf:
                lf.write(f"Scan & Sync run: {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
                lf.write(f"Target: {root}\n")
                lf.write(f"Added: {totals['added']}  Updated: {totals['updated']}  "
                         f"Encrypted: {totals['encrypted']}  Failed: {totals['failed']}\n\n")
                for key, label in [("enc_files", "ENCRYPTED"), ("fail_files", "FAILED")]:
                    if totals[key]:
                        lf.write(f"{label}:\n")
                        for r in totals[key]:
                            lf.write(f"  {r['path']}\n  → {r['msg']}\n\n")
            console.print(f"\n  [dim]Log → {log_path}[/dim]\n")

        elif choice == "7":
            # ── Undo Covers — restore originals / strip cover pages ───────────
            if not pdfs:
                console.print("[yellow]⚠ No processable PDFs found.[/yellow]\n")
                continue

            ancestor = find_ancestor_archive(root)
            if ancestor:
                console.print(
                    f"  [yellow]⚠ This folder has no {ARCHIVE_DIR}/, but "
                    f"[cyan]{ancestor}[/cyan] does.[/yellow]\n"
                    f"    The cover run was probably started there. Undoing from here "
                    f"can't use those archived originals,\n"
                    f"    so covers would be stripped instead of the originals restored.\n"
                    f"    Use [bold]5[/bold] (Change Folder) to switch to "
                    f"[cyan]{ancestor}[/cyan] first.\n"
                )
                if not Confirm.ask("  Continue in this folder anyway?", default=False):
                    console.print("[dim]  Cancelled — no files were changed.[/dim]\n")
                    continue

            console.print(
                f"  Checking [green]{len(pdfs)}[/green] PDF(s) for covers this tool added:\n"
                f"    [green]↺[/green] archived original found → move it back "
                f"(exact original file)\n"
                f"    [cyan]✂[/cyan] no archived original   → remove page 1 "
                f"(pages kept, file not byte-identical)\n"
                f"    [yellow]⚠[/yellow] archive but no cover    → skipped "
                f"(file may have been replaced since)\n"
            )

            org_name = cfg.get("org_name", "")
            console.print("  [bold #000000]Starting Dry Run…[/bold #000000]\n")
            start   = time.time()
            totals  = run_undo_processing(pdfs, root, org_name, dry_run=True)
            print_undo_table(totals, time.time() - start, dry_run=True)
            console.print()

            n = totals["restore"] + totals["strip"]
            if n == 0:
                console.print("[yellow]Nothing to undo.[/yellow]\n")
                continue

            console.print(
                f"  ⚠  [bold]This will modify [green]{n}[/green] file(s).[/bold]\n"
                f"     Restored originals are moved out of "
                f"[cyan]{root / ARCHIVE_DIR}[/cyan]\n"
            )
            if not Confirm.ask("  Proceed with Undo Covers?", default=False):
                console.print("[dim]  Cancelled — no files were changed.[/dim]\n")
                continue

            console.print("\n  [bold #000000]Undoing covers…[/bold #000000]\n")
            start   = time.time()
            totals  = run_undo_processing(pdfs, root, org_name, dry_run=False)
            print_undo_table(totals, time.time() - start, dry_run=False)

            log_path = root / "undo_covers_log.txt"
            with open(log_path, "w") as lf:
                lf.write(f"Undo Covers run: {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
                lf.write(f"Target: {root}\n")
                lf.write(f"Restored: {totals['restore']}  Stripped: {totals['strip']}  "
                         f"Skipped: {totals['conflict']}  No cover: {totals['none']}  "
                         f"Failed: {totals['failed']}\n\n")
                for key, label in [("strip_files", "STRIPPED (no archived original)"),
                                   ("conflict_files", "SKIPPED (archive exists, no cover)"),
                                   ("fail_files", "FAILED")]:
                    if totals[key]:
                        lf.write(f"{label}:\n")
                        for r in totals[key]:
                            lf.write(f"  {r['path']}\n  → {r['msg']}\n\n")
            console.print(f"\n  [dim]Log → {log_path}[/dim]\n")


if __name__ == "__main__":
    main()
