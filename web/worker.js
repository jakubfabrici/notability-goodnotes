// gnnote web UI - module worker that runs the Python converter under Pyodide.
//
// Protocol (see docs/design.md section 5):
//   main -> worker  {type:"init", pyodideBase, packageUrl}
//   worker -> main  {type:"progress", stage, message, loaded?, total?}*  then
//                   {type:"ready", python, version} | {type:"error", message, traceback}
//   main -> worker  {type:"convert", id, name, buffer, options}        (buffer transferred)
//   worker -> main  {type:"progress", stage:"converting", ...}*  then
//                   {type:"done", id, name, buffer, warnings, stats, sourceFormat, targetFormat}
//                   (buffer transferred)  |  {type:"error", id, message, traceback}
//
// Batches (a ZIP archive of notes, a folder, several files; gnnote/browser.py):
//   main -> worker  {type:"classify", id, file, name}      -> {type:"done", id, kind, reads}
//   main -> worker  {type:"inspect", id, token, input, target, includePdf, maxItemBytes}
//                                                          -> {type:"done", id, summary, reads}
//   main -> worker  {type:"batch", id, token, input, options, includePdf, maxItemBytes, chunks}
//   worker -> main  {type:"batch-start", id, total}, then per item
//                   {type:"batch-progress", id, done, total, path, status}* and
//                   {type:"chunk", id, blob, size}* (the output ZIP in order, as Blobs; with
//                   chunks:"buffers" {type:"chunk", id, buffer, size}, buffers transferred),
//                   then {type:"done", id, result, filename, reads}
//   main -> worker  {type:"written", id, bytes}  chunks:"buffers" only: the page has written
//                                         that much; the worker waits for it before the next
//                                         note when more than 32 MB are outstanding
//   main -> worker  {type:"cancel", id}   the batch stops after the current note and the ZIP
//                                         is finished with what was done
//   main -> worker  {type:"release"}      forget the opened input (another selection)
//   Errors: {type:"error", id, code?, message, traceback, reads?}; code is one of unreadable,
//   invalid, budget, output, error (gnnote/browser.py).
//   input = {kind:"zip", name, file} | {kind:"files", name, files:[File], paths:[string]}:
//   File objects arrive by structured clone (no bytes copied) and Python reads them in place
//   with FileReaderSync range reads, so a multi-gigabyte ZIP is never read whole (Chromium's
//   File.arrayBuffer() fails above about 2 GB with NotReadableError).  `reads` counts those
//   reads ({count, bytes, largest}): the page publishes it for tests/e2e/run.js.
//
// Pyodide needs a module worker because pyodide.asm.mjs is an ES module; it is
// loaded with a dynamic import so the base URL can be chosen at runtime (CDN,
// window.PYODIDE_BASE or a vendored ./pyodide/ directory).  The package arrives
// as gnnote.zip, is unpacked with pyodide.unpackArchive into PACKAGE_DIR on the
// Emscripten FS and that directory is put on sys.path.  Input bytes are handed
// to Python as a JS Uint8Array (JsProxy.to_bytes copies them into Python
// memory), the result bytes are copied out through PyProxy.getBuffer and every
// Python-side object is released afterwards so repeated conversions do not grow
// the WASM heap.  The worker stays alive between conversions.

const PACKAGE_DIR = "/gnnote-pkg";

let pyodide = null;
let convertFn = null;
let releaseFn = null;
let versionFn = null;
let classifyFn = null;
let sessionFn = null;
let initPromise = null;

function post(msg, transfer) {
  self.postMessage(msg, transfer || []);
}

function progress(stage, message, extra) {
  post(Object.assign({ type: "progress", stage: stage, message: message }, extra || {}));
}

function errorInfo(e) {
  // Pyodide's PythonError carries the full Python traceback in .message.
  const message = (e && e.message) ? String(e.message) : String(e);
  let traceback = e && e.stack ? String(e.stack) : "";
  if (e && e.constructor && e.constructor.name === "PythonError") {
    traceback = message;
  }
  const firstLine = message.split("\n").filter((l) => l.trim()).pop() || message;
  return { message: firstLine, traceback: traceback || message };
}

// Wrap fetch inside the worker during engine load so the ~13 MB of Pyodide
// assets report byte progress without being downloaded twice.
function installFetchCounter() {
  const originalFetch = self.fetch.bind(self);
  const counted = { loaded: 0, total: 0 };
  let lastReport = 0;

  function report(force) {
    const now = Date.now();
    if (!force && now - lastReport < 120) return;
    lastReport = now;
    progress("engine", "loading", { loaded: counted.loaded, total: counted.total });
  }

  self.fetch = async function (input, init) {
    const response = await originalFetch(input, init);
    try {
      if (!response.ok || !response.body) return response;
      // Every fetch during engine load is a distinct asset (wasm, stdlib zip,
      // lock file), so its Content-Length simply adds to the expected total.
      const len = Number(response.headers.get("content-length") || 0);
      if (len > 0) counted.total += len;
      const reader = response.body.getReader();
      const stream = new ReadableStream({
        pull(controller) {
          return reader.read().then(({ done, value }) => {
            if (done) {
              controller.close();
              report(true);
              return;
            }
            counted.loaded += value.byteLength;
            report(false);
            controller.enqueue(value);
          });
        },
        cancel(reason) {
          return reader.cancel(reason);
        },
      });
      return new Response(stream, {
        status: response.status,
        statusText: response.statusText,
        headers: response.headers,
      });
    } catch (e) {
      return response;
    }
  };
  return function uninstall() {
    self.fetch = originalFetch;
  };
}

async function fetchWithProgress(url, stage) {
  const response = await fetch(url, { cache: "no-cache" });
  if (!response.ok) {
    throw new Error("HTTP " + response.status + " for " + url);
  }
  if (!response.body) return await response.arrayBuffer();
  const total = Number(response.headers.get("content-length") || 0);
  const reader = response.body.getReader();
  const chunks = [];
  let loaded = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    chunks.push(value);
    loaded += value.byteLength;
    progress(stage, "loading", { loaded: loaded, total: total });
  }
  const out = new Uint8Array(loaded);
  let off = 0;
  for (const c of chunks) {
    out.set(c, off);
    off += c.byteLength;
  }
  return out.buffer;
}

const BRIDGE = `
import json, sys, traceback

_gn_last = {}

def _gn_convert(data_js, filename, opts_json):
    """Run gnnote.convert on the JS buffer; keep the result bytes in _gn_last."""
    global _gn_last
    _gn_last = {}
    try:
        from gnnote.convert import convert, Options
        data = data_js.to_bytes()
        opts = json.loads(opts_json)
        r = convert(data, filename, Options(**opts))
        del data
        _gn_last["data"] = r.data
        meta = {
            "ok": True,
            "filename": r.filename,
            "warnings": [str(w) for w in r.warnings],
            "stats": {str(k): v for k, v in dict(r.stats).items()},
            "sourceFormat": r.source_format,
            "targetFormat": r.target_format,
        }
        return json.dumps(meta)
    except Exception as e:  # report instead of raising so the traceback is clean
        return json.dumps({
            "ok": False,
            "message": "%s: %s" % (type(e).__name__, e),
            "traceback": traceback.format_exc(),
        })

def _gn_release():
    global _gn_last
    _gn_last = {}

def _gn_version():
    try:
        import gnnote
        return getattr(gnnote, "__version__", "")
    except Exception:
        return ""

def _gn_classify(size, read, name):
    from gnnote.browser import classify
    return classify(size, read, name)

def _gn_session(input_json, read, max_item_bytes):
    from gnnote.browser import Session
    return Session(input_json, read, max_item_bytes or None)
`;

const DEFAULT_CDN = "https://cdn.jsdelivr.net/pyodide/v314.0.7/full/";

async function loadEngine(base) {
  const mod = await import(/* webpackIgnore: true */ base + "pyodide.mjs");
  return mod.loadPyodide({ indexURL: base });
}

async function init(msg) {
  const base = String(msg.pyodideBase || DEFAULT_CDN);
  const cdn = String(msg.pyodideCdn || DEFAULT_CDN);
  const packageUrl = String(msg.packageUrl || "gnnote.zip");
  progress("engine", "loading", { loaded: 0, total: 0 });

  const uninstall = installFetchCounter();
  try {
    try {
      pyodide = await loadEngine(base);
    } catch (e) {
      // A vendored copy that does not load (missing files, a host answering HTML for
      // pyodide.mjs) must not leave the page without an engine: retry once from the CDN.
      if (base === cdn) throw e;
      console.warn("gnnote: Pyodide at " + base + " failed to load (" + (e && e.message ? e.message : e) + "); retrying from " + cdn);
      progress("engine", "loading", { loaded: 0, total: 0 });
      pyodide = await loadEngine(cdn);
    }
  } finally {
    uninstall();
  }

  progress("engine", "package");
  const zip = await fetchWithProgress(packageUrl, "package");
  try {
    pyodide.FS.mkdirTree(PACKAGE_DIR);
  } catch (e) {
    /* exists */
  }
  pyodide.unpackArchive(zip, "zip", { extractDir: PACKAGE_DIR });
  pyodide.runPython("import sys\nif " + JSON.stringify(PACKAGE_DIR) + " not in sys.path:\n    sys.path.insert(0, " + JSON.stringify(PACKAGE_DIR) + ")\n");
  pyodide.runPython(BRIDGE);
  // the three bridge functions are fetched once: every globals.get() creates a PyProxy
  convertFn = pyodide.globals.get("_gn_convert");
  releaseFn = pyodide.globals.get("_gn_release");
  versionFn = pyodide.globals.get("_gn_version");
  classifyFn = pyodide.globals.get("_gn_classify");
  sessionFn = pyodide.globals.get("_gn_session");
  const version = versionFn();
  const python = pyodide.runPython("import sys; sys.version.split()[0]");
  post({ type: "ready", python: String(python), version: String(version || "") });
}

async function convert(msg) {
  if (initPromise) await initPromise;
  if (!pyodide || !convertFn) throw new Error("engine not initialised");
  const name = String(msg.name || "input");
  const options = msg.options || {};
  progress("converting", "converting", { name: name });

  const input = new Uint8Array(msg.buffer);
  let outBuffer = null;
  let meta;
  try {
    const metaJson = convertFn(input, name, JSON.stringify(options));
    meta = JSON.parse(String(metaJson));
    if (meta.ok) {
      const last = pyodide.globals.get("_gn_last");
      const pyBytes = last.get("data");
      try {
        const view = pyBytes.getBuffer();
        try {
          outBuffer = view.data.slice().buffer;
        } finally {
          view.release();
        }
      } finally {
        pyBytes.destroy();
        last.destroy();
      }
    }
  } finally {
    // free Python-side bytes whatever happened
    try {
      releaseFn();
    } catch (e) {
      /* ignore */
    }
  }
  if (!meta.ok) {
    post({ type: "error", id: msg.id, message: meta.message, traceback: meta.traceback });
    return;
  }
  post(
    {
      type: "done",
      id: msg.id,
      name: meta.filename,
      buffer: outBuffer,
      warnings: meta.warnings || [],
      stats: meta.stats || {},
      sourceFormat: meta.sourceFormat,
      targetFormat: meta.targetFormat,
    },
    [outBuffer]
  );
}

// ---------- batches ----------

// Every request counts the reads of the chosen files it makes (the read spy of
// tests/e2e/run.js): a counter of its own, so a summary asked for while a batch runs cannot
// reset or add to the batch's numbers.
function newReads() {
  return { count: 0, bytes: 0, largest: 0 };
}
let syncReader = null;
let current = null; // {token, session (PyProxy of gnnote.browser.Session), reads}
const cancelled = new Set();
// Disk output: bytes the page has written so far per batch id, and who waits for more.
const written = new Map();
const writeWaiters = new Map();
// Before the next note, at most this much output may wait for the page to write it.
const MAX_UNWRITTEN = 32 * 1024 * 1024;

function wakeWriter(id) {
  const wake = writeWaiters.get(id);
  if (wake) {
    writeWaiters.delete(id);
    wake();
  }
}

function resetReads(reads) {
  reads.count = 0;
  reads.bytes = 0;
  reads.largest = 0;
}

/** read(index, start, end) over the chosen File objects: one FileReaderSync range read. */
function rangeReader(files, reads) {
  if (!syncReader) syncReader = new FileReaderSync();
  return (index, start, end) => {
    const file = files[index];
    const size = end - start;
    reads.count += 1;
    reads.bytes += size;
    if (size > reads.largest) reads.largest = size;
    // throws NotReadableError / NotFoundError for a cloud placeholder, a moved or changed file
    return syncReader.readAsArrayBuffer(file.slice(start, end));
  };
}

function inputFiles(input) {
  return input.kind === "zip" ? [input.file] : Array.from(input.files || []);
}

function inputJson(input) {
  // the page's language, then the browser's: the code pages preferred for names in a ZIP
  // archive that are not marked UTF-8 (gnnote.batch.name_encodings)
  const languages = Array.from(input.languages || []).map(String).slice(0, 16);
  if (input.kind === "zip") {
    return JSON.stringify({ kind: "zip", name: String(input.name || ""), size: input.file.size, languages: languages });
  }
  const files = Array.from(input.files || []);
  const paths = Array.from(input.paths || []);
  return JSON.stringify({
    kind: "files",
    name: String(input.name || ""),
    files: files.map((f, i) => [String(paths[i] || f.name), f.size]),
    languages: languages,
  });
}

function releaseSession() {
  if (!current) return;
  const session = current.session;
  current = null;
  try {
    session.close();
  } catch (e) {
    /* ignore */
  }
  try {
    session.destroy();
  } catch (e) {
    /* ignore */
  }
}

/** The session of the chosen input (reused while the same selection is shown): {session, reads}. */
async function sessionFor(msg) {
  if (initPromise) await initPromise;
  if (!pyodide || !sessionFn) throw new Error("engine not initialised");
  if (current && current.token === msg.token) return current;
  releaseSession();
  const input = msg.input || {};
  const reads = newReads();
  const session = sessionFn(inputJson(input), rangeReader(inputFiles(input), reads), msg.maxItemBytes || 0);
  current = { token: msg.token, session: session, reads: reads };
  return current;
}

function postFailure(id, answer, reads) {
  post({
    type: "error",
    id: id,
    code: answer.code || "error",
    message: answer.message || "error",
    traceback: answer.traceback || "",
    reads: reads || null,
  });
}

async function classify(msg) {
  if (initPromise) await initPromise;
  if (!pyodide || !classifyFn) throw new Error("engine not initialised");
  const reads = newReads();
  const file = msg.file;
  const read = rangeReader([file], reads);
  const answer = JSON.parse(String(classifyFn(file.size, (start, end) => read(0, start, end), String(msg.name || file.name))));
  if (!answer.ok) return postFailure(msg.id, answer, reads);
  post({ type: "done", id: msg.id, kind: answer.kind, reads: reads });
}

async function inspect(msg) {
  const { session, reads } = await sessionFor(msg);
  resetReads(reads);
  const answer = JSON.parse(String(session.inspect(msg.target || null, !!msg.includePdf)));
  if (!answer.ok) {
    releaseSession(); // reopen next time: the file may be readable again
    return postFailure(msg.id, answer, reads);
  }
  post({ type: "done", id: msg.id, summary: answer.summary, reads: reads });
}

// A macrotask boundary between two notes, so a "cancel" message can be handled; a
// MessageChannel message is not clamped like a nested setTimeout(0).
function nextTask() {
  return new Promise((resolve) => {
    const channel = new MessageChannel();
    channel.port1.onmessage = () => {
      channel.port1.close();
      resolve();
    };
    channel.port2.postMessage(null);
  });
}

async function runBatch(msg) {
  const id = msg.id;
  const { session, reads } = await sessionFor(msg);
  current = null; // this batch owns the session now: a later selection cannot close it under us
  resetReads(reads); // the summary's reads are not the batch's
  // The output ZIP leaves Python in chunks.  For a download each is copied straight out of the
  // WASM heap into a Blob (the browser's blob storage holds it, not a JavaScript heap, and
  // posting a Blob passes a handle); for a file on disk it is an ArrayBuffer transferred to the
  // page, which writes it and lets it go (its memory counts for the garbage collector, a
  // Blob's does not).
  const asBuffers = msg.chunks === "buffers";
  let posted = 0;
  written.set(id, 0);
  const writeChunk = (chunk) => {
    const view = chunk.getBuffer("u8");
    let part;
    try {
      part = asBuffers ? view.data.slice().buffer : new Blob([view.data]);
    } finally {
      view.release();
    }
    if (asBuffers) {
      posted += part.byteLength;
      post({ type: "chunk", id: id, buffer: part, size: part.byteLength }, [part]);
    } else {
      post({ type: "chunk", id: id, blob: part, size: part.size });
    }
  };
  const onProgress = (done, total, path, status) => {
    post({ type: "batch-progress", id: id, done: done, total: total, path: String(path), status: String(status) });
  };
  try {
    const started = JSON.parse(String(session.start(JSON.stringify(msg.options || {}), !!msg.includePdf, writeChunk, onProgress)));
    if (!started.ok) return postFailure(id, started, reads);
    post({ type: "batch-start", id: id, total: started.total });
    let stop = false;
    for (;;) {
      // backpressure for a file on disk: the page acknowledges what it wrote ("written");
      // one note's output may run ahead, but not the whole archive's
      while (asBuffers && posted - (written.get(id) || 0) > MAX_UNWRITTEN && !cancelled.has(id)) {
        await new Promise((resolve) => writeWaiters.set(id, resolve));
      }
      if (cancelled.has(id)) {
        stop = true;
        break;
      }
      if (session.step() !== 1) break;
      await nextTask();
    }
    const answer = JSON.parse(String(session.finish(stop)));
    if (!answer.ok) return postFailure(id, answer, reads);
    post({ type: "done", id: id, result: answer.result, filename: answer.filename, reads: reads });
  } finally {
    cancelled.delete(id);
    written.delete(id);
    writeWaiters.delete(id);
    // every document, buffer and proxy of this batch
    try {
      session.close();
    } catch (e) {
      /* ignore */
    }
    try {
      session.destroy();
    } catch (e) {
      /* ignore */
    }
  }
}

self.onmessage = async (event) => {
  const msg = event.data || {};
  if (msg.type === "cancel") {
    cancelled.add(msg.id);
    wakeWriter(msg.id);
    return;
  }
  if (msg.type === "written") {
    if (written.has(msg.id)) written.set(msg.id, msg.bytes);
    wakeWriter(msg.id);
    return;
  }
  if (msg.type === "release") {
    releaseSession();
    return;
  }
  try {
    if (msg.type === "init") {
      if (!initPromise) {
        initPromise = init(msg);
      }
      await initPromise;
    } else if (msg.type === "convert") {
      await convert(msg);
    } else if (msg.type === "classify") {
      await classify(msg);
    } else if (msg.type === "inspect") {
      await inspect(msg);
    } else if (msg.type === "batch") {
      await runBatch(msg);
    }
  } catch (e) {
    if (msg.type === "inspect") releaseSession();
    if (msg.type === "init") {
      initPromise = null; // allow the main thread to retry with another base URL
      pyodide = null;
      convertFn = null;
      releaseFn = null;
      versionFn = null;
      classifyFn = null;
      sessionFn = null;
    }
    const info = errorInfo(e);
    post({ type: "error", id: msg.id, stage: msg.type, message: info.message, traceback: info.traceback });
  }
};
