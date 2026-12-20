#!/usr/bin/env python3.12
"""
CodePlugger Modified — Repeater Database Import Tool

Adds repeaters from PDF directories you supply (Iowa, Minnesota, WPRC, Oregon,
Rochester, etc.) to your local database. Check that the publisher allows your use.
Needs one extra package: pip install pdfplumber

Usage:
    python3.12 import_data.py --pdf FILE.pdf          # specific PDF(s)
    python3.12 import_data.py --pdf-dir DIR           # every PDF in a folder
    python3.12 import_data.py --stats                 # show DB stats only
"""

import argparse
import sys
import pathlib

# Ensure project root is on path
sys.path.insert(0, str(pathlib.Path(__file__).parent))

from codeplug.repeater_db import get_connection, get_stats, list_states


def show_stats():
    conn = get_connection()
    s = get_stats(conn)
    states = list_states(conn)
    conn.close()
    print(f"\nRepeater Database Stats")
    print(f"  Total records: {s['total']:,}")
    print(f"  States/territories: {s['states']}")
    print(f"  Sources: {s['sources']}")
    print(f"  By mode:")
    for mode, cnt in s["by_mode"].items():
        print(f"    {mode:12s}  {cnt:,}")
    if states:
        print(f"\n  States in DB ({len(states)}):")
        for i in range(0, len(states), 6):
            print("    " + "  ".join(f"{s:<20}" for s in states[i:i+6]))


def main():
    parser = argparse.ArgumentParser(description="Import repeater data into local database")
    parser.add_argument("--pdf",       type=str, nargs="+", metavar="PDF",
                        help="Import specific PDF file(s)")
    parser.add_argument("--pdf-dir",   type=str, help="Import all PDFs in a directory")
    parser.add_argument("--stats",     action="store_true", help="Show DB stats and exit")
    args = parser.parse_args()

    if args.stats:
        show_stats()
        return

    pdf_paths = [pathlib.Path(p) for p in args.pdf or []]
    if args.pdf_dir:
        pdf_paths += sorted(pathlib.Path(args.pdf_dir).glob("*.pdf"))
    if not pdf_paths:
        parser.error("nothing to import: give --pdf, --pdf-dir or --stats")

    from codeplug.pdf_import import import_pdf  # needs pdfplumber

    total = 0
    print(f"\nImporting {len(pdf_paths)} PDF(s):")
    for pdf in pdf_paths:
        total += import_pdf(pdf, verbose=True)

    print(f"\nDone. Total new records inserted this run: {total:,}")
    show_stats()


if __name__ == "__main__":
    main()
