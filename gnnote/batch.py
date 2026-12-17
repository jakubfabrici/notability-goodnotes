"""Batch conversion: every note in a folder or a ZIP archive of folders, into one output ZIP.

Standard library only and Pyodide-safe (no threads, no subprocesses): the CLI (``gnnote batch``),
the HTTP server (``POST /api/batch``) and the browser worker all call this module.  Nothing here
needs a whole archive -- or the whole output -- in memory: an archive is read through a
seekable file object (the central directory first, then one member at a time), the output ZIP
is written forward-only to any object with ``write()``, and the memory a batch needs is about
the largest single note it converts (``docs/design.md`` section 10).

Inputs (:class:`Source`)
------------------------
* :class:`ZipSource` -- a ZIP archive given as a seekable binary file object (``bytes`` are
  accepted as a convenience).  In the browser the file object is a :class:`RangeFile` whose
  reads are ``FileReaderSync.readAsArrayBuffer(file.slice(start, end))`` range reads.
* :class:`FileListSource` -- a sequence of ``(relative_path, size, read)`` entries where
  ``read(start, end)`` returns those bytes of the file (a folder picked in the browser, files
  chosen together, the parts of a multipart upload); a file is read only when its note is
  converted (and its first 64 KB when its extension does not say what it is).
* :class:`DirectorySource` -- a directory on disk (the CLI).

Member names a ZIP does not mark as UTF-8 and that are not UTF-8 either are in the code page
of the tool that wrote the archive -- Windows' "Compressed (zipped) folder" uses the
system's OEM code page (852 on a Slovak Windows) -- which the archive does not record: one
code page is chosen per archive, the one that reads its names most like names, the user's
languages first in a tie (:func:`guess_name_encoding`, :func:`name_encodings`; the sources'
``name_encodings`` and ``guess_names``), and the plan notes it.  The guess weighs a bounded
amount of text, however long or many the names are.  Names of a folder on disk that are not
UTF-8 (such an archive unpacked by Info-ZIP ``unzip``) are read in the same way for a ZIP
output (:meth:`Source.text`), and kept as they are on disk for outputs written there
(:func:`plan_batch` ``raw_names``).

Planning (:func:`plan_batch`, :func:`inspect`, :func:`classify_zip`)
---------------------------------------------------------------------
The planner groups relative POSIX paths into *items* from the names (and small head reads):
junk (``__MACOSX/``, ``._*``, ``.DS_Store``, ``Thumbs.db``, ``desktop.ini``, hidden system
folders) is ignored; a *package directory* -- a folder that is one note: a CollaNote
``X.cnote/`` package, a Samsung Notes note folder, a OneNote notebook folder (with its
section groups), or an unzipped GoodNotes / Notability / Flexcil / MyScript / Xournal++ /
reMarkable / Noteastic file -- becomes one item that is zipped in memory, the way the readers
take it; every other file is an item when its extension is a readable input extension, or
when a format's content sniffer claims its first 64 KB; ``.pdf`` files are items only with
``include_pdf``; a nested ``.zip`` is one item when it is a single note, else it is expanded
as a sub-folder (at most :attr:`Limits.max_depth` levels; a :class:`NestedZip`, open only
while it is planned and while its notes are converted, one at a time).  Files already in the
target format are copied unchanged; everything else is skipped and only counted by
extension.  ``in_place`` plans a run whose outputs go next to its inputs, in their own
folders: notes already in the target format are left alone, and nothing that is there is
ever overwritten.

:func:`classify_zip` decides whether a ZIP is one note (the existing single-file path) or an
archive of notes: it is one note when a registered format's sniffer claims it and the
planner, from the member names alone, finds at most one item.

Converting (:class:`BatchJob`, :func:`convert_batch`, :func:`convert_batch_bytes`)
---------------------------------------------------------------------------------
Items are converted in path order, one at a time, through :func:`gnnote.convert.convert`;
a failing item is recorded and the batch goes on.  The output keeps the relative folders,
converted files get the target extension, name collisions become ``name (2).ext``, and
``gnnote-report.txt`` (one line per item, totals) is the last member.  Output paths are
sanitised (no absolute paths, ``..``, drive letters, control or bidirectional characters or
overlong names); names shown in the report (and by the CLI) go through :func:`display`.
The ZIP is deterministic (fixed timestamps), uses ZIP64 where sizes, offsets or the number
of members need it, and stores notes (they are compressed already) while text is deflated.
:class:`BatchJob` converts one item per :meth:`BatchJob.step` call, so a browser worker can
yield to its event loop between items (progress messages, a Cancel button).

Budgets (:class:`Limits`) protect against hostile archives without capping honest large ones:
members listed (the input and its nested archives together), items, the size of one note
read into memory, the compression ratio of one member, the bytes all members may inflate to,
the size of a nested archive inflated into a temporary file, the nesting depth, the path
length, the folder depth and the number of folders.
Exceeding one is a clear per-item failure or planning note; finished items stay in the output.
"""
from __future__ import annotations

import codecs
import functools
import io
import itertools
import os
import posixpath
import re
import stat
import struct
import sys
import tempfile
import unicodedata
import zipfile
import zlib
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import (Any, BinaryIO, Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple,
                    Union)

from . import __version__
from . import formats as _formats
from .convert import Options, convert, detect_format, output_filename
from .readutil import ByteBudget

__all__ = ["Limits", "BatchError", "RangeFile", "FileWindow", "ChunkSink", "Source", "Entry", "ZipSource",
           "NestedZip", "FileListSource", "DirectorySource", "Item", "Plan", "classify_zip", "plan_batch", "inspect",
           "ItemResult", "BatchResult", "BatchJob", "convert_batch", "convert_batch_bytes", "ZipStreamWriter",
           "DirectoryWriter", "zip_package", "safe_path", "display", "batch_filename", "render_report",
           "skipped_text", "REPORT_NAME", "PackageTooLarge", "BudgetError", "OutputError", "OutputRefused",
           "NAME_ENCODINGS", "name_encodings", "name_code_page", "guess_name_encoding", "codepage_label"]

REPORT_NAME = "gnnote-report.txt"
SNIFF_BYTES = 64 * 1024  # head read for a file whose extension does not say what it is
MB = 1024 * 1024
GB = 1024 * MB


# --------------------------------------------------------------------------- budgets

@dataclass
class Limits:
    """Budgets of one batch (``docs/design.md`` section 10).

    ``max_items``: notes one batch converts (more are left out, with a note).
    ``max_members``: files the input may list in all: the archive's central directory (or the
    folder) and every nested archive opened together.
    ``max_item_bytes``: the largest note read into memory (a package counts all its files);
    a larger one fails with the code ``too_large`` (copies are streamed and exempt).
    ``max_ratio``: declared : compressed size above which an archive member over 1 MB is
    refused as a probable ZIP bomb.
    ``max_total_bytes``: bytes all archive members together may inflate to; ``None`` means
    ``max(8 GB, 20 x the archive size)``.
    ``max_nested_bytes``: the largest compressed nested ZIP archive inflated into a temporary
    file; ``None`` means no limit but ``max_total_bytes`` (on disk).  The browser sets it: its
    temporary files live in memory.
    ``max_depth``: nested ZIP archives expanded as folders (2: a ZIP in a ZIP in the input);
    one level deeper a ZIP that is one note is still converted.
    ``max_path``: characters of a member path; longer ones are skipped.
    ``max_folder_depth``: folders a member path may be nested in; deeper ones are skipped.
    ``max_folders``: distinct folders the input may hold in all; files in further ones are
    skipped.
    ``max_sniffs``: head reads for files whose extension says nothing (the rest are skipped).
    """

    max_items: int = 20_000
    max_members: int = 200_000
    max_item_bytes: int = 1024 * MB
    max_ratio: int = 1_000
    max_total_bytes: Optional[int] = None
    max_nested_bytes: Optional[int] = None
    max_depth: int = 2
    max_path: int = 1_024
    max_folder_depth: int = 64
    max_folders: int = 100_000
    max_sniffs: int = 5_000


RATIO_FLOOR = MB  # members up to this size are never refused by the ratio check
MIN_TOTAL_BYTES = 8 * GB
TOTAL_FACTOR = 20
MAX_DIRECTORY_BYTES = 64 * MB  # central directory size read in one piece


class BatchError(ValueError):
    """The input as a whole cannot be used (not a readable archive, over a budget, ...)."""


class BudgetError(BatchError):
    """The input is over a budget of :class:`Limits` (too many files listed, ...)."""


class _TooManyMembers(BudgetError):
    """An archive lists more files than may be read."""


class PackageTooLarge(OSError):
    """A package folder holds more bytes than may be zipped in memory."""


class OutputError(OSError):
    """The output could not be written (the sink failed): the batch stops, it does not go on
    writing into a broken ZIP."""


class _ItemFailure(Exception):
    """One item cannot be converted; ``code`` is the machine-readable reason."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class OutputRefused(_ItemFailure):
    """:class:`DirectoryWriter` did not write an output: a file has its name and may not be
    replaced (nothing is overwritten in place; one of the inputs never is)."""


# --------------------------------------------------------------------------- byte plumbing

def _as_bytes(value: Any) -> bytes:
    """``bytes`` from what a read callable returned: bytes-like, or a Pyodide ``JsProxy`` of
    an ``ArrayBuffer`` / ``Uint8Array`` (its ``to_bytes()``)."""
    if isinstance(value, bytes):
        return value
    if isinstance(value, (bytearray, memoryview)):
        return bytes(value)
    to_bytes = getattr(value, "to_bytes", None)
    if callable(to_bytes) and not isinstance(value, int):
        return bytes(to_bytes())
    return bytes(value)


class RangeFile(io.RawIOBase):
    """A read-only, seekable binary file over ``read_range(start, end) -> bytes``.

    In the browser worker ``read_range`` is ``FileReaderSync.readAsArrayBuffer(file.slice(start,
    end))``, so :class:`zipfile.ZipFile` reads a multi-gigabyte ``File`` piecewise.  Small reads
    (ZIP headers) are served from one cached 64 KB block; large reads go straight through.
    """

    BLOCK = 64 * 1024

    def __init__(self, size: int, read_range: Callable[[int, int], Any]):
        super().__init__()
        self._size = int(size)
        self._read_range = read_range
        self._pos = 0
        self._block_start = -1
        self._block = b""

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = 0) -> int:
        if whence == 0:
            pos = offset
        elif whence == 1:
            pos = self._pos + offset
        elif whence == 2:
            pos = self._size + offset
        else:
            raise ValueError(f"invalid whence {whence}")
        if pos < 0:
            raise OSError("negative seek position")
        self._pos = pos
        return pos

    def _fetch(self, start: int, end: int) -> bytes:
        data = _as_bytes(self._read_range(start, end))
        if len(data) != end - start:
            raise OSError(f"short read: {len(data)} of {end - start} bytes at offset {start} "
                          "(the file changed or could not be read)")
        return data

    def read(self, size: Optional[int] = -1) -> bytes:  # type: ignore[override]
        if size is None or size < 0:
            size = self._size - self._pos
        start = min(self._pos, self._size)
        end = min(start + size, self._size)
        if end <= start:
            return b""
        if end - start <= self.BLOCK // 4:
            if not (self._block_start <= start and end <= self._block_start + len(self._block)):
                self._block_start = start
                self._block = self._fetch(start, min(start + self.BLOCK, self._size))
            data = self._block[start - self._block_start:end - self._block_start]
        else:
            data = self._fetch(start, end)
        self._pos = end
        return data

    def readall(self) -> bytes:
        return self.read(-1)

    def readinto(self, buffer: Any) -> int:
        data = self.read(len(buffer))
        buffer[:len(data)] = data
        return len(data)


class FileWindow(io.RawIOBase):
    """Bytes ``[start, start + length)`` of a seekable file object, as a seekable file (a
    stored ZIP inside a ZIP, a part of a spooled upload); every read seeks the base first."""

    def __init__(self, base: BinaryIO, start: int, length: int):
        super().__init__()
        self._base = base
        self._start = start
        self._length = length
        self._pos = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = 0) -> int:
        base = {0: 0, 1: self._pos, 2: self._length}.get(whence)
        if base is None:
            raise ValueError(f"invalid whence {whence}")
        if base + offset < 0:
            raise OSError("negative seek position")
        self._pos = base + offset
        return self._pos

    def read(self, size: Optional[int] = -1) -> bytes:  # type: ignore[override]
        left = self._length - self._pos
        if size is None or size < 0 or size > left:
            size = max(left, 0)
        if size == 0:
            return b""
        self._base.seek(self._start + self._pos)
        data = self._base.read(size)
        self._pos += len(data)
        return data

    def readall(self) -> bytes:
        return self.read(-1)

    def readinto(self, buffer: Any) -> int:
        data = self.read(len(buffer))
        buffer[:len(data)] = data
        return len(data)


class ChunkSink:
    """A write-only sink that hands the output on in chunks of ``chunk_size`` bytes.

    ``write_chunk(bytes)`` receives every chunk (the last one, shorter, on :meth:`flush` /
    :meth:`close`).  Under Pyodide it is the JS callback that collects ``Blob`` parts or
    writes to a ``FileSystemWritableFileStream``, so the ZIP never exists as one buffer.
    """

    def __init__(self, write_chunk: Callable[[bytes], Any], chunk_size: int = 8 * MB):
        self._write_chunk = write_chunk
        self._chunk_size = max(int(chunk_size), 1)
        self._buffer = bytearray()
        self.written = 0

    def write(self, data: Any) -> int:
        view = memoryview(data).cast("B")
        size = len(view)
        offset = 0
        while offset < size:
            room = self._chunk_size - len(self._buffer)
            self._buffer += view[offset:offset + room]
            offset += room
            if len(self._buffer) >= self._chunk_size:
                self._emit()
        self.written += size
        return size

    def _emit(self) -> None:
        if self._buffer:
            chunk = bytes(self._buffer)
            self._buffer = bytearray()
            self._write_chunk(chunk)

    def flush(self) -> None:
        self._emit()

    def close(self) -> None:
        self._emit()


def _stream_size(fileobj: BinaryIO) -> int:
    pos = fileobj.tell()
    try:
        return fileobj.seek(0, 2)
    finally:
        fileobj.seek(pos)


# --------------------------------------------------------------------------- paths

_JUNK_FILES = {".ds_store", "thumbs.db", "desktop.ini", "ehthumbs.db", ".localized", "icon\r"}
_JUNK_DIRS = {"__macosx", ".git", ".svn", ".hg", ".trashes", ".trash", ".spotlight-v100", ".fseventsd",
              ".temporaryitems", ".documentrevisions-v100", "$recycle.bin", "system volume information"}
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_RESERVED_CHARS = re.compile(r'[<>:"|?*]')
_RESERVED_NAMES = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
MAX_COMPONENT_BYTES = 200  # a sanitised path component (file systems allow 255)


def _clean_source_path(name: str) -> Optional[str]:
    """A member / file name as a relative POSIX path (``\\`` -> ``/``; empty, ``.`` and ``..``
    components and a leading drive letter dropped); ``None`` when nothing is left."""
    parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".", "..")]
    if parts and _DRIVE_RE.match(parts[0]):
        parts[0] = parts[0][2:]
        if not parts[0]:
            parts.pop(0)
    return "/".join(parts) or None


def _is_junk(path: str) -> bool:
    parts = path.split("/")
    base = parts[-1]
    if base.startswith("._") or base.lower() in _JUNK_FILES:
        return True
    if base.startswith(".gnnote-") and base.endswith(".part"):
        return True  # a DirectoryWriter temporary file left by a run that was killed
    return any(p.lower() in _JUNK_DIRS for p in parts[:-1])


# Lone surrogates: what os.fsdecode makes of the bytes of a file name that are not UTF-8
# (U+DC80..U+DCFF stand for the bytes 0x80..0xFF, "surrogateescape"); a str holding one
# cannot be written as UTF-8 (a ZIP member name, the report, a terminal).
_SURROGATES = re.compile("[\ud800-\udfff]")


def _utf8_size(text: str) -> int:
    """Bytes of ``text`` in UTF-8 -- on disk for a file name: a surrogate escape counts as the
    byte it stands for, another lone surrogate as three bytes."""
    try:
        return len(text.encode("utf-8", "surrogateescape"))
    except UnicodeEncodeError:
        return len(text.encode("utf-8", "surrogatepass"))


def _shorten(component: str, limit: int = MAX_COMPONENT_BYTES) -> str:
    if _utf8_size(component) <= limit:
        return component
    stem, ext = posixpath.splitext(component)
    if _utf8_size(ext) > 16:
        stem, ext = component, ""
    while stem and _utf8_size(stem + ext) > limit:
        stem = stem[:-1]
    return (stem.rstrip(" .") or "_") + ext


def _fs_bytes(name: str) -> Optional[bytes]:
    """The bytes of a file name ``os.fsdecode`` read with surrogate escapes (POSIX), or
    ``None`` where its lone surrogates stand for no bytes (Windows keeps those of NTFS names
    as they are)."""
    if sys.getfilesystemencodeerrors() != "surrogateescape":
        return None
    try:
        return os.fsencode(name)
    except UnicodeEncodeError:
        return None


def _replace_surrogates(text: str) -> str:
    """``text`` with every lone surrogate replaced by U+FFFD (``\ufffd``), so it can be written as
    UTF-8."""
    return _SURROGATES.sub("\ufffd", text)


# Characters that must not reach an output name or a terminal: C0 and C1 controls, DEL, the
# line and paragraph separators, and the bidirectional embedding, override, isolate and mark
# characters (they reorder how a name is shown: "Lec\u202eeton.note").
_UNSAFE_CHARS = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069]")
_SHOWN_ESCAPED = re.compile(_UNSAFE_CHARS.pattern[:-1] + "\ud800-\udfff]")


def _escape(match: "re.Match[str]") -> str:
    code = ord(match.group())
    if 0xDC80 <= code <= 0xDCFF:
        code -= 0xDC00  # a byte of a file name that is not UTF-8, as os.fsdecode keeps it
    return f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}"


def display(text: str) -> str:
    """``text`` (a name from an archive, a message quoting one) safe to print on a terminal or
    to write as one line of the report: the characters of :data:`_UNSAFE_CHARS` are shown as
    ``\\x1b`` / ``\\u202e`` escapes, so a member name cannot send terminal escape sequences or
    forge report lines; a byte of a file name on disk that is not UTF-8 (a surrogate escape
    of ``os.fsdecode``) is shown as ``\\xe6``, as ``ls -b`` shows it, and the result can
    always be written as UTF-8."""
    return _SHOWN_ESCAPED.sub(_escape, text)


def _safe_component(component: str) -> str:
    text = unicodedata.normalize("NFC", component)
    text = _UNSAFE_CHARS.sub("", text)
    text = _RESERVED_CHARS.sub("_", text).strip().rstrip(". ")
    if text in ("", ".", ".."):
        return ""
    if text.split(".", 1)[0].lower() in _RESERVED_NAMES:
        text = "_" + text
    return _shorten(text)


def safe_path(path: str) -> str:
    """``path`` as a safe relative output path: ``/``-separated, no absolute paths, ``..``,
    drive letters, control characters or characters Windows refuses (``<>:"|?*`` become ``_``),
    NFC-normalised, every component at most 200 UTF-8 bytes.  Never empty."""
    text = path.replace("\\", "/")
    parts = text.split("/")
    while parts and parts[0] == "":
        parts.pop(0)
    if parts and _DRIVE_RE.match(parts[0]):
        parts[0] = parts[0][2:]
    cleaned = [c for c in (_safe_component(p) for p in parts) if c]
    return "/".join(cleaned) or "untitled"


class _NameFolder:
    """One output folder of :class:`_Names`: the (case-folded) names of its files and
    sub-folders."""

    __slots__ = ("files", "dirs", "renamed", "next")

    def __init__(self) -> None:
        self.files: Set[str] = set()
        self.dirs: Dict[str, "_NameFolder"] = {}
        self.renamed: Dict[str, str] = {}  # a folder name a file had first -> "name (2)"
        self.next: Dict[Tuple[str, str], int] = {}  # (stem, ext) -> the next number to try


class _Names:
    """Output paths already used, compared case-insensitively (Windows and macOS file systems);
    a taken name becomes ``name (2).ext``, ``name (3).ext`` ...  A file never takes the path of
    an output folder; a folder whose name a file already has becomes ``folder (2)`` (the same
    one for every file going there).

    The names are kept as a tree of folders, so no folder path is spelt out once per file
    (deep hostile paths stay linear), and the next number to try is remembered per name, so
    every claim costs about the same however many files share a name (an archive may list
    20 000 members called ``a.goodnotes``).

    ``folders`` (in place): the relative paths of the folders that are there on disk (read
    from the file system, so valid there).  A path's leading folders that are in it are kept
    as they are -- not NFC-normalised, ``:`` not replaced -- so an output lands in its input's
    own folder; the rest of the path (a nested archive's folders, the new file name) is
    sanitised (:func:`safe_path`).  Names are compared NFC-normalised and case-folded.
    """

    def __init__(self, folders: Optional[Set[str]] = None) -> None:
        self._root = _NameFolder()
        self._folders = folders or set()

    @staticmethod
    def _key(name: str) -> str:
        return unicodedata.normalize("NFC", name).casefold()

    def _parts(self, path: str) -> Tuple[List[str], int]:
        """``path`` as output components, and how many leading folders are kept as they are."""
        if not self._folders:
            return safe_path(path).split("/"), 0
        raw = path.split("/")
        keep = 0
        while keep < len(raw) - 1 and "/".join(raw[:keep + 1]) in self._folders:
            keep += 1
        return raw[:keep] + safe_path("/".join(raw[keep:])).split("/"), keep

    def output(self, path: str) -> str:
        """``path`` as an output path, before any renaming (:meth:`claim` with nothing taken)."""
        return "/".join(self._parts(path)[0])

    def _child(self, node: _NameFolder, name: str) -> _NameFolder:
        key = self._key(name)
        child = node.dirs.get(key)
        if child is None:
            child = node.dirs[key] = _NameFolder()
        return child

    def _find(self, parts: List[str]) -> Optional[_NameFolder]:
        node: Optional[_NameFolder] = self._root
        for part in parts:
            node = node.dirs.get(self._key(part)) if node is not None else None
        return node

    def taken(self, path: str) -> bool:
        """Whether ``path`` (``/``-separated, as given) is a claimed file or an output folder."""
        parts = path.split("/")
        node = self._find(parts[:-1])
        key = self._key(parts[-1])
        return node is not None and (key in node.files or key in node.dirs)

    def claim(self, path: str) -> str:
        parts, keep = self._parts(path)
        node = self._root
        out: List[str] = []
        for index, name in enumerate(parts[:-1]):
            key = self._key(name)
            chosen = name if index < keep else node.renamed.get(key)  # a folder that is there stays
            if chosen is None:
                chosen, n = name, 2
                while self._key(chosen) in node.files:
                    chosen = f"{name} ({n})"
                    n += 1
                if chosen != name:
                    node.renamed[key] = chosen
            out.append(chosen)
            node = self._child(node, chosen)
        base = parts[-1]
        stem, ext = posixpath.splitext(base)
        if not stem:
            stem, ext = base, ""
        counter = (self._key(stem), self._key(ext))
        n = node.next.get(counter, 1)
        while True:
            candidate = base if n == 1 else f"{stem} ({n}){ext}"
            key = self._key(candidate)
            if key not in node.files and key not in node.dirs:
                break
            n += 1
        node.next[counter] = n
        node.files.add(key)
        out.append(candidate)
        return "/".join(out)

    def reserve(self, path: str) -> None:
        """Mark ``path`` (a file that is already there) as taken, without renaming anything."""
        parts = self._parts(path)[0]
        node = self._root
        for name in parts[:-1]:
            node = self._child(node, name)
        node.files.add(self._key(parts[-1]))

    def release(self, path: str) -> None:
        parts = path.split("/")
        node = self._find(parts[:-1])
        if node is not None:
            node.files.discard(self._key(parts[-1]))


_KNOWN_EXTENSIONS = {e for f in _formats.FORMATS.values() for e in f.input_extensions}


def _output_name(base: str, target: str) -> str:
    """The converted file's name: ``base`` with the target extension in place of a known note
    extension (``.zip`` included, see :func:`gnnote.convert.output_filename`), else appended
    (``Notes v1.2`` -> ``Notes v1.2.note``)."""
    ext = posixpath.splitext(base)[1].lower()
    if ext in _KNOWN_EXTENSIONS or ext == ".zip":
        return output_filename(base, target)
    return (base or "converted") + _formats.get(target).extension


def batch_filename(name: str, target: Optional[str]) -> str:
    """Download name of a batch: ``<folder or ZIP name> (<Target app>).zip`` (``(converted)``
    when every note goes to its own default app)."""
    base = posixpath.basename((name or "").replace("\\", "/").rstrip("/")) or "notes"
    if base.lower().endswith(".zip"):
        base = base[:-4] or "notes"
    label = _formats.get(target).name if target else "converted"
    return safe_path(f"{base} ({label}).zip")


# --------------------------------------------------------------------------- sources

@dataclass
class Entry:
    """One file of a :class:`Source`: its cleaned relative path, size and the source's handle."""

    path: str
    size: int
    source: "Source" = field(repr=False)
    ref: Any = field(default=None, repr=False)
    packed: int = -1  # compressed size inside an archive; -1 for a plain file
    crc: Optional[int] = None  # CRC-32 an archive declares for the member


class Source:
    """Where a batch reads from.  Subclasses provide :meth:`entries` and the read methods.

    ``name_encodings`` and ``guess_names`` say how the names of a ZIP archive (this one, or
    one inside it) that are not marked UTF-8 are read (see :func:`_member_names`): the code
    pages to prefer -- the user's (:func:`name_encodings`) -- and whether to guess among
    them and :data:`NAME_ENCODINGS` (otherwise the first is used)."""

    kind = "folder"  # "archive" for a ZIP

    def __init__(self, name: str = "", name_encodings: Sequence[str] = (), guess_names: bool = True):
        self.name = name
        self.size = 0  # bytes of the input (the archive file, or all files together)
        self.name_encodings = tuple(name_encodings)
        self.guess_names = guess_names

    def entries(self) -> List[Entry]:
        raise NotImplementedError

    def text(self, path: str) -> str:
        """``path`` (a path of this source, or a part of one) as text that can be written as
        UTF-8 -- into a ZIP archive, into a note as its title.  Paths are text already, except
        a name a file system holds that is not UTF-8 (:class:`DirectorySource`); here a lone
        surrogate becomes U+FFFD."""
        return _replace_surrogates(path) if _SURROGATES.search(path) else path

    def read(self, entry: Entry, limit: Optional[int] = None) -> bytes:
        """The entry's bytes (at most ``limit`` from the start)."""
        raise NotImplementedError

    def chunks(self, entry: Entry, size: int = 4 * MB) -> Iterator[bytes]:
        """The entry's bytes in pieces of at most ``size``."""
        raise NotImplementedError

    def fileobj(self, entry: Entry) -> Optional[BinaryIO]:
        """A seekable file object over the entry without reading it whole, or ``None``."""
        return None

    def close(self) -> None:
        pass


def _directory_entry_count(fileobj: BinaryIO, size: int, limits: Limits) -> None:
    """Refuse an archive whose central directory lists more than ``limits.max_members`` files
    (or is larger than 64 MB) before :mod:`zipfile` builds an object per member."""
    tail_len = min(size, 65536 + 22)
    fileobj.seek(size - tail_len)
    tail = fileobj.read(tail_len)
    pos = tail.rfind(b"PK\x05\x06")
    if pos < 0 or len(tail) - pos < 22:
        return  # not a ZIP; zipfile says so
    _sig, _disk, _cd_disk, _n_disk, entries, cd_size, cd_offset, _clen = struct.unpack_from("<IHHHHIIH", tail, pos)
    z64 = False
    if pos >= 20 and tail[pos - 20:pos - 16] == b"PK\x06\x07":
        (z64_offset,) = struct.unpack_from("<Q", tail, pos - 12)
        if 0 <= z64_offset <= size - 56:
            fileobj.seek(z64_offset)
            rec = fileobj.read(56)
            if rec[:4] == b"PK\x06\x06":
                entries, cd_size, cd_offset = struct.unpack_from("<QQQ", rec, 32)
                z64 = True
    if cd_size > MAX_DIRECTORY_BYTES:
        raise BudgetError(f"the archive's table of contents is {cd_size // MB} MB; at most "
                          f"{MAX_DIRECTORY_BYTES // MB} MB is read")
    if entries > limits.max_members:
        raise _TooManyMembers(f"the archive lists {entries} files; at most {limits.max_members} are read")
    # Count the records themselves: the declared count is not what zipfile trusts.  The
    # directory starts at its recorded offset, or right before the end records when data
    # was prepended to the archive (a self-extracting archive).
    if cd_size <= 0:
        return
    end_records = size - tail_len + pos - (56 + 20 if z64 else 0)
    for start in (cd_offset, end_records - cd_size):
        if 0 <= start and start + cd_size <= size:
            fileobj.seek(start)
            if fileobj.read(4) == b"PK\x01\x02":
                break
    else:
        return
    fileobj.seek(start)
    directory = fileobj.read(cd_size)
    count = 0
    offset = 0
    while offset + 46 <= len(directory) and directory[offset:offset + 4] == b"PK\x01\x02":
        n, m, k = struct.unpack_from("<HHH", directory, offset + 28)
        offset += 46 + n + m + k
        count += 1
        if count > limits.max_members:
            raise _TooManyMembers(f"the archive lists more than {limits.max_members} files; at most "
                                  f"{limits.max_members} are read")


# --------------------------------------------------------------------------- member names

NAME_ENCODINGS = ("cp437", "cp850", "cp852", "cp866", "cp1125")
"""Code pages tried for ZIP member names that are neither marked UTF-8 nor valid UTF-8: the
DOS ("OEM") code pages Windows' own "Compressed (zipped) folder" and other tools write
such names in -- US, Western European, Central European (Slovak, Czech, Polish, Hungarian,
...), Cyrillic and Ukrainian."""

# the OEM code page Windows uses for a language (``ll`` or ``ll-rr``, lower case)
_LANGUAGE_ENCODINGS: Dict[str, Tuple[str, ...]] = {
    "en": ("cp437",), **{tag: ("cp850",) for tag in ("en-gb", "en-ie", "en-au", "en-nz", "en-ca")},
    **{tag: ("cp850",) for tag in ("de", "fr", "es", "it", "pt", "nl", "da", "sv", "nb", "nn", "no", "fi", "is",
                                    "ca", "eu", "gl", "ga", "af")},
    **{tag: ("cp852",) for tag in ("sk", "cs", "pl", "hu", "sl", "hr", "bs", "ro", "sq", "sr", "sr-latn")},
    # Ukrainian Windows uses 866, which has no і: names with it come from cp1125 tools
    "uk": ("cp866", "cp1125"),
    **{tag: ("cp866",) for tag in ("ru", "be", "bg", "kk", "ky", "tt", "mn", "mk")},
    "sr-cyrl": ("cp855",),
    **{tag: ("cp775",) for tag in ("lt", "lv", "et")},
    "el": ("cp737",), "tr": ("cp857",), "az": ("cp857",), "he": ("cp862",),
    **{tag: ("cp720",) for tag in ("ar", "fa", "ur")},
    "th": ("cp874",), "vi": ("cp1258",), "ja": ("cp932",), "ko": ("cp949",), "zh": ("cp936",),
    **{tag: ("cp950",) for tag in ("zh-tw", "zh-hk", "zh-mo", "zh-hant")},
}

_CODEPAGE_LABELS = {"cp437": "437 (US)", "cp850": "850 (Western European)", "cp852": "852 (Central European)",
                    "cp866": "866 (Cyrillic)", "cp1125": "1125 (Ukrainian)"}

# The guess weighs names character by character in Python: these bound the text it looks at,
# however long or many the names of a hostile archive are (an honest one stays far below).
MAX_NAME_SAMPLE = 1_000  # distinct name parts weighed to choose the code page of an archive
MAX_NAME_SAMPLE_BYTES = 64 * 1024  # ... and their bytes in all
MAX_NAME_PART = 255  # bytes of a name part that is weighed at all (no file system holds a longer name)
MAX_NAME_CHECK_BYTES = MB  # bytes of name parts read one by one for a mix of alphabets (_decode_parts)


def name_encodings(*languages: Optional[str]) -> Tuple[str, ...]:
    """The code pages to prefer for an archive's names not marked UTF-8, for ``languages``
    (tags such as ``sk``, ``uk-UA``, ``en_GB.UTF-8``; the user's first): the OEM code page
    Windows uses for each, in order, without repeats; unknown tags add nothing."""
    found: List[str] = []
    for language in languages:
        tag = re.split(r"[.@:]", str(language or "").strip().lower().replace("_", "-"), maxsplit=1)[0]
        parts = tag.split("-")
        for key in ("-".join(parts[:2]), parts[0]):
            if key in _LANGUAGE_ENCODINGS:
                found += [e for e in _LANGUAGE_ENCODINGS[key] if e not in found]
                break
    return tuple(found)


def _known_encoding(name: str) -> Optional[str]:
    """``name`` as a codec name when it is a code page names can be read in
    (:func:`name_code_page`), else ``None``."""
    try:
        return name_code_page(name)
    except (LookupError, TypeError):
        return None


_PRINTABLE = [bytes([b]) for b in range(0x20, 0x7F)]
_PRINTABLE_PAIRS = b"".join(a + b for a in _PRINTABLE for b in _PRINTABLE)  # every two of them, side by side
_HIGH_BYTES = bytes(range(0x80, 0x100))


@functools.lru_cache(maxsize=64)
def name_code_page(name: str) -> Optional[str]:
    """The codec name of the code page ``name`` (``cp852``, ``ibm866``, ``utf-8``), or ``None``
    when file names cannot be read in it: names are read with the error handler ``replace``,
    which the codec must take for any byte (``idna`` refuses it), and every printable ASCII
    character must read as itself, alone and next to any other (``utf-7`` reads ``+`` as the
    start of base64, ``hz`` ``~{`` as a switch to GB2312, ``unicode_escape`` and
    ``raw_unicode_escape`` ``\\`` as an escape, ``utf-16`` and EBCDIC ``cp037`` nothing as
    ASCII; ``rot13`` is no text encoding).  :class:`LookupError` for an unknown name."""
    info = codecs.lookup(name)
    if not getattr(info, "_is_text_encoding", True):
        return None
    try:
        _HIGH_BYTES.decode(info.name, "replace")
        # one at a time first: the pairs are decoded only for a codec that reads every byte
        # alone as itself (so no escape warnings from unicode_escape: a lone '\\' rejects it)
        for probe in (*_PRINTABLE, _PRINTABLE_PAIRS):
            if probe.decode(info.name, "replace") != probe.decode("ascii"):
                return None
    except Exception:  # noqa: BLE001 - a codec that cannot read names, whatever it raises
        return None
    return info.name


_PUNCTUATION = set("«»§·•–—‘’‚“”„…№")
_ODD_LETTERS = set("ƒªºµÿıþÞðÐўЎ")  # letters a wrong code page gives far more often than names hold
_SCRIPTS = ("LATIN", "CYRILLIC", "GREEK")


@functools.lru_cache(maxsize=4096)
def _char_class(ch: str) -> Tuple[str, Optional[str], bool]:
    """``(kind, script, upper)`` of a non-ASCII character: kind ``letter``, ``odd`` (a letter
    names rarely hold), ``punct`` or ``symbol``."""
    category = unicodedata.category(ch)
    if category[0] == "L":
        name = unicodedata.name(ch, "")
        script = next((s for s in _SCRIPTS if name.startswith(s + " ")), None)
        return ("odd" if ch in _ODD_LETTERS else "letter"), script, category == "Lu"
    return ("punct" if ch in _PUNCTUATION else "symbol"), None, False


def _weigh_name(text: str) -> Tuple[int, bool]:
    """How unlike a file name ``text`` is, and whether a word of it mixes alphabets.  The cost
    is one for every symbol (box drawing, maths, currency, ...) or odd letter, every capital
    inside a word next to a small letter, every letter of a word in another alphabet than most
    of the word, and every Latin word of four letters or more that are mostly accented
    (Cyrillic read in a Latin code page).  A wrong code page scores high."""
    cost = 0
    mixed = False
    word: List[Tuple[Optional[str], bool, bool]] = []  # (script, upper, ascii) of its letters

    def weigh() -> int:
        nonlocal mixed
        if not word:
            return 0
        counts = {s: 0 for s in _SCRIPTS}
        extra = accented = 0
        for i, (script, upper, ascii_) in enumerate(word):
            if script is not None:
                counts[script] += 1
            if not ascii_:
                accented += script == "LATIN"
                if upper and i and (not word[i - 1][1] or (i + 1 < len(word) and not word[i + 1][1])):
                    extra += 1  # "SeĄor", "FŤrste": not how capitals are used
        latin = counts["LATIN"]
        if latin >= 4 and accented * 2 > latin:
            extra += 1  # "çáñá": Latin words have plain letters too
        others = sum(counts.values()) - max(counts.values())
        mixed = mixed or others > 0
        return extra + others

    for ch in text:
        if ch < "\x80":
            if ch.isalpha():  # the same in every code page
                word.append(("LATIN", ch.isupper(), True))
                continue
            kind = "boundary"
        else:
            kind, script, upper = _char_class(ch)
            if kind in ("letter", "odd"):
                cost += kind == "odd"
                word.append((script, upper, False))
                continue
        cost += (kind == "symbol") + weigh()
        word = []
    cost += weigh()
    return cost, mixed


def _name_cost(text: str) -> int:
    return _weigh_name(text)[0]


def _candidates(preferred: Sequence[str]) -> List[str]:
    """``preferred`` and then :data:`NAME_ENCODINGS`, as codec names, without repeats."""
    found: List[str] = []
    for name in (*preferred, *NAME_ENCODINGS):
        known = _known_encoding(name)
        if known is not None and known not in found:
            found.append(known)
    return found


def guess_name_encoding(raw_names: Iterable[bytes], preferred: Sequence[str] = ()) -> str:
    """The code page that reads ``raw_names`` (member names not marked UTF-8, as bytes) most
    like file names (:func:`_weigh_name` over their distinct non-ASCII parts: at most
    :data:`MAX_NAME_SAMPLE` of them, :data:`MAX_NAME_SAMPLE_BYTES` in all, each at most
    :data:`MAX_NAME_PART` bytes -- longer ones are no names a file system holds and say
    nothing); a tie goes to ``preferred`` (in order), then to :data:`NAME_ENCODINGS` in
    order.  One code page for the whole archive (one tool wrote it), so the evidence of all
    its names counts together."""
    parts: List[bytes] = []
    seen: Set[bytes] = set()
    room = MAX_NAME_SAMPLE_BYTES
    for raw in raw_names:
        for part in raw.split(b"/"):
            if len(part) <= MAX_NAME_PART and part not in seen and not part.isascii():
                seen.add(part)
                parts.append(part)
                room -= len(part)
                if len(parts) >= MAX_NAME_SAMPLE or room <= 0:
                    break
        if len(parts) >= MAX_NAME_SAMPLE or room <= 0:
            break
    best, best_cost = "cp437", None
    for encoding in _candidates(preferred):
        cost: Optional[int] = 0
        for part in parts:
            try:
                cost += _name_cost(part.decode(encoding))  # type: ignore[operator]
            except UnicodeDecodeError:
                cost = None  # not this code page (a multi-byte one)
                break
            if best_cost is not None and cost >= best_cost:  # type: ignore[operator]
                break
        if cost is not None and (best_cost is None or cost < best_cost):
            best, best_cost = encoding, cost
    return best


def _read_part(part: bytes, encoding: str) -> Optional[Tuple[str, int, bool]]:
    """``part`` read in ``encoding`` with :func:`_weigh_name`'s verdict, ``None`` when it does
    not decode."""
    try:
        text = part.decode(encoding)
    except UnicodeDecodeError:
        return None
    return (text, *_weigh_name(text))


def _plain_text(raw: bytes, encoding: str) -> Tuple[str, str]:
    """``raw`` read in ``encoding`` without weighing it (cp437, which reads every byte, when
    it does not decode), and the code page it was read in."""
    try:
        return raw.decode(encoding), encoding
    except UnicodeDecodeError:
        return raw.decode("cp437"), "cp437"


def _decode_parts(parts: Iterable[bytes], encoding: str, preferred: Sequence[str],
                  budget: int = MAX_NAME_CHECK_BYTES) -> Dict[bytes, Tuple[str, str]]:
    """Each name part (a folder or a file name) -> its text and the code page it was read in:
    ``encoding`` (the archive's), unless that mixes alphabets inside a word (``Poznаmky`` with
    a Cyrillic ``а``: never a real name) and another code page reads it plainly, at a lower
    cost -- parts another tool added to the archive.  Those parts choose their code page
    together (:func:`guess_name_encoding`), else one by one.  Deciding per part keeps a
    folder's name the same in every path.

    Reading a part this way weighs it character by character, so it is done only for parts
    of at most :data:`MAX_NAME_PART` bytes and while ``budget`` (bytes weighed in all, every
    code page tried counting) lasts; past it, parts are read in ``encoding`` as they are."""
    done: Dict[bytes, Tuple[str, str]] = {}
    rescue: Dict[bytes, Tuple[str, int]] = {}
    for part in parts:
        if part in done or part in rescue:
            continue
        if len(part) > MAX_NAME_PART or len(part) > budget:
            done[part] = _plain_text(part, encoding)
            continue
        budget -= len(part)
        read = _read_part(part, encoding)
        if read is not None and not read[2]:
            done[part] = (read[0], encoding)
        else:
            rescue[part] = (read[0], read[1]) if read is not None else (part.decode("cp437"), 1 << 30)
    if not rescue:
        return done
    second = guess_name_encoding(rescue, preferred)
    others = [e for e in _candidates(preferred) if e != second]
    for part, (text, cost) in rescue.items():
        read_as = encoding if cost < 1 << 30 else "cp437"
        for group in ([second], others):  # the rescued parts' own code page first
            found = False
            for other in group:
                if len(part) > budget:
                    break
                budget -= len(part)
                alt = _read_part(part, other)
                if alt is not None and not alt[2] and alt[1] < cost:
                    text, cost, read_as, found = alt[0], alt[1], other, True
            if found:
                break
        done[part] = (text, read_as)
    return done


def _decode_names(raws: Dict[Any, bytes], encodings: Sequence[str] = (), guess: bool = True,
                  max_length: Optional[int] = None) -> Tuple[Dict[Any, str], Tuple[str, ...]]:
    """Names that are not UTF-8 (``key -> bytes``, parts separated by ``/``) as text, and the
    code pages they were read in (the one chosen for all of them first).

    With ``guess``, :func:`guess_name_encoding` chooses the code page, ``encodings`` (the
    user's) first in a tie, and :func:`_decode_parts` reads each part in it; a name longer
    than ``max_length`` bytes (one a planner leaves out) is read in it as it is, unweighed.
    Without, the first of ``encodings`` (``cp437`` when there is none) reads every name."""
    if not raws:
        return {}, ()
    if not guess:
        encoding = next((e for e in (_known_encoding(n) for n in encodings) if e), "cp437")
        return {key: raw.decode(encoding, "replace") for key, raw in raws.items()}, (encoding,)
    long = {key for key, raw in raws.items() if max_length is not None and len(raw) > max_length}
    encoding = guess_name_encoding((raw for key, raw in raws.items() if key not in long), encodings)
    split = {key: raw.split(b"/") for key, raw in raws.items() if key not in long}
    parts = _decode_parts((part for raw in split.values() for part in raw if not part.isascii()), encoding,
                          encodings)
    texts: Dict[Any, str] = {}
    for key, raw_parts in split.items():
        texts[key] = "/".join(parts[part][0] if part in parts else part.decode("ascii") for part in raw_parts)
    read = [read_as for _text, read_as in parts.values()]
    for key in long:
        texts[key], read_as = _plain_text(raws[key], encoding)
        read.append(read_as)
    used = [encoding]
    for read_as in read:
        if read_as not in used:
            used.append(read_as)
    return texts, tuple(used)


def _unicode_path(info: zipfile.ZipInfo, raw: bytes) -> Optional[str]:
    """The name of Info-ZIP's Unicode Path extra field (0x7075) when it belongs to ``raw``
    (zipfile reads it from Python 3.12 on; read here on every version alike)."""
    extra = info.extra or b""
    pos = 0
    while pos + 4 <= len(extra):
        kind, size = struct.unpack_from("<HH", extra, pos)
        data = extra[pos + 4:pos + 4 + size]
        pos += 4 + size
        if kind == 0x7075 and len(data) > 5 and data[0] == 1 \
                and struct.unpack_from("<I", data, 1)[0] == zlib.crc32(raw) & 0xFFFFFFFF:
            try:
                return data[5:].decode("utf-8").split("\0", 1)[0] or None
            except UnicodeDecodeError:
                return None
    return None


def _member_names(infos: Sequence[zipfile.ZipInfo], encodings: Sequence[str] = (),
                  guess: bool = True, max_length: Optional[int] = None) -> Tuple[List[str], Tuple[str, ...]]:
    """The names of ``infos`` and the code pages the ones that needed one were read in (the
    archive's first; empty when none did).

    A name marked UTF-8 (flag bit 11) is UTF-8; otherwise the Unicode Path extra field's name
    is used, then a plain ASCII name, then a name that is valid UTF-8 (many tools write UTF-8
    without the flag).  The rest are in the code page of the tool that wrote the archive --
    Windows Explorer's "Compressed (zipped) folder" uses the system's OEM code page: 852 on a
    Slovak or Czech Windows, 866 on a Ukrainian or Russian one -- which the archive does not
    record: :func:`guess_name_encoding` chooses it, ``encodings`` (the user's) first in a tie,
    and :func:`_decode_parts` reads each part in it (:func:`_decode_names`; a name longer
    than ``max_length`` bytes, which the planner leaves out, is read in it unweighed).  With
    ``guess`` off the first of ``encodings`` is used as it is (``cp437``, zipfile's own
    choice, when there is none)."""
    names: List[str] = []
    pending: Dict[int, bytes] = {}
    for index, info in enumerate(infos):
        name = info.filename
        if not info.flag_bits & 0x800:
            raw = info.orig_filename.encode("cp437")  # zipfile read the bytes as cp437
            unicode = _unicode_path(info, raw)
            if unicode is not None:
                name = unicode
            elif not raw.isascii():
                try:
                    name = raw.decode("utf-8")
                except UnicodeDecodeError:
                    pending[index] = raw.split(b"\0", 1)[0]
            else:
                name = raw.decode("ascii").split("\0", 1)[0]
        names.append(name)
    texts, used = _decode_names(pending, encodings, guess, max_length)
    for index, text in texts.items():
        names[index] = text
    return names, used


def codepage_label(encoding: str) -> str:
    """``852 (Central European)`` for ``cp852``: how notes and the report name a code page."""
    return _CODEPAGE_LABELS.get(encoding, encoding[2:] if re.fullmatch(r"cp\d+", encoding) else encoding)


class ZipSource(Source):
    """A ZIP archive read through a seekable binary file object (``bytes`` are wrapped in
    :class:`io.BytesIO`).  The central directory is read once; members are read one at a time
    on request.  :class:`BatchError` when the archive is unreadable or lists too many files.
    ``names_read_as`` are the code pages its names not marked UTF-8 were read in, the
    archive's first (empty when there were none; see :class:`Source`)."""

    kind = "archive"

    def __init__(self, file: Union[BinaryIO, bytes, bytearray, memoryview], name: str = "",
                 limits: Optional[Limits] = None, name_encodings: Sequence[str] = (), guess_names: bool = True):
        super().__init__(name, name_encodings, guess_names)
        self.limits = limits or Limits()
        if isinstance(file, (bytes, bytearray, memoryview)):
            file = io.BytesIO(bytes(file))
        self.file: Optional[BinaryIO] = file
        self.zip: Optional[zipfile.ZipFile] = None
        self.zip = self._open_zip(file, self.limits)
        infos = self.zip.infolist()
        self.names = [info.filename for info in infos]  # as the format sniffers see them
        shown, self.names_read_as = _member_names(infos, self.name_encodings, self.guess_names,
                                                  self.limits.max_path)
        self._entries: List[Entry] = []
        for info, member in zip(infos, shown):
            if info.is_dir():
                continue
            path = _clean_source_path(member)
            if path is None:
                continue
            self._entries.append(Entry(path, int(info.file_size), self, info, int(info.compress_size), info.CRC))

    def _open_zip(self, file: BinaryIO, limits: Limits) -> zipfile.ZipFile:
        try:
            self.size = _stream_size(file)
            _directory_entry_count(file, self.size, limits)
            return zipfile.ZipFile(file)
        except BatchError:
            raise
        except Exception as exc:  # noqa: BLE001 - BadZipFile, OSError, struct.error, ...
            raise BatchError(f"{self.name or 'the input'} is not a readable ZIP archive ({exc})") from exc

    def _zip(self) -> zipfile.ZipFile:
        if self.zip is None:
            raise _ItemFailure("error", f"the archive {self.name} is closed")
        return self.zip

    def entries(self) -> List[Entry]:
        return self._entries

    def read(self, entry: Entry, limit: Optional[int] = None) -> bytes:
        archive = self._zip()
        try:
            with archive.open(entry.ref) as fh:
                return fh.read() if limit is None else fh.read(limit)
        except Exception as exc:  # noqa: BLE001 - bad CRC, encryption, unsupported method, ...
            raise _ItemFailure("unreadable", f"cannot be unpacked from the archive ({_describe(exc)})") from exc

    def chunks(self, entry: Entry, size: int = 4 * MB) -> Iterator[bytes]:
        archive = self._zip()
        try:
            with archive.open(entry.ref) as fh:
                while True:
                    chunk = fh.read(size)
                    if not chunk:
                        return
                    yield chunk
        except _ItemFailure:
            raise
        except Exception as exc:  # noqa: BLE001
            raise _ItemFailure("unreadable", f"cannot be unpacked from the archive ({_describe(exc)})") from exc

    def fileobj(self, entry: Entry) -> Optional[BinaryIO]:
        info: zipfile.ZipInfo = entry.ref
        if self.file is None or info.compress_type != zipfile.ZIP_STORED or info.flag_bits & 0x1:
            return None
        try:
            self.file.seek(info.header_offset)
            header = self.file.read(30)
        except OSError:
            return None
        if len(header) != 30 or header[:4] != b"PK\x03\x04":
            return None
        n, m = struct.unpack_from("<HH", header, 26)
        start = info.header_offset + 30 + n + m
        if start + info.compress_size > self.size:
            return None
        return FileWindow(self.file, start, info.compress_size)  # type: ignore[return-value]

    def read_all(self) -> bytes:
        """The whole archive (a ZIP that is one note is converted from its own bytes)."""
        if self.file is None:
            raise _ItemFailure("error", f"the archive {self.name} is closed")
        self.file.seek(0)
        return self.file.read()

    def close(self) -> None:
        try:
            if self.zip is not None:
                self.zip.close()
        except Exception:  # noqa: BLE001
            pass


SPOOL_MEMORY = 64 * MB  # a nested archive inflated into a temporary file stays in memory up to this


class NestedZip(ZipSource):
    """A ZIP archive inside another source, expanded as the folder ``prefix`` of the plan.

    It is open only while it is planned or while its notes are converted: :meth:`release`
    drops its central directory and the temporary file a compressed one is inflated into (on
    disk in CPython, in memory under Pyodide), and :meth:`reopen` opens it again, so a batch
    holds one nested archive (and its parent) at a time, never all of them.  ``check`` is
    called before a compressed archive is inflated and refuses it by raising.
    """

    def __init__(self, parent: Source, entry: Entry, prefix: str, limits: Limits,
                 check: Optional[Callable[[], None]] = None):
        self.parent = parent
        self.entry = entry
        self.prefix = prefix
        self.owns_file = False
        self.inflated = False  # a compressed member: reopening inflates it again
        self.broken: Optional[str] = None  # why it could not be opened again
        try:
            fobj = self._fileobj(check)
        except BatchError:
            raise
        except _ItemFailure as exc:
            raise BatchError(str(exc)) from exc
        try:
            super().__init__(fobj, posixpath.basename(entry.path), limits, parent.name_encodings, parent.guess_names)
        except BatchError:
            if self.owns_file:
                fobj.close()
            self.owns_file = False
            raise
        self.listed = len(self.names)

    def _fileobj(self, check: Optional[Callable[[], None]]) -> BinaryIO:
        fobj = self.parent.fileobj(self.entry)
        if fobj is not None:
            self.owns_file = not isinstance(fobj, FileWindow)
            return fobj
        if check is not None:
            check()
        spool = tempfile.SpooledTemporaryFile(max_size=SPOOL_MEMORY)
        try:
            for chunk in self.parent.chunks(self.entry):
                spool.write(chunk)
        except BaseException:
            spool.close()
            raise
        self.owns_file = self.inflated = True
        return spool  # type: ignore[return-value]

    @property
    def is_open(self) -> bool:
        return self.zip is not None

    def reopen(self, check: Optional[Callable[[], None]] = None) -> None:
        """Open the archive again (its parent must be open); :class:`_ItemFailure` when that
        fails (once: later calls fail at once with the same message)."""
        if self.zip is not None:
            return
        if self.broken is not None:
            raise _ItemFailure("unreadable", self.broken)
        try:
            fobj = self._fileobj(check)
        except _ItemFailure as exc:
            if exc.code == "budget":
                raise
            self.broken = f"the archive {self.name} could not be read again ({exc})"
            raise _ItemFailure("unreadable", self.broken) from exc
        size = self.size
        try:
            archive = self._open_zip(fobj, replace(self.limits, max_members=max(self.listed, 1)))
            if self.size != size:
                raise BatchError(f"it is {self.size} bytes now, {size} when the batch was planned")
        except BatchError as exc:
            if self.owns_file:
                fobj.close()
            self.owns_file = False
            self.size = size
            self.broken = f"the archive {self.name} changed or could not be read again ({exc})"
            raise _ItemFailure("unreadable", self.broken) from exc
        self.file, self.zip = fobj, archive

    def release(self) -> None:
        """Close the archive and drop what only planning needed (the items keep their entries)."""
        ZipSource.close(self)
        if self.owns_file and self.file is not None:
            try:
                self.file.close()
            except Exception:  # noqa: BLE001
                pass
        self.zip = None
        self.file = None
        self.owns_file = False
        self._entries = []
        self.names = []

    def close(self) -> None:
        self.release()


ReadRange = Callable[[int, int], Any]


class FileListSource(Source):
    """Files given as ``(relative_path, size, read)`` where ``read(start, end)`` returns those
    bytes (bytes-like or a Pyodide ``JsProxy``); ``bytes`` may stand in for ``read``, and a
    ``(relative_path, bytes)`` pair for the whole triple.

    This is the browser's folder or multi-file selection (``read`` slices the ``File``) and the
    server's multipart upload.  A file is read only when needed."""

    def __init__(self, files: Iterable[Union[Tuple[str, int, Union[ReadRange, bytes]], Tuple[str, bytes]]],
                 name: str = "", limits: Optional[Limits] = None, name_encodings: Sequence[str] = (),
                 guess_names: bool = True):
        super().__init__(name, name_encodings, guess_names)
        self.limits = limits or Limits()
        self._entries = []
        for item in files:
            if len(item) == 2:
                path, read = item[0], item[1]  # type: ignore[misc]
                size = -1
            else:
                path, size, read = item[0], int(item[1]), item[2]  # type: ignore[misc]
            if isinstance(read, (bytes, bytearray, memoryview)):
                blob = bytes(read)
                size = len(blob)
                read = (lambda b: (lambda start, end: b[start:end]))(blob)
            clean = _clean_source_path(str(path))
            if clean is None:
                continue
            if len(self._entries) >= self.limits.max_members:
                raise BudgetError(f"more than {self.limits.max_members} files were given; at most "
                                  f"{self.limits.max_members} are read")
            self._entries.append(Entry(clean, max(size, 0), self, read))
            self.size += max(size, 0)

    def entries(self) -> List[Entry]:
        return self._entries

    def _range(self, entry: Entry, start: int, end: int) -> bytes:
        try:
            data = _as_bytes(entry.ref(start, end))
        except Exception as exc:  # noqa: BLE001 - OSError, a browser's NotReadableError, ...
            raise _ItemFailure("unreadable", f"could not be read ({_describe(exc)})") from exc
        if len(data) != end - start:
            raise _ItemFailure("unreadable", f"could not be read (got {len(data)} of {end - start} bytes; "
                                             "the file changed or is not available)")
        return data

    def read(self, entry: Entry, limit: Optional[int] = None) -> bytes:
        end = entry.size if limit is None else min(entry.size, limit)
        return self._range(entry, 0, end) if end > 0 else b""

    def chunks(self, entry: Entry, size: int = 4 * MB) -> Iterator[bytes]:
        for start in range(0, entry.size, size):
            yield self._range(entry, start, min(start + size, entry.size))

    def fileobj(self, entry: Entry) -> Optional[BinaryIO]:
        return RangeFile(entry.size, lambda start, end: self._range(entry, start, end))  # type: ignore[return-value]


class DirectorySource(Source):
    """A directory on disk.  ``recursive=False`` takes the top-level files and the top-level
    folders that are one note (package folders); ``exclude`` lists paths never read (the
    output of the same run).

    The entries' paths are the names as Python reads them from the file system: on Linux and
    other POSIX systems a name that is not UTF-8 (a ZIP made by Windows Explorer and unpacked
    by Info-ZIP ``unzip`` keeps its DOS code page bytes) holds surrogate escapes
    (``os.fsdecode``).  They stay so, as the file system's own names (the output of a run
    into folders keeps them), and :meth:`text` reads them as text for a ZIP archive, a
    note's title or a message: the bytes of all such names are read in one code page, chosen
    as for a ZIP archive's names (:func:`guess_name_encoding`, ``name_encodings`` first in a
    tie, and with ``guess_names`` off the first of them); ``names_read_as`` names it."""

    def __init__(self, root: Union[str, Path], recursive: bool = True, exclude: Sequence[Union[str, Path]] = (),
                 limits: Optional[Limits] = None, name_encodings: Sequence[str] = (), guess_names: bool = True):
        self.root = Path(root)
        super().__init__(self.root.resolve().name or str(self.root), name_encodings, guess_names)
        self.limits = limits or Limits()
        excluded = {os.path.normcase(os.path.realpath(p)) for p in exclude}
        self._entries = []
        top = self.root
        for dirpath, dirnames, filenames in os.walk(top):
            here = Path(dirpath)
            dirnames[:] = sorted(d for d in dirnames
                                 if os.path.normcase(os.path.realpath(here / d)) not in excluded)
            if not recursive and here == top:
                keep = []
                for d in dirnames:
                    try:
                        children = os.listdir(here / d)
                    except OSError:
                        continue
                    files = {c for c in children if (here / d / c).is_file()}
                    subdirs = {c for c in children if (here / d / c).is_dir()}
                    if _package_kind(d, files, subdirs) is not None:
                        keep.append(d)
                dirnames[:] = keep
            for fname in sorted(filenames):
                path = here / fname
                if os.path.normcase(os.path.realpath(path)) in excluded:
                    continue
                try:
                    st = path.stat()
                except OSError:
                    continue
                if not path.is_file():
                    continue
                rel = path.relative_to(top).as_posix()
                self._entries.append(Entry(rel, int(st.st_size), self, path))
                self.size += int(st.st_size)
                if len(self._entries) > self.limits.max_members:
                    raise BudgetError(f"the folder holds more than {self.limits.max_members} files; at most "
                                      f"{self.limits.max_members} are read")
        self._texts: Dict[str, str] = {}
        self.names_read_as: Tuple[str, ...] = ()
        names = {part for entry in self._entries if _SURROGATES.search(entry.path)
                 for part in entry.path.split("/") if _SURROGATES.search(part)}
        if _SURROGATES.search(self.name):
            names.add(self.name)
        raws: Dict[str, bytes] = {}
        for name in sorted(names):
            raw = _fs_bytes(name)
            if raw is not None:
                raws[name] = raw
        if raws:
            self._texts, self.names_read_as = _decode_names(raws, self.name_encodings, self.guess_names)

    def entries(self) -> List[Entry]:
        return self._entries

    def text(self, path: str) -> str:
        if not _SURROGATES.search(path):
            return path
        return "/".join(self._part_text(part) for part in path.split("/"))

    def _part_text(self, part: str) -> str:
        if not _SURROGATES.search(part):
            return part
        text = self._texts.get(part)
        if text is None:
            # a name made from an entry's (the folder of a nested archive): the same code page
            raw = _fs_bytes(part)
            text = _replace_surrogates(part) if raw is None or not self.names_read_as else \
                raw.decode(self.names_read_as[0], "replace")
        return text

    def read(self, entry: Entry, limit: Optional[int] = None) -> bytes:
        try:
            with open(entry.ref, "rb") as fh:
                return fh.read() if limit is None else fh.read(limit)
        except OSError as exc:
            raise _ItemFailure("unreadable", f"could not be read ({_describe(exc)})") from exc

    def chunks(self, entry: Entry, size: int = 4 * MB) -> Iterator[bytes]:
        try:
            with open(entry.ref, "rb") as fh:
                while True:
                    chunk = fh.read(size)
                    if not chunk:
                        return
                    yield chunk
        except OSError as exc:
            raise _ItemFailure("unreadable", f"could not be read ({_describe(exc)})") from exc

    def fileobj(self, entry: Entry) -> Optional[BinaryIO]:
        try:
            return open(entry.ref, "rb")
        except OSError:
            return None


def _ratio_failure(entry: Entry, what: str, limits: Limits) -> Optional[str]:
    """Why an archive member is refused as a probable ZIP bomb, or ``None``."""
    if entry.packed < 0 or entry.size <= RATIO_FLOOR or entry.size <= max(entry.packed, 1) * limits.max_ratio:
        return None
    return f"{what} would unpack {entry.size // max(entry.packed, 1)} times larger than it is stored (a ZIP bomb?)"


def _describe(exc: BaseException) -> str:
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
    return f"{exc.__class__.__name__}: {text}" if text else exc.__class__.__name__


# --------------------------------------------------------------------------- packages

def zip_package(members: Iterable[Tuple[str, int, Callable[[], bytes]]], max_bytes: int) -> bytes:
    """A deterministic stored ZIP of ``(arcname, size, read)`` members, as the readers take a
    package folder; :class:`PackageTooLarge` once the sizes add up to more than ``max_bytes``
    (checked before each member is read)."""
    buf = io.BytesIO()
    total = 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        for arcname, size, read in members:
            total += max(int(size), 0)
            if total > max_bytes:
                raise PackageTooLarge(f"the package is larger than {max_bytes // MB} MB")
            info = zipfile.ZipInfo(arcname, date_time=(1980, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            info.create_system = 3
            zf.writestr(info, read())
    return buf.getvalue()


@dataclass(frozen=True)
class _Kind:
    """A folder that is one note.  ``keep_folder``: the zipped members keep the folder's name
    in front (the readers take that layout and name the note after the folder)."""

    format: str
    keep_folder: bool


_CNOTE_MEMBERS = {"note without pdf.cnote", "basenote.cdat", "manifest.cnm"}
_CPAGE_RE = re.compile(r"^\d{1,9}\.cpage$", re.I)


ONENOTE_RECYCLE_BIN = "onenote_recyclebin"  # a notebook's recycle bin folder (lower case)


def _package_kind(name: str, files: Iterable[str], subdirs: Iterable[str]) -> Optional[_Kind]:
    """The kind of package folder ``name`` (holding the files and sub-folders named) is, if any.

    A OneNote notebook folder holds its ``.onetoc2`` table of contents, or -- when a tool that
    leaves out hidden files dropped the TOC (it is often the dotfile ``.onetoc2``) -- its
    ``.one`` sections next to the ``OneNote_RecycleBin`` folder every notebook has.  The
    recycle bin itself (it holds a ``.onetoc2`` of its own) is never a package: it belongs to
    its notebook, whose reader leaves the deleted pages out."""
    if name.lower() == ONENOTE_RECYCLE_BIN:
        return None
    files = set(files)
    subdirs = set(subdirs)
    lower = {f.lower() for f in files}
    if name.lower().endswith(".cnote") or files & _CNOTE_MEMBERS or any(_CPAGE_RE.match(f) for f in files):
        return _Kind("collanote", True)
    if "note.note" in files and ("pageIdInfo.dat" in files or "end_tag.bin" in files):
        return _Kind("samsungnotes", True)
    if any(f.endswith(".onetoc2") for f in lower):
        return _Kind("onenote", True)
    if any(f.endswith(".one") for f in lower) and any(d.lower() == ONENOTE_RECYCLE_BIN for d in subdirs):
        return _Kind("onenote", True)
    if "schema.pb" in files or "index.notes.pb" in files:
        return _Kind("goodnotes", False)
    if "Session.plist" in files:
        return _Kind("notability", True)
    if ("pages.index" in files and "info" in files) or "documents.list" in files:
        return _Kind("flexcil", False)
    if "rel.json" in files and ("index.bdom" in files or "pages" in subdirs):
        return _Kind("nebo", False)
    if "content.xml" in files and ("mimetype" in files or "META-INF" in subdirs):
        return _Kind("xournalpp", False)
    for f in files:
        if f.endswith(".content") and (f[:-8] + ".metadata" in files or f[:-8] in subdirs):
            return _Kind("remarkable", False)
    if "noteastic.db" in lower:
        return _Kind("noteastic", False)
    return None


# --------------------------------------------------------------------------- planning

_EXTENSION_FORMATS: Dict[str, str] = {}
for _fmt in _formats.FORMATS.values():
    for _ext in _fmt.input_extensions:
        _EXTENSION_FORMATS.setdefault(_ext, _fmt.id)
del _fmt, _ext

# Extensions shared with common files that are not notes: the content must confirm the format.
_CONFIRM_BY_CONTENT = {".svg", ".rm"}
# Extensions whose files are never notes: skipped without reading a byte.
_NOT_NOTES = {
    ".jpg", ".jpeg", ".png", ".gif", ".heic", ".heif", ".webp", ".bmp", ".tif", ".tiff", ".ico", ".psd", ".ai",
    ".eps", ".raw", ".dng", ".cr2", ".nef", ".txt", ".md", ".rtf", ".doc", ".docx", ".xls", ".xlsx", ".ppt",
    ".pptx", ".odt", ".ods", ".odp", ".pages", ".numbers", ".key", ".csv", ".tsv", ".html", ".htm", ".xml",
    ".css", ".js", ".py", ".c", ".h", ".java", ".mp3", ".m4a", ".wav", ".aac", ".flac", ".ogg", ".opus",
    ".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm", ".7z", ".rar", ".tar", ".gz", ".tgz", ".bz2", ".xz",
    ".zst", ".exe", ".dll", ".msi", ".dmg", ".pkg", ".iso", ".apk", ".ipa", ".jar", ".ttf", ".otf", ".woff",
    ".woff2", ".epub", ".mobi", ".db", ".sqlite", ".lnk", ".url", ".ini", ".log", ".plist", ".onetoc2",
    ".ntb", ".mscz", ".bak", ".tmp", ".part", ".crdownload",
}


@dataclass
class Item:
    """One note of a plan.

    ``kind``: ``"file"`` (one file), ``"package"`` (a folder that is one note, zipped before
    reading), ``"zip"`` (a nested ZIP that is one note) or ``"archive"`` (the input archive
    itself is the note).  ``format``: the format the planner expects (extension, package
    layout or content sniff; the converter decides from the content).  ``action``:
    ``"convert"`` or ``"copy"`` (already in the target format).  ``output``: the planned
    path in the output (sanitised, unique).
    """

    path: str
    kind: str
    format: str
    action: str
    size: int
    entries: List[Entry] = field(repr=False, default_factory=list)
    folder: str = ""  # package: the folder inside its source ("" = the source's root)
    keep_folder: bool = False
    filename: str = ""  # the name the converter sees (file name, folder name, archive name)
    output: str = ""
    source: Optional[Source] = field(default=None, repr=False)

    def to_dict(self) -> Dict[str, Any]:
        return {"path": self.path, "kind": self.kind, "format": self.format,
                "formatName": _formats.get(self.format).name, "action": self.action, "size": self.size,
                "output": self.output}


@dataclass
class Plan:
    """What a batch will do: the items in conversion order and what was left out."""

    source: Source
    target: Optional[str]
    include_pdf: bool
    items: List[Item] = field(default_factory=list)
    skipped: Dict[str, int] = field(default_factory=dict)  # unrelated files by extension ("" = none)
    pdf_skipped: int = 0  # PDF files left out because include_pdf is off
    ignored: int = 0  # system files (__MACOSX, .DS_Store, a OneNote recycle bin on its own, ...)
    notes: List[str] = field(default_factory=list)  # budget and planning messages
    truncated: int = 0  # items left out by Limits.max_items
    present: int = 0  # in place: notes already in the target format, left as they are
    existing: int = 0  # in place: notes not converted because a file has their output name
    names: _Names = field(default_factory=_Names, repr=False)
    nested: List[NestedZip] = field(default_factory=list, repr=False)
    raw_names: bool = False  # output paths keep the file system's own names (see plan_batch)

    def named(self, path: str) -> str:
        """A path of the source (or a part of one) as output paths are made of it: the file
        system's own name with ``raw_names``, else text (:meth:`Source.text`)."""
        return path if self.raw_names else self.source.text(path)

    @property
    def skipped_files(self) -> int:
        return sum(self.skipped.values())

    def folders(self) -> int:
        """Distinct folders holding at least one item (the top level counts as one)."""
        return len({posixpath.dirname(item.path) for item in self.items})

    def to_dict(self) -> Dict[str, Any]:
        """The JSON-able summary shown before converting (see ``docs/design.md`` section 10)."""
        counts: Dict[str, int] = {}
        for item in self.items:
            counts[item.format] = counts.get(item.format, 0) + 1
        return {
            "source": self.source.name,
            "sourceKind": self.source.kind,
            "target": self.target,
            "includePdf": self.include_pdf,
            "items": [item.to_dict() for item in self.items],
            "itemCount": len(self.items),
            "counts": counts,
            "formats": {fid: _formats.get(fid).name for fid in counts},
            "actions": {"convert": sum(i.action == "convert" for i in self.items),
                        "copy": sum(i.action == "copy" for i in self.items)},
            "folders": self.folders(),
            "totalBytes": sum(item.size for item in self.items),
            "skipped": dict(sorted(self.skipped.items())),
            "skippedFiles": self.skipped_files,
            "pdfSkipped": self.pdf_skipped,
            "ignored": self.ignored,
            "truncated": self.truncated,
            "present": self.present,
            "existing": self.existing,
            "notes": list(self.notes),
        }

    def close(self) -> None:
        """Release the nested archives the plan opened (planning releases each one when it is
        done with it; converting opens them again one at a time)."""
        for source in self.nested:
            source.release()
        self.nested.clear()


def _extension(path: str) -> str:
    return posixpath.splitext(posixpath.basename(path))[1].lower()


def _sniff_head(head: bytes) -> Optional[str]:
    """The format whose content sniffer claims ``head`` (a file's first bytes), else ``None``.
    ZIP-based files are not sniffed here (their member names would be needed)."""
    if head.startswith(b"PK"):
        return None
    for fmt in _formats.readable():
        try:
            if fmt.sniff(head, None):
                return fmt.id
        except Exception:  # noqa: BLE001 - a sniffer must never break the others
            continue
    return None


def _claimed_by(head: bytes, names: List[str]) -> Optional[str]:
    """The first format whose sniffer claims a ZIP with these member names."""
    for fmt in _formats.readable():
        try:
            if fmt.sniff(head, names):
                return fmt.id
        except Exception:  # noqa: BLE001
            continue
    return None


class _Folder:
    """One folder of the tree :meth:`_Planner.scan` builds from the member paths (a trie of
    path components: no folder path is spelled out as a string, however deep it is)."""

    __slots__ = ("name", "parent", "dirs", "files", "kind", "owner", "recycle_bin")

    def __init__(self, name: str, parent: Optional["_Folder"]):
        self.name = name
        self.parent = parent
        self.dirs: Optional[Dict[str, "_Folder"]] = None
        self.files: Optional[Set[str]] = None
        self.kind: Optional[_Kind] = None  # a package folder: the note it is
        self.owner: Any = _UNKNOWN  # the package it lies in (None: none; _IGNORED: a lone recycle bin)
        self.recycle_bin = parent is not None and name.lower() == ONENOTE_RECYCLE_BIN

    def path(self) -> str:
        names: List[str] = []
        node: Optional[_Folder] = self
        while node is not None and node.parent is not None:
            names.append(node.name)
            node = node.parent
        return "/".join(reversed(names))


_UNKNOWN = object()
_IGNORED = object()


def _owner(node: _Folder) -> Any:
    """The package folder ``node`` lies in (itself included), ``None``, or ``_IGNORED`` for a
    OneNote recycle bin that no notebook folder holds (its pages were deleted)."""
    chain: List[_Folder] = []
    current: Optional[_Folder] = node
    owner: Any = None
    while current is not None:
        if current.owner is not _UNKNOWN:
            owner = current.owner
            break
        if current.kind is not None:
            owner = current
            break
        chain.append(current)
        current = current.parent
    for folder in reversed(chain):  # outermost first
        if owner is None and folder.recycle_bin:
            owner = _IGNORED
        folder.owner = owner
    return node.owner if node.kind is None else node


class _Planner:
    """Groups a source's files into items (see the module docstring).

    ``names_only``: plan from the member names alone (classification): no head reads, nested
    ZIPs count as one item each, PDFs and extensions that need the content to confirm them
    are not items.  ``copy_target``: files already in the target format become copies.
    ``in_place``: the output goes next to the inputs (``gnnote batch DIR -r``): files already
    in the target format are left out (counted in ``present``), they already are where the
    output goes.
    """

    def __init__(self, target: Optional[str], include_pdf: bool, limits: Limits, names_only: bool = False,
                 copy_target: bool = True, recursive: bool = True, in_place: bool = False):
        self.target = target
        self.include_pdf = include_pdf
        self.limits = limits
        self.names_only = names_only
        self.copy_target = copy_target and not in_place
        self.in_place = in_place
        self.recursive = recursive
        self.sniffs = 0
        self.unsniffed = 0  # files not looked into because max_sniffs was reached
        self.too_long = 0
        self.too_deep = 0  # files in more than max_folder_depth folders
        self.folders = 0  # distinct folders seen (all sources together)
        self.no_folder = 0  # files left out because max_folders was reached
        self.listed = 0  # files the input and the nested archives opened list together
        self.present = 0
        self.items: List[Item] = []
        self.skipped: Dict[str, int] = {}
        self.pdf_skipped = 0
        self.ignored = 0
        self.notes: List[str] = []
        self.nested: List[NestedZip] = []
        self.opened: Dict[Tuple[int, int], str] = {}  # (parent, local header offset) -> nested path
        self.budget = ByteBudget(_total_bytes(limits, None))

    # -- helpers ----------------------------------------------------------------
    def _skip(self, path: str) -> None:
        ext = _extension(path)
        self.skipped[ext] = self.skipped.get(ext, 0) + 1

    def _action(self, fmt: str) -> str:
        return "copy" if self.copy_target and self.target is not None and fmt == self.target else "convert"

    def _add(self, source: Source, path: str, kind: str, fmt: str, entries: List[Entry], filename: str,
             folder: str = "", keep_folder: bool = False) -> None:
        if self.in_place and self.target is not None and fmt == self.target:
            self.present += 1
            return
        action = self._action(fmt)
        if kind in ("package", "archive") and action == "copy" and not _formats.get(fmt).writable:
            action = "convert"
        self.items.append(Item(path=path, kind=kind, format=fmt, action=action,
                               size=sum(e.size for e in entries) if entries else source.size,
                               entries=entries, folder=folder, keep_folder=keep_folder, filename=filename,
                               source=source))

    # -- the tree of one source -------------------------------------------------
    def _tree(self, source: Source) -> Tuple[_Folder, List[Tuple[Entry, _Folder]]]:
        """The folder tree of ``source`` and its files (junk, overlong and over-budget paths
        left out and counted)."""
        root = _Folder("", None)
        files: List[Tuple[Entry, _Folder]] = []
        max_depth = self.limits.max_folder_depth
        for entry in source.entries():
            if _is_junk(entry.path):
                self.ignored += 1
                continue
            if len(entry.path) > self.limits.max_path:
                self.too_long += 1
                continue
            parts = entry.path.split("/")
            if len(parts) - 1 > max_depth:
                self.too_deep += 1
                continue
            node = root
            for part in parts[:-1]:
                dirs = node.dirs
                if dirs is None:
                    dirs = node.dirs = {}
                child = dirs.get(part)
                if child is None:
                    if self.folders >= self.limits.max_folders:
                        break
                    self.folders += 1
                    child = dirs[part] = _Folder(part, node)
                node = child
            else:
                if node.files is None:
                    node.files = set()
                node.files.add(parts[-1])
                files.append((entry, node))
                continue
            self.no_folder += 1
        return root, files

    def scan(self, source: Source, prefix: str = "", depth: int = 0) -> None:
        root, files = self._tree(source)
        # package folders, outermost first: a folder inside a package is part of it
        stack = [root]
        while stack:
            node = stack.pop()
            if node.recycle_bin:
                continue  # never a package; it belongs to the notebook folder around it, if any
            kind = _package_kind(node.name, node.files or (), node.dirs or ())
            if kind is not None:
                node.kind = kind
            elif node.dirs:
                stack.extend(node.dirs.values())
        members: Dict[int, Tuple[_Folder, List[Entry]]] = {}
        loose: List[Entry] = []
        for entry, node in files:
            owner = _owner(node)
            if owner is None:
                loose.append(entry)
            elif owner is _IGNORED:
                self.ignored += 1
            else:
                members.setdefault(id(owner), (owner, []))[1].append(entry)
        packages = sorted(((owner.path(), owner, entries) for owner, entries in members.values()),
                          key=lambda t: t[0])
        for folder, owner, entries in packages:
            kind = owner.kind
            if not self.recursive and "/" in folder:
                continue
            if folder == "":
                name = source.name or "note"
                if isinstance(source, ZipSource) and not self.names_only:
                    self._add(source, prefix + name, "archive", kind.format, [], name)
                    continue
                self._add(source, prefix + name, "package", kind.format, sorted(entries, key=_path_key),
                          name, folder, kind.keep_folder)
                continue
            self._add(source, prefix + folder, "package", kind.format, sorted(entries, key=_path_key),
                      owner.name, folder, kind.keep_folder)
        del root, files, members, packages
        for entry in loose:
            if not self.recursive and "/" in entry.path:
                continue
            self._file(source, entry, prefix, depth)

    def _file(self, source: Source, entry: Entry, prefix: str, depth: int) -> None:
        path = prefix + entry.path
        base = posixpath.basename(entry.path)
        ext = _extension(entry.path)
        if ext == ".zip":
            self._nested_zip(source, entry, prefix, depth)
            return
        fmt = _EXTENSION_FORMATS.get(ext)
        if fmt is not None and ext in _CONFIRM_BY_CONTENT:
            if self.names_only or not self._confirm(source, entry, fmt):
                self._skip(path)
                return
        if fmt is None and not self.names_only and ext not in _NOT_NOTES:
            fmt = self._sniff(source, entry)
        if fmt is None:
            self._skip(path)
            return
        if fmt == "pdf" and not self.include_pdf:
            self.pdf_skipped += 1
            self._skip(path)
            return
        self._add(source, path, "file", fmt, [entry], base)

    def _head(self, source: Source, entry: Entry) -> Optional[bytes]:
        if self.sniffs >= self.limits.max_sniffs:
            self.unsniffed += 1
            return None
        self.sniffs += 1
        try:
            return source.read(entry, SNIFF_BYTES)
        except _ItemFailure:
            return None

    def _confirm(self, source: Source, entry: Entry, fmt: str) -> bool:
        head = self._head(source, entry)
        if head is None:
            return False
        try:
            return bool(_formats.get(fmt).sniff(head, None))
        except Exception:  # noqa: BLE001
            return False

    def _sniff(self, source: Source, entry: Entry) -> Optional[str]:
        head = self._head(source, entry)
        return None if head is None else _sniff_head(head)

    def _nested_zip(self, source: Source, entry: Entry, prefix: str, depth: int) -> None:
        """A ``.zip`` inside the input: one item when it is a single note (also one level
        deeper than archives are expanded), else expanded as the folder of its name."""
        path = prefix + entry.path
        base = posixpath.basename(entry.path)
        if self.names_only:
            self.items.append(Item(path=path, kind="zip", format="", action="convert", size=entry.size))
            return
        nested = self._open_nested(source, entry, path, prefix + entry.path[:-4] + "/")
        if nested is None:
            self._skip(path)
            return
        self.listed += nested.listed  # every archive opened counts, expanded or not
        try:
            fmt = _single_note(nested, self.limits)
            if fmt is not None:
                self._add(source, path, "zip", fmt, [entry], base)
                return
            if not self.recursive:  # an archive of notes inside a folder taken without its sub-folders
                self._skip(path)
                return
            if depth >= self.limits.max_depth:
                self.notes.append(f"{path}: ZIP archives nested more than {self.limits.max_depth} levels deep "
                                  "are not opened")
                self._skip(path)
                return
            self.nested.append(nested)
            self.scan(nested, nested.prefix, depth + 1)
        finally:
            nested.release()  # opened again, one at a time, when its notes are converted

    def _open_nested(self, source: Source, entry: Entry, path: str, prefix: str) -> Optional[NestedZip]:
        key = _offset_key(source, entry)
        if key is not None:
            other = self.opened.get(key)
            if other is not None:
                # the same stored bytes listed under several names: opened once
                self.notes.append(f"{path}: not opened, it is the same data as {other}")
                return None
        left = self.limits.max_members - self.listed
        if left <= 0:
            self.notes.append(f"{path}: not opened, the input and the archives inside it list more than "
                              f"{self.limits.max_members} files in all")
            return None
        limit = self.limits.max_nested_bytes

        def check() -> None:  # before a compressed archive is inflated into a temporary file
            # the archives around it that were inflated are open too: they count with it
            held = 0
            parent = source
            while isinstance(parent, NestedZip):
                held += parent.entry.size if parent.inflated else 0
                parent = parent.parent
            if limit is not None and entry.size + held > limit:
                raise BudgetError(f"the ZIP archive is {_mb(entry.size)} MB unpacked; archives inside the input are "
                                  f"opened up to {_mb(limit)} MB here (gnnote batch on a computer opens larger ones)")
            bomb = _ratio_failure(entry, "it", self.limits)
            if bomb is not None:
                raise BudgetError(f"not opened, {bomb}")
            if not self.budget.take(entry.size):
                raise BudgetError(f"not opened, the input unpacks to more than the "
                                  f"{_budget_text(self.limits, source)} allowed in all")

        try:
            nested = NestedZip(source, entry, prefix, replace(self.limits, max_members=left), check)
        except _TooManyMembers as exc:
            if left >= self.limits.max_members:
                self.notes.append(f"{path}: {exc}")
            else:  # the files listed before it count too
                self.notes.append(f"{path}: not opened, the input and the archives inside it list more than "
                                  f"{self.limits.max_members} files in all")
            return None
        except BatchError as exc:
            self.notes.append(f"{path}: {exc}")
            return None
        nested.limits = self.limits
        if key is not None:
            self.opened[key] = path
        return nested


def _offset_key(source: Source, entry: Entry) -> Optional[Tuple[int, int]]:
    """``(source, local header offset)`` of an archive member (to spot one stored ZIP listed
    under several names), ``None`` for a file."""
    info = entry.ref
    return (id(source), info.header_offset) if isinstance(info, zipfile.ZipInfo) else None


def _path_key(entry: Entry) -> Tuple[str, str]:
    return entry.path.casefold(), entry.path


def _order_key(item: Item) -> Tuple[str, ...]:
    """Items in path order, except that the notes of one nested archive stay together (each
    nested archive is then opened once while converting): a nested archive sorts as its
    folder (``Backup/`` for ``Backup.zip``), its notes after it by their paths."""
    groups: List[str] = []
    source = item.source
    while isinstance(source, NestedZip):
        groups.append(source.prefix.casefold())
        source = source.parent
    return (*reversed(groups), item.path.casefold(), item.path)


def _total_bytes(limits: Limits, source: Optional[Source]) -> int:
    """Bytes all archive members of a batch may inflate to (:attr:`Limits.max_total_bytes`)."""
    if limits.max_total_bytes is not None:
        return limits.max_total_bytes
    return max(MIN_TOTAL_BYTES, TOTAL_FACTOR * (source.size if source is not None else 0))


def _budget_text(limits: Limits, source: Source) -> str:
    return f"{_total_bytes(limits, source) // MB} MB"


def _single_note(source: ZipSource, limits: Limits) -> Optional[str]:
    """The format of a ZIP that is one note (a sniffer claims it and its member names make at
    most one item), else ``None``."""
    try:
        source.file.seek(0)  # type: ignore[union-attr]
        head = source.file.read(4096)  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        head = b"PK"
    fmt = _claimed_by(head, list(source.names))
    if fmt is None:
        return None
    planner = _Planner(None, False, limits, names_only=True)
    planner.scan(source)
    return fmt if len(planner.items) <= 1 else None


def classify_zip(file: Union[BinaryIO, bytes, bytearray, memoryview, str, os.PathLike],
                 name: Optional[str] = None, limits: Optional[Limits] = None) -> str:
    """``"note"`` when a ZIP is one note (convert it with the single-file path), ``"archive"``
    when it is an archive of notes (convert it as a batch).

    Reads the end of the file, the central directory and 4 KB at the start, nothing else.
    A ``name`` whose extension is a note format's own (``.goodnotes``, ``.flex``, ``.rmdoc``,
    ...) is a note without looking.  A file that is not a readable ZIP is a ``"note"``: the
    single-file path reports what is wrong with it.  An archive over a budget (too many
    files) is an ``"archive"``: the batch reports the budget.
    """
    if isinstance(file, (str, os.PathLike)):
        if name is None:
            name = os.path.basename(os.fspath(file))
        with open(file, "rb") as fh:
            return classify_zip(fh, name, limits)
    ext = _extension(name or "")
    if ext in _KNOWN_EXTENSIONS:
        return "note"
    try:
        source = ZipSource(file, name or "", limits)  # type: ignore[arg-type]
    except BudgetError:
        return "archive"
    except BatchError:
        return "note"
    try:
        return "note" if _single_note(source, source.limits) is not None else "archive"
    finally:
        source.close()


def plan_batch(source: Source, target: Optional[str] = None, include_pdf: bool = False,
               limits: Optional[Limits] = None, copy_target: bool = True, recursive: bool = True,
               in_place: bool = False, raw_names: bool = False) -> Plan:
    """Plan a batch over ``source`` (see the module docstring); call :meth:`Plan.close` when done.

    ``target`` is the output format id (``None``: every note goes to its own default target,
    nothing is copied).  Items are sorted by path (the notes of a nested archive together);
    output paths are claimed copies first (they keep their names), then conversions,
    ``gnnote-report.txt`` being reserved.

    ``in_place``: the outputs go next to the inputs (``source`` is the output folder too).
    Files already in the target format are left out (``Plan.present``), outputs never take
    the name of a file that is there (``name (2).ext``), and a note whose output name a file
    already has is not converted again (``Plan.existing``, with a note): a second run over
    the same folder changes nothing, and no file is ever overwritten.

    ``raw_names``: the outputs are files written to the file system a :class:`DirectorySource`
    reads (in place, always): a name there that is not UTF-8 is kept as it is, folders and
    the stem of a converted file's name alike, as ``gnnote batch DIR`` always kept it.
    Otherwise (a ZIP archive) such names are made text (:meth:`Source.text`), with a note.
    """
    raw_names = raw_names or in_place
    limits = limits or getattr(source, "limits", None) or Limits()
    if target is not None:
        fmt = _formats.get(target)
        if not fmt.writable:
            raise ValueError(f"{fmt.name} files cannot be written yet")
    planner = _Planner(target, include_pdf, limits, copy_target=copy_target, recursive=recursive,
                       in_place=in_place)
    planner.budget = ByteBudget(_total_bytes(limits, source))
    planner.listed = len(source.names) if isinstance(source, ZipSource) else len(source.entries())
    try:
        planner.scan(source)
    except BaseException:
        for nested in planner.nested:
            nested.release()
        raise
    items = sorted(planner.items, key=_order_key)
    plan = Plan(source=source, target=target, include_pdf=include_pdf, skipped=planner.skipped,
                pdf_skipped=planner.pdf_skipped, ignored=planner.ignored, notes=planner.notes,
                present=planner.present, nested=planner.nested, raw_names=raw_names)
    for archive in (source, *planner.nested):
        read_as = getattr(archive, "names_read_as", ())
        if not read_as:
            continue
        pages = " and ".join(codepage_label(e) for e in read_as)
        if isinstance(archive, DirectorySource):
            if not raw_names:  # kept as they are on disk otherwise
                plan.notes.append(f"{archive.name or 'the folder'}: file names that are not UTF-8 were read in "
                                  f"code page {pages}")
            continue
        label = archive.prefix[:-1] + archive.entry.path[-4:] if isinstance(archive, NestedZip) else archive.name
        plan.notes.append(f"{label or 'the archive'}: file names not marked as UTF-8 were read in code page {pages}")
    if planner.too_long:
        plan.notes.append(f"{planner.too_long} file(s) with paths longer than {limits.max_path} characters "
                          "were skipped")
    if planner.too_deep:
        plan.notes.append(f"{planner.too_deep} file(s) in more than {limits.max_folder_depth} levels of folders "
                          "were skipped")
    if planner.no_folder:
        plan.notes.append(f"{planner.no_folder} file(s) in folders beyond the first {limits.max_folders} were "
                          "skipped")
    if planner.unsniffed:
        plan.notes.append(f"{planner.unsniffed} file(s) without a note extension were not looked into (only the "
                          f"first {limits.max_sniffs} are)")
    if len(items) > limits.max_items:
        plan.truncated = len(items) - limits.max_items
        plan.notes.append(f"{plan.truncated} note(s) beyond the first {limits.max_items} were left out")
        items = items[:limits.max_items]
    existing = _Names()
    if in_place:
        # the folders that are there keep their names as they are on disk (see _Names)
        folders: Set[str] = set()
        for entry in source.entries():
            folder = posixpath.dirname(entry.path)
            while folder and folder not in folders:
                folders.add(folder)
                folder = posixpath.dirname(folder)
        plan.names = _Names(folders)
        existing = _Names(folders)
        for entry in source.entries():  # every file there, notes or not
            plan.names.reserve(entry.path)
            existing.reserve(entry.path)
    plan.names.claim(REPORT_NAME)
    for item in items:
        if item.action == "copy":
            item.output = plan.names.claim(_copy_path(item, plan.named))
    kept: List[Item] = []
    first_existing: Optional[Tuple[str, str]] = None
    for item in items:
        if item.action == "convert":
            natural = _convert_path(item, target or _formats.default_target(item.format), plan.named)
            if in_place and existing.taken(existing.output(natural)):
                plan.existing += 1
                first_existing = first_existing or (item.path, existing.output(natural))
                continue
            item.output = plan.names.claim(natural)
        kept.append(item)
    plan.items = kept
    if first_existing is not None:
        plan.notes.append(f"{plan.existing} note(s) were not converted: a file with the output name is already "
                          f"there (for example {first_existing[0]} -> {first_existing[1]}); nothing is "
                          "overwritten, delete or rename those files to convert the notes again")
    return plan


def _copy_path(item: Item, named: Callable[[str], str]) -> str:
    """The output path of a copy (``named``: :meth:`Plan.named`)."""
    if item.kind == "file":
        return named(item.path)
    return _convert_path(item, item.format, named)


def _convert_path(item: Item, target: str, named: Callable[[str], str]) -> str:
    """The output path of ``item`` converted to ``target``, before it is made unique: its
    folder and its name with the target's extension (``named``: :meth:`Plan.named`, applied
    to the input's names, so a name not UTF-8 is read as the input's own)."""
    return posixpath.join(named(posixpath.dirname(item.path)), _output_name(named(item.filename), target))


def inspect(source: Source, target: Optional[str] = None, include_pdf: bool = False,
            limits: Optional[Limits] = None, copy_target: bool = True, recursive: bool = True,
            in_place: bool = False) -> Dict[str, Any]:
    """The summary shown before converting, as JSON-able data (:meth:`Plan.to_dict`)."""
    plan = plan_batch(source, target, include_pdf, limits, copy_target, recursive, in_place)
    try:
        return plan.to_dict()
    finally:
        plan.close()


# --------------------------------------------------------------------------- writers

# Output extensions whose bytes are compressed already: stored, not deflated again.
_STORED_EXTENSIONS = {".goodnotes", ".note", ".sba", ".xopp", ".xoj", ".svgz", ".pdf", ".cnote", ".nebo", ".flx",
                      ".flex", ".rmdoc", ".sdocx", ".ntcbak", ".onepkg", ".zip", ".png", ".jpg", ".jpeg"}
# ZIP64 is used above these (zipfile's own conservative limits: some readers take the 32-bit
# fields as signed); the 32-bit / 16-bit fields then hold the 0xFFFFFFFF / 0xFFFF markers.
_ZIP64 = (1 << 31) - 1  # sizes and offsets above this get ZIP64 fields
_ZIP64_COUNT = 0xFFFF - 1  # member counts above this get the ZIP64 end record
_MARK32 = 0xFFFFFFFF
_MARK16 = 0xFFFF
_DOS_DATE = (0 << 9) | (1 << 5) | 1  # 1980-01-01
_DOS_TIME = 0


def _compressible(path: str) -> bool:
    return _extension(path) not in _STORED_EXTENSIONS


@dataclass
class _Member:
    name: bytes
    flags: int
    method: int
    crc: int
    csize: int
    usize: int
    offset: int


class _SourceFailed(Exception):
    def __init__(self, cause: BaseException):
        super().__init__(str(cause))
        self.cause = cause


class _PartialWrite(Exception):
    """A streamed member failed half-way; the member was closed so the ZIP stays valid."""

    def __init__(self, cause: BaseException):
        super().__init__(str(cause))
        self.cause = cause


class ZipStreamWriter:
    """A deterministic ZIP written forward-only to ``sink`` (anything with ``write()``).

    Members known in memory get exact local headers (no data descriptors); a member streamed
    from an archive keeps the CRC the archive declares; a member of unknown CRC is deflated
    with a data descriptor.  ZIP64 fields and the ZIP64 end record are written where sizes,
    offsets or the member count need them.  Timestamps are fixed (1980-01-01), permissions
    0644, names UTF-8.

    A write interrupted by an exception that is not an error of the sink (``KeyboardInterrupt``
    raised by a signal handler, perhaps after the sink took the bytes) leaves the position
    unknown: before anything more is written it is read again from a seekable sink
    (``tell()``), and with a sink that cannot tell, the writer refuses to go on
    (:class:`OutputError`) rather than write offsets that may be wrong.  The member being
    written then is not listed (its bytes are left unreferenced in the archive).
    """

    def __init__(self, sink: Any):
        self._sink = sink
        self._pos = 0
        self._members: List[_Member] = []
        self.closed = False
        self._start = self._tell()  # where the archive starts in a seekable sink
        self._lost = False  # an interrupted write left ``_pos`` unknown

    def _tell(self) -> Optional[int]:
        """The sink's position, or ``None`` when it cannot tell."""
        try:
            seekable = getattr(self._sink, "seekable", None)
            if callable(seekable) and seekable():
                return int(self._sink.tell())
        except Exception:  # noqa: BLE001 - a sink that cannot tell after all
            pass
        return None

    def _resync(self) -> None:
        """Read the position again after an interrupted write (see the class docstring)."""
        pos = self._tell()
        if pos is None or self._start is None or pos < self._start:
            raise OutputError("the output was interrupted while it was being written and cannot be completed")
        self._pos = pos - self._start
        self._lost = False

    def _write(self, data: bytes) -> None:
        if not data:
            return
        if self._lost:
            self._resync()
        size = len(data)
        self._lost = True  # until the sink is known to have taken all of it
        try:
            self._sink.write(data)
        except Exception as exc:  # noqa: BLE001 - a full disk, a JS callback that threw, ...
            raise OutputError(f"the output could not be written ({_describe(exc)})") from exc
        self._pos += size
        self._lost = False

    def _offset(self) -> int:
        """Where the next member starts."""
        if self._lost:
            self._resync()
        return self._pos

    @staticmethod
    def _encode(name: str) -> Tuple[bytes, int]:
        raw = _replace_surrogates(name).encode("utf-8")  # the plan made names text; never fail here
        return raw, (0x800 if not name.isascii() else 0)

    def _local(self, name: bytes, flags: int, method: int, crc: int, csize: int, usize: int,
               zip64: bool) -> None:
        extra = b""
        if zip64:
            extra = struct.pack("<HHQQ", 1, 16, usize, csize)
            csize_field = usize_field = _MARK32
        else:
            csize_field, usize_field = csize, usize
        version = 45 if zip64 else 20
        self._write(struct.pack("<IHHHHHIIIHH", 0x04034B50, version, flags, method, _DOS_TIME, _DOS_DATE, crc,
                                csize_field, usize_field, len(name), len(extra)) + name + extra)

    def add(self, path: str, data: bytes, compress: Optional[bool] = None) -> None:
        """Add ``data`` as ``path``; ``compress`` defaults to the extension rule (notes stored)."""
        name, flags = self._encode(path)
        data = bytes(data)
        crc = zlib.crc32(data) & 0xFFFFFFFF
        payload, method = data, 0
        if compress if compress is not None else _compressible(path):
            comp = zlib.compressobj(6, zlib.DEFLATED, -15)
            deflated = comp.compress(data) + comp.flush()
            if len(deflated) < len(data):
                payload, method = deflated, 8
        offset = self._offset()
        zip64 = len(data) > _ZIP64 or len(payload) > _ZIP64
        self._local(name, flags, method, crc, len(payload), len(data), zip64)
        self._write(payload)
        self._members.append(_Member(name, flags, method, crc, len(payload), len(data), offset))

    def add_stream(self, path: str, chunks: Iterable[bytes], size: Optional[int] = None,
                   crc: Optional[int] = None) -> None:
        """Add a member from ``chunks`` without holding it.  With ``size`` and ``crc`` (an
        archive member being copied) it is stored with exact headers; otherwise it is
        deflated with a data descriptor.  If ``chunks`` fails half-way the member is completed
        (padded with zeros to ``size`` when stored) and :class:`_PartialWrite` is raised."""
        name, flags = self._encode(path)
        offset = self._offset()
        source = iter(chunks)

        def pieces() -> Iterator[bytes]:
            # a failing source ends the member early; a failing sink (OutputError) is not caught
            while True:
                try:
                    yield next(source)
                except StopIteration:
                    return
                except Exception as exc:  # noqa: BLE001
                    raise _SourceFailed(exc) from exc

        if size is not None and crc is not None:
            zip64 = size > _ZIP64
            self._local(name, flags, 0, crc, size, size, zip64)
            written = 0
            try:
                for chunk in pieces():
                    chunk = chunk[:max(size - written, 0)]
                    self._write(chunk)
                    written += len(chunk)
            except _SourceFailed as exc:
                self._pad(size - written)
                self._members.append(_Member(name, flags, 0, crc, size, size, offset))
                raise _PartialWrite(exc.cause) from exc.cause
            self._members.append(_Member(name, flags, 0, crc, size, size, offset))
            if written < size:
                self._pad(size - written)
                raise _PartialWrite(OSError(f"the member ended after {written} of {size} bytes"))
            return
        flags |= 0x08
        self._local(name, flags, 8, 0, 0, 0, True)
        comp = zlib.compressobj(6, zlib.DEFLATED, -15)
        crc_acc = 0
        usize = csize = 0
        failure: Optional[BaseException] = None
        try:
            for chunk in pieces():
                crc_acc = zlib.crc32(chunk, crc_acc)
                usize += len(chunk)
                out = comp.compress(chunk)
                csize += len(out)
                self._write(out)
        except _SourceFailed as exc:
            failure = exc.cause
        out = comp.flush()
        csize += len(out)
        self._write(out)
        crc_acc &= 0xFFFFFFFF
        self._write(struct.pack("<IIQQ", 0x08074B50, crc_acc, csize, usize))
        self._members.append(_Member(name, flags, 8, crc_acc, csize, usize, offset))
        if failure is not None:
            raise _PartialWrite(failure) from failure

    def _pad(self, count: int) -> None:
        while count > 0:
            piece = min(count, MB)
            self._write(bytes(piece))
            count -= piece

    def close(self) -> None:
        """Write the central directory and the end records; flush the sink."""
        if self.closed:
            return
        if self._lost:
            self._resync()
        self.closed = True
        cd_start = self._pos
        for m in self._members:
            extra_fields: List[int] = []
            usize = m.usize
            csize = m.csize
            offset = m.offset
            if m.usize > _ZIP64:
                extra_fields.append(m.usize)
                usize = _MARK32
            if m.csize > _ZIP64:
                extra_fields.append(m.csize)
                csize = _MARK32
            if m.offset > _ZIP64:
                extra_fields.append(m.offset)
                offset = _MARK32
            # a member whose local header carries ZIP64 sizes (streamed) reports version 4.5
            local_zip64 = bool(m.flags & 0x08) or m.usize > _ZIP64 or m.csize > _ZIP64
            extra = struct.pack("<HH", 1, 8 * len(extra_fields)) + \
                struct.pack(f"<{len(extra_fields)}Q", *extra_fields) if extra_fields else b""
            version = 45 if (extra_fields or local_zip64) else 20
            self._write(struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, (3 << 8) | version, version, m.flags,
                                    m.method, _DOS_TIME, _DOS_DATE, m.crc, csize, usize, len(m.name), len(extra), 0,
                                    0, 0, 0o100644 << 16, offset) + m.name + extra)
        cd_size = self._pos - cd_start
        count = len(self._members)
        z64 = count > _ZIP64_COUNT or cd_size > _ZIP64 or cd_start > _ZIP64
        if z64:
            z64_pos = self._pos
            self._write(struct.pack("<IQHHIIQQQQ", 0x06064B50, 44, (3 << 8) | 45, 45, 0, 0, count, count,
                                    cd_size, cd_start))
            self._write(struct.pack("<IIQI", 0x07064B50, 0, z64_pos, 1))
        count16 = _MARK16 if count > _ZIP64_COUNT else count
        self._write(struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, count16, count16,
                                _MARK32 if cd_size > _ZIP64 else cd_size,
                                _MARK32 if cd_start > _ZIP64 else cd_start, 0))
        flush = getattr(self._sink, "flush", None)
        if callable(flush):
            flush()

    @property
    def bytes_written(self) -> int:
        return self._pos


class DirectoryWriter:
    """Writes the outputs as files under ``root`` (``gnnote batch -o OUTDIR``, or in place).

    Each output is written to a temporary file in its folder (``.gnnote-<random>.part``) and
    gets its name only when it is complete, so a write that fails or is interrupted half-way
    (a full disk, a file size limit, Ctrl-C) leaves nothing under the output's name.  An
    existing file is replaced, unless ``overwrite`` is off (in place: the folder holds the
    user's own files): then an output whose name is taken fails instead, and the name is
    given with a hard link, which never replaces a file (where the file system has no hard
    links, with a rename on Windows, where it never replaces a file either, and elsewhere by
    creating the file empty first; an interrupt removes it again).  A file listed in
    ``protect`` (the inputs of the run) is never replaced.

    Paths must resolve inside ``root``.  The leading folders of a path that are there under
    ``root`` are used as they are (in place: the inputs' own folders, see :class:`_Names`);
    the rest of the path is sanitised (:func:`safe_path`).
    """

    def __init__(self, root: Union[str, Path], overwrite: bool = True, protect: Iterable[Union[str, Path]] = ()):
        self.root = Path(root)
        self.overwrite = overwrite
        self.closed = False
        self._protect = list(protect)
        self._protected: Optional[Set[Tuple[Any, ...]]] = None

    def _target(self, path: str) -> Path:
        here = self.root
        parts = path.split("/")
        keep = 0
        while keep < len(parts) - 1 and _plain_component(parts[keep]) and (here / parts[keep]).is_dir():
            here = here / parts[keep]
            keep += 1
        target = here.joinpath(*safe_path("/".join(parts[keep:])).split("/"))
        root = self.root.resolve()
        resolved = target.resolve()
        if resolved != root and root not in resolved.parents:
            raise _ItemFailure("error", f"{path} would be written outside {self.root}")
        resolved.parent.mkdir(parents=True, exist_ok=True)
        return resolved

    def _is_input(self, target: Path) -> bool:
        """Whether ``target`` is one of the ``protect`` files (the same file, by any name)."""
        if not self._protect:
            return False
        try:
            st = os.stat(target)
        except OSError:
            return False
        if self._protected is None:
            self._protected = set()
            for path in self._protect:
                try:
                    self._protected.add(_file_identity(path, os.stat(path)))
                except OSError:
                    continue
        return _file_identity(target, st) in self._protected

    def _check(self, target: Path, path: str) -> None:
        if not os.path.lexists(target):
            return
        if not self.overwrite:
            raise OutputRefused("error", f"{path} is already there; it was not overwritten")
        if self._is_input(target):
            raise OutputRefused("error", f"{path} is one of the input files; it was not overwritten")

    @staticmethod
    def _temporary(folder: Path) -> Tuple[Path, BinaryIO]:
        for _ in range(100):
            tmp = folder / f".gnnote-{os.urandom(6).hex()}.part"
            try:
                return tmp, open(tmp, "xb")
            except FileExistsError:
                continue
        raise OSError(f"no temporary file name is free in {folder}")

    def _publish(self, tmp: Path, target: Path, path: str) -> None:
        """Give the complete temporary file ``tmp`` its name ``target``."""
        self._check(target, path)
        if self.overwrite:
            os.replace(tmp, target)
            return
        try:
            os.link(tmp, target)
        except FileExistsError as exc:
            raise OutputRefused("error", f"{path} is already there; it was not overwritten") from exc
        except OSError:
            self._publish_without_links(tmp, target, path)
            return
        _remove_file(tmp)

    @staticmethod
    def _publish_without_links(tmp: Path, target: Path, path: str) -> None:
        """No hard links here (FAT, exFAT, some network shares): move ``tmp`` to the free
        name ``target`` without ever replacing a file."""
        taken = f"{path} is already there; it was not overwritten"
        if _RENAME_KEEPS_FILES:
            try:
                os.rename(tmp, target)  # never replaces a file on Windows
            except FileExistsError as exc:
                raise OutputRefused("error", taken) from exc
            return
        # take the name with an empty file (O_EXCL), then move the output in its place; an
        # interrupt at any point removes the name again
        created = False
        try:
            try:
                fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
            except FileExistsError as exc:
                raise OutputRefused("error", taken) from exc
            created = True
            os.close(fd)
            os.replace(tmp, target)
        except _ItemFailure:
            raise
        except BaseException as exc:
            # an interrupt (not an error of os.open) may come right after os.open made the file
            if created or (not isinstance(exc, OSError) and _empty_file(target)):
                _remove_file(target)
            raise

    def _write(self, path: str, pieces: Iterable[bytes], size: Optional[int] = None) -> None:
        self._write_file(self._target(path), path, pieces, size)

    def put(self, target: Union[str, Path], data: bytes) -> None:
        """Write ``data`` as the file ``target``, a path the caller made (``gnnote batch DIR``:
        the output's name next to its input), used as it is: not sanitised, not resolved.
        Written like every output: under a temporary name in its folder, named when complete;
        a file there is replaced only with ``overwrite`` and never when it is one of the
        inputs (:class:`OutputRefused` instead), and a symbolic link there is replaced (or
        left alone), never written through."""
        target = Path(target)
        self._write_file(target, target.name, (data,))

    def _write_file(self, target: Path, path: str, pieces: Iterable[bytes], size: Optional[int] = None) -> None:
        self._check(target, path)  # before any work
        tmp, fh = self._temporary(target.parent)
        try:
            written = 0
            with fh:
                for piece in pieces:
                    fh.write(piece)
                    written += len(piece)
            if size is not None and written != size:
                raise _ItemFailure("unreadable", f"could not be read whole ({written} of {size} bytes)")
            self._publish(tmp, target, path)
        except BaseException:
            _remove_file(tmp)
            raise

    def add(self, path: str, data: bytes, compress: Optional[bool] = None) -> None:
        self._write(path, (data,))

    def add_stream(self, path: str, chunks: Iterable[bytes], size: Optional[int] = None,
                   crc: Optional[int] = None) -> None:
        """Write ``path`` from ``chunks``; with ``size``, an output of another size fails (the
        file changed or was cut short while it was read)."""
        self._write(path, chunks, size)

    def close(self) -> None:
        self.closed = True


def _plain_component(name: str) -> bool:
    """Whether ``name`` is one ordinary path component here (no separator, drive or ``..``)."""
    return (name not in ("", ".", "..") and os.sep not in name and not (os.altsep and os.altsep in name)
            and not os.path.splitdrive(name)[0])


def _file_identity(path: Union[str, Path], st: os.stat_result) -> Tuple[Any, ...]:
    """What tells a file apart: device and inode (by any name or link), else its real path
    (file systems that report no inode numbers)."""
    if st.st_ino:
        return (st.st_dev, st.st_ino)
    return ("path", os.path.normcase(os.path.realpath(path)))


_RENAME_KEEPS_FILES = os.name == "nt"  # os.rename fails (FileExistsError) rather than replace a file


def _empty_file(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and st.st_size == 0


def _remove_file(path: Path) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


# --------------------------------------------------------------------------- results

@dataclass
class ItemResult:
    """What happened to one item.  ``status``: ``converted``, ``copied``, ``failed`` or
    ``skipped`` (not processed: the batch was cancelled).  ``code`` says why an item failed:
    ``too_large`` (over :attr:`Limits.max_item_bytes` or out of memory), ``unreadable`` (the
    file or member could not be read), ``invalid`` (not a supported or a damaged note),
    ``budget`` (a ZIP-bomb guard), ``error`` (an unexpected error), ``cancelled``."""

    path: str
    kind: str
    format: Optional[str]
    status: str
    output: Optional[str] = None
    target: Optional[str] = None
    size: int = 0
    stats: Dict[str, int] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    error: Optional[str] = None
    code: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {"path": self.path, "kind": self.kind, "format": self.format,
                "formatName": _formats.get(self.format).name if self.format in _formats.FORMATS else None,
                "status": self.status, "output": self.output, "targetFormat": self.target, "size": self.size,
                "stats": dict(self.stats), "warnings": list(self.warnings), "error": self.error, "code": self.code}


@dataclass
class BatchResult:
    """The outcome of a batch: per-item records, what was skipped, and the report text."""

    source: str
    target: Optional[str]
    items: List[ItemResult]
    skipped: Dict[str, int]
    ignored: int
    notes: List[str]
    cancelled: bool
    report: str

    @property
    def totals(self) -> Dict[str, int]:
        count = {s: sum(r.status == s for r in self.items) for s in ("converted", "copied", "failed", "skipped")}
        return {"items": len(self.items), "converted": count["converted"], "copied": count["copied"],
                "failed": count["failed"], "notProcessed": count["skipped"], "skippedFiles": sum(self.skipped.values()),
                "ignored": self.ignored}

    def to_dict(self) -> Dict[str, Any]:
        return {"source": self.source, "target": self.target, "cancelled": self.cancelled, "totals": self.totals,
                "items": [r.to_dict() for r in self.items], "skipped": dict(sorted(self.skipped.items())),
                "notes": list(self.notes)}


def _stats_text(stats: Dict[str, int]) -> str:
    keys = ("pages", "strokes", "images", "texts", "pdfs")
    names = {"pdfs": "PDFs"}
    return ", ".join(f"{stats[k]} {names.get(k, k)}" for k in keys if k in stats)


def skipped_text(skipped: Dict[str, int]) -> str:
    """``4 .pdf, 2 .txt, 1 without an extension``: skipped files counted by extension."""
    parts = []
    for ext, n in sorted(skipped.items(), key=lambda kv: (-kv[1], kv[0])):
        parts.append(f"{n} {ext}" if ext else f"{n} without an extension")
    return ", ".join(parts)


def render_report(result: BatchResult, options: Optional[Options] = None, include_pdf: bool = False) -> str:
    """The text of ``gnnote-report.txt`` (English, one line per item, totals at the end;
    control and bidirectional characters of names shown as escapes, see :func:`display`)."""
    lines = [f"gnnote {__version__} batch conversion report", f"Source: {result.source or '(input)'}"]
    if result.target:
        fmt = _formats.get(result.target)
        lines.append(f"Target: {fmt.name} ({fmt.extension})")
    else:
        lines.append("Target: each app's default (GoodNotes and Notability swap, other apps go to Notability)")
    if options is not None:
        lines.append(f"Options: paper {options.paper}, pressure {'on' if options.pressure else 'off'}, "
                     f"simplify {options.simplify:g} pt, PDF ink {options.pdf_ink}")
    pdf = "converted" if include_pdf else "skipped (PDF exports usually sit next to their notes)"
    lines.append(f"PDF files: {pdf}")
    lines.append("")
    labels = {"converted": "converted", "copied": "copied", "failed": "FAILED", "skipped": "not done"}
    for r in result.items:
        label = f"{labels.get(r.status, r.status):<10}"
        if r.status == "converted":
            stats = _stats_text(r.stats)
            lines.append(f"{label} {r.path} -> {r.output}" + (f"  ({stats})" if stats else ""))
        elif r.status == "copied":
            lines.append(f"{label} {r.path} -> {r.output}" + ("  (already in the target format)"))
        elif r.status == "failed":
            lines.append(f"{label} {r.path}: {r.error}")
        else:
            lines.append(f"{label} {r.path}: {r.error or 'not converted'}")
        for w in r.warnings:
            lines.append(f"{'':<10}   warning: {w}")
    if not result.items:
        lines.append("No notes were found.")
    lines.append("")
    if result.skipped:
        lines.append(f"Skipped files that are not notes: {skipped_text(result.skipped)}")
    if result.ignored:
        lines.append(f"Ignored system files (__MACOSX, .DS_Store, ...): {result.ignored}")
    if result.notes:
        lines.append("Notes:")
        lines += [f"  - {n}" for n in result.notes]
    t = result.totals
    total = (f"Totals: {t['converted']} converted, {t['copied']} copied, {t['failed']} failed, "
             f"{t['skippedFiles']} files skipped")
    if result.cancelled:
        total += f"; cancelled with {t['notProcessed']} note(s) not done"
    lines.append(total)
    # names from the archive (and messages quoting them) cannot forge lines or carry escapes
    return "\n".join(display(line) for line in lines) + "\n"


# --------------------------------------------------------------------------- the job

Progress = Callable[[int, int, str, str], Any]


class BatchJob:
    """A batch converted one item per :meth:`step`; :meth:`finish` writes the report and closes
    the ZIP.

    ``source``: a :class:`Source` (or pass a ready ``plan``).  ``options``: the conversion
    options for every note (``title`` is ignored: each note keeps its own).  ``sink``: where
    the output ZIP goes (anything with ``write()``; non-seekable is fine), or give a
    ``writer`` (:class:`DirectoryWriter`).  ``progress(done, total, path, status)`` is called
    before an item (``converting`` / ``copying``) and after it (its final status).
    ``report``: write ``gnnote-report.txt`` into the output.  ``in_place``: the output is the
    source folder itself (see :func:`plan_batch`: files already in the target format are left
    alone, nothing there is overwritten; give a :class:`DirectoryWriter` with ``overwrite``
    off).  Outputs written by a :class:`DirectoryWriter` keep the names of a
    :class:`DirectorySource` that are not UTF-8 as they are on disk; a ZIP gets them as text
    (``raw_names`` of :func:`plan_batch`).

    The notes of a nested archive are converted together: the archive is opened again before
    its first note (a compressed one is inflated into a temporary file, counted against
    :attr:`Limits.max_total_bytes`) and released after its last, so at most one nested
    archive (with its parent) is open at a time.
    """

    def __init__(self, source: Optional[Source] = None, options: Optional[Options] = None, sink: Any = None,
                 include_pdf: bool = False, progress: Optional[Progress] = None, limits: Optional[Limits] = None,
                 writer: Any = None, plan: Optional[Plan] = None, report: bool = True, in_place: bool = False,
                 recursive: bool = True):
        options = replace(options or Options(), title=None)
        options.validate()
        self.options = options
        if plan is None:
            if source is None:
                raise ValueError("a source or a plan is needed")
            plan = plan_batch(source, options.target, include_pdf, limits, recursive=recursive, in_place=in_place,
                              raw_names=isinstance(writer, DirectoryWriter))
        self.plan = plan
        self.source = plan.source
        self.limits = limits or getattr(self.source, "limits", None) or Limits()
        if writer is None:
            if sink is None:
                raise ValueError("a sink or a writer is needed")
            writer = ZipStreamWriter(sink)
        self.writer = writer
        self.progress = progress
        self.report = report
        self.results: List[ItemResult] = []
        self._next = 0
        self._finished: Optional[BatchResult] = None
        self.budget = ByteBudget(_total_bytes(self.limits, self.source))
        self._open: List[NestedZip] = []  # the nested archives open now, outermost first

    @property
    def total(self) -> int:
        return len(self.plan.items)

    @property
    def done(self) -> int:
        return self._next

    def step(self) -> Optional[ItemResult]:
        """Convert (or copy) the next item and return its record; ``None`` when none is left."""
        if self._finished is not None or self._next >= len(self.plan.items):
            return None
        item = self.plan.items[self._next]
        if self.progress is not None:
            self.progress(self._next, self.total, item.path, "copying" if item.action == "copy" else "converting")
        try:
            self._use(item.source)
            record = self._process(item)
        except OutputError:
            raise  # the output is broken: no point in going on
        except _ItemFailure as exc:
            record = self._failed(item, exc.code, str(exc))
        except _PartialWrite as exc:
            record = self._failed(item, "unreadable", f"stopped half-way ({_describe(exc.cause)}); the output "
                                                      f"file {item.output} is incomplete")
        except MemoryError:
            record = self._failed(item, "too_large", "ran out of memory converting this note; convert it with "
                                                     "the command-line tool (gnnote convert)")
        except ValueError as exc:
            record = self._failed(item, "invalid", str(exc) or exc.__class__.__name__)
        except Exception as exc:  # noqa: BLE001 - a damaged note must not stop the batch
            record = self._failed(item, "error", f"could not be converted ({_describe(exc)})")
        self.results.append(record)
        self._next += 1
        if self.progress is not None:
            self.progress(self._next, self.total, item.path, record.status)
        return record

    def run(self, should_stop: Optional[Callable[[], bool]] = None) -> BatchResult:
        """Step until done (or until ``should_stop()`` says so) and finish."""
        cancelled = False
        while self._next < len(self.plan.items):
            if should_stop is not None and should_stop():
                cancelled = True
                break
            self.step()
        return self.finish(cancelled)

    def finish(self, cancelled: bool = False) -> BatchResult:
        """Record the items not done, write ``gnnote-report.txt``, close the output; idempotent."""
        if self._finished is not None:
            return self._finished
        cancelled = cancelled and self._next < len(self.plan.items)
        for item in self.plan.items[self._next:]:
            self.results.append(ItemResult(path=item.path, kind=item.kind, format=item.format, status="skipped",
                                           size=item.size, error="not converted: the batch was cancelled",
                                           code="cancelled"))
        self._next = len(self.plan.items)
        plan = self.plan
        result = BatchResult(source=plan.source.name, target=plan.target, items=self.results,
                             skipped=dict(plan.skipped), ignored=plan.ignored, notes=list(plan.notes),
                             cancelled=cancelled, report="")
        result.report = render_report(result, self.options, plan.include_pdf)
        self._use(None)
        try:
            if self.report:
                self.writer.add(REPORT_NAME, result.report.encode("utf-8"), True)
            self.writer.close()
        finally:
            self.plan.close()
        self._finished = result
        return result

    def close(self) -> None:
        """Release the plan's resources without writing anything more (after an error)."""
        for nested in self._open:
            nested.release()
        self._open = []
        self.plan.close()

    def _use(self, source: Optional[Source]) -> None:
        """Open the nested archives ``source`` lies in (outermost first) and release the
        others; ``None`` releases them all."""
        chain: List[NestedZip] = []
        while isinstance(source, NestedZip):
            chain.append(source)
            source = source.parent
        chain.reverse()
        for nested in reversed(self._open):
            if not any(nested is c for c in chain):
                nested.release()
        self._open = []
        for nested in chain:
            if not nested.is_open:
                nested.reopen(self._inflate_check(nested))
            self._open.append(nested)

    def _inflate_check(self, nested: NestedZip) -> Callable[[], None]:
        def check() -> None:
            if not self.budget.take(nested.entry.size):
                raise _ItemFailure("budget", f"the archive {nested.name} is not opened again: the input unpacks to "
                                             f"more than {_budget_text(self.limits, self.source)} in all")
        return check

    # -- one item -----------------------------------------------------------------
    def _failed(self, item: Item, code: str, message: str) -> ItemResult:
        return ItemResult(path=item.path, kind=item.kind, format=item.format or None, status="failed",
                          size=item.size, error=message, code=code)

    def _too_large(self, what: str, size: int) -> _ItemFailure:
        limit = self.limits.max_item_bytes
        return _ItemFailure("too_large", f"{what} is {_mb(size)} MB; notes up to {_mb(limit)} MB are converted "
                                         "here (convert it on its own with gnnote convert, which has no size "
                                         "limit)")

    def _check(self, entry: Entry, what: str) -> None:
        """Budgets before reading ``entry`` whole (``what`` names it in messages)."""
        if entry.size > self.limits.max_item_bytes:
            raise self._too_large(what, entry.size)
        self._check_archive(entry, what)

    def _check_archive(self, entry: Entry, what: str) -> None:
        """The ZIP-bomb guards for an archive member read whole or streamed."""
        bomb = _ratio_failure(entry, what, self.limits)
        if bomb is not None:
            raise _ItemFailure("budget", bomb + "; not read")
        if entry.packed >= 0 and not self.budget.take(entry.size):
            raise _ItemFailure("budget", "the archive unpacks to more than "
                                         f"{_budget_text(self.limits, self.source)} in all; the rest is not read")

    def _load(self, item: Item) -> bytes:
        """The bytes the converter reads for ``item`` (a package is zipped first)."""
        source = item.source or self.source
        if item.kind == "archive":
            if not isinstance(source, ZipSource):
                raise _ItemFailure("error", "not an archive")
            if source.size > self.limits.max_item_bytes:
                raise self._too_large("the note", source.size)
            return source.read_all()
        if item.kind == "package":
            if item.size > self.limits.max_item_bytes:
                raise self._too_large("the folder", item.size)
            prefix = item.folder + "/" if item.folder else ""
            head = (item.filename + "/") if item.keep_folder else ""
            text = self.plan.source.text  # member names are UTF-8

            def members() -> Iterator[Tuple[str, int, Callable[[], bytes]]]:
                for entry in item.entries:
                    self._check(entry, entry.path)
                    yield (text(head + entry.path[len(prefix):]), entry.size,
                           (lambda e: (lambda: source.read(e)))(entry))
            try:
                return zip_package(members(), self.limits.max_item_bytes)
            except PackageTooLarge as exc:
                raise _ItemFailure("too_large", str(exc)) from exc
        entry = item.entries[0]
        self._check(entry, "the file")
        data = source.read(entry)
        if len(data) != entry.size:
            raise _ItemFailure("unreadable", f"could not be read whole ({len(data)} of {entry.size} bytes)")
        return data

    def _process(self, item: Item) -> ItemResult:
        source = item.source or self.source
        if item.action == "copy" and item.kind == "file":
            return self._copy_file(item, source)
        data = self._load(item)
        planned_target = self.options.target or _formats.default_target(item.format)
        if item.action == "copy":
            self.writer.add(item.output, data)
            return ItemResult(path=item.path, kind=item.kind, format=item.format, status="copied",
                              output=item.output, target=item.format, size=item.size)
        filename = self.plan.source.text(item.filename)  # a title is text
        fmt = detect_format(filename, data)
        target = self.options.target or _formats.default_target(fmt)
        if fmt == target:
            # the content is already in the target format (whatever the extension said)
            output = self._rename(item, target)
            self.writer.add(output, data)
            return ItemResult(path=item.path, kind=item.kind, format=fmt, status="copied", output=output,
                              target=target, size=item.size)
        result = convert(data, filename, self.options)
        del data
        output = item.output
        if result.target_format != planned_target:
            output = self._rename(item, result.target_format)
        self.writer.add(output, result.data)
        return ItemResult(path=item.path, kind=item.kind, format=result.source_format, status="converted",
                          output=output, target=result.target_format, size=item.size, stats=dict(result.stats),
                          warnings=list(result.warnings))

    def _rename(self, item: Item, target: str) -> str:
        """Claim a new output path for ``item``, converted to ``target`` (its content turned
        out other than planned)."""
        self.plan.names.release(item.output)
        item.output = self.plan.names.claim(_convert_path(item, target, self.plan.named))
        return item.output

    def _copy_file(self, item: Item, source: Source) -> ItemResult:
        """Copy a file already in the target format.  One that fits :attr:`Limits.max_item_bytes`
        is read whole first (an archive member's CRC is checked before a byte is written);
        a larger one is streamed, opened before its header goes out."""
        entry = item.entries[0]
        copied = ItemResult(path=item.path, kind=item.kind, format=item.format, status="copied", output=item.output,
                            target=item.format, size=item.size)
        if entry.size <= self.limits.max_item_bytes:
            self._check(entry, "the file")
            data = source.read(entry)
            if len(data) != entry.size:
                raise _ItemFailure("unreadable", f"could not be read whole ({len(data)} of {entry.size} bytes)")
            self.writer.add(item.output, data)
            return copied
        self._check_archive(entry, "the file")
        crc = entry.crc
        if crc is None and isinstance(self.writer, ZipStreamWriter):
            # a plain file: a CRC pass first (many times faster than deflating), so the copy is
            # stored with exact headers like every other note
            crc = 0
            size = 0
            for chunk in source.chunks(entry):
                crc = zlib.crc32(chunk, crc)
                size += len(chunk)
            if size != entry.size:
                raise _ItemFailure("unreadable", f"could not be read whole ({size} of {entry.size} bytes)")
            crc &= 0xFFFFFFFF
            chunks: Iterator[bytes] = _same_crc(source.chunks(entry), crc)
        else:
            chunks = source.chunks(entry)
        first = next(chunks, b"")  # opens it: an encrypted or damaged file fails before anything is written
        stream = itertools.chain([first], chunks)
        if crc is None:
            self.writer.add_stream(item.output, stream, entry.size)
            return copied
        try:
            self.writer.add_stream(item.output, stream, entry.size, crc)
        except _PartialWrite as exc:
            if not (isinstance(exc.cause, _ItemFailure) and "CRC" in str(exc.cause)):
                raise
            copied.warnings.append("the file is damaged in the archive (bad CRC-32); it was copied as it is")
        return copied


def _same_crc(chunks: Iterable[bytes], crc: int) -> Iterator[bytes]:
    """``chunks``, failing at the end when their CRC-32 is not ``crc`` (the file changed
    between the CRC pass and the copy)."""
    got = 0
    for chunk in chunks:
        got = zlib.crc32(chunk, got)
        yield chunk
    if got & 0xFFFFFFFF != crc:
        raise _ItemFailure("unreadable", "the file changed while it was copied")


def _mb(size: int) -> int:
    return (size + MB - 1) // MB


def convert_batch(source: Source, options: Optional[Options] = None, sink: Any = None, include_pdf: bool = False,
                  progress: Optional[Progress] = None, should_stop: Optional[Callable[[], bool]] = None,
                  limits: Optional[Limits] = None, writer: Any = None, report: bool = True,
                  in_place: bool = False, recursive: bool = True) -> BatchResult:
    """Convert every note of ``source`` and write the output ZIP to ``sink`` (streamed).

    Returns the :class:`BatchResult` (per-item records, totals, the report text).  A failing
    note is recorded and the batch goes on; ``should_stop()`` is asked before each note and
    ends the batch early (the report says so; the output stays a valid ZIP).
    """
    job = BatchJob(source, options, sink, include_pdf=include_pdf, progress=progress, limits=limits,
                   writer=writer, report=report, in_place=in_place, recursive=recursive)
    try:
        return job.run(should_stop)
    finally:
        job.close()


def convert_batch_bytes(data: bytes, name: str = "notes.zip", options: Optional[Options] = None,
                        include_pdf: bool = False, limits: Optional[Limits] = None,
                        progress: Optional[Progress] = None) -> Tuple[bytes, BatchResult]:
    """Convenience for small inputs (tests): a ZIP archive as ``bytes`` -> ``(zip bytes, result)``."""
    out = io.BytesIO()
    source = ZipSource(data, name, limits)
    try:
        result = convert_batch(source, options, out, include_pdf=include_pdf, limits=limits, progress=progress)
    finally:
        source.close()
    return out.getvalue(), result
