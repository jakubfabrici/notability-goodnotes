# gnnote — design and module contract

Bidirectional converter between GoodNotes notebooks (`.goodnotes`) and Notability notes
(`.note`) that keeps handwriting **editable** in the target app, usable as a Python library,
a CLI, a browser page (Pyodide, no server) and a small self-hosted server.

This document is the contract between the modules. Byte-level facts live in the research
documents (`goodnotes-container.md`, `goodnotes-stroke.md`, `goodnotes-elements.md`,
`goodnotes-v35-binding.md`, `goodnotes-v35-strokes.md`, `goodnotes-v35-elements.md`,
`notability-format.md`, `ecosystem.md`); when they disagree with this file on a byte-level
detail, the research documents (including their "Critic additions") win.

## 1. Ground rules

* **Pure Python 3.11+ standard library only** at runtime (`zipfile`, `plistlib`, `struct`,
  `zlib`, `uuid`, `re`, `math`, `dataclasses`). The same package runs unchanged under Pyodide
  in the browser. Optional extras (numpy, Pillow) are never required.
* **MIT licence, clean-room.** Write from the research documents. Code from `inkterop`
  (MIT) may be adapted with attribution in `NOTICE.md`. Code from `goodparse`,
  `notability-to-svg` (GPL-3.0), `inkref` and Federwerk (no licence) must **not** be copied;
  those projects are only used as separate-process test oracles / documented facts.
* **Readers are tolerant, writers are strict.** Readers skip what they do not understand and
  record a warning on `Document.warnings`; writers emit exactly the byte shapes the research
  documents verified against app-written files. A damaged container (not a ZIP, a ZIP feature
  `zipfile` does not implement) is the one `ValueError`; nothing else escapes `read_*`.
* **Bounded decompression.** A crafted file must not cost unbounded memory or time: ZIP
  members above 256 MB (declared size) or beyond 1 GB per container are skipped with a
  warning before inflating; a record stream holds at most 200 000 records
  (`protobuf.MAX_RECORDS`); an Apple-LZ4 block may not produce more than its declared size
  (checked before every copy) and a stream not more than 256 MB; PDF Flate / LZW / RunLength
  streams stop at 128 MB (`pdfutil.MAX_STREAM_BYTES`, a `PdfError`); a Notability page width
  below 16 units falls back to the default and any content is clamped to page 10 000.
* **Units at the model boundary:** PDF points, origin top-left, y down, colours as RGBA floats
  0..1 (see `gnnote/model.py`). GoodNotes canvas units = points × 132/72; GoodNotes flat stroke
  width `W` = points × 2; Notability document coordinates = points × `W_doc / page_width_pt`.
* Every lossy step adds one human-readable warning (English, one line) via `Document.warn()`.
* No file written by the converter may embed a model identifier, the session URL or anything
  but the project name and version.

## 2. Package layout

```
gnnote/
  __init__.py            version
  model.py               Document / Page / Stroke / Image / TextBox / PdfBackground  (exists)
  geometry.py            chord-length Catmull-Rom fit (clamped handles), Bezier flattening, RDP, resampling
  protobuf.py            wire encode/decode, length-delimited record streams
  applelz4.py            Apple framed LZ4 (bv41/bv4-/bv4$): decode; encode all-literal (+ optional real compression)
  tpl.py                 Troy Hanson TPL images used by GoodNotes strokes: decode flat + ribbon + pencil, encode flat (+ ribbon experiment)
  pdfutil.py             page count / sizes / rotation / producer of a PDF; generate 1-page paper PDFs
  rtf.py                 Cocoa RTF parse -> (plain, runs) and generate
  goodnotes/__init__.py
  goodnotes/constants.py field numbers, member names and unit constants of the container
  goodnotes/reader.py    read_goodnotes(data: bytes) -> Document
  goodnotes/writer.py    write_goodnotes(doc: Document, options: Options | None = None) -> bytes
  notability/__init__.py x_inset(): the paper's left edge in document units (section 4.2)
  notability/keyedarchive.py   NSKeyedArchiver object-graph helpers (read)
  notability/archivebuilder.py NSKeyedArchiver object-graph builder (write)
  notability/reader.py   read_note(data: bytes) -> Document
  notability/writer.py   write_note(doc: Document, options: Options | None = None) -> bytes
  noteful/__init__.py    constants of the .noteful container (docs/noteful.md)
  noteful/ttv.py         tag-type-value records: bounded tolerant decoder, strict encoder
  noteful/reader.py      read_noteful(data: bytes) -> Document
  noteful/writer.py      write_noteful(doc: Document, options: Options | None = None) -> bytes
  pencilkit.py           Apple PencilKit PKDrawing -> neutral PKStroke list -> model strokes (app-neutral)
  collanote/__init__.py
  collanote/reader.py    read_cnote(data: bytes) -> Document   (CollaNote .cnote; read only, docs/collanote.md)
  readutil.py            bounded ZIP / JSON helpers shared by the other apps' readers
  nebo/bink.py           MyScript BINK ink -> strokes + tag table
  nebo/reader.py         read_nebo(data: bytes) -> Document            (MyScript Notes / Nebo, read only)
  flexcil/reader.py      read_flexcil(data: bytes, document=None) -> Document  (Flexcil .flx / .flex, read only)
  remarkable/scene.py    reMarkable v6 scene: tagged blocks, CRDT order, lines, glyphs, text
  remarkable/reader.py   read_remarkable(data: bytes) -> Document      (reMarkable .rmdoc / .rm, read only)
  samsungnotes/records.py  S-Pen SDK records: frames, bitfields, strings, delta-compressed stroke events
  samsungnotes/reader.py   read_sdocx(data: bytes) -> Document         (Samsung Notes .sdocx, read only)
  codecutil.py           helpers of the open-format codecs: image sniffing, polylines, bounded ZIP / inflate
  xournalpp/             Xournal++ .xopp / .xoj: reader.read_xopp, writer.write_xopp (docs/xournalpp.md)
  saber/                 Saber .sba / .sbn2 / .sbn: bson, reader.read_saber, writer.write_saber (docs/saber.md)
  excalidraw/            Excalidraw .excalidraw: reader.read_excalidraw, writer.write_excalidraw (docs/excalidraw.md)
  styluswrite/           Stylus Labs Write .svgz / .svg: svgpath (path data, transforms), reader.read_write_svg,
                         writer.write_write_svg (docs/styluswrite.md)
  onenote/               read only: common.py (bounded bytes, property sets), native.py (desktop
                         revision store), package.py (OneDrive packaging), schema.py, ink.py,
                         reader.py read_onenote(data: bytes) -> Document  (docs/onenote.md)
  sqliteutil.py          bounded read-only SQLite from bytes (deserialize, real tables only, quick_check, named columns)
  noteastic/reader.py    read_ntcbak(data: bytes) -> Document          (Noteastic .ntcbak, read only, experimental)
  formats.py             the format registry: id, name, extensions, content sniffer, reader / writer paths
  convert.py             detect_format, Options, ConvertResult, convert()
  batch.py               a folder / ZIP archive of notes -> one streamed output ZIP (section 10)
  browser.py             the browser worker's side of a batch: JSON in and out, JS read / chunk callbacks
  cli.py                 python -m gnnote
  server.py              stdlib HTTP server: static web UI + POST /api/convert, /api/batch, /api/classify
web/                     browser UI (Pyodide): index.html app.js worker.js styles.css i18n.js
scripts/build_web.py     builds dist/ (web/ + gnnote.zip [+ vendored pyodide])
tests/                   pytest; tests/e2e/ Playwright (node) end-to-end
docs/                    this file + research documents
Dockerfile, docker-compose.yml, .github/workflows/{ci,pages}.yml
```

## 3. Public API (frozen)

```python
# gnnote/convert.py
@dataclass
class Options:
    paper: str = "plain"        # "plain": built-in GoodNotes papers become Notability paper, pages scale to fit;
                                # "pdf": every page becomes a PDF-backed Notability page using the GoodNotes paper PDF
                                # (user-imported PDFs are ALWAYS carried as PDF backgrounds, whatever this says)
    pressure: bool = True       # Notability writer: per-anchor fractional widths (False -> constant width)
    simplify: float = 0.0       # RDP tolerance in pt applied to polylines before fitting (0 = off)
    ribbon: bool = False        # GoodNotes writer: experimental per-point-width ("ribbon") strokes
    title: Optional[str] = None # override the note / notebook name
    notability_page_width: float = 574.0   # pageWidthInDocumentCoordsKey written

@dataclass
class ConvertResult:
    data: bytes
    filename: str               # suggested output name, extension swapped
    source_format: str          # "goodnotes" | "notability"
    target_format: str
    warnings: List[str]
    stats: Dict[str, int]       # pages, strokes, images, texts, pdfs

def detect_format(filename: str, data: bytes) -> str      # raises ValueError if neither
def convert(data: bytes, filename: str, options: Optional[Options] = None) -> ConvertResult
def to_document(data: bytes, filename: str) -> Document  # read either format
```

Readers and writers (all take/return `bytes`, never paths):

```python
gnnote.goodnotes.reader.read_goodnotes(data: bytes) -> Document
gnnote.goodnotes.writer.write_goodnotes(doc: Document, options: Options) -> bytes
gnnote.notability.reader.read_note(data: bytes) -> Document
gnnote.notability.writer.write_note(doc: Document, options: Options) -> bytes
gnnote.noteful.reader.read_noteful(data: bytes) -> Document
gnnote.noteful.writer.write_noteful(doc: Document, options: Options) -> bytes   # Noteful: docs/noteful.md
gnnote.collanote.reader.read_cnote(data: bytes) -> Document          # no CollaNote writer
gnnote.pencilkit.parse_pkdrawing(data: bytes) -> PKDrawing            # version, inks, strokes, skipped counts
gnnote.pencilkit.decode_pkdrawing(data: bytes) -> List[PKStroke]
gnnote.pencilkit.to_model_stroke(stroke, scale=1.0, dx=0.0, dy=0.0) -> Optional[Stroke]
gnnote.nebo.reader.read_nebo(data: bytes) -> Document                 # read only
gnnote.flexcil.reader.read_flexcil(data: bytes, document=None) -> Document   # read only
gnnote.flexcil.reader.list_flexcil_documents(data: bytes) -> List[FlexcilEntry]
gnnote.remarkable.reader.read_remarkable(data: bytes) -> Document     # read only
gnnote.samsungnotes.reader.read_sdocx(data: bytes) -> Document        # read only
gnnote.onenote.reader.read_onenote(data: bytes) -> Document   # .one (both packagings) or a notebook .zip
gnnote.styluswrite.reader.read_write_svg(data: bytes) -> Document              # Write .svgz / .svg / .htm
gnnote.styluswrite.writer.write_write_svg(doc: Document, options: Options) -> bytes   # .svgz; docs/styluswrite.md
```

Every format is one entry of `gnnote/formats.py` (`FORMATS`): id, name, extensions, a content
sniffer and the reader / writer paths (`None` for a read-only app).

Primitives:

```python
# protobuf.py
class Field(NamedTuple): number: int; wire_type: int; value: Union[int, bytes]
def decode_message(data: bytes, max_fields: Optional[int] = None) -> List[Field]   # ValueError beyond max_fields
def decode_records(data: bytes) -> List[bytes]           # varint-length-prefixed record stream
def encode_records(records: Iterable[bytes]) -> bytes
def varint(n: int) -> bytes
def field_varint(num, n) / field_bytes(num, b) / field_fixed32(num, f: float) / field_fixed64(num, x) / field_message(num, body: bytes) -> bytes
def get(fields, number) -> Optional[Field]; def get_all(fields, number) -> List[Field]
def fixed32_float(field) -> float
# applelz4.py
def is_apple_lz4(data: bytes) -> bool
def decompress(data: bytes) -> bytes                     # bv41 (standard LZ4 block), bv4- (one u32 size + raw), bv4$ ; multi-block
def compress(data: bytes, level: int = 0) -> bytes       # level 0 = all-literal bv41 blocks of <= 32 KiB (GoodNotes 2026 framing); level 1 = greedy LZ4 (optional)
# tpl.py
@dataclass class FlatStroke: width: float; start: (x, y); quads: List[(cx, cy, ex, ey)]           # 'vuA(v)A(S(uu))A(S(uuuu))vA(f)'
@dataclass class RibbonStroke: points: List[(x, y, r)]; ...                                      # 'vA(v)A(u)A(u)...' legacy per-point radius
@dataclass class PencilStroke: ...                                                                 # '#21 == 25' layout, points + width
def decode(data: bytes) -> Union[FlatStroke, RibbonStroke, PencilStroke, None]   # None for the empty 62/67-byte header
def encode_flat(stroke: FlatStroke) -> bytes
# pdfutil.py
@dataclass class PdfPage: width: float; height: float; rotation: int        # width/height already rotated into display orientation
@dataclass class PdfInfo: pages: List[PdfPage]; producer: str; creator: str
def pdf_info(data: bytes) -> PdfInfo                      # xref tables, xref streams, object streams, inherited MediaBox/Rotate; regex fallback
def make_paper_pdf(width: float, height: float, style: str = "plain", color: (r,g,b) = (1,1,1), pitch: float = 16.0) -> bytes
# rtf.py
def parse_rtf(data: bytes) -> Tuple[str, List[TextRun]]  # cp1252 \'xx, \uN with \ucN, \fonttbl, \colortbl, \fsN (half-points), \b \i \ul \cfN \par \line
def make_rtf(text: str, runs: List[TextRun], font: str = "HelveticaNeue", size_half_points: int = 24, color: RGBA = black) -> bytes
```

## 4. Conversion rules (decided)

### 4.1 GoodNotes → model (`goodnotes/reader.py`)

* Pages: `index.notes.pb` members ordered by `#54.#4.#1` order keys (ASCII sort), minus
  `#56` deleted pages, falling back to index order. Title from `#30`/`#31`.
* Page size: the template PDF's page (`#2.#4` attachment, `#2.#5` 1-based page) via
  `pdfutil.pdf_info`; canvas scale from `#2.#8` (`scale = page_w_pt / canvas_w`); if the event
  is missing use `72/132` and warn.
* Background classification: built-in paper iff `#2.#9` matches the catalogue pattern **and**
  the attachment is a 1-page PDF produced by `svg2pdf` (`goodnotes-elements.md` §3.3) or by
  `gnnote` (paper generated by our own writer, §4.4, is stock paper too). Built-in
  → `Page.template_is_builtin = True`, `Page.paper` ∈ {plain, lined, grid, dotted} (lined when
  `#2.#7`/`#18` present; grid/dotted only if detectable, else plain; the detector counts thin
  rectangles drawn as `m l l l h f` paths (svg2pdf) and as `x y w h re` operators
  (`make_paper_pdf`), and `c` curves for dots, so our own lined/grid/dotted paper reads back
  with its style), the PDF is still stored in
  `Document.pdfs` and referenced by `Page.background` so the "pdf" paper option can use it.
  Otherwise → user PDF: `Page.background = PdfBackground(attachment_uuid, page_index)`.
* Strokes (`#7`): skip elements whose geometry has no points (`#3 = 1` tombstones). Flat format:
  quads → exact cubic Bezier chain (`c1 = P0 + 2/3(C−P0)`, `c2 = P1 + 2/3(C−P1)`), widths
  `W/2` pt at every anchor, `controls` set. Ribbon format: polyline with per-point width
  `2·r·72/132` pt, `controls = None`. Pencil (`#21 = 25`): polyline, width `2.5·W` pt, `pen =
  "pencil"`, warn once. `#5 = 1` → `kind = "highlighter"`. `#6` translation added to every point.
  `#3` absent → `pen = "ballpoint"`, `#3 = 1` → `"fountain"`, `#20 {#1 ""}` → `"marker"`.
  Colour from `#4` (missing components = 0.0). Canvas → pt by the page scale.
* Auto-shapes (`#9` present): emit as strokes sampled from the geometry (line, polyline, rect,
  ellipse at 64 points), width `#9.#15 / 2` pt. Straight-sided forms (line, polyline, rect)
  carry exact cubic handles at the thirds of every segment (`controls` set) so the Notability
  writer keeps their sides straight and corners sharp; the ellipse samples stay a polyline
  (`controls = None`, the Catmull-Rom fit is smooth there).
* Images (`#1`): placement `#2` (top-left + size, canvas units) → `Image`; raster bytes from the
  attachment; `fmt` sniffed. Crop/rotation: use `#3` only when it differs from `#2` and warn.
* Text boxes (`#8`): outer rect `#2` inset by `#10`; RTF `#6` → `TextBox` with runs; sizes
  (`\fsN/2`) are canvas units → pt.
* Unknown record kinds (`#20/#22` …) → warning with the field number, never an exception.

Rules added for the schema-25/35 files (`goodnotes-v35-binding.md`, `goodnotes-v35-elements.md`,
`goodnotes-v35-strokes.md`); where they differ from the bullets above, these win:

* Page binding: `P = N − 1` as a **128-bit integer with carry** (`...E450 → ...E44F`), events
  keyed by the exact page UUID; a 31-hex-digit prefix match is only the fallback for hand-made
  files. Event `#3` re-binds a page to another template exactly like `#54.#3.#1` (later events
  win, order key untouched). Attachment ids resolve through `index.attachments.pb`, then the
  `#6.#1 → #6.#2` storage alias, then `attachments/<id>`. Order keys are sorted bytewise; a page
  that has a key never falls back to index order. `Page.paper` is "lined/grid/dotted" only when
  the catalogue PDF draws it (or `#2.#18.#3` is present); `#7`/`#18.#2` alone mean blank paper.
* Shape fills (content kind `#9`, Test6–8): `Stroke(kind="fill", outline=[closed polygon],
  points=the polygon, color=#7 RGBA (alpha 0.1), width=0, pen=None)` inserted right after the
  last stroke of its outline element (`#5`); dropped when erased (`#14 = 1` / NaN bbox) or when
  the outline is not on the page (warning).
* Auto-shape `#9.#2 {P0, C, P1}` is one quadratic Bezier → a 2-anchor stroke with the elevated
  cubic handles; `#9.#1` lists are drawn as given (first == last = closed polygon, two identical
  points = a dot). Ribbon strokes whose flags contain 4/5 are `pen = "marker"` even without `#20`.
* Schema-35 text (content kind `#21`): runs from the Apple-LZ4 blob `#32.#1.#2`; `TextBox` at
  `(#20.#1 + inset) × k`, size `(box − 2 inset) × k × #20.#3`, font size `(run #40 or default
  #32.#5.#1.#40) × k × #20.#3`, colour from the run (default black), `rotation =
  degrees(#20.#2)` (clockwise, about the frame origin), `align = "center"` when `#3.#4 = 2`.
  Font family from the run or the default style; `#60 = −30` is read as bold (low confidence).
* Images: a `%PDF` attachment is a vector sticker → `Image(fmt="pdf")` sized by `#2` (1 PDF pt
  = 1 canvas unit). JPEGs get their EXIF orientation parsed (APP1, tag 0x0112): `#2` is the
  displayed box, `Image.rotation` = 90 / 180 / 270 says how the raw pixels must be turned to fill
  it (mirrored variants warn and keep the rotation). Never guess from aspect ratios.
* No warning for anything listed here; the only warning the schema-25/35 samples produce is the
  pencil approximation.

### 4.2 Model → Notability (`notability/writer.py`)

* Build the whole `Session.plist` object graph in code mirroring the Notability 10.4 template
  (`notability-format.md` Parts 3, 4, 6, 12). `sessionFormatVersion 5`, bundle version
  `"10.4"`, `pageWidthInDocumentCoordsKey = options.notability_page_width` (W).
* Page slots in order: a plain page occupies `H = 1.3125·W`; a PDF-backed page occupies
  `ceil(h·W/w)`. `y_offset(page_i) = Σ slots before it`.
  * `paper == "plain"` and the page has no user PDF: plain slot; scale = `W / page.width` but
    if `page.height·scale > H` use uniform scale `H / page.height` (warn once); no layout entry
    unless the note also contains PDF pages, in which case plain pages get the blank entry
    `{kPageLayoutPDFPageNumberKey: INT64_MAX}`.
  * `paper == "pdf"`, or the page has a user PDF (`not template_is_builtin`): PDF-backed slot.
    The PDF bytes go to `PDFs/<UUID>.pdf` (one file per distinct `pdf_id`), one `PDFFile`
    object per file (`pdfFileName, contentBoxVersion 1, highlights [], version_4_1_OrLater
    True, version 2, pageNumbers $null`), layout dict `{kPageLayoutPDFPageNumberKey: 1-based,
    kPageLayoutPDFFileKey: PDFFile, kPageLayoutPDFIsOriginalPageKey: True}`.
    `x_doc = x_inset + x_pt·W/w`, `y_doc = y_offset + y_pt·W/w`.
  * **x inset** (plain and PDF slots alike): Notability's paper starts at document
    `x_inset = −W·20/768` (2.6 % of W), not at 0 — its PDF export draws ink under the matrix
    `612/W 0 0 612/W 15.9375 …` (15.9375 = 612·20/768) and PDF backgrounds at x = 0
    (`notability-format.md` §5.1). `notability.x_inset(W)` is the single source of the value;
    the plain-page centring offset of a scaled-down page is added on top of it.
  * All-plain notes write no `pageLayoutArray` (the page count follows from the content; the
    path proven on the iPad) unless the last page is blank: then every page gets the blank
    entry `{kPageLayoutPDFPageNumberKey: INT64_MAX}` so trailing empty pages survive.
* Ink: one `InkedSpatialHash`. Each stroke: anchors + controls (fit with
  `geometry.polyline_to_bezier` when `controls is None`, after `geometry.simplify(options.simplify)`;
  the fit is a chord-length Catmull-Rom with every handle clamped to a third of its segment,
  so short segments after long ones do not hook or loop and a two-point stroke is an exact
  line — the RDP tolerance bounds the polyline, the fitted curve may deviate slightly more),
  `n = 1 + 3k` points, `k + 1` fractional widths = `width_i / base` clipped to [0.25, 4]
  (`base = median anchor width`, moved towards the extremes when the stroke's width range
  fits inside the clip but the median would not, e.g. fountain-pen tapers; all 1.0 when
  `options.pressure` is False), `curveswidth =
  base` in doc units, colour 4×uint8, `curvesstyles` 3 (pen/pencil) or 4 (highlighter; alpha
  forced to 0x6b), `eventTokens` −1. Strokes whose bbox is empty become a 0.5 pt dash.
* Images → `ImageMediaObject` (+ `Images/Image N.jpg|png`), text boxes → `TextBlockMediaObject`
  (Part 12 items 3–4); both are written only when present, with the class registrations the
  template needs. Highlighter behind text flag kept as in the template.
* Content the latest GoodNotes files add (`goodnotes-v35-elements.md`), decided 2026-10:
  * `Stroke.kind == "fill"` is dropped — Notability has no filled shapes — with **one** warning
    `"N shape fills dropped (Notability has no filled shapes)"` counting the whole document.
  * `Image.fmt == "pdf"` (vector stickers; also any image whose bytes start with `%PDF-`) is
    dropped with one warning `"N PDF images dropped (Notability images must be PNG or JPEG)"`.
  * `Image.rotation` and `TextBox.rotation` (degrees, clockwise) → `rotationDegrees` in
    **radians**. Notability rotates about the object's centre; the model's text box rotates
    about its top-left corner, so the writer moves `documentOrigin` to where a centre-pivot
    rotation puts that corner back (`text_origin_for_centre_pivot`). An EXIF-rotated JPEG
    (orientation ≠ 1) is written byte for byte with `rotationDegrees` from the model; whether
    Notability applies the EXIF orientation on top is unverified → one warning.
  * `TextBox.align` → the text store's `formattedStringTextAlignmentKey` (0 left, 1 centre,
    2 right); the note's own flow-text key stays 0.
* `metadata.plist` (new UUID, dates = now, name, subject "GoodNotes import" unless given),
  `Recordings/library.plist`, empty `Assets/ Images/ PDFs/ HandwritingIndex/` entries, white
  thumbnails 48×63 / 96×126 / 144×189 / 288×378 (RGB PNG via zlib). Member path prefix = note
  name; ZIP stored or deflated (both accepted).

### 4.3 Notability → model (`notability/reader.py`)

* Locate ink by walking root → `richText` → `'Handwriting Overlay'` → `SpatialHash` (never
  "first dict with curvespoints"). Handle `NS.objects` lists and `NS.object.N` dicts, strings
  as `str`/`NS.string`/`NS.bytes`, `$null`, UID indirection; bounds-check `curvesstyles`.
* Pages: `pageLayoutArray` (both key styles) + `pdfFiles` + `PDFs/` sizes (`pdfutil`), plain
  `H = 1.3125·W` (or `floor(W·11/8.5)` when `paperSize == 'letter'` and `staticWidth`); implicit
  plain pages after the layout. Assign a curve to the slot containing the y of its first anchor;
  clip nothing. Plain page size in pt = **612 × 803.25** (`scale_pt = 612 / W`); PDF page size =
  the PDF page's size (`scale_pt = w / W`). `x_pt = (x_doc − x_inset)·scale_pt` with the
  same `x_inset = −W·20/768` as the writer (§4.2), so margin ink at `x_doc = −14.5` lands on
  the paper's edge instead of outside the page. Text boxes lose the (5, 2) document-unit
  padding the writer adds (origin + padding, size − 2·padding), keeping the two codecs
  symmetric. `pageWidthInDocumentCoordsKey` below 16 units is treated as damage (default
  width, warning) and the page index of any content is clamped to 10 000 pages, so a
  corrupt width or coordinate cannot explode the page list.
* Curves → `Stroke` with `controls` (exact cubic chain) and per-anchor widths
  `curveswidth × fractional × scale_pt`; `curvesstyles` 4 or (styles absent and alpha < 255)
  → highlighter; 5 → `pen = "pencil"`; groups (`groupsArrays`) decoded recursively with their
  affine transform applied; dash styles and shape flags ignored (warn once each).
* `ImageMediaObject` → `Image` (file from `Images/`, `documentOrigin`, `unscaledContentSize`,
  rotation radians → degrees); `TextBlockMediaObject` → `TextBox`; non-empty flow text
  (`attributedString`) → one `TextBox` per page at the top of page 1 spanning `W − 2·36` pt,
  font size from the first run (warn: layout approximated).
* Recordings, stickers (`CanvasMediaObject`), `MathMediaObject` → warning, dropped.

### 4.4 Model → GoodNotes (`goodnotes/writer.py`)

Synthesise the full container (`goodnotes-container.md` §14 + Critic additions, inkterop's
event synthesis, inkref's confirmed stroke encoding):

* Members (deflate): `index.search.pb` (0 B), `index.notes.pb`, `notes/<N>` per page,
  `index.events.pb`, `thumbnail.jpg` (embedded constant small white baseline JPEG),
  `index.attachments.pb`, `attachments/<A>`, `schema.pb = 08 18`.
* IDs: uppercase UUID4 everywhere; page entity `P` ends in 0–E and notes layer `N = P` with the
  last hex digit + 1; one random 63-bit device id shared by all records and events; event
  sequence increasing; clocks `{#1 2, #2 random uint32}` identical in metadata `#2` and content
  `#15`; `#7 = {#1 {#1 draw-index, #2 nonce}}`.
* Events, in order: `#30` (constants as observed, title), `#6` per attachment (`#5` = byte
  size; `#12 = {#1 1, #2 1}` for PDFs, empty for rasters), `#2` per (PDF, page) (canvas =
  MediaBox × 11/6 as fixed32; built-in-style name `"<UUID>_standard_1_1 - White"` for generated
  paper, the plain filename for every carried PDF, including another app's stock template), `#54` per page (`#3.#1 = T`, `#4.#1` = order key
  `"43" + base36(i).rjust(4,"0")` using digits+uppercase so ASCII order = page order, `#17`
  constant colour block), `#105` per page (notes form without `#5`), `#10` current page =
  first page, `#102` per non-empty page.
* Paper: a page with a `PdfBackground` attaches that PDF once per `pdf_id` and binds `#2.#5` =
  page index + 1 (shared multi-page attachment; the research found no evidence GoodNotes needs
  per-page splitting). Otherwise `pdfutil.make_paper_pdf(width, height, paper)`.
* Strokes: flat format only (`tpl.encode_flat`), `#3` **absent**, `W = 2·width_pt` where
  `width_pt` = median anchor width (warn once when widths vary and `options.ribbon` is False),
  colour fixed32 RGBA omitting 0.0, highlighter → `#5 = 1` and alpha 0.5. Geometry: Bezier
  input → each cubic approximated by quadratics (`C = (3(c1+c2) − P0 − P1)/4`, split at t = ½
  while the max deviation > 0.3 canvas units, depth ≤ 4); polyline input → quads with the
  control at the segment midpoint; a single point → a 0.3-unit segment. Odd point count rule of
  `goodnotes-stroke.md` §8 honoured. Elements are (metadata, content) pairs; never emit
  `#3`/`#14` tombstone flags.
* Images: `goodnotes-elements.md` §2.5 (attachment + `#6` event + record pair). Text boxes:
  §4.4 (RTF via `rtf.make_rtf`, outer rect = text rect + 10 padding).
* Content the latest GoodNotes files add (`goodnotes-v35-elements.md`, decided 2026-10):
  * `Stroke.kind == "fill"` → a top-level `#9` fill record (§1.2 layout: `#1 E, #2 bbox,
    #3 {#1 {#1 1, #2 nonce}}, #4 {#1 closed polygon}, #5 parent UUID, #6 "", #7 RGBA with the
    model's alpha, #15 {#2 nonce} = metadata clock, #18 24`; metadata without `#4`) written
    right after its parent, **only when the ink stroke just before it in `Page.strokes` — or,
    failing that, the one just after it (GoodNotes stores both orders) — is its parent** (a
    non-fill stroke whose bounding box matches the fill's outline within 2 pt + 2 %). Any
    other fill is skipped with one counted warning. Polygon = the first `outline`
    ring in canvas units, first point repeated last; GoodNotes itself only writes fills for
    `#7.#9` auto-shapes, so acceptance of a fill under a plain ink stroke is unverified. Fills
    take no draw index.
  * `Image.fmt == "pdf"` → the PDF bytes become an ordinary image attachment (`#6` event with
    `#12 = ""`, like a raster) and the record gets `#6 = 3`; JPEGs get `#6 = 1`, PNGs no `#6`
    (§5.1).
  * `Image.rotation`: GoodNotes has no verified rotation field (`#3.#3` is never written). A
    JPEG whose EXIF orientation prescribes the same quarter-turn (6 → 90, 3 → 180, 8 → 270) is
    written unchanged with `#2`/`#3` = the model's box, which for such a photo already is the
    **displayed** box (§4.1), exactly as GoodNotes stores EXIF photos (§5.3); one counted
    warning. Every other rotation is dropped with a counted warning.
  * `TextBox.align` "center"/"right" → `\qc`/`\qr` in the RTF paragraph header;
    `TextBox.rotation` is dropped with a counted warning.
  * Container: schema stays 24 everywhere (`goodnotes-v35-binding.md` §12); `document.info.pb`
    is **not** written (0 bytes in the one schema-35 sample, absent from the schema-25 ones —
    the schema-24 generation we imitate has none). Nothing else changed.
* `options.ribbon` (experimental, off by default): per-point widths via the ribbon TPL with
  synthesised CGPath pools (`goodnotes-stroke.md` §2.2); only enabled if the pools regenerated
  for the hand-decoded sample stroke match GoodNotes' own bytes (test), otherwise the option
  falls back to flat with a warning.

### 4.5 CollaNote → model (`collanote/reader.py`; byte facts in `collanote.md`)

* Containers: format-1 ZIP (`note without pdf.cnote`, `N.cpage`, `N.pdf`), format-2 package
  (`manifest.cnm`, `basenote.cdat`, …) zipped with or without its `X.cnote/` folder, a ZIP
  holding one `.cnote`, and (best effort) the bare-JSON note. The registry sniffs member names at
  depth ≤ 1, so `X.cnote.zip` or any other name converts; `output_filename` drops both extensions.
* Pages in file-number order. `pdfPointer` → `PdfBackground(str(pdfIndex), pageIndex)`, page =
  the PDF page's size, `s = pdf_w / W` (`W, H` = note `size`); blank page = `W × H` scaled like
  the nearest PDF page, else 0.2 mm per unit (A4 notebooks). Ink, images and text use `s`.
* `_dkDrawing` strokes → polylines with per-point widths (`#3`, fallback style width); inkType 27
  → highlighter, 1 / 5 / unknown → pen (unknown codes warned once, listed); colour RGBA as stored.
  Legacy `drawing` PencilKit ink via `gnnote.pencilkit`, moved up by `i·H` when it lies in page
  `i`'s band of one continuous canvas (unverified, warned).
* Attachments: `image` → `Image` (centre/size normalised by `W`/`H`; rotation clockwise about the
  centre, unverified when non-zero), `text` → `TextBox` from the NSAttributedString (font size in
  canvas units × `s`; warned as inferred). Audio, bookmarks, unknown attachments → warnings.
* Limits: members 256 MB / 1 GB total, base64 payloads 64 MB, 200 000 strokes and 2 000 000
  points per page, 10 000 pages; a damaged page becomes a blank page with a warning; only
  non-CollaNote data raises `ValueError`. No writer (unverified import route and `Codable`
  strictness, see `collanote.md` §9).

### 4.6 Other apps (read only)

Readers of formats other apps write follow the same rules as the two original readers
(tolerant, one warning per lossy step, `ValueError` only for "not a <format> file", bounded
decompression through `readutil.ZipBundle`, at most 10 000 000 ink points per document).
Their byte layouts, mappings and open questions are in their own notes:

* MyScript Notes / Nebo `.nebo`: `docs/nebo.md` (BINK ink with pen classes, colours and the
  pressure width law; the BDOM layout data is not decoded).
* Flexcil `.flx` / `.flex`: `docs/flexcil.md` (width-normalised ink, shapes as strokes, PDF
  backgrounds, text boxes, images; one document per backup).
* reMarkable `.rmdoc` / `.rm`: `docs/remarkable.md` (v6 scenes ported from rmscene, stored
  rendered widths, 226-dpi pages or PDF pages, highlights, approximate typed-text anchors).
* Samsung Notes `.sdocx`: `docs/samsungnotes.md` (ported from inkterop and sdocx2pdf; pages
  600 pt wide as in the app's PDF export, pressure widths, highlighters, shapes as strokes,
  pictures, the body text laid out per paragraph).
* Noteastic `.ntcbak` (experimental): `docs/noteastic.md` (a ZIP holding the SQLite library
  `noteastic.db`, read through `gnnote/sqliteutil.py`; schema from one MIT project, not yet
  checked against a backup made by the app, so every document carries a warning saying so).

## 5. Web UI (`web/`)

* Static, no build step for development: `index.html` + `app.js` (main thread) + `worker.js`
  (**module** worker) + `styles.css` + `i18n.js` (Slovak default, English toggle, strings in
  one table). Works from `file://`? No — served over HTTP (`python -m gnnote.server` or any
  static host). Phone-width layout, dark mode via `prefers-color-scheme`.
* Flow: choose/drop a file with a readable format's extension (`web/formats.js`), or any `.zip`
  (a zipped note, e.g. a CollaNote package `X.cnote.zip`; the converter decides from the content)
  → options (paper: plain/pdf; pressure; simplify)
  → "Convert" → progress (loading Python ~13.5 MB on first use, converting) → download card with
  the output name, stats, warnings → buttons: **Download** (`a[download]`) and, when
  `navigator.canShare({files})`, **Share / Save to Files** (`navigator.share`). Errors show the
  Python traceback in a collapsible block.
* Engine selection: on load `GET api/health`; if it answers `{"ok": true}` use `POST
  api/convert` (multipart `file`, query `paper=…&pressure=…&simplify=…`; a file larger than
  the advertised `maxUpload` is refused on the page with a translated message instead of an
  aborted upload), else Pyodide. Pyodide base: `window.PYODIDE_BASE` if set; else the sibling
  `pyodide/` directory when `version.json` says `pyodide.vendored` is true (written by
  `build_web.py --vendor-pyodide`) or a `HEAD pyodide/pyodide.mjs` probe answers 2xx with a
  non-HTML content type (a static host with a SPA fallback answers 200 + `index.html` for
  every path and must not be mistaken for a vendored copy); else the CDN
  (`version.json`'s `pyodide.cdn`, default `https://cdn.jsdelivr.net/pyodide/v314.0.7/full/`).
  The worker retries once from the CDN when the chosen base fails to import. The package arrives as
  `gnnote.zip` (built by `scripts/build_web.py`, also served by `server.py` on the fly) and is
  installed with `pyodide.unpackArchive` into `/lib/python3.14/site-packages`-independent path
  added to `sys.path`. File buffers are transferred to the worker and freed after use.
* While a conversion runs, Reset, the file picker and drops are disabled and a result whose
  file is no longer the selected one is discarded, so the result card always belongs to the
  file shown. Converter warnings are English; the Slovak UI says so above the list.
* Worker protocol: `{type:"init", pyodideBase, pyodideCdn, packageUrl}` → `{type:"ready"}`;
  `{type:"convert", name, buffer, options}` → `{type:"progress", stage, message}`* →
  `{type:"done", name, buffer, warnings, stats, sourceFormat, targetFormat}` |
  `{type:"error", message, traceback}`.  Batches add `classify`, `inspect`, `batch`, `cancel`
  and `release` (below; the full list is at the top of `web/worker.js`).
* A single note larger than 768 MB (`BROWSER_NOTE_LIMIT`: the 4 GB WASM heap must hold the
  note's bytes, its document and its output at once; below the 1 GB the CLI and the server take
  in a batch) is refused before it is read, with a translated message pointing to `gnnote
  convert`, which has no size limit (the local server is no way round it: `/api/convert` takes
  300 MB). Every
  read of a chosen file catches the browser's `NotReadableError` / `NotFoundError` (a cloud
  placeholder of OneDrive, Google Drive or iCloud that is not on the device, a file moved or
  changed after it was chosen, a folder dropped where the entries API is missing: a `File` of
  size 0 without a type whose read fails) and shows a translated message saying what to do; the
  browser's own text goes into the technical details.

### 5.1 Batches in the web page

* **Inputs.** The file input takes several files (`multiple`: what iPad Safari can do); a
  "Choose folder" button opens an `<input webkitdirectory>` (hidden on iOS / iPadOS, where it
  picks nothing useful; there a hint says how to compress a folder in the Files app); a drop
  is inspected with `DataTransferItem.webkitGetAsEntry()` inside the drop event, and a dropped
  folder is walked (`FileSystemDirectoryEntry` readers, at most 20 000 files and 32 levels,
  files that cannot be opened counted in a note) instead of being read as a file. One file
  keeps the single-file flow. A `.zip` whose name says nothing (`Notes.zip`, not
  `X.cnote.zip`) is classified first (`gnnote.batch.classify_zip`): one note (a OneNote
  notebook, a zipped package) keeps the single-file flow exactly as before, an archive of
  notes becomes a batch. Several files, a folder or such an archive are a batch. The page's
  language and then the browser's (`navigator.languages`) go with the input (the worker's
  `Session` input JSON `languages`, the server's `lang` parameter): names a ZIP does not mark
  as UTF-8 (Windows' "Compressed folder") prefer their code pages (section 10.1).
* **Summary** before converting, from `gnnote.batch.inspect` in the worker: "Found 12 notes in
  5 folders" (plural forms through `Intl.PluralRules`: `tn()` in `i18n.js` picks
  `key.one/few/many/other`), the count per app, the notes already in the target format that
  are copied, a "convert the PDF files too (N)" checkbox (off by default, as `gnnote batch`),
  the other files skipped by extension, the planner's notes and a collapsible list of the items
  with their output paths (at most 500 rows are drawn; the report in the ZIP has all). Changing
  the target or the PDF checkbox plans again (names and small head reads; a compressed nested
  archive is inflated once more). The planner's notes are English, and the Slovak and Ukrainian
  pages say so under them. Notes adding up to more than 1.5 GB whose ZIP could only be kept in memory
  (no "Save the ZIP straight to disk", or it is unticked) gets a warning with what to do
  (tick it; on a browser without it, desktop Chrome or Edge, or `gnnote batch`). While a ZIP
  waits for the engine to download (classification, the summary), the bytes downloaded so far
  are shown.
* **Converting.** "Converting 3 of 12: Biology/Lecture 1.goodnotes" with a bar. Cancel asks the
  worker to stop after the current note: the ZIP is finished with what was done (the report
  lists the rest as not processed). A second press ("Stop now") terminates the worker (a note
  cannot be interrupted inside Python), discards the output and starts a new worker. The
  target and its options are disabled while a batch runs (changing them would plan the
  summary for another target). With the server engine the button reads "Stop (nothing is
  saved)": the server sends the ZIP only when it is done, and it stops converting as soon as
  the request is aborted.
* **Result.** The counts (converted, copied unchanged, failed, not processed, files skipped),
  the failed notes with a translated reason per failure code (`too_large`, `unreadable` -- for
  a member of a ZIP: damaged or encrypted --, `invalid`, `budget`, `error`, `cancelled`) and the
  converter's English detail, a collapsible list of every note with its warnings, and the
  Download / Share buttons for `<folder or ZIP name> (<Target app>).zip`. Before a download
  kept as `Blob` parts is offered, the page reads the last byte of every part and the ZIP's
  end record back: when the browser could not keep the data (a private window's blob storage
  is full) that read fails, and the page says so (`error.batch.blob`, with what to do) instead
  of showing "Done" with a link whose download fails later.
* **Size.** Nothing reads a whole archive. The page posts the `File` objects to the worker
  (structured clone, no bytes copied); Python (`gnnote/browser.py`) reads them with
  `FileReaderSync.readAsArrayBuffer(file.slice(start, end))` range reads through a
  `RangeFile`, so `zipfile` reads the central directory and then one member at a time, and a
  folder's files are read when their note is converted. The output ZIP leaves Python in 8 MB
  chunks; the worker copies each straight out of the WASM heap into a `Blob` and posts the
  `Blob`; the page keeps them as the parts of the download `Blob` (the browser's blob storage:
  about the output's size in memory, see 10.7) or, with "Save the ZIP straight to disk" (the File System
  Access API, Chromium desktop; checked by default above 1 GB of input), writes them to the
  file the user picked while the batch runs. After every batch the worker closes the session
  and drops its proxies; a full garbage collection runs after every large note.
* **Worker protocol for batches.** `{type:"classify", id, file, name}` → `{type:"done", kind,
  reads}`; `{type:"inspect", id, token, input, target, includePdf, maxItemBytes}` →
  `{type:"done", summary, reads}`; `{type:"batch", id, token, input, options, includePdf,
  maxItemBytes}` → `{type:"batch-start", total}`, `{type:"batch-progress", done, total, path,
  status}`* and `{type:"chunk", blob, size}`* → `{type:"done", result, filename, reads}`;
  `{type:"cancel", id}`; `{type:"release"}`; errors `{type:"error", code, message,
  traceback}` with `code` `unreadable | invalid | budget | output | error`. `input` is
  `{kind:"zip", name, file}` or `{kind:"files", name, files, paths}`; the worker keeps the
  opened input for the `token` of the selection, so the summary and the batch read the central
  directory once. `reads` (`{count, bytes, largest}`) counts the worker's range reads; the
  page publishes it in `window.__gnnoteLastResult` for `tests/e2e/run.js --max-read`.
* **Server engine.** `POST /api/batch` with the ZIP or the files (filename = relative path),
  sent with `XMLHttpRequest` for an upload progress bar; the results come from the
  `X-GnNote-Batch-*` headers. A `.zip` is classified with `POST /api/classify`, which receives
  only the archive's first 64 KB and its tail from the central directory on (found by parsing
  the end records in JavaScript), never the members. There is no planning call: the summary
  counts the files by extension and says the server picks the notes out.
* **Measured** (manual, not in CI; Chromium 158 headless, Linux, the page and the worker of
  this section, `--pyodide-dir` local copy): see section 10.7.

## 6. Server, build, deployment

* `gnnote/server.py`: `python -m gnnote.server --host 0.0.0.0 --port 8000 [--dist DIR]`;
  serves `dist/` if present else `web/` + `/gnnote.zip` generated from the installed package;
  `GET /api/health` (`{"ok": true, "version", "maxUpload"}`), `POST /api/convert` (multipart,
  ≤ 300 MB, returns the file as an attachment with `X-GnNote-Warnings` JSON header). HEAD
  never writes a body (keep-alive clients would read it as the next response); idle sockets
  time out after 60 s; a multipart delimiter is only a line break + `--boundary` followed by
  a line break or `--` (RFC 2046), so payload bytes that merely start with the boundary are
  data. `POST /api/batch` (section 10.6) spools its upload (default limit 8 GB,
  `--max-batch-upload MB`) to a temporary file, finds the parts through an `mmap` of it
  (`multipart_spans`, the same parser) and streams the output ZIP from a second temporary
  file; `/api/health` adds `maxBatchUpload` and `"batch": true`. `POST /api/classify` (the
  web page's server engine, section 5.1) answers `{"kind": "note" | "archive"}` for a ZIP from
  its head (`head` part) and its tail (`tail` part from `tail_offset`, with `size` and `name`):
  `classify_zip` reads through `SparseRead`, the bytes in between reading as zeros; bodies are
  limited to 80 MB. No third-party dependencies.
* `scripts/build_web.py [--vendor-pyodide] [--out dist]`: copies `web/`, zips `gnnote/` into
  `dist/gnnote.zip`, writes `dist/version.json`; with `--vendor-pyodide` downloads the five
  Pyodide files into `dist/pyodide/`.
* `Dockerfile` (python:3.12-slim, builds dist with vendored Pyodide, runs the server on 8000),
  `docker-compose.yml`.
* CI (`.github/workflows/ci.yml`): pytest on 3.11 and 3.12 with the reference repositories
  cloned for oracle tests; e2e job with Node + Playwright Chromium against the built `dist/`
  using CDN Pyodide. Pages (`.github/workflows/pages.yml`): build and deploy `dist/` to GitHub
  Pages on pushes to `main`.

## 7. Tests

* `tests/conftest.py`: fixture `samples` → directory with the reference repositories
  (`franzthiemann/goodparse`, `Kaih1825/parser-for-goodnotes`, `HuyNguyenAu/notability-to-svg`,
  `xrayshan/notability-reader`, `jvns/svg2notability`, `samuelsadok/notesconverter`,
  `nokcha0/Notability-notes-converter`, `cable729/inkterop`, `miroreo/denotability`, the
  CollaNote / PencilKit samples `enisogdum/YTU-Archive` (sparse checkout) and `r987r/Flashcard`,
  for the other apps `janptn/flexcil-backup-viewer`, `jeonghyeon-net/flexcil-codex-plugin`,
  `ricklupton/rmscene`, `ricklupton/rmc` and `szainababbas/RM-Sticker-Press`, and the test
  files of `xournalpp/xournalpp` and `saber-notes/saber` (sparse checkouts)), taken from
  `$GNNOTE_SAMPLES` if set, else fetched at pinned commits into
  `tests/.samples/` (skipped when offline). Large single files (`LARGE_FILES`: a 100 MB CollaNote
  notebook) are used when present and downloaded only with `GNNOTE_LARGE_SAMPLES=1` (SHA-256
  pinned; CI skips them). Oracle parsers run **in a subprocess** with their
  own `PYTHONPATH` (never imported into our package).
* Unit tests per primitive (hand-built vectors + round trips). Reader tests over every sample
  file of both formats: no exception, stroke counts match the oracle parser where one exists,
  every stroke inside its page bounds (± 5 %), colours match.
* Writer tests: write → read back with our reader (positions within 0.1 pt, widths within 5 %,
  colours exact) and with the oracle parsers; `.note` output structurally compared to the 10.4
  template (same key sets per class). Cross-format round trips in both directions.
* End-to-end: `tests/e2e/run.js` serves `dist/`, uploads a sample, waits for the download,
  checks the output with `python -m gnnote info`. Batches: several `--input`s, `--folder DIR`
  (the folder input), `--drop-folder DIR` (a drop with directory entries), a ZIP that must
  take the batch flow (`--expect batch`) or stay single (`--expect single`), `--cancel`,
  `--save-to-disk` (the save picker stubbed with the origin private file system),
  `--remove-after-select NAME` + `--expect-error unreadable` (a file deleted after it was
  chosen), `--max-read BYTES` (the read spy); the downloaded ZIP's members are listed and the
  report and every output checked; `tests/e2e/check_batch.py` reads every note in it with
  gnnote. `tests/test_browser.py` runs the worker's Python half under CPython.

## 8. Decisions log

| # | Decision | Why |
|---|----------|-----|
| 1 | Own MIT codecs, no goodparse import | GPL would propagate to the whole tool |
| 2 | Default paper mode "plain" for GoodNotes → Notability | Ink on plain paper is the path proven on the user's iPad; "pdf" mode preserves ruled paper but PDF-backed hand-written notes are untested |
| 3 | User PDFs always carried as PDF backgrounds | Dropping them would lose the content being annotated |
| 4 | GoodNotes writer emits constant-width flat strokes by default | Only geometry family confirmed to render from synthesised bytes |
| 5 | Shared multi-page PDF attachments in GoodNotes output | Matches the format's design (`#2.#5` page index); splitting needs a PDF page extractor |
| 6 | Notability plain page = 612 × 803.25 pt | Notability's own PDF export size; keeps 1.3125 ratio |
| 7 | Browser-first (Pyodide) with optional server | Runs on the iPad itself; no hosting needed; server only for speed on a homelab |
| 8 | Batches read archives through a seekable file object, one member at a time, and write the output ZIP forward-only | The owner's notes archive is 2.9 GB: more than a browser can hold in one `ArrayBuffer` (Chromium raises `NotReadableError` above ~2 GB) |
| 9 | A folder that is one note (package) is one batch item, zipped the way the single-file path takes it | The readers stay the only parsers; a CollaNote `.cnote` folder or a OneNote notebook folder converts exactly as its ZIP does |
| 10 | Notes already in the target format are copied unchanged into a batch's output | The output ZIP then holds all of the user's notes, not only the converted ones |
| 11 | The web page hands `File` objects to the worker and reads them with `FileReaderSync` range reads; the output leaves Python as `Blob` chunks | `File.arrayBuffer()` fails above ~2 GB in Chromium, and a 2.9 GB archive must not need 2.9 GB of memory; `Blob` parts live in the browser's blob storage, not a JS heap |
| 12 | One note above 768 MB is refused in the browser with a pointer to `gnnote convert` | The WASM heap is 4 GB: the input, the model and the output of one note must fit at once; `gnnote convert` has no limit (`gnnote batch` and the server stop at 1 GB) |

## 9. PDF (`gnnote/pdf/`)

PDF is a third registered format (`formats.py` id `pdf`, `.pdf`, sniffed by `%PDF` in the
first 1024 bytes of a non-ZIP file; default target Notability). Byte-level facts and every
rule are in `docs/pdf.md`; this section is the contract.

```
gnnote/pdf/
  objects.py   PdfFile(_Document): pages() with object refs and inherited MediaBox (4 corners),
               CropBox, Rotate, Resources -- the same walk and fallbacks as pdfutil.pdf_info;
               serialize(), PdfWriter, Copier (renumbering object-graph copy, iterative),
               incremental_update(pdf, {ref: obj}), rewrite(pdf, {page_index: dict})
  writer.py    write_pdf(doc: Document, options: Options | None = None) -> bytes
  reader.py    read_pdf(data: bytes) -> Document
  images.py    jpeg_image / png_image -> PdfImage (XObject dict + data [+ soft mask]);
               decode_png (reference decoder); jpeg_info (size, components, EXIF orientation)
  text.py      choose_font(texts) -> Helvetica | EmbeddedFont; layout(box, font); text_box_ops
  ttf.py       TrueTypeFont (cmap 4/12, hmtx, metrics, glyph subset); default_font()
  fonts/       DejaVuSans-subset.ttf (tools/make_font_subset.py, fontTools at dev time only)
```

`Options.pdf_ink: str = "flatten"` (`"flatten"` | `"annotations"`, validated); CLI
`--pdf-ink` on `convert` and `batch`, `batch --include-pdf` (PDF inputs are opt-in for batch);
server parameter `pdf_ink`.

### 9.1 Model -> PDF (`writer.py`)

* PDF 1.7, classic xref, deterministic bytes (`/ID` = MD5 of the bodies), `/Info` = `/Title`
  (UTF-16BE + BOM when not ASCII) and `/Producer (gnnote <version>)`; one Flate content stream
  per page; `/MediaBox [0 0 w h]`; model points written as `(x, h - y)`.
* Page content: background, images, text boxes, ink (`Page.strokes` order).
* Backgrounds: the referenced PDF page (user PDFs and stock paper alike) as a Form XObject
  (contents joined, resources and everything they reference copied once per source PDF,
  visible annotations' appearances drawn on top) under the matrix MediaBox origin -> 0,
  `/Rotate` applied, scaled to the model page. `paper` lined/grid/dotted without a background
  imports `make_paper_pdf`. Encrypted / unreadable / missing PDFs: blank + warning.
* Images: JPEG passthrough (`/DCTDecode`, Adobe CMYK `/Decode` inverted); PNG passthrough with
  predictor 15 for grey/RGB/palette, filtered-row splitting into colour + `/SMask` for alpha,
  full decode only for palette transparency, interlace and damaged data; PDF images as Form
  XObjects. Rotation clockwise about the box centre; an EXIF JPEG whose orientation prescribes
  the same quarter turn keeps its displayed box (raw pixels turned into it, upright).
* Text: Helvetica/WinAnsi when all text is in cp1252, else the DejaVu subset as Type0 /
  Identity-H with `/W` and `/ToUnicode` (missing glyphs -> `?`, one warning); greedy wrap with
  real widths (12 % overflow tolerance, then condensed), baselines 0.952 / 1.1646 em, align,
  bold = render mode 2 with an outline of size/30, italic = 12 degree skew, underline,
  rotation about the top-left corner.
* Ink, flatten: one path per constant-width stroke (`l` or `c`), variable width as runs of
  pieces (<= 5 % width change) with round caps; highlighters `/BM /Multiply` + alpha (0.5 when
  opaque); translucent variable-width strokes inside a transparency group; fills with `/ca`.
  Annotations: `/Ink` per stroke with `/InkList`, `/BS /W` median, `/C`, `/CA`, `/F 4`, `/P`,
  `/NM` and an `/AP /N` that draws exactly the flatten output (alpha baked in); fills stay in
  the content.

### 9.2 PDF -> model (`reader.py`)

* One PDF-backed page per PDF page (displayed size; `pdf_id` = UUID of the input's SHA-1;
  `template_is_builtin = False`); title `/Info /Title` or "PDF".
* `/Ink`, `/Line`, `/PolyLine`, `/Polygon` (+`/IC` fill), `/Square`, `/Circle` (+ fill) ->
  strokes; `/FreeText` -> `TextBox`; `/Highlight` -> one highlighter stroke per quad. Width
  `/BS /W` / `/Border` / 1, colour `/C` (grey/RGB/CMYK, default black), alpha `/CA` or the
  appearance's ExtGState, highlighter when alpha <= 0.6 or `/BM /Multiply`. Ink geometry
  comes from the appearance when it strokes exactly the path `/InkList` describes (exact
  Bezier handles); filled appearances give the width estimate.
* Converted annotations and their popups are removed by an incremental update rewriting the
  affected page dictionaries (xref table or stream like the file's newest section); damaged
  cross-reference data -> full rewrite; the result is verified or the conversion is
  abandoned. Encrypted files: untouched, nothing converted, warning.
* `ValueError` only for "not a PDF" / "no page"; everything else is a warning.

### 9.3 Decisions

| # | Decision | Why |
|---|----------|-----|
| P1 | Reuse `pdfutil`'s tolerant parser for reading, subclass it for page refs | One parser; page *n* means the same page in `pdf_info`, the writer and the reader, damaged files included |
| P2 | Highlight annotations become highlighter strokes, not fills | Both apps keep highlighter ink editable; Notability drops fills |
| P3 | Alpha baked into the `/AP` of written ink annotations, `/CA` set as well | ISO 32000-1 table 170: with an appearance stream, `/CA` is not used -- MuPDF and others paint `/AP` as is |
| P4 | Appearance geometry preferred over `/InkList` when they agree | GoodNotes' `/InkList` holds only the anchors of its shapes; round trips keep exact Bezier handles |
| P5 | `batch` converts PDFs only with `--include-pdf` | PDF exports sit next to their notebooks; both would map to the same output name |
| P6 | Helvetica for cp1252 text, else an embedded 155 KB DejaVu subset | No embedding in the common case; Slovak (carons) and Cyrillic still searchable and copyable |
| P7 | No vectorisation of page content | Flattened ink cannot be told apart from the page reliably; it stays background |

## 10. Batch conversion (`gnnote/batch.py`)

A folder or a ZIP archive of notes in folders, any depth, converted into **one output ZIP**.
Standard library only, Pyodide-safe; the CLI (`gnnote batch`), the server (`POST
/api/batch`) and the browser worker use the same module. **Nothing needs the whole input or
the whole output in memory**: an archive is read through a seekable file object (its central
directory, then one member at a time), the output ZIP is written forward-only, and the memory
a batch needs is about its largest single note.

### 10.1 Sources

| Class | Input | Reads |
|---|---|---|
| `ZipSource(file, name="", limits=None, name_encodings=(), guess_names=True)` | a seekable binary file object (`bytes` wrapped in `BytesIO`) | the end records and the central directory once, then members on request; `BatchError` (a `ValueError`) when unreadable, `BudgetError` when over a budget |
| `FileListSource(files, name="", limits=None, name_encodings=(), guess_names=True)` | `(relative_path, size, read)` with `read(start, end) -> bytes-like` (a Pyodide `JsProxy` of an `ArrayBuffer` is fine: its `to_bytes()` is used); `bytes` may replace `read`, and `(relative_path, bytes)` the triple | a file whole when it is converted, its first 64 KB when its extension says nothing |
| `DirectorySource(root, recursive=True, exclude=(), limits=None, name_encodings=(), guess_names=True)` | a directory on disk (the CLI); `recursive=False`: top-level files and top-level package folders | as above, through `open()` |

A ZIP inside the input that is expanded as a folder is a `NestedZip` (a `ZipSource` whose
file is a `FileWindow` of its parent when it is stored, else a temporary file it was inflated
into). It is open only while it is planned and while its notes are converted (`release()` /
`reopen()`), so a batch holds one nested archive (with its parent) at a time, never all of
them.

`RangeFile(size, read_range)` turns `read_range(start, end)` into a seekable file for
`ZipSource` (small header reads come from one cached 64 KB block); `FileWindow(base, start,
length)` is a slice of a seekable file (a stored ZIP inside a ZIP, a part of a spooled
upload). Paths are cleaned on the way in (`\` -> `/`, empty / `.` / `..` components and a
drive letter dropped).

**Names in a ZIP.** A name marked UTF-8 (flag bit 11) is UTF-8. Otherwise the name of
Info-ZIP's Unicode Path extra field (0x7075, when its CRC-32 matches the raw name) is used --
read by `gnnote.batch` itself, as `zipfile` reads it only from Python 3.12 on --, then a
plain ASCII name, then a name that is valid UTF-8 (macOS and many tools write UTF-8 without
the flag). What is left is in the code page of the tool that wrote the archive, which the
archive does not record: Windows Explorer's "Compressed (zipped) folder" writes the system's
OEM code page (852 on a Slovak, Czech, Polish or Hungarian Windows; 866 on a Ukrainian or
Russian one; 437 / 850 in the West), so reading them as cp437, as `zipfile` does, turned
`Prednáška č. 1` into `Prednáτka ƒ. 1`. `guess_name_encoding(raw_names, preferred=())` picks
one code page for the whole archive among `preferred` and `NAME_ENCODINGS` (cp437, cp850,
cp852, cp866, cp1125): the one whose reading of the distinct non-ASCII name parts looks most
like names. The weighing runs character by character in Python, so its text is bounded, not
only its count: at most 1 000 parts, 64 KB in all, each at most 255 bytes (no file system
holds a longer name; longer parts are not weighed, and a member name longer than
`Limits.max_path`, which the planner leaves out, is read in the chosen code page
unweighed). A hostile central directory of long names (1 000 names of 60 000 bytes, 60 MB)
is read about as fast as without the guess (2 s, most of it `zipfile`'s own parsing; it
took 78 s, and minutes in the browser, when every name was weighed). Its cost
(`_weigh_name`) counts symbols (box drawing, maths, currency), odd letters (`ƒ`, `ª`, `µ`, `ÿ`, `ı`, `þ`, `ð`, `ў`, ...), capitals inside a word
next to a small letter (`SeĄor`), letters of another alphabet than the rest of their word
(`Prednáτka`, `Poznаmky` with a Cyrillic `а`) and Latin words of four letters or more that
are mostly accented (Cyrillic read in a Latin code page). A tie goes to `preferred` in
order: the user's languages (`name_encodings("sk", "uk-UA", "en_GB.UTF-8")` gives the OEM
code page Windows uses for each: `cp852`; `cp866`, `cp1125`; `cp850`). One name alone can
be ambiguous (`Ľubica` in 852 reads as `òubica` in 437): the archive's other names, and then
the language, settle it. A part (a folder or file name) the archive's code page reads with
two alphabets in one word is read in another code page when that reads it plainly (the
rescued parts choose theirs together): parts another tool added. The choice is made per
distinct part, so a folder's name is the same in every path; it weighs at most 1 MB of parts
in all (every code page tried counting), and past that the rest are read in the archive's
code page as they are. `ZipSource.names_read_as` lists the code pages used (the archive's
first) and the plan notes them (`Notes.zip: file names not marked as UTF-8 were read in code
page 852 (Central European)`). With
`guess_names=False` the first of `name_encodings` is used as it is (`gnnote batch
--name-encoding`). A nested archive takes its parent's settings and guesses its own code
page. The callers pass the user's languages: the CLI this computer's (`GetOEMCP()` on
Windows, else `LC_ALL` / `LC_CTYPE` / `LANG`, then `LANGUAGE`), the web page its own language
and then the browser's (`navigator.languages`; the worker's `Session` input and the server's
`lang` parameter), the server the `lang` parameter and then `Accept-Language`.

**Names on disk that are not UTF-8.** Such an archive unpacked by Info-ZIP `unzip` (Debian's)
keeps the DOS code page bytes as the names of its folders and files, and Python reads them
with surrogate escapes (`os.fsdecode`: `\udce6kola` for the byte 0xE6). `DirectorySource`
keeps its paths so: they are the file system's own names. `Source.text(path)` gives the text
any output can hold: the `DirectorySource` reads the bytes of all such names in one code page
chosen as for an archive (same guess, same bounds, `name_encodings` / `guess_names`, the
code pages in `names_read_as`); other sources replace a lone surrogate with U+FFFD. Output
paths are made from the input's names by `Plan.named()`: with `plan_batch(...,
raw_names=True)` -- outputs written to that file system by a `DirectoryWriter` (`gnnote
batch DIR -r` in place, `-r -o OUTDIR`), always in place -- the names stay as they are on
disk, folders and the stem of a converted note's name, as `gnnote batch DIR` always kept
them (a second run in place finds its outputs and changes nothing); into a ZIP (`--zip`)
they become text (`Škola/Fyzika/Úlohy č. 2.note`), and the plan notes the code page
(`unz: file names that are not UTF-8 were read in code page 852 (Central European)`). A
note's title and the member names of a package folder zipped in memory are always text.
The report and the CLI show the source's names through `display()`, a byte that is not
UTF-8 as `\xe6` (as `ls -b` shows it), so a line can always be written; `_shorten` measures
such a name by its bytes on disk, and `ZipStreamWriter` never fails on a member name.

### 10.2 Classification and planning

`classify_zip(file, name=None, limits=None) -> "note" | "archive"` decides between the
single-file path and a batch, from the end of the file, the central directory and 4 KB at its
start: a `name` with a note format's own extension (`.goodnotes`, `.flex`, `.rmdoc`, ...) is a
note without reading; otherwise it is a note when a registered sniffer claims the member names
**and** the planner, from the names alone, finds at most one item. Not a readable ZIP:
`"note"` (the single-file path reports why); over a budget: `"archive"` (the batch reports
it). Every ZIP-based note sample classifies as a note by name and by content
(`tests/test_batch.py`).

`plan_batch(source, target=None, include_pdf=False, limits=None, copy_target=True,
recursive=True, in_place=False, raw_names=False) -> Plan` groups the relative paths into
items (`Item`: `path`, `kind` `file | package | zip | archive`, `format`, `action` `convert |
copy`, `size`, `output`). The paths are first built into a tree of folders (a trie of path
components, so no folder path is spelt out per file: a hostile archive of deep unique paths
stays linear);
paths in more than `Limits.max_folder_depth` folders and files in folders beyond
`Limits.max_folders` are skipped with a note. Then:

* **junk** is ignored (counted in `Plan.ignored`): `__MACOSX/`, `._*`, `.DS_Store`,
  `Thumbs.db`, `desktop.ini`, `.git/`, `.Trashes/`, `$RECYCLE.BIN/` ...;
* **package folders** become one item, the topmost one claiming everything below it, zipped
  in memory for the reader (`zip_package`, also behind `cli.read_input`):

  | Folder | Format | Zipped with the folder name in front |
  |---|---|---|
  | named `X.cnote`, or holding `note without pdf.cnote` / `basenote.cdat` / `manifest.cnm` / `N.cpage` | CollaNote | yes |
  | holding `note.note` and `pageIdInfo.dat` or `end_tag.bin` | Samsung Notes | yes |
  | holding a `.onetoc2` (section groups and the recycle bin below it), or `.one` sections next to a `OneNote_RecycleBin/` folder (the TOC lost: it is often the dotfile `.onetoc2`, which tools that leave out hidden files drop) | OneNote | yes |
  | holding `Session.plist` | Notability | yes |
  | holding `schema.pb` or `index.notes.pb` | GoodNotes | no |
  | holding `info` + `pages.index`, or `documents.list` | Flexcil | no |
  | holding `rel.json` and `index.bdom` or `pages/` | MyScript Notes | no |
  | holding `content.xml` and `mimetype` or `META-INF/` | Xournal++ | no |
  | holding `X.content` and `X.metadata` or `X/` | reMarkable | no |
  | holding `noteastic.db` | Noteastic | no |

  A package at the root of a ZIP means the ZIP itself is the note (`kind="archive"`: the
  archive's own bytes are converted). A `OneNote_RecycleBin/` folder (it holds a `.onetoc2`
  of its own) is never a package: inside a notebook folder it is part of it (the reader
  leaves the deleted pages out, with a warning); with no notebook around it, it is ignored.
* every other **file** is an item when its extension is a readable input extension; `.svg`
  and `.rm` (shared with ordinary SVG and RealMedia files) only when the format's sniffer
  claims their first 64 KB; files with another extension (except a list of known non-note
  extensions such as images, office documents, media) when a non-ZIP sniffer claims their
  first 64 KB (at most `Limits.max_sniffs` such reads);
* **PDF** files are items only with `include_pdf` (`Plan.pdf_skipped` counts the others);
* a nested **`.zip`** is one item (`kind="zip"`) when it is a single note by the rule above
  (also one level deeper than archives are expanded), else it is expanded as the folder
  `name/` (its own packages, its own nested archives), at most `Limits.max_depth` (2) levels
  (not at all with `recursive=False`); a stored nested archive is read in place through a
  `FileWindow`, a compressed one is inflated into a `SpooledTemporaryFile` first (after the
  `max_nested_bytes`, ratio and total budgets; on disk above 64 MB in CPython, in memory
  under Pyodide). Each is released as soon as it is planned. The files the input and all the
  nested archives list count together against `max_members`, and a member whose data another
  nested archive already is (one stored ZIP listed under several names) is not opened again;
* an item already in the target **format** is copied (`action="copy"`); everything else is
  **skipped** and counted by extension (`Plan.skipped`, `""` = no extension).

`in_place=True` plans a run whose outputs go next to its inputs (`gnnote batch DIR -r`):
files already in the target format are left out (`Plan.present`), every file there is
reserved before outputs are named (an output never takes an existing file's name), and a
note whose output name a file already has is not converted (`Plan.existing`, with one note
giving an example): a second run over the same folder changes nothing, and nothing is ever
overwritten (the CLI's `DirectoryWriter(overwrite=False)` refuses to as well). The folders
that are there keep their names as they are on disk (`_Names(folders)`: the outputs land in
the inputs' own folders even when a name is NFD, as copied from a Mac, or holds a `:` or a
trailing dot that `safe_path` would change); the rest of a path (a nested archive's folders,
the new file name) is sanitised, and names are compared NFC-normalised and case-folded.

Items are sorted by path (case-folded), except that the notes of one nested archive stay
together (it sorts as its folder, `Backup/` for `Backup.zip`, so it is opened once while
converting even when a real folder of the same name holds notes too); a ZIP whose sections
have no `.onetoc2` and no recycle bin is one item per section. Output paths are claimed
**copies first** (they keep their names), then conversions,
with `gnnote-report.txt` reserved: the relative folder plus `output_filename` (an unknown
"extension" such as `Notes v1.2` is kept: `Notes v1.2.note`); a taken path (compared
case-insensitively) becomes `name (2).ext`; a folder whose name a file has becomes
`folder (2)`. The names are kept as a tree of folders and the next number to try is
remembered per name, so a claim costs the same however many files share a name (20 000
members called `a.goodnotes` plan in well under a second). Every output path goes through
`safe_path`: `/`-separated, no absolute path, no `..`, no drive letter, no control
characters, no line or paragraph separators, no bidirectional embedding, override, isolate or
mark characters (`Lec\u202eeton` would display reversed), `<>:"|?*` -> `_`, Windows device
names prefixed with `_`, NFC, at most 200 UTF-8 bytes per component.

`inspect(source, target=None, include_pdf=False, ...) -> dict` is `plan_batch(...).to_dict()`
(and closes the plan), the summary shown before converting:

```json
{"source": "Notes.zip", "sourceKind": "archive", "target": "notability", "includePdf": false,
 "items": [{"path": "Notes/Bio/Lecture 1.goodnotes", "kind": "file", "format": "goodnotes",
            "formatName": "GoodNotes", "action": "convert", "size": 5320353,
            "output": "Notes/Bio/Lecture 1.note"}, ...],
 "itemCount": 12, "counts": {"goodnotes": 7, "notability": 3, "onenote": 2},
 "formats": {"goodnotes": "GoodNotes", ...}, "actions": {"convert": 9, "copy": 3},
 "folders": 5, "totalBytes": 123456789, "skipped": {".pdf": 4, ".txt": 1},
 "skippedFiles": 5, "pdfSkipped": 4, "ignored": 3, "truncated": 0, "present": 0, "existing": 0,
 "notes": []}
```

### 10.3 Converting

`BatchJob(source, options, sink, include_pdf=False, progress=None, limits=None, writer=None,
plan=None, report=True, in_place=False, recursive=True)` converts one item per `step()`. The
notes of a nested archive are converted together: the archive is opened again before its
first note (a compressed one inflated again, counted against the total budget) and released
after its last; one that cannot be opened again (the file changed) fails its notes with the
same message, tried once:

* `step() -> ItemResult | None` (`None` when no item is left); `done` / `total`;
* `finish(cancelled=False) -> BatchResult` records the items not done (status `skipped`,
  code `cancelled`), writes `gnnote-report.txt` last and closes the ZIP; idempotent; the
  output is a valid ZIP whenever `finish` ran;
* `progress(done, total, path, status)` is called before an item (`converting` / `copying`)
  and after it (its final status);
* `Options.title` is ignored (each note keeps its own name); `options.target=None` sends every
  note to its own default target and copies nothing.

`convert_batch(source, options, sink, include_pdf=False, progress=None, should_stop=None,
limits=None, ...)` runs a job to the end (`should_stop()` is asked before each item) and returns
the `BatchResult`; `convert_batch_bytes(data, name, options, ...) -> (bytes, BatchResult)` is
the small-input convenience (tests).

Per item: the bytes are read (a package zipped), the format is detected from the content
(`detect_format`; the plan's guess may have come from the extension): already the target
format -> copied under the target extension; else `convert()`. Copies are never parsed. A
copy that fits `max_item_bytes` is read whole first (an archive member's CRC is checked, so a
damaged one fails and leaves nothing in the output); a larger one is streamed, opened before
its header is written: from a ZIP stored with the CRC the archive declares (a CRC error that
shows only at its end: copied as it is, with a warning); from a folder after a CRC pass over
the file (crc32 is about 40 times faster than deflating), stored with exact headers too (a
file that changes between the two passes fails as `unreadable`). A note over `max_item_bytes`
fails with a message pointing to `gnnote convert`, which converts one note of any size.
Everything an item raises becomes its record:

`ItemResult`: `path`, `kind`, `format`, `status` (`converted | copied | failed | skipped`),
`output`, `target`, `size`, `stats` (pages, strokes, images, texts, pdfs), `warnings`,
`error`, `code` (`too_large` over `max_item_bytes` or out of memory, `unreadable` a file or
member that cannot be read -- a browser's `NotReadableError` included --, `invalid` not a
supported or a damaged note, `budget` a ZIP-bomb guard, `error` anything else, `cancelled`).
`to_dict()` gives the same in camelCase (`formatName`, `targetFormat`). Only a failing
**output** stops a batch: `ZipStreamWriter` turns any error of the sink into `OutputError`
(an `OSError`), which `step()` lets through instead of writing on into a broken ZIP.

`BatchResult`: `items`, `skipped`, `ignored`, `notes`, `cancelled`, `report` (the text of
`gnnote-report.txt`), `totals` (`items`, `converted`, `copied`, `failed`, `notProcessed`,
`skippedFiles`, `ignored`), `to_dict()`.

`gnnote-report.txt` (English, UTF-8): the version, source, target, options and PDF policy;
one line per item (`converted  path -> output  (N pages, N strokes, ...)`, `copied`,
`FAILED     path: why`, `not done   path: ...`) with its warnings indented below; the
skipped files counted by extension, the ignored system files, the budget notes; `Totals: ...`.
Names come from the archive, so every line goes through `display()`: control characters, DEL,
the C1 range, line and paragraph separators and the bidirectional controls are shown as
`\x1b` / `\u202e` escapes; a member name cannot forge a report line or, printed by `gnnote
batch`, send terminal escape sequences. A byte of a name on disk that is not UTF-8 is shown
as `\xe6` (section 10.1).

### 10.4 Output

`ZipStreamWriter(sink)` writes to anything with `write()` (non-seekable is fine; `flush()`
is called at the end when present). A write interrupted by anything but an error of the sink
(`KeyboardInterrupt`) leaves the writer's position unknown: it is read again from a seekable
sink (`tell()`) before the next write, and with a sink that cannot tell, the writer raises
`OutputError` rather than write offsets that may be wrong (the member being written is left
unlisted). Members known in memory get exact local headers (CRC and
sizes, no data descriptor); notes are stored (their formats are compressed already), other
files (the report, `.excalidraw`, ...) deflated when that helps. Timestamps are fixed
(1980-01-01), permissions 0644 (Unix), names UTF-8 (flag 11). ZIP64 fields are written for
sizes or offsets above 2^31 - 1 (zipfile's own limit) and the ZIP64 end record above 65534
members. The archive is byte-for-byte the same on every run as far as the writers are (the
Xournal++, Write and PDF writers are deterministic; the others stamp times or random ids into
their notes, never into the archive around them). `DirectoryWriter(root, overwrite=True,
protect=())` writes the same paths as files under `root`, refusing any that would resolve
outside it. Leading folders that are there under `root` are used as they are, the rest is
sanitised. Each file is written to a temporary `.gnnote-<random>.part` in its folder and
named only when complete (`os.replace`; with `overwrite=False`, as in place, `os.link`,
which never replaces a file -- where the file system has no hard links, `os.rename` on
Windows, which never replaces a file there either, and elsewhere the name is taken by
creating the file empty, `O_EXCL`, and then replaced; an interrupt at any point of that
removes the empty file again), so a write that fails half-way (a full disk, `EFBIG`, Ctrl-C)
leaves nothing under the output's name and a rerun converts the note. A file that is already there fails the item with `overwrite=False`, as does, always,
one that is one of the `protect` files (the run's inputs, compared by device and inode).
A streamed copy whose length is not the size listed fails too. Temporary files a killed run
left behind are junk to the planner.

`ChunkSink(write_chunk, chunk_size=8 MB)` hands the output on in chunks (`flush()` / `close()`
hand on the rest). `batch_filename(name, target)` is the download name: `Notes (Notability).zip`
(`(converted)` without a target).

### 10.5 Budgets (`Limits`)

| Field | Default | Exceeded |
|---|---|---|
| `max_members` | 200 000 | files a central directory (counted record by record, not trusted from the end record) or a folder may list: `BudgetError` before anything is read; a central directory above 64 MB too. The input and every nested archive opened count together: a nested archive past it is not opened (note) |
| `max_items` | 20 000 | notes beyond it are left out, with a plan note |
| `max_item_bytes` | 1 GB | one note (a package: all its files) read into memory: the item fails with `too_large`, the message pointing to `gnnote convert` (the browser passes 768 MB) |
| `max_ratio` | 1 000 | an archive member over 1 MB declaring more than ratio x its compressed size: `budget` |
| `max_total_bytes` | max(8 GB, 20 x the archive) | bytes all archive members may inflate to: later items fail with `budget` |
| `max_nested_bytes` | none | a compressed nested ZIP inflating to more is not opened (note pointing to `gnnote batch`); the browser sets its note limit, as its temporary files are in memory |
| `max_depth` | 2 | nested archives deeper than that are not expanded (note); one level deeper a ZIP that is one note is still an item |
| `max_path` | 1 024 | longer member paths are skipped (note) |
| `max_folder_depth` | 64 | paths in more folders are skipped (note) |
| `max_folders` | 100 000 | distinct folders of the input and its nested archives; files in further ones are skipped (note) |
| `max_sniffs` | 5 000 | head reads of files whose extension says nothing (note) |

Each package member still goes through the readers' own budgets (256 MB per member, 1 GB per
container, `readutil`). Hostile archives are covered in `tests/test_batch.py` (bombs through
LZMA, understated end records, oversized directories, hostile names, nesting, deep unique
paths, one stored archive listed under many names, 20 000 identical names).

### 10.6 Callers

* **CLI** (`gnnote batch DIR_OR_ZIP [-r] [--zip OUT.zip | -o OUTDIR] ...`): a directory
  without `-r` / `--zip` keeps the old behaviour (top level, outputs next to the inputs or in
  `-o`, files of the target format left alone), its outputs written by
  `DirectoryWriter.put` (a temporary name, a symbolic link at the output name never written
  through); next to the inputs it overwrites nothing either -- a note whose output name is
  taken, by another input (`X.goodnotes` beside `X.note`) or an earlier run, is reported
  (`skip`) and not converted -- and `-o OUTDIR` never replaces an input. `-r` walks sub-folders (mirrored into `-o`, or
  next to each input: then it is `in_place` -- nothing is copied, no report is written, no
  file is ever overwritten and a note whose output is already there is not converted again,
  so a second run changes nothing; `-o` naming the input folder itself, `DIR -r -o DIR`, is
  the same run). With `-o OUTDIR` the writer protects the inputs: an output that would
  replace one of them (OUTDIR holding the input folder) fails instead. `--zip` writes one ZIP
  (`OUT.zip.part` renamed when complete; when the rename fails -- the previous `OUT.zip` open
  in another program on Windows -- the complete `.part` is kept and its path printed). An
  output that cannot be written (`--zip` naming a folder, `-o` naming a file, a file where a
  parent folder should be) is refused before anything is read. Invalid options (`--simplify
  -5`, a `--name-encoding` that is no code page of file names: `rot13`, `utf-16`, EBCDIC,
  `idna`, which refuses the `replace` names are read with, `utf-7`, which reads `+` as the
  start of base64; see `name_code_page()`) are a usage error (exit 2). A ZIP
  input is always walked recursively into `--zip` (default `<name> (<Target app>).zip` next
  to it) or `-o OUTDIR`. One line per note (`ok` / `copy` / `FAIL`), warnings on stderr, the
  totals; exit 1 when a note failed. Ctrl-C finishes the note being converted and then the
  output with the notes done so far: the CLI's SIGINT handler only sets a flag that the loop
  reads between notes, so an interrupt never lands inside a write (`KeyboardInterrupt` raised
  right after a write returned, before `ZipStreamWriter` counted the bytes, used to leave the
  central directory with wrong offsets). A second Ctrl-C stops at once with exit status 130:
  the `.part` ZIP is removed (into a folder, the notes done so far stay); the flag is also
  read after each note, as Python drops an exception raised inside a `__del__`.
  Names from the archive (and the extensions of skipped files on the totals line, the
  title and warnings `info` prints, and the warnings and errors of `convert` and `info`,
  which quote member names) are printed through `display()` (no terminal escapes, no
  forged lines). A reader of stdout that goes away (`| head`, quitting `less`) does not stop
  the batch: stdout is pointed at `os.devnull` and the output is completed; so does any other
  error writing the listing (stdout on a full disk; a closed pipe on Windows is `EINVAL`).
  With no stdout or stderr at all (`None`: `pythonw.exe`, a closed descriptor `>&-`)
  every command runs, printing nothing there. Names not
  marked as UTF-8 prefer this computer's code page (section 10.1); `--name-encoding
  CODEPAGE` reads them in that code page without guessing. Names of DIR that are not UTF-8
  (an Explorer ZIP unpacked by `unzip`) are kept as they are on disk by `-r` and `-r -o
  OUTDIR`, and read as text in that code page for `--zip` (section 10.1).
* **Server** (`POST /api/batch`): one file part ending in `.zip` -> `ZipSource` over a
  `FileWindow` of the spooled upload; otherwise every file part is a file of a
  `FileListSource` (its filename the relative path). Parameters as `/api/convert` plus
  `include_pdf`, `name` and `lang` (language tags for the code page of names, section 10.1;
  `Accept-Language` after them); the response is `application/zip` with `X-GnNote-Batch-Totals`
  (the totals) and `X-GnNote-Batch-Items` (`[{path, status, output, format, targetFormat,
  code, error, warnings: count}]`, truncated with a final string past 60 000 characters);
  an upload that cannot be stored (a full disk) is a JSON 507, one that stalls (the handler's
  60 s timeout) a 408. The parts are counted while the body is parsed: more than
  `max_members` + 32 parts, or more than 32 form fields, is a 400 before anything else is
  built. Between two notes the handler checks whether the client closed the connection (the
  page's Cancel aborts the request) and then stops converting and answers nothing.
* **Browser worker** (Pyodide; the web page's own protocol is section 5). The worker keeps
  the `File` objects (posted to it by structured clone, nothing copied) and gives Python range
  reads; it steps the job so it can post progress and react to Cancel between notes:

  ```python
  import json
  from gnnote.batch import (RangeFile, ZipSource, FileListSource, ChunkSink, Limits, BatchJob,
                            classify_zip, inspect)
  from gnnote.convert import Options

  # read_range(start, end) is a JS function: new FileReaderSync().readAsArrayBuffer(file.slice(start, end))
  zip_file = RangeFile(file_size, read_range)
  kind = classify_zip(zip_file, file_name)                 # "note": the single-file path, as before
  source = ZipSource(zip_file, file_name)                  # or FileListSource([(rel_path, size, read_range_i), ...], folder)
  summary = json.dumps(inspect(source, target, include_pdf))
  limits = Limits(max_item_bytes=768 * 1024 ** 2,           # the page: BROWSER_NOTE_LIMIT
                  max_nested_bytes=768 * 1024 ** 2)         # temporary files are in memory here
  sink = ChunkSink(lambda chunk: post_chunk(to_js(chunk)), 8 * 1024 * 1024)   # Blob parts / FileSystemWritableFileStream
  job = BatchJob(source, Options(target=target, ...), sink, include_pdf=include_pdf, limits=limits,
                 progress=lambda done, total, path, status: post_progress(done, total, path, status))
  while job.step() is not None:   # in JS: await a macrotask between steps; stop on Cancel
      ...
  result = job.finish(cancelled)  # json.dumps(result.to_dict()) for the result card
  ```

  The JS callbacks receive Python `bytes`; `pyodide.ffi.to_js` copies a chunk into a
  `Uint8Array`. Every document and its bytes are released when its step returns.

  The web page's worker does not run this snippet inline: `gnnote/browser.py` wraps it
  (`classify(size, read, name)` and `Session(input_json, read, max_item_bytes)` with
  `inspect` / `start` / `step` / `finish` / `close`, JSON text in and out, failures as codes),
  so the same code runs under CPython in `tests/test_browser.py` (section 5.1). `start` uses
  the plan `inspect` made when the target and the PDF choice are the same (a nested archive is
  not planned twice), and the worker counts the reads of every request apart (a summary asked
  for during a batch cannot reset the batch's read spy).

### 10.7 Measured (manual run, not in CI)

A 2.18 GiB ZIP (2 336 972 846 bytes: seven real notes -- GoodNotes, Notability, two CollaNote
notes, one of them a package folder, Samsung Notes, Saber --, a PDF export, a text file and a
2.2 GB stored video that is skipped), Python 3.13 on Linux: through `RangeFile` + `BatchJob`
+ `ChunkSink` (the worker's path) classifying it read 135 597 bytes, the summary 70 061 bytes,
the conversion 26.5 MiB in 22 range reads (the largest 5.5 MiB); 1.4 s, peak RSS 78 MB.
`gnnote batch` on it: 1.5 s, 77 MB (`-o DIR`: 1.0 s, 75 MB). With the 2.2 GB file named
`.note` (copied, streamed) the output ZIP is 2 333 549 712 bytes with ZIP64 offsets and end
records: 3.7 s, 77 MB, and Info-ZIP's `unzip -t` finds no errors.

The worker snippet of 10.6 was run as written in Pyodide 314.0.7 (Python 3.14.2, under Node):
`read_range` a JS function returning `ArrayBuffer` slices, the chunks handed to JS through
`to_js`, progress posted from Python; the ZIP it produced passes `zipfile.testzip()`. The web
page itself runs it through `gnnote/browser.py` (section 5.1).

**In Chromium** (158, headless, Linux, 4 shared CPUs; the built page with a local Pyodide
314.0.7, the archive chosen in the file input; memory is the proportional set size, PSS, of
all the browser's processes, sampled every 100 ms, with the engine already loaded):

| Archive | Output | Summary | Converting | Reads (count / bytes / largest) | Browser PSS before → peak |
|---|---|---|---|---|---|
| the 2.18 GiB ZIP above (2.2 GB video skipped) | `Blob` download, 25.4 MiB | 0.2 s | 2.4 s | 21 / 26.4 MiB / 5.5 MiB | 423 → 538 MB |
| the same | straight to disk (save picker) | 0.2 s | 2.5 s | 21 / 26.4 MiB / 5.5 MiB | 504 → 596 MB |
| the same, the 2.2 GB file named `.note` (copied) | straight to disk, 2.17 GiB | 0.2 s | 12.5 s | 572 / 2.17 GiB / 5.5 MiB | 511 → 1 224 MB |
| the same | `Blob` download, 2.17 GiB | 0.2 s | 12.9 s | 572 / 2.17 GiB / 5.5 MiB | 512 → 3 326 MB |
| 2.11 GiB: 12 notes of 180 MB (copied) + 2 real notes | straight to disk, 2.11 GiB | 0.2 s | 13.2 s | 28 / 2.11 GiB / 180 MiB | 511 → 1 259 MB |
| the same | `Blob` download, 2.11 GiB | 0.2 s | 8.7 s | 28 / 2.11 GiB / 180 MiB | 511 → 3 756 MB |

No read is larger than the largest note (a copy over `max_item_bytes` streams in 4 MB reads),
and a skipped 2.2 GB member is never read. A `Blob` download keeps roughly the output's size
in memory until it is saved, up to a limit that depends on the RAM: with a persistent (not
incognito) Chromium profile on a 15 GB machine a 2.885 GB `Blob` output peaked at 3 991 MB of
browser PSS (1 414 MB saving straight to disk), and in a private or Playwright context, whose
blob storage is memory-only, a 2.9 GB output became unreadable -- the page then showed "Done"
and the download was cancelled. Hence the page checks "Save the ZIP straight to disk" by
default for inputs above 1 GB where the File System Access API exists, warns before
converting a selection above 1.5 GB whose ZIP can only be kept in memory, and reads every
`Blob` part and the ZIP's end record back before it offers the download, so a ZIP the browser
lost is an error that says what to do. Checked with the built page in a non-persistent
Chromium context (`tests/e2e/run.js`, "Save straight to disk" unticked) on a 3.15 GB ZIP of
one real note and twelve 250 MB notes that are copied: the 2.93 GB output's read-back failed
with the very `NotReadableError` text owners see ("The requested file could not be read,
typically due to permission problems ...") and the page showed `error.batch.blob` instead of
"Done" (browser RSS peaked at 4.2 GB). Firefox and Safari (the iPad included) have no save
picker: for archives of several gigabytes there, `gnnote batch` on a computer is the way. Writing to disk holds back the next note while more than 32 MB of output
wait to be written; within one note the output can run ahead of the disk (the 2.2 GB single
copy above). The page's runs used the in-browser engine; `tests/e2e/run.js --max-read`
repeats the read check in CI on a small archive with an 8 MB member that is not a note.
