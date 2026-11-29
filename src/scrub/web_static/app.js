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

function appendLines(lines) {
  const pre = $("results");
  for (const line of lines) {
    pre.textContent += (pre.textContent ? "\n" : "") + line;
  }
}

function addPreview(label, url) {
  const li = document.createElement("li");
  const b = document.createElement("button");
  b.type = "button";
  b.textContent = "Preview " + label;
  b.addEventListener("click", () => {
    $("preview-box").hidden = false;
    $("preview").src = url;
  });
  li.appendChild(b);
  $("files").appendChild(li);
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

async function follow(jobId) {
  let after = 0;
  for (;;) {
    const resp = await fetch(`/api/jobs/${jobId}?after=${after}`, { credentials: "same-origin" });
    if (!resp.ok) { appendLines(["ERROR: lost track of the run"]); return; }
    const data = await resp.json();
    for (const ev of data.events) {
      if (ev.kind === "file_start") setProgress(`File ${ev.index}/${ev.total}: ${ev.label}`);
      else if (ev.kind === "page") {
        setProgress(`File ${ev.index}/${ev.total}: ${ev.label}, page ${ev.page}/${ev.pages}`);
      } else if (ev.kind === "file_done" && ev.preview) addPreview(ev.label, ev.preview);
    }
    after = data.next;
    if (data.done) {
      appendLines(data.lines);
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
