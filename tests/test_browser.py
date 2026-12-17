"""Tests for the browser worker's half of a batch (``gnnote.browser``, called by ``web/worker.js``).

Under Pyodide the read, chunk and progress callbacks are JavaScript functions; here they are
plain Python callables with the same signatures (and a stand-in for a ``JsProxy`` of an
``ArrayBuffer``), so these tests need neither a browser nor the reference samples, except the
last one, which skips cleanly without them.
"""
from __future__ import annotations

import io
import json
import os
import zipfile
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest

from gnnote import browser, formats
from gnnote.batch import REPORT_NAME
from gnnote.convert import Options, detect_format, to_document
from gnnote.model import Document, Page, Point, Stroke

MB = 1024 * 1024


def _note(fmt: str, title: str = "Mini") -> bytes:
    page = Page(455.04, 588.45)
    page.strokes.append(Stroke([Point(30, 30, 2.0), Point(90, 70, 2.0), Point(150, 30, 2.0)], width=2.0))
    return formats.get(fmt).write(Document(title=title, pages=[page]), Options())


def _zip(members: Dict[str, bytes], method: int = zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", method) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


class FakeArrayBuffer:
    """What a ``JsProxy`` of an ``ArrayBuffer`` offers Python: ``to_bytes()``."""

    def __init__(self, data: bytes):
        self._data = data

    def to_bytes(self) -> bytes:
        return self._data


class NotReadableError(Exception):
    """A browser read failure as Pyodide raises it: a ``JsException`` with the JS ``name``."""

    name = "NotReadableError"


class Files:
    """The worker's ``read(index, start, end)`` over in-memory files; records every read."""

    def __init__(self, blobs: List[bytes], broken: Tuple[int, ...] = ()):
        self.blobs = blobs
        self.broken = broken
        self.calls: List[Tuple[int, int, int]] = []

    def read(self, index: int, start: int, end: int) -> FakeArrayBuffer:
        self.calls.append((index, start, end))
        if index in self.broken:
            raise NotReadableError("The requested file could not be read, typically due to permission problems "
                                   "that have occurred after a reference to a file was acquired.")
        return FakeArrayBuffer(self.blobs[index][start:end])


class Output:
    """The worker's ``write_chunk`` and ``progress`` callbacks."""

    def __init__(self) -> None:
        self.chunks: List[bytes] = []
        self.events: List[Tuple[int, int, str, str]] = []

    def write(self, chunk: bytes) -> None:
        self.chunks.append(bytes(chunk))

    def progress(self, done: int, total: int, path: str, status: str) -> None:
        self.events.append((done, total, path, status))

    def zip(self) -> zipfile.ZipFile:
        zf = zipfile.ZipFile(io.BytesIO(b"".join(self.chunks)))
        assert zf.testzip() is None
        return zf


def _files_session(files: Dict[str, bytes], name: str = "Notes", broken: Tuple[int, ...] = (),
                   max_item_bytes: Optional[int] = None) -> Tuple[browser.Session, Files]:
    reader = Files(list(files.values()), broken)
    spec = {"kind": "files", "name": name, "files": [[path, len(blob)] for path, blob in files.items()]}
    return browser.Session(json.dumps(spec), reader.read, max_item_bytes), reader


def _zip_session(data: bytes, name: str = "Notes.zip") -> Tuple[browser.Session, Files]:
    reader = Files([data])
    return browser.Session(json.dumps({"kind": "zip", "name": name, "size": len(data)}), reader.read), reader


def _run(session: browser.Session, options: Dict[str, Any], include_pdf: bool = False,
         cancel_after: Optional[int] = None) -> Tuple[Dict[str, Any], Output]:
    out = Output()
    started = json.loads(session.start(json.dumps(options), include_pdf, out.write, out.progress, chunk_size=4096))
    assert started["ok"], started
    steps = 0
    while True:
        if cancel_after is not None and steps >= cancel_after:
            break
        state = session.step()
        if state != 1:
            break
        steps += 1
    finished = json.loads(session.finish(cancel_after is not None))
    session.close()
    return finished, out


# --------------------------------------------------------------------------- classify

def test_classify_a_note_and_an_archive_from_small_reads() -> None:
    note = _note("notability")  # a .note is a ZIP: one note
    reader = Files([note])
    answer = json.loads(browser.classify(len(note), lambda s, e: reader.read(0, s, e), "Lecture.zip"))
    assert answer["ok"] and answer["kind"] == "note"

    filler = os.urandom(2 * MB)
    archive = _zip({"Notes/a.goodnotes": _note("goodnotes"), "Notes/b.note": note, "Notes/film.mp4": filler},
                   zipfile.ZIP_STORED)
    reader = Files([archive])
    answer = json.loads(browser.classify(len(archive), lambda s, e: reader.read(0, s, e), "Notes.zip"))
    assert answer["ok"] and answer["kind"] == "archive"
    # the end records, the central directory and the head: never the members themselves
    assert answer["reads"]["bytes"] < 300 * 1024 and answer["reads"]["largest"] <= 65536 + 22
    assert answer["reads"]["count"] == len(reader.calls) <= 8


def test_classify_reports_an_unreadable_file() -> None:
    reader = Files([b"PK" + bytes(5000)], broken=(0,))
    answer = json.loads(browser.classify(5002, lambda s, e: reader.read(0, s, e), "Notes.zip"))
    assert not answer["ok"] and answer["code"] == "unreadable"
    assert answer["reads"]["error"] == "NotReadableError" and answer["reads"]["failures"] >= 1


def test_classify_leaves_a_damaged_zip_to_the_single_file_path() -> None:
    junk = b"PK\x03\x04" + os.urandom(3000)
    reader = Files([junk])
    answer = json.loads(browser.classify(len(junk), lambda s, e: reader.read(0, s, e), "broken.zip"))
    assert answer == {"ok": True, "kind": "note", "reads": answer["reads"]}


# --------------------------------------------------------------------------- inspect

def test_inspect_a_folder_selection_reads_only_heads_of_unknown_files() -> None:
    files = {
        "Notes/Bio/Lecture 1.goodnotes": _note("goodnotes", "L1"),
        "Notes/Bio/Lecture 1.pdf": b"%PDF-1.4\n%%EOF\n",
        "Notes/Math/algebra.note": _note("notability", "A"),
        "Notes/Math/scan.bin": os.urandom(200 * 1024),
        "Notes/.DS_Store": b"\0" * 10,
    }
    session, reader = _files_session(files)
    answer = json.loads(session.inspect("notability", False))
    assert answer["ok"], answer
    summary = answer["summary"]
    assert summary["itemCount"] == 2 and summary["counts"] == {"goodnotes": 1, "notability": 1}
    assert summary["actions"] == {"convert": 1, "copy": 1}
    assert summary["pdfSkipped"] == 1 and summary["ignored"] == 1 and summary["folders"] == 2
    assert [i["output"] for i in summary["items"]] == ["Notes/Bio/Lecture 1.note", "Notes/Math/algebra.note"]
    # only the file whose extension says nothing was looked into, and only its first 64 KB
    assert reader.calls == [(3, 0, 65536)]
    # the PDF checkbox and another target re-plan the same opened input
    again = json.loads(session.inspect("goodnotes", True))["summary"]
    assert again["itemCount"] == 3 and again["actions"] == {"convert": 2, "copy": 1}
    session.close()


def test_the_pages_languages_choose_the_code_page_of_dos_names() -> None:
    """A ZIP from Windows' "Compressed folder" holds names in the system's DOS code page; the
    page sends its language and the browser's, and the names are read in theirs first."""
    from tests.rawzip_builder import raw_zip

    data = raw_zip([("Ľubica.goodnotes".encode("cp852"), _note("goodnotes"))])
    seen = {}
    for languages in (None, ["en", "en-US"], ["sk", "en-US"], ["uk", "sk-SK"], "not a list"):
        spec: Dict[str, Any] = {"kind": "zip", "name": "Notes.zip", "size": len(data)}
        if languages is not None:
            spec["languages"] = languages
        session = browser.Session(json.dumps(spec), Files([data]).read)
        summary = json.loads(session.inspect("notability", False))["summary"]
        seen[str(languages)] = [i["path"] for i in summary["items"]]
        assert any("not marked as UTF-8" in n for n in summary["notes"])
        session.close()
    assert seen["None"] == seen["['en', 'en-US']"] == seen["not a list"] == ["òubica.goodnotes"]
    assert seen["['sk', 'en-US']"] == seen["['uk', 'sk-SK']"] == ["Ľubica.goodnotes"]
    # the batch writes them so, and a folder selection passes the languages to nested archives
    files = {"Notes/Archive.zip": data}
    session = browser.Session(json.dumps({"kind": "files", "name": "Notes", "languages": ["sk"],
                                          "files": [[p, len(b)] for p, b in files.items()]}), Files([data]).read)
    finished, out = _run(session, {"target": "notability"})
    assert finished["ok"] and out.zip().namelist() == ["Notes/Archive/Ľubica.note", "gnnote-report.txt"]


def test_inspect_failures_have_codes() -> None:
    session, _ = _zip_session(b"this is not a zip archive at all" * 10)
    answer = json.loads(session.inspect("notability"))
    assert not answer["ok"] and answer["code"] == "invalid" and answer["message"]

    data = _zip({"a.note": _note("notability")})
    reader = Files([data], broken=(0,))
    session = browser.Session(json.dumps({"kind": "zip", "name": "x.zip", "size": len(data)}), reader.read)
    answer = json.loads(session.inspect("notability"))
    assert not answer["ok"] and answer["code"] == "unreadable" and answer["reads"]["error"] == "NotReadableError"

    session, _ = _files_session({"a.goodnotes": _note("goodnotes")})
    answer = json.loads(session.inspect("collanote"))  # read-only format as target
    assert not answer["ok"] and answer["code"] == "invalid"

    with pytest.raises(ValueError):
        browser.Session(json.dumps({"kind": "folder"}), Files([]).read)


def test_inspect_budget_code(monkeypatch: pytest.MonkeyPatch) -> None:
    files = {f"n{i}.note": b"x" for i in range(5)}
    reader = Files(list(files.values()))
    spec = {"kind": "files", "name": "many", "files": [[p, 1] for p in files]}
    session = browser.Session(json.dumps(spec), reader.read)
    session.limits.max_members = 3
    answer = json.loads(session.inspect("goodnotes"))
    assert not answer["ok"] and answer["code"] == "budget"


# --------------------------------------------------------------------------- batch

def test_batch_of_a_zip_streams_chunks_and_reports_progress() -> None:
    members = {
        "Notes/Bio/Lecture 1.goodnotes": _note("goodnotes", "L1"),
        "Notes/Bio/Lecture 2.goodnotes": _note("goodnotes", "L2"),
        "Notes/Math/algebra.note": _note("notability", "A"),
        "Notes/readme.txt": b"my notes",
        "__MACOSX/Notes/._algebra.note": b"junk",
    }
    session, reader = _zip_session(_zip(members))
    finished, out = _run(session, {"target": "notability", "paper": "plain", "pressure": True, "simplify": 0,
                                   "title": "ignored"})
    assert finished["ok"], finished
    assert finished["filename"] == "Notes (Notability).zip"
    result = finished["result"]
    assert result["totals"] == {"items": 3, "converted": 2, "copied": 1, "failed": 0, "notProcessed": 0,
                                "skippedFiles": 1, "ignored": 1}
    assert result["includePdf"] is False and result["cancelled"] is False
    zf = out.zip()
    names = zf.namelist()
    assert names[-1] == REPORT_NAME
    assert sorted(names[:-1]) == ["Notes/Bio/Lecture 1.note", "Notes/Bio/Lecture 2.note", "Notes/Math/algebra.note"]
    for name in names[:-1]:
        data = zf.read(name)
        assert detect_format(name, data) == "notability"
        assert to_document(data, name).pages
    # several chunks, each at most the chunk size (the last one shorter)
    assert len(out.chunks) > 1 and max(len(c) for c in out.chunks) <= 4096
    # progress before and after every item, in order
    statuses = [(e[0], e[3]) for e in out.events]
    assert statuses == [(0, "converting"), (1, "converted"), (1, "converting"), (2, "converted"),
                        (2, "copying"), (3, "copied")]
    assert all(e[1] == 3 for e in out.events)
    assert finished["reads"]["count"] == len(reader.calls)


def test_batch_of_files_keeps_going_past_an_unreadable_file() -> None:
    files = {
        "Notes/a.goodnotes": _note("goodnotes", "A"),
        "Notes/cloud.goodnotes": _note("goodnotes", "B"),
        "Notes/c.goodnotes": _note("goodnotes", "C"),
    }
    session, _ = _files_session(files, broken=(1,))
    finished, out = _run(session, {"target": "notability"})
    assert finished["ok"], finished
    items = {i["path"]: i for i in finished["result"]["items"]}
    assert items["Notes/cloud.goodnotes"]["status"] == "failed"
    assert items["Notes/cloud.goodnotes"]["code"] == "unreadable"
    assert "NotReadableError" in items["Notes/cloud.goodnotes"]["error"]
    assert items["Notes/a.goodnotes"]["status"] == items["Notes/c.goodnotes"]["status"] == "converted"
    assert finished["reads"]["error"] == "NotReadableError"
    zf = out.zip()
    assert sorted(zf.namelist()) == ["Notes/a.note", "Notes/c.note", REPORT_NAME]
    assert "FAILED" in zf.read(REPORT_NAME).decode("utf-8")


def test_batch_item_too_large_for_the_browser() -> None:
    big = _note("goodnotes", "Big")
    files = {"Big.goodnotes": big, "small.note": _note("notability")}
    session, reader = _files_session(files, max_item_bytes=len(big) - 1)
    finished, _ = _run(session, {"target": "notability"})
    item = next(i for i in finished["result"]["items"] if i["path"] == "Big.goodnotes")
    assert item["status"] == "failed" and item["code"] == "too_large"
    assert "gnnote" in item["error"]  # points to the command-line tool
    assert not any(c[0] == 0 for c in reader.calls)  # never read


def test_cancel_finishes_the_zip_with_what_was_done() -> None:
    files = {f"Notes/n{i}.goodnotes": _note("goodnotes", f"n{i}") for i in range(4)}
    session, _ = _files_session(files)
    finished, out = _run(session, {"target": "notability"}, cancel_after=1)
    result = finished["result"]
    assert result["cancelled"] is True
    assert result["totals"]["converted"] == 1 and result["totals"]["notProcessed"] == 3
    assert [i["code"] for i in result["items"]][1:] == ["cancelled"] * 3
    assert sorted(out.zip().namelist()) == ["Notes/n0.note", REPORT_NAME]


def test_a_failing_output_stops_the_batch() -> None:
    files = {f"n{i}.goodnotes": _note("goodnotes", f"n{i}") for i in range(3)}
    session, _ = _files_session(files)

    def write(chunk: bytes) -> None:
        raise RuntimeError("the disk is full")

    assert json.loads(session.start(json.dumps({"target": "notability"}), False, write, None, chunk_size=16))["ok"]
    assert session.step() == -1
    assert session.step() == -1
    finished = json.loads(session.finish(False))
    assert not finished["ok"] and finished["code"] == "output" and "disk is full" in finished["message"]
    session.close()


def test_start_validates_options_and_finish_needs_a_start() -> None:
    session, _ = _files_session({"a.note": _note("notability")})
    out = Output()
    for options in ({"target": "collanote"}, {"paper": "fancy"}, {"simplify": -1}, {"pdf_ink": "x"}):
        answer = json.loads(session.start(json.dumps(options), False, out.write))
        assert not answer["ok"] and answer["code"] == "invalid", options
    assert json.loads(session.finish())["code"] == "error"
    assert session.step() == 0
    # a target of None sends every note to its own default app and copies nothing
    answer = json.loads(session.start(json.dumps({"target": None}), False, out.write))
    assert answer == {"ok": True, "total": 1}
    while session.step() == 1:
        pass
    finished = json.loads(session.finish())
    assert finished["filename"] == "Notes (converted).zip"
    assert finished["result"]["items"][0]["targetFormat"] == "goodnotes"
    session.close()


def test_reads_stay_near_the_largest_note() -> None:
    """The read spy of the worker's path: a large stored file that is not a note is never read,
    and no read is larger than the largest note (plus the 64 KB header block)."""
    notes = {f"Notes/n{i}.goodnotes": _note("goodnotes", f"n{i}") for i in range(3)}
    filler = os.urandom(6 * MB)
    data = _zip({**notes, "Notes/Videos/lecture.mp4": filler}, zipfile.ZIP_STORED)
    session, reader = _zip_session(data)
    finished, _ = _run(session, {"target": "notability"})
    assert finished["result"]["totals"]["converted"] == 3
    reads = finished["reads"]
    largest_note = max(len(v) for v in notes.values())
    assert reads["largest"] <= max(largest_note, 65536 + 22) + 1024
    assert reads["bytes"] < len(data) // 10
    assert reads["count"] == len(reader.calls)


def test_a_folder_selection_from_real_samples(samples: Any) -> None:
    gn = samples.goodnotes_files()
    note = samples.note_files()
    if not gn or not note:
        pytest.skip("no GoodNotes / Notability samples")
    files = {"Class/Bio/" + gn[0].name: gn[0].read_bytes(), "Class/Math/" + note[0].name: note[0].read_bytes()}
    session, _ = _files_session(files, name="Class")
    summary = json.loads(session.inspect("goodnotes"))["summary"]
    assert summary["itemCount"] == 2 and summary["actions"] == {"convert": 1, "copy": 1}
    finished, out = _run(session, {"target": "goodnotes"})
    assert finished["result"]["totals"]["converted"] == 1 and finished["result"]["totals"]["copied"] == 1
    zf = out.zip()
    for name in zf.namelist():
        if name != REPORT_NAME:
            assert detect_format(name, zf.read(name)) == "goodnotes"


def test_read_log_counts_and_records_the_first_failure() -> None:
    log = browser.ReadLog()
    calls: List[Tuple[int, int]] = []

    def read(start: int, end: int) -> bytes:
        calls.append((start, end))
        if start >= 100:
            raise OSError("gone")
        return b"x" * (end - start)

    wrapped: Callable[[int, int], Any] = log.wrap(read)
    assert wrapped(0, 10) == b"x" * 10 and wrapped(10, 60) == b"x" * 50
    with pytest.raises(OSError):
        wrapped(100, 120)
    assert log.to_dict() == {"count": 2, "bytes": 60, "largest": 50, "failures": 1, "error": "OSError"}


def test_a_file_that_shrank_after_it_was_chosen_is_unreadable() -> None:
    """A read returning fewer bytes than asked (the file changed on disk) counts as a failed
    read, so an archive that cannot be opened because of it is reported as unreadable."""
    data = _zip({"a.note": _note("notability"), "b.note": _note("notability")})

    class Shrunk:
        def __init__(self, blob: bytes):
            self.byteLength = len(blob)
            self._blob = blob

        def to_bytes(self) -> bytes:
            return self._blob

    def read(index: int, start: int, end: int) -> Shrunk:
        return Shrunk(data[start:end][: max(0, (end - start) // 2)])

    session = browser.Session(json.dumps({"kind": "zip", "name": "x.zip", "size": len(data)}), read)
    answer = json.loads(session.inspect("goodnotes"))
    assert not answer["ok"] and answer["code"] == "unreadable" and answer["reads"]["error"] == "ShortRead"
    answer = json.loads(browser.classify(len(data), lambda s, e: read(0, s, e), "x.zip"))
    assert not answer["ok"] and answer["code"] == "unreadable"


def test_start_uses_the_summary_plan_and_nested_archives_are_capped() -> None:
    """The summary's plan is converted as it is (a nested archive is not inflated a second
    time just to plan again), and a compressed archive inside the input is opened only up to
    the browser's note limit: the worker's temporary files live in memory."""
    gn = _note("goodnotes")
    inner = _zip({"a.goodnotes": gn, "b.goodnotes": gn, "pad.bin": bytes(300_000)}, zipfile.ZIP_STORED)
    data = _zip({"Small.zip": _zip({"c.goodnotes": gn, "d.goodnotes": gn}), "Old.zip": inner, "e.goodnotes": gn})
    reader = Files([data])
    session = browser.Session(json.dumps({"kind": "zip", "name": "Notes.zip", "size": len(data)}), reader.read,
                              max_item_bytes=200_000)
    summary = json.loads(session.inspect("notability", False))["summary"]
    assert sorted(i["path"] for i in summary["items"]) == ["Small/c.goodnotes", "Small/d.goodnotes", "e.goodnotes"]
    assert summary["notes"] == ["Old.zip: the ZIP archive is 1 MB unpacked; archives inside the input are opened up "
                                "to 1 MB here (gnnote batch on a computer opens larger ones)"]
    planned = len(reader.calls)
    out = Output()
    started = json.loads(session.start(json.dumps({"target": "notability"}), False, out.write, out.progress))
    assert started == {"ok": True, "total": 3}
    assert len(reader.calls) == planned  # nothing read again to plan
    while session.step() == 1:
        pass
    finished = json.loads(session.finish(False))
    assert finished["result"]["totals"]["converted"] == 3 and finished["result"]["notes"] == summary["notes"]
    session.close()
    # another target than the summary's: planned again for that target
    session = browser.Session(json.dumps({"kind": "zip", "name": "Notes.zip", "size": len(data)}), Files([data]).read)
    json.loads(session.inspect("notability", False))
    finished, _ = _run(session, {"target": "goodnotes"})
    assert {i["status"] for i in finished["result"]["items"]} == {"copied"}
