#!/usr/bin/env node
// gnnote end-to-end test: serve dist/, open the UI in Chromium, upload a file,
// click Convert, wait for the download and save it.
//
// Usage:
//   NODE_PATH=$(npm root -g) node tests/e2e/run.js --dist dist --input FILE --expect-ext .note
//   NODE_PATH=$(npm root -g) node tests/e2e/run.js --dist dist --input Notes.zip --expect batch
//          [--pyodide-dir DIR]        serve DIR under /pyodide/ and point the page at it
//          [--pyodide-base URL]       set window.PYODIDE_BASE (absolute, or /path/ on the test server)
//          [--out PATH]               where to save the download (default: tests/e2e/out/<name>)
//          [--port N]                 static server port (default: random free port)
//          [--browser PATH]           Chromium executable (default: $PW_CHROMIUM, /opt/pw-browsers/chromium
//                                     when it exists, else Playwright's own Chromium)
//          [--timeout MS]             overall conversion timeout (default: 300000)
//          [--to FORMAT] [--paper plain|pdf] [--no-pressure] [--simplify N]   (Notability options)
//          [--pdf-ink flatten|annotations]                                  (PDF option)
//          [--lang sk|en|uk]          switch the page to this language first
//          [--verbose]                echo browser console messages
//
// Batches (a ZIP archive of notes, a folder, several files):
//          [--input FILE ...]         several --input: chosen together in the file picker
//          [--folder DIR]             DIR through the "Choose folder" input (webkitdirectory)
//          [--drop-folder DIR]        DIR dropped on the drop zone (DataTransfer entries)
//          [--expect single|batch]    which flow the page must take
//          [--include-pdf]            tick "Convert the PDF files too"
//          [--save-to-disk]           write the ZIP through showSaveFilePicker (stubbed with the
//                                     origin private file system) instead of a download
//          [--cancel]                 press Cancel once the first note is done
//          [--max-read BYTES]         fail when a single read of the input was larger (read spy)
//          [--max-total-read BYTES]   fail when the summary and the batch together read more
//          [--break-blobs]            once the summary is shown, reading a Blob back fails (what a
//                                     private window does when its blob storage is full)
//          [--expect-items N]         the number of notes the batch must report
//          [--expect-member PATH ...] members the output ZIP must hold
//          [--remove-after-select NAME]  delete that input file after it was chosen (a read failure)
//          [--expect-error CODE]      the page must show an error with this code (unreadable,
//                                     folder, ...) instead of a result
//          [--screenshot PATH] [--viewport WxH] [--color-scheme light|dark]
//
// Prints one JSON line {ok, outputPath, name, size, stats, warnings, engine, ms} (a batch:
// {ok, mode:"batch", outputPath, name, size, totals, items, members, reads, engine, ms})
// and exits 0 on success, 1 on failure (JSON then carries "error").
//
// Requires playwright (global install resolved through `npm root -g`, or NODE_PATH, or
// a local node_modules).

"use strict";

const fs = require("fs");
const http = require("http");
const path = require("path");

function parseArgs(argv) {
  const args = {
    dist: "dist",
    input: null,
    expectExt: null,
    pyodideDir: null,
    pyodideBase: null,
    out: null,
    port: 0,
    browser: process.env.PW_CHROMIUM || (fs.existsSync("/opt/pw-browsers/chromium") ? "/opt/pw-browsers/chromium" : null),
    timeout: 300000,
    paper: null,
    to: null,
    pressure: true,
    simplify: null,
    pdfInk: null,
    lang: null,
    verbose: false,
    inputs: [],
    folder: null,
    dropFolder: null,
    expect: null,
    includePdf: false,
    saveToDisk: false,
    cancel: false,
    maxRead: null,
    maxTotalRead: null,
    breakBlobs: false,
    expectItems: null,
    expectMembers: [],
    removeAfterSelect: null,
    expectError: null,
    screenshot: null,
    viewport: "390x844",
    colorScheme: null,
  };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    const next = () => argv[++i];
    switch (a) {
      case "--dist": args.dist = next(); break;
      case "--input": args.inputs.push(next()); args.input = args.inputs[0]; break;
      case "--expect-ext": args.expectExt = next(); break;
      case "--pyodide-dir": args.pyodideDir = next(); break;
      case "--pyodide-base": args.pyodideBase = next(); break;
      case "--out": args.out = next(); break;
      case "--port": args.port = parseInt(next(), 10); break;
      case "--browser": args.browser = next(); break;
      case "--timeout": args.timeout = parseInt(next(), 10); break;
      case "--paper": args.paper = next(); break;
      case "--to": args.to = next(); break;
      case "--no-pressure": args.pressure = false; break;
      case "--simplify": args.simplify = next(); break;
      case "--pdf-ink": args.pdfInk = next(); break;
      case "--lang": args.lang = next(); break;
      case "--verbose": args.verbose = true; break;
      case "--folder": args.folder = next(); break;
      case "--drop-folder": args.dropFolder = next(); break;
      case "--expect": args.expect = next(); break;
      case "--include-pdf": args.includePdf = true; break;
      case "--save-to-disk": args.saveToDisk = true; break;
      case "--cancel": args.cancel = true; break;
      case "--max-read": args.maxRead = parseInt(next(), 10); break;
      case "--max-total-read": args.maxTotalRead = parseInt(next(), 10); break;
      case "--break-blobs": args.breakBlobs = true; break;
      case "--expect-items": args.expectItems = parseInt(next(), 10); break;
      case "--expect-member": args.expectMembers.push(next()); break;
      case "--remove-after-select": args.removeAfterSelect = next(); break;
      case "--expect-error": args.expectError = next(); break;
      case "--screenshot": args.screenshot = next(); break;
      case "--viewport": args.viewport = next(); break;
      case "--color-scheme": args.colorScheme = next(); break;
      case "-h": case "--help":
        console.log(fs.readFileSync(__filename, "utf8").split("\n").filter((l) => l.startsWith("//")).join("\n"));
        process.exit(0);
      default:
        throw new Error("unknown argument: " + a);
    }
  }
  if (!args.input && !args.folder && !args.dropFolder) throw new Error("--input FILE, --folder DIR or --drop-folder DIR is required");
  return args;
}

/** Every file under dir as [relative path with the folder's own name first, absolute path]. */
function walk(dir) {
  const out = [];
  const base = path.basename(path.resolve(dir));
  const visit = (abs, rel) => {
    for (const name of fs.readdirSync(abs).sort()) {
      const a = path.join(abs, name);
      const r = rel + "/" + name;
      if (fs.statSync(a).isDirectory()) visit(a, r);
      else out.push([r, a]);
    }
  };
  visit(path.resolve(dir), base);
  return out;
}

/** The member names of a ZIP file (its central directory; ZIP64 end records understood). */
function zipMembers(file) {
  const fd = fs.openSync(file, "r");
  try {
    const size = fs.fstatSync(fd).size;
    const tailLen = Math.min(size, 65536 + 22);
    const tail = Buffer.alloc(tailLen);
    fs.readSync(fd, tail, 0, tailLen, size - tailLen);
    const pos = tail.lastIndexOf(Buffer.from([0x50, 0x4b, 0x05, 0x06]));
    if (pos < 0) throw new Error("not a ZIP archive: " + file);
    let count = tail.readUInt16LE(pos + 10);
    let cdSize = tail.readUInt32LE(pos + 12);
    let cdOffset = tail.readUInt32LE(pos + 16);
    if (pos >= 20 && tail.readUInt32LE(pos - 20) === 0x07064b50) {
      const rec = Buffer.alloc(56);
      fs.readSync(fd, rec, 0, 56, Number(tail.readBigUInt64LE(pos - 12)));
      count = Number(rec.readBigUInt64LE(32));
      cdSize = Number(rec.readBigUInt64LE(40));
      cdOffset = Number(rec.readBigUInt64LE(48));
    }
    const cd = Buffer.alloc(cdSize);
    fs.readSync(fd, cd, 0, cdSize, cdOffset);
    const names = [];
    let off = 0;
    for (let i = 0; i < count && off + 46 <= cd.length; i++) {
      if (cd.readUInt32LE(off) !== 0x02014b50) throw new Error("bad central directory in " + file);
      const n = cd.readUInt16LE(off + 28);
      const m = cd.readUInt16LE(off + 30);
      const k = cd.readUInt16LE(off + 32);
      names.push(cd.slice(off + 46, off + 46 + n).toString("utf8"));
      off += 46 + n + m + k;
    }
    return names;
  } finally {
    fs.closeSync(fd);
  }
}

// window.showSaveFilePicker for headless runs: a handle in the origin private file system,
// which has the same createWritable() as a file on disk.
const SAVE_PICKER_STUB = `
window.showSaveFilePicker = async (options) => {
  const root = await navigator.storage.getDirectory();
  const handle = await root.getFileHandle((options && options.suggestedName) || "out.zip", { create: true });
  window.__e2eSaved = handle.name;
  return handle;
};`;

// --break-blobs: Blob.arrayBuffer() rejects like Chromium's NotReadableError for a Blob whose
// data the browser could not keep; switched on with window.__e2eBreakBlobs (in the page only:
// the worker's FileReaderSync reads of the input are not affected).
const BREAK_BLOBS_STUB = `
(() => {
  const read = Blob.prototype.arrayBuffer;
  Blob.prototype.arrayBuffer = function () {
    if (window.__e2eBreakBlobs) {
      return Promise.reject(new DOMException("The requested file could not be read", "NotReadableError"));
    }
    return read.call(this);
  };
})();`;

/** Drop a folder on the drop zone: real File objects behind FileSystemEntry look-alikes
 *  (a synthetic DataTransfer has no entries, so the entries API is imitated). */
async function dropFolder(page, dir) {
  const files = walk(dir);
  await page.evaluate(() => {
    const input = document.createElement("input");
    input.type = "file";
    input.multiple = true;
    input.id = "__e2e_files";
    input.hidden = true;
    document.body.appendChild(input);
  });
  await page.setInputFiles("#__e2e_files", files.map(([rel, abs]) => ({
    name: path.basename(rel), mimeType: "application/octet-stream", buffer: fs.readFileSync(abs),
  })));
  await page.evaluate((paths) => {
    const input = document.getElementById("__e2e_files");
    const root = { name: paths[0].split("/")[0], children: new Map() };
    Array.from(input.files).forEach((file, i) => {
      const parts = paths[i].split("/").slice(1);
      let node = root;
      for (const part of parts.slice(0, -1)) {
        if (!node.children.has(part)) node.children.set(part, { name: part, children: new Map() });
        node = node.children.get(part);
      }
      node.children.set(parts[parts.length - 1], { name: file.name, file: file });
    });
    const entry = (node, parent) => {
      const fullPath = parent + "/" + node.name;
      if (node.file) {
        return { isFile: true, isDirectory: false, name: node.name, fullPath: fullPath,
                 file: (ok) => setTimeout(() => ok(node.file), 0) };
      }
      const children = Array.from(node.children.values()).map((c) => entry(c, fullPath));
      return { isFile: false, isDirectory: true, name: node.name, fullPath: fullPath,
               createReader: () => {
                 let given = 0;
                 // like Chromium: at most 100 entries per readEntries call
                 return { readEntries: (ok) => setTimeout(() => { const part = children.slice(given, given + 100); given += part.length; ok(part); }, 0) };
               } };
    };
    const rootEntry = entry(root, "");
    const folderFile = new File([], root.name); // what dataTransfer.files holds for a folder
    const ev = new Event("drop", { bubbles: true, cancelable: true });
    Object.defineProperty(ev, "dataTransfer", { value: {
      items: [{ kind: "file", type: "", webkitGetAsEntry: () => rootEntry, getAsFile: () => folderFile }],
      files: [folderFile],
      types: ["Files"],
      dropEffect: "none",
    } });
    input.remove();
    document.getElementById("dropzone").dispatchEvent(ev);
  }, files.map(([rel]) => rel));
}

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".mjs": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json",
  ".wasm": "application/wasm",
  ".zip": "application/zip",
  ".svg": "image/svg+xml",
  ".png": "image/png",
};

// require("playwright") from NODE_PATH, the current directory or the global
// npm root, so the script also works without NODE_PATH being set.
function loadPlaywright() {
  const candidates = ["playwright"];
  try {
    candidates.push(path.join(require("child_process").execSync("npm root -g", { encoding: "utf8" }).trim(), "playwright"));
  } catch (e) {
    /* npm missing */
  }
  candidates.push(path.join(process.cwd(), "node_modules", "playwright"));
  let lastError = null;
  for (const c of candidates) {
    try {
      return require(c);
    } catch (e) {
      lastError = e;
    }
  }
  throw new Error("playwright not found (npm i -g playwright, or NODE_PATH=$(npm root -g)): " + lastError.message);
}

function startServer(distDir, pyodideDir, port) {
  const roots = [{ prefix: "/", dir: path.resolve(distDir) }];
  if (pyodideDir) roots.unshift({ prefix: "/pyodide/", dir: path.resolve(pyodideDir) });
  const server = http.createServer((req, res) => {
    let urlPath;
    try {
      urlPath = decodeURIComponent(new URL(req.url, "http://localhost").pathname);
    } catch (e) {
      res.statusCode = 400;
      return res.end("bad request");
    }
    if (urlPath.startsWith("/api/")) {
      res.statusCode = 404; // no server engine: force the Pyodide path
      return res.end("no api");
    }
    if (urlPath === "/") urlPath = "/index.html";
    const root = roots.find((r) => urlPath.startsWith(r.prefix));
    const rel = urlPath.slice(root.prefix.length);
    const file = path.join(root.dir, rel);
    if (!file.startsWith(root.dir) || !fs.existsSync(file) || !fs.statSync(file).isFile()) {
      res.statusCode = 404;
      return res.end("not found");
    }
    const stat = fs.statSync(file);
    res.setHeader("Content-Type", MIME[path.extname(file).toLowerCase()] || "application/octet-stream");
    res.setHeader("Content-Length", String(stat.size));
    res.setHeader("Cache-Control", "no-cache");
    if (req.method === "HEAD") return res.end();
    fs.createReadStream(file).pipe(res);
  });
  return new Promise((resolve, reject) => {
    server.on("error", reject);
    server.listen(port, "127.0.0.1", () => resolve(server));
  });
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const { chromium } = loadPlaywright();
  const t0 = Date.now();

  const distDir = path.resolve(args.dist);
  if (!fs.existsSync(path.join(distDir, "index.html"))) {
    throw new Error("no index.html in --dist " + distDir + " (run scripts/build_web.py first)");
  }
  for (const f of args.inputs.concat(args.folder ? [args.folder] : [], args.dropFolder ? [args.dropFolder] : [])) {
    if (!fs.existsSync(path.resolve(f))) throw new Error("input not found: " + path.resolve(f));
  }

  const server = await startServer(distDir, args.pyodideDir, args.port);
  const origin = "http://127.0.0.1:" + server.address().port;
  let pyodideBase = null;
  if (args.pyodideBase) pyodideBase = new URL(args.pyodideBase, origin + "/").href;
  else if (args.pyodideDir) pyodideBase = origin + "/pyodide/";

  // Under a non-UTF-8 locale (LANG unset or "C") Chromium saves a download whose name has
  // non-ASCII characters as "download"; note names often have them, so give it a UTF-8 one.
  const utf8 = /utf-?8/i.test(process.env.LC_ALL || process.env.LC_CTYPE || process.env.LANG || "");
  const browser = await chromium.launch({
    executablePath: args.browser || undefined, // undefined: Playwright's own Chromium
    headless: true,
    args: ["--no-sandbox", "--disable-dev-shm-usage"],
    env: utf8 ? process.env : Object.assign({}, process.env, { LANG: "C.UTF-8", LC_ALL: "C.UTF-8" }),
  });
  const logs = [];
  try {
    const [vw, vh] = args.viewport.split("x").map((n) => parseInt(n, 10));
    const context = await browser.newContext({
      acceptDownloads: true,
      viewport: { width: vw || 390, height: vh || 844 },
      colorScheme: args.colorScheme || undefined,
    });
    if (pyodideBase) {
      await context.addInitScript("window.PYODIDE_BASE = " + JSON.stringify(pyodideBase) + ";");
    }
    if (args.saveToDisk) await context.addInitScript(SAVE_PICKER_STUB);
    if (args.breakBlobs) await context.addInitScript(BREAK_BLOBS_STUB);
    const page = await context.newPage();
    page.on("console", (m) => {
      const line = "[console." + m.type() + "] " + m.text();
      logs.push(line);
      if (args.verbose) console.error(line);
    });
    page.on("pageerror", (e) => {
      logs.push("[pageerror] " + e.message);
      if (args.verbose) console.error("[pageerror] " + e.message);
    });

    await page.goto(origin + "/", { waitUntil: "load" });
    if (args.lang) await page.selectOption("#lang", args.lang);
    const batchRun = args.inputs.length > 1 || args.folder || args.dropFolder || args.expect === "batch";
    let removeDir = null;
    if (args.dropFolder) {
      await dropFolder(page, args.dropFolder);
    } else if (args.folder) {
      // Playwright hands a directory over through the file chooser, which Chromium suppresses
      // in a window narrower than 400 px: widen the phone viewport for that moment
      const size = page.viewportSize();
      if (size.width < 400) await page.setViewportSize({ width: 800, height: size.height });
      await page.setInputFiles("#folder", path.resolve(args.folder));
      if (size.width < 400) await page.setViewportSize(size);
    } else if (args.removeAfterSelect) {
      // a file chosen from disk and then deleted: Chromium's later reads fail (NotFoundError)
      removeDir = fs.mkdtempSync(path.join(require("os").tmpdir(), "gnnote-e2e-"));
      const copies = args.inputs.map((f) => {
        const target = path.join(removeDir, path.basename(f));
        fs.copyFileSync(path.resolve(f), target);
        return target;
      });
      await page.setInputFiles("#file", copies);
      fs.unlinkSync(path.join(removeDir, args.removeAfterSelect));
    } else {
      // the bytes and the name, not the path: Chromium drops a file whose path has non-ASCII
      // characters (seen with a C locale), and note names often have them ("Poznámky", "YİF");
      // Playwright passes at most 50 MB that way, so a larger file goes by its path
      await page.setInputFiles("#file", args.inputs.map((f) => (fs.statSync(path.resolve(f)).size > 40 * 1024 * 1024
        ? path.resolve(f)
        : { name: path.basename(f), mimeType: "application/octet-stream", buffer: fs.readFileSync(path.resolve(f)) })));
    }
    if (args.to) await page.selectOption("#target", args.to);
    if (args.paper) await page.check('input[name="paper"][value="' + args.paper + '"]');
    if (!args.pressure) await page.uncheck("#pressure");
    if (args.simplify !== null) await page.fill("#simplify", String(args.simplify));
    if (args.pdfInk) await page.check('input[name="pdf_ink"][value="' + args.pdfInk + '"]');
    // ready to convert, or an error already (an unreadable ZIP fails while it is checked)
    const ready = () => page.waitForFunction(
      () => !document.getElementById("convert").disabled || window.__gnnoteLastResult !== undefined,
      null, { timeout: args.timeout });
    await ready();
    if (args.includePdf) {
      await page.waitForSelector("#include-pdf", { state: "visible", timeout: 30000 });
      await page.check("#include-pdf");
      await ready();
    }
    if (args.saveToDisk) {
      await page.waitForSelector("#save-to-disk", { state: "visible", timeout: 30000 });
      await page.check("#save-to-disk");
    } else if (await page.isVisible("#save-to-disk") && await page.isChecked("#save-to-disk")) {
      // checked by default above 1 GB: without the stub the real picker would wait forever
      await page.uncheck("#save-to-disk");
    }
    const mode = await page.evaluate(() => (document.getElementById("batch").hidden ? "single" : "batch"));
    let early = await page.evaluate(() => window.__gnnoteLastResult);
    let result = early;
    if (!early) {
      const downloadPromise = page.waitForEvent("download", { timeout: args.timeout });
      downloadPromise.catch(() => {}); // only awaited after a successful conversion
      const resultPromise = page.waitForFunction(() => window.__gnnoteLastResult !== undefined, null, { timeout: args.timeout });
      if (args.breakBlobs) await page.evaluate(() => { window.__e2eBreakBlobs = true; });
      await page.click("#convert");
      if (args.cancel) {
        // Cancel once the first note is done: the ZIP is finished with what was converted
        await page.waitForFunction(() => /\b2\b/.test(document.getElementById("progress-message").textContent || "") ||
          window.__gnnoteLastResult !== undefined, null, { timeout: args.timeout });
        await page.click("#cancel").catch(() => {});
      }
      await resultPromise;
      result = await page.evaluate(() => window.__gnnoteLastResult);
      result.__download = downloadPromise;
    }
    if (removeDir) fs.rmSync(removeDir, { recursive: true, force: true });
    if (args.expectError) {
      if (!result.error) throw new Error("expected the error " + args.expectError + " but the conversion succeeded");
      if (result.code !== args.expectError) throw new Error("expected the error " + args.expectError + " but got " + result.code + ": " + result.error);
      const shown = await page.evaluate(() => ({
        message: document.getElementById("error-message").textContent,
        help: document.getElementById("error-help").textContent,
        visible: !document.getElementById("error").hidden,
      }));
      if (!shown.visible || !shown.message) throw new Error("the error card is not shown");
      if (args.screenshot) await page.screenshot({ path: args.screenshot, fullPage: true });
      console.log(JSON.stringify({ ok: true, mode: mode, error: result.error, code: result.code, message: shown.message,
                                   help: shown.help, ms: Date.now() - t0 }));
      return;
    }
    if (result.error) {
      const tb = await page.evaluate(() => (document.getElementById("error-traceback") || {}).textContent || "");
      throw new Error("conversion failed: " + result.error + (tb ? "\n" + tb : ""));
    }
    const expectMode = args.expect || (batchRun ? "batch" : null);
    if (expectMode && result.mode !== expectMode) throw new Error("expected the " + expectMode + " flow but the page took the " + result.mode + " flow");
    const downloadPromise = result.__download;
    if (result.mode === "batch") {
      await page.waitForSelector("#batch-result:not([hidden])", { timeout: 10000 });
      let suggested = result.name;
      let outPath = args.out ? path.resolve(args.out) : path.join(__dirname, "out", suggested);
      fs.mkdirSync(path.dirname(outPath), { recursive: true });
      if (args.saveToDisk) {
        if (!result.savedToDisk) throw new Error("the ZIP was not written through the save picker");
        const b64 = await page.evaluate(async (name) => {
          const root = await navigator.storage.getDirectory();
          const file = await (await root.getFileHandle(name)).getFile();
          const bytes = new Uint8Array(await file.arrayBuffer());
          let text = "";
          for (let i = 0; i < bytes.length; i += 0x8000) text += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
          return btoa(text);
        }, result.savedToDisk);
        fs.writeFileSync(outPath, Buffer.from(b64, "base64"));
      } else {
        await page.click("#batch-download");
        const download = await downloadPromise;
        suggested = download.suggestedFilename();
        if (!args.out) outPath = path.join(__dirname, "out", suggested);
        await download.saveAs(outPath);
      }
      const size = fs.statSync(outPath).size;
      const members = zipMembers(outPath);
      if (members[members.length - 1] !== "gnnote-report.txt") throw new Error("gnnote-report.txt is not the last member: " + members.join(", "));
      for (const item of result.items) {
        if ((item.status === "converted" || item.status === "copied") && !members.includes(item.output)) {
          throw new Error("the ZIP lacks " + item.output + " (from " + item.path + ")");
        }
      }
      for (const m of args.expectMembers) if (!members.includes(m)) throw new Error("the ZIP lacks " + m + "; it has " + members.join(", "));
      if (args.expectItems !== null && result.items.length !== args.expectItems) {
        throw new Error("expected " + args.expectItems + " notes but the batch reported " + result.items.length);
      }
      if (args.cancel && !result.cancelled) throw new Error("the batch was not cancelled");
      if (args.maxRead !== null && result.reads && result.reads.largest > args.maxRead) {
        throw new Error("a read of " + result.reads.largest + " bytes is larger than --max-read " + args.maxRead);
      }
      if (args.maxRead !== null && result.summaryReads && result.summaryReads.largest > args.maxRead) {
        throw new Error("a read of " + result.summaryReads.largest + " bytes for the summary is larger than --max-read " + args.maxRead);
      }
      const totalRead = ((result.reads && result.reads.bytes) || 0) + ((result.summaryReads && result.summaryReads.bytes) || 0);
      if (args.maxTotalRead !== null && totalRead > args.maxTotalRead) {
        throw new Error("the summary and the batch read " + totalRead + " bytes, more than --max-total-read " + args.maxTotalRead);
      }
      if (args.screenshot) await page.screenshot({ path: args.screenshot, fullPage: true });
      console.log(JSON.stringify({
        ok: true, mode: "batch", outputPath: outPath, name: suggested, size: size, totals: result.totals,
        cancelled: result.cancelled, items: result.items, notes: result.notes, members: members,
        reads: result.reads, summaryReads: result.summaryReads, savedToDisk: result.savedToDisk, engine: result.engine,
        ms: Date.now() - t0,
      }));
      return;
    }
    await page.waitForSelector("#result:not([hidden])", { timeout: 10000 });
    // Download through the a[download] button, like a user would.
    await page.click("#download");
    const download = await downloadPromise;
    const suggested = download.suggestedFilename();
    const outPath = args.out
      ? path.resolve(args.out)
      : path.join(__dirname, "out", suggested);
    fs.mkdirSync(path.dirname(outPath), { recursive: true });
    await download.saveAs(outPath);
    const size = fs.statSync(outPath).size;
    if (args.expectExt && !suggested.toLowerCase().endsWith(args.expectExt.toLowerCase())) {
      throw new Error("expected extension " + args.expectExt + " but got " + suggested);
    }
    if (size === 0) throw new Error("downloaded file is empty");
    const shareVisible = await page.evaluate(() => !document.getElementById("share").hidden);
    if (args.screenshot) await page.screenshot({ path: args.screenshot, fullPage: true });
    console.log(JSON.stringify({
      ok: true,
      mode: "single",
      outputPath: outPath,
      name: suggested,
      size: size,
      stats: result.stats,
      warnings: result.warnings,
      sourceFormat: result.sourceFormat,
      targetFormat: result.targetFormat,
      engine: result.engine,
      shareButton: shareVisible,
      ms: Date.now() - t0,
    }));
  } catch (e) {
    console.log(JSON.stringify({ ok: false, error: e.message, console: logs.slice(-30) }));
    process.exitCode = 1;
  } finally {
    await browser.close();
    server.close();
  }
}

main().catch((e) => {
  console.log(JSON.stringify({ ok: false, error: e.message }));
  process.exit(1);
});
