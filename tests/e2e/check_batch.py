#!/usr/bin/env python3
"""Check a batch ZIP downloaded by tests/e2e/run.js: every note in it is readable by gnnote.

Usage::

    python tests/e2e/check_batch.py OUT.zip [--format notability] [--expect-notes N]

The archive must pass ``zipfile.testzip()``, end with ``gnnote-report.txt`` and hold only
notes besides it; every note is read back (``gnnote.convert.to_document``) and, with
``--format``, must be in that format.  Prints one JSON line and exits 1 on a failure.
Standard library and gnnote only.
"""
from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gnnote.batch import REPORT_NAME  # noqa: E402
from gnnote.convert import detect_format, document_stats, to_document  # noqa: E402


def check(path: Path, fmt: str = "", expect_notes: int = -1) -> dict:
    with zipfile.ZipFile(path) as zf:
        bad = zf.testzip()
        if bad is not None:
            raise ValueError(f"bad CRC in {bad}")
        names = zf.namelist()
        if not names or names[-1] != REPORT_NAME:
            raise ValueError(f"{REPORT_NAME} is not the last member: {names}")
        report = zf.read(REPORT_NAME).decode("utf-8")
        if "Totals:" not in report:
            raise ValueError("the report has no totals")
        notes = {}
        for name in names[:-1]:
            data = zf.read(name)
            found = detect_format(name, data)
            if fmt and found != fmt:
                raise ValueError(f"{name} is {found}, not {fmt}")
            doc = to_document(data, name)
            if not doc.pages:
                raise ValueError(f"{name} has no pages")
            notes[name] = {"format": found, **document_stats(doc)}
    if expect_notes >= 0 and len(notes) != expect_notes:
        raise ValueError(f"expected {expect_notes} notes, found {len(notes)}: {sorted(notes)}")
    return {"ok": True, "zip": str(path), "notes": notes}


def main(argv: list) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("zip", type=Path)
    parser.add_argument("--format", default="", help="the format every note must be in")
    parser.add_argument("--expect-notes", type=int, default=-1, help="the number of notes the ZIP must hold")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(check(args.zip, args.format, args.expect_notes), ensure_ascii=False))
    except Exception as exc:  # noqa: BLE001 - one JSON line either way
        print(json.dumps({"ok": False, "zip": str(args.zip), "error": f"{exc.__class__.__name__}: {exc}"}))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
