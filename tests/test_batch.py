"""Tests for batch conversion of folders and ZIP archives of notes (``gnnote.batch``, ``gnnote batch``).

The synthetic archives are built with the project's own writers and the test builders, so most
tests run without the reference samples; the sample-based tests (classification of every
ZIP-based note sample, an archive of real notes from every app) skip cleanly without them.
"""
from __future__ import annotations

import io
import json
import os
import signal
import struct
import subprocess
import sys
import zipfile
import zlib
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple, Union

import pytest

from gnnote import batch, formats
from gnnote.batch import (REPORT_NAME, BatchJob, BudgetError, ChunkSink, DirectorySource, FileListSource, FileWindow,
                          Limits, RangeFile, ZipSource, ZipStreamWriter, batch_filename, classify_zip,
                          convert_batch, convert_batch_bytes, inspect, plan_batch, safe_path)
from gnnote.cli import MAX_PACKAGE_BYTES, main, read_input
from gnnote.convert import Options, convert, detect_format, document_stats
from gnnote.model import Document, Page, Point, Stroke, TextBox
from gnnote.notability.reader import read_note
from tests.cnote_builders import cnote_package, cpage, dk_stroke, note_json
from tests.rawzip_builder import raw_zip, unicode_path_extra

ROOT = Path(__file__).resolve().parent.parent
MB = 1024 * 1024


# --------------------------------------------------------------------------- helpers

def _doc(title: str = "Mini") -> Document:
    page = Page(455.04, 588.45)
    page.strokes.append(Stroke([Point(30, 30, 2.0), Point(90, 70, 2.0), Point(150, 30, 2.0)], width=2.0))
    page.strokes.append(Stroke([Point(40, 200, 2.0), Point(240, 220, 2.0)], width=2.0))
    page.texts.append(TextBox(30, 300, 200, 40, "hello"))
    return Document(title=title, pages=[page])


def _note(fmt: str, title: str = "Mini") -> bytes:
    """A small note in ``fmt`` written by gnnote's own writer."""
    return formats.get(fmt).write(_doc(title), Options())


Members = Union[Dict[str, bytes], Sequence[Tuple[str, bytes]]]


def _zip(members: Members, method: int = zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", method) as zf:
        for name, data in (members.items() if isinstance(members, dict) else members):
            zf.writestr(name, data)
    return buf.getvalue()


def _members(data: bytes, prefix: str = "") -> List[Tuple[str, bytes]]:
    """The members of a ZIP, renamed with ``prefix`` in front."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return [(prefix + i.filename, zf.read(i)) for i in zf.infolist() if not i.is_dir()]


def _collanote(name: str) -> bytes:
    """A zipped CollaNote format-2 package ``<name>.cnote/`` with one stroke."""
    stroke = dk_stroke([(100, 100, 2.0), (400, 300, 2.0)])
    return cnote_package(note_json(name=name), [cpage([stroke])], folder=f"{name}.cnote")


def _samsung_folder(folder: str) -> bytes:
    """A Samsung Notes note folder (the Windows app's layout), zipped under ``folder/``."""
    from tests import sdocx_builder as sb

    return sb.sdocx([sb.page("a", 1080, 1527, [sb.layer([(1, sb.stroke([(50.0, 50.0), (300.0, 300.0)], pen_id=1))])])],
                    folder=folder + "/")


def _out(data: bytes) -> zipfile.ZipFile:
    zf = zipfile.ZipFile(io.BytesIO(data))
    assert zf.testzip() is None
    return zf


class SpyFile(io.RawIOBase):
    """A seekable binary file that records the size of every read."""

    def __init__(self, data: bytes):
        super().__init__()
        self._io = io.BytesIO(data)
        self.reads: List[int] = []

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def seek(self, offset: int, whence: int = 0) -> int:
        return self._io.seek(offset, whence)

    def tell(self) -> int:
        return self._io.tell()

    def read(self, size: Optional[int] = -1) -> bytes:  # type: ignore[override]
        data = self._io.read(-1 if size is None else size)
        self.reads.append(len(data))
        return data

    def readinto(self, buffer: Any) -> int:
        data = self.read(len(buffer))
        buffer[:len(data)] = data
        return len(data)


class WriteOnly:
    """A sink with nothing but ``write`` (no ``seek``/``tell``/``flush``): a socket, a JS callback."""

    def __init__(self) -> None:
        self.parts: List[bytes] = []

    def write(self, data: bytes) -> int:
        self.parts.append(bytes(data))
        return len(data)

    @property
    def data(self) -> bytes:
        return b"".join(self.parts)


def _mixed_archive() -> bytes:
    """Notes of several apps in folders, with the litter a real notes folder has."""
    old = _zip({"Archive/Old lecture.noteful": _note("noteful", "Old lecture"), "Archive/notes.txt": b"todo"})
    members: List[Tuple[str, bytes]] = [
        ("Notes/Biology/Lecture 1.goodnotes", _note("goodnotes", "Lecture 1")),
        ("Notes/Biology/Lecture 1.pdf", _note("pdf", "Lecture 1")),
        ("Notes/Biology/Lab.xopp", _note("xournalpp", "Lab")),
        ("Notes/Math/Algebra.note", _note("notability", "Algebra")),
        ("Notes/Math/Sketch.excalidraw", _note("excalidraw", "Sketch")),
        ("Notes/Math/broken.goodnotes", b"PK\x03\x04 not really"),
        ("Notes/Saber/pens.sba", _note("saber", "pens")),
        ("Notes/drawing", _note("excalidraw", "drawing")),  # no extension: the content says what it is
        ("Notes/readme.txt", b"hello"),
        ("Notes/photo.jpg", b"\xff\xd8\xff\xe0 not a note"),
        ("Notes/.DS_Store", b"\0\0\0\1Bud1"),
        ("Notes/Thumbs.db", b"x"),
        ("__MACOSX/Notes/Biology/._Lab.xopp", b"\0\5\x16\7"),
        ("Notes/Old.zip", old),
        ("Notes/Notebook.zip", _collanote("Notebook")),  # a zipped package: one note
    ]
    members += _members(_collanote("Week 1"), "Notes/Math/")
    members += _members(_samsung_folder("Galaxy note"), "Notes/Phone/")
    return _zip(members)


MIXED_OUTPUTS = [  # target Notability, PDFs off
    ("Notes/Biology/Lab.xopp", "convert", "xournalpp", "Notes/Biology/Lab.note"),
    ("Notes/Biology/Lecture 1.goodnotes", "convert", "goodnotes", "Notes/Biology/Lecture 1.note"),
    ("Notes/drawing", "convert", "excalidraw", "Notes/drawing.note"),
    ("Notes/Math/Algebra.note", "copy", "notability", "Notes/Math/Algebra.note"),
    ("Notes/Math/broken.goodnotes", "convert", "goodnotes", "Notes/Math/broken.note"),
    ("Notes/Math/Sketch.excalidraw", "convert", "excalidraw", "Notes/Math/Sketch.note"),
    ("Notes/Math/Week 1.cnote", "convert", "collanote", "Notes/Math/Week 1.note"),
    ("Notes/Notebook.zip", "convert", "collanote", "Notes/Notebook.note"),
    ("Notes/Old/Archive/Old lecture.noteful", "convert", "noteful", "Notes/Old/Archive/Old lecture.note"),
    ("Notes/Phone/Galaxy note", "convert", "samsungnotes", "Notes/Phone/Galaxy note.note"),
    ("Notes/Saber/pens.sba", "convert", "saber", "Notes/Saber/pens.note"),
]


# --------------------------------------------------------------------------- classification

def test_classify_single_notes_and_archives() -> None:
    goodnotes = _note("goodnotes")
    assert classify_zip(goodnotes) == "note"
    assert classify_zip(goodnotes, "x.zip") == "note"  # a renamed note: the content decides
    assert classify_zip(io.BytesIO(_collanote("Week 1")), "Week 1.cnote.zip") == "note"
    assert classify_zip(_samsung_folder("My note"), "My note.zip") == "note"
    # a .flex backup holds several documents but is one file of one app
    flex = _zip({"documents.list": b"\0" * 8, "A.flx": b"x", "B.flx": b"y"})
    assert classify_zip(flex) == "note" and classify_zip(flex, "Library.flex") == "note"
    # a .sba (Saber) holds one .sbn2; reMarkable's .rmdoc a document folder of .rm pages
    assert classify_zip(_note("saber")) == "note"
    rmdoc = _zip({"u.content": b"{}", "u.metadata": b"{}", "u/p1.rm": b"x", "u/p2.rm": b"y"})
    assert classify_zip(rmdoc) == "note"
    # archives of notes
    assert classify_zip(_mixed_archive(), "Notes.zip") == "archive"
    two = _zip({"A/a.goodnotes": goodnotes, "B/b.goodnotes": goodnotes})
    assert classify_zip(two) == "archive"
    assert classify_zip(_zip({"Folder/only.goodnotes": goodnotes})) == "archive"  # no format claims the ZIP
    assert classify_zip(_zip({"readme.txt": b"x"})) == "archive"
    assert classify_zip(_zip(_members(_collanote("A"), "x/") + _members(_collanote("B"), "x/"))) == "archive"
    # not a ZIP (or a broken one): the single-file path reports what is wrong
    assert classify_zip(b"not a zip at all") == "note"
    assert classify_zip(b"PK\x03\x04 broken") == "note"
    assert classify_zip(_note("noteful"), "x.zip") == "note"
    # a note's own extension decides without reading
    assert classify_zip(b"", "Lecture.goodnotes") == "note"
    # over a budget: an archive (the batch reports the budget)
    many = _zip({f"f{i}.txt": b"x" for i in range(20)})
    assert classify_zip(many, limits=Limits(max_members=10)) == "archive"


def test_classify_accepts_a_path(tmp_path: Path) -> None:
    path = tmp_path / "Notes.zip"
    path.write_bytes(_mixed_archive())
    assert classify_zip(path) == "archive"
    assert classify_zip(str(path)) == "archive"
    note = tmp_path / "Lecture.note"
    note.write_bytes(_note("notability"))
    assert classify_zip(note) == "note"


def test_classify_reads_names_and_a_small_head_only() -> None:
    goodnotes = _note("goodnotes")
    members = [("Notes/a.goodnotes", goodnotes), ("Notes/b.goodnotes", goodnotes),
               ("Notes/film.mp4", bytes(3_000_000)), ("Notes/data.bin", bytes(2_000_000))]
    data = _zip(members, zipfile.ZIP_STORED)
    spy = SpyFile(data)
    assert classify_zip(spy) == "archive"
    directory = 46 * len(members) + sum(len(n) for n, _ in members)
    assert sum(spy.reads) < 2 * (65536 + 22) + 2 * directory + 4096 + 1024
    assert max(spy.reads) <= 65536 + 22


def _zip_samples(samples: Any) -> List[Path]:
    root = Path(samples.root)
    found: List[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            path = Path(dirpath) / name
            try:
                with open(path, "rb") as fh:
                    if fh.read(2) != b"PK":
                        continue
            except OSError:
                continue
            found.append(path)
    return found


def test_every_zip_based_note_sample_classifies_as_a_note(samples: Any) -> None:
    """Every sample that is a ZIP and that a format reads (``.goodnotes``, ``.note``, ``.cnote``,
    ``.sdocx``, ``.rmdoc``, ``.flx``, ``.nebo``, ``.sba``, packaged ``.xopp`` ...) is one note,
    by its name and by its content alone."""
    from gnnote.convert import _format_from_content

    notes = []
    for path in _zip_samples(samples):
        data = path.read_bytes()
        fmt = _format_from_content(data)
        if fmt is None:
            continue
        notes.append((path, fmt))
        assert classify_zip(path) == "note", path
        assert classify_zip(io.BytesIO(data)) == "note", path
        assert classify_zip(io.BytesIO(data), "renamed.zip") == "note", path
    if not notes:
        pytest.skip("no ZIP-based sample notes available")
    kinds = {fmt for _path, fmt in notes}
    assert {"goodnotes", "notability"} <= kinds


def test_packages_and_containers_from_samples_classify_as_notes(samples: Any, tmp_path: Path) -> None:
    """Zipped CollaNote packages, OneNote notebook ZIPs, Samsung note folders, .onepkg,
    .ntcbak and .flex files are one note each."""
    checked = 0
    try:
        folder = samples.repo("YTU-Archive") / "1-2" / "Semiconductor" / "slide"
        for package in sorted(p for p in folder.iterdir() if p.is_dir() and p.suffix == ".cnote"):
            data = read_input(package)  # how `gnnote convert X.cnote` zips it
            assert classify_zip(data) == "note" and classify_zip(data, package.name + ".zip") == "note"
            checked += 1
    except pytest.skip.Exception:
        pass
    try:
        base = samples.repo("onenote.rs") / "crates/parser/tests/samples/joplin/Notebook created on OneNote App"
        entries = [("Notebook created on OneNote App/" + p.relative_to(base).as_posix(), p.read_bytes())
                   for p in sorted(base.rglob("*")) if p.is_file()]
        notebook = _zip(entries)
        assert classify_zip(notebook, "Notebook created on OneNote App.zip") == "note"
        assert classify_zip(_zip([(n.split("/", 1)[1], d) for n, d in entries])) == "note"  # without the folder
        section = (base / "Section.one").read_bytes()
        from tests.cab_builder import build_cab

        onepkg = build_cab([[("Notebook\\Section.one", section)]])
        assert classify_zip(onepkg) == "note" and classify_zip(onepkg, "Notebook.onepkg") == "note"
        checked += 1
    except pytest.skip.Exception:
        pass
    try:
        sdocx = samples.pinned_file("01-basic-formatting.sdocx").read_bytes()
        folder_zip = _zip(_members(sdocx, "Basic formatting/"))
        assert classify_zip(folder_zip, "Basic formatting.zip") == "note"
        assert detect_format("Basic formatting.zip", folder_zip) == "samsungnotes"
        checked += 1
    except pytest.skip.Exception:
        pass
    from tests.ntcbak_builder import demo_builder

    ntcbak = demo_builder().backup()
    assert classify_zip(ntcbak) == "note" and classify_zip(ntcbak, "Library.ntcbak") == "note"
    if not checked:
        pytest.skip("no package samples available")


def test_mixed_archives_from_samples_classify_as_archives(samples: Any) -> None:
    gn = samples.goodnotes_files()[0].read_bytes()
    note = samples.note_files()[0].read_bytes()
    assert classify_zip(_zip({"Biology/a.goodnotes": gn, "Biology/b.note": note})) == "archive"
    assert classify_zip(_zip({"a.goodnotes": gn, "b.goodnotes": gn})) == "archive"
    # an unzipped GoodNotes file next to another note: two items
    assert classify_zip(_zip(_members(gn, "Unzipped/") + [("other.note", note)])) == "archive"
    try:
        sdocx = samples.pinned_file("01-basic-formatting.sdocx").read_bytes()
        assert classify_zip(_zip(_members(sdocx, "Phone/My note/") + [("Phone/b.sdocx", sdocx)])) == "archive"
    except pytest.skip.Exception:
        pass


# --------------------------------------------------------------------------- planning

def test_plan_groups_items_skips_litter_and_counts() -> None:
    source = ZipSource(_mixed_archive(), "Notes.zip")
    plan = plan_batch(source, "notability")
    try:
        assert [(i.path, i.action, i.format, i.output) for i in plan.items] == MIXED_OUTPUTS
        kinds = {i.path: i.kind for i in plan.items}
        assert kinds["Notes/Math/Week 1.cnote"] == "package" and kinds["Notes/Phone/Galaxy note"] == "package"
        assert kinds["Notes/Notebook.zip"] == "zip" and kinds["Notes/Biology/Lab.xopp"] == "file"
        assert plan.skipped == {".pdf": 1, ".txt": 2, ".jpg": 1}
        assert plan.pdf_skipped == 1 and plan.ignored == 3 and plan.notes == []
        summary = plan.to_dict()
    finally:
        plan.close()
    assert summary["itemCount"] == 11 and summary["actions"] == {"convert": 10, "copy": 1}
    assert summary["counts"]["collanote"] == 2 and summary["formats"]["collanote"] == "CollaNote"
    assert summary["folders"] == 6 and summary["pdfSkipped"] == 1 and summary["skippedFiles"] == 4
    assert summary["sourceKind"] == "archive" and summary["source"] == "Notes.zip"
    json.dumps(summary)  # JSON-able
    # PDFs on: the export becomes an item next to its notebook (named apart)
    with_pdf = inspect(ZipSource(_mixed_archive(), "Notes.zip"), "notability", include_pdf=True)
    outputs = {i["path"]: i["output"] for i in with_pdf["items"]}
    assert outputs["Notes/Biology/Lecture 1.pdf"] == "Notes/Biology/Lecture 1 (2).note"
    assert outputs["Notes/Biology/Lecture 1.goodnotes"] == "Notes/Biology/Lecture 1.note"
    assert with_pdf["pdfSkipped"] == 0 and ".pdf" not in with_pdf["skipped"]
    # no target: every app goes to its default; nothing is copied
    default = inspect(ZipSource(_mixed_archive(), "Notes.zip"))
    assert default["actions"] == {"convert": 11, "copy": 0}
    default_outputs = {i["path"]: i["output"] for i in default["items"]}
    assert default_outputs["Notes/Math/Algebra.note"] == "Notes/Math/Algebra.goodnotes"


def test_plan_package_folders() -> None:
    files = [
        ("Lib/Week 1.cnote/manifest.cnm", b"{}"), ("Lib/Week 1.cnote/0.cpage", b"{}"),
        ("Lib/Week 2/basenote.cdat", b"{}"), ("Lib/Week 2/1.cpage", b"{}"),  # a package without the suffix
        ("Lib/Galaxy/note.note", b"x"), ("Lib/Galaxy/end_tag.bin", b"x"), ("Lib/Galaxy/a.page", b"x"),
        ("Lib/OneNote/Bio/Open Notebook.onetoc2", b"x"), ("Lib/OneNote/Bio/Cells.one", b"x"),
        ("Lib/OneNote/Bio/Group/Open Notebook.onetoc2", b"x"), ("Lib/OneNote/Bio/Group/Plants.one", b"x"),
        ("Lib/OneNote/Loose.one", b"x"),  # a section without a notebook: one item of its own
        ("Lib/Unzipped.goodnotes/index.notes.pb", b"x"), ("Lib/Unzipped.goodnotes/notes/a.pb", b"x"),
        ("Lib/Unzipped.goodnotes/attachments/x", b"%PDF-1.4"),
        ("Lib/Unzipped note/Name/Session.plist", b"x"), ("Lib/Unzipped note/Name/PDFs/a.pdf", b"%PDF-1.4"),
        ("Lib/Doc.rmdoc/u.content", b"{}"), ("Lib/Doc.rmdoc/u.metadata", b"{}"), ("Lib/Doc.rmdoc/u/p.rm", b"x"),
        ("Lib/Forms/info", b"{}"), ("Lib/Forms/pages.index", b"[]"),
        ("Lib/Nebo/rel.json", b"{}"), ("Lib/Nebo/index.bdom", b"x"),
        ("Lib/Xopp/content.xml", b"<x/>"), ("Lib/Xopp/mimetype", b"x"),
        ("Lib/Backup/noteastic.db", b"x"),
    ]
    plan = plan_batch(FileListSource(files, "Lib"), "notability")
    got = {i.path: (i.kind, i.format, i.keep_folder, i.output, len(i.entries)) for i in plan.items}
    assert got == {
        "Lib/Week 1.cnote": ("package", "collanote", True, "Lib/Week 1.note", 2),
        "Lib/Week 2": ("package", "collanote", True, "Lib/Week 2.note", 2),
        "Lib/Galaxy": ("package", "samsungnotes", True, "Lib/Galaxy.note", 3),
        "Lib/OneNote/Bio": ("package", "onenote", True, "Lib/OneNote/Bio.note", 4),
        "Lib/OneNote/Loose.one": ("file", "onenote", False, "Lib/OneNote/Loose.note", 1),
        "Lib/Unzipped.goodnotes": ("package", "goodnotes", False, "Lib/Unzipped.note", 3),
        # an unzipped .note: the folder holding Session.plist is the note
        "Lib/Unzipped note/Name": ("package", "notability", True, "Lib/Unzipped note/Name.note", 2),
        "Lib/Doc.rmdoc": ("package", "remarkable", False, "Lib/Doc.note", 3),
        "Lib/Forms": ("package", "flexcil", False, "Lib/Forms.note", 2),
        "Lib/Nebo": ("package", "nebo", False, "Lib/Nebo.note", 2),
        "Lib/Xopp": ("package", "xournalpp", False, "Lib/Xopp.note", 2),
        "Lib/Backup": ("package", "noteastic", False, "Lib/Backup.note", 1),
    }
    assert plan.skipped == {}


def test_plan_names_outputs_apart_case_insensitively() -> None:
    gn = _note("goodnotes")
    files = [("A.goodnotes", gn), ("A.xopp", _note("xournalpp")), ("a.note", _note("notability")),
             ("v1.2 notes", _note("excalidraw")), ("dup/x.goodnotes", gn), ("DUP/X.goodnotes", gn)]
    plan = plan_batch(FileListSource(files), "notability")
    outputs = {i.path: i.output for i in plan.items}
    assert outputs == {"a.note": "a.note",  # copies keep their names (claimed first)
                       "A.goodnotes": "A (2).note", "A.xopp": "A (3).note",
                       "v1.2 notes": "v1.2 notes.note",  # an unknown extension is kept, not cut off
                       "DUP/X.goodnotes": "DUP/X.note", "dup/x.goodnotes": "dup/x (2).note"}
    names = batch._Names()
    assert names.claim(REPORT_NAME) == REPORT_NAME and names.claim("GNNOTE-report.txt") == "GNNOTE-report (2).txt"
    assert names.claim("a/b.note") == "a/b.note"
    assert names.claim("a") == "a (2)"  # a file may not take the name of an output folder
    assert names.claim("a/b.note/c.note") == "a/b.note (2)/c.note"  # nor a folder a file's name


def test_plan_confirms_ambiguous_extensions_and_sniffs_unknown_ones() -> None:
    from gnnote.pdfutil import make_paper_pdf

    files = [("icon.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><rect/></svg>'),
             ("page.svg", _note("styluswrite")),
             ("music.rm", b".RMF\0\0\0\x12 RealMedia"),
             ("drawing.json", _note("excalidraw")), ("data.json", b'{"a": 1}'),
             ("export", make_paper_pdf(100, 100)), ("blob", os.urandom(100)), ("Album.png", b"\x89PNG")]
    plan = plan_batch(FileListSource(files), "notability", include_pdf=True)
    assert {i.path: i.format for i in plan.items} == {"page.svg": "styluswrite", "drawing.json": "excalidraw",
                                                     "export": "pdf"}
    assert plan.skipped == {".svg": 1, ".rm": 1, ".json": 1, "": 1, ".png": 1}
    off = plan_batch(FileListSource(files), "notability")
    assert off.pdf_skipped == 1 and "export" not in {i.path for i in off.items}


def test_plan_nested_zips_and_depth() -> None:
    gn = _note("goodnotes")
    level3 = _zip({"deep.goodnotes": gn, "deeper.goodnotes": gn})
    level2 = _zip({"two.goodnotes": gn, "inner.zip": level3})
    level1 = _zip({"one.goodnotes": gn, "middle.zip": level2})
    data = _zip({"outer.zip": level1, "top.goodnotes": gn}, zipfile.ZIP_STORED)
    plan = plan_batch(ZipSource(data, "In.zip"), "notability")
    try:
        assert [i.output for i in plan.items] == ["outer/middle/two.note", "outer/one.note", "top.note"]
        assert plan.skipped == {".zip": 1}
        assert plan.notes == ["outer/middle/inner.zip: ZIP archives nested more than 2 levels deep are not opened"]
        # the two expanded archives are released as soon as they are planned (opened again,
        # one at a time, while their notes are converted)
        assert len(plan.nested) == 2 and not any(n.is_open for n in plan.nested)
    finally:
        plan.close()
    assert plan.nested == []
    # deflated nested archives are inflated into a temporary file; stored ones are read in place
    deflated = _zip({"outer.zip": level1}, zipfile.ZIP_DEFLATED)
    out, result = convert_batch_bytes(deflated, "In.zip", Options(target="notability"))
    assert [r.output for r in result.items] == ["outer/middle/two.note", "outer/one.note"]
    assert sorted(_out(out).namelist()) == ["gnnote-report.txt", "outer/middle/two.note", "outer/one.note"]
    # a damaged nested archive is skipped with a note
    plan = plan_batch(ZipSource(_zip({"bad.zip": b"PK\x03\x04 nope", "a.goodnotes": gn}), "In.zip"), "notability")
    assert [i.path for i in plan.items] == ["a.goodnotes"] and plan.skipped == {".zip": 1}
    assert plan.notes and plan.notes[0].startswith("bad.zip: bad.zip is not a readable ZIP archive")
    plan.close()


def test_plan_without_recursion_takes_the_top_level_and_package_folders(tmp_path: Path) -> None:
    gn = _note("goodnotes")
    (tmp_path / "sub").mkdir()
    (tmp_path / "top.goodnotes").write_bytes(gn)
    (tmp_path / "sub" / "deep.goodnotes").write_bytes(gn)
    with zipfile.ZipFile(io.BytesIO(_collanote("Week 1"))) as zf:
        zf.extractall(tmp_path)
    (tmp_path / "Notebook.zip").write_bytes(_collanote("Notebook"))  # one note
    (tmp_path / "Archive.zip").write_bytes(_zip({"a.goodnotes": gn, "b.goodnotes": gn}))  # a folder's worth
    flat = plan_batch(DirectorySource(tmp_path, recursive=False), "notability", recursive=False)
    assert [i.path for i in flat.items] == ["Notebook.zip", "top.goodnotes", "Week 1.cnote"]
    assert flat.skipped == {".zip": 1} and flat.nested == []
    deep = plan_batch(DirectorySource(tmp_path), "notability")
    assert [i.path for i in deep.items] == ["Archive/a.goodnotes", "Archive/b.goodnotes", "Notebook.zip",
                                            "sub/deep.goodnotes", "top.goodnotes", "Week 1.cnote"]
    deep.close()


# --------------------------------------------------------------------------- converting

def test_convert_mixed_archive_layout_report_and_results() -> None:
    data = _mixed_archive()
    calls: List[Tuple[int, int, str, str]] = []
    out, result = convert_batch_bytes(data, "Notes.zip", Options(target="notability"),
                                      progress=lambda *a: calls.append(a))
    zf = _out(out)
    expected = [o for _p, _a, _f, o in MIXED_OUTPUTS if not o.endswith("broken.note")]
    assert zf.namelist() == sorted(expected, key=lambda p: (p.casefold(), p))[:0] + \
        [r.output for r in result.items if r.status != "failed"] + [REPORT_NAME]
    assert sorted(zf.namelist()) == sorted(expected + [REPORT_NAME])
    statuses = {r.path: (r.status, r.format, r.code) for r in result.items}
    assert statuses["Notes/Math/Algebra.note"] == ("copied", "notability", None)
    assert statuses["Notes/Math/broken.goodnotes"][0::2] == ("failed", "invalid")
    assert all(s == "converted" for p, (s, _f, _c) in statuses.items()
               if p not in ("Notes/Math/Algebra.note", "Notes/Math/broken.goodnotes"))
    assert statuses["Notes/Phone/Galaxy note"][1] == "samsungnotes"
    assert statuses["Notes/Notebook.zip"][1] == "collanote"
    # every converted note reads back; the copy is byte for byte the input
    for name in expected:
        doc = read_note(zf.read(name))
        assert doc.pages, name
    assert zf.read("Notes/Math/Algebra.note") == dict(_members(data))["Notes/Math/Algebra.note"]
    assert read_note(zf.read("Notes/Math/Week 1.note")).title == "Week 1"
    # totals and report
    assert result.totals == {"items": 11, "converted": 9, "copied": 1, "failed": 1, "notProcessed": 0,
                             "skippedFiles": 4, "ignored": 3}
    report = zf.read(REPORT_NAME).decode("utf-8")
    assert report == result.report
    lines = report.splitlines()
    assert lines[0].startswith("gnnote ") and "Source: Notes.zip" in lines and "Target: Notability (.note)" in lines
    assert any(ln.startswith("converted  Notes/Biology/Lecture 1.goodnotes -> Notes/Biology/Lecture 1.note  (1 pages")
               for ln in lines)
    assert "copied     Notes/Math/Algebra.note -> Notes/Math/Algebra.note  (already in the target format)" in lines
    assert any(ln.startswith("FAILED     Notes/Math/broken.goodnotes: not a .goodnotes file") for ln in lines)
    assert "Skipped files that are not notes: 2 .txt, 1 .jpg, 1 .pdf" in lines
    assert lines[-1] == "Totals: 9 converted, 1 copied, 1 failed, 4 files skipped"
    assert any(ln.startswith("             warning: ") for ln in lines)
    # progress: before and after every item, in order
    assert calls[0] == (0, 11, "Notes/Biology/Lab.xopp", "converting")
    assert calls[1] == (1, 11, "Notes/Biology/Lab.xopp", "converted")
    assert (3, 11, "Notes/Math/Algebra.note", "copying") in calls and calls[-1][0:2] == (11, 11)
    assert len(calls) == 22
    # the records are JSON-able
    payload = result.to_dict()
    json.dumps(payload)
    assert payload["totals"]["failed"] == 1 and payload["items"][0]["formatName"] == "Xournal++"


def test_output_is_deterministic_and_streams_to_a_forward_only_sink() -> None:
    """The output ZIP is the same bytes every time (the Xournal++ writer itself is deterministic;
    other writers embed times or random ids in the notes, never in the archive around them)."""
    data = _mixed_archive()
    first, _ = convert_batch_bytes(data, "Notes.zip", Options(target="xournalpp"))
    second, _ = convert_batch_bytes(data, "Notes.zip", Options(target="xournalpp"))
    assert first == second
    sink = WriteOnly()
    convert_batch(ZipSource(data, "Notes.zip"), Options(target="xournalpp"), sink)
    assert sink.data == first
    chunks: List[bytes] = []
    convert_batch(ZipSource(data, "Notes.zip"), Options(target="xournalpp"), ChunkSink(chunks.append, 4096))
    assert b"".join(chunks) == first and all(len(c) == 4096 for c in chunks[:-1])
    zf = _out(first)
    assert zf.read("Notes/Biology/Lab.xopp") == dict(_members(data))["Notes/Biology/Lab.xopp"]  # copied
    for info in zf.infolist():
        assert info.date_time == (1980, 1, 1, 0, 0, 0) and info.external_attr >> 16 == 0o100644
        assert info.compress_type == (zipfile.ZIP_DEFLATED if info.filename == REPORT_NAME else zipfile.ZIP_STORED)
        assert info.create_system == 3 and info.flag_bits & 0x08 == 0  # exact headers, no data descriptors
    # with a writer that stamps its notes, the archive layout is still the same every time
    a, _ = convert_batch_bytes(data, "Notes.zip", Options(target="goodnotes"))
    b, _ = convert_batch_bytes(data, "Notes.zip", Options(target="goodnotes"))
    assert [(i.filename, i.compress_type) for i in _out(a).infolist()] == \
        [(i.filename, i.compress_type) for i in _out(b).infolist()]
    assert _out(a).read(REPORT_NAME) == _out(b).read(REPORT_NAME)


def test_failures_are_isolated() -> None:
    gn = _note("goodnotes")
    good = _zip({"a.goodnotes": gn, "b.goodnotes": gn, "c.note": _note("notability"),
                 "d.goodnotes": gn}, zipfile.ZIP_STORED)
    raw = bytearray(good)
    # b.goodnotes: a flipped byte (bad CRC); c.note (a copy): too; d.goodnotes: flagged encrypted
    zf = zipfile.ZipFile(io.BytesIO(good))
    infos = {i.filename: i for i in zf.infolist()}

    def data_offset(info: zipfile.ZipInfo) -> int:
        n, m = struct.unpack_from("<HH", raw, info.header_offset + 26)
        return info.header_offset + 30 + n + m

    raw[data_offset(infos["b.goodnotes"]) + 100] ^= 0xFF
    raw[data_offset(infos["c.note"]) + 100] ^= 0xFF
    raw[infos["d.goodnotes"].header_offset + 6] |= 1
    cd = raw.rfind(b"PK\x01\x02" + bytes(raw[raw.rfind(b"PK\x01\x02") + 4:raw.rfind(b"PK\x01\x02") + 8]))
    raw[cd + 8] |= 1  # the last central record is d.goodnotes
    out, result = convert_batch_bytes(bytes(raw), "In.zip", Options(target="notability"))
    got = {r.path: (r.status, r.code) for r in result.items}
    assert got == {"a.goodnotes": ("converted", None), "b.goodnotes": ("failed", "unreadable"),
                   "c.note": ("failed", "unreadable"), "d.goodnotes": ("failed", "unreadable")}
    assert "Bad CRC-32" in next(r.error for r in result.items if r.path == "b.goodnotes")
    assert "Bad CRC-32" in next(r.error for r in result.items if r.path == "c.note")  # checked before writing
    assert "encrypted" in next(r.error for r in result.items if r.path == "d.goodnotes")
    assert _out(out).namelist() == ["a.note", REPORT_NAME]
    # a copy too large to hold is streamed; it is opened (and a short one read to its end, CRC
    # checked) before anything is written, so a damaged or encrypted one leaves nothing behind
    out, result = convert_batch_bytes(bytes(raw), "In.zip", Options(target="goodnotes"),
                                      limits=Limits(max_item_bytes=100))
    got = {r.path: (r.status, r.code) for r in result.items}
    assert got == {"a.goodnotes": ("copied", None), "b.goodnotes": ("failed", "unreadable"),
                   "c.note": ("failed", "too_large"), "d.goodnotes": ("failed", "unreadable")}
    assert _out(out).namelist() == ["a.goodnotes", REPORT_NAME]


def test_a_long_streamed_copy_with_a_bad_crc_is_kept_with_a_warning() -> None:
    blob = os.urandom(5 * 1024 * 1024)  # more than one 4 MB chunk: the CRC shows at the end only
    data = bytearray(_zip({"big.goodnotes": blob, "next.goodnotes": b"x"}, zipfile.ZIP_STORED))
    data[30 + len("big.goodnotes") + 10] ^= 0xFF
    out, result = convert_batch_bytes(bytes(data), "In.zip", Options(target="goodnotes"),
                                      limits=Limits(max_item_bytes=MB))
    assert [(r.path, r.status, r.warnings) for r in result.items] == [
        ("big.goodnotes", "copied", ["the file is damaged in the archive (bad CRC-32); it was copied as it is"]),
        ("next.goodnotes", "copied", [])]
    zf = zipfile.ZipFile(io.BytesIO(out))
    assert zf.namelist() == ["big.goodnotes", "next.goodnotes", REPORT_NAME]
    assert zf.testzip() == "big.goodnotes"  # copied as it is, its CRC as the archive declared it
    assert zf.read("next.goodnotes") == b"x"


def test_unreadable_files_of_a_folder_selection_fail_alone() -> None:
    gn = _note("goodnotes")

    class NotReadable(Exception):
        pass

    def broken(start: int, end: int) -> bytes:
        raise NotReadable("The requested file could not be read")

    class JsBuffer:  # what a Pyodide JsProxy of an ArrayBuffer offers
        def __init__(self, data: bytes):
            self.data = data

        def to_bytes(self) -> bytes:
            return self.data

    files = [("Folder/a.goodnotes", len(gn), lambda s, e: JsBuffer(gn[s:e])),
             ("Folder/b.goodnotes", len(gn), broken),
             ("Folder/c.goodnotes", len(gn) + 10, lambda s, e: gn[s:e]),  # changed since it was chosen
             ("Folder/d.goodnotes", gn)]
    out, result = io.BytesIO(), None
    result = convert_batch(FileListSource(files, "Folder"), Options(target="notability"), out)
    got = {r.path: (r.status, r.code) for r in result.items}
    assert got == {"Folder/a.goodnotes": ("converted", None), "Folder/b.goodnotes": ("failed", "unreadable"),
                   "Folder/c.goodnotes": ("failed", "unreadable"), "Folder/d.goodnotes": ("converted", None)}
    assert "NotReadable: The requested file could not be read" in result.items[1].error
    assert sorted(_out(out.getvalue()).namelist()) == ["Folder/a.note", "Folder/d.note", REPORT_NAME]


def test_content_decides_over_the_extension() -> None:
    gn = _note("goodnotes")
    files = [("renamed.note", gn), ("real.goodnotes", gn)]
    out = io.BytesIO()
    result = convert_batch(FileListSource(files), Options(target="goodnotes"), out)
    got = {r.path: (r.status, r.format, r.output) for r in result.items}
    # planned as a Notability conversion, it is a GoodNotes file already: copied under its right name
    assert got == {"real.goodnotes": ("copied", "goodnotes", "real.goodnotes"),
                   "renamed.note": ("copied", "goodnotes", "renamed.goodnotes")}
    # without a target the default follows the detected format (GoodNotes -> Notability)
    result = convert_batch(FileListSource([("renamed.note", gn)]), Options(), io.BytesIO())
    assert (result.items[0].status, result.items[0].output) == ("converted", "renamed.note")
    result = convert_batch(FileListSource([("odd.xopp", gn)]), Options(), io.BytesIO())
    assert (result.items[0].format, result.items[0].output) == ("goodnotes", "odd.note")


def test_hostile_member_names_become_safe_output_paths() -> None:
    gn = _note("goodnotes")
    names = ["../../evil.goodnotes", "/abs/x.goodnotes", "C:\\Windows\\y.goodnotes", "a\x07b.goodnotes",
             "CON.goodnotes", 'w<h>a:t?.goodnotes', ("L" * 300) + ".goodnotes", "dir/./z.goodnotes",
             "trailing. /q.goodnotes"]
    out, result = convert_batch_bytes(_zip([(n, gn) for n in names]), "In.zip", Options(target="notability"))
    outputs = [n for n in _out(out).namelist() if n != REPORT_NAME]
    assert len(outputs) == len(names) and all(r.status == "converted" for r in result.items)
    for name in outputs:
        assert not name.startswith("/") and "\\" not in name and ":" not in name
        for part in name.split("/"):
            assert part not in ("", ".", "..") and part.isprintable() and len(part.encode()) <= 200
    assert set(outputs) >= {"evil.note", "abs/x.note", "Windows/y.note", "ab.note", "_CON.note", "w_h_a_t_.note",
                            "dir/z.note", "trailing/q.note"}


# --------------------------------------------------------------------------- names in a DOS code page

def _dos_zip(names: Sequence[str], encoding: str, data: Optional[bytes] = None) -> bytes:
    """``names`` in ``encoding`` without the UTF-8 flag: Windows Explorer's "Compressed
    (zipped) folder" (a name ending in ``/`` is a folder entry, as Explorer lists them)."""
    note = _note("goodnotes") if data is None else data
    return raw_zip([(n.encode(encoding), b"" if n.endswith("/") else note) for n in names])


def _outputs(archive: bytes, **kwargs: Any) -> Tuple[List[str], List[str]]:
    """The output names of converting ``archive`` to Notability, and the plan's notes."""
    out, result = convert_batch_bytes(archive, "Notes.zip", Options(target="notability"), **kwargs)
    assert all(r.status == "converted" for r in result.items), result.items
    return [n for n in _out(out).namelist() if n != REPORT_NAME], result.notes


SLOVAK = ["Poznámky/", "Poznámky/Prednáška č. 1.goodnotes", "Poznámky/Cvičenie - ťažké.goodnotes",
          "Školské úlohy/Ľudová hudba.goodnotes", "Žiaci/Čítanie a písanie.goodnotes"]
UKRAINIAN = ["Нотатки/Лекція 1.goodnotes", "Нотатки/Історія України.goodnotes", "Фізика/Їжак і ґудзик.goodnotes"]
RUSSIAN = ["Лекции/Математика.goodnotes", "Конспекты/Ёлка и задание.goodnotes"]
WESTERN = ["Übungen/Straße - Größe.goodnotes", "Français/Élève et crème brûlée.goodnotes", "Øvelser/Første.goodnotes"]


def test_names_in_the_dos_code_page_of_windows_explorer_are_read_right() -> None:
    """The reviewer's case: Explorer stores names in the system's OEM code page (852 on a
    Slovak Windows) without the UTF-8 flag; read as cp437 they came out as 'Prednáτka ƒ. 1'."""
    cases = [(SLOVAK, "cp852"), (UKRAINIAN, "cp1125"), (RUSSIAN, "cp866"), (WESTERN, "cp850")]
    for names, encoding in cases:
        expected = sorted(n[:-len(".goodnotes")] + ".note" for n in names if not n.endswith("/"))
        outputs, notes = _outputs(_dos_zip(names, encoding))
        assert sorted(outputs) == expected, encoding
        assert any(f"Notes.zip: file names not marked as UTF-8 were read in code page {encoding[2:]}" in n
                   for n in notes), notes
    # the report and the CLI show them so too
    out, result = convert_batch_bytes(_dos_zip(["Poznámky/Prednáška č. 1.goodnotes"], "cp852"), "Notes.zip",
                                      Options(target="notability"))
    report = _out(out).read(REPORT_NAME).decode()
    assert "Poznámky/Prednáška č. 1.goodnotes" in report and "852 (Central European)" in report


def test_one_code_page_reads_a_folder_the_same_in_every_path() -> None:
    """The code page is chosen for the whole archive (one tool wrote it): a folder whose own
    name would be read alike in several code pages still lands in one output folder."""
    names = ["Poznámky/a.goodnotes", "Poznámky/Prednáška č. 1.goodnotes", "Poznámky/Ťažké.goodnotes"]
    outputs, _notes = _outputs(_dos_zip(names, "cp852"))
    assert outputs == ["Poznámky/a.note", "Poznámky/Prednáška č. 1.note", "Poznámky/Ťažké.note"]


def test_names_of_two_code_pages_in_one_archive() -> None:
    """The reviewer's archive: a Slovak folder in cp852 and a Ukrainian one in cp1125.  The
    archive's code page reads the Ukrainian names; the parts it would read with letters of two
    alphabets in one word (``Poznаmky``) are read in the code page that reads them plainly."""
    archive = raw_zip([("Poznámky/Prednáška č. 1.goodnotes".encode("cp852"), _note("goodnotes")),
                       ("Poznámky/Úvod.goodnotes".encode("cp852"), _note("goodnotes")),
                       ("Нотатки/Лекція.goodnotes".encode("cp1125"), _note("goodnotes"))])
    outputs, notes = _outputs(archive)
    assert outputs == ["Poznámky/Prednáška č. 1.note", "Poznámky/Úvod.note", "Нотатки/Лекція.note"]
    assert any("read in code page 1125 (Ukrainian) and 852 (Central European)" in n for n in notes), notes


def test_the_users_languages_settle_names_any_code_page_could_hold() -> None:
    """``Ľubica`` in cp852 reads as the plausible ``òubica`` in cp437: a name alone cannot
    tell; the user's language (the page's, the browser's, the system's) prefers its code page."""
    archive = _dos_zip(["Ľubica.goodnotes"], "cp852")
    assert _outputs(archive)[0] == ["òubica.note"]
    for languages in (("sk",), ("sk-SK", "en-US"), ("cs_CZ.UTF-8",)):
        source = ZipSource(archive, "Notes.zip", name_encodings=batch.name_encodings(*languages))
        assert [e.path for e in source.entries()] == ["Ľubica.goodnotes"]
    # a Ukrainian name in the 866 of a Ukrainian Windows (no і there) and in cp1125
    for encoding in ("cp866", "cp1125"):
        name = "Європа.goodnotes" if encoding == "cp866" else "Лекція з історії.goodnotes"
        source = ZipSource(_dos_zip([name], encoding), "x.zip", name_encodings=batch.name_encodings("uk"))
        assert [e.path for e in source.entries()] == [name]
    # but a clear case is read right whatever the languages say
    source = ZipSource(_dos_zip(SLOVAK, "cp852"), "x.zip", name_encodings=batch.name_encodings("uk", "en"))
    assert "Poznámky/Prednáška č. 1.goodnotes" in [e.path for e in source.entries()]
    # without guessing, the first code page is used as it is (gnnote batch --name-encoding)
    source = ZipSource(_dos_zip(["Лекция.goodnotes"], "cp866"), "x.zip", name_encodings=("cp852",),
                       guess_names=False)
    assert [e.path for e in source.entries()] == ["Лекция.goodnotes".encode("cp866").decode("cp852")]
    assert source.names_read_as == ("cp852",)


def test_utf8_names_and_the_unicode_path_field_are_kept() -> None:
    """Names marked UTF-8, plain UTF-8 names without the flag (macOS, many tools) and the name
    of Info-ZIP's Unicode Path extra field are used as they are, on every Python version, and
    no code page is guessed (nor noted)."""
    name = "Poznámky/Prednáška č. 1.goodnotes"
    for archive in (raw_zip([(name.encode(), _note("goodnotes"))], flags=0x800),
                    raw_zip([(name.encode(), _note("goodnotes"))])):
        outputs, notes = _outputs(archive)
        assert outputs == ["Poznámky/Prednáška č. 1.note"] and not any("code page" in n for n in notes)
    # the Unicode Path field (0x7075) names the member whatever its raw name holds
    raw = "Prednaska c. 1.goodnotes".encode("ascii")
    archive = raw_zip([(raw, _note("goodnotes"))], extras={raw: unicode_path_extra(raw, name)})
    assert [e.path for e in ZipSource(archive, "x.zip").entries()] == [name]
    raw = name.encode("cp852")
    archive = raw_zip([(raw, _note("goodnotes"))], extras={raw: unicode_path_extra(raw, "Iný názov.goodnotes")})
    assert [e.path for e in ZipSource(archive, "x.zip").entries()] == ["Iný názov.goodnotes"]
    # ... unless it was written for another name (its CRC-32 says so): then the raw name counts
    archive = raw_zip([(raw, _note("goodnotes"))], extras={raw: unicode_path_extra(raw, "Iný.goodnotes", crc=1)})
    source = ZipSource(archive, "x.zip")
    assert [e.path for e in source.entries()] == [name] and source.names_read_as == ("cp852",)


def test_names_in_a_nested_archive_choose_their_own_code_page() -> None:
    inner = _dos_zip(["Лекции/Математика.goodnotes", "Лекции/Физика.goodnotes"], "cp866")
    outer = raw_zip([("Poznámky/Prednáška.goodnotes".encode("cp852"), _note("goodnotes")),
                     ("Záloha.zip".encode("cp852"), inner)])
    outputs, notes = _outputs(outer)
    assert outputs == ["Poznámky/Prednáška.note", "Záloha/Лекции/Математика.note", "Záloha/Лекции/Физика.note"]
    assert any(n.startswith("Notes.zip: ") and "852" in n for n in notes)
    assert any(n.startswith("Záloha.zip: ") and "866 (Cyrillic)" in n for n in notes), notes


def test_hostile_names_for_the_code_page_guess() -> None:
    """Names that no code page reads well, NUL bytes, names in a hint's multi-byte code page
    that do not decode, unknown hints, and many distinct names: still names, quickly."""
    junk = bytes(range(0x80, 0x100))
    members = [(junk + b".goodnotes", _note("goodnotes")), (b"a\x00hidden\x81.goodnotes", _note("goodnotes")),
               (b"\x81\x7f\xff/x.goodnotes", _note("goodnotes"))]
    for hints in ((), ("cp932",), ("x-no-such-codec", "cp852"), ("utf-16",)):
        source = ZipSource(raw_zip(members), "x.zip", name_encodings=hints)
        paths = [e.path for e in source.entries()]
        assert len(paths) == 3 and all("\x00" not in p for p in paths)
        assert paths[1] == "a"  # the name ends at a NUL, as zipfile reads it
    many = raw_zip([(f"Prednáška {i} č.{'ž' * (i % 7)}.goodnotes".encode("cp852"), b"x") for i in range(3000)])
    source = ZipSource(many, "many.zip")
    assert source.names_read_as == ("cp852",)
    assert sum(e.path.startswith("Prednáška ") for e in source.entries()) == 3000


def test_name_encodings_from_language_tags() -> None:
    assert batch.name_encodings("sk") == ("cp852",)
    assert batch.name_encodings("sk-SK", "cs", "en-US") == ("cp852", "cp437")
    assert batch.name_encodings("uk-UA") == ("cp866", "cp1125")
    assert batch.name_encodings("en_GB.UTF-8") == ("cp850",) and batch.name_encodings("en") == ("cp437",)
    assert batch.name_encodings("de-AT", "ru") == ("cp850", "cp866")
    assert batch.name_encodings("zh-Hant-TW") == ("cp950",) and batch.name_encodings("zh-CN") == ("cp936",)
    assert batch.name_encodings("C.UTF-8", "POSIX", "", None, "xx", "*") == ()
    assert batch.codepage_label("cp852") == "852 (Central European)" and batch.codepage_label("cp932") == "932"


def test_guess_name_encoding_over_whole_archives() -> None:
    """With the evidence of a few names, every code page of the list is told apart without
    any hint, and a hint never wins against clear evidence."""
    archives = {
        "cp852": ["Prednáška", "Poznámky", "Cvičenie", "Štatistika", "Účtovníctvo", "Ľubica", "Ťahák", "Žiak",
                  "Přednáška", "Řešení úloh", "Zażółć gęślą jaźń", "Előadás"],
        "cp866": ["Лекция", "Математика", "Физика", "Задание", "Ёлка", "Конспект"],
        "cp1125": ["Лекція", "Історія", "Фізика", "Біологія", "Їжак", "Ґудзик"],
        "cp850": ["Übung", "Straße", "Größe", "Élève", "Crème brûlée", "Educação", "Øvelser", "Første"],
        "cp437": ["Café", "Übung", "Señor", "naïve résumé", "Ärger"],
    }
    for encoding, words in archives.items():
        raws = [w.encode(encoding) for w in words]
        for hint in ((), ("cp437",), ("cp852",), ("cp866", "cp1125"), ("cp850",)):
            got = batch.guess_name_encoding(raws, hint)
            assert [r.decode(got) for r in raws] == words, (encoding, hint, got)


def test_safe_path() -> None:
    assert safe_path("/a/../b/./c.note") == "a/b/c.note"
    assert safe_path("C:\\x\\y.note") == "x/y.note"
    assert safe_path("d:") == "untitled" and safe_path("") == "untitled" and safe_path("../..") == "untitled"
    assert safe_path("tab\there/new\nline.note") == "tabhere/newline.note"
    assert safe_path("e\u0301te\u0301.note") == "\u00e9t\u00e9.note"  # NFC
    assert safe_path("nul.txt") == "_nul.txt" and safe_path("aux") == "_aux"
    long = safe_path("x" * 500 + ".goodnotes")
    assert long.endswith(".goodnotes") and len(long.encode()) == 200
    assert len(safe_path("\u00e9" * 300).encode()) <= 200


def test_batch_filename() -> None:
    assert batch_filename("Notes.zip", "notability") == "Notes (Notability).zip"
    assert batch_filename("Notes", "goodnotes") == "Notes (GoodNotes).zip"
    assert batch_filename("path/to/Moje poznámky.ZIP", "xournalpp") == "Moje poznámky (Xournal++).zip"
    assert batch_filename("", None) == "notes (converted).zip"


def test_should_stop_and_step_by_step() -> None:
    data = _mixed_archive()
    seen: List[str] = []
    out = io.BytesIO()
    result = convert_batch(ZipSource(data, "Notes.zip"), Options(target="notability"), out,
                           progress=lambda d, t, p, s: seen.append(s), should_stop=lambda: len(seen) >= 4)
    assert result.cancelled
    assert [r.status for r in result.items[:2]] == ["converted", "converted"]
    assert {r.status for r in result.items[2:]} == {"skipped"} and len(result.items) == 11
    assert all(r.code == "cancelled" for r in result.items[2:])
    assert result.totals["notProcessed"] == 9
    assert sorted(_out(out.getvalue()).namelist()) == ["Notes/Biology/Lab.note", "Notes/Biology/Lecture 1.note",
                                                        REPORT_NAME]
    assert result.report.splitlines()[-1].endswith("; cancelled with 9 note(s) not done")
    assert "not done   Notes/drawing: not converted: the batch was cancelled" in result.report
    # the step API a browser worker drives
    sink = io.BytesIO()
    job = BatchJob(ZipSource(data, "Notes.zip"), Options(target="notability"), sink)
    assert (job.total, job.done) == (11, 0)
    first = job.step()
    assert first is not None and first.path == "Notes/Biology/Lab.xopp" and job.done == 1
    final = job.finish(cancelled=True)
    assert job.finish() is final and job.step() is None
    assert final.cancelled and final.totals["converted"] == 1
    # cancelling after the last item is not a cancellation
    job = BatchJob(FileListSource([("a.goodnotes", _note("goodnotes"))]), Options(target="notability"), io.BytesIO())
    while job.step() is not None:
        pass
    assert not job.finish(cancelled=True).cancelled


def test_title_option_does_not_rename_every_note() -> None:
    files = [("a.goodnotes", _note("goodnotes", "First")), ("b.goodnotes", _note("goodnotes", "Second"))]
    out = io.BytesIO()
    convert_batch(FileListSource(files), Options(target="notability", title="Same"), out)
    zf = _out(out.getvalue())
    assert [read_note(zf.read(n)).title for n in ("a.note", "b.note")] == ["First", "Second"]


def test_empty_archive_still_gives_a_zip_with_the_report() -> None:
    out, result = convert_batch_bytes(_zip({"readme.txt": b"x"}), "Empty.zip", Options(target="notability"))
    assert _out(out).namelist() == [REPORT_NAME] and result.items == []
    assert "No notes were found." in result.report
    with pytest.raises(batch.BatchError, match="not a readable ZIP archive"):
        convert_batch_bytes(b"nope", "x.zip")
    with pytest.raises(ValueError, match="cannot be written"):
        convert_batch_bytes(_zip({"a.goodnotes": b"x"}), "x.zip", Options(target="collanote"))


# --------------------------------------------------------------------------- budgets

def test_budget_item_size_and_streamed_copies() -> None:
    gn = _note("goodnotes")
    note = _note("notability")
    data = _zip({"big.goodnotes": gn, "copy.note": note, "pkg/Week 1.cnote/manifest.cnm": b"{}",
                 "pkg/Week 1.cnote/0.cpage": bytes(5000)})
    limits = Limits(max_item_bytes=1000)
    out, result = convert_batch_bytes(data, "In.zip", Options(target="notability"), limits=limits)
    got = {r.path: (r.status, r.code) for r in result.items}
    assert got == {"big.goodnotes": ("failed", "too_large"), "copy.note": ("copied", None),
                   "pkg/Week 1.cnote": ("failed", "too_large")}
    message = next(r.error for r in result.items if r.path == "big.goodnotes")
    assert message.startswith("the file is 1 MB; notes up to 1 MB are converted here")
    # the advice names the tool that takes any size (gnnote batch has the same limit)
    assert "gnnote convert" in message and "gnnote batch" not in message
    assert _out(out).read("copy.note") == note  # copies are streamed whatever their size
    # a folder selection's copy over the limit is streamed too: a CRC pass first, then stored
    # with exact headers (not deflated: notes are compressed already)
    out2 = io.BytesIO()
    result = convert_batch(FileListSource([("copy.note", note)]), Options(target="notability"), out2, limits=limits)
    assert result.items[0].status == "copied" and _out(out2.getvalue()).read("copy.note") == note
    info = _out(out2.getvalue()).getinfo("copy.note")
    assert info.compress_type == zipfile.ZIP_STORED and not info.flag_bits & 0x08


def test_budget_zip_bomb_ratio_and_total() -> None:
    bomb = _zip({"bomb.note": bytes(20 * 1024 * 1024), "fine.goodnotes": _note("goodnotes")}, zipfile.ZIP_LZMA)
    out, result = convert_batch_bytes(bomb, "In.zip", Options(target="goodnotes"))
    got = {r.path: (r.status, r.code) for r in result.items}
    assert got == {"bomb.note": ("failed", "budget"), "fine.goodnotes": ("copied", None)}
    assert "ZIP bomb" in result.items[0].error
    # the bytes all members may inflate to
    gn = _note("goodnotes")
    data = _zip({"a.goodnotes": gn, "b.goodnotes": gn, "c.goodnotes": gn})
    out, result = convert_batch_bytes(data, "In.zip", Options(target="notability"),
                                      limits=Limits(max_total_bytes=len(gn) * 2))
    assert [(r.status, r.code) for r in result.items] == [("converted", None), ("converted", None),
                                                          ("failed", "budget")]
    assert "unpacks to more than" in result.items[2].error
    # a nested archive is not inflated when it would be a bomb
    inner = _zip({"zeros.goodnotes": bytes(20 * MB), "x.goodnotes": gn}, zipfile.ZIP_STORED)
    plan = plan_batch(ZipSource(_zip({"inner.zip": inner, "ok.goodnotes": gn}, zipfile.ZIP_LZMA), "In.zip"),
                      "notability")
    assert [i.path for i in plan.items] == ["ok.goodnotes"] and plan.skipped == {".zip": 1}
    assert plan.notes[0].startswith("inner.zip: not opened, it would unpack") and "ZIP bomb" in plan.notes[0]


def test_budget_items_members_path_and_directory() -> None:
    gn = _note("goodnotes")
    data = _zip({f"n{i}.goodnotes": gn for i in range(5)})
    plan = plan_batch(ZipSource(data, "In.zip"), "notability", limits=Limits(max_items=3))
    assert [i.path for i in plan.items] == ["n0.goodnotes", "n1.goodnotes", "n2.goodnotes"]
    assert plan.truncated == 2 and plan.notes == ["2 note(s) beyond the first 3 were left out"]
    with pytest.raises(BudgetError, match="lists 5 files; at most 4"):
        ZipSource(data, "In.zip", Limits(max_members=4))
    # a central directory whose end record understates the number of files
    raw = bytearray(data)
    eocd = raw.rfind(b"PK\x05\x06")
    struct.pack_into("<HH", raw, eocd + 8, 1, 1)
    with pytest.raises(BudgetError, match="more than 4 files"):
        ZipSource(bytes(raw), "In.zip", Limits(max_members=4))
    # an end record claiming a huge directory
    struct.pack_into("<I", raw, eocd + 12, 512 * 1024 * 1024)
    with pytest.raises(BudgetError, match="table of contents"):
        ZipSource(bytes(raw), "In.zip")
    with pytest.raises(BudgetError, match="at most 2 are read"):
        FileListSource([("a", 1, b"x"), ("b", 1, b"x"), ("c", 1, b"x")], limits=Limits(max_members=2))
    long_name = "d/" * 600 + "x.goodnotes"
    plan = plan_batch(ZipSource(_zip({long_name: gn, "ok.goodnotes": gn}), "In.zip"), "notability")
    assert [i.path for i in plan.items] == ["ok.goodnotes"]
    assert plan.notes == ["1 file(s) with paths longer than 1024 characters were skipped"]
    many = [(f"f{i}.bin", b"x") for i in range(5)]
    plan = plan_batch(FileListSource(many), "notability", limits=Limits(max_sniffs=2))
    assert plan.notes == ["3 file(s) without a note extension were not looked into (only the first 2 are)"]


def test_directory_source_counts_files(tmp_path: Path) -> None:
    for i in range(4):
        (tmp_path / f"{i}.txt").write_text("x")
    with pytest.raises(BudgetError, match="more than 3 files"):
        DirectorySource(tmp_path, limits=Limits(max_members=3))


# --------------------------------------------------------------------------- memory: the streaming proof

def test_reads_never_exceed_the_largest_member() -> None:
    """The archive is read through its central directory and one member at a time: no read is
    larger than the largest note (plus the 64 KB head of a file whose extension says nothing),
    and the large files that are not notes are never read."""
    notes = {f"Notes/n{i}.goodnotes": _note("goodnotes", f"n{i}") for i in range(4)}
    notes["Notes/copy.note"] = _note("notability")
    filler = {"Notes/film.mp4": os.urandom(4 * 1024 * 1024), "Notes/data.bin": os.urandom(3 * 1024 * 1024)}
    data = _zip({**notes, **filler}, zipfile.ZIP_STORED)
    spy = SpyFile(data)
    sink = WriteOnly()
    result = convert_batch(ZipSource(spy, "Notes.zip"), Options(target="notability"), sink)
    assert result.totals["converted"] == 4 and result.totals["copied"] == 1
    largest = max(len(v) for v in notes.values())
    assert max(spy.reads) <= max(largest, 65536 + 22) + 1024
    assert sum(spy.reads) < sum(len(v) for v in notes.values()) * 3 + 2 * 65536 + 100_000
    assert sum(spy.reads) < len(data) // 10
    # the output was handed on in pieces no larger than one converted note (plus headers)
    biggest_output = max(i.file_size for i in _out(sink.data).infolist())
    assert max(len(p) for p in sink.parts) <= biggest_output + 1024
    # the same for a folder selection: each file is read once, when converted
    requests: List[Tuple[str, int, int]] = []

    def reader(name: str, blob: bytes) -> Callable[[int, int], bytes]:
        def read(start: int, end: int) -> bytes:
            requests.append((name, start, end))
            return blob[start:end]
        return read

    files = [(name, len(blob), reader(name, blob)) for name, blob in {**notes, **filler}.items()]
    convert_batch(FileListSource(files, "Notes"), Options(target="notability"), WriteOnly())
    assert ("Notes/film.mp4", 0, 0) not in requests and not any(r[0] == "Notes/film.mp4" for r in requests)
    assert [r for r in requests if r[0] == "Notes/data.bin"] == [("Notes/data.bin", 0, 65536)]
    for name in notes:
        assert [r for r in requests if r[0] == name] == [(name, 0, len(notes[name]))]


def test_range_file_and_file_window() -> None:
    blob = bytes(range(256)) * 1024  # 256 KB
    calls: List[Tuple[int, int]] = []

    def read_range(start: int, end: int) -> bytes:
        calls.append((start, end))
        return blob[start:end]

    rf = RangeFile(len(blob), read_range)
    assert rf.seekable() and rf.readable() and rf.read(10) == blob[:10]
    assert rf.read(10) == blob[10:20] and calls == [(0, 65536)]  # small reads come from one block
    assert rf.seek(-5, 2) == len(blob) - 5 and rf.read() == blob[-5:] and rf.read(3) == b""
    rf.seek(100_000)
    assert rf.read(50_000) == blob[100_000:150_000] and calls[-1] == (100_000, 150_000)
    rf.seek(10, 1)
    assert rf.tell() == 150_010
    buf = bytearray(4)
    rf.seek(0)
    assert rf.readinto(buf) == 4 and bytes(buf) == blob[:4]
    with pytest.raises(OSError):
        rf.seek(-1)
    short = RangeFile(100, lambda s, e: b"x")
    with pytest.raises(OSError, match="short read"):
        short.read(50)
    # zipfile reads a ZIP through it
    data = _zip({"a.txt": b"hello", "b.bin": os.urandom(200_000)}, zipfile.ZIP_STORED)
    zf = zipfile.ZipFile(RangeFile(len(data), lambda s, e: data[s:e]))
    assert zf.read("a.txt") == b"hello" and zf.testzip() is None
    window = FileWindow(io.BytesIO(b"0123456789"), 2, 5)
    assert window.read(2) == b"23" and window.read() == b"456" and window.read() == b""
    window.seek(-1, 2)
    assert window.read(9) == b"6" and window.seek(1) == 1 and window.tell() == 1


def test_chunk_sink() -> None:
    chunks: List[bytes] = []
    sink = ChunkSink(chunks.append, chunk_size=10)
    sink.write(b"abc")
    assert chunks == []
    sink.write(b"x" * 25)
    assert chunks == [b"abcxxxxxxx", b"x" * 10] and sink.written == 28
    sink.flush()
    assert chunks[-1] == b"xxxxxxxx" and sink.written == 28
    sink.close()
    assert len(chunks) == 3


# --------------------------------------------------------------------------- the ZIP writer

def test_zip_writer_zip64_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    """ZIP64 sizes, offsets and end records, exercised with lowered thresholds."""
    monkeypatch.setattr(batch, "_ZIP64", 1000)
    monkeypatch.setattr(batch, "_ZIP64_COUNT", 3)
    big = os.urandom(1500)
    out = WriteOnly()
    w = ZipStreamWriter(out)
    w.add("a.bin", big)
    w.add_stream("b.bin", [big[:700], big[700:]], size=len(big), crc=zlib.crc32(big))
    w.add_stream("c.txt", iter([b"z" * 3000]))
    w.add("d.txt", "příliš".encode() * 300)
    w.add("é.note", b"small")
    w.close()
    data = out.data
    assert b"PK\x06\x06" in data and b"PK\x06\x07" in data
    zf = _out(data)
    assert zf.namelist() == ["a.bin", "b.bin", "c.txt", "d.txt", "é.note"]
    assert zf.read("a.bin") == big and zf.read("b.bin") == big and zf.read("c.txt") == b"z" * 3000
    assert zf.read("d.txt") == "příliš".encode() * 300 and zf.read("é.note") == b"small"
    assert zf.getinfo("d.txt").compress_type == zipfile.ZIP_DEFLATED
    assert zf.getinfo("c.txt").flag_bits & 0x08


def test_zip_writer_more_than_65535_members() -> None:
    buf = io.BytesIO()
    w = ZipStreamWriter(buf)
    for i in range(70_000):
        w.add(f"f{i}.txt", b"")
    w.close()
    data = buf.getvalue()
    zf = zipfile.ZipFile(io.BytesIO(data))
    assert len(zf.infolist()) == 70_000 and zf.namelist()[-1] == "f69999.txt"
    assert len(ZipSource(data, "x.zip").entries()) == 70_000


def test_zip_writer_keeps_the_archive_valid_when_a_stream_fails() -> None:
    def failing() -> Iterable[bytes]:
        yield b"a" * 100
        raise OSError("disk went away")

    buf = io.BytesIO()
    w = ZipStreamWriter(buf)
    with pytest.raises(batch._PartialWrite):
        w.add_stream("stored.bin", failing(), size=1000, crc=0)
    with pytest.raises(batch._PartialWrite):
        w.add_stream("deflated.bin", failing())
    with pytest.raises(batch._PartialWrite, match="ended after 3 of 10"):
        w.add_stream("short.bin", [b"abc"], size=10, crc=0)
    w.add("after.txt", b"fine")
    w.close()
    zf = zipfile.ZipFile(io.BytesIO(buf.getvalue()))
    assert zf.namelist() == ["stored.bin", "deflated.bin", "short.bin", "after.txt"]
    assert zf.read("after.txt") == b"fine" and zf.read("deflated.bin") == b"a" * 100
    assert zf.getinfo("stored.bin").file_size == 1000


def test_a_failing_sink_stops_the_batch() -> None:
    class Broken:
        def __init__(self) -> None:
            self.writes = 0

        def write(self, data: bytes) -> int:
            self.writes += 1
            if self.writes > 3:
                raise OSError(28, "No space left on device")
            return len(data)

    sink = Broken()
    job = BatchJob(ZipSource(_mixed_archive(), "Notes.zip"), Options(target="notability"), sink)
    with pytest.raises(batch.OutputError, match="No space left on device"):
        while job.step() is not None:
            pass
    assert job.done <= 2  # it stopped at the item whose write failed
    job.close()
    # a streamed member: the sink's failure is not taken for the source's
    big = os.urandom(5 * MB)
    w = ZipStreamWriter(Broken())
    with pytest.raises(batch.OutputError):
        w.add_stream("x.bin", [big[:MB], big[MB:]])


class _InterruptedSink(io.BytesIO):
    """An output file whose ``at``-th write is interrupted (``KeyboardInterrupt``): ``after``
    the bytes were taken -- what a Ctrl-C arriving during the write system call does, as
    Python handles it once ``write()`` has returned -- or before any of them were."""

    def __init__(self, at: int, after: bool = True, seekable: bool = True):
        super().__init__()
        self.at, self.after, self._seekable, self.writes = at, after, seekable, 0

    def write(self, data: Any) -> int:
        self.writes += 1
        if self.writes == self.at and not self.after:
            raise KeyboardInterrupt
        n = super().write(data)
        if self.writes == self.at:
            raise KeyboardInterrupt
        return n

    def seekable(self) -> bool:
        return self._seekable


def _interrupted_batch(sink: Any, archive: bytes) -> Tuple[BatchJob, bool]:
    """``gnnote batch``'s old Ctrl-C handling: catch the interrupt and finish the output."""
    job = BatchJob(ZipSource(archive, "Notes.zip"), Options(target="notability"), sink)
    interrupted = False
    try:
        while job.step() is not None:
            pass
    except KeyboardInterrupt:
        interrupted = True
    return job, interrupted


def test_zip_writer_finds_its_place_again_after_an_interrupted_write() -> None:
    """The reviewer's case: an interrupt right after a write leaves the writer's count of the
    bytes short, and offsets written after it would be wrong.  A seekable sink is asked where
    it is; the output stays a valid ZIP at whichever write the interrupt comes."""
    archive = _zip({"A/a.goodnotes": _note("goodnotes", "a"), "A/b.goodnotes": _note("goodnotes", "b"),
                    "B/c.note": _note("notability", "c"), "B/d.xopp": _note("xournalpp", "d")})
    plain = _InterruptedSink(at=0)
    job, interrupted = _interrupted_batch(plain, archive)
    total = plain.writes  # the writes of the notes (finish() writes the report and the directory)
    job.finish()
    assert not interrupted and total == 8  # a local header and the data for each of the four notes
    for after in (True, False):
        for at in range(1, total + 1):
            sink = _InterruptedSink(at, after)
            job, interrupted = _interrupted_batch(sink, archive)
            assert interrupted
            result = job.finish(cancelled=True)
            zf = _out(sink.getvalue())  # testzip() finds no error
            done = [r.output for r in result.items if r.status in ("converted", "copied")]
            assert zf.namelist() == done + [REPORT_NAME], (after, at)
            for name in zf.namelist():
                zf.read(name)
            assert "not converted: the batch was cancelled" in zf.read(REPORT_NAME).decode()


def test_zip_writer_that_cannot_tell_refuses_to_go_on_after_an_interrupted_write() -> None:
    """A sink that cannot say where it is (a socket, a JS callback): rather than write offsets
    that may be wrong, finishing fails with OutputError."""
    archive = _zip({"A/a.goodnotes": _note("goodnotes", "a"), "A/b.goodnotes": _note("goodnotes", "b")})
    for after in (True, False):
        sink = _InterruptedSink(3, after, seekable=False)
        job, interrupted = _interrupted_batch(sink, archive)
        assert interrupted
        with pytest.raises(batch.OutputError, match="interrupted while it was being written"):
            job.finish(cancelled=True)
        job.close()
    # a writer that was never interrupted closes as before on such a sink
    w = ZipStreamWriter(WriteOnly())
    w.add("a.txt", b"a")
    w.close()


def test_zip_package_and_read_input(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pkg = tmp_path / "Week 1.cnote"
    pkg.mkdir()
    (pkg / "manifest.cnm").write_bytes(b"{}")
    (pkg / "sub").mkdir()
    (pkg / "sub" / "0.cpage").write_bytes(b"[]")
    data = read_input(pkg)
    assert zipfile.ZipFile(io.BytesIO(data)).namelist() == ["Week 1.cnote/manifest.cnm", "Week 1.cnote/sub/0.cpage"]
    os.utime(pkg / "manifest.cnm", (1_000_000_000, 1_000_000_000))
    assert read_input(pkg) == data  # deterministic: file times do not leak in
    monkeypatch.setattr("gnnote.cli.MAX_PACKAGE_BYTES", 3)
    with pytest.raises(OSError, match="larger than 0 MB"):
        read_input(pkg)
    assert MAX_PACKAGE_BYTES == 1024 * 1024 * 1024


# --------------------------------------------------------------------------- real samples

def _sample_archive(samples: Any) -> Tuple[bytes, Dict[str, Tuple[str, bytes]]]:
    """An archive of real notes of every app available, and what each item is converted from."""
    members: List[Tuple[str, bytes]] = []
    direct: Dict[str, Tuple[str, bytes]] = {}  # item path -> (file name, bytes the single-file path gets)

    def add(path: str, data: bytes) -> None:
        members.append((path, data))
        direct[path] = (path.rsplit("/", 1)[-1], data)

    def attempt(fn: Callable[[], None]) -> None:
        try:
            fn()
        except pytest.skip.Exception:
            pass

    def goodnotes() -> None:
        files = {p.name: p for p in samples.goodnotes_files()}
        for name in ("Test5.goodnotes", "Test9.goodnotes", "ex2.goodnotes"):
            if name in files:
                add(f"Notes/Biology/{name}", files[name].read_bytes())
                pdf = files[name].with_suffix(".pdf")
                if pdf.is_file():
                    members.append((f"Notes/Biology/{pdf.name}", pdf.read_bytes()))  # its export: skipped

    def notability() -> None:
        add("Notes/Math/example.note", samples.notability_template().read_bytes())

    def collanote() -> None:
        notes = samples.collanote_notes()
        files = [p for p in notes if p.is_file()]
        if files:
            add(f"Notes/Semiconductor/{files[0].name}", files[0].read_bytes())
        folders = [p for p in notes if p.is_dir()]
        if folders:
            base = folders[0]
            for path in sorted(base.rglob("*")):
                if path.is_file():
                    members.append((f"Notes/Semiconductor/{base.name}/{path.relative_to(base).as_posix()}",
                                    path.read_bytes()))
            direct[f"Notes/Semiconductor/{base.name}"] = (base.name, read_input(base))

    def samsung() -> None:
        add("Notes/Phone/basic.sdocx", samples.pinned_file("01-basic-formatting.sdocx").read_bytes())
        image = samples.pinned_file("03-image-placement.sdocx").read_bytes()
        folder = _members(image, "Image placement/")
        members.extend(("Notes/Phone/" + n, d) for n, d in folder)
        direct["Notes/Phone/Image placement"] = ("Image placement", _zip(folder, zipfile.ZIP_STORED))

    def onenote() -> None:
        base = samples.repo("onenote.rs") / "crates/parser/tests/samples/joplin/Notebook created on OneNote App"
        entries = [(f"{base.name}/{p.relative_to(base).as_posix()}", p.read_bytes())
                   for p in sorted(base.rglob("*")) if p.is_file()]
        if not entries:
            pytest.skip("no notebook")
        members.extend(("Notes/OneNote/" + n, d) for n, d in entries)
        direct[f"Notes/OneNote/{base.name}"] = (base.name, _zip(entries, zipfile.ZIP_STORED))
        ink = samples.repo("joplin") / "packages/onenote-converter/test-data/ink.one"
        if ink.is_file():
            add("Notes/OneNote/ink.one", ink.read_bytes())

    def others() -> None:
        for path in samples.remarkable_documents()[:1] + samples.saber_files()[:1]:
            add(f"Notes/Other/{path.name}", path.read_bytes())

    def xournal() -> None:
        packaged = [p for p in samples.xournalpp_files() if "packaged_xopp" in p.parts and p.stat().st_size < 100_000]
        inner = _zip([(f"Xournal/{p.parent.name}-{p.name}", p.read_bytes()) for p in packaged[:3]])
        members.append(("Notes/Xournal.zip", inner))
        for p in packaged[:3]:
            direct[f"Notes/Xournal/Xournal/{p.parent.name}-{p.name}"] = (f"{p.parent.name}-{p.name}", p.read_bytes())

    for fn in (goodnotes, notability, collanote, samsung, onenote, others, xournal):
        attempt(fn)
    if len(direct) < 3:
        pytest.skip("too few reference samples available")
    members += [("Notes/.DS_Store", b"x"), ("__MACOSX/Notes/._x", b"x"), ("Notes/todo.txt", b"x")]
    return _zip(members), direct


def test_archive_of_real_notes_converts_like_the_single_file_path(samples: Any) -> None:
    """Every note of an archive of real samples (GoodNotes, Notability, CollaNote files and
    package folders, Samsung Notes files and note folders, a OneNote notebook folder and a
    section, reMarkable, Saber, a nested ZIP of Xournal++ files) converts exactly as the
    single-file path converts the same note."""
    data, direct = _sample_archive(samples)
    assert classify_zip(data, "Notes.zip") == "archive"
    summary = inspect(ZipSource(data, "Notes.zip"), "notability")
    assert sorted(i["path"] for i in summary["items"]) == sorted(direct)
    out, result = convert_batch_bytes(data, "Notes.zip", Options(target="notability"))
    zf = _out(out)
    for record in result.items:
        name, blob = direct[record.path]
        if record.format == "notability":
            assert record.status == "copied" and zf.read(record.output) == blob
            continue
        single = convert(blob, name, Options(target="notability"))
        assert record.status == "converted", (record.path, record.error)
        assert (record.format, record.stats, record.warnings) == (single.source_format, single.stats,
                                                                  single.warnings), record.path
        # the writers stamp their notes with times and random ids: compare what reads back
        assert document_stats(read_note(zf.read(record.output))) == document_stats(read_note(single.data))
        assert record.output.rsplit("/", 1)[-1] == single.filename, record.path
    assert result.totals["failed"] == 0
    assert result.skipped.get(".txt") == 1 and result.ignored == 2


# --------------------------------------------------------------------------- CLI

def run_cli(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    return subprocess.run([sys.executable, "-m", "gnnote", *args], capture_output=True, text=True, env=env,
                          cwd=str(ROOT), timeout=600)


def test_cli_batch_zip_input_default_output(tmp_path: Path) -> None:
    src = tmp_path / "Notes.zip"
    src.write_bytes(_mixed_archive())
    proc = run_cli("batch", str(src), "--to", "notability")
    assert proc.returncode == 1, proc.stderr  # broken.goodnotes failed
    out = tmp_path / "Notes (Notability).zip"
    names = _out(out.read_bytes()).namelist()
    assert "Notes/Math/Week 1.note" in names and REPORT_NAME in names
    assert not (tmp_path / "Notes (Notability).zip.part").exists()
    assert "ok    Notes/Biology/Lab.xopp -> Notes/Biology/Lab.note" in proc.stdout
    assert "copy  Notes/Math/Algebra.note -> Notes/Math/Algebra.note" in proc.stdout
    assert "FAIL  Notes/Math/broken.goodnotes: not a .goodnotes file" in proc.stdout
    assert "9 converted, 1 copied, 1 failed, 4 files skipped (2 .txt, 1 .jpg, 1 .pdf)" in proc.stdout
    assert f"wrote {out}" in proc.stdout
    # the same archive without the broken note exits 0; --zip names the output
    data = _zip([(n, d) for n, d in _members(_mixed_archive()) if "broken" not in n])
    src.write_bytes(data)
    assert main(["batch", str(src), "--to", "goodnotes", "--zip", str(tmp_path / "o" / "x.zip")]) == 0
    assert "Notes/Math/Algebra.goodnotes" in _out((tmp_path / "o" / "x.zip").read_bytes()).namelist()


def test_cli_batch_zip_input_into_a_directory(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    src = tmp_path / "Notes.zip"
    src.write_bytes(_zip({"A/a.goodnotes": _note("goodnotes"), "B/b.note": _note("notability")}))
    assert main(["batch", str(src), "-o", str(tmp_path / "out"), "--to", "notability"]) == 0
    files = sorted(p.relative_to(tmp_path / "out").as_posix() for p in (tmp_path / "out").rglob("*") if p.is_file())
    assert files == ["A/a.note", "B/b.note", REPORT_NAME]
    assert "wrote into" in capsys.readouterr().out
    # no target: the default for each app (GoodNotes -> Notability, Notability -> GoodNotes)
    assert main(["batch", str(src), "--zip", str(tmp_path / "d.zip")]) == 0
    assert sorted(_out((tmp_path / "d.zip").read_bytes()).namelist()) == ["A/a.note", "B/b.goodnotes", REPORT_NAME]
    assert main(["batch", str(src)]) == 0
    assert (tmp_path / "Notes (converted).zip").is_file()


def test_cli_batch_directory_recursive(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    src = tmp_path / "notes"
    (src / "Bio" / "Deep").mkdir(parents=True)
    (src / "top.goodnotes").write_bytes(_note("goodnotes", "top"))
    (src / "Bio" / "lab.xopp").write_bytes(_note("xournalpp", "lab"))
    (src / "Bio" / "Deep" / "old.note").write_bytes(_note("notability", "old"))
    (src / "Bio" / "readme.txt").write_text("x")
    # -r into OUTDIR: sub-folders mirrored, notes already in the target format copied, a report
    assert main(["batch", str(src), "-r", "-o", str(tmp_path / "out"), "--to", "notability"]) == 0
    out_files = sorted(p.relative_to(tmp_path / "out").as_posix() for p in (tmp_path / "out").rglob("*")
                       if p.is_file())
    assert out_files == ["Bio/Deep/old.note", "Bio/lab.note", REPORT_NAME, "top.note"]
    text = capsys.readouterr().out
    assert "2 converted, 1 copied, 0 failed, 1 files skipped (1 .txt)" in text
    # -r in place: next to each input, nothing copied, no report
    assert main(["batch", str(src), "-r", "--to", "goodnotes"]) == 0
    assert (src / "Bio" / "Deep" / "old.goodnotes").is_file() and (src / "Bio" / "lab.goodnotes").is_file()
    assert not (src / REPORT_NAME).exists() and not (src / "top (2).goodnotes").exists()
    # --zip without -r: the top level only; the output ZIP inside DIR is not read back
    assert main(["batch", str(src), "--zip", str(src / "all.zip"), "--to", "notability"]) == 0
    assert sorted(_out((src / "all.zip").read_bytes()).namelist()) == [REPORT_NAME, "top.note"]
    assert main(["batch", str(src), "-r", "--zip", str(src / "all.zip"), "--to", "notability"]) == 0
    names = _out((src / "all.zip").read_bytes()).namelist()
    assert "all.note" not in names and "Bio/Deep/old.note" in names
    # the directory case without -r / --zip is unchanged (top level, files of the target format left alone)
    capsys.readouterr()
    assert main(["batch", str(src), "--to", "notability", "-o", str(tmp_path / "flat")]) == 0
    assert sorted(p.name for p in (tmp_path / "flat").iterdir()) == ["top.note"]
    assert "1 converted, 0 failed" in capsys.readouterr().out


def _locale(monkeypatch: pytest.MonkeyPatch, lang: str) -> None:
    for name in ("LC_ALL", "LC_CTYPE", "LANGUAGE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LANG", lang)


def test_cli_batch_reads_dos_names_in_the_systems_code_page(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "Notes.zip"
    src.write_bytes(_dos_zip(["Ľubica.goodnotes", "Poznámky/Prednáška č. 1.goodnotes"], "cp852"))
    out = tmp_path / "out.zip"
    _locale(monkeypatch, "sk_SK.UTF-8")
    assert main(["batch", str(src), "--to", "notability", "--zip", str(out)]) == 0
    text = capsys.readouterr()
    assert "note: Notes.zip: file names not marked as UTF-8 were read in code page 852 (Central European)" in text.err
    assert "ok    Poznámky/Prednáška č. 1.goodnotes -> Poznámky/Prednáška č. 1.note" in text.out
    assert _out(out.read_bytes()).namelist() == ["Poznámky/Prednáška č. 1.note", "Ľubica.note", REPORT_NAME]
    # an English system has nothing to say about the one ambiguous name: the evidence of the
    # other one, in the same archive, still reads both in 852
    _locale(monkeypatch, "C")
    assert main(["batch", str(src), "--to", "notability", "--zip", str(out)]) == 0
    assert _out(out.read_bytes()).namelist() == ["Poznámky/Prednáška č. 1.note", "Ľubica.note", REPORT_NAME]
    capsys.readouterr()
    # --name-encoding reads every such name in the code page given, without guessing
    src.write_bytes(_dos_zip(["Лекция.goodnotes"], "cp866"))
    assert main(["batch", str(src), "--to", "notability", "--zip", str(out), "--name-encoding", "866"]) == 0
    assert _out(out.read_bytes()).namelist() == ["Лекция.note", REPORT_NAME]
    assert main(["batch", str(src), "--to", "notability", "--zip", str(out), "--name-encoding", "CP852"]) == 0
    assert _out(out.read_bytes()).namelist() == ["Лекция".encode("cp866").decode("cp852") + ".note", REPORT_NAME]
    capsys.readouterr()
    assert main(["batch", str(src), "--name-encoding", "no-such-page"]) == 2
    assert "unknown code page 'no-such-page'" in capsys.readouterr().err


def test_cli_system_code_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    import ctypes

    from gnnote import cli

    _locale(monkeypatch, "uk_UA.UTF-8")
    assert cli._system_name_encodings() == ("cp866", "cp1125")
    monkeypatch.setenv("LC_CTYPE", "C.UTF-8")  # what Python sets for the C locale says nothing
    monkeypatch.setenv("LANGUAGE", "cs:en")
    assert cli._system_name_encodings() == ("cp866", "cp1125", "cp852", "cp437")
    monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")
    assert cli._system_name_encodings()[0] == "cp850"

    class Kernel32:
        @staticmethod
        def GetOEMCP() -> int:
            return 852

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", type("WinDLL", (), {"kernel32": Kernel32})(), raising=False)
    assert cli._system_name_encodings() == ("cp852",)  # Windows: its own OEM code page
    monkeypatch.delattr(ctypes, "windll")
    assert cli._system_name_encodings()[0] == "cp850"  # no kernel32: the locale


def test_cli_batch_usage_and_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    src = tmp_path / "Notes.zip"
    src.write_bytes(_zip({"a.goodnotes": _note("goodnotes")}))
    assert main(["batch", str(src), "--zip", "x.zip", "-o", "y"]) == 2
    assert "not both" in capsys.readouterr().err
    note = tmp_path / "single.goodnotes"
    note.write_bytes(_note("goodnotes"))
    assert main(["batch", str(note)]) == 1
    assert "gnnote convert" in capsys.readouterr().err
    other = tmp_path / "file.txt"
    other.write_text("x")
    assert main(["batch", str(other)]) == 1
    assert "not a directory or a ZIP archive" in capsys.readouterr().err
    assert main(["batch", str(src), "--zip", str(src)]) == 1
    assert "would overwrite the input" in capsys.readouterr().err
    # a file where a folder should be: refused before anything is read (V6-02)
    assert main(["batch", str(src), "--zip", str(other / "x.zip")]) == 2
    assert f"{other} is a file, not a folder" in capsys.readouterr().err
    assert not list(tmp_path.glob("**/*.part"))
    bomb = tmp_path / "many.zip"
    bomb.write_bytes(_zip({f"f{i}.txt": b"" for i in range(5)}))
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("gnnote.batch.Limits", lambda: Limits(max_members=3))
        assert main(["batch", str(bomb)]) == 1
    assert "lists 5 files" in capsys.readouterr().err
    proc = run_cli("batch", "--help")
    assert proc.returncode == 0 and "--recursive" in proc.stdout and "--zip" in proc.stdout


# --------------------------------------------------------------------------- review regressions

def _tree(root: Path) -> Dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_cli_batch_in_place_twice_changes_nothing_and_never_overwrites(tmp_path: Path,
                                                                       capsys: pytest.CaptureFixture[str]) -> None:
    """``gnnote batch DIR -r`` writes next to the inputs: a second run must change nothing, and a
    note the user already has under an output name must never be overwritten."""
    src = tmp_path / "notes"
    (src / "Bio").mkdir(parents=True)
    (src / "Sub").mkdir()
    (src / "Bio" / "Lecture.goodnotes").write_bytes(_note("goodnotes", "Lecture"))
    (src / "Bio" / "Lab.goodnotes").write_bytes(_note("goodnotes", "Lab"))
    theirs = _note("notability", "theirs")
    (src / "Sub" / "Y.goodnotes").write_bytes(_note("goodnotes", "Y"))
    (src / "Sub" / "Y.note").write_bytes(theirs)  # another note under the output name
    (src / "Sub" / "Z.note").write_bytes(_note("notability", "Z"))  # already in the target format
    before = _tree(src)
    assert main(["batch", str(src), "-r", "--to", "notability"]) == 0
    first = capsys.readouterr()
    after_one = _tree(src)
    assert sorted(set(after_one) - set(before)) == ["Bio/Lab.note", "Bio/Lecture.note"]
    assert all(after_one[k] == v for k, v in before.items())  # nothing that was there changed
    assert (src / "Sub" / "Y.note").read_bytes() == theirs
    assert "Sub/Z.note" not in first.out  # left alone, not "copied" onto itself
    assert "2 note(s) already in the target format were left as they are" in first.out  # Y.note, Z.note
    assert "Sub/Y.goodnotes -> Sub/Y.note" in first.err and "nothing is overwritten" in first.err
    for _ in range(2):
        assert main(["batch", str(src), "-r", "--to", "notability"]) == 0
        again = capsys.readouterr()
        assert _tree(src) == after_one  # idempotent: no "(2)" copies, no failures
        assert "nothing to convert" in again.out and "FAIL" not in again.out
        assert "3 note(s) were not converted again" in again.out
    # without --to every app goes to its default (GoodNotes <-> Notability): the swap does not ping-pong
    other = tmp_path / "swap"
    other.mkdir()
    (other / "A.goodnotes").write_bytes(_note("goodnotes", "A"))
    (other / "B.note").write_bytes(_note("notability", "B"))
    assert main(["batch", str(other), "-r"]) == 0
    swapped = _tree(other)
    assert sorted(swapped) == ["A.goodnotes", "A.note", "B.goodnotes", "B.note"]
    assert main(["batch", str(other), "-r"]) == 0
    assert _tree(other) == swapped
    # --to pdf next to the PDF exports a notes folder has: the export is kept, the note is left
    pdfs = tmp_path / "pdfs"
    pdfs.mkdir()
    export = _note("pdf", "export")
    (pdfs / "Lecture.goodnotes").write_bytes(_note("goodnotes", "Lecture"))
    (pdfs / "Lecture.pdf").write_bytes(export)
    (pdfs / "Other.goodnotes").write_bytes(_note("goodnotes", "Other"))
    assert main(["batch", str(pdfs), "-r", "--to", "pdf"]) == 0
    assert (pdfs / "Lecture.pdf").read_bytes() == export and (pdfs / "Other.pdf").is_file()
    assert sorted(_tree(pdfs)) == ["Lecture.goodnotes", "Lecture.pdf", "Other.goodnotes", "Other.pdf"]


def test_in_place_plan_and_a_writer_that_never_overwrites(tmp_path: Path) -> None:
    mine = _note("notability")
    (tmp_path / "A.goodnotes").write_bytes(_note("goodnotes"))
    (tmp_path / "A.xopp").write_bytes(_note("xournalpp"))  # the same output name as A.goodnotes
    (tmp_path / "B.note").write_bytes(mine)
    (tmp_path / "C (2).note").write_bytes(b"someone's file")
    (tmp_path / "C.goodnotes").write_bytes(_note("goodnotes"))
    (tmp_path / "C.xopp").write_bytes(_note("xournalpp"))
    plan = plan_batch(DirectorySource(tmp_path), "notability", in_place=True)
    outputs = {i.path: i.output for i in plan.items}
    # named apart from each other and from every file there ("C (2).note" is taken)
    assert outputs == {"A.goodnotes": "A.note", "A.xopp": "A (2).note", "C.goodnotes": "C.note",
                       "C.xopp": "C (3).note"}
    # B.note and "C (2).note" have the target's extension: left alone
    assert plan.present == 2 and plan.existing == 0 and all(i.action == "convert" for i in plan.items)
    summary = plan.to_dict()
    assert summary["present"] == 2 and summary["existing"] == 0
    writer = batch.DirectoryWriter(tmp_path, overwrite=False)
    with pytest.raises(batch._ItemFailure, match="already there; it was not overwritten"):
        writer.add("B.note", b"x")
    assert (tmp_path / "B.note").read_bytes() == mine
    batch.DirectoryWriter(tmp_path).add("new/B.note", b"x")  # -o OUTDIR overwrites, as before
    batch.DirectoryWriter(tmp_path).add("new/B.note", b"y")
    assert (tmp_path / "new" / "B.note").read_bytes() == b"y"


def _nested_archive(count: int = 3, method: int = zipfile.ZIP_DEFLATED) -> bytes:
    """An outer archive with ``count`` compressed archives of notes inside, and a real folder
    called like one of them (its notes sort among the nested archive's)."""
    gn = _note("goodnotes")
    members: List[Tuple[str, bytes]] = []
    for i in range(count):
        inner = _zip({f"n{i}a.goodnotes": gn, f"sub/n{i}b.goodnotes": gn, "filler.bin": os.urandom(50_000)}, method)
        members.append((f"Backups/B{i}.zip", inner))
    members += [("Backups/B0/a.goodnotes", gn), ("Backups/B0/z.goodnotes", gn), ("top.goodnotes", gn)]
    return _zip(members, method)


def test_nested_archives_are_open_one_at_a_time() -> None:
    """A nested archive is released right after it is planned and opened again only while its
    notes are converted (they are kept together), so memory follows one archive, not all."""
    data = _nested_archive()
    plan = plan_batch(ZipSource(data, "In.zip"), "notability")
    assert len(plan.nested) == 3 and not any(n.is_open for n in plan.nested)
    assert [i.path for i in plan.items] == [
        "Backups/B0/n0a.goodnotes", "Backups/B0/sub/n0b.goodnotes",  # B0.zip's notes together ...
        "Backups/B0/a.goodnotes", "Backups/B0/z.goodnotes",  # ... then the real folder B0/
        "Backups/B1/n1a.goodnotes", "Backups/B1/sub/n1b.goodnotes",
        "Backups/B2/n2a.goodnotes", "Backups/B2/sub/n2b.goodnotes", "top.goodnotes"]
    opened: List[str] = []
    real_reopen = batch.NestedZip.reopen

    def counting(self: batch.NestedZip, check: Any = None) -> None:
        if not self.is_open:
            opened.append(self.name)
        real_reopen(self, check)

    open_at_once: List[int] = []
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(batch.NestedZip, "reopen", counting)
        job = BatchJob(plan=plan, options=Options(target="notability"), sink=WriteOnly(),
                       progress=lambda *a: open_at_once.append(sum(n.is_open for n in plan.nested)))
        result = job.run()
    assert result.totals["converted"] == 9 and result.totals["failed"] == 0
    assert opened == ["B0.zip", "B1.zip", "B2.zip"]  # each one once
    assert max(open_at_once) == 1 and plan.nested == []
    assert [r.path for r in result.items] == [i.path for i in plan.items]
    # nothing stays open after a batch that stopped early either
    plan2 = plan_batch(ZipSource(data, "In.zip"), "notability")
    nested = list(plan2.nested)
    job = BatchJob(plan=plan2, options=Options(target="notability"), sink=WriteOnly())
    job.step()
    assert sum(n.is_open for n in nested) == 1
    job.close()
    assert not any(n.is_open for n in nested)


def test_a_nested_archive_that_cannot_be_opened_again_fails_its_notes_once() -> None:
    gn = _note("goodnotes")
    inner = _zip({"a.goodnotes": gn, "b.goodnotes": gn})
    files = [("Notes/In.zip", inner), ("Notes/c.goodnotes", gn)]
    reads: Dict[str, int] = {}
    swapped = {"done": False}

    def reader(name: str, blob: bytes) -> Callable[[int, int], bytes]:
        def read(start: int, end: int) -> bytes:
            reads[name] = reads.get(name, 0) + 1
            if name.endswith(".zip") and swapped["done"]:
                return (b"\0" * len(blob))[start:end]  # the file changed after planning
            return blob[start:end]
        return read

    source = FileListSource([(n, len(b), reader(n, b)) for n, b in files], "Notes")
    plan = plan_batch(source, "notability")
    assert [i.path for i in plan.items] == ["Notes/c.goodnotes", "Notes/In/a.goodnotes", "Notes/In/b.goodnotes"]
    swapped["done"] = True
    before = reads["Notes/In.zip"]
    result = BatchJob(plan=plan, options=Options(target="notability"), sink=WriteOnly()).run()
    got = [(r.path, r.status, r.code) for r in result.items]
    assert got == [("Notes/c.goodnotes", "converted", None), ("Notes/In/a.goodnotes", "failed", "unreadable"),
                   ("Notes/In/b.goodnotes", "failed", "unreadable")]
    assert "In.zip" in result.items[1].error and "again" in result.items[1].error
    assert result.items[1].error == result.items[2].error
    assert reads["Notes/In.zip"] - before <= 64  # tried once, not once per note


def test_compressed_nested_archive_limits() -> None:
    """A compressed archive inside the input is inflated into a temporary file: on disk in
    CPython (only the total budget applies, not the size of one note), capped where the
    temporary files live in memory (the browser sets max_nested_bytes)."""
    gn = _note("goodnotes")
    inner = _zip({"a.goodnotes": gn, "b.goodnotes": gn, "pad.bin": bytes(200_000)}, zipfile.ZIP_STORED)
    data = _zip({"Old.zip": inner, "c.goodnotes": gn})
    plan = plan_batch(ZipSource(data, "In.zip"), "notability", limits=Limits(max_item_bytes=100_000))
    assert [i.path for i in plan.items] == ["c.goodnotes", "Old/a.goodnotes", "Old/b.goodnotes"] or \
        sorted(i.path for i in plan.items) == ["c.goodnotes", "Old/a.goodnotes", "Old/b.goodnotes"]
    assert plan.notes == []
    capped = plan_batch(ZipSource(data, "In.zip"), "notability", limits=Limits(max_nested_bytes=100_000))
    assert [i.path for i in capped.items] == ["c.goodnotes"] and capped.skipped == {".zip": 1}
    assert capped.notes == ["Old.zip: the ZIP archive is 1 MB unpacked; archives inside the input are opened up to "
                            "1 MB here (gnnote batch on a computer opens larger ones)"]
    # a stored nested archive is read in place, whatever its size
    stored = plan_batch(ZipSource(_zip({"Old.zip": inner}, zipfile.ZIP_STORED), "In.zip"), "notability",
                        limits=Limits(max_nested_bytes=100_000))
    assert sorted(i.path for i in stored.items) == ["Old/a.goodnotes", "Old/b.goodnotes"]


def test_a_single_note_zip_one_level_deeper_than_archives_are_expanded() -> None:
    gn = _note("goodnotes")
    level2 = _zip({"Notebook.zip": _collanote("Notebook"), "Inner.zip": _zip({"x.goodnotes": gn, "y.goodnotes": gn}),
                   "two.goodnotes": gn})
    level1 = _zip({"Backup.zip": level2, "one.goodnotes": gn})
    plan = plan_batch(ZipSource(_zip({"Outer.zip": level1}), "In.zip"), "notability")
    got = {i.path: (i.kind, i.format) for i in plan.items}
    assert got == {"Outer/Backup/Notebook.zip": ("zip", "collanote"), "Outer/Backup/two.goodnotes": ("file", "goodnotes"),
                   "Outer/one.goodnotes": ("file", "goodnotes")}
    assert plan.notes == ["Outer/Backup/Inner.zip: ZIP archives nested more than 2 levels deep are not opened"]
    out = io.BytesIO()
    result = BatchJob(plan=plan, options=Options(target="notability"), sink=out).run()
    assert result.totals["converted"] == 3 and "Outer/Backup/Notebook.note" in _out(out.getvalue()).namelist()


def test_budget_folder_depth_and_count() -> None:
    gn = _note("goodnotes")
    deep = "/".join(["d"] * 5) + "/deep.goodnotes"
    members = {deep: gn, "a/b/ok.goodnotes": gn, "top.goodnotes": gn}
    plan = plan_batch(ZipSource(_zip(members), "In.zip"), "notability", limits=Limits(max_folder_depth=4))
    assert sorted(i.path for i in plan.items) == ["a/b/ok.goodnotes", "top.goodnotes"]
    assert plan.notes == ["1 file(s) in more than 4 levels of folders were skipped"]
    many = {f"f{i}/x.goodnotes": gn for i in range(6)}
    plan = plan_batch(ZipSource(_zip(many), "In.zip"), "notability", limits=Limits(max_folders=4))
    assert [i.path for i in plan.items] == ["f0/x.goodnotes", "f1/x.goodnotes", "f2/x.goodnotes", "f3/x.goodnotes"]
    assert plan.notes == ["2 file(s) in folders beyond the first 4 were skipped"]
    # classification is not slowed down by hostile depth: paths deeper than the limit are not walked
    hostile = io.BytesIO()
    with zipfile.ZipFile(hostile, "w", zipfile.ZIP_STORED) as zf:
        for i in range(2000):
            zf.writestr(f"{i:05d}" + "/a" * 500 + ".goodnotes", b"")
        zf.writestr("x.one", b"")
    import time
    started = time.monotonic()
    assert classify_zip(hostile.getvalue(), "deep.zip") == "note"  # only x.one is left: one note
    plan = plan_batch(ZipSource(hostile.getvalue(), "deep.zip"), "notability")
    assert time.monotonic() - started < 20
    assert "2000 file(s) in more than 64 levels of folders were skipped" in plan.notes


def test_budget_members_count_across_nested_archives_and_shared_data() -> None:
    gn = _note("goodnotes")
    inner = _zip({f"n{i}.goodnotes": gn for i in range(4)}, zipfile.ZIP_STORED)
    data = _zip({"A.zip": inner, "B.zip": inner, "top.goodnotes": gn}, zipfile.ZIP_STORED)
    plan = plan_batch(ZipSource(data, "In.zip"), "notability", limits=Limits(max_members=8))
    assert sorted(i.path for i in plan.items) == ["A/n0.goodnotes", "A/n1.goodnotes", "A/n2.goodnotes",
                                                  "A/n3.goodnotes", "top.goodnotes"]
    assert plan.notes == ["B.zip: not opened, the input and the archives inside it list more than 8 files in all"]
    # the same stored bytes listed under several names (a crafted central directory) open once
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("A.zip", inner)
    info = zipfile.ZipFile(io.BytesIO(raw.getvalue())).getinfo("A.zip")
    body = raw.getvalue()
    cd_start = body.rfind(b"PK\x01\x02")
    eocd = body.rfind(b"PK\x05\x06")
    record = body[cd_start:eocd]
    copies = [record] + [record.replace(b"A.zip", f"{c}.zip".encode()) for c in "BCD"]
    directory = b"".join(copies)
    end = bytearray(body[eocd:])
    struct.pack_into("<HHII", end, 8, len(copies), len(copies), len(directory), cd_start)
    crafted = body[:cd_start] + directory + bytes(end)
    assert info.header_offset == 0
    plan = plan_batch(ZipSource(crafted, "In.zip"), "notability")
    assert sorted(i.path for i in plan.items) == ["A/n0.goodnotes", "A/n1.goodnotes", "A/n2.goodnotes",
                                                  "A/n3.goodnotes"]
    assert plan.notes == [f"{c}.zip: not opened, it is the same data as A.zip" for c in "BCD"]


def test_onenote_notebook_without_its_toc_stays_one_note() -> None:
    """A notebook folder whose ``.onetoc2`` was lost (tools that leave out hidden files drop the
    dotfile) is still one note: its sections plus the recycle bin every notebook has.  The
    recycle bin is never a note of its own."""
    files = [("aaa/Quick Notes.one", b"x"), ("aaa/Second.one", b"x"),
             ("aaa/OneNote_RecycleBin/OneNote_DeletedPages.one", b"x"),
             ("aaa/OneNote_RecycleBin/OneNote_RecycleBin.onetoc2", b"x")]
    plan = plan_batch(FileListSource(files, "Lib"), "notability")
    assert [(i.path, i.kind, i.format, len(i.entries)) for i in plan.items] == [("aaa", "package", "onenote", 4)]
    assert classify_zip(_zip(dict(files)), "aaa.zip") == "note"
    # a recycle bin with no notebook around it (its pages were deleted): ignored, not a note
    lone = [("Trash/OneNote_RecycleBin/OneNote_DeletedPages.one", b"x"),
            ("Trash/OneNote_RecycleBin/OneNote_RecycleBin.onetoc2", b"x"), ("Loose.one", b"x")]
    plan = plan_batch(FileListSource(lone, "Lib"), "notability")
    assert [i.path for i in plan.items] == ["Loose.one"] and plan.ignored == 2 and plan.skipped == {}
    # a notebook with its TOC keeps its recycle bin inside, as before
    with_toc = files + [("aaa/Open Notebook.onetoc2", b"x")]
    plan = plan_batch(FileListSource(with_toc, "Lib"), "notability")
    assert [(i.path, len(i.entries)) for i in plan.items] == [("aaa", 5)]


def test_onenote_sample_notebook_without_its_toc_converts_like_the_single_file_path(samples: Any) -> None:
    folder = samples.repo("onenote.rs") / "crates/parser/tests/samples/joplin/aaa"
    files = [(f"aaa/{p.relative_to(folder).as_posix()}", p.read_bytes()) for p in sorted(folder.rglob("*"))
             if p.is_file() and p.relative_to(folder).as_posix() != ".onetoc2"]  # the notebook's TOC lost
    assert any("OneNote_RecycleBin" in n for n, _ in files) and not any(n == "aaa/.onetoc2" for n, _ in files)
    data = _zip(files)
    assert classify_zip(data, "aaa-notoc.zip") == "note"
    single = convert(data, "aaa-notoc.zip", Options(target="notability"))
    out, result = convert_batch_bytes(_zip(files + [("other/x.goodnotes", _note("goodnotes"))]), "Lib.zip",
                                      Options(target="notability"))
    record = next(r for r in result.items if r.path == "aaa")
    assert record.status == "converted" and record.stats["pages"] == single.stats["pages"]
    assert any("recycle bin" in w for w in record.warnings)
    assert not any("RecycleBin" in r.path for r in result.items)


def test_report_and_cli_escape_control_characters_in_names(tmp_path: Path) -> None:
    gn = _note("goodnotes")
    evil = "Notes/a\x1b]0;PWNED\x07\x1b[2J.goodnotes"
    forged = "Notes/b\nconverted  forged.goodnotes -> forged.note.goodnotes"
    bidi = "Notes/Lec‮eton.goodnotes"
    src = tmp_path / "esc.zip"
    src.write_bytes(_zip({evil: gn, forged: gn, bidi: gn}))
    proc = run_cli("batch", str(src), "--to", "notability", "--zip", str(tmp_path / "out.zip"))
    assert proc.returncode == 0, proc.stderr
    assert "\x1b" not in proc.stdout and "\x07" not in proc.stdout and "‮" not in proc.stdout
    assert "Notes/a\\x1b]0;PWNED\\x07\\x1b[2J.goodnotes" in proc.stdout
    assert not any(line.startswith("converted  forged") for line in proc.stdout.splitlines())
    assert len([line for line in proc.stdout.splitlines() if line.startswith("ok ")]) == 3
    zf = _out((tmp_path / "out.zip").read_bytes())
    report = zf.read(REPORT_NAME).decode("utf-8")
    assert "\x1b" not in report and "‮" not in report and "Lec\\u202eeton.goodnotes" in report
    assert len([line for line in report.splitlines() if line.startswith("converted")]) == 3
    # output names lose control and bidirectional characters altogether
    assert set(zf.namelist()) == {REPORT_NAME, "Notes/Leceton.note", "Notes/a]0;PWNED[2J.note",
                                  "Notes/bconverted  forged.goodnotes -_ forged.note.note"}
    assert batch.display("a\x1bb c⁦d\x7f\x9fé") == "a\\x1bb\\u2028c\\u2066d\\x7f\\x9fé"
    assert safe_path("x‏y‪/z⁩.note") == "xy/z.note"


def test_many_identical_names_are_claimed_in_linear_time() -> None:
    import time

    import warnings

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf, warnings.catch_warnings():
        warnings.simplefilter("ignore")  # "Duplicate name": legal in a ZIP, and the point here
        for _ in range(20_000):
            zf.writestr("a.goodnotes", b"")
    started = time.monotonic()
    plan = plan_batch(ZipSource(buf.getvalue(), "dups.zip"), "notability")
    assert time.monotonic() - started < 15
    assert len(plan.items) == 20_000 and plan.items[-1].output == "a (20000).note"
    assert len({i.output.casefold() for i in plan.items}) == 20_000


def test_cli_batch_rejects_bad_options_without_a_traceback(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    src = tmp_path / "Notes.zip"
    src.write_bytes(_zip({"a.goodnotes": _note("goodnotes")}))
    for extra in (["--zip", str(tmp_path / "x.zip")], []):
        assert main(["batch", str(src), "--simplify", "-5", *extra]) == 2
        captured = capsys.readouterr()
        assert "error: simplify must be >= 0" in captured.err and "Traceback" not in captured.err
    (tmp_path / "dir").mkdir()
    assert main(["batch", str(tmp_path / "dir"), "-r", "--simplify", "-1"]) == 2
    assert not (tmp_path / "x.zip").exists() and not list(tmp_path.glob("*.part"))


def test_a_large_copy_from_a_folder_is_stored_after_a_crc_pass() -> None:
    note = _note("notability")
    calls: List[Tuple[int, int]] = []

    def read(start: int, end: int) -> bytes:
        calls.append((start, end))
        return note[start:end]

    out = io.BytesIO()
    result = convert_batch(FileListSource([("Big/huge.note", len(note), read)]), Options(target="notability"), out,
                           limits=Limits(max_item_bytes=100))
    assert result.items[0].status == "copied"
    info = _out(out.getvalue()).getinfo("Big/huge.note")
    assert info.compress_type == zipfile.ZIP_STORED and not info.flag_bits & 0x08
    assert info.CRC == zlib.crc32(note) and _out(out.getvalue()).read("Big/huge.note") == note
    assert len(calls) == 2  # the CRC pass and the copy
    # a file that changes between the two passes is reported, not silently copied wrong
    state = {"n": 0}

    def changing(start: int, end: int) -> bytes:
        state["n"] += 1
        return (note if state["n"] == 1 else bytes(len(note)))[start:end]

    out = io.BytesIO()
    result = convert_batch(FileListSource([("huge.note", len(note), changing)]), Options(target="notability"), out,
                           limits=Limits(max_item_bytes=100))
    assert result.items[0].status == "failed" and "changed while it was copied" in result.items[0].error
    zf = zipfile.ZipFile(io.BytesIO(out.getvalue()))  # still a readable ZIP; the report says what went wrong
    assert zf.namelist() == ["huge.note", REPORT_NAME] and zf.testzip() == "huge.note"
    assert "changed while it was copied" in zf.read(REPORT_NAME).decode("utf-8")


def test_every_nested_archive_opened_counts_and_inflated_ones_count_together() -> None:
    gn = _note("goodnotes")
    single = _collanote("Notebook")  # a ZIP that is one note: opened to see that, then counted
    listed = len(zipfile.ZipFile(io.BytesIO(single)).namelist())
    data = _zip({"A.zip": single, "B.zip": _collanote("Other"), "c.goodnotes": gn})
    plan = plan_batch(ZipSource(data, "In.zip"), "notability", limits=Limits(max_members=3 + listed))
    assert sorted(i.path for i in plan.items) == ["A.zip", "c.goodnotes"]
    assert plan.notes == ["B.zip: not opened, the input and the archives inside it list more than "
                          f"{3 + listed} files in all"]
    # a compressed archive inside a compressed archive: both are inflated and open together, so
    # in the browser (max_nested_bytes) they count together
    level2 = _zip({"x.goodnotes": gn, "pad.bin": os.urandom(150_000)}, zipfile.ZIP_STORED)
    level1 = _zip({"Inner.zip": level2, "y.goodnotes": gn, "pad.bin": os.urandom(150_000)})  # Inner.zip deflated
    data = _zip({"Outer.zip": level1})  # Outer.zip deflated
    roomy = plan_batch(ZipSource(data, "In.zip"), "notability", limits=Limits(max_nested_bytes=10 * MB))
    assert sorted(i.path for i in roomy.items) == ["Outer/Inner/x.goodnotes", "Outer/y.goodnotes"]
    # each fits alone, not both
    tight = plan_batch(ZipSource(data, "In.zip"), "notability",
                       limits=Limits(max_nested_bytes=len(level1) + len(level2) // 2))
    assert [i.path for i in tight.items] == ["Outer/y.goodnotes"]
    assert len(tight.notes) == 1 and tight.notes[0].startswith("Outer/Inner.zip: the ZIP archive is")


# --------------------------------------------------------------------------- second review regressions

def test_cli_batch_minus_o_naming_the_input_folder_is_in_place(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """``gnnote batch DIR -r -o DIR`` (however DIR is spelt) is the run ``gnnote batch DIR -r``:
    nothing there is copied onto itself or overwritten, no report is added, a rerun changes
    nothing."""
    src = tmp_path / "Notes"
    (src / "Bio").mkdir(parents=True)
    (src / "Bio" / "Lecture.goodnotes").write_bytes(_note("goodnotes", "Lecture"))
    (src / "Bio" / "Old.note").write_bytes(_note("notability", "Old"))
    before = _tree(src)
    assert main(["batch", str(src), "-r", "-o", str(src), "--to", "notability"]) == 0
    first = capsys.readouterr()
    after = _tree(src)
    assert sorted(set(after) - set(before)) == ["Bio/Lecture.note"]  # no report, no copies, no "(2)"
    assert all(after[k] == v for k, v in before.items())
    assert "copy" not in first.out and "wrote into" not in first.out
    assert "1 note(s) already in the target format were left as they are" in first.out
    monkeypatch.chdir(src)
    spellings = [".", str(src / "Bio" / "..")]
    link = tmp_path / "link"
    try:
        link.symlink_to(src, target_is_directory=True)
        spellings.append(str(link))
    except (OSError, NotImplementedError):
        pass  # no symbolic links here (Windows without the privilege)
    for out in spellings:
        assert main(["batch", ".", "-r", "-o", out, "--to", "notability"]) == 0
        again = capsys.readouterr()
        assert _tree(src) == after, out  # no "Lecture (2).note", nothing copied onto itself
        assert "nothing to convert" in again.out and "FAIL" not in again.out and "copy" not in again.out
    # --to pdf next to the notebook's own PDF export: the export is kept
    pdfs = tmp_path / "pdfs"
    (pdfs / "Bio").mkdir(parents=True)
    lecture = _note("goodnotes", "Lecture")
    (pdfs / "Bio" / "Lecture.goodnotes").write_bytes(lecture)
    export = _note("pdf", "export")
    (pdfs / "Bio" / "Lecture.pdf").write_bytes(export)
    assert main(["batch", str(pdfs), "-r", "-o", str(pdfs), "--to", "pdf"]) == 0
    assert _tree(pdfs) == {"Bio/Lecture.goodnotes": lecture, "Bio/Lecture.pdf": export}
    assert "nothing is overwritten" in capsys.readouterr().err


def test_a_large_note_is_never_copied_onto_itself(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """A note over :attr:`Limits.max_item_bytes` is streamed in 4 MB pieces: written onto
    itself it used to be cut to its first piece."""
    src = tmp_path / "Notes"
    (src / "Big").mkdir(parents=True)
    huge = os.urandom(9 * MB)
    (src / "Big" / "Huge.note").write_bytes(huge)
    monkeypatch.setattr("gnnote.batch.Limits", lambda: Limits(max_item_bytes=MB))
    assert main(["batch", str(src), "-r", "-o", str(src), "--to", "notability"]) == 0
    assert _tree(src) == {"Big/Huge.note": huge}
    assert "left as they are" in capsys.readouterr().out
    # into another folder it is copied whole (streamed)
    assert main(["batch", str(src), "-r", "-o", str(tmp_path / "out"), "--to", "notability"]) == 0
    assert (tmp_path / "out" / "Big" / "Huge.note").read_bytes() == huge
    # the writer itself never replaces an input, and gives a name only to a complete file
    source = DirectorySource(src)
    entry = source.entries()[0]
    guarded = batch.DirectoryWriter(src, protect=[e.ref for e in source.entries()])
    with pytest.raises(batch._ItemFailure, match="Big/Huge.note is one of the input files; it was not overwritten"):
        guarded.add_stream("Big/Huge.note", source.chunks(entry), entry.size)
    batch.DirectoryWriter(src).add_stream("Big/Huge.note", source.chunks(entry), entry.size)  # read whole first
    assert _tree(src) == {"Big/Huge.note": huge}


def test_minus_o_holding_the_input_folder_never_replaces_an_input(tmp_path: Path,
                                                                  capsys: pytest.CaptureFixture[str]) -> None:
    """``gnnote batch Notes/Bio -r -o Notes``: an output path may name a file of the input
    folder (``Bio/A.note`` is ``Notes/Bio/A.note``, the input ``A.note``); it fails instead."""
    notes = tmp_path / "Notes"
    (notes / "Bio" / "Bio").mkdir(parents=True)
    mine = _note("notability", "mine")
    inner = _note("notability", "inner")
    (notes / "Bio" / "A.note").write_bytes(mine)
    (notes / "Bio" / "Bio" / "A.note").write_bytes(inner)
    assert main(["batch", str(notes / "Bio"), "-r", "-o", str(notes), "--to", "notability"]) == 1
    text = capsys.readouterr().out
    assert "FAIL  Bio/A.note: Bio/A.note is one of the input files; it was not overwritten" in text
    assert (notes / "Bio" / "A.note").read_bytes() == mine and (notes / "Bio" / "Bio" / "A.note").read_bytes() == inner
    assert (notes / "A.note").read_bytes() == mine  # the other note was copied
    # the same file under another name (a hard link) is the input too
    out = tmp_path / "out"
    out.mkdir()
    (out / "in.note").write_bytes(mine)
    try:
        os.link(out / "in.note", out / "linked.note")
    except (OSError, NotImplementedError):
        pytest.skip("no hard links here")
    writer = batch.DirectoryWriter(out, protect=[out / "in.note"])
    with pytest.raises(batch._ItemFailure, match="one of the input files"):
        writer.add("linked.note", b"x")
    writer.add("other.note", b"x")  # any other file is written (and replaced) as before
    writer.add("other.note", b"y")
    assert _tree(out) == {"in.note": mine, "linked.note": mine, "other.note": b"y"}


class _BrokenFile:
    """A temporary file that takes ``room`` bytes, then fails with ``exc`` (a full disk, a file
    size limit, Ctrl-C)."""

    def __init__(self, fh: Any, room: int, exc: BaseException):
        self.fh, self.room, self.exc = fh, room, exc

    def write(self, data: bytes) -> int:
        if len(data) > self.room:
            self.fh.write(data[:self.room])
            self.room = 0
            raise self.exc
        self.room -= len(data)
        return self.fh.write(data)

    def __enter__(self) -> "_BrokenFile":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.fh.close()


def test_in_place_a_write_failing_half_way_leaves_nothing_and_a_rerun_converts(
        tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "Notes"
    (src / "Bio").mkdir(parents=True)
    (src / "Bio" / "Lecture.goodnotes").write_bytes(_note("goodnotes", "Lecture"))
    before = _tree(src)
    temporary = batch.DirectoryWriter._temporary
    for exc in (OSError(27, "File too large"), KeyboardInterrupt()):
        def broken(folder: Path, exc: BaseException = exc) -> Tuple[Path, Any]:
            tmp, fh = temporary(folder)
            return tmp, _BrokenFile(fh, 1000, exc)

        with monkeypatch.context() as mp:
            mp.setattr(batch.DirectoryWriter, "_temporary", staticmethod(broken))
            assert main(["batch", str(src), "-r", "--to", "notability"]) == 1
        text = capsys.readouterr()
        assert _tree(src) == before  # no truncated Lecture.note, no temporary file
        if isinstance(exc, OSError):
            assert "FAIL  Bio/Lecture.goodnotes: could not be converted (OSError: [Errno 27] File too large)" in text.out
        else:
            assert "interrupted" in text.err and "cancelled: 1 note(s) not done" in text.out
    assert main(["batch", str(src), "-r", "--to", "notability"]) == 0  # the rerun converts the note
    assert "ok    Bio/Lecture.goodnotes -> Bio/Lecture.note" in capsys.readouterr().out
    assert read_note((src / "Bio" / "Lecture.note").read_bytes()).title == "Lecture"


def _ctrl_c(presses: int = 1) -> None:
    """Press Ctrl-C ``presses`` times (Python runs the handler before ``raise_signal`` returns)."""
    for _ in range(presses):
        signal.raise_signal(signal.SIGINT)


needs_sigint = pytest.mark.skipif(not hasattr(signal, "raise_signal") or sys.platform == "win32",
                                  reason="needs POSIX SIGINT")


def _sigint_default() -> None:
    if signal.getsignal(signal.SIGINT) is not signal.default_int_handler:
        pytest.skip("SIGINT is handled by someone else here")


class _SignalOnWrite:
    """The output file of ``gnnote batch --zip``, Ctrl-C pressed during its ``at``-th write
    (after the bytes went out: the reviewer's race)."""

    def __init__(self, fh: Any, at: int):
        self.fh, self.at, self.writes = fh, at, 0

    def write(self, data: Any) -> int:
        n = self.fh.write(data)
        self.writes += 1
        if self.writes == self.at:
            _ctrl_c()
        return n

    def __getattr__(self, name: str) -> Any:
        return getattr(self.fh, name)


@needs_sigint
def test_cli_ctrl_c_during_a_write_of_the_output_zip_keeps_it_valid(
        tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Ctrl-C only asks the batch to stop: the note being converted is finished and written,
    then the output is completed, so an interrupt never lands between a write and the
    writer's count of it (which left wrong offsets in the ZIP)."""
    _sigint_default()
    import gnnote.cli as cli

    src = tmp_path / "Notes.zip"
    src.write_bytes(_zip({f"F{i}/n{i}.goodnotes": _note("goodnotes", f"n{i}") for i in range(4)}))
    out = tmp_path / "out.zip"
    opened: List[_SignalOnWrite] = []

    def run(at: int) -> int:
        def fake_open(path: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
            fh = open(path, mode, *args, **kwargs)
            if "w" not in mode:
                return fh
            opened.append(_SignalOnWrite(fh, at))
            return opened[-1]

        with monkeypatch.context() as mp:
            mp.setattr(cli, "open", fake_open, raising=False)
            return main(["batch", str(src), "--to", "notability", "--zip", str(out)])

    assert run(0) == 0
    writes = opened[-1].writes
    capsys.readouterr()
    for at in range(1, writes + 1):
        code = run(at)
        text = capsys.readouterr()
        assert signal.getsignal(signal.SIGINT) is signal.default_int_handler  # restored
        zf = _out(out.read_bytes())  # a valid ZIP whatever write the Ctrl-C came in
        converted = [n for n in zf.namelist() if n != REPORT_NAME]
        assert REPORT_NAME in zf.namelist() and all(zf.read(n) for n in converted)
        assert text.out.count("ok    ") == len(converted) and f"wrote {out}" in text.out
        report = zf.read(REPORT_NAME).decode()
        # each note is two writes (its local header and its data), then the report and the
        # central directory follow: Ctrl-C during a note's writes stops after that note
        assert len(converted) == min((at + 1) // 2, 4), at
        if len(converted) < 4:
            assert code == 1 and "interrupted: finishing the output" in text.err
            assert "cancelled:" in text.out and "not converted: the batch was cancelled" in report
        else:  # Ctrl-C during the last note or while the output is completed: all is done
            assert code == 0 and "cancelled" not in report
        assert not (tmp_path / "out.zip.part").exists()
    assert writes > 8


@needs_sigint
def test_cli_ctrl_c_finishes_the_note_and_twice_stops_at_once(
        tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    _sigint_default()
    src = tmp_path / "Notes.zip"
    src.write_bytes(_zip({f"F{i}/n{i}.goodnotes": _note("goodnotes", f"n{i}") for i in range(4)}))
    real = batch.convert

    def pressing(presses: int) -> Callable[..., Any]:
        calls: List[int] = []

        def convert(*args: Any, **kwargs: Any) -> Any:
            calls.append(1)
            if len(calls) == 2:
                _ctrl_c(presses)  # while the second note is converted
            return real(*args, **kwargs)
        return convert

    # once: the second note is finished, the output completed with the two notes
    out = tmp_path / "once.zip"
    with monkeypatch.context() as mp:
        mp.setattr(batch, "convert", pressing(1))
        assert main(["batch", str(src), "--to", "notability", "--zip", str(out)]) == 1
    text = capsys.readouterr()
    assert "interrupted: finishing the output with the notes done so far" in text.err
    assert "2 converted, 0 copied, 0 failed" in text.out and "cancelled: 2 note(s) not done" in text.out
    assert _out(out.read_bytes()).namelist() == ["F0/n0.note", "F1/n1.note", REPORT_NAME]
    # twice: stop at once, no output (and no temporary file) is left
    out = tmp_path / "twice.zip"
    with monkeypatch.context() as mp:
        mp.setattr(batch, "convert", pressing(2))
        assert main(["batch", str(src), "--to", "notability", "--zip", str(out)]) == 130
    text = capsys.readouterr()
    assert f"stopped: {out} was not written" in text.err and "wrote" not in text.out
    assert not out.exists() and not (tmp_path / "twice.zip.part").exists()
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler
    # into a folder (-o) twice: the notes done stay, the one being converted is not written
    dest = tmp_path / "dir"
    with monkeypatch.context() as mp:
        mp.setattr(batch, "convert", pressing(2))
        assert main(["batch", str(src), "--to", "notability", "-o", str(dest)]) == 130
    assert "stopped: the notes done so far are written" in capsys.readouterr().err
    assert sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()) == ["F0/n0.note"]


_SLOW_CLI = """
import sys, time
from gnnote import batch
real = batch.convert
calls = []
def slow(*args, **kwargs):
    calls.append(1)
    time.sleep(float(sys.argv[1]) if len(calls) == 1 else float(sys.argv[2]))
    return real(*args, **kwargs)
batch.convert = slow
from gnnote.cli import main
sys.exit(main(sys.argv[3:]))
"""


def _ctrl_c_process(tmp_path: Path, presses: int) -> Tuple[int, str, Path]:
    """``gnnote batch Notes.zip --zip out.zip`` sent a real SIGINT after its first note, and a
    second one once the first was taken.  The notes after the first are slow (2 s; 60 s when
    the second Ctrl-C has to find the batch still converting), so a loaded machine cannot let
    the batch end before the signals arrive."""
    src = tmp_path / "Notes.zip"
    src.write_bytes(_zip({f"F{i}/n{i}.goodnotes": _note("goodnotes", f"n{i}") for i in range(12)}))
    out = tmp_path / "out.zip"
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1")
    slow = "2" if presses == 1 else "60"
    proc = subprocess.Popen([sys.executable, "-u", "-c", _SLOW_CLI, "0", slow, "batch", str(src), "--to",
                             "notability", "--zip", str(out)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, env=env, cwd=str(ROOT))
    lines: List[str] = []
    try:
        assert proc.stdout is not None
        sent = 0
        for line in proc.stdout:
            lines.append(line)
            if sent == 0 and line.startswith("ok    "):
                proc.send_signal(signal.SIGINT)
                sent = 1
            elif sent == 1 and presses > 1 and line.startswith("interrupted: finishing the note being converted"):
                proc.send_signal(signal.SIGINT)  # the handler has taken the first one
                sent = 2
        code = proc.wait(timeout=120)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    return code, "".join(lines), out


@needs_sigint
def test_cli_real_sigint_completes_a_valid_zip(tmp_path: Path) -> None:
    code, text, out = _ctrl_c_process(tmp_path, 1)
    assert code == 1, text
    assert "press Ctrl-C again to stop at once" in text and "cancelled:" in text and f"wrote {out}" in text
    zf = _out(out.read_bytes())
    converted = [n for n in zf.namelist() if n != REPORT_NAME]
    assert 1 <= len(converted) < 12 and text.count("ok    ") == len(converted)
    assert "not converted: the batch was cancelled" in zf.read(REPORT_NAME).decode()
    assert not (tmp_path / "out.zip.part").exists()


@needs_sigint
def test_cli_real_sigint_twice_writes_nothing(tmp_path: Path) -> None:
    code, text, out = _ctrl_c_process(tmp_path, 2)
    assert code == 130, text
    assert f"stopped: {out} was not written" in text and "Traceback" not in text
    assert not out.exists() and not (tmp_path / "out.zip.part").exists()


def test_in_place_under_a_real_file_size_limit(tmp_path: Path) -> None:
    """The reviewer's case: ``ulimit -f`` below the output's size (EFBIG; Python ignores SIGXFSZ)."""
    resource = pytest.importorskip("resource")
    src = tmp_path / "Notes"
    (src / "Bio").mkdir(parents=True)
    note = _note("goodnotes", "Lecture")
    (src / "Bio" / "Lecture.goodnotes").write_bytes(note)
    limit = len(convert(note, "Lecture.goodnotes", Options(target="notability")).data) // 2

    def small_files() -> None:
        resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))

    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run([sys.executable, "-m", "gnnote", "batch", str(src), "-r", "--to", "notability"],
                          capture_output=True, text=True, env=env, cwd=str(ROOT), timeout=600,
                          preexec_fn=small_files)
    assert proc.returncode == 1 and "FAIL  Bio/Lecture.goodnotes" in proc.stdout, proc.stdout + proc.stderr
    assert _tree(src) == {"Bio/Lecture.goodnotes": note}
    proc = run_cli("batch", str(src), "-r", "--to", "notability")
    assert proc.returncode == 0 and "Bio/Lecture.goodnotes -> Bio/Lecture.note" in proc.stdout
    assert read_note((src / "Bio" / "Lecture.note").read_bytes()).title == "Lecture"


def test_directory_writer_names_complete_files_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "out"
    writer = batch.DirectoryWriter(out, overwrite=False)

    def broken() -> Iterator[bytes]:
        yield b"half"
        raise batch._ItemFailure("unreadable", "cannot be unpacked from the archive")

    with pytest.raises(batch._ItemFailure, match="cannot be unpacked"):
        writer.add_stream("A/x.note", broken())
    assert _tree(out) == {}
    with pytest.raises(batch._ItemFailure, match=r"could not be read whole \(3 of 5 bytes\)"):
        writer.add_stream("A/x.note", [b"abc"], 5)  # the file was cut short while it was copied
    assert _tree(out) == {}
    writer.add_stream("A/x.note", [b"ab", b"c"], 3)
    with pytest.raises(batch._ItemFailure, match="A/x.note is already there; it was not overwritten"):
        writer.add("A/x.note", b"new")
    assert _tree(out) == {"A/x.note": b"abc"}
    # a file that appears under the name while the output is written is not replaced
    real_link = os.link

    def racing(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        Path(dst).write_bytes(b"theirs")
        real_link(src, dst, *args, **kwargs)

    monkeypatch.setattr(batch.os, "link", racing)
    with pytest.raises(batch._ItemFailure, match="already there"):
        writer.add("A/y.note", b"mine")
    assert _tree(out) == {"A/x.note": b"abc", "A/y.note": b"theirs"}

    # no hard links on the file system (FAT, exFAT, some network shares): the name is taken by
    # creating the file empty first, never by replacing one
    def no_links(*args: Any, **kwargs: Any) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(batch.os, "link", no_links)
    writer.add("A/z.note", b"zzz")
    with pytest.raises(batch._ItemFailure, match="already there"):
        writer.add("A/z.note", b"again")
    real_open = os.open

    def racing_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if str(path).endswith("w.note"):
            Path(path).write_bytes(b"theirs")
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(batch.os, "open", racing_open)
    with pytest.raises(batch._ItemFailure, match="already there"):
        writer.add("A/w.note", b"mine")
    monkeypatch.undo()
    assert _tree(out) == {"A/x.note": b"abc", "A/y.note": b"theirs", "A/z.note": b"zzz", "A/w.note": b"theirs"}
    # -o OUTDIR replaces an output of an earlier run, whole
    batch.DirectoryWriter(out).add("A/x.note", b"replaced")
    assert (out / "A" / "x.note").read_bytes() == b"replaced" and not list(out.rglob(".gnnote-*"))
    # a temporary file left by a run that was killed is not a note, nor a skipped file
    (out / "A" / ".gnnote-0123456789ab.part").write_bytes(b"half")
    plan = plan_batch(DirectorySource(out), "notability")
    assert plan.ignored == 1 and not plan.skipped


def test_directory_writer_without_hard_links_leaves_no_empty_file_when_interrupted(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Where the file system has no hard links the name is taken with an empty file first;
    an interrupt at any point of that removes it again (the reviewer's window: between
    closing the empty file and moving the output in its place), and a file someone else
    made is never removed."""
    out = tmp_path / "out"
    writer = batch.DirectoryWriter(out, overwrite=False)

    def no_links(*args: Any, **kwargs: Any) -> None:
        raise PermissionError(1, "Operation not permitted")

    real_open, real_close = os.open, os.close
    monkeypatch.setattr(batch.os, "link", no_links)

    def interrupted_close(fd: int) -> None:
        real_close(fd)
        raise KeyboardInterrupt  # right after the empty file was closed

    with monkeypatch.context() as mp:
        mp.setattr(batch.os, "close", interrupted_close)
        with pytest.raises(KeyboardInterrupt):
            writer.add("A/a.note", b"aaa")
    assert _tree(out) == {}  # neither the empty file nor the temporary one

    def interrupted_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        fd = real_open(path, flags, *args, **kwargs)
        if str(path).endswith("b.note"):
            real_close(fd)
            raise KeyboardInterrupt  # as if Ctrl-C came the moment os.open returned
        return fd

    with monkeypatch.context() as mp:
        mp.setattr(batch.os, "open", interrupted_open)
        with pytest.raises(KeyboardInterrupt):
            writer.add("A/b.note", b"bbb")
    assert _tree(out) == {}

    def theirs_then_denied(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if str(path).endswith("c.note"):
            Path(path).write_bytes(b"")  # someone else's empty file, then os.open fails
            raise PermissionError(13, "Permission denied")
        return real_open(path, flags, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(batch.os, "open", theirs_then_denied)
        with pytest.raises(PermissionError):
            writer.add("A/c.note", b"ccc")
    assert _tree(out) == {"A/c.note": b""}  # not ours: left alone
    writer.add("A/d.note", b"ddd")
    assert _tree(out) == {"A/c.note": b"", "A/d.note": b"ddd"}


def test_directory_writer_without_hard_links_on_windows_renames(tmp_path: Path,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """On Windows a rename never replaces a file, so it gives the name with no empty file."""
    out = tmp_path / "out"
    writer = batch.DirectoryWriter(out, overwrite=False)
    real_rename = os.rename
    renamed: List[str] = []

    def windows_rename(src: Any, dst: Any) -> None:
        if Path(dst).name == "y.note":
            Path(dst).write_bytes(b"theirs")  # appears while the output is written
        if os.path.lexists(dst):
            raise FileExistsError(17, "Cannot create a file when that file already exists")
        renamed.append(Path(dst).name)
        real_rename(src, dst)

    def no_links(*args: Any, **kwargs: Any) -> None:
        raise OSError(1, "Incorrect function")

    def no_open(*args: Any, **kwargs: Any) -> int:
        raise AssertionError("no empty file is made on Windows")

    monkeypatch.setattr(batch, "_RENAME_KEEPS_FILES", True)
    monkeypatch.setattr(batch.os, "link", no_links)
    monkeypatch.setattr(batch.os, "rename", windows_rename)
    writer.add("A/x.note", b"xxx")
    with pytest.raises(batch._ItemFailure, match="already there"):
        writer.add("A/y.note", b"mine")
    assert renamed == ["x.note"]
    assert _tree(out) == {"A/x.note": b"xxx", "A/y.note": b"theirs"}


def test_in_place_outputs_go_into_the_inputs_own_folders(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """In place the folders are the ones on disk, kept as they are (NFD names copied from a Mac,
    ``:`` and trailing dots on Linux); only the new file names are sanitised."""
    import unicodedata

    src = tmp_path / "Notes"
    nfd = unicodedata.normalize("NFD", "Biológia")
    notes = {nfd: unicodedata.normalize("NFD", "Prednáška.goodnotes")}
    if os.name != "nt":  # names Windows refuses
        notes.update({"Week 1: Intro": "A.goodnotes", "Draft. ": "B.goodnotes", "back\\slash": "C.goodnotes",
                      "Week 1: Intro/Sub?": "D.goodnotes"})
    for folder, name in notes.items():
        (src / folder).mkdir(parents=True, exist_ok=True)
        (src / folder / name).write_bytes(_note("goodnotes", name))
    gn = _note("goodnotes")
    (src / nfd / "Backup.zip").write_bytes(_zip({"Week 2: x/n.goodnotes": gn, "m.goodnotes": gn}))
    folders = sorted(p.relative_to(src).as_posix() for p in src.rglob("*") if p.is_dir())
    plan = plan_batch(DirectorySource(src), "notability", in_place=True)
    expected = {f"{folder}/{name}": f"{folder}/{unicodedata.normalize('NFC', name)[:-len('.goodnotes')]}.note"
                for folder, name in notes.items()}
    expected.update({f"{nfd}/Backup/m.goodnotes": f"{nfd}/Backup/m.note",
                     f"{nfd}/Backup/Week 2: x/n.goodnotes": f"{nfd}/Backup/Week 2_ x/n.note"})  # from the archive: sanitised
    assert {i.path: i.output for i in plan.items} == expected
    plan.close()
    assert main(["batch", str(src), "-r", "--to", "notability"]) == 0
    capsys.readouterr()
    for folder, name in notes.items():
        assert (src / folder / (unicodedata.normalize("NFC", name)[:-len(".goodnotes")] + ".note")).is_file()
    assert (src / nfd / "Backup" / "Week 2_ x" / "n.note").is_file() and (src / nfd / "Backup" / "m.note").is_file()
    new = sorted(p.relative_to(src).as_posix() for p in src.rglob("*") if p.is_dir())
    assert sorted(set(new) - set(folders)) == [f"{nfd}/Backup", f"{nfd}/Backup/Week 2_ x"]  # no sanitised twin folders
    after = _tree(src)
    assert main(["batch", str(src), "-r", "--to", "notability"]) == 0  # still idempotent
    assert "nothing to convert" in capsys.readouterr().out and _tree(src) == after
    # into another folder (or a ZIP) every path is sanitised, as before
    assert main(["batch", str(src), "-r", "-o", str(tmp_path / "out"), "--to", "notability"]) == 0
    written = {p.relative_to(tmp_path / "out").as_posix() for p in (tmp_path / "out").rglob("*") if p.is_file()}
    assert "Biológia/Prednáška.note" in written
    if os.name != "nt":
        assert {"Week 1_ Intro/A.note", "Draft/B.note", "back/slash/C.note", "Week 1_ Intro/Sub_/D.note"} <= written


# --------------------------------------------------------------------------- names on disk that are not UTF-8

def _raw_tree(root: Path, files: Dict[str, bytes], encoding: str = "cp852") -> None:
    """Write ``files`` under ``root`` with their names in ``encoding``: what Info-ZIP ``unzip``
    leaves of an archive Windows Explorer made (the DOS code page bytes, not UTF-8)."""
    base = os.fsencode(root)
    for rel, data in files.items():
        path = os.path.join(base, rel.encode(encoding))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)


def _raw_listing(root: Path) -> Dict[bytes, bytes]:
    """The files under ``root`` by their relative names as bytes (as they are on disk)."""
    base = os.fsencode(root)
    found = {}
    for dirpath, _dirs, files in os.walk(base):
        for name in files:
            path = os.path.join(dirpath, name)
            with open(path, "rb") as fh:
                found[os.path.relpath(path, base).replace(os.sep.encode(), b"/")] = fh.read()
    return found


def _needs_raw_names(tmp_path: Path) -> None:
    """Skip where a file name cannot hold bytes that are not UTF-8 (Windows, macOS APFS)."""
    if sys.getfilesystemencodeerrors() != "surrogateescape":
        pytest.skip("file names here are not bytes")
    try:
        with open(os.path.join(os.fsencode(tmp_path), b"probe\xe6"), "wb"):
            pass
    except OSError:
        pytest.skip("this file system refuses names that are not UTF-8")
    os.remove(os.path.join(os.fsencode(tmp_path), b"probe\xe6"))


SKOLA = {"Škola/Fyzika/Úlohy č. 2.goodnotes": "goodnotes", "Škola/Matematika/Prednáška 1.goodnotes": "goodnotes",
         "Prednáška.goodnotes": "goodnotes", "Škola/Hotové.note": "notability", "readme.txt": ""}


def _skola(root: Path) -> None:
    files = {name: (_note(fmt, name) if fmt else b"text") for name, fmt in SKOLA.items()}
    # a Samsung Notes note folder and a nested archive (its own names UTF-8) under such names
    files.update({"Škola/" + n: d for n, d in _members(_samsung_folder("Poznámka"))})
    files["Škola/Záloha.zip"] = _zip({"Lekcia/a.goodnotes": _note("goodnotes")})
    _raw_tree(root, files)


def test_cli_batch_names_on_disk_that_are_not_utf8(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    """The reviewer's case: an Explorer ZIP unpacked by ``unzip`` keeps its cp852 bytes as the
    names on disk; ``-r``, ``--zip`` and ``-r -o`` crashed in planning (UnicodeEncodeError)
    and wrote nothing.  Into a ZIP the names become text in the code page they are in; into
    folders on disk they stay as they are, as ``gnnote batch DIR`` always kept them."""
    _needs_raw_names(tmp_path)
    src = tmp_path / "unz"
    _skola(src)
    _locale(monkeypatch, "sk_SK.UTF-8")
    # --zip: text names, a note says how they were read, the report holds both
    out = tmp_path / "out.zip"
    assert main(["batch", str(src), "-r", "--zip", str(out), "--to", "notability"]) == 0
    text = capsys.readouterr()
    zf = _out(out.read_bytes())
    assert sorted(zf.namelist()) == sorted(["Prednáška.note", "Škola/Fyzika/Úlohy č. 2.note", "Škola/Hotové.note",
                                            "Škola/Matematika/Prednáška 1.note", "Škola/Poznámka.note",
                                            "Škola/Záloha/Lekcia/a.note", REPORT_NAME])
    assert "note: unz: file names that are not UTF-8 were read in code page 852 (Central European)" in text.err
    assert "ok    \\xe6kola/Fyzika/\\xe9lohy \\x9f. 2.goodnotes -> Škola/Fyzika/Úlohy č. 2.note" in text.out
    assert "5 converted, 1 copied, 0 failed, 1 files skipped (1 .txt)" in text.out
    report = zf.read(REPORT_NAME).decode("utf-8")
    assert "converted  \\xe6kola/Fyzika/\\xe9lohy \\x9f. 2.goodnotes -> Škola/Fyzika/Úlohy č. 2.note" in report
    assert "converted  \\xe6kola/Pozn\\xa0mka -> Škola/Poznámka.note" in report  # the package folder
    assert "852 (Central European)" in report
    assert document_stats(read_note(zf.read("Škola/Fyzika/Úlohy č. 2.note")))["strokes"] == 2
    # the top level only (no -r)
    assert main(["batch", str(src), "--zip", str(out), "--to", "notability"]) == 0
    assert sorted(_out(out.read_bytes()).namelist()) == ["Prednáška.note", REPORT_NAME]
    capsys.readouterr()
    # -r -o OUTDIR mirrors the folders with the names they have on disk
    assert main(["batch", str(src), "-r", "-o", str(tmp_path / "o"), "--to", "notability"]) == 0
    written = _raw_listing(tmp_path / "o")
    assert sorted(written) == sorted([b"Predn\xa0\xe7ka.note", b"\xe6kola/Fyzika/\xe9lohy \x9f. 2.note",
                                      b"\xe6kola/Hotov\x82.note", b"\xe6kola/Matematika/Predn\xa0\xe7ka 1.note",
                                      b"\xe6kola/Pozn\xa0mka.note", b"\xe6kola/Z\xa0loha/Lekcia/a.note",
                                      REPORT_NAME.encode()])
    assert "converted  \\xe6kola/Fyzika/\\xe9lohy \\x9f. 2.goodnotes -> \\xe6kola/Fyzika/\\xe9lohy \\x9f. 2.note" \
        in written[REPORT_NAME.encode()].decode("utf-8")
    assert "code page" not in capsys.readouterr().err  # nothing was read in one
    # -r in place: next to each input, under its own name; a second run changes nothing
    before = _raw_listing(src)
    assert main(["batch", str(src), "-r", "--to", "notability"]) == 0
    capsys.readouterr()
    after = _raw_listing(src)
    assert sorted(set(after) - set(before)) == sorted([
        b"Predn\xa0\xe7ka.note", b"\xe6kola/Fyzika/\xe9lohy \x9f. 2.note", b"\xe6kola/Matematika/Predn\xa0\xe7ka 1.note",
        b"\xe6kola/Pozn\xa0mka.note", b"\xe6kola/Z\xa0loha/Lekcia/a.note"])
    assert all(after[k] == v for k, v in before.items())
    assert main(["batch", str(src), "-r", "--to", "notability"]) == 0
    assert "nothing to convert" in capsys.readouterr().out and _raw_listing(src) == after
    # the plain DIR -o OUTDIR is unchanged: the top level, the name as it is on disk (printed escaped)
    assert main(["batch", str(src), "--to", "notability", "-o", str(tmp_path / "flat")]) == 0
    assert sorted(_raw_listing(tmp_path / "flat")) == [b"Predn\xa0\xe7ka.note"]
    assert "ok    Predn\\xa0\\xe7ka.goodnotes -> Predn\\xa0\\xe7ka.note (1 pages" in capsys.readouterr().out


def test_directory_source_reads_names_that_are_not_utf8_as_text(tmp_path: Path) -> None:
    _needs_raw_names(tmp_path)
    _raw_tree(tmp_path / "a", {"Лекции/Математика.goodnotes": _note("goodnotes")}, "cp866")
    source = DirectorySource(tmp_path / "a", name_encodings=batch.name_encodings("ru"))
    [entry] = source.entries()
    assert entry.path == os.fsdecode("Лекции/Математика.goodnotes".encode("cp866"))  # the name on disk
    assert source.text(entry.path) == "Лекции/Математика.goodnotes" and source.names_read_as == ("cp866",)
    assert source.text("plain/ascii.note") == "plain/ascii.note"
    # a name made from one (a nested archive's folder) is read in the same code page
    assert source.text(entry.path[:-len(".goodnotes")]) == "Лекции/Математика"
    plan = plan_batch(source, "notability")
    assert [i.output for i in plan.items] == ["Лекции/Математика.note"]
    assert any("file names that are not UTF-8 were read in code page 866 (Cyrillic)" in n for n in plan.notes)
    plan.close()
    plan = plan_batch(source, "notability", raw_names=True)
    assert [i.output for i in plan.items] == [entry.path[:-len(".goodnotes")] + ".note"]
    assert not any("code page" in n for n in plan.notes)
    plan.close()
    # --name-encoding: that code page, no guessing
    source = DirectorySource(tmp_path / "a", name_encodings=("cp852",), guess_names=False)
    assert source.text(source.entries()[0].path) == "Лекции/Математика.goodnotes".encode("cp866").decode("cp852")
    assert source.names_read_as == ("cp852",)
    # a source of names that are all UTF-8 decides nothing
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "Prednáška.goodnotes").write_bytes(_note("goodnotes"))
    assert DirectorySource(tmp_path / "b").names_read_as == ()


def test_cli_names_that_are_not_utf8_print_on_a_strict_terminal(tmp_path: Path) -> None:
    """With a terminal that refuses what is not UTF-8 (``PYTHONIOENCODING=utf-8:strict``), the
    names are printed escaped, never as a traceback."""
    _needs_raw_names(tmp_path)
    src = tmp_path / "unz"
    _raw_tree(src, {"Škola/Prednáška.goodnotes": _note("goodnotes"), "Úloha.goodnotes": _note("goodnotes")})
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONIOENCODING="utf-8:strict", LC_ALL="C.UTF-8")
    runs = [["-r", "--zip", str(tmp_path / "x.zip")], ["-r", "-o", str(tmp_path / "o")], ["-r"],
            ["-o", str(tmp_path / "flat")]]  # the last: gnnote batch DIR as it always was
    for extra in runs:
        proc = subprocess.run([sys.executable, "-m", "gnnote", "batch", str(src), "--to", "notability", *extra],
                              capture_output=True, env=env, cwd=str(ROOT), timeout=600)
        out, err = proc.stdout.decode("utf-8"), proc.stderr.decode("utf-8")
        assert proc.returncode == 0 and "Traceback" not in err, err
        assert "ok    \\xe9loha.goodnotes ->" in out
        if extra != runs[-1]:
            assert "\\xe6kola/Predn\\xa0\\xe7ka.goodnotes ->" in out
    missing = os.fsdecode(os.path.join(os.fsencode(tmp_path), b"n\xe6"))
    proc = subprocess.run([sys.executable, "-m", "gnnote", "batch", missing], capture_output=True, env=env,
                          cwd=str(ROOT), timeout=600)
    assert proc.returncode == 1 and b"n\\xe6 is not a directory or a ZIP archive" in proc.stderr



def test_cli_names_its_output_encoding_cannot_hold_print_escaped(tmp_path: Path) -> None:
    """V5-01: Windows writes stdout redirected to a file or a pipe in the ANSI code page
    (cp1250 on a Slovak Windows) with errors='strict'.  An emoji or a CJK character in a
    note's name stopped the run with a traceback after some notes were converted (the --zip
    output was removed; -o wrote the notes but no report).  Now such a character is printed
    as a backslash escape, every note is converted and the output is written."""
    gn = _note("goodnotes")
    src = tmp_path / "emoji.zip"
    src.write_bytes(_zip({"Škola/Biológia.goodnotes": gn, "Škola/📚 Chémia.goodnotes": gn,
                          "Škola/日本語.goodnotes": gn, "Škola/Fyzika.goodnotes": gn}))
    folder = tmp_path / "emodir"
    folder.mkdir()
    (folder / "📚 Chémia.goodnotes").write_bytes(gn)
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONIOENCODING="cp1250:strict")

    def run(*args: str) -> str:
        proc = subprocess.run([sys.executable, "-m", "gnnote", "batch", *args, "--to", "notability"],
                              capture_output=True, env=env, cwd=str(ROOT), timeout=600)
        out, err = proc.stdout.decode("cp1250"), proc.stderr.decode("cp1250")
        assert proc.returncode == 0 and "Traceback" not in err, err
        return out

    emoji = "ok    Škola/\\U0001f4da Chémia.goodnotes -> Škola/\\U0001f4da Chémia.note ("
    cjk = "ok    Škola/\\u65e5\\u672c\\u8a9e.goodnotes -> Škola/\\u65e5\\u672c\\u8a9e.note ("
    notes = ["Škola/Biológia.note", "Škola/Fyzika.note", "Škola/📚 Chémia.note", "Škola/日本語.note"]
    out = run(str(src), "--zip", str(tmp_path / "emo.zip"))
    assert emoji in out and cjk in out and "ok    Škola/Fyzika.goodnotes" in out
    assert "4 converted, 0 copied, 0 failed" in out and f"wrote {tmp_path / 'emo.zip'}" in out
    zf = _out((tmp_path / "emo.zip").read_bytes())
    assert sorted(zf.namelist()) == sorted(notes + [REPORT_NAME])  # the names themselves are kept
    assert "Škola/📚 Chémia.goodnotes -> Škola/📚 Chémia.note" in zf.read(REPORT_NAME).decode("utf-8")
    out = run(str(src), "-o", str(tmp_path / "o"))
    assert emoji in out and cjk in out
    assert sorted(p.relative_to(tmp_path / "o").as_posix() for p in (tmp_path / "o").rglob("*")
                  if p.is_file()) == sorted(notes + [REPORT_NAME])
    # gnnote batch DIR as it always was, and a folder into --zip
    out = run(str(folder))
    assert "ok    \\U0001f4da Chémia.goodnotes -> \\U0001f4da Chémia.note (" in out
    assert (folder / "📚 Chémia.note").is_file()
    out = run(str(folder), "--zip", str(tmp_path / "d.zip"))
    assert "copy  \\U0001f4da Chémia.note -> \\U0001f4da Chémia.note" in out
    assert "📚 Chémia.note" in _out((tmp_path / "d.zip").read_bytes()).namelist()


def test_cli_main_escapes_on_a_strict_stdout_and_restores_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """In-process: main() makes a strict cp1250 sys.stdout escape what it cannot hold while it
    runs, and gives it back as it was."""
    src = tmp_path / "n.zip"
    src.write_bytes(_zip({"📚/日本語.goodnotes": _note("goodnotes")}))
    raw = io.BytesIO()
    stdout = io.TextIOWrapper(raw, encoding="cp1250", errors="strict", newline="", write_through=True)
    monkeypatch.setattr(sys, "stdout", stdout)
    assert main(["batch", str(src), "--to", "notability", "--zip", str(tmp_path / "out.zip")]) == 0
    assert stdout.errors == "strict"
    text = raw.getvalue().decode("cp1250")
    assert "ok    \\U0001f4da/\\u65e5\\u672c\\u8a9e.goodnotes -> \\U0001f4da/\\u65e5\\u672c\\u8a9e.note (" in text
    assert _out((tmp_path / "out.zip").read_bytes()).namelist() == ["📚/日本語.note", REPORT_NAME]


def test_lone_surrogates_never_break_names_the_report_or_the_zip() -> None:
    """Whatever source a lone surrogate comes from (a JS string with half a surrogate pair in
    the browser, a name on disk), names, the report and the output ZIP can be written."""
    assert batch.display("Predn\udca0\udce7ka \ud800\udfff.goodnotes") == "Predn\\xa0\\xe7ka \\ud800\\udfff.goodnotes"
    long = safe_path("\udce6kola/" + "\udce6" * 300 + ".note")
    folder, name = long.split("/")
    assert folder == "\udce6kola" and name.endswith(".note")
    assert len(name.encode("utf-8", "surrogateescape")) <= 200 < len(name.encode("utf-8", "surrogatepass"))
    assert len(safe_path("\ud800" * 100).encode("utf-8", "surrogatepass")) <= 200
    sink = io.BytesIO()
    writer = ZipStreamWriter(sink)
    writer.add("x\udce6.note", b"data")
    writer.close()
    assert _out(sink.getvalue()).namelist() == ["x\ufffd.note"]
    gn = _note("goodnotes")
    source = FileListSource([("Pozn\ud800mky/a.goodnotes", gn), ("b\udce6.goodnotes", gn)], "Notes\udce6")
    out = io.BytesIO()
    result = convert_batch(source, Options(target="notability"), out)
    assert [r.status for r in result.items] == ["converted", "converted"]
    zf = _out(out.getvalue())
    assert sorted(zf.namelist()) == sorted(["Pozn\ufffdmky/a.note", "b\ufffd.note", REPORT_NAME])
    report = zf.read(REPORT_NAME).decode("utf-8")
    assert "Source: Notes\\xe6" in report and "Pozn\\ud800mky/a.goodnotes -> Pozn\ufffdmky/a.note" in report
    assert batch_filename("Notes\udce6", "notability") == "Notes\udce6 (Notability).zip"


# --------------------------------------------------------------------------- the code page guess's work

def _weighed(monkeypatch: pytest.MonkeyPatch) -> List[int]:
    """Count the characters :func:`gnnote.batch._weigh_name` looks at."""
    count = [0]
    real = batch._weigh_name

    def counting(text: str) -> Tuple[int, bool]:
        count[0] += len(text)
        return real(text)

    monkeypatch.setattr(batch, "_weigh_name", counting)
    return count


def test_the_code_page_guess_weighs_a_bounded_amount_of_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """The reviewer's archives: names of 60 000 high bytes took 78 s to classify (1.2 s per MB
    of central directory), as every name was weighed character by character per code page.
    Now the text weighed is bounded however long or many the names are, and the names are
    still read."""
    import random
    import time

    rnd = random.Random(1)
    alphabet = b"\x80\x8a\xa0\xa5\xe0\xe6\xf2abcz "

    def junk(length: int) -> bytes:
        return bytes(rnd.choice(alphabet) for _ in range(length))

    weighed = _weighed(monkeypatch)
    # long names (one part each, or parts of 200 bytes): longer than any name on disk
    for members in ([(b"%d" % i + junk(20_000) + b".bin", b"") for i in range(100)],
                    [(b"/".join(b"%d" % i + junk(199) for _ in range(100)) + b".bin", b"") for i in range(100)]):
        start = time.perf_counter()
        source = ZipSource(raw_zip(members), "x.zip")
        assert time.perf_counter() - start < 3  # 10 s and more before
        assert len(source.entries()) == 100 and source.names_read_as
        assert weighed[0] == 0  # every name is over max_path: read, not weighed
        assert classify_zip(raw_zip(members), "x.zip") == "archive"
    # many distinct names that are each short: the weighing stops at its budgets
    candidates = len(batch._candidates(batch.name_encodings("sk")))
    members = [(b"%d " % i + junk(120) + b".bin", b"") for i in range(20_000)]
    members.append(("Poznámky/Prednáška č. 1.goodnotes".encode("cp852"), _note("goodnotes")))
    source = ZipSource(raw_zip(members), "x.zip", name_encodings=batch.name_encodings("sk"))
    bound = 2 * candidates * (batch.MAX_NAME_SAMPLE_BYTES + batch.MAX_NAME_PART) + batch.MAX_NAME_CHECK_BYTES
    assert 0 < weighed[0] <= bound, (weighed[0], bound)
    paths = [e.path for e in source.entries()]
    assert len(paths) == 20_001 and paths[-1] == "Poznámky/Prednáška č. 1.goodnotes"  # past the budget, still read
    assert paths[5] == members[5][0].decode(source.names_read_as[0])


def test_the_bounded_guess_reads_honest_archives_as_before() -> None:
    """A name part longer than any file system holds says nothing about the code page; the
    others still choose it, and the parts past the weighing budget are read in it."""
    names = SLOVAK + ["Poznámky/" + "ž" * 300 + ".goodnotes"]  # one part of 310 bytes
    source = ZipSource(_dos_zip(names, "cp852"), "x.zip")
    assert source.names_read_as == ("cp852",)
    assert sorted(e.path for e in source.entries()) == sorted(n for n in names if not n.endswith("/"))
    raws = [w.encode("cp866") for w in ("Лекция", "Математика", "Физика")] + [b"\xb0" * 400]
    assert batch.guess_name_encoding(raws) == "cp866"
    # past the budget of _decode_parts: read in the archive's code page, unweighed
    parts = [f"Prednáška {i}".encode("cp852") for i in range(10)]
    done = batch._decode_parts(parts, "cp852", (), budget=40)
    assert [done[p] for p in parts] == [(p.decode("cp852"), "cp852") for p in parts]


# --------------------------------------------------------------------------- sixth review regressions

def test_cli_totals_line_escapes_the_extensions_of_skipped_names(tmp_path: Path) -> None:
    """V6-01: the totals line counts skipped files by extension, and an extension comes from a
    name in the input.  It is printed through display(), as the report writes it: no terminal
    escape sequences, no forged lines."""
    gn = _note("goodnotes")
    src = tmp_path / "esc.zip"
    src.write_bytes(_zip({"Notes/Fyzika.goodnotes": gn, "Notes/Biologia.goodnotes": gn,
                          "Notes/readme.\x1b]0;OWNED\x07\x1b[2J\x1b[31mx": b"hi",
                          "Notes/fake.txt\n1 converted, 0 copied, 0 failed": b"hi"}))
    proc = run_cli("batch", str(src), "--to", "notability", "--zip", str(tmp_path / "out.zip"))
    assert proc.returncode == 0, proc.stderr
    assert "\x1b" not in proc.stdout and "\x07" not in proc.stdout
    lines = proc.stdout.splitlines()
    totals = [line for line in lines if line.startswith("2 converted, 0 copied, 0 failed")]
    assert totals == ["2 converted, 0 copied, 0 failed, 2 files skipped (1 .\\x1b]0;owned\\x07\\x1b[2j\\x1b[31mx, "
                      "1 .txt\\x0a1 converted, 0 copied, 0 failed)"]
    assert not any(line.startswith("1 converted") for line in lines)  # no forged line
    report = _out((tmp_path / "out.zip").read_bytes()).read(REPORT_NAME).decode("utf-8")
    assert "Skipped files that are not notes: 1 .\\x1b]0;owned\\x07\\x1b[2j\\x1b[31mx, 1 .txt\\x0a1 converted" in report


def test_cli_batch_refuses_an_output_it_cannot_write_before_reading(tmp_path: Path,
                                                                    capsys: pytest.CaptureFixture[str]) -> None:
    """V6-02: ``--zip`` naming a folder (``--zip ~/Desktop``), or ``-o`` naming a file, was found
    out only at the end, when every note was converted, and the output was thrown away.  Now
    it is a usage error before anything is read."""
    gn = _note("goodnotes")
    src = tmp_path / "Notes.zip"
    src.write_bytes(_zip({"a/x.goodnotes": gn, "a/y.goodnotes": gn}))
    outdir = tmp_path / "outdir"
    outdir.mkdir()
    afile = tmp_path / "afile.txt"
    afile.write_text("hi")
    folder = tmp_path / "dir"
    folder.mkdir()
    (folder / "x.goodnotes").write_bytes(gn)
    cases = [
        ([src, "--zip", outdir], f"--zip {outdir} is a folder; name the ZIP file to write, such as "
                                 f"{outdir / 'Notes (Notability).zip'}"),
        ([src, "-o", afile], f"-o {afile} is a file; name a folder to write the converted notes into"),
        ([src, "-o", afile / "sub"], f"cannot write into {afile / 'sub'}: {afile} is a file, not a folder"),
        ([src, "--zip", afile / "x.zip"], f"cannot write {afile / 'x.zip'}: {afile} is a file, not a folder"),
        ([folder, "-o", afile], f"-o {afile} is a file"),  # gnnote batch DIR as it always was
        ([folder, "-r", "-o", afile], f"-o {afile} is a file"),
        ([folder, "--zip", outdir], f"--zip {outdir} is a folder; name the ZIP file to write, such as "
                                    f"{outdir / 'dir (Notability).zip'}"),
        ([src, "-o", src], f"-o {src} is a file"),
    ]
    for args, message in cases:
        assert main(["batch", *map(str, args), "--to", "notability"]) == 2, args
        captured = capsys.readouterr()
        assert captured.err.startswith("gnnote batch: error: ") and message in captured.err, (args, captured.err)
        assert captured.out == ""  # nothing was read or converted
    assert afile.read_text() == "hi" and not list(outdir.iterdir()) and not (folder / "x.note").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Notes.zip", "afile.txt", "dir", "outdir"]
    # the default output of a ZIP input, next to it
    (tmp_path / "Notes (Notability).zip").mkdir()
    assert main(["batch", str(src), "--to", "notability"]) == 2
    captured = capsys.readouterr()
    assert f"the default output {tmp_path / 'Notes (Notability).zip'} is a folder" in captured.err
    assert captured.out == ""
    # paths that can be written are still taken: a new folder for -o, a ZIP replacing a file
    assert main(["batch", str(src), "--to", "notability", "-o", str(tmp_path / "new" / "deep")]) == 0
    assert main(["batch", str(src), "--to", "notability", "--zip", str(afile)]) == 0
    assert sorted(_out(afile.read_bytes()).namelist()) == ["a/x.note", "a/y.note", REPORT_NAME]


def test_cli_batch_keeps_a_complete_output_it_could_not_name(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    """V6-02: when the finished output cannot take its name (on Windows the previous OUT.zip is
    open in another program; a folder was made there during the run), the complete output is
    kept under its temporary name and its path printed, not deleted."""
    gn = _note("goodnotes")
    src = tmp_path / "Notes.zip"
    src.write_bytes(_zip({"a/x.goodnotes": gn, "a/y.goodnotes": gn}))
    out = tmp_path / "out.zip"
    real = os.replace

    def refuse(a: Any, b: Any, *rest: Any, **kwargs: Any) -> None:
        if Path(b) == out:
            raise PermissionError(13, "The process cannot access the file because it is being used by another "
                                      "process", str(b))
        real(a, b, *rest, **kwargs)

    monkeypatch.setattr(os, "replace", refuse)
    assert main(["batch", str(src), "--to", "notability", "--zip", str(out)]) == 1
    captured = capsys.readouterr()
    part = tmp_path / "out.zip.part"
    assert f"error: cannot write the output {out}: [Errno 13] The process cannot access" in captured.err
    assert f"the complete output is kept as {part}" in captured.err
    assert "2 converted, 0 copied, 0 failed" in captured.out and "wrote" not in captured.out
    assert not out.exists()
    assert sorted(_out(part.read_bytes()).namelist()) == ["a/x.note", "a/y.note", REPORT_NAME]


def test_cli_batch_goes_on_when_the_reader_of_stdout_goes_away(tmp_path: Path) -> None:
    """V6-03: ``gnnote batch X.zip | head`` (or quitting ``less`` early) closed the pipe; the
    BrokenPipeError was reported as 'cannot write the output' and the --zip output deleted.
    Now the batch goes on without listing the notes and writes its output, also when stderr
    goes to the same pipe."""
    gn, note = _note("goodnotes"), _note("notability")
    members: Dict[str, bytes] = {"Notes/a.goodnotes": gn, "Notes/b.goodnotes": gn}
    for i in range(600):  # about 400 KB of 'copy' lines: more than a pipe buffer holds
        members[f"Notes/Archive/{'Lecture notes ' * 10}{i:04d}.note"] = note
    src = tmp_path / "pipe.zip"
    src.write_bytes(_zip(members, zipfile.ZIP_STORED))
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    for together in (False, True):
        out = tmp_path / f"out-{together}.zip"
        proc = subprocess.Popen([sys.executable, "-m", "gnnote", "batch", str(src), "--to", "notability",
                                 "--zip", str(out)], stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT if together else subprocess.PIPE, cwd=str(ROOT), env=env)
        assert proc.stdout is not None
        first = proc.stdout.readline()
        assert first.startswith(b"copy  ") or first.startswith(b"ok    ") or first.startswith(b"      warning")
        proc.stdout.close()  # the reader goes away
        err = proc.stderr.read().decode("utf-8") if proc.stderr is not None else ""
        assert proc.wait(timeout=600) == 0, err
        if not together:
            assert "note: stdout was closed; the batch goes on" in err, err
            assert "Broken pipe" not in err and "Traceback" not in err and "Exception ignored" not in err, err
        names = _out(out.read_bytes()).namelist()
        assert len(names) == 603 and REPORT_NAME in names and not (tmp_path / f"{out.name}.part").exists()


def test_cli_runs_without_stdout_or_stderr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """V7-01: Python has no stdout / stderr (``None``) under pythonw.exe, in a program frozen
    without a console, in a process started detached, and with fd 1 or 2 closed (``>&-``):
    every command ended in an AttributeError at its first line (a batch after its first note,
    its --zip output deleted).  Now writing there does nothing, as ``print(file=None)`` does;
    a stand-in stdout without ``flush()`` works too."""
    gn = _note("goodnotes")
    src = tmp_path / "Notes.zip"
    src.write_bytes(_zip({"a/x.goodnotes": gn, "a/y.goodnotes": gn, "b/z.goodnotes": gn}))
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    out = tmp_path / "pw.zip"
    assert main(["batch", str(src), "--to", "notability", "--zip", str(out)]) == 0
    assert sorted(_out(out.read_bytes()).namelist()) == ["a/x.note", "a/y.note", "b/z.note", REPORT_NAME]
    assert main(["formats"]) == 0
    assert main(["info", str(src)]) == 1  # (a ZIP of notes is no note) said nowhere, no traceback
    assert main(["convert", str(tmp_path / "missing.goodnotes")]) == 1
    assert main(["batch", "--zip"]) == 2

    class WriteOnly:  # a stand-in some programs put in sys.stdout: write(), no flush()
        encoding = "cp1250"
        errors = "strict"

        def __init__(self) -> None:
            self.text = ""

        def write(self, text: str) -> int:
            self.text += text
            return len(text)

    stand_in = WriteOnly()
    monkeypatch.setattr(sys, "stdout", stand_in)
    assert main(["batch", str(src), "--to", "notability", "--zip", str(tmp_path / "w.zip")]) == 0
    assert "3 converted, 0 copied, 0 failed" in stand_in.text and (tmp_path / "w.zip").is_file()


@pytest.mark.skipif(os.name != "posix", reason="closes a file descriptor of the child before exec")
def test_cli_batch_with_a_closed_stdout_or_stderr(tmp_path: Path) -> None:
    """V7-01 in a real process: ``gnnote batch X.zip --zip OUT.zip >&-`` (or ``2>&-``) writes
    the whole output and exits 0, without a traceback."""
    gn = _note("goodnotes")
    src = tmp_path / "Notes.zip"
    src.write_bytes(_zip({"a/x.goodnotes": gn, "a/y.goodnotes": gn, "b/z.goodnotes": gn}))
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    for fd in (1, 2):
        out = tmp_path / f"closed-{fd}.zip"
        proc = subprocess.run([sys.executable, "-m", "gnnote", "batch", str(src), "--to", "notability",
                               "--zip", str(out)], stdout=subprocess.PIPE if fd == 2 else None,
                              stderr=subprocess.PIPE if fd == 1 else None, cwd=str(ROOT), env=env, timeout=600,
                              preexec_fn=lambda fd=fd: os.close(fd))  # type: ignore[misc]
        captured = (proc.stderr if fd == 1 else proc.stdout).decode("utf-8")
        assert proc.returncode == 0, captured
        assert "Traceback" not in captured
        assert sorted(_out(out.read_bytes()).namelist()) == ["a/x.note", "a/y.note", "b/z.note", REPORT_NAME]
        if fd == 2:
            assert "3 converted, 0 copied, 0 failed" in captured and f"wrote {out}" in captured


@pytest.mark.skipif(not os.path.exists("/dev/full"), reason="needs /dev/full")
def test_cli_batch_goes_on_when_stdout_cannot_be_written(tmp_path: Path) -> None:
    """V7-04: stdout on a full disk (or, on Windows, a pipe whose reader quit, which is EINVAL
    there, not a BrokenPipeError) lost the whole run: 'cannot write the output', and the --zip
    output deleted.  The listing is a batch's side line: any error writing it stops the
    listing, says so once on stderr, and the output is completed."""
    gn = _note("goodnotes")
    src = tmp_path / "Notes.zip"
    src.write_bytes(_zip({"a/x.goodnotes": gn, "a/y.goodnotes": gn}))
    out = tmp_path / "full.zip"
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    with open("/dev/full", "wb") as full:
        proc = subprocess.run([sys.executable, "-m", "gnnote", "batch", str(src), "--to", "notability",
                               "--zip", str(out)], stdout=full, stderr=subprocess.PIPE, cwd=str(ROOT), env=env,
                              timeout=600)
    err = proc.stderr.decode("utf-8")
    assert proc.returncode == 0, err
    assert "note: cannot write to stdout ([Errno 28] No space left on device); the batch goes on" in err
    assert err.count("note: cannot write to stdout") == 1
    assert "Traceback" not in err and "Exception ignored" not in err and "cannot write the output" not in err
    assert sorted(_out(out.read_bytes()).namelist()) == ["a/x.note", "a/y.note", REPORT_NAME]
    assert not (tmp_path / "full.zip.part").exists()
    # stderr on a full disk: the warnings are dropped, the output is still written
    with open("/dev/full", "wb") as full:
        proc = subprocess.run([sys.executable, "-m", "gnnote", "batch", str(src), "--to", "notability",
                               "--zip", str(tmp_path / "full2.zip")], stdout=subprocess.PIPE, stderr=full,
                              cwd=str(ROOT), env=env, timeout=600)
    assert proc.returncode == 0 and b"wrote " in proc.stdout
    assert len(_out((tmp_path / "full2.zip").read_bytes()).namelist()) == 3


def test_cli_listing_errors_other_than_a_closed_pipe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                     capsys: pytest.CaptureFixture[str]) -> None:
    """V7-04 in-process: an ``OSError(EINVAL)`` from stdout (Windows' closed pipe) stops only
    the listing of a batch; ``info``, whose stdout is its output, still fails on it."""
    import errno

    gn = _note("goodnotes")
    src = tmp_path / "Notes.zip"
    src.write_bytes(_zip({"a/x.goodnotes": gn, "a/y.goodnotes": gn}))

    class Invalid(io.StringIO):
        def write(self, text: str) -> int:
            raise OSError(errno.EINVAL, "Invalid argument")

    monkeypatch.setattr(sys, "stdout", Invalid())
    out = tmp_path / "out.zip"
    assert main(["batch", str(src), "--to", "notability", "--zip", str(out)]) == 0
    err = capsys.readouterr().err
    assert "note: cannot write to stdout ([Errno 22] Invalid argument); the batch goes on" in err
    assert sorted(_out(out.read_bytes()).namelist()) == ["a/x.note", "a/y.note", REPORT_NAME]
    with pytest.raises(OSError):
        main(["formats"])


def test_cli_name_encoding_takes_only_code_pages_of_file_names(tmp_path: Path,
                                                              capsys: pytest.CaptureFixture[str]) -> None:
    """V6-05: ``--name-encoding`` took any codec: ``rot13`` ended in a LookupError traceback,
    ``utf-16`` (or EBCDIC ``cp037``) read every name as nonsense and skipped every note.  Now
    only a text encoding that reads ASCII as ASCII is taken.  V7-03: ``idna`` passed that
    probe but refuses the ``replace`` names are read with (a traceback), and ``utf-7`` (also
    ``hz``, ``raw_unicode_escape``) reads some ASCII after another character as something
    else (``C++ notes`` as ``C\ufffdnotes``): every printable ASCII character must read as
    itself next to every other, and every byte must read with ``replace``."""
    from gnnote import cli

    src = tmp_path / "Notes.zip"
    src.write_bytes(_dos_zip(["Ľubica.goodnotes", "Poznámky/Prednáška č. 1.goodnotes"], "cp852"))
    out = tmp_path / "out.zip"
    for value in ("rot13", "utf-16", "UTF-32", "cp037", "unicode_escape", "hex", "base64", "idna", "utf-7", "UTF7",
                  "hz", "raw_unicode_escape", "punycode", "undefined"):
        assert main(["batch", str(src), "--to", "notability", "--zip", str(out), "--name-encoding", value]) == 2
        captured = capsys.readouterr()
        assert f"argument --name-encoding: {value!r} is not a code page of file names" in captured.err, value
        assert "Traceback" not in captured.err and captured.out == "" and not out.exists()
    for value, name in (("852", "cp852"), ("CP852", "cp852"), ("ibm866", "cp866"), ("utf8", "utf-8"),
                        ("latin-1", "iso8859-1"), ("shift_jis", "shift_jis"), ("gbk", "gbk"), ("cp932", "cp932"),
                        ("1125", "cp1125"), ("cp720", "cp720")):
        assert cli._name_encoding(value) == name
    # every code page a language prefers reads names
    assert all(batch.name_code_page(e) for e in (*batch.NAME_ENCODINGS, *(e for v in batch._LANGUAGE_ENCODINGS.values()
                                                                        for e in v)))
    # a caller of the API that passes such a codec gets the default, not a traceback
    as_cp437 = sorted(n.encode("cp852").decode("cp437")
                      for n in ("Ľubica.goodnotes", "Poznámky/Prednáška č. 1.goodnotes"))
    for value in ("idna", "utf-7"):
        source = ZipSource(io.BytesIO(src.read_bytes()), "Notes.zip", name_encodings=(value,), guess_names=False)
        assert sorted(source.names) == as_cp437 and source.names_read_as == ("cp437",)  # the default
    assert main(["batch", str(src), "--to", "notability", "--zip", str(out), "--name-encoding", "cp852"]) == 0
    assert _out(out.read_bytes()).namelist() == ["Poznámky/Prednáška č. 1.note", "Ľubica.note", REPORT_NAME]
    capsys.readouterr()
    assert main(["batch", "--help"]) == 0
    assert "and those in DIR that go into --zip" in " ".join(capsys.readouterr().out.split())
