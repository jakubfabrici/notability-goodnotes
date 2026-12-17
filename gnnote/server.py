"""Small self-hosted HTTP server for gnnote: static web UI + conversion API.

Run with ``python -m gnnote.server --host 0.0.0.0 --port 8000 [--dist DIR]``.
Standard library only (``http.server.ThreadingHTTPServer``); no third-party code.

What the server speaks
----------------------

* **Static files** from ``--dist`` (default: ``dist/`` next to the package root if it
  exists, else ``web/``).  ``/`` maps to ``index.html``.  MIME types are chosen from a
  fixed table (``.mjs``/``.js`` -> ``text/javascript``, ``.wasm`` ->
  ``application/wasm``, ``.zip``, ``.json``, ``.html``, ``.css``, ``.svg`` ...) with
  ``mimetypes`` as a fallback.  Paths are resolved inside the root only; anything
  escaping it is a 404.  No COOP/COEP headers (Pyodide does not need SharedArrayBuffer).
* ``GET /gnnote.zip`` -- a ZIP archive of the *installed* ``gnnote`` package (modules and
  data files such as the PDF font, no bytecode; member names ``gnnote/...``) built on first
  request and cached in memory; it is what the browser worker unpacks on ``sys.path``.
* ``GET /version.json`` -- served from disk when the build wrote one, else generated.
* ``GET /api/health`` -> ``{"ok": true, "version": ..., "maxUpload": ..., "maxBatchUpload": ...,
  "batch": true, "formats": [...]}``.
* ``POST /api/convert`` -- ``multipart/form-data`` with a ``file`` part (the
  ``.goodnotes``/``.note``/``.pdf`` bytes, filename taken from the part) and optional parameters
  ``to`` (target format id), ``paper`` (``plain``|``pdf``), ``pressure`` (bool),
  ``simplify`` (float pt), ``title`` (string), ``pdf_ink`` (``flatten``|``annotations``,
  PDF output only), given either as form fields or as query-string parameters (form fields
  win).  Bodies above ``MAX_UPLOAD`` (300 MB) are refused with 413 before being read.
  On success the converted file is returned as ``application/octet-stream`` with
  ``Content-Disposition: attachment`` and the headers ``X-GnNote-Warnings`` (JSON list,
  ASCII-safe), ``X-GnNote-Stats`` (JSON object), ``X-GnNote-Source-Format`` and
  ``X-GnNote-Target-Format``.  Errors are JSON ``{"error": "...", "status": N}``; a 500
  also carries ``"traceback"``.
* ``POST /api/batch`` -- converts a whole folder or ZIP archive of notes (:mod:`gnnote.batch`):
  ``multipart/form-data`` with either one file part holding a ``.zip`` archive, or many file
  parts whose filenames are the relative paths (``Biology/Lecture 1.goodnotes``), plus the
  parameters of ``/api/convert`` (``to`` ...), ``include_pdf`` (bool, default off), ``name``
  (the download's base name) and ``lang`` (comma-separated language tags, the user's first;
  the ``Accept-Language`` header after them): names in a ZIP archive that are not marked
  UTF-8 prefer these languages' code pages (:func:`gnnote.batch.name_encodings`).  The body (up to ``max_batch_upload``, default
  :data:`MAX_BATCH_UPLOAD`, ``--max-batch-upload`` MB) is spooled to a temporary file, never
  held in memory; the output ZIP is written to another temporary file and streamed back as
  ``application/zip`` named ``<name> (<Target app>).zip``, holding ``gnnote-report.txt``.
  Per-item results travel in ``X-GnNote-Batch-Totals`` (JSON object: items, converted, copied,
  failed, notProcessed, skippedFiles, ignored) and ``X-GnNote-Batch-Items`` (JSON list of
  ``{path, status, output, format, targetFormat, code, error, warnings}`` with the warning
  count; truncated with a final string when the header would pass 60 000 characters).

* ``POST /api/classify`` -- whether a ``.zip`` is one note (the page converts it with
  ``/api/convert``, as before) or an archive of notes (``/api/batch``), without uploading the
  archive: ``multipart/form-data`` with a file part ``head`` (the first bytes, at least 64 KB
  unless that is the whole file) and a file part ``tail`` (everything from ``tail_offset`` to the
  end: the central directory and the end records), and the parameters ``size`` (the archive's
  size), ``tail_offset`` and ``name``.  :func:`gnnote.batch.classify_zip` reads the archive
  through those two pieces (the bytes between them read as zeros; classification never needs
  them) and the answer is ``{"kind": "note" | "archive"}``.  Bodies above
  :data:`MAX_CLASSIFY_UPLOAD` are refused with 413.

Multipart bodies are parsed by :func:`parse_multipart`, a byte-oriented parser written
here because :mod:`cgi` is gone in Python 3.13: parts are delimited by
``CRLF--boundary``, each part is a header block (``Content-Disposition`` with
``name``/``filename`` parameters, optional ``Content-Type``) followed by ``CRLFCRLF`` and
the raw payload; the closing delimiter is ``--boundary--``.

The converter (``gnnote.convert``) is imported lazily inside the request handler via
:func:`import_convert_module`, so this module imports without it and tests can install a
fake module under ``sys.modules["gnnote.convert"]`` (exposing ``Options`` and
``convert(data, filename, options)``).
"""
from __future__ import annotations

import argparse
import io
import json
import mimetypes
import mmap
import os
import re
import select
import socket
import sys
import tempfile
import threading
import traceback
import zipfile
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, unquote, urlsplit

from gnnote import __version__

MAX_UPLOAD = 300 * 1024 * 1024
"""Largest accepted request body for ``POST /api/convert`` (bytes)."""

MAX_BATCH_UPLOAD = 8 * 1024 * 1024 * 1024
"""Default largest request body for ``POST /api/batch`` (bytes; spooled to disk)."""

MAX_FIELD_BYTES = 64 * 1024
"""Largest non-file form field of a ``POST /api/batch`` body."""

MAX_BATCH_FIELDS = 32
"""Most non-file form fields of a ``POST /api/batch`` body (the parameters are a handful)."""

MAX_CLASSIFY_UPLOAD = 80 * 1024 * 1024
"""Largest ``POST /api/classify`` body: a 64 MB central directory (the batch module's own
limit), the end records and the head."""

MAX_HEADER_JSON = 60_000
"""Longest JSON value placed into a response header; longer lists are truncated."""

MIME_TYPES: Dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".map": "application/json; charset=utf-8",
    ".wasm": "application/wasm",
    ".zip": "application/zip",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".ico": "image/x-icon",
    ".webmanifest": "application/manifest+json",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".data": "application/octet-stream",
    ".whl": "application/zip",
    ".tar": "application/x-tar",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
}

_PACKAGE_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _PACKAGE_DIR.parent

_zip_lock = threading.Lock()
_zip_cache: Dict[str, bytes] = {}


# --------------------------------------------------------------------------- helpers

def content_type_for(path: str) -> str:
    """MIME type for a file name, from :data:`MIME_TYPES` then :mod:`mimetypes`."""
    ext = os.path.splitext(path)[1].lower()
    if ext in MIME_TYPES:
        return MIME_TYPES[ext]
    guessed, _ = mimetypes.guess_type(path)
    return guessed or "application/octet-stream"


def default_root() -> Path:
    """``dist/`` when it exists next to the package, otherwise ``web/``.

    For a package installed outside the source tree the same two names are tried in
    the current working directory before giving up (``web/`` next to the package).
    """
    for base in (_PROJECT_ROOT, Path.cwd()):
        for name in ("dist", "web"):
            candidate = base / name
            if candidate.is_dir() and (candidate / "index.html").is_file():
                return candidate
    return _PROJECT_ROOT / "web"


def build_package_zip() -> bytes:
    """ZIP the installed ``gnnote`` package (its modules and data files, such as the PDF
    writer's font, without bytecode caches) as ``gnnote/...`` members.

    The result is cached for the lifetime of the process.
    """
    with _zip_lock:
        cached = _zip_cache.get("zip")
        if cached is not None:
            return cached
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for path in sorted(_PACKAGE_DIR.rglob("*")):
                if not path.is_file() or "__pycache__" in path.parts or path.suffix in (".pyc", ".pyo"):
                    continue
                rel = path.relative_to(_PACKAGE_DIR).as_posix()
                info = zipfile.ZipInfo("gnnote/" + rel, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                zf.writestr(info, path.read_bytes())
        data = buf.getvalue()
        _zip_cache["zip"] = data
        return data


def import_convert_module() -> Any:
    """Lazily import ``gnnote.convert`` (tests may put a fake into ``sys.modules``)."""
    import importlib

    return importlib.import_module("gnnote.convert")


@dataclass
class Part:
    """One body part of a ``multipart/form-data`` request."""

    name: str
    filename: Optional[str]
    content_type: Optional[str]
    data: bytes


class MultipartError(ValueError):
    """Malformed multipart body or missing boundary."""


_PARAM_RE = re.compile(r';\s*([A-Za-z0-9_*-]+)\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^;]*))')


def _header_params(value: str) -> Tuple[str, Dict[str, str]]:
    """Split ``form-data; name="a"; filename="b"`` into the main value and parameters."""
    main, sep, rest = value.partition(";")
    params: Dict[str, str] = {}
    if sep:
        for match in _PARAM_RE.finditer(";" + rest):
            key = match.group(1).lower()
            if match.group(2) is not None:
                val = re.sub(r"\\(.)", r"\1", match.group(2))
            else:
                val = (match.group(3) or "").strip()
            if key.endswith("*"):
                # RFC 5987 ``filename*=UTF-8''...``
                key = key[:-1]
                charset, _, encoded = val.partition("'")
                _, _, encoded = encoded.partition("'")
                try:
                    val = unquote(encoded, encoding=charset or "utf-8", errors="replace")
                except LookupError:
                    val = unquote(encoded, errors="replace")
                params[key] = val
            elif key not in params:
                params[key] = val
    return main.strip().lower(), params


def multipart_boundary(content_type: Optional[str]) -> Optional[bytes]:
    """The boundary from a ``multipart/form-data; boundary=...`` header, or None."""
    if not content_type:
        return None
    main, params = _header_params(content_type)
    if main != "multipart/form-data":
        return None
    boundary = params.get("boundary")
    if not boundary:
        return None
    return boundary.encode("ascii", "replace")


def _find_delimiter(body: bytes, delim: bytes, start: int) -> Optional[Tuple[int, int]]:
    """``(data_end, after)`` of the next real delimiter at or after ``start``.

    RFC 2046: a delimiter is a line break, ``--boundary``, optional transport padding and a
    line break (or ``--`` for the closing one).  ``--boundary`` followed by anything else is
    payload and is skipped.  ``data_end`` excludes the line break before the delimiter.
    """
    pos = start
    n = len(body)
    while True:
        i = body.find(delim, pos)
        if i < 0:
            return None
        after = i + len(delim)
        while after < n and body[after] in b" \t":
            after += 1
        tail = body[after:after + 2]
        if tail == b"--" or tail == b"\r\n" or tail[:1] == b"\n":
            end = i
            if body[end - 2:end] == b"\r\n":
                end -= 2
            elif body[end - 1:end] == b"\n":
                end -= 1
            return max(end, start), after
        pos = i + len(delim)


def parse_multipart(body: bytes, boundary: bytes) -> List[Part]:
    """Parse a ``multipart/form-data`` body into its parts (byte-oriented, stdlib only)."""
    return [Part(name=name, filename=filename, content_type=ctype, data=body[start:end])
            for name, filename, ctype, start, end in multipart_spans(body, boundary)]


def multipart_spans(body: Any, boundary: bytes, max_header: Optional[int] = None,
                    max_parts: Optional[int] = None, max_fields: Optional[int] = None
                    ) -> List[Tuple[str, Optional[str], Optional[str], int, int]]:
    """``(name, filename, content_type, data_start, data_end)`` of every part of ``body``.

    ``body`` is ``bytes`` or anything with ``find`` and slicing, such as an :class:`mmap.mmap`
    of a spooled upload, so a part's data is never copied.  ``max_header`` bounds the search
    for the end of a part's header block (``None``: unbounded); ``max_parts`` the number of
    parts and ``max_fields`` the number of parts without a filename (form fields):
    :class:`MultipartError` as soon as a body has more, before the rest is parsed.
    """
    delim = b"--" + boundary
    parts: List[Tuple[str, Optional[str], Optional[str], int, int]] = []
    fields = 0
    found = _find_delimiter(body, delim, 0)
    if found is None:
        raise MultipartError("multipart body does not start with the boundary")
    _, pos = found
    while True:
        if body[pos:pos + 2] == b"--":
            break
        if body[pos:pos + 2] == b"\r\n":
            pos += 2
        elif body[pos:pos + 1] == b"\n":
            pos += 1
        else:
            raise MultipartError("unexpected bytes after the multipart boundary")
        limit = len(body) if max_header is None else min(len(body), pos + max_header)
        header_end = body.find(b"\r\n\r\n", pos, limit)
        sep_len = 4
        alt = body.find(b"\n\n", pos, limit)
        if header_end < 0 or (0 <= alt < header_end):
            header_end, sep_len = alt, 2
        if header_end < 0:
            raise MultipartError("multipart part without a header block")
        header_text = body[pos:header_end].decode("utf-8", "replace")
        data_start = header_end + sep_len
        found = _find_delimiter(body, delim, data_start)
        if found is None:
            raise MultipartError("unterminated multipart part")
        data_end, pos = found
        name = ""
        filename: Optional[str] = None
        ctype: Optional[str] = None
        for line in header_text.replace("\r\n", "\n").split("\n"):
            key, sep, value = line.partition(":")
            if not sep:
                continue
            key = key.strip().lower()
            if key == "content-disposition":
                _, params = _header_params(value)
                name = params.get("name", "")
                filename = params.get("filename")
            elif key == "content-type":
                ctype = value.strip()
        if max_parts is not None and len(parts) >= max_parts:
            raise MultipartError(f"more than {max_parts} parts")
        if filename is None and max_fields is not None:
            fields += 1
            if fields > max_fields:
                raise MultipartError(f"more than {max_fields} form fields")
        parts.append((name, filename, ctype, data_start, data_end))
    return parts


_TRUE = {"1", "true", "yes", "on", "y", "t"}
_FALSE = {"0", "false", "no", "off", "n", "f", ""}


def parse_bool(value: str, default: bool = True) -> bool:
    text = value.strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return default if text == "" else False
    raise ValueError(f"not a boolean: {value!r}")


MAX_LANGUAGES = 16
"""Language tags of a ``POST /api/batch`` taken for the code pages of names (``lang`` first)."""


def accept_languages(header: str) -> List[str]:
    """The tags of an ``Accept-Language`` header, most wanted first (``q`` weights; ``*`` and
    tags refused with ``q=0`` left out)."""
    weighted: List[Tuple[float, int, str]] = []
    for index, item in enumerate(header[:1024].split(",")[:MAX_LANGUAGES]):
        tag, _sep, rest = item.strip().partition(";")
        q = 1.0
        for param in rest.split(";"):
            key, _eq, value = param.strip().partition("=")
            if key.strip().lower() == "q":
                try:
                    q = float(value)
                except ValueError:
                    q = 0.0
        tag = tag.strip()
        if tag and tag != "*" and q > 0:
            weighted.append((-q, index, tag))
    return [tag for _q, _i, tag in sorted(weighted)]


def build_options(params: Dict[str, str]) -> Dict[str, Any]:
    """Validate request parameters into keyword arguments for ``Options``.

    Raises ``ValueError`` with a user-facing message on bad input.
    """
    kwargs: Dict[str, Any] = {}
    paper = params.get("paper", "").strip().lower()
    if paper:
        if paper not in ("plain", "pdf"):
            raise ValueError("paper must be 'plain' or 'pdf'")
        kwargs["paper"] = paper
    if "pressure" in params:
        kwargs["pressure"] = parse_bool(params["pressure"])
    simplify = params.get("simplify", "").strip()
    if simplify:
        try:
            value = float(simplify)
        except ValueError:
            raise ValueError("simplify must be a number (points)") from None
        if not (value >= 0.0) or value > 1000.0:
            raise ValueError("simplify must be between 0 and 1000 points")
        kwargs["simplify"] = value
    if "ribbon" in params:
        kwargs["ribbon"] = parse_bool(params["ribbon"], default=False)
    title = params.get("title", "").strip()
    if title:
        kwargs["title"] = title[:200]
    pdf_ink = params.get("pdf_ink", "").strip().lower()
    if pdf_ink:
        if pdf_ink not in ("flatten", "annotations"):
            raise ValueError("pdf_ink must be 'flatten' or 'annotations'")
        kwargs["pdf_ink"] = pdf_ink
    target = (params.get("to") or params.get("target") or "").strip().lower()
    if target:
        from . import formats as _formats  # stdlib-only, cheap
        ids = [f.id for f in _formats.writable()]
        if target not in ids:
            known = _formats.FORMATS.get(target)
            prefix = f"{known.name} files can be read but not written; " if known is not None else ""
            raise ValueError(prefix + "to must be one of " + ", ".join(ids))
        kwargs["target"] = target
    return kwargs


def header_json(value: Any, what: str = "warnings") -> str:
    """ASCII-safe single-line JSON for a response header, truncated when huge (a list loses
    its tail and ends with ``"... N more <what> omitted from the header"``)."""
    text = json.dumps(value, ensure_ascii=True, separators=(",", ":"))
    if len(text) <= MAX_HEADER_JSON or not isinstance(value, list):
        return text
    kept: List[Any] = []
    size = 2
    for item in value:
        piece = json.dumps(item, ensure_ascii=True, separators=(",", ":"))
        if size + len(piece) + 60 > MAX_HEADER_JSON:
            break
        kept.append(item)
        size += len(piece) + 1
    kept.append(f"... {len(value) - len(kept)} more {what} omitted from the header")
    return json.dumps(kept, ensure_ascii=True, separators=(",", ":"))


def content_disposition(filename: str) -> str:
    """``attachment`` header with an ASCII fallback and an RFC 5987 UTF-8 name."""
    safe = filename.replace("\\", "_").replace('"', "_").replace("\r", "").replace("\n", "")
    ascii_name = safe.encode("ascii", "replace").decode("ascii").replace("?", "_") or "output"
    value = f'attachment; filename="{ascii_name}"'
    if ascii_name != safe:
        value += "; filename*=UTF-8''" + quote(safe, safe="")
    return value


# --------------------------------------------------------------------------- handler

class GnNoteHandler(BaseHTTPRequestHandler):
    """Request handler; ``server.root`` is the static directory."""

    server_version = f"gnnote/{__version__}"
    protocol_version = "HTTP/1.1"
    timeout = 60  # seconds a request may stay idle: a half-sent upload must not hold a thread forever

    # ---- plumbing -------------------------------------------------------------
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib name
        if getattr(self.server, "quiet", False):
            return
        super().log_message(format, *args)

    def _send(self, status: int, body: bytes, content_type: str,
              extra: Optional[Dict[str, str]] = None, head_only: bool = False) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if not head_only and self.command != "HEAD":  # RFC 9110: no body on HEAD, whichever branch answers
            self.wfile.write(body)

    def _send_json(self, status: int, payload: Dict[str, Any],
                   extra: Optional[Dict[str, str]] = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8", extra)

    def _send_error_json(self, status: int, message: str, **more: Any) -> None:
        payload: Dict[str, Any] = {"error": message, "status": int(status)}
        payload.update(more)
        self._send_json(status, payload, {"Cache-Control": "no-store"})

    @property
    def root(self) -> Path:
        return Path(getattr(self.server, "root", default_root()))

    @property
    def max_batch_upload(self) -> int:
        return int(getattr(self.server, "max_batch_upload", MAX_BATCH_UPLOAD))

    # ---- GET / HEAD -----------------------------------------------------------
    def do_HEAD(self) -> None:  # noqa: N802 - stdlib naming
        self._handle_get(head_only=True)

    def do_GET(self) -> None:  # noqa: N802
        self._handle_get(head_only=False)

    def _handle_get(self, head_only: bool) -> None:
        url = urlsplit(self.path)
        path = unquote(url.path)
        if path == "/api/health":
            from . import formats as _formats
            self._send_json(HTTPStatus.OK, {"ok": True, "version": __version__, "maxUpload": MAX_UPLOAD,
                                            "maxBatchUpload": self.max_batch_upload, "batch": True,
                                            "formats": _formats.formats_info()},
                            {"Cache-Control": "no-store"})
            return
        if path.startswith("/api/"):
            self._send_error_json(HTTPStatus.NOT_FOUND, "unknown API endpoint")
            return
        if path == "/gnnote.zip":
            data = build_package_zip()
            self._send(HTTPStatus.OK, data, MIME_TYPES[".zip"],
                       {"Cache-Control": "no-cache"}, head_only)
            return
        target = self._resolve_static(path)
        if target is None:
            if path == "/version.json":
                payload = json.dumps({"version": __version__}).encode("utf-8")
                self._send(HTTPStatus.OK, payload, MIME_TYPES[".json"],
                           {"Cache-Control": "no-cache"}, head_only)
                return
            self._send(HTTPStatus.NOT_FOUND, b"404 Not Found\n", "text/plain; charset=utf-8",
                       {"Cache-Control": "no-store"}, head_only)
            return
        try:
            data = target.read_bytes()
        except OSError:
            self._send(HTTPStatus.NOT_FOUND, b"404 Not Found\n", "text/plain; charset=utf-8",
                       None, head_only)
            return
        cache = "public, max-age=86400" if "/pyodide/" in target.as_posix() else "no-cache"
        self._send(HTTPStatus.OK, data, content_type_for(target.name),
                   {"Cache-Control": cache}, head_only)

    def _resolve_static(self, url_path: str) -> Optional[Path]:
        """Map a URL path to a file inside the root, or None (missing / escaping)."""
        root = self.root
        try:
            root_resolved = root.resolve(strict=True)
        except OSError:
            return None
        rel = url_path.lstrip("/")
        if rel == "":
            rel = "index.html"
        if "\x00" in rel or ".." in rel.split("/"):
            return None
        candidate = root_resolved / rel
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            return None
        if root_resolved != resolved and root_resolved not in resolved.parents:
            return None
        if resolved.is_dir():
            index = resolved / "index.html"
            return index if index.is_file() else None
        return resolved if resolved.is_file() else None

    # ---- POST -----------------------------------------------------------------
    def do_POST(self) -> None:  # noqa: N802
        url = urlsplit(self.path)
        route = unquote(url.path)
        if route == "/api/batch":
            self._handle_batch(url)
            return
        if route == "/api/classify":
            self._handle_classify(url)
            return
        if route != "/api/convert":
            self._send_error_json(HTTPStatus.NOT_FOUND, "unknown API endpoint")
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._send_error_json(HTTPStatus.LENGTH_REQUIRED, "Content-Length header required")
            self.close_connection = True
            return
        if length > MAX_UPLOAD:
            self._send_error_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                                  f"upload larger than {MAX_UPLOAD // (1024 * 1024)} MB")
            self.close_connection = True
            return
        if length < 0:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "invalid Content-Length")
            self.close_connection = True
            return
        boundary = multipart_boundary(self.headers.get("Content-Type"))
        if boundary is None:
            self._send_error_json(HTTPStatus.BAD_REQUEST,
                                  "expected a multipart/form-data body with a boundary")
            self.close_connection = True
            return
        body = self._read_body(length)
        if body is None:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "request body was cut short")
            self.close_connection = True
            return
        try:
            parts = parse_multipart(body, boundary)
        except MultipartError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, f"malformed multipart body: {exc}")
            return
        del body

        params: Dict[str, str] = {}
        for key, values in parse_qs(url.query, keep_blank_values=True).items():
            if values:
                params[key] = values[-1]
        file_part: Optional[Part] = None
        for part in parts:
            if part.name == "file":
                if file_part is None or part.filename is not None:
                    file_part = part
            elif part.filename is None:
                params[part.name] = part.data.decode("utf-8", "replace")
        if file_part is None or not file_part.data:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "missing 'file' part with the input file")
            return
        filename = os.path.basename((file_part.filename or "").replace("\\", "/")) or "input"
        if "filename" in params and params["filename"].strip():
            filename = os.path.basename(params["filename"].strip().replace("\\", "/"))
        try:
            option_kwargs = build_options(params)
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
            return

        try:
            mod = import_convert_module()
        except ImportError as exc:
            self._send_error_json(HTTPStatus.SERVICE_UNAVAILABLE,
                                  f"converter not available: {exc}")
            return
        try:
            options = mod.Options(**option_kwargs)
            result = mod.convert(file_part.data, filename, options)
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc) or exc.__class__.__name__,
                                  traceback=traceback.format_exc())
            return
        except Exception as exc:  # noqa: BLE001 - reported to the client as JSON
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR,
                                  f"{exc.__class__.__name__}: {exc}",
                                  traceback=traceback.format_exc())
            return

        out_name = str(getattr(result, "filename", "") or "output")
        headers = {
            "Content-Disposition": content_disposition(out_name),
            "X-GnNote-Warnings": header_json([str(w) for w in getattr(result, "warnings", [])]),
            "X-GnNote-Stats": header_json(dict(getattr(result, "stats", {}) or {})),
            "X-GnNote-Source-Format": str(getattr(result, "source_format", "")),
            "X-GnNote-Target-Format": str(getattr(result, "target_format", "")),
            "X-GnNote-Filename": quote(out_name, safe=""),
            "Cache-Control": "no-store",
        }
        self._send(HTTPStatus.OK, bytes(result.data), "application/octet-stream", headers)

    # ---- POST /api/classify ---------------------------------------------------
    def _handle_classify(self, url: Any) -> None:
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._send_error_json(HTTPStatus.LENGTH_REQUIRED, "Content-Length header required")
            self.close_connection = True
            return
        if length > MAX_CLASSIFY_UPLOAD:
            self._send_error_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                                  f"upload larger than {MAX_CLASSIFY_UPLOAD // (1024 * 1024)} MB")
            self.close_connection = True
            return
        boundary = multipart_boundary(self.headers.get("Content-Type"))
        if length <= 0 or boundary is None:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "expected a multipart/form-data body with a boundary")
            self.close_connection = True
            return
        body = self._read_body(length)
        if body is None:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "request body was cut short")
            self.close_connection = True
            return
        try:
            parts = parse_multipart(body, boundary)
        except MultipartError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, f"malformed multipart body: {exc}")
            return
        del body
        params: Dict[str, str] = {}
        for key, values in parse_qs(url.query, keep_blank_values=True).items():
            if values:
                params[key] = values[-1]
        pieces: Dict[str, bytes] = {}
        for part in parts:
            if part.filename is not None or part.name in ("head", "tail"):
                pieces[part.name] = part.data
            else:
                params[part.name] = part.data.decode("utf-8", "replace")
        head = pieces.get("head", b"")
        tail = pieces.get("tail", b"")
        try:
            size = int(params.get("size", ""))
            tail_offset = int(params.get("tail_offset", str(size)))
        except ValueError:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "size and tail_offset must be integers")
            return
        if size <= 0 or len(head) > size or tail_offset < 0 or tail_offset + len(tail) != size:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "head and tail do not fit the declared size "
                                                          "(tail_offset + the tail's length must be size)")
            return
        if not head and not tail:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "missing head and tail parts")
            return
        from . import batch as _batch

        name = os.path.basename(params.get("name", "").replace("\\", "/")) or "archive.zip"
        reader = SparseRead(size, head, tail_offset, tail)
        try:
            kind = _batch.classify_zip(_batch.RangeFile(size, reader), name)
        except Exception as exc:  # noqa: BLE001 - reported to the client as JSON
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, f"{exc.__class__.__name__}: {exc}",
                                  traceback=traceback.format_exc())
            return
        self._send_json(HTTPStatus.OK, {"kind": kind}, {"Cache-Control": "no-store"})

    # ---- POST /api/batch ------------------------------------------------------
    def _handle_batch(self, url: Any) -> None:
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._send_error_json(HTTPStatus.LENGTH_REQUIRED, "Content-Length header required")
            self.close_connection = True
            return
        limit = self.max_batch_upload
        if length > limit:
            self._send_error_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                                  f"upload larger than {limit // (1024 * 1024)} MB")
            self.close_connection = True
            return
        if length <= 0:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "empty or invalid request body")
            self.close_connection = True
            return
        boundary = multipart_boundary(self.headers.get("Content-Type"))
        if boundary is None:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "expected a multipart/form-data body with a boundary")
            self.close_connection = True
            return
        with tempfile.TemporaryFile(prefix="gnnote-upload-") as spool:
            try:
                complete = self._spool_body(length, spool)
            except _SpoolWriteError as exc:  # the disk is full, or the temporary directory unusable
                self._send_error_json(HTTPStatus.INSUFFICIENT_STORAGE, f"cannot store the upload: {exc.cause}")
                self.close_connection = True
                return
            except TimeoutError:  # the client stopped sending (socket.timeout)
                self._send_error_json(HTTPStatus.REQUEST_TIMEOUT, "the upload stalled; the request timed out")
                self.close_connection = True
                return
            except OSError:  # the client went away (connection reset, ...): nobody to answer
                self.close_connection = True
                return
            if not complete:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "request body was cut short")
                self.close_connection = True
                return
            from .batch import Limits

            # one part per file of a folder, a few form fields; never more than the batch reads
            max_parts = Limits().max_members + MAX_BATCH_FIELDS
            with mmap.mmap(spool.fileno(), 0, access=mmap.ACCESS_READ) as body:
                try:
                    spans = multipart_spans(body, boundary, max_header=64 * 1024, max_parts=max_parts,
                                            max_fields=MAX_BATCH_FIELDS)
                except MultipartError as exc:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, f"malformed multipart body: {exc}")
                    return
                self._run_batch(url, spool, body, spans)

    def _spool_body(self, length: int, spool: Any) -> bool:
        """Copy the request body into ``spool``; ``False`` when it ended early.  A failing read
        raises (:class:`TimeoutError`, a connection error); a failing write raises
        :class:`_SpoolWriteError`, so the two are answered differently."""
        remaining = length
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 1 << 20))
            if not chunk:
                return False
            try:
                spool.write(chunk)
            except OSError as exc:
                raise _SpoolWriteError(exc) from exc
            remaining -= len(chunk)
        try:
            spool.flush()
        except OSError as exc:
            raise _SpoolWriteError(exc) from exc
        return True

    def _client_gone(self) -> bool:
        """Whether the client closed the connection (it cancelled): the socket is readable and
        a peek finds the end of the stream.  Polled between the notes of a batch."""
        sock = getattr(self, "connection", None)
        if sock is None:
            return False
        try:
            readable, _, _ = select.select([sock], [], [], 0)
            if not readable:
                return False
            return sock.recv(1, socket.MSG_PEEK) == b""
        except (OSError, ValueError):
            return True

    def _run_batch(self, url: Any, spool: Any, body: Any,
                   spans: List[Tuple[str, Optional[str], Optional[str], int, int]]) -> None:
        params: Dict[str, str] = {}
        for key, values in parse_qs(url.query, keep_blank_values=True).items():
            if values:
                params[key] = values[-1]
        files: List[Tuple[str, int, int]] = []
        for name, filename, _ctype, start, end in spans:
            if filename is not None:
                files.append((filename, start, end))
            elif end - start > MAX_FIELD_BYTES:
                self._send_error_json(HTTPStatus.BAD_REQUEST, f"form field {name!r} is too long")
                return
            else:
                params[name] = bytes(body[start:end]).decode("utf-8", "replace")
        if not files or not any(end > start for _f, start, end in files):
            self._send_error_json(HTTPStatus.BAD_REQUEST, "missing file parts: send one .zip archive or the "
                                                          "files of a folder (filename = relative path)")
            return
        try:
            option_kwargs = build_options(params)
            include_pdf = parse_bool(params.get("include_pdf", ""), default=False)
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
            return
        try:
            from . import batch as _batch
            mod = import_convert_module()
        except ImportError as exc:
            self._send_error_json(HTTPStatus.SERVICE_UNAVAILABLE, f"converter not available: {exc}")
            return
        languages = [*params.get("lang", "").split(","), *accept_languages(self.headers.get("Accept-Language", ""))]
        encodings = _batch.name_encodings(*(tag[:64] for tag in languages[:MAX_LANGUAGES]))
        first = files[0][0].replace("\\", "/")
        name = params.get("name", "").strip() or (os.path.basename(first) if len(files) == 1
                                                  else first.strip("/").split("/")[0]) or "notes"
        try:
            if len(files) == 1 and first.lower().endswith(".zip"):
                _f, start, end = files[0]
                source: Any = _batch.ZipSource(_batch.FileWindow(spool, start, end - start), os.path.basename(first),
                                               name_encodings=encodings)
            else:
                def reader(start: int, end: int) -> Any:
                    return lambda a, b: body[start + a:start + b]

                source = _batch.FileListSource(
                    [(filename, end - start, reader(start, end)) for filename, start, end in files], name,
                    name_encodings=encodings)
        except _batch.BatchError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
            return
        with tempfile.TemporaryFile(prefix="gnnote-batch-") as out:
            try:
                options = mod.Options(**option_kwargs)
                # a client that hangs up (Cancel on the page) stops the batch between two notes
                result = _batch.convert_batch(source, options, out, include_pdf=include_pdf,
                                              should_stop=self._client_gone)
            except ValueError as exc:
                self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc) or exc.__class__.__name__)
                return
            except Exception as exc:  # noqa: BLE001 - reported to the client as JSON
                self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, f"{exc.__class__.__name__}: {exc}",
                                      traceback=traceback.format_exc())
                return
            finally:
                source.close()
            if result.cancelled and self._client_gone():
                self.close_connection = True
                return  # nobody is waiting for the answer
            size = out.tell()
            out.seek(0)
            out_name = _batch.batch_filename(name, option_kwargs.get("target"))
            items = [{"path": r.path, "status": r.status, "output": r.output, "format": r.format,
                      "targetFormat": r.target, "code": r.code, "error": r.error, "warnings": len(r.warnings)}
                     for r in result.items]
            self.send_response(HTTPStatus.OK)
            for key, value in (("Content-Type", MIME_TYPES[".zip"]), ("Content-Length", str(size)),
                               ("Content-Disposition", content_disposition(out_name)),
                               ("X-GnNote-Filename", quote(out_name, safe="")),
                               ("X-GnNote-Batch-Totals", header_json(dict(result.totals))),
                               ("X-GnNote-Batch-Items", header_json(items, what="items")),
                               ("Cache-Control", "no-store")):
                self.send_header(key, value)
            self.end_headers()
            try:
                while True:
                    chunk = out.read(1 << 20)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True

    def _read_body(self, length: int) -> Optional[bytes]:
        chunks: List[bytes] = []
        remaining = length
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 1 << 20))
            if not chunk:
                return None
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)


class _SpoolWriteError(Exception):
    """Writing the spooled upload failed (the server's disk, not the client)."""

    def __init__(self, cause: OSError):
        super().__init__(str(cause))
        self.cause = cause


class SparseRead:
    """``read(start, end)`` over a file of ``size`` bytes of which only the first bytes
    (``head``) and the bytes from ``tail_offset`` on (``tail``) are known; the rest read as
    zeros.  Enough for :func:`gnnote.batch.classify_zip`, which reads the end records, the
    central directory and 4 KB at the start; a read larger than :data:`MAX_CLASSIFY_UPLOAD`
    is refused rather than allocated."""

    def __init__(self, size: int, head: bytes, tail_offset: int, tail: bytes):
        self.size = size
        self.head = head
        self.tail_offset = tail_offset
        self.tail = tail

    def __call__(self, start: int, end: int) -> bytes:
        end = min(end, self.size)
        if end - start > MAX_CLASSIFY_UPLOAD:
            raise OSError(f"a read of {end - start} bytes is more than classifying needs")
        out = bytearray(max(end - start, 0))
        for offset, piece in ((0, self.head), (self.tail_offset, self.tail)):
            lo, hi = max(start, offset), min(end, offset + len(piece))
            if lo < hi:
                out[lo - start:hi - start] = piece[lo - offset:hi - offset]
        return bytes(out)


class GnNoteServer(ThreadingHTTPServer):
    """``ThreadingHTTPServer`` carrying the static root and a quiet flag."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: Tuple[str, int], root: Optional[Path] = None,
                 quiet: bool = False, max_batch_upload: int = MAX_BATCH_UPLOAD):
        super().__init__(address, GnNoteHandler)
        self.root = Path(root) if root is not None else default_root()
        self.quiet = quiet
        self.max_batch_upload = int(max_batch_upload)


def make_server(host: str = "127.0.0.1", port: int = 8000, root: Optional[Path] = None,
                quiet: bool = False, max_batch_upload: int = MAX_BATCH_UPLOAD) -> GnNoteServer:
    """Create (but do not start) a server; ``port=0`` picks a free port."""
    return GnNoteServer((host, port), root=root, quiet=quiet, max_batch_upload=max_batch_upload)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m gnnote.server",
        description="Serve the gnnote web UI and the POST /api/convert and /api/batch endpoints.")
    parser.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="TCP port (default 8000)")
    parser.add_argument("--dist", default=None,
                        help="directory with the static UI (default: dist/ if present, else web/)")
    parser.add_argument("--quiet", action="store_true", help="do not log requests")
    parser.add_argument("--max-batch-upload", type=int, default=MAX_BATCH_UPLOAD // (1024 * 1024), metavar="MB",
                        help="largest request body of POST /api/batch in MB, spooled to a temporary file "
                             f"(default {MAX_BATCH_UPLOAD // (1024 * 1024)})")
    args = parser.parse_args(argv)
    root = Path(args.dist) if args.dist else default_root()
    if not root.is_dir():
        print(f"gnnote.server: static directory not found: {root}", file=sys.stderr)
        return 2
    server = make_server(args.host, args.port, root, quiet=args.quiet,
                         max_batch_upload=max(args.max_batch_upload, 1) * 1024 * 1024)
    host, port = server.server_address[0], server.server_address[1]
    print(f"gnnote {__version__} serving {root} on http://{host}:{port}/", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
