// Small progressive enhancements. Everything works without JS except drag-and-drop and copy.

// Confirm before destructive form submits: <form data-confirm="...">
document.addEventListener("submit", (e) => {
  const msg = e.submitter?.dataset.confirmClick || e.target.dataset.confirm;
  if (msg && !confirm(msg)) { e.preventDefault(); return; }
  // Buttons with data-busy show a working label while the page loads (e.g. fetching an advert).
  const busy = e.target.querySelector("[data-busy]");
  if (busy) { busy.textContent = busy.dataset.busy; busy.style.pointerEvents = "none"; }
});

// Inside the Starbase console's frame: hide the Console link, and send links to other sites to a new tab
// (many sites refuse to load inside a frame, and leaving would drop the console).
if (window.top !== window) {
  document.documentElement.classList.add("in-console");
  document.addEventListener("click", (e) => {
    const a = e.target.closest("a[href]");
    if (a && a.origin !== location.origin && !a.target) { a.target = "_blank"; a.rel = "noopener noreferrer"; }
  });
}

// Copy-to-clipboard buttons: <button data-copy="text">
document.querySelectorAll("[data-copy]").forEach((btn) => {
  btn.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(btn.dataset.copy);
      const old = btn.textContent;
      btn.textContent = "Copied ✓";
      setTimeout(() => (btn.textContent = old), 1500);
    } catch {
      prompt("Copy this link:", btn.dataset.copy);
    }
  });
});

// Whole table row clickable (links inside still work normally). Delegated, so rows swapped in by
// live filtering work too.
document.addEventListener("click", (e) => {
  const row = e.target.closest("tr[data-href]");
  if (!row || e.target.closest("a, button, input")) return;
  if (getSelection().toString()) return; // allow selecting text
  location.href = row.dataset.href;
});

// Live filters: <form data-live> refreshes the [data-results] block as you type or pick, with no
// Apply click. The address bar follows along, so Back from a result returns to the same filters.
document.querySelectorAll("form[data-live]").forEach((form) => {
  if (!document.querySelector("[data-results]")) return;
  form.querySelector("[data-apply]")?.setAttribute("hidden", "");
  let timer, controller;

  async function update() {
    const url = form.action.split("?")[0] + "?" + new URLSearchParams(new FormData(form));
    controller?.abort();
    controller = new AbortController();
    try {
      const res = await fetch(url, { signal: controller.signal });
      if (!res.ok) throw new Error(res.status);
      const doc = new DOMParser().parseFromString(await res.text(), "text/html");
      const fresh = doc.querySelector("[data-results]");
      if (!fresh) throw new Error("no results block");
      document.querySelector("[data-results]").replaceWith(fresh);
      const clear = doc.querySelector("form[data-live] [data-clear]");
      if (clear) form.querySelector("[data-clear]")?.replaceWith(clear);
      history.replaceState(null, "", url);
    } catch (err) {
      if (err.name !== "AbortError") form.submit();  // fall back to an ordinary page load
    }
  }

  form.addEventListener("input", (e) => {
    clearTimeout(timer);
    const typing = e.target.matches('input[type="search"], input:not([type])');
    timer = setTimeout(update, typing ? 300 : 0);
  });
  form.addEventListener("submit", (e) => { e.preventDefault(); clearTimeout(timer); update(); });
});

// Long job descriptions start collapsed.
document.querySelectorAll("[data-expand]").forEach((btn) => {
  const box = btn.previousElementSibling;
  if (box.scrollHeight <= box.clientHeight + 4) { btn.hidden = true; return; }
  btn.addEventListener("click", () => {
    box.classList.toggle("open");
    btn.textContent = box.classList.contains("open") ? "Show less" : "Show all";
  });
});

// Drag-and-drop upload with a label per file.
document.querySelectorAll(".dropzone").forEach((zone) => {
  const input = zone.querySelector('input[type="file"]');
  const staged = zone.querySelector(".staged");
  const uploadBtn = zone.querySelector(".upload-btn");
  let files = [];

  const labelFor = (name) => name.replace(/\.[^.]+$/, "").replace(/[_-]+/g, " ");

  function render() {
    staged.innerHTML = "";
    files.forEach((f, i) => {
      const row = document.createElement("div");
      row.className = "item";
      row.innerHTML = `<span class="fname"></span><input placeholder="Label" aria-label="Label"><button type="button" class="x" title="Don't upload">×</button>`;
      row.querySelector(".fname").textContent = f.file.name;
      const label = row.querySelector("input");
      label.value = f.label;
      label.addEventListener("input", () => (f.label = label.value));
      row.querySelector("button").addEventListener("click", () => { files.splice(i, 1); render(); });
      staged.appendChild(row);
    });
    uploadBtn.hidden = files.length === 0;
    uploadBtn.textContent = `Upload ${files.length} file${files.length === 1 ? "" : "s"}`;
  }

  function add(list) {
    for (const file of list) files.push({ file, label: labelFor(file.name) });
    render();
  }

  input.addEventListener("change", () => { add(input.files); input.value = ""; });
  ["dragenter", "dragover"].forEach((t) => zone.addEventListener(t, (e) => { e.preventDefault(); zone.classList.add("over"); }));
  ["dragleave", "drop"].forEach((t) => zone.addEventListener(t, (e) => { e.preventDefault(); zone.classList.remove("over"); }));
  zone.addEventListener("drop", (e) => add(e.dataTransfer.files));

  zone.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!files.length) return;
    const body = new FormData();
    files.forEach((f) => { body.append("files", f.file); body.append("labels", f.label); });
    uploadBtn.disabled = true;
    uploadBtn.textContent = "Uploading…";
    const res = await fetch(zone.action, { method: "POST", body });
    if (res.ok) location.href = res.url.split("#")[0] + "#attachments";
    else { alert("Upload failed (" + res.status + ")"); uploadBtn.disabled = false; render(); }
  });
});

// Attachment preview window: click an attachment to read it without leaving the page.
(() => {
  const dialog = document.querySelector("dialog.viewer");
  if (!dialog) return;
  const frame = dialog.querySelector("iframe");
  // One entry per attachment (the label link and the Preview button point at the same file).
  const items = [];
  document.querySelectorAll("[data-preview]").forEach((a) => {
    if (!items.some((x) => x.dataset.preview === a.dataset.preview)) items.push(a);
  });
  let current = 0;

  function show(i) {
    current = (i + items.length) % items.length;
    const a = items[current];
    frame.src = a.dataset.preview;
    dialog.querySelector(".viewer-title").textContent = a.dataset.label || a.textContent.trim();
    dialog.querySelector(".viewer-count").textContent = items.length > 1 ? `${current + 1} of ${items.length}` : "";
    dialog.querySelector(".viewer-tab").href = a.href;
    dialog.querySelector(".viewer-download").href = a.dataset.download;
    dialog.querySelectorAll(".nav").forEach((b) => (b.hidden = items.length < 2));
    if (!dialog.open) dialog.showModal();
  }

  document.querySelectorAll("[data-preview]").forEach((a) => a.addEventListener("click", (e) => {
    if (e.metaKey || e.ctrlKey || e.shiftKey) return;  // let ⌘-click open a tab as usual
    e.preventDefault();
    show(items.findIndex((x) => x.dataset.preview === a.dataset.preview));
  }));
  dialog.querySelectorAll(".nav").forEach((b) => b.addEventListener("click", () => show(current + Number(b.dataset.step))));
  dialog.querySelector(".viewer-close").addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (e) => { if (e.target === dialog) dialog.close(); });  // click the backdrop
  dialog.addEventListener("close", () => { frame.src = "about:blank"; });
  // Deep link: /applications/1#preview-6 opens attachment 6 straight away.
  const linked = location.hash.match(/^#preview-(\d+)$/);
  if (linked) {
    const i = items.findIndex((x) => x.dataset.id === linked[1]);
    if (i >= 0) show(i);
  }
  document.addEventListener("keydown", (e) => {
    if (!dialog.open) return;
    if (e.key === "ArrowLeft") show(current - 1);
    if (e.key === "ArrowRight") show(current + 1);
  });
})();

// Board: drag a card onto another column to change its status. Without JS, the card's panel has buttons.
(() => {
  const cols = document.querySelectorAll("[data-drop-status]");
  if (!cols.length) return;
  let dragged = null;
  document.querySelectorAll(".bcard[draggable]").forEach((card) => {
    card.addEventListener("dragstart", (e) => {
      dragged = card;
      card.classList.add("dragging");
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("text/plain", card.href);
    });
    card.addEventListener("dragend", () => { card.classList.remove("dragging"); dragged = null; });
  });
  cols.forEach((col) => {
    col.addEventListener("dragover", (e) => {
      if (!dragged || dragged.dataset.status === col.dataset.dropStatus) return;
      e.preventDefault();
      col.classList.add("drop-target");
    });
    col.addEventListener("dragleave", () => col.classList.remove("drop-target"));
    col.addEventListener("drop", async (e) => {
      e.preventDefault();
      col.classList.remove("drop-target");
      if (!dragged || dragged.dataset.status === col.dataset.dropStatus) return;
      const card = dragged;
      col.prepend(card);  // show it moved straight away
      const body = new FormData();
      body.append("status", col.dataset.dropStatus);
      body.append("next", location.pathname + location.search);
      const res = await fetch(card.dataset.statusUrl, { method: "POST", body });
      if (res.ok) location.reload();
      else { alert("Couldn't change the status (" + res.status + ")"); location.reload(); }
    });
  });
})();

// Tabs: <div data-tabs> with a hidden .tablist; without JS every panel simply shows in turn.
document.querySelectorAll("[data-tabs]").forEach((box) => {
  const list = box.querySelector(".tablist");
  const tabs = [...list.querySelectorAll("[role=tab]")];
  const key = "tab:" + location.pathname;
  function select(tab, remember) {
    tabs.forEach((t) => {
      const on = t === tab;
      t.setAttribute("aria-selected", on);
      t.tabIndex = on ? 0 : -1;
      document.getElementById(t.getAttribute("aria-controls")).hidden = !on;
    });
    if (remember) try { sessionStorage.setItem(key, tab.getAttribute("aria-controls")); } catch {}
  }
  list.hidden = false;
  box.classList.add("js");
  tabs.forEach((t, i) => {
    t.addEventListener("click", () => select(t, true));
    t.addEventListener("keydown", (e) => {
      const step = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
      if (!step) return;
      e.preventDefault();
      const next = tabs[(i + step + tabs.length) % tabs.length];
      select(next, true);
      next.focus();
    });
  });
  let saved = null;
  try { saved = sessionStorage.getItem(key); } catch {}
  select(tabs.find((t) => t.getAttribute("aria-controls") === saved) || tabs[0], false);
});

// Split view: ↑ / ↓ move to the previous / next application in the list.
(() => {
  const list = document.querySelector("[data-split-list]");
  if (!list) return;
  document.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    if (e.target.closest("input, textarea, select, [role=tab]") || e.metaKey || e.ctrlKey || e.altKey) return;
    const rows = [...list.querySelectorAll(".split-row")].filter((r) => r.offsetParent !== null);
    const at = rows.findIndex((r) => r.hasAttribute("aria-current"));
    const next = rows[at + (e.key === "ArrowDown" ? 1 : -1)];
    if (next) { e.preventDefault(); location.href = next.href; }
  });
})();

// Background "Analyse & draft": check every 10 seconds and reload when Claude has finished.
// If you've typed into a form meanwhile, say so instead of reloading over your edits.
(() => {
  const box = document.querySelector("[data-job-poll]");
  if (!box) return;
  let dirty = false;
  document.addEventListener("input", () => { dirty = true; });
  const timer = setInterval(async () => {
    let status;
    try { status = (await (await fetch(box.dataset.jobPoll, { cache: "no-store" })).json()).status; } catch { return; }
    if (status === "running") return;
    clearInterval(timer);
    if (!dirty) { location.reload(); return; }
    box.querySelector("strong").textContent = status === "done" ? "Claude has finished." : "Claude's run stopped.";
    const link = Object.assign(document.createElement("a"), { href: location.pathname + "#tailor", textContent: " Reload to see it" });
    link.addEventListener("click", (e) => { e.preventDefault(); location.reload(); });
    box.querySelector("strong").after(link);
    box.querySelector(".spinner")?.remove();
  }, 10000);
})();

// Today: tick jobs, then "Analyse & draft selected" starts Claude on each in the background.
const batch = document.getElementById("batch-draft");
if (batch) {
  const picks = () => [...document.querySelectorAll('.pick[form="batch-draft"]')];
  const go = batch.querySelector("[data-batch-go]");
  const update = () => {
    const ticked = picks().filter((p) => p.checked);
    batch.querySelector("[data-batch-count]").textContent = ticked.length;
    go.disabled = ticked.length === 0;
    // Only ask before re-running when something ticked already has drafts.
    if (ticked.some((p) => p.hasAttribute("data-drafted"))) go.dataset.confirmClick = go.getAttribute("data-confirm-text");
    else delete go.dataset.confirmClick;
    const note = batch.querySelector("[data-batch-many]");
    if (note) note.hidden = ticked.length < 2;
  };
  go.setAttribute("data-confirm-text", go.dataset.confirmClick);
  picks().forEach((p) => p.addEventListener("change", update));
  batch.querySelector("[data-batch-clear]").addEventListener("click", () => {
    picks().forEach((p) => (p.checked = false));
    update();
  });
  update();
}
