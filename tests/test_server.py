"""Tests for gnnote.server (stdlib HTTP server) and the project packaging metadata."""
from __future__ import annotations

import http.client
import io
import json
import os
import socket
import sys
import threading
import tomllib
import types
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple
from urllib.parse import quote

import pytest

from gnnote import __version__
from gnnote import server as srv

ROOT = Path(__file__).resolve().parent.parent


# --------------------------------------------------------------------------- fakes

class FakeOptions:
    def __init__(self, **kw: object):
        self.kw = kw


class FakeResult:
    def __init__(self, data: bytes, filename: str, warnings: List[str], stats: Dict[str, int]):
        self.data = data
        self.filename = filename
        self.warnings = warnings
        self.stats = stats
        self.source_format = "goodnotes"
        self.target_format = "notability"


def _fake_convert_module(calls: List[Tuple[bytes, str, FakeOptions]]) -> types.ModuleType:
    mod = types.ModuleType("gnnote.convert")

    def convert(data: bytes, filename: str, options: Optional[FakeOptions] = None) -> FakeResult:
        calls.append((data, filename, options))
        if filename.endswith(".bad"):
            raise ValueError("neither a .goodnotes nor a .note file")
        if filename.endswith(".boom"):
            raise RuntimeError("converter crashed")
        stem = filename.rsplit(".", 1)[0]
        return FakeResult(b"ZIP" + data[::-1], stem + ".note",
                          ["page 2: pencil strokes approximated", "titul čárka — ok"],
                          {"pages": 2, "strokes": 5})

    mod.Options = FakeOptions  # type: ignore[attr-defined]
    mod.convert = convert  # type: ignore[attr-defined]
    return mod


# --------------------------------------------------------------------------- fixtures

@pytest.fixture
def web_root(tmp_path: Path) -> Path:
    root = tmp_path / "dist"
    root.mkdir()
    (root / "index.html").write_text("<!doctype html><title>gnnote test</title>", encoding="utf-8")
    (root / "app.mjs").write_text("export const x = 1;\n", encoding="utf-8")
    (root / "styles.css").write_text("body{}", encoding="utf-8")
    (root / "pyodide").mkdir()
    (root / "pyodide" / "pyodide.asm.wasm").write_bytes(b"\0asm\1\0\0\0")
    (tmp_path / "secret.txt").write_text("nope", encoding="utf-8")
    return root


@pytest.fixture
def calls() -> List[Tuple[bytes, str, FakeOptions]]:
    return []


@pytest.fixture
def running(web_root: Path, calls: List[Tuple[bytes, str, FakeOptions]],
            monkeypatch: pytest.MonkeyPatch) -> Iterator[Tuple[str, int]]:
    monkeypatch.setitem(sys.modules, "gnnote.convert", _fake_convert_module(calls))
    server = srv.make_server("127.0.0.1", 0, web_root, quiet=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[0], server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _request(addr: Tuple[str, int], method: str, path: str, body: Optional[bytes] = None,
             headers: Optional[Dict[str, str]] = None) -> Tuple[int, http.client.HTTPMessage, bytes]:
    conn = http.client.HTTPConnection(addr[0], addr[1], timeout=10)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        return resp.status, resp.headers, resp.read()
    finally:
        conn.close()


def _multipart(fields: Dict[str, str], file: Optional[Tuple[str, str, bytes]],
               boundary: str = "----gnnoteBoundary42") -> Tuple[bytes, str]:
    out = io.BytesIO()
    for name, value in fields.items():
        out.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n".encode())
        out.write(value.encode("utf-8") + b"\r\n")
    if file is not None:
        name, filename, data = file
        out.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; "
                  f"filename=\"{filename}\"\r\nContent-Type: application/octet-stream\r\n\r\n".encode("utf-8"))
        out.write(data + b"\r\n")
    out.write(f"--{boundary}--\r\n".encode())
    return out.getvalue(), f"multipart/form-data; boundary={boundary}"


# --------------------------------------------------------------------------- multipart parser

def test_parse_multipart_fields_and_file() -> None:
    body, ctype = _multipart({"paper": "pdf", "title": "Poznámky"},
                             ("file", "My Notes.goodnotes", b"\x00\xff--not-a-boundary\r\n--x"))
    boundary = srv.multipart_boundary(ctype)
    assert boundary == b"----gnnoteBoundary42"
    parts = srv.parse_multipart(body, boundary)
    assert [p.name for p in parts] == ["paper", "title", "file"]
    assert parts[1].data.decode("utf-8") == "Poznámky"
    assert parts[2].filename == "My Notes.goodnotes"
    assert parts[2].content_type == "application/octet-stream"
    assert parts[2].data == b"\x00\xff--not-a-boundary\r\n--x"


def test_parse_multipart_quoted_boundary_and_escapes() -> None:
    assert srv.multipart_boundary('multipart/form-data; boundary="a b"') == b"a b"
    assert srv.multipart_boundary("application/json") is None
    assert srv.multipart_boundary(None) is None
    body = (b"--B\r\nContent-Disposition: form-data; name=\"file\"; filename=\"q\\\"x.note\"\r\n\r\n"
            b"data\r\n--B--\r\n")
    (part,) = srv.parse_multipart(body, b"B")
    assert part.filename == 'q"x.note'
    assert part.data == b"data"


def test_parse_multipart_rfc5987_filename_and_lf_only() -> None:
    body = (b"--B\nContent-Disposition: form-data; name=\"file\"; filename*=UTF-8''%C4%8Darka.note\n\n"
            b"abc\n--B--\n")
    (part,) = srv.parse_multipart(body, b"B")
    assert part.filename == "čarka.note"
    assert part.data == b"abc"


def test_parse_multipart_errors() -> None:
    with pytest.raises(srv.MultipartError):
        srv.parse_multipart(b"no boundary here", b"B")
    with pytest.raises(srv.MultipartError):
        srv.parse_multipart(b"--B\r\nContent-Disposition: form-data; name=\"x\"\r\n\r\nunterminated", b"B")
    assert srv.parse_multipart(b"--B--\r\n", b"B") == []


def test_build_options_validation() -> None:
    assert srv.build_options({}) == {}
    assert srv.build_options({"paper": "PDF", "pressure": "false", "simplify": "0.5", "title": " T "}) == {
        "paper": "pdf", "pressure": False, "simplify": 0.5, "title": "T"}
    assert srv.build_options({"pressure": "1"}) == {"pressure": True}
    for bad in ({"paper": "ruled"}, {"simplify": "abc"}, {"simplify": "-1"}, {"pressure": "maybe"}):
        with pytest.raises(ValueError):
            srv.build_options(bad)


def test_header_json_is_ascii_and_truncates() -> None:
    text = srv.header_json(["čárka", "line\nbreak"])
    assert text.isascii() and "\n" not in text
    assert json.loads(text) == ["čárka", "line\nbreak"]
    huge = ["w" * 1000] * 200
    truncated = json.loads(srv.header_json(huge))
    assert len(json.dumps(truncated)) <= srv.MAX_HEADER_JSON
    assert truncated[-1].startswith("...") and "omitted" in truncated[-1]


def test_content_disposition_non_ascii() -> None:
    assert srv.content_disposition("a.note") == 'attachment; filename="a.note"'
    value = srv.content_disposition('Poznámky "x".note')
    assert value.startswith('attachment; filename="Pozn_mky _x_.note"')
    assert "filename*=UTF-8''Pozn%C3%A1mky" in value
    assert "\n" not in value


def test_content_type_table() -> None:
    assert srv.content_type_for("worker.mjs").startswith("text/javascript")
    assert srv.content_type_for("app.js").startswith("text/javascript")
    assert srv.content_type_for("pyodide.asm.wasm") == "application/wasm"
    assert srv.content_type_for("gnnote.zip") == "application/zip"
    assert srv.content_type_for("version.json").startswith("application/json")
    assert srv.content_type_for("index.html").startswith("text/html")
    assert srv.content_type_for("styles.css").startswith("text/css")
    assert srv.content_type_for("icon.svg") == "image/svg+xml"
    assert srv.content_type_for("unknown.xyz123") == "application/octet-stream"


# --------------------------------------------------------------------------- HTTP

def test_health(running: Tuple[str, int]) -> None:
    status, headers, body = _request(running, "GET", "/api/health")
    assert status == 200
    assert headers["Content-Type"].startswith("application/json")
    from gnnote.formats import formats_info
    assert json.loads(body) == {"ok": True, "version": __version__, "maxUpload": srv.MAX_UPLOAD,
                                "maxBatchUpload": srv.MAX_BATCH_UPLOAD, "batch": True, "formats": formats_info()}


def test_static_index_and_mime(running: Tuple[str, int]) -> None:
    status, headers, body = _request(running, "GET", "/")
    assert status == 200 and b"gnnote test" in body
    assert headers["Content-Type"].startswith("text/html")
    status, headers, body = _request(running, "GET", "/index.html")
    assert status == 200
    status, headers, body = _request(running, "GET", "/app.mjs")
    assert status == 200
    assert headers["Content-Type"].startswith("text/javascript")
    assert body == b"export const x = 1;\n"
    status, headers, _ = _request(running, "GET", "/pyodide/pyodide.asm.wasm")
    assert status == 200 and headers["Content-Type"] == "application/wasm"
    assert "max-age" in headers["Cache-Control"]
    assert "Cross-Origin-Opener-Policy" not in headers
    assert "Cross-Origin-Embedder-Policy" not in headers


def test_static_head_and_404(running: Tuple[str, int]) -> None:
    status, headers, body = _request(running, "HEAD", "/app.mjs")
    assert status == 200 and body == b"" and headers["Content-Length"] == "20"
    status, _, _ = _request(running, "GET", "/missing.js")
    assert status == 404
    status, _, _ = _request(running, "GET", "/pyodide/")
    assert status == 404
    status, _, body = _request(running, "GET", "/api/nothing")
    assert status == 404 and json.loads(body)["error"]


def test_static_path_traversal_blocked(running: Tuple[str, int]) -> None:
    for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/pyodide/../../secret.txt"):
        status, _, body = _request(running, "GET", path)
        assert status == 404, path
        assert b"nope" not in body


def test_version_json_generated_when_missing(running: Tuple[str, int], web_root: Path) -> None:
    status, headers, body = _request(running, "GET", "/version.json")
    assert status == 200 and json.loads(body)["version"] == __version__
    (web_root / "version.json").write_text('{"version": "from-disk"}', encoding="utf-8")
    status, headers, body = _request(running, "GET", "/version.json")
    assert status == 200 and json.loads(body)["version"] == "from-disk"


def test_gnnote_zip_built_from_package(running: Tuple[str, int]) -> None:
    status, headers, body = _request(running, "GET", "/gnnote.zip")
    assert status == 200 and headers["Content-Type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(body)) as zf:
        names = zf.namelist()
        assert "gnnote/__init__.py" in names
        assert "gnnote/server.py" in names
        assert "gnnote/model.py" in names
        assert all(n.startswith("gnnote/") for n in names)
        assert "gnnote/pdf/fonts/DejaVuSans-subset.ttf" in names  # package data travels too
        assert not any("__pycache__" in n or n.endswith((".pyc", ".pyo")) for n in names)
        assert f'__version__ = "{__version__}"' in zf.read("gnnote/__init__.py").decode("utf-8")
    # cached: identical bytes the second time
    status2, _, body2 = _request(running, "GET", "/gnnote.zip")
    assert status2 == 200 and body2 == body


def test_convert_roundtrip_headers(running: Tuple[str, int],
                                   calls: List[Tuple[bytes, str, FakeOptions]]) -> None:
    payload = b"PK\x03\x04fake goodnotes bytes \x00\xff"
    body, ctype = _multipart({"title": "Môj zošit"},
                             ("file", "Poznámky.goodnotes", payload))
    status, headers, out = _request(
        running, "POST", "/api/convert?paper=pdf&pressure=0&simplify=1.5",
        body, {"Content-Type": ctype, "Content-Length": str(len(body))})
    assert status == 200, out
    assert out == b"ZIP" + payload[::-1]
    assert headers["Content-Type"] == "application/octet-stream"
    disposition = headers["Content-Disposition"]
    assert disposition.startswith("attachment;")
    assert "filename*=UTF-8''Pozn%C3%A1mky.note" in disposition
    assert disposition.isascii()
    warnings = headers["X-GnNote-Warnings"]
    assert warnings.isascii()
    assert json.loads(warnings) == ["page 2: pencil strokes approximated", "titul čárka — ok"]
    assert json.loads(headers["X-GnNote-Stats"]) == {"pages": 2, "strokes": 5}
    assert headers["X-GnNote-Source-Format"] == "goodnotes"
    assert headers["X-GnNote-Target-Format"] == "notability"
    assert len(calls) == 1
    data, filename, options = calls[0]
    assert data == payload and filename == "Poznámky.goodnotes"
    assert options.kw == {"paper": "pdf", "pressure": False, "simplify": 1.5, "title": "Môj zošit"}


def test_convert_form_fields_override_query(running: Tuple[str, int],
                                            calls: List[Tuple[bytes, str, FakeOptions]]) -> None:
    body, ctype = _multipart({"paper": "plain", "pressure": "true"}, ("file", "a.note", b"x"))
    status, _, _ = _request(running, "POST", "/api/convert?paper=pdf&pressure=false", body,
                            {"Content-Type": ctype, "Content-Length": str(len(body))})
    assert status == 200
    assert calls[0][2].kw == {"paper": "plain", "pressure": True}


def test_convert_bad_requests(running: Tuple[str, int]) -> None:
    # no file part
    body, ctype = _multipart({"paper": "plain"}, None)
    status, headers, out = _request(running, "POST", "/api/convert", body,
                                    {"Content-Type": ctype, "Content-Length": str(len(body))})
    assert status == 400 and headers["Content-Type"].startswith("application/json")
    assert "file" in json.loads(out)["error"]
    # bad option
    body, ctype = _multipart({"simplify": "lots"}, ("file", "a.goodnotes", b"x"))
    status, _, out = _request(running, "POST", "/api/convert", body,
                              {"Content-Type": ctype, "Content-Length": str(len(body))})
    assert status == 400 and "simplify" in json.loads(out)["error"]
    # not multipart
    status, _, out = _request(running, "POST", "/api/convert", b"{}",
                              {"Content-Type": "application/json", "Content-Length": "2"})
    assert status == 400 and "multipart" in json.loads(out)["error"]
    # malformed multipart
    status, _, out = _request(running, "POST", "/api/convert", b"garbage",
                              {"Content-Type": "multipart/form-data; boundary=B", "Content-Length": "7"})
    assert status == 400 and "multipart" in json.loads(out)["error"]
    # converter says the input is invalid -> 400 with the message
    body, ctype = _multipart({}, ("file", "weird.bad", b"x"))
    status, _, out = _request(running, "POST", "/api/convert", body,
                              {"Content-Type": ctype, "Content-Length": str(len(body))})
    assert status == 400 and json.loads(out)["error"] == "neither a .goodnotes nor a .note file"
    # converter crashes -> 500 JSON with traceback
    body, ctype = _multipart({}, ("file", "weird.boom", b"x"))
    status, _, out = _request(running, "POST", "/api/convert", body,
                              {"Content-Type": ctype, "Content-Length": str(len(body))})
    assert status == 500
    payload = json.loads(out)
    assert "converter crashed" in payload["error"] and "Traceback" in payload["traceback"]
    # wrong endpoint
    status, _, _ = _request(running, "POST", "/api/other", b"", {"Content-Length": "0"})
    assert status == 404


def test_convert_too_large_rejected_before_reading(running: Tuple[str, int]) -> None:
    huge = srv.MAX_UPLOAD + 1
    with socket.create_connection(running, timeout=10) as sock:
        request = (f"POST /api/convert HTTP/1.1\r\nHost: localhost\r\n"
                   f"Content-Type: multipart/form-data; boundary=B\r\n"
                   f"Content-Length: {huge}\r\n\r\n").encode()
        sock.sendall(request)
        sock.sendall(b"--B\r\n")  # only a few bytes; the server must answer without the rest
        sock.settimeout(10)
        chunks = []
        while True:
            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                break
            if not chunk:
                break
            chunks.append(chunk)
            if b"\r\n\r\n" in b"".join(chunks):
                head, _, rest = b"".join(chunks).partition(b"\r\n\r\n")
                length = int([h for h in head.split(b"\r\n") if h.lower().startswith(b"content-length")][0].split(b":")[1])
                if len(rest) >= length:
                    break
    raw = b"".join(chunks)
    assert raw.startswith(b"HTTP/1.1 413")
    assert b'"status": 413' in raw


def test_converter_missing_gives_503(web_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(srv, "import_convert_module",
                        lambda: (_ for _ in ()).throw(ImportError("no module named gnnote.convert")))
    server = srv.make_server("127.0.0.1", 0, web_root, quiet=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        body, ctype = _multipart({}, ("file", "a.note", b"x"))
        status, _, out = _request(server.server_address, "POST", "/api/convert", body,
                                  {"Content-Type": ctype, "Content-Length": str(len(body))})
        assert status == 503 and "converter not available" in json.loads(out)["error"]
    finally:
        server.shutdown()
        server.server_close()


def test_main_rejects_missing_dist(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert srv.main(["--dist", str(tmp_path / "nowhere")]) == 2
    assert "not found" in capsys.readouterr().err


def test_default_root_points_at_web_or_dist() -> None:
    root = srv.default_root()
    assert root.name in ("dist", "web")
    assert root.parent == ROOT


# --------------------------------------------------------------------------- packaging

def test_pyproject_metadata() -> None:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["name"] == "gnnote"
    assert "version" in data["project"]["dynamic"]
    assert data["tool"]["setuptools"]["dynamic"]["version"] == {"attr": "gnnote.__version__"}
    assert data["project"]["scripts"]["gnnote"] == "gnnote.cli:main"
    assert data["project"]["dependencies"] == []
    assert any(dep.startswith("pytest") for dep in data["project"]["optional-dependencies"]["test"])
    assert data["tool"]["pytest"]["ini_options"]["pythonpath"] == ["."]
    assert data["tool"]["pytest"]["ini_options"]["testpaths"] == ["tests"]


def test_main_module_delegates_to_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    import gnnote.__main__ as entry

    seen: List[object] = []
    fake_cli = types.ModuleType("gnnote.cli")

    def main(argv: Optional[List[str]] = None) -> int:
        seen.append(argv)
        return 3

    fake_cli.main = main  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "gnnote.cli", fake_cli)
    assert entry.main(["info", "x.note"]) == 3
    assert seen == [["info", "x.note"]]


# --------------------------------------------------------------------------- real converter

@pytest.fixture
def real_server(web_root: Path) -> Iterator[Tuple[str, int]]:
    """A live server using the real ``gnnote.convert`` (no fake in ``sys.modules``)."""
    import gnnote.convert as real_module
    assert getattr(real_module, "__file__", None), "a fake gnnote.convert leaked into sys.modules"
    server = srv.make_server("127.0.0.1", 0, web_root, quiet=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[0], server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _tiny_note() -> bytes:
    """A one-page Notability note with two strokes and a text box built by our own writer."""
    from gnnote.model import Document, Page, Point, Stroke, TextBox
    from gnnote.notability.writer import write_note

    page = Page(612.0, 803.25)
    page.strokes.append(Stroke([Point(50, 50, 2.0), Point(120, 90, 2.5), Point(200, 50, 2.0)], width=2.0))
    page.strokes.append(Stroke([Point(60, 300, 8.0), Point(260, 300, 8.0)], color=(1.0, 0.9, 0.0, 0.42),
                               kind="highlighter", width=8.0))
    page.texts.append(TextBox(40, 400, 200, 40, "Ahoj, svet"))
    return write_note(Document(title="Mini", pages=[page], source_format="notability"), None)


def test_convert_real_note_over_http(real_server: Tuple[str, int]) -> None:
    from gnnote.convert import detect_format
    from gnnote.goodnotes.reader import read_goodnotes

    note = _tiny_note()
    body, ctype = _multipart({}, ("file", "Mini.note", note))
    status, headers, out = _request(
        real_server, "POST", "/api/convert?paper=plain&pressure=true&simplify=0",
        body, {"Content-Type": ctype, "Content-Length": str(len(body))})
    assert status == 200, out[:300]
    assert headers["X-GnNote-Source-Format"] == "notability"
    assert headers["X-GnNote-Target-Format"] == "goodnotes"
    assert 'filename="Mini.goodnotes"' in headers["Content-Disposition"]
    stats = json.loads(headers["X-GnNote-Stats"])
    assert stats == {"pages": 1, "strokes": 2, "images": 0, "texts": 1, "pdfs": 0}
    assert isinstance(json.loads(headers["X-GnNote-Warnings"]), list)
    assert detect_format("Mini.goodnotes", out) == "goodnotes"
    back = read_goodnotes(out)
    assert back.title == "Mini"
    assert [len(p.strokes) for p in back.pages] == [2]
    assert back.pages[0].strokes[1].kind == "highlighter"
    assert back.pages[0].texts[0].text == "Ahoj, svet"
    assert back.pages[0].template_is_builtin  # gnnote paper is stock paper when read back

    # the other direction over the same server: GoodNotes bytes come back as a .note
    body2, ctype2 = _multipart({"title": "Renamed"}, ("file", "Mini.goodnotes", out))
    status2, headers2, out2 = _request(
        real_server, "POST", "/api/convert", body2,
        {"Content-Type": ctype2, "Content-Length": str(len(body2))})
    assert status2 == 200, out2[:300]
    assert headers2["X-GnNote-Target-Format"] == "notability"
    from gnnote.notability.reader import read_note
    again = read_note(out2)
    assert again.title == "Renamed" and sum(len(p.strokes) for p in again.pages) == 2

    # invalid options and non-files are 400s from the real module too
    status3, _h3, out3 = _request(
        real_server, "POST", "/api/convert?paper=lined", body,
        {"Content-Type": ctype, "Content-Length": str(len(body))})
    assert status3 == 400 and "paper" in json.loads(out3)["error"]
    body4, ctype4 = _multipart({}, ("file", "junk.note", b"not a zip at all"))
    status4, _h4, out4 = _request(
        real_server, "POST", "/api/convert", body4,
        {"Content-Type": ctype4, "Content-Length": str(len(body4))})
    assert status4 == 400 and json.loads(out4)["status"] == 400


# --------------------------------------------------------------------------- POST /api/batch

def _multipart_files(fields: Dict[str, str], files: List[Tuple[str, str, bytes]],
                     boundary: str = "----gnnoteBatch7") -> Tuple[bytes, str]:
    """A multipart body with several file parts ``(field name, filename, data)``."""
    out = io.BytesIO()
    for name, value in fields.items():
        out.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n".encode())
        out.write(value.encode("utf-8") + b"\r\n")
    for name, filename, data in files:
        if filename.isascii():
            escaped = filename.replace("\\", "\\\\")  # a quoted-string escapes backslashes
            disposition = f'form-data; name="{name}"; filename="{escaped}"'
        else:
            disposition = f"form-data; name=\"{name}\"; filename*=UTF-8''{quote(filename, safe='')}"
        out.write(f"--{boundary}\r\nContent-Disposition: {disposition}\r\n"
                  "Content-Type: application/octet-stream\r\n\r\n".encode("utf-8"))
        out.write(data + b"\r\n")
    out.write(f"--{boundary}--\r\n".encode())
    return out.getvalue(), f"multipart/form-data; boundary={boundary}"


def _post(addr: Tuple[str, int], path: str, body: bytes, ctype: str) -> Tuple[int, http.client.HTTPMessage, bytes]:
    return _request(addr, "POST", path, body, {"Content-Type": ctype, "Content-Length": str(len(body))})


def _tiny_goodnotes() -> bytes:
    from gnnote.convert import Options
    from gnnote.goodnotes.writer import write_goodnotes
    from gnnote.model import Document, Page, Point, Stroke

    page = Page(455.04, 588.45)
    page.strokes.append(Stroke([Point(30, 30, 2.0), Point(90, 70, 2.0)], width=2.0))
    return write_goodnotes(Document(title="G", pages=[page]), Options())


def _zip_bytes(members: Dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_batch_zip_upload(real_server: Tuple[str, int]) -> None:
    from gnnote.notability.reader import read_note

    archive = _zip_bytes({"Notes/Bio/Lecture.goodnotes": _tiny_goodnotes(), "Notes/Bio/Mini.note": _tiny_note(),
                          "Notes/broken.goodnotes": b"PK\x03\x04 nope", "Notes/readme.txt": b"x",
                          "Notes/export.pdf": b"%PDF-1.4"})
    body, ctype = _multipart_files({"to": "notability"}, [("file", "Notes.zip", archive)])
    status, headers, out = _post(real_server, "/api/batch", body, ctype)
    assert status == 200, out[:300]
    assert headers["Content-Type"] == "application/zip" and int(headers["Content-Length"]) == len(out)
    assert 'filename="Notes (Notability).zip"' in headers["Content-Disposition"]
    assert headers["X-GnNote-Filename"] == "Notes%20%28Notability%29.zip"
    totals = json.loads(headers["X-GnNote-Batch-Totals"])
    assert totals == {"items": 3, "converted": 1, "copied": 1, "failed": 1, "notProcessed": 0, "skippedFiles": 2,
                      "ignored": 0}
    items = json.loads(headers["X-GnNote-Batch-Items"])
    assert [(i["path"], i["status"], i["output"], i["code"]) for i in items] == [
        ("Notes/Bio/Lecture.goodnotes", "converted", "Notes/Bio/Lecture.note", None),
        ("Notes/Bio/Mini.note", "copied", "Notes/Bio/Mini.note", None),
        ("Notes/broken.goodnotes", "failed", None, "invalid")]
    assert headers["X-GnNote-Batch-Items"].isascii()
    zf = zipfile.ZipFile(io.BytesIO(out))
    assert zf.namelist() == ["Notes/Bio/Lecture.note", "Notes/Bio/Mini.note", "gnnote-report.txt"]
    assert read_note(zf.read("Notes/Bio/Lecture.note")).title == "G"
    assert zf.read("Notes/Bio/Mini.note") == _tiny_note() or read_note(zf.read("Notes/Bio/Mini.note")).title == "Mini"
    report = zf.read("gnnote-report.txt").decode()
    assert "FAILED     Notes/broken.goodnotes" in report and report.rstrip().endswith("2 files skipped")
    # include_pdf, name and the target as query parameters (form fields would win over them)
    body, ctype = _multipart_files({}, [("file", "Notes.zip", archive)])
    status, headers, out = _post(real_server, "/api/batch?include_pdf=1&name=Moje%20pozn%C3%A1mky&to=goodnotes",
                                 body, ctype)
    assert status == 200
    # the damaged .goodnotes is copied unchanged now (copies are never parsed); the fake PDF fails
    statuses = {i["path"]: i["status"] for i in json.loads(headers["X-GnNote-Batch-Items"])}
    assert statuses == {"Notes/Bio/Lecture.goodnotes": "copied", "Notes/Bio/Mini.note": "converted",
                        "Notes/broken.goodnotes": "copied", "Notes/export.pdf": "failed"}
    assert "filename*=UTF-8''Moje%20pozn%C3%A1mky%20%28GoodNotes%29.zip" in headers["Content-Disposition"]


def test_batch_folder_upload(real_server: Tuple[str, int]) -> None:
    files = [("files", "Folder/Bio/Lecture.goodnotes", _tiny_goodnotes()),
             ("files", "Folder/Fyzika/Poznámky.note", _tiny_note()),
             ("files", "Folder\\Win\\x.goodnotes", _tiny_goodnotes()),
             ("files", "Folder/.DS_Store", b"x")]
    body, ctype = _multipart_files({}, files)
    status, headers, out = _post(real_server, "/api/batch", body, ctype)
    assert status == 200, out[:300]
    assert 'filename="Folder (converted).zip"' in headers["Content-Disposition"]
    zf = zipfile.ZipFile(io.BytesIO(out))
    assert zf.namelist() == ["Folder/Bio/Lecture.note", "Folder/Fyzika/Poznámky.goodnotes", "Folder/Win/x.note",
                             "gnnote-report.txt"]
    assert json.loads(headers["X-GnNote-Batch-Totals"])["ignored"] == 1
    # one file part that is a single note (not a .zip) is a folder of one note
    body, ctype = _multipart_files({"to": "notability"}, [("file", "Lecture.goodnotes", _tiny_goodnotes())])
    status, headers, out = _post(real_server, "/api/batch", body, ctype)
    assert status == 200 and zipfile.ZipFile(io.BytesIO(out)).namelist() == ["Lecture.note", "gnnote-report.txt"]
    assert 'filename="Lecture.goodnotes (Notability).zip"' in headers["Content-Disposition"]


def test_batch_reads_dos_names_in_the_users_code_page(real_server: Tuple[str, int]) -> None:
    """``lang`` (the page's and the browser's languages) or ``Accept-Language`` choose the
    code page of names a ZIP does not mark as UTF-8 (Windows' "Compressed folder")."""
    from gnnote.server import accept_languages
    from tests.rawzip_builder import raw_zip

    archive = raw_zip([("Ľubica.goodnotes".encode("cp852"), _tiny_goodnotes())])
    body, ctype = _multipart_files({"to": "notability"}, [("file", "Notes.zip", archive)])

    def names(path: str, headers: Optional[Dict[str, str]] = None) -> List[str]:
        status, _h, out = _request(real_server, "POST", path, body,
                                   {"Content-Type": ctype, "Content-Length": str(len(body)), **(headers or {})})
        assert status == 200, out[:300]
        return zipfile.ZipFile(io.BytesIO(out)).namelist()

    assert names("/api/batch") == ["òubica.note", "gnnote-report.txt"]
    assert names("/api/batch?lang=sk,en-US") == ["Ľubica.note", "gnnote-report.txt"]
    assert names("/api/batch", {"Accept-Language": "sk-SK,sk;q=0.9,en;q=0.8"}) == ["Ľubica.note", "gnnote-report.txt"]
    # the page's language comes first: English (437) settles the tie before the browser's Slovak
    assert names("/api/batch?lang=en", {"Accept-Language": "sk"}) == ["òubica.note", "gnnote-report.txt"]
    assert accept_languages("en;q=0.5, uk, *;q=0.1, de;q=0, x;q=abc") == ["uk", "en"]
    assert accept_languages("") == [] and len(accept_languages("sk," * 1000)) <= 16


def test_batch_bad_requests(real_server: Tuple[str, int]) -> None:
    body, ctype = _multipart_files({"to": "notability"}, [])
    status, _h, out = _post(real_server, "/api/batch", body, ctype)
    assert status == 400 and "missing file parts" in json.loads(out)["error"]
    body, ctype = _multipart_files({}, [("file", "bad.zip", b"not a zip")])
    status, _h, out = _post(real_server, "/api/batch", body, ctype)
    assert status == 400 and "not a readable ZIP archive" in json.loads(out)["error"]
    body, ctype = _multipart_files({"to": "collanote"}, [("file", "a.goodnotes", b"x")])
    status, _h, out = _post(real_server, "/api/batch", body, ctype)
    assert status == 400 and "can be read but not written" in json.loads(out)["error"]
    body, ctype = _multipart_files({"include_pdf": "maybe"}, [("file", "a.goodnotes", b"x")])
    status, _h, out = _post(real_server, "/api/batch", body, ctype)
    assert status == 400 and "boolean" in json.loads(out)["error"]
    body, ctype = _multipart_files({"title": "x" * (srv.MAX_FIELD_BYTES + 1)}, [("file", "a.goodnotes", b"x")])
    status, _h, out = _post(real_server, "/api/batch", body, ctype)
    assert status == 400 and "too long" in json.loads(out)["error"]
    status, _h, out = _post(real_server, "/api/batch", b"{}", "application/json")
    assert status == 400 and "multipart" in json.loads(out)["error"]
    status, _h, out = _post(real_server, "/api/batch", b"garbage", "multipart/form-data; boundary=B")
    assert status == 400 and "malformed multipart" in json.loads(out)["error"]
    status, _h, out = _request(real_server, "POST", "/api/batch", b"", {"Content-Length": "0"})
    assert status == 400
    status, _h, out = _request(real_server, "GET", "/api/batch")
    assert status == 404


def test_batch_too_large_rejected_before_reading(web_root: Path) -> None:
    server = srv.make_server("127.0.0.1", 0, web_root, quiet=True, max_batch_upload=1000)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, _h, out = _request(server.server_address, "GET", "/api/health")
        assert json.loads(out)["maxBatchUpload"] == 1000
        with socket.create_connection(server.server_address, timeout=10) as sock:
            sock.sendall(b"POST /api/batch HTTP/1.1\r\nHost: localhost\r\nContent-Type: multipart/form-data; "
                         b"boundary=B\r\nContent-Length: 1001\r\n\r\n--B\r\n")
            raw = b""
            while b"\r\n\r\n" not in raw or not raw.rstrip().endswith(b"}"):
                chunk = sock.recv(65536)
                if not chunk:
                    break
                raw += chunk
        assert raw.startswith(b"HTTP/1.1 413") and b"upload larger than 0 MB" in raw
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_batch_spools_the_upload_and_the_output(real_server: Tuple[str, int], monkeypatch: pytest.MonkeyPatch) -> None:
    import tempfile

    opened: List[object] = []
    real = tempfile.TemporaryFile

    def recording(*args: object, **kwargs: object) -> object:
        handle = real(*args, **kwargs)  # type: ignore[arg-type]
        opened.append(handle)
        return handle

    monkeypatch.setattr(srv.tempfile, "TemporaryFile", recording)
    body, ctype = _multipart_files({}, [("file", "Notes.zip", _zip_bytes({"a.goodnotes": _tiny_goodnotes()}))])
    status, _h, out = _post(real_server, "/api/batch", body, ctype)
    assert status == 200 and zipfile.ZipFile(io.BytesIO(out)).namelist() == ["a.note", "gnnote-report.txt"]
    import time

    deadline = time.monotonic() + 5
    while not all(getattr(h, "closed", False) for h in opened) and time.monotonic() < deadline:
        time.sleep(0.02)  # the handler closes them right after the last byte went out
    assert len(opened) == 2 and all(getattr(h, "closed", False) for h in opened)


def test_batch_upload_that_cannot_be_stored(real_server: Tuple[str, int], monkeypatch: pytest.MonkeyPatch) -> None:
    class Full(io.BytesIO):
        def write(self, data: object) -> int:  # type: ignore[override]
            raise OSError(28, "No space left on device")

    monkeypatch.setattr(srv.tempfile, "TemporaryFile", lambda *a, **k: Full())
    body, ctype = _multipart_files({}, [("file", "Notes.zip", b"PK")])
    status, _h, out = _post(real_server, "/api/batch", body, ctype)
    assert status == 507 and "No space left on device" in json.loads(out)["error"]


def test_multipart_spans_over_a_file_mapping(tmp_path: Path) -> None:
    import mmap

    body, ctype = _multipart_files({"to": "pdf"}, [("files", "a/b.note", b"\x00--B\r\nx" * 1000),
                                                    ("files", "c.note", b"")])
    path = tmp_path / "body"
    path.write_bytes(body)
    boundary = srv.multipart_boundary(ctype)
    assert boundary is not None
    with open(path, "rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as mapped:
        spans = srv.multipart_spans(mapped, boundary, max_header=1024)
        assert [(n, f) for n, f, _c, _s, _e in spans] == [("to", None), ("files", "a/b.note"), ("files", "c.note")]
        assert [bytes(mapped[s:e]) for _n, _f, _c, s, e in spans] == [b"pdf", b"\x00--B\r\nx" * 1000, b""]
    assert [p.data for p in srv.parse_multipart(body, boundary)] == [b"pdf", b"\x00--B\r\nx" * 1000, b""]
    headerless = b"--B\r\nContent-Disposition: form-data; name=\"x\"" + b"y" * 5000 + b"\r\n\r\nv\r\n--B--\r\n"
    with pytest.raises(srv.MultipartError, match="header block"):
        srv.multipart_spans(headerless, b"B", max_header=1024)
    assert srv.multipart_spans(headerless, b"B")[0][0] == "x"


def test_header_json_names_what_was_left_out() -> None:
    items = [{"path": "p" * 500}] * 300
    text = srv.header_json(items, what="items")
    assert len(text) <= srv.MAX_HEADER_JSON and json.loads(text)[-1].endswith("more items omitted from the header")


# --------------------------------------------------------------------------- POST /api/classify

def _head_and_tail(data: bytes) -> Tuple[bytes, int, bytes]:
    """What web/app.js sends for a ZIP: 64 KB at the start and everything from the central
    directory (or the last 64 KB + end records, whichever starts earlier) to the end."""
    import struct

    pos = data.rfind(b"PK\x05\x06")
    cd_size, cd_offset = struct.unpack_from("<II", data, pos + 12)
    tail_offset = max(0, min(cd_offset, pos - cd_size, len(data) - (65536 + 22 + 76)))
    if tail_offset <= 65536:
        return data, len(data), b""
    return data[:65536], tail_offset, data[tail_offset:]


def _classify(addr: Tuple[str, int], data: bytes, name: str) -> Tuple[int, Dict[str, Any]]:
    head, tail_offset, tail = _head_and_tail(data)
    body, ctype = _multipart_files({"name": name}, [("head", "head", head), ("tail", "tail", tail)])
    status, _h, out = _post(addr, f"/api/classify?size={len(data)}&tail_offset={tail_offset}", body, ctype)
    return status, json.loads(out)


def test_classify_from_the_head_and_the_tail(real_server: Tuple[str, int]) -> None:
    filler = os.urandom(300 * 1024)
    archive = _zip_bytes({"Notes/a.goodnotes": _tiny_goodnotes(), "Notes/film.mp4": filler,
                          "Notes/b.note": _tiny_note()})
    head, tail_offset, tail = _head_and_tail(archive)
    assert len(head) + len(tail) < len(archive) // 2  # the members themselves are not sent
    assert _classify(real_server, archive, "Notes.zip") == (200, {"kind": "archive"})
    # one note (a Notability .note is a ZIP), and a OneNote-style notebook ZIP of one notebook
    assert _classify(real_server, _tiny_note(), "Mini.zip") == (200, {"kind": "note"})
    big_note = _zip_bytes({"Session.plist": b"bplist00", "Assets/film.bin": filler})  # an unzipped .note
    assert _classify(real_server, big_note, "Lecture.zip") == (200, {"kind": "note"})
    # a note extension in the name decides without reading anything
    status, out = _classify(real_server, archive, "Notes.goodnotes")
    assert (status, out) == (200, {"kind": "note"})


def test_classify_bad_requests(real_server: Tuple[str, int]) -> None:
    archive = _zip_bytes({"a.note": _tiny_note(), "b.note": _tiny_note()})
    body, ctype = _multipart_files({}, [("head", "head", archive)])
    status, _h, out = _post(real_server, "/api/classify?size=5", body, ctype)  # head longer than size
    assert status == 400 and "do not fit" in json.loads(out)["error"]
    status, _h, out = _post(real_server, f"/api/classify?size={len(archive)}&tail_offset=3", body, ctype)
    assert status == 400
    status, _h, out = _post(real_server, "/api/classify?size=x", body, ctype)
    assert status == 400 and "integers" in json.loads(out)["error"]
    body, ctype = _multipart_files({}, [])
    status, _h, out = _post(real_server, "/api/classify?size=10&tail_offset=10", body, ctype)
    assert status == 400 and "missing" in json.loads(out)["error"]
    status, _h, out = _post(real_server, "/api/classify", b"{}", "application/json")
    assert status == 400
    with socket.create_connection(real_server, timeout=10) as sock:
        sock.sendall((f"POST /api/classify HTTP/1.1\r\nHost: localhost\r\nContent-Type: multipart/form-data; "
                      f"boundary=B\r\nContent-Length: {srv.MAX_CLASSIFY_UPLOAD + 1}\r\n\r\n--B\r\n").encode())
        assert sock.recv(65536).startswith(b"HTTP/1.1 413")
    # garbage that is no ZIP: the single-file path will say what it is
    body, ctype = _multipart_files({}, [("head", "head", b"not a zip at all")])
    status, _h, out = _post(real_server, "/api/classify?size=16", body, ctype)
    assert (status, json.loads(out)) == (200, {"kind": "note"})


def test_sparse_read_fills_the_gap_with_zeros_and_refuses_huge_reads() -> None:
    read = srv.SparseRead(100, b"HEAD", 90, b"0123456789")
    assert read(0, 4) == b"HEAD"
    assert read(2, 8) == b"AD\0\0\0\0"
    assert read(88, 100) == b"\0\x000123456789"
    assert read(95, 200) == b"56789"
    with pytest.raises(OSError):
        srv.SparseRead(10 ** 12, b"", 10 ** 12, b"")(0, srv.MAX_CLASSIFY_UPLOAD + 1)


def test_multipart_spans_count_parts_and_fields_while_parsing() -> None:
    body, _ctype = _multipart_files({f"f{i}": "x" for i in range(5)}, [("file", f"{i}.note", b"x") for i in range(5)])
    assert len(srv.multipart_spans(body, b"----gnnoteBatch7")) == 10
    with pytest.raises(srv.MultipartError, match="more than 9 parts"):
        srv.multipart_spans(body, b"----gnnoteBatch7", max_parts=9)
    with pytest.raises(srv.MultipartError, match="more than 4 form fields"):
        srv.multipart_spans(body, b"----gnnoteBatch7", max_fields=4)
    assert len(srv.multipart_spans(body, b"----gnnoteBatch7", max_parts=10, max_fields=5)) == 10


def test_batch_refuses_too_many_parts_before_converting(real_server: Tuple[str, int],
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    from gnnote import batch

    fields = {f"x{i}": "1" for i in range(srv.MAX_BATCH_FIELDS + 1)}
    body, ctype = _multipart_files(fields, [("file", "a.goodnotes", _tiny_goodnotes())])
    status, _h, out = _post(real_server, "/api/batch", body, ctype)
    assert status == 400 and f"more than {srv.MAX_BATCH_FIELDS} form fields" in json.loads(out)["error"]
    import dataclasses

    @dataclasses.dataclass
    class Small(batch.Limits):
        max_members: int = 3

    monkeypatch.setattr(batch, "Limits", Small)
    converted: List[str] = []
    monkeypatch.setattr(batch, "convert", lambda *a, **k: converted.append("x"))
    body, ctype = _multipart_files({}, [("file", f"n{i}.goodnotes", b"x") for i in range(3 + srv.MAX_BATCH_FIELDS + 1)])
    status, _h, out = _post(real_server, "/api/batch", body, ctype)
    assert status == 400 and f"more than {3 + srv.MAX_BATCH_FIELDS} parts" in json.loads(out)["error"]
    assert converted == []


def _raw_response(sock: socket.socket) -> bytes:
    raw = b""
    while True:
        chunk = sock.recv(65536)
        if not chunk:
            return raw
        raw += chunk


def test_batch_stalled_upload_gets_408(web_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(srv.GnNoteHandler, "timeout", 0.5)
    server = srv.make_server("127.0.0.1", 0, web_root, quiet=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with socket.create_connection(server.server_address, timeout=10) as sock:
            sock.sendall(b"POST /api/batch HTTP/1.1\r\nHost: localhost\r\nContent-Type: multipart/form-data; "
                         b"boundary=B\r\nContent-Length: 1000\r\n\r\n--B\r\n")  # then nothing more
            raw = _raw_response(sock)
        assert raw.startswith(b"HTTP/1.1 408") and b"stalled" in raw
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_batch_stops_when_the_client_hangs_up(web_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cancel on the page aborts the upload request: the server stops between two notes instead
    of converting the whole upload for nobody."""
    import time

    from gnnote import batch

    calls: List[float] = []
    real_convert = batch.convert

    def slow(*args: Any, **kwargs: Any) -> Any:
        calls.append(time.monotonic())
        time.sleep(0.05)
        return real_convert(*args, **kwargs)

    monkeypatch.setattr(batch, "convert", slow)
    server = srv.make_server("127.0.0.1", 0, web_root, quiet=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        note = _tiny_goodnotes()
        body, ctype = _multipart_files({}, [("file", "Notes.zip", _zip_bytes({f"n{i}.goodnotes": note
                                                                               for i in range(200)}))])
        with socket.create_connection(server.server_address, timeout=10) as sock:
            sock.sendall(b"POST /api/batch HTTP/1.1\r\nHost: localhost\r\nContent-Type: " + ctype.encode() +
                         b"\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
            deadline = time.monotonic() + 30
            while not calls and time.monotonic() < deadline:
                time.sleep(0.01)
        # the socket is closed now: the batch must stop soon after
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            count = len(calls)
            time.sleep(0.5)
            if len(calls) == count:
                break
        assert 0 < len(calls) < 200
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
