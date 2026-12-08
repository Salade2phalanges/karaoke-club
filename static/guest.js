/* Karaoke Club — guest page: pick a song and follow the queue. */
"use strict";

const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const thumb = (slug, has) => has
  ? `<img class="g-thumb" src="/media/${encodeURIComponent(slug)}/cover-thumb.jpg" alt="" loading="lazy">` : "";
const norm = (s) => String(s ?? "").normalize("NFD").replace(/\p{M}/gu, "").toLowerCase();

// Anonymous id for this phone: lets a guest remove their own songs.
let client = localStorage.getItem("karaokeClient");
if (!client) {
  client = (crypto.randomUUID?.() || Math.random().toString(36).slice(2) + Date.now().toString(36));
  localStorage.setItem("karaokeClient", client);
}
let singer = localStorage.getItem("karaokeName") || "";
let songs = [];
let queue = { current: null, upcoming: [], errors: [] };
let lastTurnState = "";

async function api(path, opts = {}) {
  const r = await fetch(path, {
    headers: { "Content-Type": "application/json" }, ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || `error ${r.status}`);
  return data;
}

/* --------------------------------------------------------- first name */

function showHello() {
  $("#hello").hidden = false; $("#app").hidden = true; $("#me").hidden = true;
  $("#name").value = singer;
  $("#name").focus();
}
function showApp() {
  $("#hello").hidden = true; $("#app").hidden = false; $("#me").hidden = false;
  $("#me").textContent = singer;
  $("#me").title = "Change name";
}
$("#name-form").addEventListener("submit", (e) => {
  e.preventDefault();
  singer = $("#name").value.trim().slice(0, 40);
  if (!singer) return;
  localStorage.setItem("karaokeName", singer);
  showApp(); renderAll();
});
$("#me").addEventListener("click", showHello);

/* ------------------------------------------------------ search / add */

function renderResults() {
  const q = $("#search").value.trim();
  const nq = norm(q);
  const queued = new Set([queue.current, ...queue.upcoming].filter(Boolean).map((e) => e.slug));
  const list = songs.filter((s) => s.playable &&
    (!nq || nq.split(/\s+/).every((w) => norm(`${s.artist} ${s.title}`).includes(w))));
  $("#results").innerHTML = list.slice(0, q ? 12 : 6).map((s) => `
    <li class="g-item">
      ${thumb(s.slug, s.cover)}
      <div class="txt"><div class="t">${esc(s.title)}</div><div class="a">${esc(s.artist)}${
        queued.has(s.slug) ? " · already in the queue" : ""}</div></div>
      <button class="g-add" data-slug="${esc(s.slug)}" aria-label="Add ${esc(s.title)}">+</button>
    </li>`).join("") || (q ? "" : `<li class="g-muted">The library is empty: request a song below.</li>`);
  $("#request").hidden = q.length < 2;
  $("#request-btn").textContent = `Request “${q}”`;
  renderOnline();
}
$("#search").addEventListener("input", () => { renderResults(); fetchOnline(); });

/* Online suggestions (Deezer) for songs missing from the library. */
const online = { q: "", items: [], timer: null, seq: 0 };

function fetchOnline() {
  clearTimeout(online.timer);
  const q = $("#search").value.trim();
  if (q.length < 2) { online.q = ""; online.items = []; return renderOnline(); }
  online.timer = setTimeout(async () => {
    const seq = ++online.seq;
    let items = [];
    try { items = await api(`/api/suggest?q=${encodeURIComponent(q)}`); } catch { /* offline */ }
    if (seq !== online.seq) return;
    online.q = q; online.items = items;
    renderOnline();
  }, 300);
}

function renderOnline() {
  const q = $("#search").value.trim();
  const list = q.length >= 2 && online.q === q ? online.items.filter((s) => !s.slug) : [];
  $("#online").innerHTML = list.slice(0, 6).map((s) => `
    <li class="g-item">
      ${s.cover ? `<img class="g-thumb" src="${esc(s.cover)}" alt="" loading="lazy">` : `<span class="g-thumb"></span>`}
      <div class="txt"><div class="t">${esc(s.title)}</div><div class="a">${esc(s.artist)}</div></div>
      <button class="g-add" data-query="${esc(s.query)}" aria-label="Request ${esc(s.title)}">+</button>
    </li>`).join("");
  $("#online-box").hidden = !list.length;
}

$("#online").addEventListener("click", async (e) => {
  const btn = e.target.closest(".g-add");
  if (!btn) return;
  btn.disabled = true;
  if (await add({ query: btn.dataset.query })) { $("#search").value = ""; renderResults(); }
  btn.disabled = false;
});

$("#results").addEventListener("click", async (e) => {
  const btn = e.target.closest(".g-add");
  if (!btn) return;
  btn.disabled = true;
  await add({ slug: btn.dataset.slug });
  btn.disabled = false;
});
$("#request-btn").addEventListener("click", async () => {
  const q = $("#search").value.trim();
  if (q.length < 2) return;
  $("#request-btn").disabled = true;
  if (await add({ query: q })) { $("#search").value = ""; renderResults(); }
  $("#request-btn").disabled = false;
});

async function add(what) {
  try {
    await api("/api/queue", { method: "POST", body: { singer, client, ...what } });
    toast(what.query ? "Request sent: getting it ready 🎶" : "Added to the queue 🎉");
    await refreshQueue();
    return true;
  } catch (err) { toast(err.message); return false; }
}

/* --------------------------------------------------- queue and my songs */

const statusLabel = (e) => ({
  "ready": ["Ready", "ok"], "preparing": [e.progress?.label || "Preparing", "run"],
  "error": ["Not found or could not download: try “Artist - Title”", "err"], "running": ["It's your turn!", "ok"],
}[e.status] || [e.status, ""]);

function renderQueue() {
  const { current, upcoming, errors } = queue;
  // now singing
  $("#now").hidden = !current;
  if (current) $("#now").innerHTML = `${thumb(current.slug, current.cover) || '<span class="mic">🎤</span>'}<div><small>Now singing</small>
    <b>${esc(current.singer)}</b> — ${esc(current.title)}</div>`;

  // my songs (in singing order)
  const mine = [...(current && current.client === client ? [current] : []),
                ...upcoming.filter((e) => e.client === client),
                ...errors.filter((e) => e.client === client)];
  $("#mine-empty").hidden = mine.length > 0;
  $("#mine").innerHTML = mine.map((e) => {
    const [label, cls] = statusLabel(e);
    const pos = upcoming.indexOf(e);
    return `<li class="g-item">
      <span class="pos">${e.status === "running" ? "🎤" : pos >= 0 ? pos + 1 : "!"}</span>
      <div class="txt"><div class="t">${esc(e.title)}</div>
        <div class="st ${cls}">${esc(label)}</div>${e.status === "preparing" ? `
        <div class="bar"><span style="width:${Math.max(3, e.progress?.pct || 0)}%"></span></div>` : ""}</div>
      ${e.status !== "running" ? `<button class="g-del" data-id="${e.id}" aria-label="Remove">✕</button>` : ""}
    </li>`;
  }).join("");

  // the whole queue
  $("#q-count").textContent = upcoming.length ? `· ${upcoming.length}` : "";
  $("#queue-empty").hidden = upcoming.length > 0;
  $("#queue").innerHTML = upcoming.map((e) => `
    <li class="${e.client === client ? "me" : ""}"><span class="who">${esc(e.singer)}</span>
      <span class="what">${esc(e.title)}${e.status === "preparing" ? " ⏳" : ""}</span></li>`).join("");

  // "it's your turn" banner
  const firstReady = upcoming.find((e) => e.status === "ready");
  let state = "";
  if (current && current.client === client) state = "now";
  else if (firstReady && firstReady.client === client) state = "soon";
  $("#turn").hidden = !state;
  $("#turn").className = `g-turn ${state}`;
  if (state === "now") $("#turn").innerHTML = `<strong>It's your turn!</strong>Grab the mic 🎤 — ${esc(current.title)}`;
  if (state === "soon") $("#turn").innerHTML = `<strong>You're up soon</strong>Get ready for “${esc(firstReady.title)}”`;
  if (state && state !== lastTurnState) navigator.vibrate?.(state === "now" ? [200, 100, 200] : 120);
  lastTurnState = state;
}

$("#mine").addEventListener("click", async (e) => {
  const btn = e.target.closest(".g-del");
  if (!btn) return;
  try {
    await api(`/api/queue/${btn.dataset.id}?client=${encodeURIComponent(client)}`, { method: "DELETE" });
    toast("Removed from the queue");
    refreshQueue();
  } catch (err) { toast(err.message); }
});

/* --------------------------------------------------------------- data */

async function refreshQueue() {
  try { queue = await api("/api/queue"); } catch { return; }
  renderQueue();
  renderResults();
}
async function refreshSongs() {
  try { songs = await api("/api/songs"); } catch { return; }
  renderResults();
}
function renderAll() { renderQueue(); renderResults(); }

let toastTimer = 0;
function toast(msg) {
  const t = $("#toast");
  t.textContent = msg; t.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("show"), 2200);
}

if (singer) showApp(); else showHello();
refreshSongs(); refreshQueue();
setInterval(refreshQueue, 3000);
setInterval(refreshSongs, 20000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) { refreshQueue(); refreshSongs(); } });
