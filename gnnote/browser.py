"""The browser worker's half of a batch (``web/worker.js``), in plain Python.

The web page posts the chosen ``File`` objects to its worker (a structured clone: no bytes
are copied) and the worker hands this module three JavaScript functions through Pyodide:

* ``read(index, start, end)`` -- bytes ``[start, end)`` of the ``index``-th file, as
  ``FileReaderSync.readAsArrayBuffer(file.slice(start, end))`` (a ``JsProxy`` of an
  ``ArrayBuffer``; :func:`gnnote.batch._as_bytes` takes it).  A ZIP archive is file 0 and is
  read through a :class:`~gnnote.batch.RangeFile`, so a multi-gigabyte archive is never read
  whole (``File.arrayBuffer()`` fails above about 2 GB in Chromium);
* ``write_chunk(bytes)`` -- the next piece of the output ZIP (``ChunkSink``); the worker
  copies it out of the WASM heap and transfers it to the page (``Blob`` parts or a file on
  disk);
* ``progress(done, total, path, status)`` -- before and after every item.

Everything else crosses the boundary as JSON text, so no Python objects are left referenced
from JavaScript.  The same functions take plain Python callables under CPython, which is how
``tests/test_browser.py`` exercises them.

Results are JSON objects with ``"ok"``; a failure has ``"code"`` (``unreadable``: a read of
the input failed -- the browser's ``NotReadableError`` / ``NotFoundError``; ``invalid``: not a
readable ZIP archive or bad options; ``budget``: a hostile-input budget; ``output``: the
output could not be written; ``error``: anything else), ``"message"`` (English) and
``"traceback"``.  The page translates the codes.
"""
from __future__ import annotations

import gc
import json
import traceback
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import batch as _batch
from .convert import Options

__all__ = ["ReadLog", "classify", "Session", "OPTION_KEYS"]

# Options the page may set; anything else in its JSON is ignored (title is per note anyway).
OPTION_KEYS = ("target", "paper", "pressure", "simplify", "pdf_ink")
MAX_LANGUAGES = 16  # language tags of an input taken for the code pages of names


class ReadLog:
    """Counts the reads of the input (``count``, ``bytes``, ``largest``) and remembers the
    first failure's name (``error``: ``NotReadableError``, ``OSError``, ``ShortRead`` for a
    read that returned fewer bytes than asked, ...)."""

    def __init__(self) -> None:
        self.count = 0
        self.bytes = 0
        self.largest = 0
        self.failures = 0
        self.error: Optional[str] = None

    def wrap(self, read: Callable[..., Any]) -> Callable[..., Any]:
        """``read(*args, start, end)`` counted; a failure is recorded and raised again."""

        def counted(*args: Any) -> Any:
            size = max(int(args[-1]) - int(args[-2]), 0)
            try:
                data = read(*args)
            except Exception as exc:
                self.failures += 1
                if self.error is None:
                    # a Pyodide JsException carries the JavaScript error's name
                    self.error = str(getattr(exc, "name", "") or type(exc).__name__)
                raise
            self.count += 1
            self.bytes += size
            self.largest = max(self.largest, size)
            got = len(data) if isinstance(data, (bytes, bytearray, memoryview)) else getattr(data, "byteLength", None)
            if got is not None and got != size:
                # fewer bytes than asked: the file shrank or changed after it was chosen
                self.failures += 1
                if self.error is None:
                    self.error = "ShortRead"
            return data

        return counted

    def to_dict(self) -> Dict[str, Any]:
        return {"count": self.count, "bytes": self.bytes, "largest": self.largest, "failures": self.failures,
                "error": self.error}


def _failure(code: str, exc: BaseException, reads: Optional[ReadLog] = None) -> str:
    message = str(exc) or exc.__class__.__name__
    payload: Dict[str, Any] = {"ok": False, "code": code, "message": message,
                               "traceback": "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))}
    if reads is not None:
        payload["reads"] = reads.to_dict()
    return json.dumps(payload)


def _open_code(exc: BaseException, reads: ReadLog) -> str:
    """The code of an input that cannot be opened."""
    if isinstance(exc, _batch.BudgetError):
        return "budget"
    if reads.failures:
        return "unreadable"
    if isinstance(exc, _batch.BatchError):
        return "invalid"
    return "error"


def classify(size: int, read: Callable[[int, int], Any], name: str) -> str:
    """``{"ok": true, "kind": "note" | "archive", "reads": {...}}`` for a ``.zip`` of ``size``
    bytes read through ``read(start, end)``: ``"note"`` keeps the single-file path (see
    :func:`gnnote.batch.classify_zip`; it reads the end records, the central directory and 4 KB
    at the start).  A ZIP that cannot be read at all is ``{"ok": false, "code": "unreadable"}``."""
    reads = ReadLog()
    try:
        kind = _batch.classify_zip(_batch.RangeFile(int(size), reads.wrap(read)), name)
    except Exception as exc:  # noqa: BLE001 - reported to the page
        return _failure(_open_code(exc, reads), exc, reads)
    if kind == "note" and reads.failures:
        # classify_zip calls an unreadable file a note (the single-file path would report it),
        # but in the browser the single-file path reads it whole: say what happened instead
        return json.dumps({"ok": False, "code": "unreadable", "message": f"{name} could not be read",
                           "traceback": "", "reads": reads.to_dict()})
    return json.dumps({"ok": True, "kind": kind, "reads": reads.to_dict()})


class Session:
    """One chosen input -- a ZIP archive or a list of files -- opened once for the summary
    and the batch.

    ``input_json``: ``{"kind": "zip", "name": "Notes.zip", "size": N}`` (``read(0, start,
    end)`` reads the archive) or ``{"kind": "files", "name": "Notes", "files": [[path, size],
    ...]}`` (``read(i, start, end)`` reads the ``i``-th file; paths are relative, ``/``
    separated); ``"languages": ["sk", "sk-SK", ...]`` (the page's language, then the
    browser's) chooses the code pages preferred for names in a ZIP archive that are not
    marked UTF-8 (:func:`gnnote.batch.name_encodings`).  ``max_item_bytes``: the largest note read into memory (the browser's limit;
    bigger notes fail with ``too_large``); it also bounds a compressed ZIP archive inside the
    input, which is inflated into a temporary file -- and those live in memory here.

    The plan made for the summary (:meth:`inspect`) is kept and used by :meth:`start` when the
    target and the PDF choice are the same, so nested archives are not planned twice.
    """

    def __init__(self, input_json: str, read: Callable[[int, int, int], Any], max_item_bytes: Optional[int] = None):
        spec = json.loads(input_json)
        if not isinstance(spec, dict) or spec.get("kind") not in ("zip", "files"):
            raise ValueError("input must be {kind: zip | files, ...}")
        self.spec = spec
        self.name = str(spec.get("name") or "")
        languages = spec.get("languages") or []
        if not isinstance(languages, list):
            languages = []
        self.name_encodings = _batch.name_encodings(*(str(tag)[:64] for tag in languages[:MAX_LANGUAGES]))
        self.reads = ReadLog()
        self._read = self.reads.wrap(read)
        limits = _batch.Limits()
        if max_item_bytes:
            limits.max_item_bytes = int(max_item_bytes)
            limits.max_nested_bytes = int(max_item_bytes)
        self.limits = limits
        self.source: Optional[_batch.Source] = None
        self.job: Optional[_batch.BatchJob] = None
        self._plan: Optional[Tuple[Tuple[Optional[str], bool], _batch.Plan]] = None
        self.output_error: Optional[BaseException] = None
        self._small = 0

    # -- the input --------------------------------------------------------------
    def _source(self) -> _batch.Source:
        if self.source is not None:
            return self.source
        read = self._read
        if self.spec["kind"] == "zip":
            size = int(self.spec.get("size") or 0)
            fileobj = _batch.RangeFile(size, lambda start, end: read(0, start, end))
            self.source = _batch.ZipSource(fileobj, self.name, self.limits,  # type: ignore[arg-type]
                                           name_encodings=self.name_encodings)
        else:
            files: List[Any] = []
            for index, entry in enumerate(self.spec.get("files") or []):
                path, size = str(entry[0]), int(entry[1])
                files.append((path, size, (lambda i: (lambda start, end: read(i, start, end)))(index)))
            self.source = _batch.FileListSource(files, self.name, self.limits, name_encodings=self.name_encodings)
        return self.source

    def inspect(self, target: Optional[str] = None, include_pdf: bool = False) -> str:
        """``{"ok": true, "summary": <gnnote.batch.inspect>, "reads": {...}}``."""
        try:
            source = self._source()
        except Exception as exc:  # noqa: BLE001
            return _failure(_open_code(exc, self.reads), exc, self.reads)
        self._drop_plan()
        key = (target or None, bool(include_pdf))
        try:
            plan = _batch.plan_batch(source, key[0], key[1], self.limits)
        except ValueError as exc:
            return _failure("invalid", exc, self.reads)
        except Exception as exc:  # noqa: BLE001
            return _failure("error", exc, self.reads)
        self._plan = (key, plan)  # nothing is open in it: planning releases what it opens
        return json.dumps({"ok": True, "summary": plan.to_dict(), "reads": self.reads.to_dict()})

    def _drop_plan(self) -> None:
        if self._plan is not None:
            self._plan[1].close()
            self._plan = None

    # -- the batch --------------------------------------------------------------
    def start(self, options_json: str, include_pdf: bool, write_chunk: Callable[[bytes], Any],
              progress: Optional[Callable[[int, int, str, str], Any]] = None,
              chunk_size: int = 8 * _batch.MB) -> str:
        """Plan the batch and get ready to step; ``{"ok": true, "total": N}``."""
        try:
            source = self._source()
        except Exception as exc:  # noqa: BLE001
            return _failure(_open_code(exc, self.reads), exc, self.reads)
        try:
            given = json.loads(options_json or "{}")
            options = Options(**{k: given[k] for k in OPTION_KEYS if k in given and given[k] is not None})
            options.validate()
        except (TypeError, ValueError) as exc:
            return _failure("invalid", exc, self.reads)
        if self.job is not None:
            self.job.close()
            self.job = None
        self.output_error = None
        plan = None
        if self._plan is not None and self._plan[0] == (options.target, bool(include_pdf)):
            plan = self._plan[1]  # the summary's plan: used once (converting renames outputs)
        self._plan = None
        try:
            self.job = _batch.BatchJob(source, options, _batch.ChunkSink(write_chunk, chunk_size),
                                       include_pdf=bool(include_pdf), progress=progress, limits=self.limits,
                                       plan=plan)
        except ValueError as exc:
            return _failure("invalid", exc, self.reads)
        except Exception as exc:  # noqa: BLE001
            return _failure("error", exc, self.reads)
        return json.dumps({"ok": True, "total": self.job.total})

    def step(self) -> int:
        """Convert the next item: ``1`` done one, ``0`` none left, ``-1`` the output failed
        (:meth:`finish` then reports it)."""
        if self.job is None or self.output_error is not None:
            return 0 if self.output_error is None else -1
        try:
            record = self.job.step()
        except _batch.OutputError as exc:
            self.output_error = exc
            return -1
        if record is None:
            return 0
        # Reference counting frees a note's bytes and document when the step returns; a full
        # collection (reference cycles) after every large note and every 64 small ones keeps
        # the WASM heap near the largest note without slowing a folder of thousands down.
        self._small += 1
        if record.size >= 8 * _batch.MB or self._small >= 64:
            self._small = 0
            gc.collect()
        return 1

    def finish(self, cancelled: bool = False) -> str:
        """Write the report, close the ZIP and return ``{"ok": true, "result": ...,
        "filename": "<name> (<Target app>).zip", "reads": {...}}``."""
        job = self.job
        if job is None:
            return json.dumps({"ok": False, "code": "error", "message": "no batch was started", "traceback": ""})
        if self.output_error is not None:
            job.close()
            return _failure("output", self.output_error, self.reads)
        try:
            result = job.finish(bool(cancelled))
        except _batch.OutputError as exc:
            job.close()
            return _failure("output", exc, self.reads)
        except Exception as exc:  # noqa: BLE001
            job.close()
            return _failure("error", exc, self.reads)
        payload = result.to_dict()
        payload["includePdf"] = job.plan.include_pdf
        return json.dumps({"ok": True, "result": payload, "filename": _batch.batch_filename(self.name, job.plan.target),
                           "reads": self.reads.to_dict()})

    def close(self) -> None:
        """Release everything (the worker drops its proxies to this session afterwards)."""
        self._drop_plan()
        if self.job is not None:
            self.job.close()
            self.job = None
        if self.source is not None:
            self.source.close()
            self.source = None
        gc.collect()
