"""Tests for the command-line interface (``gnnote.cli`` and ``python -m gnnote``).

Synthetic files are built with the project's own writers so the tests run without the
reference samples; the sample-based test only asserts invariants per file plus an exact
allow-list for files whose content is pinned elsewhere, so unknown sample files cannot
break it.
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from gnnote import __version__, formats
from gnnote.cli import _escaping, build_parser, describe, main
from gnnote.convert import GOODNOTES, NOTABILITY, Options
from gnnote.goodnotes.reader import read_goodnotes
from gnnote.goodnotes.writer import write_goodnotes
from gnnote.model import Document, Page, Point, Stroke, TextBox
from gnnote.notability.reader import read_note
from gnnote.notability.writer import write_note

ROOT = Path(__file__).resolve().parent.parent


# --------------------------------------------------------------------------- helpers

def _doc(title: str = "Mini") -> Document:
    page = Page(455.04, 588.45)
    page.strokes.append(Stroke([Point(30, 30, 2.0), Point(90, 70, 2.0), Point(150, 30, 2.0)], width=2.0))
    page.strokes.append(Stroke([Point(40, 200, 8.0), Point(240, 200, 8.0)], color=(1.0, 0.9, 0.0, 0.5),
                               kind="highlighter", width=8.0))
    page.texts.append(TextBox(30, 300, 200, 40, "hello"))
    return Document(title=title, pages=[page], source_format=NOTABILITY)


@pytest.fixture
def note_file(tmp_path: Path) -> Path:
    path = tmp_path / "Mini.note"
    path.write_bytes(write_note(_doc(), Options()))
    return path


@pytest.fixture
def goodnotes_file(tmp_path: Path) -> Path:
    path = tmp_path / "Mini.goodnotes"
    path.write_bytes(write_goodnotes(_doc(), Options()))
    return path


def run_cli(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    """``python -m gnnote ARGS`` in a subprocess with the repository on ``PYTHONPATH``."""
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    return subprocess.run([sys.executable, "-m", "gnnote", *args], capture_output=True, text=True,
                          env=env, cwd=str(cwd or ROOT), timeout=600)


# --------------------------------------------------------------------------- parser / usage

def test_version_and_help_exit_zero() -> None:
    proc = run_cli("--version")
    assert proc.returncode == 0 and proc.stdout.strip() == f"gnnote {__version__}"
    proc = run_cli("--help")
    assert proc.returncode == 0
    for word in ("convert", "info", "batch"):
        assert word in proc.stdout
    proc = run_cli("convert", "--help")
    assert proc.returncode == 0
    for flag in ("--paper", "--no-pressure", "--simplify", "--ribbon", "--title", "-o"):
        assert flag in proc.stdout
    proc = run_cli("batch", "--help")
    assert "--to" in proc.stdout and "--ribbon" not in proc.stdout and "--title" not in proc.stdout


def test_usage_errors_exit_two(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 2
    assert "usage" in capsys.readouterr().err
    assert main(["convert"]) == 2
    assert main(["convert", "x.note", "--paper", "lined"]) == 2
    assert main(["batch", "d", "--to", "keynote"]) == 2
    assert main(["frobnicate"]) == 2
    assert main(["--help"]) == 0
    assert main(["--version"]) == 0
    assert capsys.readouterr().out.strip().endswith(__version__)
    proc = run_cli()
    assert proc.returncode == 2 and "usage" in proc.stderr
    proc = run_cli("convert", "a.note", "--simplify", "abc")
    assert proc.returncode == 2


def test_build_parser_defaults() -> None:
    args = build_parser().parse_args(["convert", "in.note"])
    assert (args.paper, args.pressure, args.simplify, args.ribbon, args.title, args.output) == \
        ("plain", True, 0.0, False, None, None)
    args = build_parser().parse_args(["batch", "dir", "--no-pressure", "--simplify", "0.5", "--paper", "pdf"])
    assert (args.paper, args.pressure, args.simplify, args.target) == ("pdf", False, 0.5, None)


# --------------------------------------------------------------------------- convert

def test_convert_default_output_next_to_input(note_file: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["convert", str(note_file)]) == 0
    out = note_file.with_name("Mini.goodnotes")
    assert out.is_file()
    captured = capsys.readouterr()
    assert "Mini.note -> " in captured.out and "notability -> goodnotes" in captured.out
    assert "1 pages, 2 strokes, 0 images, 1 texts, 0 PDFs" in captured.out
    for line in captured.err.splitlines():
        assert line.startswith("warning: ")
    back = read_goodnotes(out.read_bytes())
    assert back.title == "Mini" and [len(p.strokes) for p in back.pages] == [2]


def test_convert_output_file_and_directory_and_options(goodnotes_file: Path, note_file: Path,
                                                       tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    proc = run_cli("convert", str(goodnotes_file), "-o", str(out_dir) + os.sep, "--paper", "pdf",
                   "--no-pressure", "--simplify", "0.5", "--title", "Renamed")
    assert proc.returncode == 0, proc.stderr
    produced = out_dir / "Mini.note"
    assert produced.is_file()
    note = read_note(produced.read_bytes())
    assert note.title == "Renamed"
    assert all(p.background is not None for p in note.pages)  # --paper pdf: PDF-backed pages
    for page in note.pages:
        for s in page.strokes:
            widths = [pt.width for pt in s.points]
            assert max(widths) - min(widths) < 1e-6  # --no-pressure: constant widths

    explicit = tmp_path / "custom name.note"
    proc = run_cli("convert", str(goodnotes_file), "-o", str(explicit))
    assert proc.returncode == 0, proc.stderr
    assert explicit.is_file() and read_note(explicit.read_bytes()).title == "Mini"
    # --ribbon is experimental and currently falls back to flat strokes with a warning
    proc = run_cli("convert", str(note_file), "-o", str(tmp_path / "r.goodnotes"), "--ribbon")
    assert proc.returncode == 0, proc.stderr
    assert (tmp_path / "r.goodnotes").is_file() and "ribbon" in proc.stderr.lower()


def test_convert_failures_exit_one(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["convert", str(tmp_path / "missing.note")]) == 1
    assert "cannot read" in capsys.readouterr().err
    junk = tmp_path / "junk.txt"
    junk.write_bytes(b"hello")
    assert main(["convert", str(junk)]) == 1
    assert "not a supported note file" in capsys.readouterr().err
    bad = tmp_path / "bad.note"
    bad.write_bytes(b"PK\x03\x04 not really a zip")
    assert main(["convert", str(bad)]) == 1
    assert capsys.readouterr().err.startswith("error:")
    proc = run_cli("convert", str(bad))
    assert proc.returncode == 1 and "Traceback" not in proc.stderr


# --------------------------------------------------------------------------- info

def test_info_text_and_json(note_file: Path, goodnotes_file: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["info", str(note_file)]) == 0
    text = capsys.readouterr().out
    assert "Format:  notability" in text and "Title:   Mini" in text and "Pages:   1" in text
    assert "strokes     2" in text and "texts   1" in text

    proc = run_cli("info", str(goodnotes_file), "--json")
    assert proc.returncode == 0, proc.stderr
    info = json.loads(proc.stdout)
    assert info["format"] == GOODNOTES and info["title"] == "Mini"
    assert info["totals"] == {"pages": 1, "strokes": 2, "images": 0, "texts": 1, "pdfs": 0}
    page = info["pages"][0]
    assert page["index"] == 1 and page["builtin_template"] is True and page["paper"] == "plain"
    assert page["background"]["page"] == 1
    assert (page["width"], page["height"]) == (455.04, 588.45)
    assert isinstance(info["warnings"], list)

    described = describe(note_file.read_bytes(), note_file.name)
    assert described["format"] == NOTABILITY and described["pages"][0]["background"] is None
    assert json.dumps(described)  # JSON-serialisable


def test_info_failures_exit_one(tmp_path: Path) -> None:
    assert main(["info", str(tmp_path / "nope.goodnotes")]) == 1
    junk = tmp_path / "x.bin"
    junk.write_bytes(b"nothing")
    assert main(["info", str(junk)]) == 1
    proc = run_cli("info", str(junk))
    assert proc.returncode == 1 and proc.stderr.startswith("error:")



# --------------------------------------------------------------------------- output encoding

def _wrapper(encoding: str, errors: str) -> Tuple[io.BytesIO, io.TextIOWrapper]:
    raw = io.BytesIO()
    return raw, io.TextIOWrapper(raw, encoding=encoding, errors=errors, newline="", write_through=True)


def test_streams_that_refuse_a_character_write_an_escape_while_the_cli_runs() -> None:
    """``_escaping``: Windows gives stdout redirected to a file or a pipe the ANSI code page
    with errors='strict'.  While the CLI runs, such a stream writes a backslash escape for
    what it cannot hold (as stderr always does), and it is given back as it was."""
    raw, stream = _wrapper("cp1250", "strict")
    with _escaping(stream) as out:
        assert out is stream
        print("📚 Chémia 日本 \udce9", file=out)
    assert raw.getvalue() == "\\U0001f4da Chémia \\u65e5\\u672c \\udce9\n".encode("cp1250")
    assert stream.errors == "strict"
    # UTF-8, strict (a UTF-8 locale on Linux): a lone surrogate, from a name that is not UTF-8
    raw, stream = _wrapper("utf-8", "strict")
    with _escaping(stream) as out:
        print("📚 \udce9", file=out)
    assert raw.getvalue() == "📚 \\udce9\n".encode("utf-8") and stream.errors == "strict"
    # surrogateescape refuses what a code page cannot hold (ASCII: a C locale without UTF-8 mode)
    raw, stream = _wrapper("ascii", "surrogateescape")
    with _escaping(stream) as out:
        print("📚", file=out)
    assert raw.getvalue() == b"\\U0001f4da\n" and stream.errors == "surrogateescape"
    # streams that refuse nothing are handed through untouched
    for stream in (io.StringIO(), _wrapper("cp1250", "replace")[1], _wrapper("cp1250", "backslashreplace")[1],
                   _wrapper("utf-8", "surrogatepass")[1], None):
        with _escaping(stream) as out:
            assert out is stream
    # V6-04: UTF-8 with surrogateescape (Python's stdout under LANG=C.UTF-8, C or POSIX, and
    # with PYTHONUTF8=1) refuses a lone surrogate other than U+DC80..U+DCFF, such as half an
    # emoji: that one is escaped, while a name that is not UTF-8 still goes out as the bytes
    # it came in as
    raw, keep = _wrapper("utf-8", "surrogateescape")
    with _escaping(keep) as out:
        assert out is keep
        print("Prednáška \udce9 Lekcia \ud83d \udc41", file=out)
    assert raw.getvalue() == "Prednáška ".encode("utf-8") + b"\xe9 Lekcia \\ud83d \\udc41\n"
    assert keep.errors == "surrogateescape"
    raw, stream = _wrapper("ascii", "surrogateescape")
    with _escaping(stream) as out:
        print("\udce9\ud83d\xe9", file=out)
    assert raw.getvalue() == b"\xe9\\ud83d\\xe9\n" and stream.errors == "surrogateescape"


def test_a_stream_that_cannot_be_reconfigured_is_written_through_an_escaping_writer() -> None:
    class Legacy:
        encoding, errors = "cp1250", "strict"

        def __init__(self) -> None:
            self.data = b""
            self.flushed = False

        def write(self, text: str) -> int:
            self.data += text.encode(self.encoding, self.errors)
            return len(text)

        def flush(self) -> None:
            self.flushed = True

    legacy = Legacy()
    with _escaping(legacy) as out:
        assert out is not legacy
        print("📚 Chémia", file=out, flush=True)
        assert out.encoding == "cp1250"  # other attributes are the stream's
    assert legacy.data == "\\U0001f4da Chémia\n".encode("cp1250") and legacy.flushed
    # one with surrogateescape keeps the bytes of a name that is not UTF-8
    legacy = Legacy()
    legacy.encoding, legacy.errors = "utf-8", "surrogateescape"
    with _escaping(legacy) as out:
        print("Prednáška \udce9 \ud83d", file=out)
    assert legacy.data == "Prednáška ".encode("utf-8") + b"\xe9 \\ud83d\n"


def test_convert_and_info_on_a_stdout_that_cannot_hold_the_name(tmp_path: Path) -> None:
    """``PYTHONIOENCODING=cp1250:strict`` (stdout redirected on a Slovak Windows): convert and
    info print an emoji in a name as an escape, and ``info --json`` stays valid JSON."""
    source = tmp_path / "📚 Chémia.goodnotes"
    source.write_bytes(write_goodnotes(_doc("📚 Chémia"), Options()))
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONIOENCODING="cp1250:strict")

    def run(*args: str) -> str:
        proc = subprocess.run([sys.executable, "-m", "gnnote", *args], capture_output=True, env=env,
                              cwd=str(ROOT), timeout=600)
        err = proc.stderr.decode("cp1250")
        assert proc.returncode == 0 and "Traceback" not in err, err
        return proc.stdout.decode("cp1250")

    out = run("convert", str(source), "-o", str(tmp_path / "out.note"))
    assert out.startswith("\\U0001f4da Chémia.goodnotes -> ") and (tmp_path / "out.note").is_file()
    out = run("info", str(source))
    assert "File:    \\U0001f4da Chémia.goodnotes" in out
    info: Dict[str, Any] = json.loads(run("info", str(source), "--json"))
    assert info["file"] == "📚 Chémia.goodnotes" and info["title"] == "📚 Chémia"
    # a name the code page holds is written as it is, not escaped
    plain = tmp_path / "Chémia.goodnotes"
    plain.write_bytes(write_goodnotes(_doc("Chémia"), Options()))
    assert '"file": "Chémia.goodnotes"' in run("info", str(plain), "--json")


def test_info_prints_a_title_cut_in_the_middle_of_an_emoji(tmp_path: Path) -> None:
    """V6-04: Python's stdout is UTF-8 with surrogateescape under LANG=C.UTF-8, C or POSIX
    (the project's Docker image, CI runners) and with PYTHONUTF8=1; surrogateescape refuses a
    lone surrogate such as half an emoji, which a Flexcil title may hold (JSON accepts
    '\\ud83d').  ``gnnote info`` ended in a traceback; now the title is shown escaped, and a
    title's control characters cannot send terminal escapes or forge lines either."""
    from tests.test_flexcil import one_stroke_doc

    cut = tmp_path / "sur.flx"
    cut.write_bytes(one_stroke_doc("Lekcia \ud83d", "K1"))
    evil = tmp_path / "evil.flx"
    evil.write_bytes(one_stroke_doc("Bad\x1b]0;owned\x07\nPages:   99", "K2"))
    base = {k: v for k, v in os.environ.items()
            if k not in ("PYTHONIOENCODING", "PYTHONUTF8", "LC_ALL", "LC_CTYPE", "LANG")}

    def run(env: Dict[str, str], *args: str) -> bytes:
        proc = subprocess.run([sys.executable, "-m", "gnnote", "info", *args], capture_output=True,
                              env=dict(base, PYTHONPATH=str(ROOT), **env), cwd=str(ROOT), timeout=600)
        assert proc.returncode == 0 and b"Traceback" not in proc.stderr, (env, proc.stderr)
        return proc.stdout

    for env in ({"LC_ALL": "C"}, {"LC_ALL": "C.UTF-8"}, {"PYTHONUTF8": "1"}, {"PYTHONIOENCODING": "utf-8:strict"},
                {"PYTHONIOENCODING": "cp1250:strict"}):
        assert b"Title:   Lekcia \\ud83d\n" in run(env, str(cut)), env
        out = run(env, str(evil))
        assert b"\x1b" not in out and b"\x07" not in out, env
        assert b"Title:   Bad\\x1b]0;owned\\x07\\x0aPages:   99\n" in out
        assert len([line for line in out.splitlines() if line.startswith(b"Pages:")]) == 1
        # --json keeps the title as JSON writes it
        assert json.loads(run(env, str(cut), "--json"))["title"] == "Lekcia \ud83d"


def test_convert_and_info_errors_and_warnings_cannot_send_terminal_escapes(tmp_path: Path,
                                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    """V7-05: ``convert``'s warnings and the errors of ``convert`` and ``info`` quote names from
    inside the note (``Saber archive: {member} could not be read``, ``Archive member {name} is
    damaged``) and were printed as they are, so a crafted note could set the terminal's title,
    clear it, or forge lines.  They go through ``display()`` now, as ``batch`` prints them."""
    import zipfile

    member = "x\x1b]0;OWNED\x07\x1b[2J\x1b[31m.sbn2"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(member, b'{"v": 19, "pages": []}' * 200)
    data = bytearray(buf.getvalue())
    with zipfile.ZipFile(io.BytesIO(bytes(data))) as zf:
        info = zf.infolist()[0]
    start = info.header_offset + 30 + len(info.filename.encode()) + len(info.extra)
    data[start:start + info.compress_size] = b"\xff" * info.compress_size  # damaged
    evil = tmp_path / "evil.sbn2"
    evil.write_bytes(bytes(data))
    shown = "Saber archive: x\\x1b]0;OWNED\\x07\\x1b[2J\\x1b[31m.sbn2 could not be read"
    for args in (["convert", str(evil), "--to", NOTABILITY, "-o", str(tmp_path / "out") + os.sep],
                 ["info", str(evil)], ["info", str(evil), "--json"]):
        proc = run_cli(*args)
        assert proc.returncode == 1, (args, proc.stderr)
        assert "\x1b" not in proc.stderr and "\x07" not in proc.stderr, args
        assert proc.stderr == f"error: {shown} (too large or damaged)\n", args
    # convert's warnings and its line, from a note whose name and warning carry escapes
    from gnnote import cli

    if os.name == "nt":
        pytest.skip("Windows file names hold no control characters")
    named = tmp_path / "Bad\x1b[2Jname.goodnotes"
    named.write_bytes(write_goodnotes(_doc("Mini"), Options()))
    real = cli.convert

    def warning_convert(data: bytes, filename: str, options: Any) -> Any:
        result = real(data, filename, options)
        result.warnings.append("Archive member a\x1b]0;OWNED\x07\nwarning: forged is damaged and was skipped")
        return result

    monkeypatch.setattr(cli, "convert", warning_convert)
    out, err = io.StringIO(), io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    assert main(["convert", str(named), "--to", NOTABILITY, "-o", str(tmp_path / "w.note")]) == 0
    assert out.getvalue().startswith("Bad\\x1b[2Jname.goodnotes -> ") and "\x1b" not in out.getvalue()
    assert err.getvalue() == ("warning: Archive member a\\x1b]0;OWNED\\x07\\x0awarning: forged is damaged and "
                              "was skipped\n")


# --------------------------------------------------------------------------- batch

def test_batch_converts_both_kinds(note_file: Path, goodnotes_file: Path, tmp_path: Path) -> None:
    out_dir = tmp_path / "converted"
    proc = run_cli("batch", str(tmp_path), "-o", str(out_dir))
    assert proc.returncode == 0, proc.stderr
    assert sorted(p.name for p in out_dir.iterdir()) == ["Mini.goodnotes", "Mini.note"]
    assert "2 converted, 0 failed" in proc.stdout
    assert read_note((out_dir / "Mini.note").read_bytes()).title == "Mini"
    assert read_goodnotes((out_dir / "Mini.goodnotes").read_bytes()).title == "Mini"


def test_batch_to_filter_and_failure(note_file: Path, goodnotes_file: Path, tmp_path: Path,
                                     capsys: pytest.CaptureFixture[str]) -> None:
    out_dir = tmp_path / "only-notes"
    assert main(["batch", str(tmp_path), "-o", str(out_dir), "--to", NOTABILITY, "--paper", "pdf"]) == 0
    assert [p.name for p in out_dir.iterdir()] == ["Mini.note"]
    captured = capsys.readouterr()
    assert "ok    Mini.goodnotes -> Mini.note" in captured.out and "1 converted, 0 failed" in captured.out

    (tmp_path / "broken.note").write_bytes(b"PK\x03\x04 broken")
    assert main(["batch", str(tmp_path), "-o", str(tmp_path / "mixed")]) == 1
    captured = capsys.readouterr()
    assert "FAIL  broken.note" in captured.out and "2 converted, 1 failed" in captured.out

    empty = tmp_path / "empty"
    empty.mkdir()
    assert main(["batch", str(empty)]) == 0
    message = capsys.readouterr().out
    assert message.startswith("no note files to convert")
    # every readable format is looked for (PDFs only with --include-pdf)
    assert all(ext in message for f in formats.readable() if f.id != "pdf" for ext in f.input_extensions)
    assert main(["batch", str(tmp_path / "missing-dir")]) == 1
    assert "not a directory" in capsys.readouterr().err


def test_batch_default_output_is_the_input_directory(note_file: Path) -> None:
    proc = run_cli("batch", str(note_file.parent), "--to", GOODNOTES)
    assert proc.returncode == 0, proc.stderr
    assert (note_file.parent / "Mini.goodnotes").is_file()


def _hashes(folder: Path) -> Dict[str, bytes]:
    return {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file() and not p.is_symlink()}


def test_batch_in_place_overwrites_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """V7-02: ``gnnote batch DIR`` (no ``-r``) wrote each output with ``write_bytes``: with
    ``X.goodnotes`` and ``X.note`` side by side (the same notebook exported from both apps)
    and no ``--to``, both originals were lost (X.goodnotes converted onto X.note, which was
    then converted back onto X.goodnotes), ``--to notability`` replaced X.note, and a second
    run over a converted folder converted its own outputs back onto the originals.  Next to
    the inputs nothing is overwritten now; such notes are reported and not converted."""
    folder = tmp_path / "Notes"
    folder.mkdir()
    (folder / "Biology.goodnotes").write_bytes(write_goodnotes(_doc("GoodNotes copy"), Options()))
    (folder / "Biology.note").write_bytes(write_note(_doc("Notability copy"), Options()))
    before = _hashes(folder)
    for extra in ([], ["--to", NOTABILITY], ["-o", str(folder)], ["--to", GOODNOTES]):
        assert main(["batch", str(folder), *extra]) == 0, extra
        out = capsys.readouterr().out
        assert _hashes(folder) == before, extra
        assert "0 converted, 0 failed" in out
        assert "a file with the output name is already there; nothing is overwritten" in out
        if extra[:1] != ["--to"]:
            assert "skip  Biology.goodnotes: Biology.note is already there; it was not overwritten" in out
            assert "skip  Biology.note: Biology.goodnotes is already there; it was not overwritten" in out
            assert "2 note(s) were not converted" in out
    assert sorted(p.name for p in folder.iterdir()) == ["Biology.goodnotes", "Biology.note"]  # no temporary files
    # a second run over a converted folder changes nothing
    again = tmp_path / "Again"
    again.mkdir()
    (again / "Chemistry.goodnotes").write_bytes(write_goodnotes(_doc("Chemistry"), Options()))
    (again / "Physics.goodnotes").write_bytes(write_goodnotes(_doc("Physics"), Options()))
    assert main(["batch", str(again)]) == 0
    assert "2 converted, 0 failed" in capsys.readouterr().out
    first = _hashes(again)
    assert sorted(first) == ["Chemistry.goodnotes", "Chemistry.note", "Physics.goodnotes", "Physics.note"]
    assert main(["batch", str(again)]) == 0
    out = capsys.readouterr().out
    assert "0 converted, 0 failed" in out and "4 note(s) were not converted" in out
    assert _hashes(again) == first
    # -o OUTDIR still replaces the outputs of an earlier run there
    outdir = tmp_path / "out"
    outdir.mkdir()
    (outdir / "Biology.note").write_bytes(b"an earlier output")
    assert main(["batch", str(folder), "-o", str(outdir), "--to", NOTABILITY]) == 0
    assert "1 converted, 0 failed" in capsys.readouterr().out
    assert read_note((outdir / "Biology.note").read_bytes()).title == "GoodNotes copy"
    assert sorted(p.name for p in outdir.iterdir()) == ["Biology.note"]


def test_batch_never_writes_through_a_symbolic_link(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """V7-02: an archive unpacked by ``unzip`` (or the Archive Utility) may hold
    ``Lecture.goodnotes`` next to a symbolic link ``Lecture.note -> ../home/.bashrc``;
    ``gnnote batch Notes`` wrote the converted note into .bashrc.  Next to the inputs the link
    is left alone; in ``-o OUTDIR`` it is replaced by the output, its target untouched; an
    output in OUTDIR that is one of the inputs (a hard link) is refused."""
    notes, home = tmp_path / "Notes", tmp_path / "home"
    notes.mkdir()
    home.mkdir()
    (notes / "Lecture.goodnotes").write_bytes(write_goodnotes(_doc("Lecture"), Options()))
    bashrc = home / ".bashrc"
    bashrc.write_text("alias ll='ls -l'\n")
    try:
        (notes / "Lecture.note").symlink_to(Path("..") / "home" / ".bashrc")
    except (OSError, NotImplementedError):
        pytest.skip("no symbolic links here")
    for extra in ([], ["--to", NOTABILITY], ["-o", str(notes)]):
        assert main(["batch", str(notes), *extra]) == 0, extra
        out = capsys.readouterr().out
        assert "skip  Lecture.goodnotes: Lecture.note is already there; it was not overwritten" in out
        assert bashrc.read_text() == "alias ll='ls -l'\n" and (notes / "Lecture.note").is_symlink()
    # -o OUTDIR: the link there is replaced, not written through
    outdir = tmp_path / "out"
    outdir.mkdir()
    (outdir / "Lecture.note").symlink_to(bashrc)
    assert main(["batch", str(notes), "-o", str(outdir), "--to", NOTABILITY]) == 0
    assert "ok    Lecture.goodnotes -> Lecture.note" in capsys.readouterr().out
    assert bashrc.read_text() == "alias ll='ls -l'\n"
    assert not (outdir / "Lecture.note").is_symlink()
    assert read_note((outdir / "Lecture.note").read_bytes()).title == "Lecture"
    # -o OUTDIR holding one of the inputs under the output's name (a hard link)
    both = tmp_path / "both"
    both.mkdir()
    (both / "Biology.goodnotes").write_bytes(write_goodnotes(_doc("GoodNotes copy"), Options()))
    (both / "Biology.note").write_bytes(write_note(_doc("Notability copy"), Options()))
    linked = tmp_path / "linked"
    linked.mkdir()
    try:
        os.link(both / "Biology.note", linked / "Biology.note")
    except OSError:
        pytest.skip("no hard links here")
    before = _hashes(both)
    assert main(["batch", str(both), "-o", str(linked)]) == 1
    out = capsys.readouterr().out
    assert "FAIL  Biology.goodnotes: Biology.note is one of the input files; it was not overwritten" in out
    assert "ok    Biology.note -> Biology.goodnotes" in out and "1 converted, 1 failed" in out
    assert _hashes(both) == before


def test_noteful_files_convert_from_the_command_line(tmp_path: Path) -> None:
    from gnnote.noteful.reader import read_noteful
    from gnnote.noteful.writer import write_noteful

    source = tmp_path / "Mini.noteful"
    source.write_bytes(write_noteful(_doc()))
    proc = run_cli("formats")
    assert proc.returncode == 0
    line = next(row for row in proc.stdout.splitlines() if row.startswith("noteful"))
    assert "Noteful" in line and ".noteful" in line and "read and write" in line
    proc = run_cli("convert", str(source), "--to", GOODNOTES)
    assert proc.returncode == 0, proc.stderr
    assert "noteful -> goodnotes" in proc.stdout
    back = read_goodnotes((tmp_path / "Mini.goodnotes").read_bytes())
    assert back.title == "Mini" and [len(p.strokes) for p in back.pages] == [2]
    proc = run_cli("convert", str(tmp_path / "Mini.goodnotes"), "--to", "noteful", "-o", str(tmp_path / "out") + "/")
    assert proc.returncode == 0, proc.stderr
    again = read_noteful((tmp_path / "out" / "Mini.noteful").read_bytes())
    assert [len(p.strokes) for p in again.pages] == [2] and [len(p.texts) for p in again.pages] == [1]
    proc = run_cli("info", str(source), "--json")
    assert proc.returncode == 0 and json.loads(proc.stdout)["format"] == "noteful"
    assert main(["convert", str(source)]) == 0  # default target: Notability
    assert read_note((tmp_path / "Mini.note").read_bytes()).title == "Mini"


# --------------------------------------------------------------------------- samples

# Exact totals for the pinned sample files (the GoodNotes ones agree with GOODNOTES_EXPECTED
# in test_convert.py; Test6 .. Test9 from docs/goodnotes-v35-elements.md section 0, fills
# counted as strokes, the Test9 sticker PDF and photo as images, its Figma / form / strip
# PDFs as user PDFs); every other file only has to satisfy the invariants below.
INFO_EXPECTED: Dict[str, Dict[str, int]] = {
    "Test4.goodnotes": {"pages": 2, "strokes": 5, "images": 0, "texts": 0, "pdfs": 0},
    "Test5.goodnotes": {"pages": 3, "strokes": 65, "images": 1, "texts": 2, "pdfs": 0},
    "Test6.goodnotes": {"pages": 5, "strokes": 21, "images": 0, "texts": 5, "pdfs": 0},
    "Test7.goodnotes": {"pages": 4, "strokes": 27, "images": 0, "texts": 14, "pdfs": 0},
    "Test8.goodnotes": {"pages": 4, "strokes": 10, "images": 0, "texts": 0, "pdfs": 0},
    "Test9.goodnotes": {"pages": 7, "strokes": 162, "images": 2, "texts": 4, "pdfs": 3},
    "test.goodnotes": {"pages": 1, "strokes": 1, "images": 0, "texts": 0, "pdfs": 0},
    "test2.goodnotes": {"pages": 1, "strokes": 1, "images": 0, "texts": 0, "pdfs": 0},
    "test3.goodnotes": {"pages": 1, "strokes": 2, "images": 0, "texts": 0, "pdfs": 0},
    "ex1.goodnotes": {"pages": 1, "strokes": 1494, "images": 3, "texts": 0, "pdfs": 0},
    "ex2.goodnotes": {"pages": 1, "strokes": 28, "images": 0, "texts": 0, "pdfs": 0},
    "ex3.goodnotes": {"pages": 1, "strokes": 2459, "images": 2, "texts": 0, "pdfs": 0},
    "record.goodnotes": {"pages": 2, "strokes": 12, "images": 0, "texts": 0, "pdfs": 0},
    "example.note": {"pages": 1, "strokes": 399, "images": 0, "texts": 0, "pdfs": 0},
}

# Page sizes and papers as ``info --json`` lists them, for the files whose GoodNotes export
# (TestN.pdf next to the sample) fixes them: Test9 mixes A4 catalogue papers with a Figma
# PDF, an Excel form and a photo strip; Test6 page 1 is the only ruled page of Test6 .. Test8
# (docs/goodnotes-v35-binding.md sections 8.3, 8.5 and 9.1).
A4 = (595.28, 841.89)
STD = (455.04, 588.45)
PAGES_EXPECTED: Dict[str, List[Tuple[float, float, str, bool]]] = {
    "Test6.goodnotes": [(*STD, "lined", True)] + [(*STD, "plain", True)] * 4,
    "Test7.goodnotes": [(*STD, "plain", True)] * 4,
    "Test8.goodnotes": [(*STD, "plain", True)] * 4,
    "Test9.goodnotes": [(*A4, "plain", True), (*A4, "grid", True), (*A4, "grid", True), (*A4, "plain", True),
                        (1280.0, 905.0, "plain", False), (595.2, 841.68, "plain", False),
                        (454.91, 143.28, "plain", False)],
    "Test5.goodnotes": [(*STD, "plain", True), (*STD, "grid", True), (*STD, "grid", True)],
}


def test_info_json_on_every_sample(samples) -> None:
    files: List[Path] = []
    try:
        files += samples.goodnotes_files()
    except pytest.skip.Exception:
        pass
    try:
        files += samples.note_files()
    except pytest.skip.Exception:
        pass
    if not files:
        pytest.skip("no sample files available")
    for path in files:
        proc = run_cli("info", str(path), "--json")
        assert proc.returncode == 0, f"{path.name}: {proc.stderr[-500:]}"
        info = json.loads(proc.stdout)
        expected_format = GOODNOTES if path.suffix == ".goodnotes" else NOTABILITY
        assert info["format"] == expected_format, path.name
        assert info["file"] == path.name
        assert len(info["pages"]) == info["totals"]["pages"] >= 1, path.name
        for page in info["pages"]:
            assert page["width"] > 0 and page["height"] > 0, path.name
            assert page["paper"] in ("plain", "lined", "grid", "dotted"), path.name
            if page["builtin_template"]:
                assert page["background"] is not None, path.name
        totals = info["totals"]
        assert totals["strokes"] == sum(p["strokes"] for p in info["pages"]), path.name
        assert totals["images"] == sum(p["images"] for p in info["pages"]), path.name
        assert totals["texts"] == sum(p["texts"] for p in info["pages"]), path.name
        assert all(isinstance(w, str) and "\n" not in w for w in info["warnings"]), path.name
        expected = samples.expected_for(path, INFO_EXPECTED)
        if expected is not None:
            assert totals == expected, path.name
        pages = samples.expected_for(path, PAGES_EXPECTED)
        if pages is not None:
            listed = [(round(p["width"], 2), round(p["height"], 2), p["paper"], p["builtin_template"]) for p in info["pages"]]
            assert listed == pages, path.name
