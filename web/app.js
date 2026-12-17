// gnnote web UI - main thread.
//
// Engine selection on load: GET api/health -> {"ok": true} means a gnnote
// server is behind this page and POST api/convert is used; otherwise the
// Python converter runs in the browser through web/worker.js (Pyodide).
// Pyodide assets come from window.PYODIDE_BASE if set, else from a sibling
// pyodide/ directory when pyodide/pyodide.mjs answers a HEAD request
// (vendored build), else from the jsDelivr CDN.
//
// One file is converted as before (a .zip only when it is one note: a OneNote notebook,
// a zipped CollaNote package ...).  A ZIP archive of notes, a folder (picker or drop) or
// several files at once make a batch (gnnote/batch.py): a summary first, then one output
// ZIP.  In the browser the File objects go to the worker as they are and Python reads them
// with range reads, so an archive of several gigabytes is never read whole (Chromium's
// File.arrayBuffer() fails above about 2 GB); the output ZIP comes back in chunks that
// become Blob parts or, with the File System Access API, go straight to a file on disk.

import { t, tn, applyLanguage, initialLang, rememberLang, currentLang, LANGS, LANG_NAMES } from "./i18n.js";
import { FORMATS } from "./formats.js";

const PYODIDE_CDN = "https://cdn.jsdelivr.net/pyodide/v314.0.7/full/";
// share sheets give up on very large files; above this only the download is offered
const SHARE_LIMIT = 1024 * 1024 * 1024;
const STAT_ORDER = ["pages", "strokes", "images", "texts", "pdfs"];
// target format -> element holding the options that only apply to it
const TARGET_OPTIONS = { notability: "opts-notability", pdf: "opts-pdf" };
const MIME_TYPES = {
  notability: "application/x-notability-note",
  goodnotes: "application/x-goodnotes",
  pdf: "application/pdf",
};
const MB = 1024 * 1024;
const GB = 1024 * MB;
// The largest single note the in-browser engine reads into memory (WASM is limited to 4 GB,
// and a note's bytes, its document and its output are there together): a bigger file fails
// with a message pointing to gnnote convert, which has no size limit.  It is lower than the
// 1 GB the command-line tool and the server take in a batch (gnnote/batch.py Limits), and it
// also bounds a compressed ZIP inside the input (the worker's temporary files are in memory).
const BROWSER_NOTE_LIMIT = 768 * MB;
// Above this input size the "save straight to disk" option starts checked.
const DISK_SUGGESTED = GB;
// Above this size of the notes found, the summary warns when the ZIP can only be kept in
// memory (Blob parts): browser blob storage is limited (a private window keeps it all in
// memory), see docs/design.md section 10.7.
const LARGE_IN_MEMORY = 1.5 * GB;
// A dropped folder is walked to at most this many files and this depth.
const DROP_MAX_FILES = 20000;
const DROP_MAX_DEPTH = 32;
// Rows rendered in the item lists (the report inside the ZIP has all of them).
const LIST_LIMIT = 500;
// Failure codes of gnnote/batch.py and gnnote/browser.py that have a translated text.
const ITEM_CODES = ["too_large", "unreadable", "invalid", "budget", "error", "cancelled"];
// iOS / iPadOS: webkitdirectory picks nothing useful there; iPadOS reports itself as a Mac.
const IS_IOS = /iPad|iPhone|iPod/.test(navigator.userAgent || "") ||
  (navigator.platform === "MacIntel" && (navigator.maxTouchPoints || 0) > 1);
const FOLDER_PICKER = !IS_IOS && "webkitdirectory" in document.createElement("input");

const $ = (id) => document.getElementById(id);
const el = {
  lang: $("lang"),
  dropzone: $("dropzone"),
  file: $("file"),
  folder: $("folder"),
  choose: $("choose"),
  chooseFolder: $("choose-folder"),
  ipadHint: $("ipad-hint"),
  fileInfo: $("file-info"),
  fileName: $("file-name"),
  fileDirection: $("file-direction"),
  target: $("target"),
  supported: $("supported"),
  fileError: $("file-error"),
  optsNone: $("opts-none"),
  pressure: $("pressure"),
  simplify: $("simplify"),
  convert: $("convert"),
  reset: $("reset"),
  progress: $("progress"),
  progressMessage: $("progress-message"),
  progressBytes: $("progress-bytes"),
  progressBar: $("progress-bar"),
  progressFill: $("progress-fill"),
  progressActions: $("progress-actions"),
  cancel: $("cancel"),
  result: $("result"),
  resultName: $("result-name"),
  download: $("download"),
  hostedHint: $("hosted-hint"),
  share: $("share"),
  shareNote: $("share-note"),
  stats: $("stats").querySelector("tbody"),
  warnings: $("warnings"),
  warningsNone: $("warnings-none"),
  warningsLang: $("warnings-lang"),
  batch: $("batch"),
  batchName: $("batch-name"),
  batchStatus: $("batch-status"),
  batchFormats: $("batch-formats"),
  batchCopy: $("batch-copy"),
  batchPdf: $("batch-pdf"),
  includePdf: $("include-pdf"),
  includePdfLabel: $("include-pdf-label"),
  batchSkipped: $("batch-skipped"),
  batchNotes: $("batch-notes"),
  batchNotesLang: $("batch-notes-lang"),
  batchLarge: $("batch-large"),
  batchList: $("batch-list"),
  batchListSummary: $("batch-list-summary"),
  batchItems: $("batch-items"),
  batchDisk: $("batch-disk"),
  saveToDisk: $("save-to-disk"),
  batchResult: $("batch-result"),
  batchResultHeading: $("batch-result-heading"),
  batchResultName: $("batch-result-name"),
  batchDownload: $("batch-download"),
  batchShare: $("batch-share"),
  batchShareNote: $("batch-share-note"),
  batchSaved: $("batch-saved"),
  batchCounts: $("batch-counts").querySelector("tbody"),
  batchFailedBox: $("batch-failed-box"),
  batchFailed: $("batch-failed"),
  batchResultNotes: $("batch-result-notes"),
  batchAll: $("batch-all"),
  batchAllSummary: $("batch-all-summary"),
  batchAllItems: $("batch-all-items"),
  batchWarningsLang: $("batch-warnings-lang"),
  error: $("error"),
  errorMessage: $("error-message"),
  errorHelp: $("error-help"),
  errorDetails: $("error-details"),
  errorTraceback: $("error-traceback"),
  engineStatus: $("engine-status"),
  version: $("version"),
};

const state = {
  file: null,           // File chosen by the user (one note)
  classifying: null,    // Promise: is the chosen .zip one note or an archive of notes?
  batch: null,          // a batch selection {kind: "zip"|"files", name, file | files+paths, size, token}
  summary: null,        // what the batch will do (gnnote.batch.inspect, or a names-only estimate)
  summarySeq: 0,
  scanning: false,      // a summary is being made (Convert waits for it)
  dropSeq: 0,           // a dropped folder being walked is used only if nothing replaced it meanwhile
  pdfCount: 0,          // PDF files in the batch selection (the checkbox label)
  engine: "unknown",    // "server" | "browser" | "failed"
  engineDetected: null, // Promise resolved once the engine is known
  engineError: null,
  worker: null,
  workerReady: null,    // Promise resolved when the worker posted "ready"
  workerProgress: null, // last engine progress {loaded,total}
  workerLoaded: false,  // the worker posted "ready"
  busy: false,
  run: null,            // the batch being converted {kind, id, stopping, xhr?}
  maxUpload: 0,         // server engine: largest accepted upload in bytes (from api/health)
  maxBatchUpload: 0,    // server engine: largest POST api/batch body
  versionInfo: null,    // version.json of the build, when it exists
  last: null,           // last result {file, name, stats, warnings, ...}
  lastUrl: null,        // object URL of the last result
  lastBatch: null,      // last batch result {name, blob, file, result, savedToDisk, ...}
  lastBatchUrl: null,
  seq: 0,
};

// ---------- helpers ----------

// Numbers in the page's language: "1,5 MB" in Slovak and Ukrainian, "1.5 MB" in English.
const numberFormats = new Map();

function formatNumber(value, digits) {
  const key = currentLang() + ":" + digits;
  let format = numberFormats.get(key);
  if (!format) {
    try {
      format = new Intl.NumberFormat(currentLang(), { minimumFractionDigits: digits, maximumFractionDigits: digits });
    } catch (err) {
      format = { format: (v) => v.toFixed(digits) };  // no Intl for this language
    }
    numberFormats.set(key, format);
  }
  return format.format(value);
}

function formatBytes(n) {
  if (!isFinite(n) || n < 0) return "?";
  if (n < 1024) return formatNumber(n, 0) + " B";
  if (n < 1024 * 1024) return formatNumber(n / 1024, 0) + " kB";
  if (n < GB) return formatNumber(n / (1024 * 1024), 1) + " MB";
  return formatNumber(n / GB, 2) + " GB";
}

function show(node, visible) {
  node.hidden = !visible;
}

function setProgress(message, bytes) {
  show(el.progress, true);
  el.progressMessage.textContent = message;
  if (bytes && bytes.loaded > 0) {
    const text = bytes.total > 0
      ? t("progress.engine.bytes", { loaded: formatBytes(bytes.loaded), total: formatBytes(bytes.total) })
      : t("progress.engine.bytes.unknown", { loaded: formatBytes(bytes.loaded) });
    el.progressBytes.textContent = text;
    show(el.progressBytes, true);
    if (bytes.total > 0) {
      show(el.progressBar, true);
      el.progressFill.style.width = Math.min(100, (100 * bytes.loaded) / bytes.total).toFixed(1) + "%";
    } else {
      show(el.progressBar, false);
    }
  } else {
    show(el.progressBytes, false);
    show(el.progressBar, false);
  }
}

/** Progress of a batch: a message, an optional second line and a bar at done/total. */
function setBatchProgress(message, done, total, note) {
  show(el.progress, true);
  el.progressMessage.textContent = message;
  el.progressBytes.textContent = note || "";
  show(el.progressBytes, !!note);
  show(el.progressBar, total > 0);
  if (total > 0) el.progressFill.style.width = Math.min(100, (100 * done) / total).toFixed(1) + "%";
}

function hideProgress() {
  show(el.progress, false);
  show(el.progressActions, false);
}

function showError(message, traceback, help) {
  show(el.error, true);
  el.errorMessage.textContent = message;
  el.errorHelp.textContent = help || "";
  show(el.errorHelp, !!help);
  if (traceback) {
    el.errorTraceback.textContent = traceback;
    show(el.errorDetails, true);
  } else {
    show(el.errorDetails, false);
  }
  el.error.scrollIntoView({ block: "nearest" });
}

function hideError() {
  show(el.error, false);
}

/** The error shown when the browser cannot read a chosen file (its raw message is only a detail). */
function readError(file, cause) {
  const name = (file && file.name) || "";
  // A folder dropped where the entries API is missing arrives as a File of size 0 without a
  // type whose reads fail.
  const folder = !!file && file.size === 0 && !file.type;
  const detail = cause ? ((cause.name ? cause.name + ": " : "") + (cause.message || String(cause))) : "";
  return Object.assign(new Error(t(folder ? "error.folder" : "error.unreadable", { name: name })), {
    help: t(folder ? "error.folder.help" : "error.unreadable.help"),
    traceback: detail,
    code: folder ? "folder" : "unreadable",
  });
}

function tooLargeError(file) {
  return Object.assign(new Error(t("error.toolarge.browser", {
    name: file.name, size: formatBytes(file.size), limit: formatBytes(BROWSER_NOTE_LIMIT),
  })), { help: t("error.toolarge.browser.help"), code: "too_large" });
}

function setEngineStatus() {
  const key = { server: "engine.server", browser: "engine.browser", failed: "engine.failed" }[state.engine] || "engine.unknown";
  el.engineStatus.setAttribute("data-i18n", key);
  el.engineStatus.textContent = t(key);
}

function formatById(id) {
  return FORMATS.find((f) => f.id === id) || null;
}

// A .zip is accepted as well: OneDrive downloads a OneNote notebook folder as one, and a
// renamed note file may end in .zip too. The converter recognises the format by content.
const CONTAINER_EXTENSIONS = [".zip"];

function readableExtensions() {
  return FORMATS.filter((f) => f.readable).flatMap((f) => f.inputExtensions);
}

// iOS shares a CollaNote package (a folder) as "Name.cnote.zip": the name before ".zip" still
// tells the app.
const ZIP_EXTENSION = CONTAINER_EXTENSIONS[0];

function isZipName(name) {
  return String(name || "").toLowerCase().endsWith(ZIP_EXTENSION);
}

function withoutZip(name) {
  const text = String(name || "");
  return isZipName(text) ? text.slice(0, -ZIP_EXTENSION.length) : text;
}

function containerExtensionOf(name) {
  const lower = String(name || "").toLowerCase();
  return CONTAINER_EXTENSIONS.find((ext) => lower.endsWith(ext)) || null;
}

/** The format a file name announces ("Name.cnote.zip" counts as .cnote); null when unknown. */
function sourceFormatOf(name) {
  const lower = withoutZip(name).toLowerCase();
  const fmt = FORMATS.find((f) => f.readable && f.inputExtensions.some((ext) => lower.endsWith(ext)));
  return fmt ? fmt.id : null;
}

/** Fill the "Convert to" list for a source format, keeping the previous choice when possible. */
function populateTargets(source) {
  const previous = el.target.value;
  el.target.textContent = "";
  for (const f of FORMATS) {
    if (!f.writable || f.id === source) continue;
    const opt = document.createElement("option");
    opt.value = f.id;
    opt.textContent = f.name;
    el.target.appendChild(opt);
  }
  const ids = Array.from(el.target.options, (o) => o.value);
  const src = formatById(source);
  const wanted = [previous, src && src.defaultTarget, "notability"].find((id) => id && ids.includes(id));
  if (wanted) el.target.value = wanted;
}

/** "Downloaded 4.2 MB of 13.5 MB" while the engine loads in the background, else "". */
function engineBytesText() {
  const p = state.workerProgress;
  if (state.engine === "server" || state.workerLoaded || !p || !(p.loaded > 0)) return "";
  return p.total > 0
    ? t("progress.engine.bytes", { loaded: formatBytes(p.loaded), total: formatBytes(p.total) })
    : t("progress.engine.bytes.unknown", { loaded: formatBytes(p.loaded) });
}

function updateDirection() {
  const src = formatById(state.file ? sourceFormatOf(state.file.name) : null);
  const dst = formatById(el.target.value);
  // a ZIP is classified by the engine: while it downloads (first use), say how far it is
  const loading = engineBytesText();
  el.fileDirection.textContent = state.classifying
    ? t("batch.checking") + (loading ? " " + t("progress.engine.loading") + " " + loading : "")
    : (src && dst ? t("file.direction", { from: src.name, to: dst.name }) : "");
  const group = dst ? TARGET_OPTIONS[dst.id] : null;
  for (const id of Object.values(TARGET_OPTIONS)) show($(id), id === group);
  show(el.optsNone, !!dst && !group);
}

function readOptions() {
  const paper = (document.querySelector('input[name="paper"]:checked') || {}).value || "plain";
  let simplify = parseFloat(el.simplify.value);
  if (!isFinite(simplify) || simplify < 0) simplify = 0;
  const options = { paper: paper, pressure: !!el.pressure.checked, simplify: simplify };
  if (el.target.value) options.target = el.target.value;
  if (options.target === "pdf") {
    options.pdf_ink = (document.querySelector('input[name="pdf_ink"]:checked') || {}).value || "flatten";
  }
  return options;
}

function batchReady() {
  const s = state.summary;
  return !!state.batch && !state.scanning && !!s && (s.estimate || s.itemCount > 0);
}

function updateConvertButton() {
  const ready = state.batch ? batchReady() : (!!state.file && !state.classifying);
  el.convert.disabled = !ready || state.busy || state.engine === "failed";
  el.convert.textContent = state.batch ? t("convert.batch") : t(state.last ? "convert.again" : "convert");
  // While a conversion runs the selected file must not change: its result would be shown
  // under another file's name (or with no file selected at all).
  el.reset.disabled = state.busy;
  el.choose.disabled = state.busy;
  el.chooseFolder.disabled = state.busy;
  el.file.disabled = state.busy;
  el.folder.disabled = state.busy;
  el.includePdf.disabled = state.busy || !state.summary;
  el.saveToDisk.disabled = state.busy;
  // the target and its options apply to the whole run: changing them midway would re-plan
  // the summary for another target while the batch goes on with the first one
  el.target.disabled = state.busy;
  el.pressure.disabled = state.busy;
  el.simplify.disabled = state.busy;
  for (const radio of document.querySelectorAll('input[name="paper"], input[name="pdf_ink"]')) radio.disabled = state.busy;
  el.dropzone.classList.toggle("busy", state.busy);
  el.dropzone.setAttribute("aria-disabled", state.busy ? "true" : "false");
}

// ---------- language ----------

function setLanguage(lang) {
  applyLanguage(lang);
  rememberLang(lang);
  setEngineStatus();
  renderSupported();
  if (state.file) describeFile(state.file);
  if (state.batch) renderSummary();
  if (state.last) renderResult(state.last);
  if (state.lastBatch) renderBatchResult(state.lastBatch);
  updateConvertButton();
}

for (const code of LANGS) {
  const opt = document.createElement("option");
  opt.value = code;
  opt.lang = code;
  opt.textContent = LANG_NAMES[code] || code;
  el.lang.appendChild(opt);
}

el.lang.addEventListener("change", () => {
  setLanguage(el.lang.value);
});

// ---------- file selection ----------

function describeFile(file) {
  el.fileName.textContent = t("file.selected", { name: file.name, size: formatBytes(file.size) });
  populateTargets(sourceFormatOf(file.name));
  updateDirection();
  show(el.fileInfo, true);
}

el.target.addEventListener("change", () => {
  if (state.busy) return; // disabled while converting; the summary belongs to the running batch
  updateDirection();
  // the summary says which notes are copied and what every output is called
  if (state.batch && state.engine !== "server") refreshSummary();
  else if (state.batch) renderSummary();
});

function renderSupported() {
  const names = FORMATS.filter((f) => f.readable).map((f) => f.name);
  el.supported.textContent = t("app.supported", { list: names.join(", ") });
}

/** Forget the current selection, its summary and the results shown for it. */
function clearSelection() {
  hideError();
  show(el.result, false);
  show(el.batchResult, false);
  show(el.fileError, false);
  state.last = null;
  state.lastBatch = null;
  state.file = null;
  state.classifying = null;
  if (state.batch && state.worker) state.worker.postMessage({ type: "release" });
  state.batch = null;
  state.summary = null;
  state.scanning = false;
  state.summarySeq += 1;
  state.dropSeq += 1; // a folder still being walked no longer replaces what is chosen now
  show(el.batch, false);
  show(el.fileInfo, false);
}

function acceptFile(file) {
  if (state.busy) return;
  clearSelection();
  if (!file) {
    updateConvertButton();
    return;
  }
  if (!sourceFormatOf(file.name) && !containerExtensionOf(file.name)) {
    show(el.fileInfo, false);
    el.fileError.textContent = t("file.badext", { list: readableExtensions().concat(CONTAINER_EXTENSIONS).join(", ") });
    show(el.fileError, true);
    updateConvertButton();
    if (file.size === 0 && !file.type) probeFolder(file);
    return;
  }
  state.file = file;
  if (isZipName(file.name) && !sourceFormatOf(file.name)) classifyChosenZip(file);
  describeFile(file);
  show(el.reset, true);
  updateConvertButton();
}

/** A dropped folder without the entries API: its File reads fail. Say it is a folder. */
function probeFolder(file) {
  file.slice(0, 1).arrayBuffer().then(
    () => {},
    (e) => {
      if (state.file || state.batch) return;
      show(el.fileError, false);
      const err = readError(file, e);
      window.__gnnoteLastResult = { error: err.message, code: err.code };
      showError(err.message, err.traceback, err.help);
    }
  );
}

/** Is the chosen .zip one note (today's flow) or an archive of notes (a batch)? */
function classifyChosenZip(file) {
  const promise = (async () => {
    await state.engineDetected;
    return state.engine === "server" ? classifyViaServer(file) : classifyViaWorker(file);
  })();
  state.classifying = promise;
  promise.then(
    (kind) => {
      if (state.file !== file || state.classifying !== promise) return;
      state.classifying = null;
      if (kind === "archive") {
        acceptBatch({ kind: "zip", name: file.name, file: file });
        return;
      }
      describeFile(file);
      updateConvertButton();
    },
    (e) => {
      if (state.file !== file || state.classifying !== promise) return;
      state.classifying = null;
      clearSelection();
      updateConvertButton();
      const err = e && e.code === "unreadable" ? readError(file, e) : e;
      window.__gnnoteLastResult = { error: err.message, code: err.code || "error" };
      showError(err.message, err.traceback || "", err.help || "");
    }
  );
}

/** Several files, a folder or a ZIP archive of notes: show what a batch would do. */
function acceptBatch(selection) {
  if (state.busy) return;
  clearSelection();
  selection.token = ++state.seq;
  selection.size = selection.kind === "zip"
    ? selection.file.size
    : selection.files.reduce((sum, f) => sum + f.size, 0);
  state.batch = selection;
  state.pdfCount = 0;
  el.includePdf.checked = false;
  el.saveToDisk.checked = canSaveToDisk() && selection.size > DISK_SUGGESTED;
  populateTargets(null);
  updateDirection();
  show(el.batch, true);
  show(el.reset, true);
  renderSummary();
  updateConvertButton();
  refreshSummary();
}

/** Files from the file input or a drop: one file keeps today's flow, several make a batch. */
function acceptFiles(files, paths, name, notes) {
  const list = Array.from(files || []);
  if (!list.length) return;
  if (list.length === 1 && !paths) {
    acceptFile(list[0]);
    return;
  }
  acceptBatch({
    kind: "files",
    name: name || "",
    files: list,
    paths: paths || list.map((f) => f.name),
    notes: notes || [],
  });
}

el.file.addEventListener("change", () => {
  const files = Array.from(el.file.files || []);
  el.file.value = ""; // choosing the same file again fires "change" again
  acceptFiles(files);
});

el.folder.addEventListener("change", () => {
  const files = Array.from(el.folder.files || []);
  el.folder.value = "";
  if (!files.length) {
    if (state.busy) return;
    clearSelection();
    el.fileError.textContent = t("drop.empty");
    show(el.fileError, true);
    updateConvertButton();
    return;
  }
  const paths = files.map((f) => f.webkitRelativePath || f.name);
  acceptFiles(files, paths, commonFolder(paths));
});

/** The first folder of every path when they all share it ("Notes/..." -> "Notes"), else "". */
function commonFolder(paths) {
  let first = null;
  for (const p of paths) {
    const parts = String(p).split("/");
    if (parts.length < 2) return "";
    if (first === null) first = parts[0];
    else if (parts[0] !== first) return "";
  }
  return first || "";
}

function openPicker(ev) {
  if (ev) ev.preventDefault();
  if (state.busy) return;
  el.file.click();
}
el.choose.addEventListener("click", (ev) => {
  ev.stopPropagation();
  openPicker(ev);
});
el.chooseFolder.addEventListener("click", (ev) => {
  ev.stopPropagation();
  ev.preventDefault();
  if (state.busy) return;
  el.folder.click();
});
el.dropzone.addEventListener("click", (ev) => {
  if (ev.target === el.file || ev.target === el.folder) return;
  openPicker(ev);
});
el.dropzone.addEventListener("keydown", (ev) => {
  if (ev.target !== el.dropzone) return; // the buttons inside handle their own keys
  if (ev.key === "Enter" || ev.key === " ") openPicker(ev);
});

["dragenter", "dragover"].forEach((type) => {
  el.dropzone.addEventListener(type, (ev) => {
    ev.preventDefault();
    ev.dataTransfer.dropEffect = "copy";
    el.dropzone.classList.add("dragover");
  });
});
["dragleave", "dragend"].forEach((type) => {
  el.dropzone.addEventListener(type, () => el.dropzone.classList.remove("dragover"));
});
el.dropzone.addEventListener("drop", (ev) => {
  ev.preventDefault();
  el.dropzone.classList.remove("dragover");
  if (state.busy) return;
  const dt = ev.dataTransfer;
  if (!dt) return;
  // The entries must be taken now: the DataTransfer is emptied when the event ends.
  const items = Array.from(dt.items || []).filter((i) => i.kind === "file");
  const entries = items.map((i) => (typeof i.webkitGetAsEntry === "function" ? i.webkitGetAsEntry() : null));
  const files = Array.from(dt.files || []);
  handleDrop(entries, files);
});
// Dropping anywhere else on the page must not navigate away from the app.
window.addEventListener("dragover", (ev) => ev.preventDefault());
window.addEventListener("drop", (ev) => ev.preventDefault());

/** A drop: one file keeps today's flow; folders are walked (never read as a file). */
function handleDrop(entries, files) {
  const known = entries.filter(Boolean);
  if (!known.length || known.length !== entries.length || !known.some((e) => e.isDirectory)) {
    acceptFiles(files);
    return;
  }
  clearSelection();
  const seq = state.dropSeq;
  updateConvertButton(); // nothing is selected while the folder is walked
  show(el.batch, true);
  for (const node of [el.batchFormats, el.batchCopy, el.batchPdf, el.batchSkipped, el.batchNotes,
    el.batchNotesLang, el.batchList, el.batchDisk, el.batchLarge]) show(node, false);
  el.batchName.textContent = "";
  el.batchStatus.textContent = t("batch.scanning");
  collectEntries(known).then(
    (found) => {
      // a file chosen, another drop or Reset meanwhile replaced this folder
      if (state.busy || seq !== state.dropSeq) return;
      if (!found.files.length) {
        clearSelection();
        el.fileError.textContent = t("drop.empty");
        show(el.fileError, true);
        updateConvertButton();
        return;
      }
      const notes = [];
      if (found.truncated) notes.push(t("drop.truncated", { n: DROP_MAX_FILES }));
      if (found.failed.length) notes.push(t("drop.failed", { n: found.failed.length, name: found.failed[0] }));
      const dirs = known.filter((e) => e.isDirectory);
      const name = known.length === 1 ? known[0].name : (dirs.length === 1 && commonFolder(found.paths)) || "";
      acceptFiles(found.files, found.paths, name, notes);
    },
    (e) => {
      if (state.busy || seq !== state.dropSeq) return;
      clearSelection();
      updateConvertButton();
      showError(t("error.batch", { error: e && e.message ? e.message : String(e) }));
    }
  );
}

function readDirectory(entry) {
  const reader = entry.createReader();
  return new Promise((resolve, reject) => {
    const all = [];
    const next = () => reader.readEntries((batch) => {
      if (!batch.length) {
        resolve(all);
        return;
      }
      all.push(...batch);
      next();
    }, reject);
    next();
  });
}

function entryFile(entry) {
  return new Promise((resolve, reject) => entry.file(resolve, reject));
}

/** Walk dropped entries (FileSystemDirectoryEntry recursion) into Files and relative paths. */
async function collectEntries(roots) {
  const found = { files: [], paths: [], failed: [], truncated: false };
  const stack = roots.slice().reverse().map((entry) => ({ entry: entry, depth: 0 }));
  while (stack.length) {
    const { entry, depth } = stack.pop();
    const path = String(entry.fullPath || entry.name || "").replace(/^\/+/, "");
    if (entry.isFile) {
      if (found.files.length >= DROP_MAX_FILES) {
        found.truncated = true;
        break;
      }
      try {
        found.files.push(await entryFile(entry));
        found.paths.push(path || entry.name);
      } catch (e) {
        found.failed.push(path || entry.name);
      }
    } else if (entry.isDirectory) {
      if (depth >= DROP_MAX_DEPTH) {
        found.truncated = true;
        continue;
      }
      let children;
      try {
        children = await readDirectory(entry);
      } catch (e) {
        found.failed.push((path || entry.name) + "/");
        continue;
      }
      children.sort((a, b) => (a.name < b.name ? 1 : a.name > b.name ? -1 : 0));
      for (const child of children) stack.push({ entry: child, depth: depth + 1 });
    }
  }
  return found;
}

el.reset.addEventListener("click", () => {
  if (state.busy) return;
  clearSelection();
  el.file.value = "";
  el.folder.value = "";
  show(el.reset, false);
  populateTargets(null);
  updateDirection();
  updateConvertButton();
});

// ---------- batch summary ----------

/** What the batch would do: gnnote.batch.inspect in the worker, or a names-only estimate. */
async function refreshSummary() {
  const sel = state.batch;
  if (!sel) return;
  const seq = ++state.summarySeq;
  state.scanning = true;
  updateConvertButton();
  try {
    await state.engineDetected;
    if (state.engine !== "server" && !state.workerLoaded && !state.summary) {
      el.batchStatus.textContent = t("progress.engine.loading");
    }
    const summary = state.engine === "server"
      ? estimateSummary(sel)
      : await inspectViaWorker(sel, el.target.value || null, el.includePdf.checked);
    if (seq !== state.summarySeq || state.batch !== sel) return;
    state.summary = summary;
    if (!summary.estimate) {
      state.pdfCount = summary.includePdf ? (summary.counts.pdf || 0) : summary.pdfSkipped;
    }
    renderSummary();
  } catch (e) {
    if (seq !== state.summarySeq || state.batch !== sel) return;
    const err = batchError(e, sel);
    clearSelection();
    window.__gnnoteLastResult = { error: err.message, code: err.code || "error" };
    showError(err.message, err.traceback || "", err.help || "");
  } finally {
    if (seq === state.summarySeq) {
      state.scanning = false;
      updateConvertButton();
    }
  }
}

/** A translated error for a batch that could not be opened or run. */
function batchError(e, sel) {
  if (e && e.translated) return e;
  const code = e && e.code;
  const name = sel ? (sel.kind === "zip" ? sel.file.name : sel.name || t("batch.selection")) : "";
  const detail = e && e.message ? e.message : String(e);
  const traceback = (e && e.traceback) || detail;
  if (code === "unreadable") {
    return Object.assign(readError(sel && sel.kind === "zip" ? sel.file : { name: name, size: 1 }, e), { traceback: traceback });
  }
  if (code === "invalid" && sel && sel.kind === "zip") {
    return Object.assign(new Error(t("error.batch.invalid", { name: name })), { traceback: traceback, code: code });
  }
  if (code === "budget") {
    return Object.assign(new Error(t("error.batch.budget", { name: name, error: detail })), { traceback: traceback, code: code });
  }
  if (code === "output") {
    return Object.assign(new Error(t("error.batch.output", { error: detail })), { traceback: traceback, code: code });
  }
  return Object.assign(new Error(t("error.batch", { error: detail })), { traceback: traceback, code: code || "error", help: e && e.help });
}

/** The server engine has no summary call: count the chosen files by their extension. */
function estimateSummary(sel) {
  if (sel.kind === "zip") return { estimate: true, zip: true };
  const counts = {};
  const folders = new Set();
  let pdf = 0;
  for (const path of sel.paths) {
    const slash = path.lastIndexOf("/");
    folders.add(slash >= 0 ? path.slice(0, slash) : "");
    const fmt = sourceFormatOf(path);
    if (fmt === "pdf") pdf += 1;
    else if (fmt) counts[fmt] = (counts[fmt] || 0) + 1;
  }
  state.pdfCount = pdf;
  return { estimate: true, zip: false, fileCount: sel.paths.length, folders: folders.size, counts: counts };
}

function formatCounts(counts, names) {
  return Object.entries(counts || {})
    .sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1))
    .map(([id, n]) => ((names && names[id]) || (formatById(id) || { name: id }).name) + " " + n)
    .join(" · ");
}

function renderSummary() {
  const sel = state.batch;
  if (!sel) return;
  const s = state.summary;
  el.batchName.textContent = sel.kind === "zip"
    ? t("file.selected", { name: sel.file.name, size: formatBytes(sel.size) })
    : sel.name
      ? t("batch.files", { name: sel.name, count: sel.files.length, size: formatBytes(sel.size) })
      : t("batch.files.unnamed", { count: sel.files.length, size: formatBytes(sel.size) });
  for (const node of [el.batchFormats, el.batchCopy, el.batchSkipped, el.batchNotes, el.batchNotesLang,
    el.batchList]) show(node, false);
  const notes = (sel.notes || []).slice();
  let english = 0; // planning notes of the converter (English)
  if (!s) {
    const loading = engineBytesText();
    el.batchStatus.textContent = loading ? t("progress.engine.loading") + " " + loading : t("batch.scanning");
    show(el.batchPdf, false);
  } else if (s.estimate) {
    el.batchStatus.textContent = s.zip
      ? t("batch.server.zip")
      : (s.folders > 1 ? t("batch.server.folders", { folders: s.folders }) + " " : "") + t("batch.server");
    const formats = formatCounts(s.counts);
    el.batchFormats.textContent = formats;
    show(el.batchFormats, !!formats);
    show(el.batchPdf, s.zip || state.pdfCount > 0);
    el.includePdfLabel.textContent = s.zip ? t("batch.pdf.any") : t("batch.pdf", { n: state.pdfCount });
  } else {
    let status = s.itemCount > 0 ? tn("batch.found", s.itemCount) : t("batch.none");
    if (s.itemCount > 0 && s.folders > 1) status += " " + tn("batch.infolders", s.folders);
    el.batchStatus.textContent = s.itemCount > 0 ? status + "." : status;
    const formats = formatCounts(s.counts, s.formats);
    el.batchFormats.textContent = formats;
    show(el.batchFormats, !!formats);
    const target = formatById(s.target);
    if (s.actions.copy > 0 && target) {
      el.batchCopy.textContent = t("batch.copy", { format: target.name, n: s.actions.copy });
      show(el.batchCopy, true);
    }
    show(el.batchPdf, state.pdfCount > 0 || el.includePdf.checked);
    el.includePdfLabel.textContent = t("batch.pdf", { n: state.pdfCount });
    const others = Object.entries(s.skipped || {}).filter(([ext]) => ext !== ".pdf");
    const otherCount = others.reduce((sum, [, n]) => sum + n, 0);
    if (otherCount > 0) {
      others.sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1));
      const list = others.slice(0, 6).map(([ext, n]) => (ext || t("batch.skipped.noext")) + " " + n).join(", ") + (others.length > 6 ? ", …" : "");
      el.batchSkipped.textContent = t("batch.skipped", { n: otherCount, list: list });
      show(el.batchSkipped, true);
    }
    for (const note of s.notes || []) notes.push(note);
    english = (s.notes || []).length;
    renderItems(el.batchItems, s.items, (item) => summaryRow(item), t("batch.list.more", { n: Math.max(0, s.items.length - LIST_LIMIT) }));
    el.batchListSummary.textContent = t("batch.list", { n: s.itemCount });
    show(el.batchList, s.itemCount > 0);
  }
  show(el.batchDisk, canSaveToDisk() && (!s || s.estimate || s.itemCount > 0));
  el.batchNotes.textContent = "";
  for (const note of notes) {
    const li = document.createElement("li");
    li.textContent = note;
    el.batchNotes.appendChild(li);
  }
  show(el.batchNotes, notes.length > 0);
  show(el.batchNotesLang, english > 0 && currentLang() !== "en");
  renderLargeWarning();
}

/**
 * A large selection whose ZIP can only be kept in memory (Blob parts) may not fit the
 * browser's blob storage: say so before converting, with what to do instead.
 */
function renderLargeWarning() {
  const sel = state.batch;
  const s = state.summary;
  const disk = canSaveToDisk();
  // the output is about the size of the notes converted or copied (skipped files do not count)
  const size = sel ? (s && !s.estimate ? s.totalBytes : sel.size) : 0;
  const large = !!sel && size > LARGE_IN_MEMORY && state.engine !== "server" && !(disk && el.saveToDisk.checked);
  if (large) {
    el.batchLarge.textContent = t("batch.large", { size: formatBytes(size) }) + " " +
      t(disk ? "batch.large.disk" : "batch.large.nodisk");
  }
  show(el.batchLarge, large);
}

el.saveToDisk.addEventListener("change", renderLargeWarning);

/** Straight to disk: only in the browser engine and where the File System Access API exists. */
function canSaveToDisk() {
  return state.engine !== "server" && typeof window.showSaveFilePicker === "function";
}

/** Fill a list with at most LIST_LIMIT rows built by makeRow (the rest are counted). */
function renderItems(list, items, makeRow, moreText) {
  list.textContent = "";
  const shown = items.slice(0, LIST_LIMIT);
  for (const item of shown) list.appendChild(makeRow(item));
  if (items.length > shown.length) {
    const li = document.createElement("li");
    li.className = "item more";
    li.textContent = moreText;
    list.appendChild(li);
  }
}

function summaryRow(item) {
  const li = document.createElement("li");
  li.className = "item";
  const path = document.createElement("span");
  path.className = "item-path";
  path.textContent = item.path;
  const meta = document.createElement("span");
  meta.className = "item-meta";
  meta.textContent = (item.formatName || item.format) + " → " + item.output;
  li.append(path, meta);
  if (item.action === "copy") li.classList.add("copy");
  return li;
}

el.includePdf.addEventListener("change", () => {
  if (!state.batch) return;
  if (state.engine === "server") renderSummary();
  else refreshSummary();
});

// ---------- engine detection ----------

function pyodideCdn() {
  const info = state.versionInfo;
  if (info && info.pyodide && typeof info.pyodide.cdn === "string" && info.pyodide.cdn) {
    return info.pyodide.cdn;
  }
  return PYODIDE_CDN;
}

async function detectPyodideBase() {
  if (typeof window.PYODIDE_BASE === "string" && window.PYODIDE_BASE) {
    return new URL(window.PYODIDE_BASE, location.href).href;
  }
  const local = new URL("pyodide/", location.href).href;
  const info = state.versionInfo || (await loadVersion());
  if (info && info.pyodide && info.pyodide.vendored === true) {
    return local; // scripts/build_web.py --vendor-pyodide wrote the copy next to the page
  }
  try {
    const probe = new URL("pyodide/pyodide.mjs", location.href).href;
    const r = await fetch(probe, { method: "HEAD", cache: "no-cache" });
    // A static host with a SPA fallback answers 200 + index.html for every unknown path;
    // only a non-HTML answer counts as a vendored copy.
    const ctype = (r.headers.get("content-type") || "").toLowerCase();
    if (r.ok && !ctype.startsWith("text/html")) return local;
  } catch (e) {
    /* no vendored copy */
  }
  return pyodideCdn();
}

function startWorker() {
  if (state.worker) return state.workerReady;
  if (typeof Worker === "undefined") {
    return Promise.reject(new Error(t("error.noworker")));
  }
  const worker = new Worker(new URL("./worker.js", import.meta.url), { type: "module" });
  state.worker = worker;
  state.workerReady = new Promise((resolve, reject) => {
    const pending = new Map(); // id -> {resolve, reject, onEvent?}
    worker.__pending = pending;
    worker.onmessage = (event) => {
      const msg = event.data || {};
      if (msg.type === "progress") {
        onWorkerProgress(msg);
      } else if (msg.type === "ready") {
        state.workerProgress = null;
        state.workerLoaded = true;
        resolve(msg);
      } else if (msg.type === "done") {
        const p = pending.get(msg.id);
        if (p) {
          pending.delete(msg.id);
          p.resolve(msg);
        }
      } else if (msg.type === "error") {
        if (msg.stage === "init") {
          reject(new Error(msg.message + (msg.traceback ? "\n" + msg.traceback : "")));
          return;
        }
        const p = pending.get(msg.id);
        if (p) {
          pending.delete(msg.id);
          p.reject(Object.assign(new Error(msg.message), { traceback: msg.traceback, code: msg.code, reads: msg.reads }));
        }
      } else {
        // batch-start, batch-progress and chunk messages of a running request
        const p = pending.get(msg.id);
        if (p && p.onEvent) p.onEvent(msg);
      }
    };
    worker.onerror = (ev) => {
      const err = new Error(ev.message || "worker error");
      reject(err);
      for (const p of pending.values()) p.reject(err);
      pending.clear();
    };
  });
  detectPyodideBase().then((base) => {
    const packageUrl = new URL("gnnote.zip", location.href).href;
    // pyodideCdn is the fallback the worker retries with when the vendored copy fails to load
    worker.postMessage({ type: "init", pyodideBase: base, pyodideCdn: pyodideCdn(), packageUrl: packageUrl });
  });
  return state.workerReady;
}

/** Drop the worker (a failed start, or "stop now" during a batch); the next use starts a new one. */
function dropWorker(reason) {
  const worker = state.worker;
  state.worker = null;
  state.workerReady = null;
  state.workerProgress = null;
  state.workerLoaded = false;
  if (!worker) return;
  try {
    worker.terminate();
  } catch (e) {
    /* ignore */
  }
  if (worker.__pending) {
    for (const p of worker.__pending.values()) p.reject(reason || new Error("stopped"));
    worker.__pending.clear();
  }
}

/** Start (or reuse) the worker; a translated error when the engine cannot be loaded. */
async function readyWorker() {
  try {
    await startWorker();
  } catch (e) {
    // drop the broken worker so the next click starts a fresh one
    dropWorker();
    throw Object.assign(new Error(t("error.engine", { error: e.message.split("\n")[0] })), {
      traceback: e.message,
      help: t("error.engine.help"),
      translated: true,
    });
  }
  return state.worker;
}

/** Post a request to the worker; resolves with its "done" message. */
function workerRequest(worker, msg, transfer, onEvent) {
  const done = new Promise((resolve, reject) => {
    worker.__pending.set(msg.id, { resolve: resolve, reject: reject, onEvent: onEvent });
  });
  worker.postMessage(msg, transfer || []);
  return done;
}

function onWorkerProgress(msg) {
  if (!state.busy && state.workerReady) {
    // engine warming up in the background: only show once the user converts, or while a
    // chosen ZIP or folder waits for it (classification, the summary)
    state.workerProgress = msg;
    if (msg.stage === "engine" || msg.stage === "package") {
      if (state.classifying) updateDirection();
      else if (state.batch && !state.summary) renderSummary();
    }
    return;
  }
  renderEngineProgress(msg);
}

function renderEngineProgress(msg) {
  if (msg.stage === "engine") {
    setProgress(t("progress.engine.loading"), { loaded: msg.loaded || 0, total: msg.total || 0 });
  } else if (msg.stage === "package") {
    setProgress(t("progress.engine.package"), { loaded: msg.loaded || 0, total: msg.total || 0 });
  } else if (msg.stage === "converting") {
    setProgress(t("progress.converting", { name: msg.name || "" }));
  }
}

async function detectEngine() {
  setEngineStatus();
  try {
    const r = await fetch(new URL("api/health", location.href).href, { cache: "no-store" });
    if (r.ok) {
      const j = await r.json().catch(() => null);
      if (j && j.ok === true) {
        state.engine = "server";
        state.maxUpload = typeof j.maxUpload === "number" && j.maxUpload > 0 ? j.maxUpload : 0;
        state.maxBatchUpload = typeof j.maxBatchUpload === "number" && j.maxBatchUpload > 0 ? j.maxBatchUpload : 0;
        setEngineStatus();
        updateConvertButton();
        return;
      }
    }
  } catch (e) {
    /* no server */
  }
  state.engine = "browser";
  setEngineStatus();
  updateConvertButton();
  // Warm the engine up in the background; errors surface when converting.
  startWorker().catch((e) => {
    state.engineError = e;
  });
}

// ---------- one note ----------

async function convertViaServer(file, options) {
  if (state.maxUpload && file.size > state.maxUpload) {
    // The server answers 413 and closes the socket before the body is read, which the
    // browser reports as a network error: refuse here with a readable message instead.
    throw new Error(t("error.toolarge", { size: formatBytes(file.size), limit: formatBytes(state.maxUpload) }));
  }
  setProgress(t("progress.uploading"));
  const q = new URLSearchParams({
    paper: options.paper,
    pressure: options.pressure ? "true" : "false",
    simplify: String(options.simplify),
  });
  if (options.target) q.set("to", options.target);
  if (options.pdf_ink) q.set("pdf_ink", options.pdf_ink);
  const form = new FormData();
  form.append("file", file, file.name);
  let r;
  try {
    r = await fetch(new URL("api/convert?" + q.toString(), location.href).href, {
      method: "POST",
      body: form,
    });
  } catch (e) {
    // the browser could not read the file to send it (or the server is gone)
    if (e && (e.name === "NotReadableError" || e.name === "NotFoundError")) throw readError(file, e);
    throw e;
  }
  if (!r.ok) {
    let text = "";
    try {
      text = await r.text();
    } catch (e) {
      /* ignore */
    }
    throw Object.assign(new Error(t("error.server", { status: r.status })), { traceback: text });
  }
  setProgress(t("progress.converting", { name: file.name }));
  const blob = await r.blob();
  let warnings = [];
  try {
    warnings = JSON.parse(r.headers.get("X-GnNote-Warnings") || "[]");
  } catch (e) {
    warnings = [];
  }
  let stats = {};
  try {
    stats = JSON.parse(r.headers.get("X-GnNote-Stats") || "{}");
  } catch (e) {
    stats = {};
  }
  let name = responseFilename(r);
  const src = r.headers.get("X-GnNote-Source-Format") || sourceFormatOf(file.name);
  const srcFmt = formatById(src);
  const target = options.target || (srcFmt && srcFmt.defaultTarget) || "notability";
  if (!name) name = swapExtension(file.name, target);
  return {
    name: name,
    blob: blob,
    warnings: Array.isArray(warnings) ? warnings : [],
    stats: stats && typeof stats === "object" ? stats : {},
    sourceFormat: src,
    targetFormat: target,
  };
}

/** The download name a server response gives (Content-Disposition, then X-GnNote-Filename). */
function responseFilename(headers) {
  const get = (key) => (typeof headers.getResponseHeader === "function"
    ? headers.getResponseHeader(key)
    : headers.headers.get(key));
  let name = null;
  const cd = get("Content-Disposition") || "";
  const star = /filename\*=UTF-8''([^;]+)/i.exec(cd);
  const plain = /filename="?([^";]+)"?/i.exec(cd);
  if (star) name = decodeURIComponent(star[1]);
  else if (plain) name = plain[1];
  const hinted = get("X-GnNote-Filename");
  if (!name && hinted) {
    try {
      name = decodeURIComponent(hinted);
    } catch (e) {
      name = hinted;
    }
  }
  return name;
}

function swapExtension(name, target) {
  const dst = formatById(target);
  const src = formatById(sourceFormatOf(name));
  // "Name.cnote.zip" -> "Name", "Notebook.zip" (a OneNote download) -> "Notebook"
  let stem = withoutZip(name);
  const ext = src
    ? src.inputExtensions.find((e) => stem.toLowerCase().endsWith(e))
    : containerExtensionOf(stem);
  if (ext) stem = stem.slice(0, stem.length - ext.length);
  return stem + (dst ? dst.extension : "");
}

async function convertViaWorker(file, options) {
  if (file.size > BROWSER_NOTE_LIMIT) throw tooLargeError(file);
  if (state.workerProgress) renderEngineProgress(state.workerProgress);
  else setProgress(t("progress.engine.loading"));
  const worker = await readyWorker();
  setProgress(t("progress.reading"));
  let buffer;
  try {
    buffer = await file.arrayBuffer();
  } catch (e) {
    // NotReadableError / NotFoundError: a cloud placeholder, a moved or changed file, a folder
    throw readError(file, e);
  }
  setProgress(t("progress.converting", { name: file.name }));
  const id = ++state.seq;
  const msg = await workerRequest(worker, { type: "convert", id: id, name: file.name, buffer: buffer, options: options }, [buffer]);
  const mime = MIME_TYPES[msg.targetFormat] || "application/octet-stream";
  return {
    name: msg.name,
    blob: new Blob([msg.buffer], { type: mime }),
    warnings: msg.warnings || [],
    stats: msg.stats || {},
    sourceFormat: msg.sourceFormat,
    targetFormat: msg.targetFormat,
  };
}

// ---------- ZIP classification ----------

async function classifyViaWorker(file) {
  const worker = await readyWorker();
  const msg = await workerRequest(worker, { type: "classify", id: ++state.seq, file: file, name: file.name });
  return msg.kind;
}

/**
 * Where a ZIP's central directory starts (end records parsed from the file's last 64 KB,
 * ZIP64 included), so the server can classify it from the head and the tail alone.
 */
async function zipDirectoryStart(file) {
  const size = file.size;
  const tailLen = Math.min(size, 65536 + 22);
  const tail = new DataView(await file.slice(size - tailLen).arrayBuffer());
  let eocd = -1;
  for (let i = tailLen - 22; i >= 0; i--) {
    if (tail.getUint32(i, true) === 0x06054b50) {
      eocd = i;
      break;
    }
  }
  if (eocd < 0) return null;
  let cdSize = tail.getUint32(eocd + 12, true);
  let cdOffset = tail.getUint32(eocd + 16, true);
  let end = size - tailLen + eocd;
  if (eocd >= 20 && tail.getUint32(eocd - 20, true) === 0x07064b50) {
    const z64 = Number(tail.getBigUint64(eocd - 12, true));
    if (z64 >= 0 && z64 + 56 <= size) {
      const rec = new DataView(await file.slice(z64, z64 + 56).arrayBuffer());
      if (rec.getUint32(0, true) === 0x06064b50) {
        cdSize = Number(rec.getBigUint64(40, true));
        cdOffset = Number(rec.getBigUint64(48, true));
        end = z64;
      }
    }
  }
  return { size: cdSize, start: Math.max(0, Math.min(cdOffset, end - cdSize)) };
}

async function classifyViaServer(file) {
  const HEAD = 64 * 1024;
  let dir;
  try {
    dir = await zipDirectoryStart(file);
  } catch (e) {
    throw readError(file, e);
  }
  if (!dir) return "note"; // not a ZIP: the single-file path says what it is
  if (dir.size > 64 * 1024 * 1024) return "archive"; // the batch reports the budget
  const size = file.size;
  let tailOffset = Math.max(0, Math.min(dir.start, size - (65536 + 22 + 76)));
  if (tailOffset <= HEAD) tailOffset = size; // small: the head is the whole file
  const head = file.slice(0, Math.min(size, tailOffset === size ? size : HEAD));
  const form = new FormData();
  form.append("head", head, "head");
  form.append("tail", file.slice(tailOffset), "tail");
  const q = new URLSearchParams({ name: file.name, size: String(size), tail_offset: String(tailOffset) });
  let r;
  try {
    r = await fetch(new URL("api/classify?" + q.toString(), location.href).href, { method: "POST", body: form });
  } catch (e) {
    if (e && (e.name === "NotReadableError" || e.name === "NotFoundError")) throw readError(file, e);
    return "note";
  }
  if (!r.ok) return "note"; // an older server without api/classify: today's single-file path
  const j = await r.json().catch(() => null);
  return j && j.kind === "archive" ? "archive" : "note";
}

// ---------- batches ----------

/**
 * The page's language, then the browser's: a ZIP archive made by Windows' "Compressed folder"
 * holds names in the system's DOS code page (852 for Slovak, 866 for Ukrainian) without saying
 * so, and the converter prefers the code pages of these languages when it reads them.
 */
function nameLanguages() {
  const browser = Array.from(navigator.languages || (navigator.language ? [navigator.language] : []));
  return [currentLang(), ...browser].map(String).slice(0, 16);
}

function workerInput(sel) {
  return sel.kind === "zip"
    ? { kind: "zip", name: sel.file.name, file: sel.file, languages: nameLanguages() }
    : { kind: "files", name: sel.name, files: sel.files, paths: sel.paths, languages: nameLanguages() };
}

async function inspectViaWorker(sel, target, includePdf) {
  const worker = await readyWorker();
  const msg = await workerRequest(worker, {
    type: "inspect",
    id: ++state.seq,
    token: sel.token,
    input: workerInput(sel),
    target: target,
    includePdf: includePdf,
    maxItemBytes: BROWSER_NOTE_LIMIT,
  });
  return Object.assign(msg.summary, { reads: msg.reads }); // the read spy of tests/e2e/run.js
}

/** The download name the converter gives a batch: "<folder or ZIP name> (<Target app>).zip". */
function batchFilename(name, target) {
  let base = String(name || "").replace(/\\/g, "/").replace(/\/+$/, "").split("/").pop() || "notes";
  if (isZipName(base)) base = withoutZip(base) || "notes";
  const fmt = formatById(target);
  return base + " (" + (fmt ? fmt.name : "converted") + ").zip";
}

function progressText(done, total, path, status) {
  if (status === "converting" || status === "copying") {
    return t(status === "copying" ? "batch.progress.copying" : "batch.progress.converting", {
      i: done + 1, total: total, path: path,
    });
  }
  return null;
}

async function batchViaWorker(sel, options, includePdf, disk) {
  const worker = await readyWorker();
  const id = ++state.seq;
  const run = { kind: "browser", id: id, worker: worker, stopping: false, done: 0, total: 0 };
  state.run = run;
  show(el.progressActions, true);
  el.cancel.textContent = t("batch.cancel");
  setBatchProgress(t("batch.scanning"), 0, 0);
  const parts = [];
  let written = 0;
  let onDisk = 0;
  let writing = Promise.resolve();
  let writeError = null;
  const onEvent = (msg) => {
    if (msg.type === "chunk") {
      written += msg.size;
      if (disk) {
        const buffer = msg.buffer;
        const size = msg.size;
        writing = writing
          .then(() => (writeError ? null : disk.writable.write(buffer)))
          .then(() => {
            onDisk += size;
            worker.postMessage({ type: "written", id: id, bytes: onDisk }); // backpressure
          })
          .catch((e) => {
            if (!writeError) {
              writeError = e;
              worker.postMessage({ type: "cancel", id: id }); // nothing more can be saved
            }
          });
      } else {
        parts.push(msg.blob); // Blob parts, never one big ArrayBuffer
      }
    } else if (msg.type === "batch-start") {
      run.total = msg.total;
      setBatchProgress(t("batch.scanning"), 0, msg.total, run.stopping ? t("batch.cancelling") : "");
    } else if (msg.type === "batch-progress") {
      run.done = msg.done;
      run.total = msg.total;
      const text = progressText(msg.done, msg.total, msg.path, msg.status);
      if (text) run.message = text;
      setBatchProgress(run.message || "", msg.done, msg.total, run.stopping ? t("batch.cancelling") : "");
    }
  };
  const msg = await workerRequest(worker, {
    type: "batch",
    id: id,
    token: sel.token,
    input: workerInput(sel),
    options: options,
    includePdf: includePdf,
    maxItemBytes: BROWSER_NOTE_LIMIT,
    chunks: disk ? "buffers" : "blobs",
  }, [], onEvent);
  setBatchProgress(t("batch.progress.finishing"), run.total, run.total);
  await writing;
  if (writeError) throw Object.assign(new Error(writeError.message || String(writeError)), { code: "output" });
  if (disk) await disk.writable.close();
  const blob = disk ? null : new Blob(parts, { type: "application/zip" });
  if (blob) await checkBlob(parts, blob, written);
  parts.length = 0;
  return {
    name: msg.filename,
    blob: blob,
    size: written,
    savedToDisk: disk ? disk.name : null,
    result: msg.result,
    reads: msg.reads,
  };
}

/**
 * Make sure the browser really kept the ZIP built from Blob parts: when its blob storage runs
 * out (a private window keeps blobs in memory only, with a limit) a Blob exists but cannot
 * be read, and its download fails later without a word.  Reading the last byte of every part
 * and the end record of the ZIP (its last 22 bytes) is cheap and fails then.
 */
async function checkBlob(parts, blob, expected) {
  let ok = blob.size === expected;
  let detail = ok ? "" : "the ZIP is " + blob.size + " bytes, " + expected + " were written";
  if (ok) {
    try {
      for (const part of parts) {
        if (part.size > 0) await part.slice(part.size - 1).arrayBuffer();
      }
      const end = new DataView(await blob.slice(Math.max(0, blob.size - 22)).arrayBuffer());
      ok = end.byteLength === 22 && end.getUint32(0, true) === 0x06054b50;
      if (!ok) detail = "the end of the ZIP is missing";
    } catch (e) {
      ok = false;
      detail = (e && e.name ? e.name + ": " : "") + (e && e.message ? e.message : String(e));
    }
  }
  if (ok) return;
  throw Object.assign(new Error(t("error.batch.blob", { size: formatBytes(expected) })), {
    help: t(canSaveToDisk() ? "error.batch.blob.help.disk" : "error.batch.blob.help"),
    traceback: detail,
    code: "output",
    translated: true,
  });
}

/** POST api/batch with an upload progress bar (XMLHttpRequest reports it; fetch does not). */
async function batchViaServer(sel, options, includePdf) {
  if (state.maxBatchUpload && sel.size > state.maxBatchUpload) {
    throw Object.assign(new Error(t("error.toolarge", { size: formatBytes(sel.size), limit: formatBytes(state.maxBatchUpload) })), { translated: true });
  }
  const q = new URLSearchParams({
    paper: options.paper,
    pressure: options.pressure ? "true" : "false",
    simplify: String(options.simplify),
    include_pdf: includePdf ? "true" : "false",
    name: sel.kind === "zip" ? sel.file.name : (sel.name || "notes"), // as the browser engine names it
    lang: nameLanguages().join(","),
  });
  if (options.target) q.set("to", options.target);
  if (options.pdf_ink) q.set("pdf_ink", options.pdf_ink);
  const form = new FormData();
  if (sel.kind === "zip") form.append("file", sel.file, sel.file.name);
  else sel.files.forEach((f, i) => form.append("file", f, sel.paths[i])); // the filename is the relative path
  const xhr = new XMLHttpRequest();
  const run = { kind: "server", xhr: xhr, stopping: false };
  state.run = run;
  show(el.progressActions, true);
  // the server sends the ZIP only when it is done: stopping keeps nothing (it stops too)
  el.cancel.textContent = t("batch.cancel.server");
  setBatchProgress(t("batch.progress.uploading", { loaded: formatBytes(0), total: formatBytes(sel.size) }), 0, sel.size);
  const response = await new Promise((resolve, reject) => {
    xhr.open("POST", new URL("api/batch?" + q.toString(), location.href).href);
    xhr.responseType = "blob";
    xhr.upload.onprogress = (ev) => {
      const total = ev.lengthComputable ? ev.total : sel.size;
      if (ev.loaded >= total) setBatchProgress(t("batch.progress.server"), 0, 0);
      else setBatchProgress(t("batch.progress.uploading", { loaded: formatBytes(ev.loaded), total: formatBytes(total) }), ev.loaded, total);
    };
    xhr.upload.onload = () => setBatchProgress(t("batch.progress.server"), 0, 0);
    xhr.onload = () => resolve(xhr);
    xhr.onerror = () => reject(Object.assign(new Error(t("error.server", { status: xhr.status || 0 })), { translated: true }));
    xhr.onabort = () => reject(Object.assign(new Error(t("batch.stopped")), { stopped: true }));
    xhr.send(form);
  });
  if (response.status !== 200) {
    let text = "";
    try {
      text = await response.response.text();
    } catch (e) {
      /* ignore */
    }
    throw Object.assign(new Error(t("error.server", { status: response.status })), { traceback: text, translated: true });
  }
  let totals = {};
  let items = [];
  try {
    totals = JSON.parse(response.getResponseHeader("X-GnNote-Batch-Totals") || "{}");
  } catch (e) {
    totals = {};
  }
  try {
    items = JSON.parse(response.getResponseHeader("X-GnNote-Batch-Items") || "[]");
  } catch (e) {
    items = [];
  }
  const notes = items.filter((i) => typeof i === "string"); // the header was cut short
  items = items.filter((i) => i && typeof i === "object");
  const blob = response.response;
  await checkBlob([blob], blob, blob.size); // the response is kept in blob storage too
  return {
    name: responseFilename(response) || batchFilename(q.get("name"), options.target),
    blob: blob,
    size: blob.size,
    savedToDisk: null,
    result: {
      source: q.get("name"),
      target: options.target || null,
      cancelled: false,
      totals: totals,
      items: items,
      skipped: {},
      notes: notes,
    },
    reads: null,
  };
}

/** Ask where to save the ZIP (File System Access API); null when not wanted or not possible. */
async function pickDiskTarget(sel, target) {
  if (state.engine === "server" || el.batchDisk.hidden || !el.saveToDisk.checked) return null;
  if (typeof window.showSaveFilePicker !== "function") return null;
  const name = batchFilename(sel.kind === "zip" ? sel.file.name : sel.name, target);
  const handle = await window.showSaveFilePicker({
    suggestedName: name,
    types: [{ description: "ZIP", accept: { "application/zip": [".zip"] } }],
  });
  return { handle: handle, name: handle.name || name, writable: await handle.createWritable() };
}

async function runBatchConversion() {
  const sel = state.batch;
  if (!sel || state.busy || !batchReady()) return;
  const options = readOptions();
  const includePdf = !!el.includePdf.checked;
  let disk = null;
  try {
    // the picker needs the click's user activation: it is the first thing awaited
    disk = await pickDiskTarget(sel, options.target);
  } catch (e) {
    if (e && e.name === "AbortError") return; // the user closed the picker
    disk = null; // not allowed here: keep the ZIP in memory instead
  }
  state.busy = true;
  hideError();
  show(el.result, false);
  show(el.batchResult, false);
  updateConvertButton();
  try {
    const res = state.engine === "server"
      ? await batchViaServer(sel, options, includePdf)
      : await batchViaWorker(sel, options, includePdf, disk);
    if (state.batch !== sel) return; // the selection was reset meanwhile
    res.engine = state.engine;
    res.file = res.blob ? new File([res.blob], res.name, { type: "application/zip" }) : null;
    if (state.lastBatchUrl) URL.revokeObjectURL(state.lastBatchUrl);
    state.lastBatchUrl = res.file ? URL.createObjectURL(res.file) : null;
    state.lastBatch = res;
    hideProgress();
    renderBatchResult(res);
    const r = res.result;
    window.__gnnoteLastResult = {
      mode: "batch",
      name: res.name,
      size: res.size,
      totals: r.totals,
      cancelled: !!r.cancelled,
      items: (r.items || []).map((i) => ({
        path: i.path,
        status: i.status,
        output: i.output,
        format: i.format,
        targetFormat: i.targetFormat,
        code: i.code,
        error: i.error,
        warnings: Array.isArray(i.warnings) ? i.warnings.length : (i.warnings || 0),
      })),
      notes: r.notes || [],
      savedToDisk: res.savedToDisk,
      reads: res.reads,
      summaryReads: (state.summary && state.summary.reads) || null,
      engine: state.engine,
    };
    el.batchResult.scrollIntoView({ block: "nearest" });
  } catch (e) {
    hideProgress();
    if (disk) {
      try {
        await disk.writable.abort();
      } catch (e2) {
        /* ignore */
      }
    }
    if (e && e.stopped) {
      window.__gnnoteLastResult = { error: t("batch.stopped"), code: "stopped" };
      showError(t("batch.stopped"));
    } else {
      const err = batchError(e, sel);
      window.__gnnoteLastResult = { error: err.message, code: err.code || "error" };
      showError(err.message, err.traceback || "", err.help || "");
    }
  } finally {
    state.run = null;
    state.busy = false;
    show(el.progressActions, false);
    updateConvertButton();
  }
}

el.cancel.addEventListener("click", () => {
  const run = state.run;
  if (!run) return;
  if (run.kind === "server") {
    run.xhr.abort();
    return;
  }
  if (!run.stopping) {
    // the worker finishes the note it is on, then closes the ZIP with what was done
    run.stopping = true;
    run.worker.postMessage({ type: "cancel", id: run.id });
    el.cancel.textContent = t("batch.stopnow");
    setBatchProgress(run.message || el.progressMessage.textContent, run.done, run.total, t("batch.cancelling"));
    return;
  }
  // "Stop now": a long note cannot be interrupted inside Python, so the worker goes (and
  // with it the half-written ZIP); the next conversion starts a new one.
  dropWorker(Object.assign(new Error(t("batch.stopped")), { stopped: true }));
  startWorker().catch((e) => {
    state.engineError = e;
  });
});

function countRow(label, value) {
  const tr = document.createElement("tr");
  const a = document.createElement("td");
  const b = document.createElement("td");
  a.textContent = label;
  b.textContent = String(value);
  tr.append(a, b);
  return tr;
}

/** The translated reason of a failed item (the converter's English text is shown below it). */
function itemReason(item, sel, engine) {
  if (!item.code || !ITEM_CODES.includes(item.code)) return item.error || "";
  if (item.code === "unreadable" && sel && sel.kind === "zip") return t("batch.code.unreadable.zip");
  // the server has its own limit: "too large for the browser" would be wrong there
  if (item.code === "too_large" && engine === "server") return t("batch.code.too_large.server");
  return t("batch.code." + item.code);
}

function resultRow(item, sel, engine) {
  const li = document.createElement("li");
  li.className = "item status-" + item.status;
  const head = document.createElement("span");
  head.className = "item-path";
  const badge = document.createElement("span");
  badge.className = "badge";
  badge.textContent = t("batch.status." + item.status);
  head.append(badge, document.createTextNode(" " + item.path));
  li.appendChild(head);
  if (item.output && item.status !== "failed" && item.status !== "skipped") {
    const meta = document.createElement("span");
    meta.className = "item-meta";
    meta.textContent = "→ " + item.output;
    li.appendChild(meta);
  }
  if (item.status === "failed" || (item.status === "skipped" && item.code)) {
    const why = document.createElement("span");
    why.className = "item-reason";
    why.textContent = itemReason(item, sel, engine);
    li.appendChild(why);
    if (item.error && item.code !== "cancelled") {
      const detail = document.createElement("span");
      detail.className = "item-detail";
      detail.textContent = item.error;
      li.appendChild(detail);
    }
  }
  const warnings = Array.isArray(item.warnings) ? item.warnings : [];
  const count = Array.isArray(item.warnings) ? warnings.length : (item.warnings || 0);
  if (count > 0) {
    if (warnings.length) {
      const details = document.createElement("details");
      details.className = "item-warnings";
      const summary = document.createElement("summary");
      summary.textContent = t("batch.warnings", { n: count });
      const ul = document.createElement("ul");
      for (const w of warnings) {
        const wl = document.createElement("li");
        wl.textContent = String(w);
        ul.appendChild(wl);
      }
      details.append(summary, ul);
      li.appendChild(details);
    } else {
      const span = document.createElement("span");
      span.className = "item-meta";
      span.textContent = t("batch.warnings", { n: count });
      li.appendChild(span);
    }
  }
  return li;
}

function renderBatchResult(res) {
  const r = res.result;
  const sel = state.batch;
  show(el.batchResult, true);
  el.batchResultHeading.textContent = r.cancelled ? t("batch.result.cancelled") : t("batch.result.done");
  el.batchResultName.textContent = res.name;
  show(el.batchDownload, !!res.file);
  if (res.file) {
    el.batchDownload.href = state.lastBatchUrl;
    el.batchDownload.download = res.name;
  }
  el.batchSaved.textContent = res.savedToDisk ? t("batch.saved", { name: res.savedToDisk }) : "";
  show(el.batchSaved, !!res.savedToDisk);

  const totals = r.totals || {};
  el.batchCounts.textContent = "";
  const rows = [["converted", true], ["copied", false], ["failed", false], ["notProcessed", false], ["skippedFiles", false]];
  for (const [key, always] of rows) {
    if (always || totals[key] > 0) el.batchCounts.appendChild(countRow(t("batch.count." + key), totals[key] || 0));
  }
  el.batchCounts.appendChild(countRow(t("stats.size"), formatBytes(res.size)));

  const items = r.items || [];
  const failed = items.filter((i) => i.status === "failed");
  renderItems(el.batchFailed, failed, (i) => resultRow(i, sel, res.engine), t("batch.result.more", { n: Math.max(0, failed.length - LIST_LIMIT) }));
  show(el.batchFailedBox, failed.length > 0);
  el.batchResultNotes.textContent = "";
  for (const note of r.notes || []) {
    const li = document.createElement("li");
    li.textContent = note;
    el.batchResultNotes.appendChild(li);
  }
  show(el.batchResultNotes, (r.notes || []).length > 0);
  renderItems(el.batchAllItems, items, (i) => resultRow(i, sel, res.engine), t("batch.result.more", { n: Math.max(0, items.length - LIST_LIMIT) }));
  el.batchAllSummary.textContent = t("batch.result.all", { n: items.length });
  show(el.batchAll, items.length > 0);
  const anyWarnings = items.some((i) => (Array.isArray(i.warnings) ? i.warnings.length : i.warnings) > 0);
  show(el.batchWarningsLang, (anyWarnings || failed.length > 0) && currentLang() !== "en");

  let canShare = false;
  try {
    canShare = !!(res.file && res.file.size <= SHARE_LIMIT && navigator.canShare && navigator.share && navigator.canShare({ files: [res.file] }));
  } catch (e) {
    canShare = false;
  }
  // a hosted viewer saves the .zip under its own name, so it needs no hint
  show(el.batchShare, canShare && !state.downloads);
}

el.batchShare.addEventListener("click", () => {
  const res = state.lastBatch;
  if (!res || !res.file) return;
  shareOrDownload(res.file, res.name, el.batchDownload, el.batchShareNote);
});

el.batchDownload.addEventListener("click", async (event) => {
  const res = state.lastBatch;
  if (!state.downloads || !res || !res.blob) return; // plain link: the browser downloads the Blob URL
  event.preventDefault();
  try {
    await state.downloads.save({ filename: hostedFileName(res.name), data: res.blob });
  } catch (e) {
    const code = e && e.code ? String(e.code) : "";
    if (code === "declined" || code === "rate_limited") return;
    showError(t("result.hosted.failed", { error: e && e.message ? e.message : String(e) }));
  }
});

// ---------- result of one note ----------

function renderResult(res) {
  show(el.result, true);
  el.resultName.textContent = res.name;
  el.download.href = state.lastUrl;
  el.download.download = res.name;

  // stats table
  el.stats.textContent = "";
  const keys = STAT_ORDER.filter((k) => k in res.stats).concat(
    Object.keys(res.stats).filter((k) => !STAT_ORDER.includes(k)).sort()
  );
  for (const k of keys) {
    const tr = document.createElement("tr");
    const td1 = document.createElement("td");
    const td2 = document.createElement("td");
    td1.textContent = t("stats." + k) === "stats." + k ? k : t("stats." + k);
    td2.textContent = String(res.stats[k]);
    tr.append(td1, td2);
    el.stats.appendChild(tr);
  }
  const trSize = document.createElement("tr");
  const tdA = document.createElement("td");
  const tdB = document.createElement("td");
  tdA.textContent = t("stats.size");
  tdB.textContent = formatBytes(res.blob.size);
  trSize.append(tdA, tdB);
  el.stats.appendChild(trSize);

  // warnings
  el.warnings.textContent = "";
  for (const w of res.warnings) {
    const li = document.createElement("li");
    li.textContent = String(w);
    el.warnings.appendChild(li);
  }
  show(el.warningsNone, res.warnings.length === 0);
  show(el.warningsLang, res.warnings.length > 0 && currentLang() !== "en");

  // share button only when the platform can share files
  let canShare = false;
  try {
    canShare = !!(res.file.size <= SHARE_LIMIT && navigator.canShare && navigator.share && navigator.canShare({ files: [res.file] }));
  } catch (e) {
    canShare = false;
  }
  show(el.share, canShare);
  renderHostedHint(res);
  el.convert.textContent = t("convert.again");
}

// Share a result file.  Safari and Chrome refuse some shares with NotAllowedError ("Permission
// denied"): a file type they do not share, a file too large for the share sheet, or a gesture
// that expired.  That is not a failed conversion: the file is downloaded instead (on iPad it
// lands in the Files app's Downloads folder) and a short note says where it went.
async function shareOrDownload(file, name, link, note) {
  show(note, false);
  // a neutral type: some browsers refuse to share the custom types of .note / .goodnotes
  const shared = file.type === "application/zip" ? file
    : new File([file], name, { type: "application/octet-stream" });
  try {
    await navigator.share({ files: [shared], title: name });
    return;
  } catch (e) {
    if (e && e.name === "AbortError") return; // the user closed the share sheet
  }
  note.textContent = t("result.share.fallback");
  show(note, true);
  link.click();
}

el.share.addEventListener("click", () => {
  if (!state.last || !state.last.file) return;
  shareOrDownload(state.last.file, state.last.name, el.download, el.shareNote);
});

// Hosted viewers (the page published as a claude.ai artifact) block ordinary downloads and
// offer a "downloads" capability instead; its file names must carry an allow-listed extension,
// so the output is saved with a ".zip" suffix and the hint tells the user to rename it.
// Outside such a host window.claude is absent and the plain download link is used.
const HOSTED_OK_EXTENSIONS = ["zip", "pdf", "png", "jpg", "jpeg", "json", "txt", "md", "html", "svg", "csv"];

function hostedFileName(name) {
  const ext = (name.split(".").pop() || "").toLowerCase();
  return HOSTED_OK_EXTENSIONS.includes(ext) ? name : name + ".zip";
}

const hostedDownloads = (window.claude && typeof window.claude.use === "function")
  ? Promise.resolve().then(() => window.claude.use("downloads")).catch(() => null)
  : Promise.resolve(null);

hostedDownloads.then((dl) => {
  state.downloads = dl || null;
  if (state.downloads && state.last) renderHostedHint(state.last);
  if (state.downloads && state.lastBatch) renderBatchResult(state.lastBatch);
});

function renderHostedHint(res) {
  const hosted = !!state.downloads;
  const saved = hostedFileName(res.name);
  // a PDF keeps its name, so there is nothing to rename
  show(el.hostedHint, hosted && saved !== res.name);
  if (hosted) {
    el.hostedHint.textContent = t("result.hosted.hint", { name: res.name, saved: saved });
    show(el.share, false);
  }
}

el.download.addEventListener("click", async (event) => {
  if (!state.downloads || !state.last) return; // plain link: the browser downloads the Blob URL
  event.preventDefault();
  try {
    await state.downloads.save({ filename: hostedFileName(state.last.name), data: state.last.blob });
  } catch (e) {
    const code = e && e.code ? String(e.code) : "";
    if (code === "declined" || code === "rate_limited") return;
    showError(t("result.hosted.failed", { error: e && e.message ? e.message : String(e) }));
  }
});

async function runConversion() {
  if (state.batch) {
    runBatchConversion();
    return;
  }
  if (!state.file || state.busy || state.classifying) return;
  state.busy = true;
  hideError();
  show(el.result, false);
  updateConvertButton();
  const file = state.file;
  const options = readOptions();
  try {
    const res = state.engine === "server"
      ? await convertViaServer(file, options)
      : await convertViaWorker(file, options);
    if (state.file !== file) return; // the file was reset or replaced meanwhile
    res.file = new File([res.blob], res.name, { type: res.blob.type });
    if (state.lastUrl) URL.revokeObjectURL(state.lastUrl);
    state.lastUrl = URL.createObjectURL(res.file);
    state.last = res;
    hideProgress();
    renderResult(res);
    window.__gnnoteLastResult = {
      mode: "single",
      name: res.name,
      size: res.blob.size,
      stats: res.stats,
      warnings: res.warnings,
      sourceFormat: res.sourceFormat,
      targetFormat: res.targetFormat,
      engine: state.engine,
    };
    el.result.scrollIntoView({ block: "nearest" });
  } catch (e) {
    hideProgress();
    window.__gnnoteLastResult = { error: e && e.message ? e.message : String(e), code: (e && e.code) || "error" };
    showError(e && e.message ? e.message : String(e), e && e.traceback ? e.traceback : "", e && e.help ? e.help : "");
  } finally {
    state.busy = false;
    updateConvertButton();
  }
}

el.convert.addEventListener("click", runConversion);

// ---------- boot ----------

let versionPromise = null;

function loadVersion() {
  if (!versionPromise) {
    versionPromise = (async () => {
      try {
        const r = await fetch(new URL("version.json", location.href).href, { cache: "no-cache" });
        if (r.ok) {
          const j = await r.json();
          if (j && typeof j === "object") state.versionInfo = j;
          if (j && j.version) el.version.textContent = t("footer.version", { version: j.version });
        }
      } catch (e) {
        /* development checkout without dist/ */
      }
      return state.versionInfo;
    })();
  }
  return versionPromise;
}

applyLanguage(initialLang());
el.lang.value = currentLang();
show(el.chooseFolder, FOLDER_PICKER);
show(el.ipadHint, IS_IOS);
setEngineStatus();
renderSupported();
populateTargets(null);
updateDirection();
updateConvertButton();
loadVersion();
state.engineDetected = detectEngine();
