#!/usr/bin/env -S uv run --script
# /// script
# dependencies = [
#   "charset-normalizer==3.5.3",
#   "pillow==13.0.0",
#   "qrcode==8.3.1",
#   "reportlab==4.4.4",
# ]
# ///

import argparse
import getpass
import io
import json
import os
import sys
import textwrap

import qrcode
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen.canvas import Canvas

WIDTH, HEIGHT = A4
MARGIN = 20 * mm
SIZE = WIDTH - 2 * MARGIN


def unique_keys(pairs):
    keys = dict(pairs)
    if len(keys) != len(pairs):
        raise ValueError("Duplicate key name.")
    return keys


def bitwarden_keys(item):
    if not isinstance(item, dict) or item.get("type") != 2:
        raise ValueError("Expected a Bitwarden Secure Note.")
    fields = item.get("fields")
    if not isinstance(fields, list) or not fields:
        raise ValueError("Add hidden custom fields to the Secure Note.")
    pairs = []
    for field in fields:
        if not isinstance(field, dict) or field.get("type") != 1:
            raise ValueError("Use only hidden custom fields in the Secure Note.")
        name = field.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Each hidden field needs a name.")
        pairs.append((name.strip(), field.get("value")))
    return unique_keys(pairs)


def draw_page(pdf, name, value):
    if not name.strip() or not name.isprintable() or any(ord(c) > 255 for c in name):
        raise ValueError("Use a nonempty printable Latin-1 name.")
    if (
        not isinstance(value, str)
        or not value.strip()
        or not value.isascii()
        or any(not line.isprintable() for line in value.split("\n"))
    ):
        raise ValueError(
            "Use a nonempty printable ASCII key with optional line breaks."
        )

    font = "Helvetica-Bold"
    size = min(26, SIZE / pdf.stringWidth(name, font, 1))
    if size < 12:
        raise ValueError("Key name too long.")
    pdf.setFont(font, size)
    pdf.drawCentredString(WIDTH / 2, HEIGHT - 25 * mm, name)

    bottom = HEIGHT - 35 * mm - SIZE
    original = value.splitlines()
    available = bottom - MARGIN - 5 * mm
    longest = max(map(len, original))
    size = min(
        16,
        int(SIZE / pdf.stringWidth("M", "Courier", 1) / longest),
        int(available / (1.3 * len(original))),
    )
    if size >= 9:
        lines = original
    else:
        for size in range(16, 8, -1):
            columns = int(SIZE / pdf.stringWidth("M", "Courier", size))
            lines = [
                chunk
                for line in original
                for chunk in (
                    textwrap.wrap(
                        line, columns, drop_whitespace=False, break_on_hyphens=False
                    )
                    or [""]
                )
            ]
            if len(lines) * size * 1.3 <= available:
                break
        else:
            raise ValueError("Key text too long for one page.")

    qr = qrcode.QRCode()
    qr.add_data(value.encode("ascii"), optimize=0)
    matrix = qr.get_matrix()
    unit = SIZE / len(matrix)
    path = pdf.beginPath()
    for row, cells in enumerate(reversed(matrix)):
        for col, dark in enumerate(cells):
            if dark:
                path.rect(MARGIN + col * unit, bottom + row * unit, unit, unit)
    pdf.drawPath(path, stroke=0, fill=1)

    pdf.setFont("Courier", size)
    for index, line in enumerate(lines, 1):
        pdf.drawCentredString(WIDTH / 2, bottom - 5 * mm - index * size * 1.3, line)
    pdf.showPage()


def prompt_keys():
    keys = {}
    while name := input("Key name (blank to finish): ").strip():
        if name in keys:
            print("That name is already in use.")
            continue
        value = getpass.getpass("Key (one line only, hidden): ")
        if not value.strip() or not value.isascii() or not value.isprintable():
            print("Enter a nonempty printable ASCII key.")
            continue
        if (
            getpass.getpass(
                f"Read {len(value)} characters. Type yes to confirm (hidden): "
            )
            != "yes"
        ):
            raise ValueError("Key not confirmed. No PDF written.")
        keys[name] = value
    return keys


def main():
    parser = argparse.ArgumentParser(
        description="Enter keys interactively and write an unencrypted A4 PDF."
    )
    parser.add_argument("output", help="New PDF file to create")
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--bitwarden",
        action="store_true",
        help="Read hidden custom fields from one Secure Note piped from bw get item. The note body is ignored.",
    )
    source.add_argument(
        "--json",
        action="store_true",
        help='Read a JSON object like {"Backup": "example-key"} from stdin instead.',
    )
    args = parser.parse_args()
    if not (args.json or args.bitwarden) and not sys.stdin.isatty():
        parser.error("Use --bitwarden or --json for piped input.")
    buffer = io.BytesIO()
    pdf = Canvas(buffer, pagesize=A4)
    try:
        if args.json or args.bitwarden:
            keys = json.load(sys.stdin.buffer, object_pairs_hook=unique_keys)
            if args.bitwarden:
                keys = bitwarden_keys(keys)
        else:
            if os.path.lexists(args.output):
                parser.error("Output already exists.")
            parent = os.path.dirname(args.output) or "."
            if not os.path.isdir(parent) or not os.access(parent, os.W_OK | os.X_OK):
                parser.error("Output directory is missing or inaccessible.")
            keys = prompt_keys()
        if not isinstance(keys, dict) or not keys:
            parser.error("Expected at least one named key.")
        for page, (name, value) in enumerate(keys.items(), 1):
            try:
                draw_page(pdf, name, value)
            except ValueError as error:
                parser.error(f"Page {page} - {error}")
        pdf.save()
        with os.fdopen(
            os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
        ) as out:
            out.write(buffer.getbuffer())
    except (KeyboardInterrupt, EOFError):
        parser.exit(1, "\nCancelled.\n")
    except (json.JSONDecodeError, UnicodeError):
        parser.error("Invalid JSON input.")
    except (ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
