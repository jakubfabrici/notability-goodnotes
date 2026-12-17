# End-to-end test of the browser UI

`run.js` drives the built `dist/` page in headless Chromium with Playwright:
it starts a static server for `dist/`, opens the page, uploads a sample
through the file input, clicks **Convert**, waits for the download triggered
by the **Download** button, saves it and prints one JSON line:

```json
{"ok": true, "outputPath": "...", "name": "test2.note", "size": 23820,
 "stats": {"pages": 1, "strokes": 820, "images": 0, "texts": 0, "pdfs": 0},
 "warnings": [], "sourceFormat": "goodnotes", "targetFormat": "notability",
 "engine": "browser", "shareButton": false, "ms": 2802}
```

Exit code 0 on success; on failure the JSON has `ok: false`, `error` and the
last browser console lines.

## Requirements

* Node 18+ and a global Playwright install (`npm i -g playwright`), used via
  `NODE_PATH=$(npm root -g)`.
* A Chromium binary: `--browser PATH` or `$PW_CHROMIUM`, default
  `/opt/pw-browsers/chromium`. It is launched with `--no-sandbox`.
* A built `dist/` (`python scripts/build_web.py`).

## Running

```sh
python scripts/build_web.py                      # dist/ with gnnote.zip (CDN Pyodide)
NODE_PATH=$(npm root -g) node tests/e2e/run.js --dist dist \
    --input tests/.samples/goodparse/samples/test2.goodnotes --expect-ext .note
```

When Chromium cannot reach `cdn.jsdelivr.net` (sandboxes with a
TLS-intercepting proxy, offline CI), serve a local copy of the five Pyodide
files instead; the script mounts the directory under `/pyodide/` and sets
`window.PYODIDE_BASE` through an init script before the page loads:

```sh
NODE_PATH=$(npm root -g) node tests/e2e/run.js --dist dist \
    --pyodide-dir /path/to/pyodide --input FILE --expect-ext .note
```

A build made with `--vendor-pyodide` already contains `dist/pyodide/`; the page
auto-detects it (HEAD `pyodide/pyodide.mjs`), or point at it explicitly with
`--pyodide-base /pyodide/`.

Other options: `--out PATH` (download target, default `tests/e2e/out/<name>`),
`--paper plain|pdf`, `--no-pressure`, `--simplify N`, `--lang sk|en`,
`--timeout MS`, `--port N`, `--verbose` (echo the browser console).

## Batches

A ZIP of notes in folders, a folder or several files take the batch flow; the script then
downloads the output ZIP, lists its members (`gnnote-report.txt` last, every converted or
copied note present) and prints `{ok, mode: "batch", outputPath, name, size, totals, items,
members, reads, ...}`. `tests/e2e/check_batch.py OUT.zip [--format F] [--expect-notes N]`
reads every note in it back with gnnote.

```sh
R="node tests/e2e/run.js --dist dist --pyodide-dir /path/to/pyodide"
$R --input Notes.zip --expect batch --to notability --max-read 6000000   # a ZIP of notes in folders
$R --input Big.zip --expect batch --max-read 8000000 --max-total-read 50000000 --timeout 900000
$R --input "Notebook.zip" --expect single --expect-ext .note             # a ZIP that is one note
$R --folder Notes --include-pdf --to goodnotes                          # the "Choose folder" input
$R --drop-folder Notes --lang uk                                        # a folder dropped on the page
$R --input a.goodnotes --input b.note --input c.goodnotes --cancel       # several files, cancelled
$R --input Notes.zip --save-to-disk                                     # showSaveFilePicker (stubbed)
$R --input a.goodnotes --remove-after-select a.goodnotes --expect-error unreadable
$R --input Notes.zip --break-blobs --expect-error output                 # the browser lost the ZIP
python tests/e2e/check_batch.py tests/e2e/out/"Notes (Notability).zip" --format notability
```

`--folder` widens the phone viewport while the folder is handed over (Chromium suppresses the
file chooser Playwright uses in a window narrower than 400 px). `--drop-folder` dispatches a
`drop` whose `DataTransfer` items return directory entries backed by real `File`s (a synthetic
`DataTransfer` has no entries). `--save-to-disk` replaces `showSaveFilePicker` with a handle in
the origin private file system. `--remove-after-select` chooses copies of the inputs from a
temporary folder and deletes one, so the page's read fails the way a cloud placeholder or a
moved file does. `--max-read` is the read spy: the worker counts every `FileReaderSync` range
read, and a single read larger than the limit fails the run (the summary's reads and the
batch's are counted apart); `--max-total-read` bounds the bytes the two read together, so a
file read whole that should only have been looked at (a skipped filler, a nested archive)
fails the run. Inputs over 1 GB start with "Save the ZIP straight to disk" ticked: without
`--save-to-disk` the script unticks it (the real picker would wait for a click forever), so
the ZIP is kept as Blob parts and downloaded. `--break-blobs` makes reading a Blob back fail
once the summary is shown (what a private window does when its blob storage is full): the page
must say so (`output`) instead of offering a download that cannot work. Inputs over 40 MB are handed over
by path (Playwright passes at most 50 MB as a buffer). Also `--screenshot PATH`, `--viewport
WxH`, `--color-scheme light|dark`, `--expect-items N`, `--expect-member PATH`.

The static server answers 404 for `api/*`, so the page always takes the
in-browser (Pyodide) engine. To test the server engine, run
`python -m gnnote.server` and open the page manually.

## How the page is observed

`app.js` publishes the last outcome on `window.__gnnoteLastResult`
(`{mode: "single", name, size, stats, warnings, sourceFormat, targetFormat, engine}`, for a
batch `{mode: "batch", name, size, totals, items, cancelled, notes, savedToDisk, reads,
summaryReads, engine}`, or `{error, code}`); the script waits for that, then clicks `#download` and uses
Playwright's download event. The downloaded file can be checked further with
`python -m gnnote info OUTPUT`.
