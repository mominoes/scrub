"use strict";
// Thin client: all wording comes from the server (scrub's messages module).
// Text is only ever inserted with textContent, never as HTML.

const $ = (id) => document.getElementById(id);
const queue = [];
let busy = false;

function opts() {
  return { ocr: $("ocr").value, explain: $("explain").checked };
}

function setProgress(text) { $("progress").textContent = text; }

// Presentation only: sort the server's result lines into cards by their prefix.
// The wording itself is never changed.
function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

let current = null; // the result card that indented detail lines attach to

function resultCard(status, rest) {
  let tail = "";
  const m = rest.match(/^(.*?)(; nothing written)$/);
  if (m) { rest = m[1]; tail = "nothing written"; }
  let name = rest, info = "";
  const p = rest.match(/^(.*) \(([^()]*)\)$/);
  if (p) { name = p[1]; info = p[2]; }

  const card = el("div", "result " + (status === "OK" ? "ok" : "failed"));
  const head = el("div", "result-head");
  head.appendChild(el("span", "badge", status === "OK" ? "Scrubbed" : "Failed"));
  head.appendChild(el("span", "result-name", name));
  card.appendChild(head);

  const chips = el("div", "chips");
  for (const part of info.split(/[;,]\s*/).filter(Boolean)) {
    const isOcr = /^ocr\b/.test(part);
    const isLeak = /^leak:/.test(part);
    chips.appendChild(el("span", "chip" + (isOcr ? " ocr" : "") + (isLeak ? " leak" : ""), part));
  }
  if (tail) chips.appendChild(el("span", "chip muted", tail));
  if (chips.childNodes.length) card.appendChild(chips);
  return card;
}

function addItem(node) {
  node.classList.add("item");
  const x = el("button", "dismiss", "\u00d7");
  x.type = "button";
  x.title = "Remove from history";
  x.setAttribute("aria-label", "Remove from history");
  x.addEventListener("click", () => {
    if (current === node) current = null;
    node.remove();
  });
  node.appendChild(x);
  if (node.classList.contains("result")) {
    const c = el("button", "collapse");
    c.type = "button";
    c.addEventListener("click", () => setCollapsed(node, !node.classList.contains("collapsed")));
    node.appendChild(c);
    setCollapsed(node, allCollapsed);
  }
  $("results").appendChild(node);
}

// Collapsed cards show only "<status> <filename>". New cards follow the global state.
let allCollapsed = false;

function setCollapsed(card, collapsed) {
  card.classList.toggle("collapsed", collapsed);
  const c = card.querySelector(".collapse");
  const label = collapsed ? "Expand" : "Collapse";
  c.title = label;
  c.setAttribute("aria-label", label);
  c.setAttribute("aria-expanded", String(!collapsed));
}

function updateCollapseAll() {
  const b = $("collapse-all");
  b.firstChild.textContent = allCollapsed ? "Expand all " : "Collapse all ";
  b.setAttribute("aria-expanded", String(!allCollapsed));
}

function appendLine(line) {
  const box = $("results");
  const status = line.match(/^(OK|FAILED) (.*)$/);
  if (status) {
    current = resultCard(status[1], status[2]);
    addItem(current);
    return;
  }
  const detail = line.match(/^\s+(HINT|WARNING|EXPLAIN):?\s*(.*)$/);
  if (detail) {
    const row = el("div", "detail " + detail[1].toLowerCase());
    row.appendChild(el("span", "detail-label", detail[1].toLowerCase()));
    row.appendChild(el("span", "", detail[2]));
    (current || box).appendChild(row);
    return;
  }
  current = null;
  if (line.startsWith("Summary:")) {
    addItem(el("div", "summary", line.replace(/^Summary:\s*/, "")));
  } else if (/^(ERROR|Skipped)/.test(line)) {
    addItem(el("div", "note error", line));
  } else {
    addItem(el("div", "note", line));
  }
}

function appendLines(lines) {
  for (const line of lines) appendLine(line);
}

const SVG = "http://www.w3.org/2000/svg";

function icon(paths) {
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  for (const [tag, attrs] of paths) {
    const n = document.createElementNS(SVG, tag);
    for (const k in attrs) n.setAttribute(k, attrs[k]);
    svg.appendChild(n);
  }
  return svg;
}

const ICON_VIEW = [  // eye: preview here in the page
  ["path", { d: "M1 12s4-7 11-7 11 7 11 7-4 7-11 7S1 12 1 12z" }],
  ["circle", { cx: 12, cy: 12, r: 3 }],
];
const ICON_EXTERNAL = [  // box with arrow: open in the macOS Preview app
  ["path", { d: "M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" }],
  ["path", { d: "M15 3h6v6" }],
  ["path", { d: "M10 14L21 3" }],
];

function iconButton(paths, label, onClick) {
  const b = el("button", "icon-btn");
  b.type = "button";
  b.title = label;
  b.setAttribute("aria-label", label);
  b.appendChild(icon(paths));
  b.addEventListener("click", onClick);
  return b;
}

// Attach the two preview buttons to a result card's first line (kept visible when collapsed).
function addPreviewButtons(card, url, file) {
  const actions = el("span", "result-actions");
  actions.appendChild(iconButton(ICON_VIEW, "Preview here", () => {
    $("preview-box").hidden = false;
    $("preview").src = url;
  }));
  if (file) {
    actions.appendChild(iconButton(ICON_EXTERNAL, "Open in Preview app", () =>
      post("/api/open-file", JSON.stringify({ file }))));
  }
  card.querySelector(".result-head").appendChild(actions);
}

async function post(url, body, headers) {
  const resp = await fetch(url, {
    method: "POST", body, credentials: "same-origin",
    headers: Object.assign({ "Content-Type": "application/json" }, headers || {}),
  });
  let data = {};
  try { data = await resp.json(); } catch (e) { data = {}; }
  if (!resp.ok) {
    appendLines(data.lines || ["ERROR: " + (data.error || resp.status)]);
    return null;
  }
  return data;
}

function sleep(ms) { return new Promise((r) => setTimeout(r, ms)); }

let shownLines = [];

// Render one finished file's result lines now; returns its card (if it made one).
function showFile(ev) {
  if (!ev.lines || !ev.lines.length) return null;
  current = null;
  appendLines(ev.lines);
  shownLines.push(...ev.lines);
  return current;
}

async function follow(jobId) {
  let after = 0;
  for (;;) {
    const resp = await fetch(`/api/jobs/${jobId}?after=${after}`, { credentials: "same-origin" });
    if (!resp.ok) { appendLines(["ERROR: lost track of the run"]); return; }
    const data = await resp.json();
    for (const ev of data.events) {
      if (ev.kind === "fetch") setProgress("Downloading from Google Drive...");
      else if (ev.kind === "file_start") setProgress(`File ${ev.index}/${ev.total}: ${ev.label}`);
      else if (ev.kind === "page") {
        setProgress(`File ${ev.index}/${ev.total}: ${ev.label}, page ${ev.page}/${ev.pages}`);
      } else if (ev.kind === "file_done") {
        const card = showFile(ev);
        if (card && ev.preview) addPreviewButtons(card, ev.preview, ev.file);
      }
    }
    after = data.next;
    if (data.done) {
      // Files already shown as cards (from file_done) are not added twice.
      const shown = shownLines.splice(0);
      const same = shown.length <= data.lines.length && shown.every((l, i) => l === data.lines[i]);
      appendLines(same ? data.lines.slice(shown.length) : data.lines);
      if (data.summary) appendLines([data.summary]);
      setProgress("Done.");
      return;
    }
    await sleep(300);
  }
}

async function runQueue() {
  if (busy) return;
  busy = true;
  try {
    while (queue.length) {
      const task = queue.shift();
      const started = await task();
      if (started && started.job) await follow(started.job);
    }
  } finally { busy = false; }
}

async function pick(kind) {
  setProgress("Waiting for the file picker...");
  const sel = await post("/api/pick", JSON.stringify({ kind }));
  if (!sel || sel.cancelled) { setProgress("Nothing chosen."); return; }
  appendLines([`Chose ${sel.items.length} ${kind === "folder" ? "folder" : "file(s)"}: ` +
               sel.items.join(", ")]);
  const o = opts();
  queue.push(() => post("/api/scrub", JSON.stringify(
    { selection: sel.selection, ocr: o.ocr, explain: o.explain })));
  runQueue();
}

function uploadTask(file) {
  return () => {
    const o = opts();
    setProgress(`Uploading to the private temp folder...`);
    return post("/api/upload", file, {
      "Content-Type": "application/pdf",
      "X-Scrub-Filename": encodeURIComponent(file.name),
      "X-Scrub-Ocr": o.ocr,
      "X-Scrub-Explain": o.explain ? "1" : "0",
    });
  };
}

$("drive-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const url = $("drive-url").value.trim();
  if (!url) return;
  $("drive-url").value = "";
  const o = opts();
  appendLines(["Fetching a Google Drive folder link."]);
  queue.push(() => {
    setProgress("Starting the Drive download...");
    return post("/api/fetch-drive", JSON.stringify({ url, ocr: o.ocr, explain: o.explain }));
  });
  runQueue();
});
$("collapse-all").addEventListener("click", () => {
  allCollapsed = !allCollapsed;
  document.querySelectorAll("#results .result").forEach((c) => setCollapsed(c, allCollapsed));
  updateCollapseAll();
});
$("clear-all").addEventListener("click", () => {
  $("results").textContent = "";
  $("preview").removeAttribute("src");
  $("preview-box").hidden = true;
  current = null;
  if (!busy) setProgress("Nothing running.");
});
$("pick-files").addEventListener("click", () => pick("files"));
$("pick-folder").addEventListener("click", () => pick("folder"));
$("open-folder").addEventListener("click", () => post("/api/open-folder", "{}"));

const drop = $("drop");
["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => {
  e.preventDefault(); drop.classList.add("over");
}));
["dragleave", "drop"].forEach((t) => drop.addEventListener(t, (e) => {
  e.preventDefault(); drop.classList.remove("over");
}));
drop.addEventListener("drop", (e) => {
  const files = Array.from(e.dataTransfer.files || []);
  if (!files.length) return;
  for (const f of files) {
    if (!f.name.toLowerCase().endsWith(".pdf")) {
      appendLines(["Skipped a non-PDF item (folders: use Choose folder)."]);
      continue;
    }
    queue.push(uploadTask(f));
  }
  runQueue();
});
// Dropping a file outside the drop zone must not make the browser open the original.
window.addEventListener("dragover", (e) => e.preventDefault());
window.addEventListener("drop", (e) => e.preventDefault());
