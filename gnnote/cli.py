"""Command-line interface: ``python -m gnnote`` / ``gnnote``.

Sub-commands::

    gnnote convert IN [-o OUT] [--to FORMAT] [--paper plain|pdf] [--no-pressure]
                   [--simplify PT] [--ribbon] [--title T] [--pdf-ink flatten|annotations]
    gnnote info FILE [--json]
    gnnote batch DIR_OR_ZIP [-r] [--zip OUT.zip | -o OUTDIR] [--to FORMAT] [--paper plain|pdf]
                 [--no-pressure] [--simplify PT] [--pdf-ink flatten|annotations] [--include-pdf]
                 [--name-encoding CODEPAGE]
    gnnote formats

FORMAT is a format id from ``gnnote formats`` (``goodnotes``, ``notability``, ``pdf``, ...).
Without ``--to`` GoodNotes and Notability files swap and other apps' files (and PDFs) become
Notability notes.  ``batch`` converts PDF files only with ``--include-pdf``: a notes folder
usually holds the PDF exports of its notebooks too, and both would be written to the same
output name.  IN / FILE (and the entries of DIR) may also be a package directory, such as a
CollaNote ``X.cnote`` folder: it is zipped in memory first.

``batch`` on a directory converts the notes at its top level and writes each output next to
its input (or into ``-o OUTDIR``), as it always did: files already in the target format
are left alone, and next to the inputs no file is overwritten (a note whose output name is
taken, by another note such as ``X.note`` beside ``X.goodnotes`` or by an earlier run, is
reported and not converted).  ``-r`` also converts the notes in sub-folders (mirrored into
OUTDIR, or next to each input); ``--zip OUT.zip`` writes every converted note, in its folder, plus
``gnnote-report.txt`` into one ZIP archive.  A ZIP archive of notes (folders inside it,
nested ZIP archives, package folders) is always walked recursively and written to ``--zip
OUT.zip`` (default: ``<name> (<Target app>).zip`` next to it) or extracted into ``-o
OUTDIR``.  A ZIP input, ``--zip``, and ``-r`` with ``-o OUTDIR`` copy notes already in the
target format unchanged, so the output holds every note (the plain ``DIR -o OUTDIR`` keeps
the old behaviour and leaves them out); files that are not notes are skipped and counted.
Names in an archive that are not marked as UTF-8 (Windows' "Compressed (zipped) folder"
writes them in the system's DOS code page: 852 on a Slovak or Czech Windows) are read in
the code page that makes them look most like names, this computer's first in a tie
(``--name-encoding CODEPAGE`` sets it).  So are names in DIR that are not UTF-8 (such an
archive unpacked by ``unzip``) when they go into ``--zip``; ``-r`` and ``-r -o OUTDIR``
keep them as they are on disk.
``-r`` without ``-o`` / ``--zip`` (or with ``-o`` naming DIR itself) writes next to the inputs,
in their own folders, and never overwrites a file: a note whose output name is taken is not
converted again (a second run changes nothing).  ``-o OUTDIR`` replaces the outputs of an
earlier run there, never one of the inputs.  Every output file is written under a temporary
name first and named only when complete.  Ctrl-C lets the note being converted finish, then
completes the output with the notes done so far (exit 1); a second Ctrl-C stops at once
(exit 130; a ``--zip`` output is not written).  An output that cannot be written (``--zip``
naming a folder, ``-o`` naming a file) is a usage error before anything is read; a complete
``--zip`` output that cannot take its name (on Windows, the previous one open in another
program) is kept as ``OUT.zip.part``.  A reader of stdout that goes away (``| head``), a
stdout that cannot be written (a full disk) or none at all (``pythonw``, ``>&-``) does not
stop a batch.  See :mod:`gnnote.batch`.

A character that the encoding of the output cannot hold (an emoji in a note's name, written to
a file or a pipe on Windows, which uses the ANSI code page there) is printed as a backslash
escape, ``\\U0001f4da``, as Python always does on stderr.

Exit codes: 0 success, 1 a conversion failed (or a file could not be read, or a batch was
interrupted), 2 usage error, 130 a batch stopped by a second Ctrl-C.
"""
from __future__ import annotations

import argparse
import codecs
import gc
import json
import os
import signal
import sys
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple, Union

from . import __version__
from . import formats as _formats
from .convert import Options, convert, detect_format, document_stats, output_filename, to_document

__all__ = ["main", "build_parser", "describe", "read_input"]


class _ArgumentParser(argparse.ArgumentParser):
    """argparse that reports usage errors with exit status 2 without raising SystemExit."""

    def error(self, message: str) -> None:  # type: ignore[override]
        raise _UsageError(f"{self.prog}: error: {message}\n{self.format_usage()}")


class _UsageError(Exception):
    pass


MAX_PACKAGE_BYTES = 1024 * 1024 * 1024  # a package directory zipped in memory may hold this much


def read_input(source: Path) -> bytes:
    """The bytes of a note file; a package directory (a CollaNote ``X.cnote`` folder as it lies
    on disk) is zipped in memory with its folder name in front, the way it is shared
    (:func:`gnnote.batch.zip_package`; an :class:`OSError` above :data:`MAX_PACKAGE_BYTES`)."""
    if not source.is_dir():
        return source.read_bytes()
    from .batch import zip_package

    files = [path for path in sorted(source.rglob("*")) if path.is_file()]
    return zip_package(((source.name + "/" + path.relative_to(source).as_posix(), path.stat().st_size,
                         path.read_bytes) for path in files), MAX_PACKAGE_BYTES)


def _target(value: str) -> str:
    """``--to`` value: a writable format id; read-only and unknown ids get a specific message."""
    wanted = value.strip().lower()
    targets = [f.id for f in _formats.writable()]
    if wanted in targets:
        return wanted
    choices = ", ".join(targets)
    fmt = _formats.FORMATS.get(wanted)
    if fmt is not None:
        raise argparse.ArgumentTypeError(f"{fmt.name} files can be read but not written; choose from {choices}")
    raise argparse.ArgumentTypeError(f"unknown format {value!r}; choose from {choices}")


_CODE_PAGE_EXAMPLES = "for example cp437, cp850, cp852, cp866 or utf-8"


def _name_encoding(value: str) -> str:
    """``--name-encoding`` value: a code page file names can be read in
    (:func:`gnnote.batch.name_code_page`: ``cp852``, ``852``, ``ibm866``, ``utf-8``).
    ``rot13`` (not a text encoding: a traceback), ``idna`` (refuses the ``replace`` names are
    read with: a traceback), ``utf-16`` or EBCDIC ``cp037`` (every name nonsense, every note
    skipped) and ``utf-7`` (``C++ notes`` read as ``C\ufffdnotes``) are refused."""
    from .batch import name_code_page

    wanted = value.strip().lower()
    try:
        name = name_code_page("cp" + wanted if wanted.isdigit() else wanted)
    except LookupError:
        raise argparse.ArgumentTypeError(f"unknown code page {value!r} ({_CODE_PAGE_EXAMPLES})") from None
    if name is None:
        raise argparse.ArgumentTypeError(f"{value!r} is not a code page of file names ({_CODE_PAGE_EXAMPLES})")
    return name


def _system_name_encodings() -> Tuple[str, ...]:
    """The code pages this computer's own ZIP tools write names in, to prefer when names are
    read (:func:`gnnote.batch.name_encodings`): Windows' OEM code page, else the one of the
    locale's language (``LC_ALL`` / ``LC_CTYPE`` / ``LANG``, then ``LANGUAGE``)."""
    from .batch import name_encodings

    if sys.platform == "win32":
        try:
            import ctypes

            page = int(ctypes.windll.kernel32.GetOEMCP())  # type: ignore[attr-defined]
            if page > 0:
                return (f"cp{page}",)
        except Exception:  # noqa: BLE001 - no kernel32: fall back on the locale
            pass
    # in this order; "C" / "POSIX" (and the C.UTF-8 Python puts in LC_CTYPE for them) add nothing
    tags = [os.environ.get(v, "") for v in ("LC_ALL", "LC_CTYPE", "LANG")]
    return name_encodings(*tags, *os.environ.get("LANGUAGE", "").split(":"))


def _add_write_options(parser: argparse.ArgumentParser, ribbon: bool = True, title: bool = True) -> None:
    targets = [f.id for f in _formats.writable()]
    parser.add_argument("--to", dest="target", type=_target, default=None, metavar="FORMAT",
                        help="output format: " + ", ".join(targets) + " (default: GoodNotes and Notability "
                             "swap, other apps go to Notability)")
    parser.add_argument("--paper", choices=("plain", "pdf"), default="plain",
                        help="GoodNotes -> Notability: 'plain' turns stock paper into Notability paper "
                             "(default); 'pdf' keeps every page as a PDF-backed page")
    parser.add_argument("--no-pressure", dest="pressure", action="store_false",
                        help="write constant-width Notability strokes instead of per-point widths")
    parser.add_argument("--simplify", type=float, default=0.0, metavar="PT",
                        help="simplify polylines with this tolerance in pt before fitting (default 0 = off)")
    parser.add_argument("--pdf-ink", dest="pdf_ink", choices=("flatten", "annotations"), default="flatten",
                        help="PDF output: 'flatten' draws the ink into the pages (default); 'annotations' "
                             "writes it as ink annotations that PDF apps can edit")
    if ribbon:
        parser.add_argument("--ribbon", action="store_true",
                            help="experimental: per-point-width GoodNotes strokes (falls back to flat)")
    if title:
        parser.add_argument("--title", default=None, help="override the note / notebook name")


def build_parser() -> argparse.ArgumentParser:
    names = ", ".join(f"{f.name} ({f.extension})" for f in _formats.readable())
    parser = _ArgumentParser(prog="gnnote",
                             description=f"Convert notes between {names} files, keeping handwriting editable.")
    parser.add_argument("--version", action="version", version=f"gnnote {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    sub.required = True

    p_convert = sub.add_parser("convert", help="convert one file to another app's format")
    p_convert.add_argument("input", metavar="IN", help="a note file of a supported app")
    p_convert.add_argument("-o", "--output", metavar="OUT", default=None,
                           help="output file or directory (default: next to IN, extension swapped)")
    _add_write_options(p_convert)

    p_info = sub.add_parser("info", help="describe a file: format, title, pages, counts, warnings")
    p_info.add_argument("file", metavar="FILE")
    p_info.add_argument("--json", action="store_true", help="print a JSON object instead of text")

    p_batch = sub.add_parser("batch", help="convert every note in a directory or a ZIP archive of notes")
    p_batch.add_argument("directory", metavar="DIR_OR_ZIP",
                         help="a directory of notes, or a ZIP archive of notes in folders")
    p_batch.add_argument("-o", "--output", metavar="OUTDIR", default=None,
                         help="directory for the converted files (default for a directory: DIR itself, where nothing "
                              "is overwritten; a ZIP archive is extracted converted into OUTDIR)")
    p_batch.add_argument("-r", "--recursive", action="store_true",
                         help="also convert the notes in sub-folders (mirrored into OUTDIR, or next to each "
                              "input); a ZIP archive is always walked recursively")
    p_batch.add_argument("--zip", dest="zip", metavar="OUT.zip", default=None,
                         help="write the converted notes (in their folders) and gnnote-report.txt into one ZIP "
                              "archive (default for a ZIP input: '<name> (<Target app>).zip' next to it)")
    _add_write_options(p_batch, ribbon=False, title=False)
    p_batch.add_argument("--include-pdf", dest="include_pdf", action="store_true",
                         help="also convert .pdf files (off by default: PDF exports usually sit next to "
                              "the notebooks they were exported from)")
    p_batch.add_argument("--name-encoding", dest="name_encoding", type=_name_encoding, default=None,
                         metavar="CODEPAGE",
                         help="code page of the file names that are not UTF-8: those of a ZIP archive that are not "
                              "marked as UTF-8, such as cp852 (Windows' 'Compressed folder' on a Central European "
                              "system) or cp866, and those in DIR that go into --zip (default: guessed from the "
                              "names, preferring this computer's language)")

    sub.add_parser("formats", help="list the supported apps and what can be read and written")
    return parser


def _options_from_args(args: argparse.Namespace) -> Options:
    return Options(paper=args.paper, pressure=args.pressure, simplify=args.simplify,
                   ribbon=bool(getattr(args, "ribbon", False)), title=getattr(args, "title", None),
                   target=getattr(args, "target", None), pdf_ink=getattr(args, "pdf_ink", "flatten"))


def _output_path(source: Path, filename: str, output: Optional[str]) -> Path:
    if output is None:
        return source.with_name(filename)
    out = Path(output)
    if out.is_dir() or output.endswith(os.sep) or (os.altsep and output.endswith(os.altsep)):
        return out / filename
    return out


def _say(text: str, stream: Any) -> None:
    """Print one line that quotes a name -- of the file, or of a member inside it, which a
    reader's warning or error may quote -- through :func:`gnnote.batch.display`: no terminal
    escapes, no forged lines, a byte of a name that is not UTF-8 shown as ``\\xe6``."""
    from .batch import display

    print(display(text), file=stream)


def _print_warnings(warnings: Sequence[str], stream: Any) -> None:
    for w in warnings:
        _say(f"warning: {w}", stream)


def _cmd_convert(args: argparse.Namespace, out: Any, err: Any) -> int:
    source = Path(args.input)
    try:
        data = read_input(source)
    except OSError as exc:
        _say(f"error: cannot read {source}: {exc}", err)
        return 1
    try:
        result = convert(data, source.name, _options_from_args(args))
    except ValueError as exc:
        _say(f"error: {exc}", err)
        return 1
    except Exception as exc:  # noqa: BLE001 - a damaged file must not end in a traceback
        _say(f"error: {source.name} could not be converted ({exc.__class__.__name__}: {exc})", err)
        return 1
    target = _output_path(source, result.filename, args.output)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(result.data)
    except OSError as exc:
        _say(f"error: cannot write {target}: {exc}", err)
        return 1
    s = result.stats
    _say(f"{source.name} -> {target} ({result.source_format} -> {result.target_format}; "
         f"{s['pages']} pages, {s['strokes']} strokes, {s['images']} images, {s['texts']} texts, "
         f"{s['pdfs']} PDFs)", out)
    _print_warnings(result.warnings, err)
    return 0


def describe(data: bytes, filename: str) -> Dict[str, Any]:
    """The ``info`` sub-command's view of a file as a JSON-serialisable dict."""
    fmt = detect_format(filename, data)
    doc = to_document(data, filename)
    pages: List[Dict[str, Any]] = []
    for index, page in enumerate(doc.pages):
        entry: Dict[str, Any] = {
            "index": index + 1,
            "width": round(page.width, 3),
            "height": round(page.height, 3),
            "paper": page.paper,
            "builtin_template": bool(page.template_is_builtin),
            "background": None,
            "strokes": len(page.strokes),
            "images": len(page.images),
            "texts": len(page.texts),
        }
        if page.background is not None:
            entry["background"] = {"pdf": page.background.pdf_id, "page": page.background.page_index + 1}
        pages.append(entry)
    return {
        "file": filename,
        "format": fmt,
        "title": doc.title,
        "pages": pages,
        "totals": document_stats(doc),
        "warnings": list(doc.warnings),
    }


def _format_info(info: Dict[str, Any]) -> str:
    """``info``'s text: the file name, the title and the warnings come from the file, so every
    line goes through :func:`gnnote.batch.display` (no terminal escapes, no forged lines, a
    lone surrogate shown as an escape)."""
    from .batch import display

    lines = [f"File:    {info['file']}",
             f"Format:  {info['format']}",
             f"Title:   {info['title']}",
             f"Pages:   {len(info['pages'])}"]
    for p in info["pages"]:
        bg = p["background"]
        if bg is None:
            paper = f"paper ({p['paper']})"
        elif p["builtin_template"]:
            paper = f"stock paper ({p['paper']})"
        else:
            paper = f"PDF {bg['pdf']} page {bg['page']}"
        lines.append(f"  {p['index']:>3}  {p['width']:g} x {p['height']:g} pt  "
                     f"strokes {p['strokes']:>5}  images {p['images']:>3}  texts {p['texts']:>3}  {paper}")
    t = info["totals"]
    lines.append(f"Totals:  strokes {t['strokes']}, images {t['images']}, texts {t['texts']}, PDFs {t['pdfs']}")
    if info["warnings"]:
        lines.append("Warnings:")
        lines += [f"  - {w}" for w in info["warnings"]]
    return "\n".join(display(line) for line in lines)


def _cmd_info(args: argparse.Namespace, out: Any, err: Any) -> int:
    source = Path(args.file)
    try:
        data = read_input(source)
    except OSError as exc:
        _say(f"error: cannot read {source}: {exc}", err)
        return 1
    try:
        info = describe(data, source.name)
    except ValueError as exc:
        _say(f"error: {exc}", err)
        return 1
    except Exception as exc:  # noqa: BLE001
        _say(f"error: {source.name} could not be read ({exc.__class__.__name__}: {exc})", err)
        return 1
    if args.json:
        text = json.dumps(info, ensure_ascii=False, indent=2)
        if not _can_write(out, text):  # a backslash escape such as \U0001f4da is not JSON
            text = json.dumps(info, indent=2)
        print(text, file=out)
    else:
        print(_format_info(info), file=out)
    return 0


def _cmd_batch(args: argparse.Namespace, out: Any, err: Any) -> int:
    from .batch import display  # a name that is not UTF-8 is shown escaped

    source = Path(args.directory)
    if args.zip and args.output:
        print("gnnote batch: error: use either --zip OUT.zip or -o OUTDIR, not both", file=err)
        return 2
    # an output that cannot be written is refused before anything is read, not found out at
    # the end of a long run (when every note is converted)
    problem = (_zip_output_problem(Path(args.zip), source.name, args.target) if args.zip
               else _dir_output_problem(Path(args.output)) if args.output else None)
    if problem:
        print(display(f"gnnote batch: error: {problem}"), file=err)
        return 2
    if source.is_dir():
        if args.recursive or args.zip:
            return _batch_run(args, out, err, source, archive=False)
        return _batch_directory(args, out, err)
    if source.is_file() and zipfile.is_zipfile(source):
        if os.path.splitext(source.name)[1].lower() in _NOTE_EXTENSIONS:
            print(display(f"error: {source} is a single note, not a folder or a ZIP archive of notes; convert it "
                          "with gnnote convert"), file=err)
            return 1
        return _batch_run(args, out, err, source, archive=True)
    print(display(f"error: {source} is not a directory or a ZIP archive"), file=err)
    return 1


_NOTE_EXTENSIONS = {e for f in _formats.FORMATS.values() for e in f.input_extensions}


def _file_in_the_way(path: Path) -> Optional[Path]:
    """The nearest of ``path`` and its parents that exists, when it is not a folder (a file
    there means no folder can be made at ``path``), else ``None``."""
    for candidate in (path, *path.parents):
        if os.path.lexists(candidate):
            return None if candidate.is_dir() else candidate
    return None


def _zip_output_problem(zip_out: Path, source_name: str, target: Optional[str]) -> Optional[str]:
    """Why ``--zip zip_out`` cannot be written (it is a folder, or a file stands where its folder
    would be), else ``None``."""
    from .batch import batch_filename

    if zip_out.is_dir():
        return (f"--zip {zip_out} is a folder; name the ZIP file to write, such as "
                f"{zip_out / batch_filename(source_name, target)}")
    blocking = _file_in_the_way(zip_out.parent)
    if blocking is not None:
        return f"cannot write {zip_out}: {blocking} is a file, not a folder"
    return None


def _dir_output_problem(out_dir: Path) -> Optional[str]:
    """Why ``-o out_dir`` cannot hold the converted notes (it, or one of its parents, is a file),
    else ``None``."""
    blocking = _file_in_the_way(out_dir)
    if blocking is None:
        return None
    if blocking == out_dir:
        return f"-o {out_dir} is a file; name a folder to write the converted notes into (or use --zip OUT.zip)"
    return f"cannot write into {out_dir}: {blocking} is a file, not a folder"


def _batch_directory(args: argparse.Namespace, out: Any, err: Any) -> int:
    """``gnnote batch DIR`` as it always was: the top level of DIR, outputs next to the inputs
    (or in ``-o OUTDIR``), files already in the target format left alone.  Names are printed
    through :func:`gnnote.batch.display`: one that is not UTF-8 is shown escaped, not a
    traceback on a terminal that takes UTF-8 only.

    Outputs are written as :class:`gnnote.batch.DirectoryWriter` writes them: under a
    temporary name, named when complete, a symbolic link at the name never written through.
    Next to the inputs nothing is overwritten -- not another note of the run (``X.goodnotes``
    and ``X.note`` side by side, the same notebook exported from both apps), not a file of
    the user's -- and a note whose output name is taken is not converted (``skip``; a second
    run changes nothing).  ``-o OUTDIR`` replaces the outputs of an earlier run there, never
    an input."""
    from .batch import DirectoryWriter, OutputRefused, display

    directory = Path(args.directory)
    out_dir = Path(args.output) if args.output else directory
    in_place = args.output is None or (out_dir.is_dir() and os.path.samefile(out_dir, directory))
    # every readable app's files (package folders such as X.cnote included), except files
    # already in the requested target format; PDFs only on request (see the module docstring)
    wanted = {ext for f in _formats.readable()
              if f.id != args.target and (f.id != "pdf" or getattr(args, "include_pdf", False))
              for ext in f.input_extensions}
    files = sorted(p for p in directory.iterdir() if p.suffix.lower() in wanted and (p.is_file() or p.is_dir()))
    if not files:
        print(display(f"no note files to convert in {directory} (looked for {', '.join(sorted(wanted))})"), file=out)
        return 0
    options = _options_from_args(args)
    writer = DirectoryWriter(out_dir, overwrite=not in_place, protect=files)
    failed = taken = 0
    for path in files:
        try:
            data: Optional[bytes] = None
            target_id = args.target
            if target_id is None:  # each note's own default target: its content decides
                data = read_input(path)
                target_id = _formats.default_target(detect_format(path.name, data))
            name = output_filename(path.name, target_id)
            if in_place and os.path.lexists(out_dir / name):
                taken += 1
                print(display(f"skip  {path.name}: {name} is already there; it was not overwritten"), file=out)
                continue
            result = convert(read_input(path) if data is None else data, path.name, options)
            data = None
            target = out_dir / result.filename
            target.parent.mkdir(parents=True, exist_ok=True)
            writer.put(target, result.data)
        except OutputRefused as exc:  # made since it was looked for; -o: one of the inputs
            failed += 1
            print(display(f"FAIL  {path.name}: {exc}"), file=out)
            continue
        except Exception as exc:  # noqa: BLE001 - keep going, report at the end
            failed += 1
            print(display(f"FAIL  {path.name}: {exc.__class__.__name__}: {exc}"), file=out)
            continue
        s = result.stats
        print(display(f"ok    {path.name} -> {target.name} ({s['pages']} pages, {s['strokes']} strokes"
                      f"{', ' + str(len(result.warnings)) + ' warnings' if result.warnings else ''})"), file=out)
        for w in result.warnings:
            print(display(f"      warning: {w}"), file=err)
    print(f"{len(files) - failed - taken} converted, {failed} failed", file=out)
    if taken:
        print(f"{taken} note(s) were not converted: a file with the output name is already there; nothing is "
              "overwritten, delete or rename those files to convert the notes again", file=out)
    return 1 if failed else 0


def _print_record(record: Any, out: Any, err: Any) -> None:
    from .batch import display  # names from an archive: no terminal escapes, no forged lines

    if record.status == "converted":
        s = record.stats
        more = f", {len(record.warnings)} warnings" if record.warnings else ""
        print(display(f"ok    {record.path} -> {record.output} ({s.get('pages', 0)} pages, "
                      f"{s.get('strokes', 0)} strokes{more})"), file=out)
    elif record.status == "copied":
        print(display(f"copy  {record.path} -> {record.output}"), file=out)
    elif record.status == "failed":
        print(display(f"FAIL  {record.path}: {record.error}"), file=out)
    for w in record.warnings:
        print(display(f"      warning: {w}"), file=err)


def _ignore_unraisable(unraisable: Any) -> None:
    pass


class _Interrupts:
    """Ctrl-C during a batch (a context manager around the conversion loop).

    The first Ctrl-C only sets :attr:`requested`: the note being converted is finished and
    the output is completed with the notes done so far, so an interrupt never lands in the
    middle of a write (``KeyboardInterrupt`` raised right after a write returned, before the
    writer counted the bytes, would leave wrong offsets in the output ZIP).  A second Ctrl-C
    sets :attr:`forced` and raises ``KeyboardInterrupt`` at once: the run stops without
    completing the output.  Python ignores an exception raised in a ``__del__`` method, which
    the handler may interrupt, so the loop also asks :meth:`check`.  Nothing is installed
    outside the main thread, or when SIGINT is ignored or handled by someone else."""

    NOTICE = ("\ninterrupted: finishing the note being converted, then the output with the notes done so far "
              "(press Ctrl-C again to stop at once)\n")

    def __init__(self, err: Any):
        self.requested = False
        self.forced = False
        self._previous: Any = None
        self._installed = False
        try:
            self._fd: Optional[int] = err.fileno()
        except (AttributeError, OSError, ValueError):
            self._fd = None  # not a real stream (tests): no notice from the handler

    def _handle(self, signum: int, frame: Any) -> None:
        if self.requested:
            self.forced = True
            self._restore()
            raise KeyboardInterrupt
        self.requested = True
        if self._fd is not None:
            try:
                # os.write, not print: the handler may run inside a write to the same stream
                os.write(self._fd, self.NOTICE.encode("utf-8", "replace"))
            except OSError:
                pass

    def check(self) -> None:
        """Raise ``KeyboardInterrupt`` if a second Ctrl-C came (and its exception was lost)."""
        if self.forced:
            raise KeyboardInterrupt

    def _restore(self) -> None:
        if self._installed:
            self._installed = False
            signal.signal(signal.SIGINT, self._previous)

    def __enter__(self) -> "_Interrupts":
        try:
            if signal.getsignal(signal.SIGINT) is signal.default_int_handler:
                self._previous = signal.signal(signal.SIGINT, self._handle)
                self._installed = True
        except (ValueError, OSError):  # not the main thread, or no signals here
            pass
        return self

    def __exit__(self, *exc: Any) -> None:
        self._restore()


def _batch_run(args: argparse.Namespace, out: Any, err: Any, source_path: Path, archive: bool) -> int:
    """``gnnote batch`` through :mod:`gnnote.batch`: a ZIP archive, ``-r`` or ``--zip``."""
    from .batch import (BatchError, BatchJob, DirectorySource, DirectoryWriter, Limits, ZipSource,
                        ZipStreamWriter, batch_filename, display, skipped_text)

    options = _options_from_args(args)
    try:
        options.validate()
    except ValueError as exc:
        print(f"gnnote batch: error: {exc}", file=err)
        return 2
    limits = Limits()
    zip_out: Optional[Path] = None
    out_dir: Optional[Path] = None
    if args.zip:
        zip_out = Path(args.zip)
    elif args.output:
        out_dir = Path(args.output)
    elif archive:
        zip_out = source_path.with_name(batch_filename(source_path.name, options.target))
        if zip_out.is_dir():  # (--zip and -o were checked by _cmd_batch)
            print(display(f"gnnote batch: error: the default output {zip_out} is a folder; name the output "
                          "with --zip OUT.zip or -o OUTDIR"), file=err)
            return 2
    # ``-o DIR`` naming the input folder itself is the same as no ``-o``: in place, where
    # nothing there is copied onto itself or overwritten and no report is added
    in_place = zip_out is None and (out_dir is None or (not archive and out_dir.is_dir()
                                                        and os.path.samefile(out_dir, source_path)))
    if in_place:
        out_dir = source_path
    if zip_out is not None and zip_out.exists() and os.path.samefile(zip_out, source_path):
        print(display(f"error: the output {zip_out} would overwrite the input"), file=err)
        return 1
    if args.name_encoding:
        names: Dict[str, Any] = {"name_encodings": (args.name_encoding,), "guess_names": False}
    else:
        names = {"name_encodings": _system_name_encodings()}
    handle = None
    try:
        if archive:
            handle = open(source_path, "rb")
            source: Any = ZipSource(handle, source_path.name, limits, **names)
        else:
            exclude = [p for p in (zip_out, None if in_place else out_dir) if p is not None]
            source = DirectorySource(source_path, recursive=args.recursive, exclude=exclude, limits=limits, **names)
    except (BatchError, OSError) as exc:
        if handle is not None:
            handle.close()
        print(display(f"error: cannot read {source_path}: {exc}"), file=err)
        return 1
    part: Optional[Path] = None
    kept: Optional[Path] = None  # the complete output under its temporary name, when it could not be named
    rename_error: Optional[OSError] = None
    sink = None
    job = None
    quiet_hook: Any = None
    try:
        if zip_out is not None:
            zip_out.parent.mkdir(parents=True, exist_ok=True)
            part = zip_out.with_name(zip_out.name + ".part")
            sink = open(part, "wb")
            writer: Any = ZipStreamWriter(sink)
        else:
            # never replace an input: OUTDIR may hold the input folder (or the input archive)
            inputs = [source_path] if archive else [e.ref for e in source.entries()]
            writer = DirectoryWriter(out_dir, overwrite=not in_place, protect=inputs)  # type: ignore[arg-type]
        job = BatchJob(source, options, writer=writer, include_pdf=args.include_pdf, limits=limits,
                       report=not in_place, in_place=in_place, recursive=archive or args.recursive)
        for note in job.plan.notes:
            print(display(f"note: {note}"), file=err)
        if not job.total:
            if job.plan.present or job.plan.existing:
                print(display(f"nothing to convert in {source_path}"), file=out)
            else:
                print(display(f"no notes found in {source_path}"), file=out)
        with _Interrupts(err) as interrupts:
            cancelled = False
            try:
                while not interrupts.requested:
                    record = job.step()
                    if record is None:
                        break
                    _print_record(record, out, err)
            except KeyboardInterrupt:
                if interrupts.forced:
                    raise
                # an interrupt the handler did not take (none installed): the writers keep
                # the output consistent (ZipStreamWriter re-reads its position) -- finish it
                cancelled = True
            interrupts.check()
            if cancelled or interrupts.requested:
                cancelled = True
                print("interrupted: finishing the output with the notes done so far", file=err)
            result = job.finish(cancelled)
            interrupts.check()
            if sink is not None:
                sink.close()
                sink = None
                try:
                    os.replace(part, zip_out)  # type: ignore[arg-type]
                except OSError as exc:
                    # the output is complete: it is kept under its temporary name, not thrown
                    # away (on Windows the previous OUT.zip may be open in another program;
                    # a folder may have been made at OUT.zip since the run started)
                    kept, rename_error = part, exc
                part = None
    except OSError as exc:
        print(display(f"error: cannot write the output: {exc}"), file=err)
        return 1
    except KeyboardInterrupt:
        # the second Ctrl-C (or one before the conversion started): stop without completing.
        # Objects the interrupt left half-built (a ZipFile stopped in its constructor) would
        # print "Exception ignored" from their __del__ when they go: they go quietly.
        quiet_hook = sys.unraisablehook
        sys.unraisablehook = _ignore_unraisable
        if zip_out is not None:
            print(display(f"stopped: {zip_out} was not written"), file=err)
        else:
            print("stopped: the notes done so far are written", file=err)
        return 130
    finally:
        try:
            if job is not None:
                job.close()  # the temporary files of nested archives, also after an error
            if sink is not None:
                sink.close()
            if part is not None and part.exists():
                part.unlink()
            source.close()
            if handle is not None:
                handle.close()
        finally:
            if quiet_hook is not None:
                gc.collect()
                sys.unraisablehook = quiet_hook
    t = result.totals
    line = (f"{t['converted']} converted, {t['copied']} copied, {t['failed']} failed, "
            f"{t['skippedFiles']} files skipped")
    if result.skipped:
        line += f" ({skipped_text(result.skipped)})"
    print(display(line), file=out)  # the extensions of skipped names come from the input too
    if job.plan.present:
        print(f"{job.plan.present} note(s) already in the target format were left as they are", file=out)
    if job.plan.existing:
        print(f"{job.plan.existing} note(s) were not converted again: their output is already there", file=out)
    if result.cancelled:
        print(f"cancelled: {t['notProcessed']} note(s) not done", file=out)
    if rename_error is not None:
        print(display(f"error: cannot write the output {zip_out}: {rename_error}"), file=err)
        print(display(f"the complete output is kept as {kept}"), file=err)
        return 1
    if zip_out is not None:
        print(display(f"wrote {zip_out}"), file=out)
    elif not in_place:
        print(display(f"wrote into {out_dir}"), file=out)
    return 1 if t["failed"] or result.cancelled else 0


def _cmd_formats(args: argparse.Namespace, out: Any, err: Any) -> int:
    rows = []
    for f in _formats.FORMATS.values():
        modes = "read and write" if f.readable and f.writable else ("read only" if f.readable else "write only")
        rows.append((f.id, f.name, ", ".join(f.input_extensions), modes))
    widths = [max(12, *(len(row[i]) for row in rows)) for i in range(3)]
    for row in rows:
        print(f"{row[0]:<{widths[0]}} {row[1]:<{widths[1]}} {row[2]:<{widths[2]}} {row[3]}", file=out)
    return 0


_ESCAPE = "gnnote.escape"
# error handlers that never raise on a character the encoding cannot hold
_TOLERANT_ERRORS = frozenset({"backslashreplace", "namereplace", "xmlcharrefreplace", "replace", "ignore", _ESCAPE})


def _escape_errors(exc: UnicodeError) -> Tuple[Union[str, bytes], int]:
    """The error handler ``gnnote.escape``: ``surrogateescape`` for U+DC80..U+DCFF (a byte of
    a name that is not UTF-8, as ``os.fsdecode`` keeps it, goes out as the byte it came in
    as), ``backslashreplace`` for every other character the encoding cannot hold -- such as a
    lone surrogate from a title cut in the middle of an emoji (``'Lekcia \\ud83d'``), which
    ``surrogateescape`` refuses."""
    if not isinstance(exc, UnicodeEncodeError):
        raise exc
    code = ord(exc.object[exc.start])
    if 0xDC80 <= code <= 0xDCFF:
        return bytes([code - 0xDC00]), exc.start + 1
    escape = f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}" if code < 0x10000 else f"\\U{code:08x}"
    return escape, exc.start + 1


codecs.register_error(_ESCAPE, _escape_errors)


def _may_refuse(stream: Any) -> Optional[Tuple[str, str]]:
    """``(encoding, errors)`` of a text stream that raises ``UnicodeEncodeError`` on some
    characters, else ``None``.  ``strict`` refuses what the encoding cannot hold (with UTF-8,
    a lone surrogate from a name that is not UTF-8); ``surrogateescape`` refuses every lone
    surrogate but U+DC80..U+DCFF, and what a code page cannot hold -- it is Python's stdout
    under ``LANG=C.UTF-8``, ``C`` or ``POSIX`` and with ``PYTHONUTF8=1``.  A stream without an
    encoding (``io.StringIO``) refuses nothing, nor does UTF-8 with ``surrogatepass``."""
    encoding = getattr(stream, "encoding", None)
    errors = getattr(stream, "errors", None) or "strict"
    if not isinstance(encoding, str) or errors in _TOLERANT_ERRORS:
        return None
    try:
        name = codecs.lookup(encoding).name
    except LookupError:
        return None
    if errors == "surrogatepass" and name.startswith("utf"):
        return None  # every character is written
    return encoding, errors


def _can_write(stream: Any, text: str) -> bool:
    """Whether ``stream``'s encoding holds every character of ``text`` (see :func:`_escaping`)."""
    encoding = getattr(stream, "encoding", None)
    if not isinstance(encoding, str):
        return True
    try:
        text.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return False
    return True


class _EscapingWriter:
    """Writes to a text stream that cannot be reconfigured (not an ``io.TextIOWrapper``):
    what its encoding cannot hold is written as a backslash escape (``replacement``, the
    error handler :func:`_escaping` would have given the stream)."""

    def __init__(self, stream: Any, encoding: str, errors: str, replacement: str = "backslashreplace") -> None:
        self._stream, self._encoding, self._errors = stream, encoding, errors
        self._replacement = replacement

    def write(self, text: str) -> int:
        try:
            text.encode(self._encoding, self._errors)
        except UnicodeEncodeError:
            # gnnote.escape keeps the bytes of surrogate escapes: read back as such, the
            # stream's own surrogateescape writes them as they were
            back = "surrogateescape" if self._replacement == _ESCAPE else "strict"
            text = text.encode(self._encoding, self._replacement).decode(self._encoding, back)
        return self._stream.write(text)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


@contextmanager
def _escaping(stream: Any) -> Iterator[Any]:
    """``stream`` such that writing a character its encoding cannot hold writes a backslash
    escape instead of raising ``UnicodeEncodeError`` (restored on exit).

    Windows writes stdout redirected to a file or a pipe in the ANSI code page (cp1250 on a
    Slovak Windows) with ``errors='strict'``, and Python does the same with
    ``PYTHONIOENCODING=cp1250`` anywhere: an emoji or a CJK character in a note's name
    stopped a batch with a traceback after some notes were converted (and threw a ``--zip``
    output away).  stderr already escapes them (``backslashreplace``), stdout now does too.
    A ``surrogateescape`` stream (UTF-8 under ``LANG=C.UTF-8``, ``C`` or ``POSIX``) gets
    ``gnnote.escape`` (:func:`_escape_errors`): a name that is not UTF-8 still goes out as
    the bytes it came in as, any other lone surrogate is escaped."""
    refusing = _may_refuse(stream)
    if refusing is None:
        yield stream
        return
    encoding, errors = refusing
    replacement = _ESCAPE if errors == "surrogateescape" else "backslashreplace"
    if not _reconfigure(stream, replacement):  # not an io.TextIOWrapper
        yield _EscapingWriter(stream, encoding, errors, replacement)
        return
    try:
        yield stream
    finally:
        _reconfigure(stream, errors)


def _reconfigure(stream: Any, errors: str) -> bool:
    try:
        stream.reconfigure(errors=errors)
    except (AttributeError, OSError, ValueError):  # no reconfigure; closed; a broken pipe on the flush
        return False
    return True


class _ClosedPipe:
    """A stream whose reader may go away (``gnnote batch X.zip | head``, quitting ``less``
    early): once a write or a flush raises one of :attr:`gone` (``BrokenPipeError``), what
    follows is dropped and the command goes on -- a batch finishes its output -- instead of
    stopping with an error that blames the output file.  The file descriptor is pointed at
    ``os.devnull``, as the Python documentation recommends, so the flush at exit does not
    complain either.  ``notice`` (called with the error) says so once when that happens.

    A batch's listing sets :attr:`gone` to every ``OSError``: its output is elsewhere, and a
    listing that cannot be written (stdout on a full disk; on Windows a pipe whose reader quit
    is ``EINVAL``, not ``BrokenPipeError``) must not cost it.  ``info`` and ``formats`` keep
    ``BrokenPipeError`` only: what they print is their output.

    No stream at all (``None``: ``pythonw.exe``, a program frozen without a console, a process
    started detached, a closed descriptor -- ``>&-``, ``2>&-``) is closed from the start, and
    writing to it does nothing, as ``print(file=None)`` does; a stand-in stream without
    ``flush()`` is not flushed."""

    def __init__(self, stream: Any, gone: Tuple[type, ...] = (BrokenPipeError,)) -> None:
        self._stream = stream
        self.gone = gone
        self.closed_pipe = stream is None
        self.notice: Optional[Callable[[OSError], None]] = None

    def write(self, text: str) -> int:
        if not self.closed_pipe:
            try:
                return self._stream.write(text)
            except self.gone as exc:
                self._closed(exc)
        return len(text)

    def flush(self) -> None:
        if self.closed_pipe:
            return
        flush = getattr(self._stream, "flush", None)
        if flush is None:  # a stand-in that only writes
            return
        try:
            flush()
        except self.gone as exc:
            self._closed(exc)

    def _closed(self, exc: OSError) -> None:
        self.closed_pipe = True
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            try:
                os.dup2(devnull, self._stream.fileno())
            finally:
                os.close(devnull)
        except (AttributeError, OSError, ValueError):  # not a file descriptor (tests)
            pass
        if self.notice is not None:
            self.notice(exc)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


def _listing_gone(err: Any) -> Callable[[OSError], None]:
    """The note a batch prints on ``err`` when its listing on stdout cannot be written."""
    def notice(exc: OSError) -> None:
        why = "stdout was closed" if isinstance(exc, BrokenPipeError) else f"cannot write to stdout ({exc})"
        print(f"note: {why}; the batch goes on and completes its output without listing the notes", file=err)
    return notice


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run the CLI; returns the exit status (0 ok, 1 failure, 2 usage) instead of exiting.

    While it runs, a character that stdout's (or stderr's) encoding cannot hold is written as
    a backslash escape, never a ``UnicodeEncodeError`` (see :func:`_escaping`), and a reader
    of stdout or stderr that goes away does not stop it (see :class:`_ClosedPipe`)."""
    with _escaping(sys.stdout) as escaped_out, _escaping(sys.stderr) as escaped_err:
        out, err = _ClosedPipe(escaped_out), _ClosedPipe(escaped_err)
        try:
            parser = build_parser()
            try:
                args = parser.parse_args(list(argv) if argv is not None else None)
            except _UsageError as exc:
                print(str(exc), file=err, end="")
                return 2
            except SystemExit as exc:  # --help / --version
                return int(exc.code or 0)
            if args.command == "batch":
                # the output is a ZIP or files: a listing or a warning that cannot be shown
                # must not cost it
                out.gone = err.gone = (OSError,)
                out.notice = _listing_gone(err)
            handlers = {"convert": _cmd_convert, "info": _cmd_info, "batch": _cmd_batch, "formats": _cmd_formats}
            return handlers[args.command](args, out, err)
        finally:
            for stream in (out, err):
                try:
                    stream.flush()  # a closed pipe now, not in Python's flush at exit
                except (OSError, ValueError, AttributeError):  # Python's to report at exit, as before
                    pass


if __name__ == "__main__":  # pragma: no cover - ``python -m gnnote`` goes through __main__
    sys.exit(main())
