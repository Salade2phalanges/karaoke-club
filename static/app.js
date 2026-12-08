/* Karaoke Club — library, player and party mode (TV screen).
 *
 * Lyrics format (lyrics.json, served by /api/songs/<slug>):
 *   lines: [{ t: 15.84, text: "…", words?: [{ t, end?, text }] }]
 * "words" (word-by-word timing) come from karaoke_align.py (Whisper).
 * Without them, word timing is estimated from the length of the text.
 */
"use strict";

const $ = (sel) => document.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function fmtTime(sec) {
  if (!isFinite(sec) || sec < 0) sec = 0;
  const m = Math.floor(sec / 60), s = Math.floor(sec % 60);
  return `${m}:${String(s).padStart(2, "0")}`;
}
const fmtOffset = (o) => `${o > 0 ? "+" : o < 0 ? "−" : ""}${Math.abs(o).toFixed(1)} s`;
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const coverUrl = (slug, big = false) =>
  `/media/${encodeURIComponent(slug)}/${big ? "cover.jpg" : "cover-thumb.jpg"}`;

/* blurred cover in the background (or nothing) */
function setArtBg(el, slug) {
  if (slug) {
    const url = coverUrl(slug, true);
    const img = new Image();                    // only show the background once the image has loaded
    img.onload = () => { el.style.backgroundImage = `url("${url}")`; el.classList.add("on"); };
    img.src = url;
  } else {
    el.classList.remove("on");
  }
}
function setImg(img, src) { img.hidden = !src; if (src) img.src = src; else img.removeAttribute("src"); }

async function api(path, opts = {}) {
  const r = await fetch(path, {
    headers: { "Content-Type": "application/json" }, ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (!r.ok) throw new Error(`${r.status} ${await r.text()}`);
  return r.json();
}

/* ============================================================ routing */

function route() {
  const h = location.hash;
  let m;
  if ((m = h.match(/^#\/party\/sing\/(\w+)$/))) openPartyEntry(m[1]);
  else if (h === "#/party") showParty();
  else if ((m = h.match(/^#\/sing\/(.+)$/))) openPlayer(decodeURIComponent(m[1]));
  else showLibrary();
}

function showView(id) {
  for (const v of document.querySelectorAll(".view")) v.hidden = v.id !== id;
  if (id !== "party") stopPartyPolling();
}
window.addEventListener("hashchange", route);

/* ============================================================ library */

let songs = [];

const initials = (s) => (s.match(/\p{L}|\p{N}/gu) || ["?"]).slice(0, 2).join("").toUpperCase();

async function loadSongs() {
  songs = await api("/api/songs");
  renderSongs();
}

function renderSongs() {
  const q = $("#filter").value.trim().toLowerCase();
  const list = songs.filter((s) => !q || `${s.artist} ${s.title}`.toLowerCase().includes(q));
  $("#count").textContent = songs.length ? `· ${songs.length}` : "";
  $("#empty").hidden = songs.length > 0;
  $("#songs").innerHTML = list.map((s) => `
    <li><a class="song ${s.playable ? "" : "disabled"}" href="#/sing/${encodeURIComponent(s.slug)}">
      <span class="song-cover">${s.cover
        ? `<img src="${coverUrl(s.slug)}" alt="" loading="lazy">` : esc(initials(s.title))}</span>
      <span><div class="song-title">${esc(s.title)}</div><div class="song-artist">${esc(s.artist)}</div></span>
      <span class="song-badges">
        ${s.word_sync ? '<span class="badge ok">Word by word</span>'
          : s.synced ? '<span class="badge">Line by line</span>' : '<span class="badge warn">Text only</span>'}
        ${!s.word_sync && s.playable ? `<button class="badge badge-btn" data-align="${esc(s.slug)}" title="Time the lyrics word by word on the vocals (Whisper)">Align</button>` : ""}
        ${s.instrumental ? '<span class="badge ok">No vocals</span>' : '<span class="badge">Original vocals</span>'}
      </span>
      <span class="song-dur">${s.duration ? fmtTime(s.duration) : ""}</span>
    </a></li>`).join("");
}
$("#filter").addEventListener("input", renderSongs);
$("#songs").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-align]");
  if (!b) return;
  e.preventDefault();                          // don't open the player
  b.disabled = true; b.textContent = "…";
  try { await api(`/api/songs/${encodeURIComponent(b.dataset.align)}/align`, { method: "POST" }); pollJobs(); }
  catch (err) { alert(err.message.replace(/^\d+ /, "")); b.disabled = false; b.textContent = "Align"; }
});

/* --- preparing new songs --- */

let jobsTimer = null;
const knownDone = new Set();

async function prepareQuery(query, url = null) {
  closeSuggest();
  await api("/api/prepare", { method: "POST", body: { query, url } });
  $("#add-query").value = ""; $("#add-url").value = "";
  pollJobs();
}

$("#add-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (sug.active >= 0) return pickSuggest(sug.active);
  const query = $("#add-query").value.trim();
  if (query) prepareQuery(query, $("#add-url").value.trim() || null);
});

/* --- autocomplete (Deezer, through /api/suggest) --- */

const sug = { items: [], active: -1, timer: null, seq: 0 };

function closeSuggest() {
  sug.items = []; sug.active = -1;
  $("#suggest").hidden = true; $("#suggest").innerHTML = "";
  $("#add-query").setAttribute("aria-expanded", "false");
}

function renderSuggest() {
  const box = $("#suggest");
  box.innerHTML = sug.items.map((s, i) => `
    <li role="option" id="sug-${i}" data-i="${i}" class="${i === sug.active ? "active" : ""}" aria-selected="${i === sug.active}">
      ${s.cover ? `<img src="${esc(s.cover)}" alt="" loading="lazy">` : `<span class="ph"></span>`}
      <div class="txt"><div class="t">${esc(s.title)}</div>
        <div class="a">${esc(s.artist)}${s.album && s.album !== s.title ? ` · ${esc(s.album)}` : ""}</div></div>
      <span class="tag">${s.slug ? "In the library" : (s.duration ? fmtTime(s.duration) : "")}</span>
    </li>`).join("");
  box.hidden = !sug.items.length;
  $("#add-query").setAttribute("aria-expanded", String(!box.hidden));
  $("#add-query").setAttribute("aria-activedescendant", sug.active >= 0 ? `sug-${sug.active}` : "");
}

function pickSuggest(i) {
  const s = sug.items[i];
  if (!s) return;
  if (s.slug) { closeSuggest(); $("#add-query").value = ""; location.hash = `#/sing/${encodeURIComponent(s.slug)}`; }
  else prepareQuery(s.query, $("#add-url").value.trim() || null);
}

$("#add-query").addEventListener("input", () => {
  clearTimeout(sug.timer);
  const q = $("#add-query").value.trim();
  if (q.length < 2) return closeSuggest();
  sug.timer = setTimeout(async () => {
    const seq = ++sug.seq;
    let items = [];
    try { items = await api(`/api/suggest?q=${encodeURIComponent(q)}`); } catch { /* offline */ }
    if (seq !== sug.seq || $("#add-query").value.trim() !== q) return;   // stale response
    sug.items = items; sug.active = -1;
    renderSuggest();
  }, 250);
});
$("#add-query").addEventListener("keydown", (e) => {
  if ($("#suggest").hidden) return;
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    e.preventDefault();
    const n = sug.items.length;
    sug.active = e.key === "ArrowDown" ? (sug.active + 1) % n : (sug.active - 1 + n) % n;
    renderSuggest();
  } else if (e.key === "Escape") { e.stopPropagation(); closeSuggest(); }
});
$("#suggest").addEventListener("mousedown", (e) => {
  const li = e.target.closest("li");
  if (li) { e.preventDefault(); pickSuggest(+li.dataset.i); }
});
$("#add-query").addEventListener("blur", () => setTimeout(closeSuggest, 150));

/* Progress bar: the server gives the step (start → end, in %) and the percentage
   reached. For steps without a measure (alignment…), the bar creeps towards the end
   of the step without ever reaching it, to show that work is going on. */
const shown = new Map();   // job id → % shown

function jobPct(j) {
  const st = j.stage || { pct: 0, end: 0 };
  if (j.status === "done") return 100;
  const prev = shown.get(j.id) ?? st.pct;
  let pct = Math.max(prev, st.pct);
  if (j.status === "running" && st.end > pct) pct += (st.end - pct) * 0.04;
  shown.set(j.id, pct);
  return pct;
}

async function pollJobs() {
  clearTimeout(jobsTimer);
  let jobs = [];
  try { jobs = (await api("/api/jobs")).reverse(); } catch { /* server unavailable */ }
  // Songs ready for more than a minute leave the list.
  const now = Date.now() / 1000;
  jobs = jobs.filter((j) => j.status !== "done" || !knownDone.has(j.id) || now - (doneAt.get(j.id) || now) < 60);
  // Long list: show the first 2 waiting, the rest fits on one line.
  const waiting = jobs.filter((j) => j.status === "waiting");
  const hidden = waiting.slice(2);
  const shownJobs = jobs.filter((j) => !hidden.includes(j));
  $("#jobs").innerHTML = shownJobs.map((j) => {
    const pct = jobPct(j);
    const label = j.status === "waiting" ? "Waiting" : (j.stage?.label || "Preparing");
    const right = j.status === "done" && j.slug
      ? `<a class="job-go" href="#/sing/${encodeURIComponent(j.slug)}">Sing</a>`
      : j.status === "error" ? `<span class="job-err">Failed</span>`
      : j.status === "waiting" ? "" : `<span class="job-pct">${Math.floor(pct)}%</span>`;
    return `
    <li class="job ${j.status === "error" ? "failed" : ""} ${j.status === "done" ? "done" : ""}">
      <div class="job-head">
        <div class="job-txt"><div class="job-title">${esc(j.query)}</div>
          <div class="job-step">${esc(j.status === "error" ? j.error : label)}</div></div>
        ${right}
        <button class="job-del" data-job="${j.id}" aria-label="Remove ${esc(j.query)}"
          title="${j.status === "running" ? "Stop and remove" : "Remove"}">✕</button>
      </div>
      <div class="bar" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.floor(pct)}">
        <span style="width:${pct.toFixed(1)}%"></span></div>
      ${j.status === "error" && j.log.length ? `<details class="job-details"><summary>Details</summary>
        <pre>${esc(j.log.join("\n"))}</pre></details>` : ""}
    </li>`;
  }).join("") + (hidden.length ? `
    <li class="job job-more">
      <span>+ ${hidden.length} more song${hidden.length > 1 ? "s" : ""} waiting</span>
      <button type="button" class="chip" id="cancel-waiting">Cancel all</button>
    </li>` : "");

  let refresh = false;
  for (const j of jobs) {
    if (j.status === "done" && !knownDone.has(j.id)) { knownDone.add(j.id); doneAt.set(j.id, now); refresh = true; }
  }
  if (refresh) loadSongs();
  if (jobs.some((j) => j.status === "running" || j.status === "waiting" || j.status === "done")) {
    jobsTimer = setTimeout(pollJobs, 1500);
  }
}
const doneAt = new Map();

$("#jobs").addEventListener("click", async (e) => {
  if (e.target.closest("#cancel-waiting")) {
    if (!confirm("Cancel every waiting song? The song in progress carries on.")) return;
    await api("/api/jobs/cancel-waiting", { method: "POST" });
    return pollJobs();
  }
  const b = e.target.closest(".job-del");
  if (!b) return;
  b.disabled = true;
  b.closest("li").classList.add("removing");
  try { await api(`/api/jobs/${b.dataset.job}`, { method: "DELETE" }); }
  catch { /* already finished or removed */ }
  pollJobs();
});

function showLibrary() {
  stopPlayer();
  showView("library");
  document.title = "Karaoke Club";
  loadSongs();
  pollJobs();
}

/* ============================================================= player */

const main = $("#a-main");    // instrumental (or original audio)
const voice = $("#a-voice");  // isolated vocals, mixed in the background if wanted
const P = {                   // player state
  song: null, lines: [], offset: 0, active: -2, els: [], raf: 0,
  saveTimer: 0, idleTimer: 0, lastSync: 0,
};

async function openPlayer(slug, entry = null) {
  let song;
  try { song = await api(`/api/songs/${encodeURIComponent(slug)}`); }
  catch { location.hash = entry ? "#/party" : ""; return; }

  stopPlayer();
  P.song = song;
  P.entry = entry;                // queue request (party mode) or null
  P.finishing = false;
  $("#p-party").hidden = !entry;
  if (entry) {
    $("#p-singer").textContent = entry.singer;
    $("#p-next").textContent = "";
    pollNextUp();
  }
  P.offset = song.offset || 0;
  P.lines = prepareLines(song.lines || []);
  P.active = -2;

  showView("player");
  document.title = `${song.title} — Karaoke Club`;
  $("#p-title").textContent = song.title;
  $("#p-artist").textContent = song.artist;
  $("#p-card-title").textContent = song.title;
  $("#p-card-artist").textContent = [song.artist, song.album].filter(Boolean).join(" — ");
  setImg($("#p-cover"), song.cover ? coverUrl(slug) : null);
  setImg($("#p-card-cover"), song.cover ? coverUrl(slug) : null);
  setArtBg($("#p-bg"), song.cover ? slug : null);

  const mainFile = song.instrumental || song.source;
  main.src = `/media/${encodeURIComponent(slug)}/${encodeURIComponent(mainFile)}`;
  const hasVoice = !!(song.instrumental && song.vocals);
  voice.removeAttribute("src");
  if (hasVoice) voice.src = `/media/${encodeURIComponent(slug)}/vocals.wav`;
  $("#voice-group").hidden = !hasVoice;
  $("#voice").value = localStorage.getItem("voiceLevel") || 0;
  updateRangeFill($("#voice"));

  const mode = $("#p-mode");
  mode.textContent = song.instrumental ? "No vocals" : "Original vocals";
  mode.className = `badge ${song.instrumental ? "ok" : "warn"}`;

  const synced = P.lines.length > 0;
  $("#lyrics").hidden = !synced;
  $("#plain").hidden = synced;
  $("#plain").textContent = synced ? "" :
    (song.plain || "No lyrics found for this song.") +
    (song.plain ? "\n\n— lyrics not synced —" : "");
  document.querySelector('[title^="Lyrics offset"]').hidden = !synced;
  $("#countdown").hidden = true;
  renderLines();
  renderOffset();
  updatePlayState();
  P.raf = requestAnimationFrame(tick);
}

function stopPlayer() {
  cancelAnimationFrame(P.raf);
  main.pause(); voice.pause();
  main.removeAttribute("src"); main.load();
  voice.removeAttribute("src"); voice.load();
  clearTimeout(P.nextTimer);
  $("#p-bg").classList.remove("on");
  P.song = null;
  P.entry = null;
}

/* --- preparing lines and estimating word timing --- */

function prepareLines(raw) {
  const lines = raw.map((l) => ({ t: l.t, text: (l.text || "").trim(), words: l.words }));
  lines.forEach((l, i) => {
    const next = lines[i + 1] ? lines[i + 1].t : l.t + 8;
    l.gap = !l.text;
    if (l.gap) { l.words = []; l.end = l.t; return; }
    if (Array.isArray(l.words) && l.words.length) {           // real timing (alignment)
      l.words = l.words.map((w, k, arr) => ({
        text: w.text, t: w.t, end: w.end ?? (arr[k + 1] ? arr[k + 1].t : Math.min(next, w.t + 1)),
      }));
      l.end = l.words[l.words.length - 1].end;
      return;
    }
    // Estimate: ~12 sung characters per second, without spilling into the next line.
    const parts = l.text.split(/\s+/);
    const chars = parts.reduce((n, w) => n + w.length + 1, 0);
    const dur = clamp(chars * 0.085 + 0.4, 0.8, Math.max(0.5, next - l.t - 0.15));
    let acc = 0;
    l.words = parts.map((w) => {
      const s = l.t + dur * (acc / chars);
      acc += w.length + 1;
      return { text: w, t: s, end: l.t + dur * (acc / chars) };
    });
    l.end = l.t + dur;
  });
  return lines;
}

function renderLines() {
  const box = $("#lyrics");
  box.innerHTML = P.lines.map((l) => l.gap
    ? `<p class="line gap">♪</p>`
    : `<p class="line">${l.words.map((w) => `<span class="w">${esc(w.text)}</span>`).join(" ")}</p>`
  ).join("");
  P.els = [...box.children].map((el) => ({ el, words: [...el.querySelectorAll(".w")] }));
  P.active = -2;
  box.style.transform = "";
}

function activeIndex(now) {
  // last line whose start time (offset included) has passed
  let lo = 0, hi = P.lines.length - 1, ans = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (P.lines[mid].t + P.offset <= now) { ans = mid; lo = mid + 1; } else hi = mid - 1;
  }
  return ans;
}

function setActive(idx) {
  if (idx === P.active) return;
  P.active = idx;
  const focus = Math.max(idx, 0);
  P.els.forEach(({ el, words }, i) => {
    el.classList.toggle("active", i === idx);
    el.classList.toggle("done", i < idx);
    el.classList.toggle("near", Math.abs(i - focus) <= 2 && i !== idx && i >= idx);
    if (i !== idx) words.forEach((w) => { w.style.setProperty("--p", 0); w.classList.remove("sung"); });
  });
  centerOn(focus);
}

function centerOn(i) {
  const item = P.els[i];
  if (!item) return;
  const stage = $("#stage").clientHeight;
  const y = stage * 0.36 - (item.el.offsetTop + item.el.offsetHeight / 2);
  $("#lyrics").style.transform = `translateY(${y}px)`;
}
window.addEventListener("resize", () => { if (P.song) centerOn(Math.max(P.active, 0)); });

/* --- animation loop --- */

function tick() {
  P.raf = requestAnimationFrame(tick);
  if (!P.song) return;
  const now = main.currentTime;
  const dur = main.duration || P.song.duration || 0;

  // progress bar
  if (!seeking) {
    $("#seek").max = dur || 100;
    $("#seek").value = now;
    updateRangeFill($("#seek"));
  }
  $("#t-cur").textContent = fmtTime(now);
  $("#t-dur").textContent = fmtTime(dur);

  syncVoice(now);

  if (!P.lines.length) {                    // lyrics not synced: gentle scrolling
    const pl = $("#plain");
    if (dur && !main.paused) pl.scrollTop = (now / dur) * (pl.scrollHeight - pl.clientHeight);
    return;
  }

  const idx = activeIndex(now);
  setActive(idx);

  // word-by-word fill of the active line
  const line = P.lines[idx];
  if (line && !line.gap) {
    P.els[idx].words.forEach((wEl, k) => {
      const w = line.words[k];
      const p = clamp((now - (w.t + P.offset)) / Math.max(0.05, w.end - w.t), 0, 1);
      wEl.style.setProperty("--p", p.toFixed(3));
      wEl.classList.toggle("sung", p >= 1);
    });
  }

  // countdown before singing resumes after a long silence
  const nextIdx = P.lines.findIndex((l, i) => i > idx && !l.gap);
  const cd = $("#countdown");
  if (nextIdx >= 0) {
    const next = P.lines[nextIdx];
    const until = next.t + P.offset - now;
    const prevEnd = line ? (line.gap ? line.t : line.end) + P.offset : 0;
    const silence = next.t + P.offset - prevEnd;
    const show = silence >= 4 && until > 0 && until <= 3.2 && now >= prevEnd;
    cd.hidden = !show;
    if (show) {
      // the dots sit just above the incoming line
      const stageTop = $("#stage").getBoundingClientRect().top;
      const lineTop = P.els[nextIdx].el.getBoundingClientRect().top - stageTop;
      cd.style.top = `${Math.max(8, lineTop - 22)}px`;
      const lit = until <= 1 ? 3 : until <= 2 ? 2 : 1;
      [...cd.children].forEach((d, i) => d.classList.toggle("on", i < lit));
    }
  } else cd.hidden = true;
}

/* --- guide vocals (2nd audio track, kept in sync with the main one) --- */

function syncVoice(now) {
  if (!voice.src) return;
  const level = +$("#voice").value;
  voice.volume = level;
  if (main.paused || level === 0) { if (!voice.paused) voice.pause(); return; }
  if (voice.paused) { voice.currentTime = now; voice.play().catch(() => {}); return; }
  const t = performance.now();
  if (t - P.lastSync > 500 && Math.abs(voice.currentTime - now) > 0.08) {
    voice.currentTime = now; P.lastSync = t;
  }
}

/* --- controls --- */

function togglePlay() {
  if (!P.song) return;
  if (main.paused) main.play().catch((e) => toast(`Cannot play: ${e.message}`));
  else main.pause();
}
function seekBy(d) { main.currentTime = clamp(main.currentTime + d, 0, main.duration || 1e9); }

function updatePlayState() {
  const playing = !main.paused;
  $("#play").textContent = playing ? "❚❚" : "▶";
  $("#player").classList.toggle("playing", playing);
  $("#big-play").hidden = playing || (main.currentTime > 0.5 && !main.ended);
  wake();
}
main.addEventListener("play", updatePlayState);
main.addEventListener("pause", updatePlayState);
main.addEventListener("ended", () => { updatePlayState(); if (P.entry) finishEntry(); });
main.addEventListener("seeked", () => { voice.currentTime = main.currentTime; });
main.addEventListener("error", () => P.song && toast("Cannot play the audio of this song"));

$("#play").addEventListener("click", togglePlay);
$("#big-play").addEventListener("click", togglePlay);
$("#back").addEventListener("click", () => { location.hash = P.entry ? "#/party" : ""; });
$("#p-skip").addEventListener("click", () => finishEntry());
$("#fs").addEventListener("click", toggleFullscreen);
function toggleFullscreen() {
  if (document.fullscreenElement) document.exitFullscreen();
  else document.documentElement.requestFullscreen?.();
}

let seeking = false;
$("#seek").addEventListener("input", (e) => {
  seeking = true; main.currentTime = +e.target.value; updateRangeFill(e.target);
});
$("#seek").addEventListener("change", () => { seeking = false; });

$("#voice").addEventListener("input", (e) => {
  localStorage.setItem("voiceLevel", e.target.value);
  updateRangeFill(e.target);
});
function updateRangeFill(el) {
  const max = +el.max || 1, min = +el.min || 0;
  el.style.setProperty("--fill", `${((+el.value - min) / (max - min)) * 100}%`);
}

/* --- lyrics offset --- */

function setOffset(v, msg) {
  P.offset = Math.round(clamp(v, -30, 30) * 100) / 100;
  P.active = -2;                              // forces re-centering
  renderOffset();
  toast(msg || `Offset ${fmtOffset(P.offset)}`);
  clearTimeout(P.saveTimer);
  const slug = P.song.slug, value = P.offset;
  P.saveTimer = setTimeout(() =>
    api(`/api/songs/${encodeURIComponent(slug)}/offset`, { method: "POST", body: { offset: value } })
      .catch(() => toast("Offset not saved")), 600);
}
function renderOffset() { $("#off-val").textContent = fmtOffset(P.offset); }

/* "Sync here": press when a line really starts; take the line whose time
   is closest and set the offset from it. */
function tapSync() {
  if (!P.lines.length) return;
  const now = main.currentTime;
  let best = -1, bestD = Infinity;
  P.lines.forEach((l, i) => {
    if (l.gap) return;
    const d = Math.abs(now - (l.t + P.offset));
    if (d < bestD) { bestD = d; best = i; }
  });
  if (best < 0) return;
  const l = P.lines[best];
  const short = l.text.length > 28 ? l.text.slice(0, 27) + "…" : l.text;
  setOffset(now - l.t, `Synced on “${short}” (${fmtOffset(now - l.t)})`);
}

$("#off-minus").addEventListener("click", () => setOffset(P.offset - 0.1));
$("#off-plus").addEventListener("click", () => setOffset(P.offset + 0.1));
$("#off-reset").addEventListener("click", () => setOffset(0));
$("#off-tap").addEventListener("click", tapSync);

/* --- keyboard --- */

document.addEventListener("keydown", (e) => {
  if ($("#player").hidden || !P.song || $("#invite").open) return;
  if (e.target.matches("input[type=text], input[type=search], input[type=url]")) return;
  const step = e.shiftKey ? 0.5 : 0.1;
  const k = e.key;
  if (k === " " || k === "k") { e.preventDefault(); togglePlay(); }
  else if (k === "ArrowLeft") { e.preventDefault(); seekBy(-5); }
  else if (k === "ArrowRight") { e.preventDefault(); seekBy(5); }
  else if (k === "[" || k === "{") setOffset(P.offset - step);
  else if (k === "]" || k === "}") setOffset(P.offset + step);
  else if (k === "s" || k === "S") tapSync();
  else if ((k === "v" || k === "V") && voice.src) {
    const el = $("#voice");
    el.value = +el.value > 0 ? 0 : 0.4;
    el.dispatchEvent(new Event("input"));
    toast(+el.value > 0 ? "Guide vocals on" : "Guide vocals off");
  }
  else if (k === "f" || k === "F") toggleFullscreen();
  else if ((k === "n" || k === "N") && P.entry) finishEntry();
  else if (k === "Escape" && !document.fullscreenElement) location.hash = P.entry ? "#/party" : "";
  else return;
  wake();
});

/* --- controls that fade out during playback --- */

function wake() {
  $("#player").classList.remove("idle");
  clearTimeout(P.idleTimer);
  P.idleTimer = setTimeout(() => {
    if (!main.paused && !document.querySelector(".controls:hover, .controls:focus-within")) {
      $("#player").classList.add("idle");
    }
  }, 3000);
}
["mousemove", "pointerdown", "touchstart"].forEach((ev) =>
  $("#player").addEventListener(ev, wake, { passive: true }));

let toastTimer = 0;
function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("show"), 1600);
}

/* ========================================================= party mode */

const PA = { timer: 0, countTimer: 0, announced: null, countEnd: 0, queue: null };
const autoBox = $("#auto-next");
autoBox.checked = localStorage.getItem("autoNext") !== "0";
autoBox.addEventListener("change", () => {
  localStorage.setItem("autoNext", autoBox.checked ? "1" : "0");
  PA.announced = null;                         // restarts (or stops) the countdown
  if (PA.queue) renderParty(PA.queue);
});

async function showParty() {
  stopPlayer();
  showView("party");
  document.title = "Party — Karaoke Club";
  const qr = `/api/join.svg?${Date.now()}`;
  $("#qr").src = qr; $("#qr-small").src = qr;
  $("#qr").onerror = () => { $("#qr").hidden = true; };
  PA.announced = null;
  pollParty();
}

function stopPartyPolling() {
  clearTimeout(PA.timer); clearInterval(PA.countTimer);
  PA.countTimer = 0;
}

async function pollParty() {
  clearTimeout(PA.timer);
  try { PA.queue = await api("/api/queue"); renderParty(PA.queue); } catch { /* retry */ }
  if (!$("#party").hidden) PA.timer = setTimeout(pollParty, 2000);
}

const nextEntry = (q) => q.current || q.upcoming.find((e) => e.status === "ready") || null;

function renderParty(q) {
  const next = nextEntry(q);
  $("#party").classList.toggle("is-idle", !next);
  $("#pa-idle").hidden = !!next;
  $("#pa-announce").hidden = !next;

  if (next && PA.announced !== next.id) {
    PA.announced = next.id;
    $("#pa-singer").textContent = next.singer;
    $("#pa-title").textContent = next.title || next.query;
    $("#pa-artist").textContent = next.artist || "";
    $("#pa-artist").hidden = !next.artist;
    setImg($("#pa-cover"), next.cover ? coverUrl(next.slug, true) : null);
    setArtBg($("#pa-bg"), next.cover ? next.slug : null);
    // replay the name animation
    const el = $("#pa-singer"); el.style.animation = "none"; void el.offsetWidth; el.style.animation = "";
    startCountdown(autoBox.checked ? 20 : 0);
  }
  if (!next) { PA.announced = null; startCountdown(0); setArtBg($("#pa-bg"), null); }

  // queue (right sidebar)
  const list = q.upcoming.filter((e) => e.id !== next?.id);
  $("#pa-n").textContent = list.length ? `· ${list.length}` : "";
  $("#pa-empty").hidden = list.length > 0;
  $("#pa-queue").innerHTML = list.map((e) => {
    const [what, cls] = e.status === "preparing"
      ? [`${e.title} · ${e.progress?.label || "Preparing"}${e.progress?.pct ? ` · ${e.progress.pct}%` : ""}`, "run"]
      : [`${e.title}${e.artist ? " — " + e.artist : ""}`, ""];
    return `<li class="${e.cover ? "has-cover" : ""}">
      ${e.cover ? `<img class="thumb" src="${coverUrl(e.slug)}" alt="">` : ""}
      <span class="who">${esc(e.singer)}</span>
      <span class="what ${cls}">${esc(what)}</span>
      <span class="acts">
        <button class="chip" data-act="up" data-id="${e.id}" aria-label="Move up">↑</button>
        <button class="chip" data-act="down" data-id="${e.id}" aria-label="Move down">↓</button>
        <button class="chip" data-act="del" data-id="${e.id}" aria-label="Remove">✕</button>
      </span></li>`;
  }).join("") + (q.errors || []).slice(-3).map((e) => `<li>
      <span class="who">${esc(e.singer)}</span>
      <span class="what err">${esc(e.title)} · not found</span>
      <span class="acts"><button class="chip" data-act="del" data-id="${e.id}" aria-label="Remove">✕</button></span>
    </li>`).join("");
}

function startCountdown(sec) {
  clearInterval(PA.countTimer); PA.countTimer = 0;
  $("#pa-count").textContent = "";
  if (!sec) return;
  PA.countEnd = Date.now() + sec * 1000;
  const step = () => {
    const left = Math.ceil((PA.countEnd - Date.now()) / 1000);
    $("#pa-count").textContent = left > 0 ? left : "";
    if (left <= 0) { clearInterval(PA.countTimer); PA.countTimer = 0; goNext(); }
  };
  step();
  PA.countTimer = setInterval(step, 250);
}

async function goNext() {
  const next = PA.queue && nextEntry(PA.queue);
  if (!next) return;
  $("#pa-go").disabled = true;
  try {
    await api(`/api/queue/${next.id}/start`, { method: "POST" });
    location.hash = `#/party/sing/${next.id}`;
  } catch (e) { toast(e.message); PA.announced = null; pollParty(); }
  finally { $("#pa-go").disabled = false; }
}

$("#pa-go").addEventListener("click", goNext);
$("#pa-skip").addEventListener("click", async () => {
  const next = PA.queue && nextEntry(PA.queue);
  if (!next) return;
  await api(`/api/queue/${next.id}/finish`, { method: "POST" }).catch(() => {});
  PA.announced = null;
  pollParty();
});
$("#pa-queue").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-act]");
  if (!b) return;
  const id = b.dataset.id;
  try {
    if (b.dataset.act === "del") await api(`/api/queue/${id}?host=true`, { method: "DELETE" });
    else await api(`/api/queue/${id}/move`, { method: "POST", body: { delta: b.dataset.act === "up" ? -1 : 1 } });
  } catch (err) { toast(err.message); }
  pollParty();
});
document.addEventListener("keydown", (e) => {
  if ($("#party").hidden || e.target.matches("input") || $("#invite").open) return;
  if (e.key === "Enter" || e.key === " ") { e.preventDefault(); goNext(); }
  else if (e.key === "Escape") location.hash = "";
});

/* player started from party mode */
async function openPartyEntry(id) {
  let q;
  try { q = await api("/api/queue"); } catch { location.hash = "#/party"; return; }
  const entry = [q.current, ...q.upcoming].find((e) => e && e.id === id);
  if (!entry || !entry.slug) { location.hash = "#/party"; return; }
  await openPlayer(entry.slug, entry);
  main.play().catch(() => { /* autoplay refused: the big ▶ button stays visible */ });
}

async function finishEntry() {
  if (!P.entry || P.finishing) return;
  P.finishing = true;
  await api(`/api/queue/${P.entry.id}/finish`, { method: "POST" }).catch(() => {});
  location.hash = "#/party";
}

/* "Next: …" in the player header */
async function pollNextUp() {
  clearTimeout(P.nextTimer);
  if (!P.entry) return;
  try {
    const q = await api("/api/queue");
    const n = q.upcoming.find((e) => e.status === "ready");
    $("#p-next").textContent = n ? `Next: ${n.singer}` : "";
  } catch { /* ignore */ }
  P.nextTimer = setTimeout(pollNextUp, 5000);
}

route();


/* --- invite: QR code reachable from anywhere --- */

async function openInvite() {
  const dlg = $("#invite");
  $("#invite-qr").hidden = false; $("#invite-qr-err").hidden = true;
  $("#invite-qr").src = `/api/join.svg?${Date.now()}`;
  $("#invite-url").textContent = "";
  try {
    const { url } = await api("/api/join");
    $("#invite-url").textContent = url.replace(/^https?:\/\//, "");
    $("#invite-local").hidden = !/\/\/(127\.|localhost)/.test(url);
  } catch { /* the image is enough */ }
  if (!dlg.open) dlg.showModal();
}
$("#invite-qr").addEventListener("error", () => { $("#invite-qr").hidden = true; $("#invite-qr-err").hidden = false; });
document.addEventListener("click", (e) => {
  if (e.target.closest("[data-invite]")) { e.preventDefault(); openInvite(); }
  else if (e.target.closest("[data-close]") || e.target === $("#invite")) $("#invite").close();
});


/* --- adding a list of songs --- */

const listLines = () => $("#list-text").value.split(/\r?\n/).map((l) => l.trim()).filter((l) => l.length >= 2 && !l.startsWith("#"));
function updateListCount() {
  const n = listLines().length;
  $("#list-count").textContent = n ? `${n} song${n > 1 ? "s" : ""}` : "";
  $("#list-go").disabled = !n;
}
$("#list-text").addEventListener("input", updateListCount);
$("#list-file").addEventListener("change", async (e) => {
  const f = e.target.files[0];
  if (!f) return;
  const txt = await f.text();
  // CSV "Artist;Title" or "Artist,Title": turn it into "Artist - Title".
  const lines = txt.split(/\r?\n/).map((l) => (/^[^;,]+[;,][^;,]+$/.test(l.trim()) && !l.includes(" - ")
    ? l.trim().replace(/\s*[;,]\s*/, " - ") : l.trim())).filter(Boolean);
  $("#list-text").value = ($("#list-text").value.trim() ? $("#list-text").value.trim() + "\n" : "") + lines.join("\n");
  e.target.value = "";
  updateListCount();
});
$("#list-go").addEventListener("click", async () => {
  const queries = listLines();
  if (!queries.length) return;
  $("#list-go").disabled = true;
  try {
    const r = await api("/api/prepare/batch", { method: "POST", body: { queries } });
    const already = r.skipped.length;
    toast(`${r.added} song${r.added > 1 ? "s" : ""} being prepared` +
          (already ? ` · ${already} skipped (already there)` : ""));
    $("#list-text").value = ""; updateListCount();
    $("#add-list").open = false;
    pollJobs();
  } catch (err) { toast(err.message); }
  $("#list-go").disabled = false;
});
updateListCount();
