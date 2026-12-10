"use strict";

// ---------- constants ----------
const MODES = [
  ["random", "Random (shuffle)"],
  ["date", "Release date"],
  ["artist", "Artist (A→Z)"],
  ["album_name", "Album name"],
  ["added", "Date added to playlist"],
  ["duration", "Album length"],
  ["reverse", "Reverse current order"],
  ["original", "Current order, albums grouped"],
  ["fix_internal", "Only fix order inside albums"],
];
const DIRECTIONS = {
  date: ["Oldest first", "Newest first"],
  artist: ["Each artist: oldest album first", "Each artist: newest album first"],
  album_name: ["A → Z", "Z → A"],
  added: ["Added earliest first", "Added latest first"],
  duration: ["Shortest first", "Longest first"],
};
const LOOSE_MODES = [
  ["end", "Block at the end"],
  ["start", "Block at the start"],
  ["interleave", "Interleave between albums"],
  ["units", "Treat each as a 1-track album"],
  ["with_artist", "Right after an album by the same artist"],
  ["move", "Move to a separate “· loose” playlist"],
  ["exclude", "Exclude from the result"],
];
const LOOSE_ORDERS = [["original", "Original order"], ["random", "Random"], ["artist", "By artist"]];

// ---------- state ----------
const S = {
  me: null, playlists: [], search: "", pid: null, playlist: null, snapshot: null,
  opts: freshOptions(), preview: null, tab: "preview", busy: false, previewing: false,
  target: "new", confirmLocal: false, confirmExclude: false, report: null, backups: [],
  missing: null, additions: new Set(), removePositions: new Set(), dupInit: false,
  expanded: new Set(), error: null,
  // album finder
  find: { q: "", results: null, artist: null, groups: ["album"], loading: false, error: null },
  addedAlbums: new Map(),   // album id -> { album, uris }
  pendingAlbums: new Set(), // album ids being fetched
};

function freshOptions() {
  return {
    mode: "random", seed: randSeed(), avoid_same_artist: true, direction: "asc",
    loose_mode: "end", loose_order: "original", interleave_k: 1,
    min_tracks: 3, min_pct: 50, overrides: {}, dedupe: false, remove_albums: [],
  };
}
function randSeed() { return Math.floor(Math.random() * 99999) + 1; }

// ---------- icons ----------
// Every icon goes through ic(name). ICONS maps names to inline SVG markup (see icons.js);
// until a set is chosen, these text fallbacks are used.
const ICON_FALLBACK = {
  disc: "◉", shuffle: "⇄", refresh: "↻", download: "↓", external: "↗", ok: "✓", fail: "✕",
  warn: "!", "chevron-right": "›", "chevron-down": "⌄", edit: "✎", back: "←", music: "♪",
  search: "⌕", plus: "+", check: "✓", minus: "−", x: "✕", user: "●", party: "✓",
};
// App logo (app/static/logo.png); falls back to the disc icon if the file isn't there.
function logo(cls = "") {
  return `<img class="logo ${cls}" src="/static/logo.png" alt="" onerror="this.outerHTML=ic('disc','${cls}')">`;
}
function ic(name, cls = "") {
  const svg = (window.ICONS || {})[name];
  return `<span class="ic ${cls}" aria-hidden="true">${svg || ICON_FALLBACK[name] || ""}</span>`;
}

// ---------- helpers ----------
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const year = (d) => (d || "").slice(0, 4) || "—";
function dur(ms) {
  const s = Math.round(ms / 1000), h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}` : `${m}:${String(r).padStart(2, "0")}`;
}
function longDur(ms) {
  const m = Math.round(ms / 60000);
  return m >= 60 ? `${Math.floor(m / 60)} h ${m % 60} min` : `${m} min`;
}
function toast(msg, bad = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast" + (bad ? " bad" : "");
  clearTimeout(toast.t);
  toast.t = setTimeout(() => t.classList.add("hidden"), 5000);
}

async function api(path, body, method) {
  const r = await fetch(path, {
    method: method || (body === undefined ? "GET" : "POST"),
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    const err = new Error(data.detail || `HTTP ${r.status}`);
    err.code = data.code; err.status = r.status;
    if (r.status === 401 && data.code === "auth") { S.me = { configured: true, authenticated: false }; render(); }
    throw err;
  }
  return data;
}

function requestOptions() {
  return {
    ...S.opts,
    remove_positions: [...S.removePositions],
    additions: [...S.additions],
  };
}

// ---------- data flow ----------
async function boot() {
  const params = new URLSearchParams(location.search);
  if (params.get("error")) { toast("Spotify login failed: " + params.get("error"), true); history.replaceState(null, "", "/"); }
  S.me = await api("/api/me");
  if (S.me.authenticated) await loadPlaylists();
  const pid = location.hash.slice(1);
  if (S.me.authenticated && pid) return openPlaylist(pid);
  render();
}

async function loadPlaylists() {
  S.busy = true; render();
  try { S.playlists = await api("/api/playlists"); }
  catch (e) { toast(e.message, true); }
  S.busy = false;
}

async function openPlaylist(pid, keepOptions = false) {
  const keep = keepOptions ? { opts: S.opts, target: S.target, tab: S.tab } : {};
  Object.assign(S, {
    pid, playlist: null, preview: null, report: null, missing: null, additions: new Set(),
    removePositions: new Set(), dupInit: false, expanded: new Set(), target: "new",
    confirmLocal: false, confirmExclude: false, error: null, opts: freshOptions(), tab: "preview",
    addedAlbums: new Map(), pendingAlbums: new Set(),
  }, keep);
  location.hash = pid;
  S.busy = true; render();
  try {
    const p = await api(`/api/playlists/${pid}/load`, {});
    S.playlist = p; S.snapshot = p.snapshot_id; S.backups = p.backups;
    await refreshPreview();
  } catch (e) {
    S.error = e.message;
  }
  S.busy = false; render();
}

let previewSeq = 0, previewTimer = null;
function schedulePreview() {
  clearTimeout(previewTimer);
  previewTimer = setTimeout(refreshPreview, 200);
}
async function refreshPreview() {
  const my = ++previewSeq;
  S.previewing = true; renderStatus();
  try {
    const p = await api(`/api/playlists/${S.pid}/preview`, requestOptions());
    if (my !== previewSeq) return;
    if (!S.dupInit) {   // by default, remove every duplicate except the first of each group
      p.duplicates.forEach((d) => d.positions.slice(1).forEach((x) => S.removePositions.add(x)));
      S.dupInit = true;
    }
    S.preview = p; S.snapshot = p.snapshot_id; S.playlist = { ...S.playlist, ...p.playlist };
  } catch (e) {
    if (my === previewSeq) toast(e.message, true);
  }
  if (my === previewSeq) { S.previewing = false; render(); }
}

async function findMissing() {
  S.busy = true; render();
  try {
    S.missing = await api(`/api/playlists/${S.pid}/missing`, requestOptions());
    if (!S.missing.length) toast("No album-classified group is missing tracks.");
    S.tab = "analysis";
  } catch (e) { toast(e.message, true); }
  S.busy = false; render();
}

async function applyNow() {
  if (S.target === "overwrite" && !confirm(`Overwrite “${S.playlist.name}”? A backup is saved first.`)) return;
  S.busy = true; render();
  try {
    S.report = await api(`/api/playlists/${S.pid}/apply`, {
      options: requestOptions(), target: S.target, snapshot_id: S.snapshot,
      confirm_local_loss: S.confirmLocal, confirm_exclude: S.confirmExclude,
    });
    S.report.title = "Result";
    await afterWrite();
  } catch (e) {
    if (e.code === "changed") { toast(e.message, true); await refreshPreview(); }
    else toast(e.message, true);
  }
  S.busy = false; render();
}

async function retry() {
  S.busy = true; render();
  try { S.report = { ...(await api(`/api/playlists/${S.pid}/retry`, {})), title: "Retry result" }; await afterWrite(); }
  catch (e) { toast(e.message, true); }
  S.busy = false; render();
}

async function restore(file) {
  if (!confirm(`Restore “${S.playlist.name}” from backup ${file}? The current state is backed up first.`)) return;
  S.busy = true; render();
  try {
    S.report = { ...(await api(`/api/playlists/${S.pid}/restore`, { file })), title: "Restore result" };
    await afterWrite();
  } catch (e) { toast(e.message, true); }
  S.busy = false; render();
}

async function afterWrite() {
  S.backups = await api(`/api/playlists/${S.pid}/backups`);
  S.dupInit = false; S.removePositions = new Set(); S.additions = new Set(); S.missing = null;
  S.addedAlbums = new Map(); S.opts.remove_albums = [];
  await refreshPreview();
}

function exportResult(kind) {
  const p = S.preview; if (!p) return;
  const groups = Object.fromEntries(p.groups.map((g) => [g.id, g]));
  const rows = [];
  p.blocks.forEach((b) => b.tracks.forEach((t) => rows.push({
    position: rows.length + 1, block: b.kind, album: t.album_name, album_artist: (groups[t.album_id] || {}).artist || "",
    artist: t.artists.join(", "), track: t.name, disc: t.disc, number: t.number,
    duration: dur(t.duration_ms), release_date: t.release_date, uri: t.uri,
  })));
  let blob, name = `${S.playlist.name} · ${p.mode_label}`.replace(/[\/\\:*?"<>|]/g, "_");
  if (kind === "csv") {
    const cols = Object.keys(rows[0] || { position: 0 });
    const q = (v) => `"${String(v).replace(/"/g, '""')}"`;
    blob = new Blob(["﻿" + [cols.join(","), ...rows.map((r) => cols.map((c) => q(r[c])).join(","))].join("\n")], { type: "text/csv" });
    name += ".csv";
  } else {
    blob = new Blob([JSON.stringify({ playlist: S.playlist.name, options: p.options, tracks: rows,
      moved: p.moved.map((t) => t.uri), excluded: p.excluded.map((t) => ({ uri: t.uri, reason: t.reason })) }, null, 2)],
      { type: "application/json" });
    name += ".json";
  }
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob); a.download = name; a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

// ---------- rendering ----------
function render() {
  const root = $("#app");
  if (!S.me) return;
  const a = document.activeElement, focusId = a && a.id, sel = focusId && a.selectionStart;
  if (!S.me.configured) root.innerHTML = viewSetup();
  else if (!S.me.authenticated) root.innerHTML = viewLogin();
  else if (S.pid) root.innerHTML = viewPlaylist();
  else root.innerHTML = viewList();
  if (focusId && $("#" + focusId)) {
    const el = $("#" + focusId); el.focus();
    if (sel != null && el.setSelectionRange) el.setSelectionRange(sel, sel);
  }
}
function renderStatus() {
  const el = $("#status");
  if (el) el.innerHTML = S.previewing ? `<span class="spin"></span> updating…` : "";
}

function topbar(extra = "") {
  return `<header class="topbar">
    <div class="brand" data-act="home">${logo()} Album Shuffler</div>
    <div class="spacer"></div>${extra}
    ${S.me?.user ? `<span class="muted small">${esc(S.me.user.name)}</span>
      <button class="ghost small" data-act="logout">Log out</button>` : ""}
  </header>`;
}

function viewSetup() {
  return `${topbar()}<main class="narrow card">
    <h1>Setup needed</h1>
    <p><code>SPOTIFY_CLIENT_ID</code> is not set. Copy <code>.env.example</code> to <code>.env</code>,
    put in the Client ID of your app from developer.spotify.com (redirect URI
    <code>http://127.0.0.1:8888/callback</code>) and restart. Details are in the README.</p></main>`;
}

function viewLogin() {
  return `${topbar()}<main class="narrow center hero">
    <div class="disc">${logo("big")}</div>
    <h1>Shuffle playlists by album</h1>
    <p class="muted">Reorder albums without breaking the track order inside each one.</p>
    <a class="btn primary big" href="/login">Connect with Spotify</a></main>`;
}

function viewList() {
  const q = S.search.toLowerCase();
  const items = S.playlists.filter((p) => p.name.toLowerCase().includes(q));
  return `${topbar(`<button class="ghost small" data-act="reload-list">${ic("refresh")} Refresh</button>`)}
  <main>
    <div class="listhead"><h1>Your playlists</h1>
      <input id="search" class="search" placeholder="Search by name…" value="${esc(S.search)}" data-input="search"></div>
    ${S.busy ? `<p class="muted"><span class="spin"></span> Loading playlists…</p>` : ""}
    <div class="grid">${items.map(cardPlaylist).join("") || (S.busy ? "" : `<p class="muted">No playlists match.</p>`)}</div>
  </main>`;
}

function cardPlaylist(p) {
  const disabled = !p.readable;
  const note = disabled ? "Not yours: Spotify doesn't share its tracks" : !p.editable ? "Not yours: you can only create a reordered copy" : "";
  return `<div class="pl ${disabled ? "disabled" : ""}" ${disabled ? "" : `data-act="open" data-id="${p.id}"`} title="${esc(note)}">
    ${p.image ? `<img src="${esc(p.image)}" alt="" loading="lazy">` : `<div class="noimg">${ic("music")}</div>`}
    <div class="pl-name">${esc(p.name)}</div>
    <div class="muted small">${p.total ?? "?"} tracks · ${esc(p.owner)}</div>
    ${note ? `<div class="note small">${esc(note)}</div>` : ""}
  </div>`;
}

function viewPlaylist() {
  const p = S.playlist;
  if (S.error) return `${topbar()}<main class="narrow card"><p class="bad">${esc(S.error)}</p>
    <button data-act="home">${ic("back")} Back to playlists</button></main>`;
  if (!p || !S.preview) return `${topbar()}<main class="center"><p class="muted"><span class="spin"></span> Reading playlist from Spotify…</p></main>`;
  return `${topbar()}
  <main class="pv">
    <section class="plhead">
      <button class="ghost" data-act="home" title="Back">${ic("back")}</button>
      ${p.image ? `<img src="${esc(p.image)}" alt="">` : ""}
      <div><h1>${esc(p.name)}</h1>
        <div class="muted small">${p.total} items · by ${esc(p.owner)} · ${p.public ? "public" : "private"}
          ${p.url ? ` · <a href="${esc(p.url)}" target="_blank" rel="noopener">open in Spotify ${ic("external")}</a>` : ""}
          ${!p.editable ? ` · <span class="note">not yours: copy only</span>` : ""}</div></div>
      <div class="spacer"></div>
      <span id="status" class="muted small"></span>
      <button class="ghost small" data-act="reload" title="Read the playlist again from Spotify">${ic("refresh")} Re-analyze</button>
    </section>
    <div class="cols">
      <aside class="options">${viewOptions()}</aside>
      <section class="main">
        <nav class="tabs">${[["preview", "Preview"], ["analysis", `Analysis${S.preview.warnings.length ? ` <span class="badge">${S.preview.warnings.length}</span>` : ""}`], ["find", `${ic("search")} Add albums${S.addedAlbums.size || S.opts.remove_albums.length ? ` <span class="badge ok">${S.addedAlbums.size ? "+" + S.addedAlbums.size : ""}${S.addedAlbums.size && S.opts.remove_albums.length ? " " : ""}${S.opts.remove_albums.length ? "−" + S.opts.remove_albums.length : ""}</span>` : ""}`], ["stats", "Stats"]]
          .map(([k, l]) => `<button class="${S.tab === k ? "on" : ""}" data-act="tab" data-id="${k}">${l}</button>`).join("")}</nav>
        ${S.tab === "preview" ? viewPreview() : S.tab === "analysis" ? viewAnalysis() : S.tab === "find" ? viewFind() : viewStats()}
      </section>
    </div>
  </main>
  ${S.report ? viewReport() : ""}
  ${S.busy ? `<div class="veil"><div class="card"><span class="spin"></span> Working…</div></div>` : ""}`;
}

function sel(key, options, value) {
  return `<select data-opt="${key}">${options.map(([v, l]) => `<option value="${v}" ${String(v) === String(value) ? "selected" : ""}>${esc(l)}</option>`).join("")}</select>`;
}

function viewOptions() {
  const o = S.opts, p = S.preview, fix = o.mode === "fix_internal";
  const dirs = DIRECTIONS[o.mode];
  const locals = p.warnings.find((w) => w.type === "local");
  const nDup = p.duplicates.reduce((n, d) => n + d.positions.length - 1, 0);
  const newName = `${S.playlist.name} · ${p.mode_label}`;
  const looseOrder = ["end", "start", "interleave", "with_artist", "move"].includes(o.loose_mode);
  return `
  <h3>1 · Album order</h3>
  ${sel("mode", MODES, o.mode)}
  ${dirs ? `<div class="seg">${dirs.map((l, i) => { const v = i ? "desc" : "asc"; return `<button class="${o.direction === v ? "on" : ""}" data-act="dir" data-id="${v}">${l}</button>`; }).join("")}</div>` : ""}
  ${o.mode === "random" ? `
    <div class="row"><label class="small muted">Seed</label>
      <input type="number" min="1" value="${o.seed}" data-opt="seed" class="seed">
      <button data-act="reshuffle">${ic("shuffle")} Reshuffle</button></div>
    <label class="check"><input type="checkbox" data-opt="avoid_same_artist" ${o.avoid_same_artist ? "checked" : ""}> Avoid the same artist twice in a row</label>` : ""}
  ${fix ? `<p class="hint">Albums stay where they first appear and loose tracks stay in place; only the order inside each album is fixed.</p>` : ""}

  <h3>2 · Loose tracks</h3>
  <p class="hint">Loose = groups with &lt; <input type="number" min="1" class="tiny" value="${o.min_tracks}" data-opt="min_tracks"> tracks,
    or &lt; <input type="number" min="0" max="100" class="tiny" value="${o.min_pct}" data-opt="min_pct">% of the album, or singles.
    Override per album in the Analysis tab.</p>
  <fieldset ${fix ? "disabled" : ""}>
    ${sel("loose_mode", LOOSE_MODES, o.loose_mode)}
    ${looseOrder ? `<div class="row"><label class="small muted">Order</label>${sel("loose_order", LOOSE_ORDERS, o.loose_order)}</div>` : ""}
    ${o.loose_mode === "interleave" ? `<div class="row"><label class="small muted">Tracks between albums</label>
      <input type="number" min="1" class="tiny" value="${o.interleave_k}" data-opt="interleave_k"></div>` : ""}
  </fieldset>

  <h3>3 · Extras</h3>
  <label class="check"><input type="checkbox" data-opt="dedupe" ${o.dedupe ? "checked" : ""} ${nDup ? "" : "disabled"}>
    Remove duplicates ${nDup ? `<span class="muted">(${S.removePositions.size} selected · <a href="#" data-act="tab" data-id="analysis">review</a>)</span>` : `<span class="muted">(none found)</span>`}</label>
  <div class="row"><button class="small" data-act="missing">Find missing tracks of incomplete albums</button></div>
  ${S.additions.size || S.opts.remove_albums.length ? `<p class="hint ok">${[
    S.additions.size ? `+${S.additions.size} track(s) added` : "",
    S.opts.remove_albums.length ? `−${S.opts.remove_albums.length} album(s) removed` : ""].filter(Boolean).join(" · ")}
    · <a href="#" data-act="tab" data-id="find">manage</a></p>` : ""}
  <div class="row"><button class="small ghost" data-act="export" data-id="csv">${ic("download")} CSV</button>
    <button class="small ghost" data-act="export" data-id="json">${ic("download")} JSON</button></div>

  <h3>4 · Apply</h3>
  <label class="radio"><input type="radio" name="target" value="new" data-act="target" ${S.target === "new" ? "checked" : ""}>
    Create a new playlist <span class="muted small">“${esc(newName)}”</span></label>
  <label class="radio ${S.playlist.editable ? "" : "disabled"}"><input type="radio" name="target" value="overwrite" data-act="target"
    ${S.target === "overwrite" ? "checked" : ""} ${S.playlist.editable ? "" : "disabled"}>
    Overwrite the original <span class="muted small">(backup first)</span></label>
  ${o.loose_mode === "move" && !fix ? `<p class="hint">Loose tracks go to a new playlist “${esc(S.playlist.name)} · loose”.</p>` : ""}
  ${locals ? `<p class="hint warn">${ic("warn")} ${locals.positions.length} local file(s) can't be re-added by the API.
    ${S.target === "overwrite" ? "" : "They won't be in the new playlist."}</p>` : ""}
  ${locals && S.target === "overwrite" ? `<label class="check warn"><input type="checkbox" data-act="confirm-local" ${S.confirmLocal ? "checked" : ""}>
    I understand the local files will be lost from this playlist</label>` : ""}
  ${o.loose_mode === "exclude" && !fix && S.target === "overwrite" ? `<label class="check warn"><input type="checkbox" data-act="confirm-exclude" ${S.confirmExclude ? "checked" : ""}>
    I understand ${p.excluded.filter((e) => e.reason === "loose excluded").length} loose track(s) will be removed</label>` : ""}
  <button class="primary wide" data-act="apply" ${S.busy ? "disabled" : ""}>${S.target === "overwrite" ? "Overwrite playlist" : "Create playlist"}</button>

  ${S.backups.length ? `<h3>Backups</h3><ul class="backups">${S.backups.map((b) => `<li>
    <span class="small">${esc(b.created_at)} · ${b.count} tracks${b.note ? ` · <span class="muted">${esc(b.note)}</span>` : ""}</span>
    <button class="small ghost" data-act="restore" data-id="${esc(b.file)}">Restore</button></li>`).join("")}</ul>` : ""}`;
}

function summaryLine() {
  const p = S.preview, s = p.stats;
  const parts = [`<b>${s.tracks}</b> tracks`, longDur(s.duration_ms), `<b>${s.albums}</b> albums`, `<b>${s.loose}</b> loose`];
  if (p.moved.length) parts.push(`<b>${p.moved.length}</b> moved`);
  if (p.excluded.length) parts.push(`<b>${p.excluded.length}</b> left out`);
  return `<div class="summary">${parts.join(" · ")}
    <div class="spacer"></div><button class="small ghost" data-act="expand-all">${S.expanded.size ? "Collapse all" : "Expand all"}</button></div>`;
}

function viewPreview() {
  const p = S.preview;
  const groups = Object.fromEntries(p.groups.map((g) => [g.id, g]));
  let n = 0;
  const html = p.blocks.map((b) => {
    if (b.kind === "album") {
      const g = groups[b.group], open = S.expanded.has(g.id), start = n + 1;
      n += b.tracks.length;
      return `<div class="block album">
        <div class="bhead" data-act="expand" data-id="${esc(g.id)}">
          ${g.image ? `<img src="${esc(g.image)}" alt="" loading="lazy">` : `<div class="noimg sm">${ic("music")}</div>`}
          <div class="grow"><div class="bt">${esc(g.name)}</div>
            <div class="muted small">${esc(g.artist)} · ${year(g.release_date)} · ${g.count}/${g.total_tracks || "?"} tracks · ${dur(g.duration_ms)}</div></div>
          <span class="muted small">#${start}–${n}</span><span class="chev">${ic(open ? "chevron-down" : "chevron-right")}</span></div>
        ${open ? `<ol class="tracks" start="${start}">${b.tracks.map(trackRow).join("")}</ol>` : ""}</div>`;
    }
    const start = n + 1; n += b.tracks.length;
    return `<div class="block loose"><ol class="tracks" start="${start}">${b.tracks.map((t) => trackRow(t, true)).join("")}</ol></div>`;
  });
  return `${summaryLine()}
    <div class="blocks">${html.join("") || `<p class="muted">The result is empty.</p>`}</div>
    ${p.moved.length ? `<h3>Moved to “${esc(S.playlist.name)} · loose” (${p.moved.length})</h3>
      <ol class="tracks loosebox">${p.moved.map((t) => trackRow(t, true)).join("")}</ol>` : ""}
    ${p.excluded.length ? `<h3>Not in the result (${p.excluded.length})</h3>
      <ul class="tracks loosebox">${p.excluded.map((t) => `<li><span class="tag">${esc(t.reason)}</span> ${esc(t.name || "(unavailable)")}
        <span class="muted">${esc(t.artist)}</span></li>`).join("")}</ul>` : ""}`;
}

function trackRow(t, loose = false) {
  return `<li class="${t.pos >= 1000000 ? "added" : ""}">${loose && t.image ? `<img src="${esc(t.image)}" alt="" loading="lazy" class="mini">` : ""}
    <span class="tn">${esc(t.name)}</span> <span class="muted">${esc(t.artists.join(", "))}</span>
    ${loose ? `<span class="muted small">· ${esc(t.album_name)}</span>` : `<span class="muted small">${t.disc > 1 || t.number ? `${t.disc}-${t.number}` : ""}</span>`}
    ${t.kind === "episode" ? `<span class="tag">episode</span>` : ""}${t.pos >= 1000000 ? `<span class="tag ok">added</span>` : ""}
    <span class="dur muted small">${dur(t.duration_ms)}</span></li>`;
}

function viewAnalysis() {
  const p = S.preview;
  const albums = p.groups.filter((g) => g.album_type !== "episode");
  const hasOverrides = Object.keys(S.opts.overrides).length;
  return `
    <h3>Warnings</h3>
    ${p.warnings.length ? `<ul class="warns">${p.warnings.map((w) => `<li class="w-${w.type}">${esc(w.message)}</li>`).join("")}</ul>` : `<p class="muted">No warnings.</p>`}

    <h3>Detected groups (${albums.length}) ${hasOverrides ? `<button class="small ghost" data-act="reset-overrides">Reset manual changes</button>` : ""}</h3>
    <table class="groups"><thead><tr><th></th><th>Album</th><th>Artist</th><th>Date</th><th>Tracks</th><th>As</th></tr></thead><tbody>
    ${albums.map((g) => `<tr class="${g.loose ? "is-loose" : ""}">
      <td>${g.image ? `<img src="${esc(g.image)}" alt="" loading="lazy" class="mini">` : ""}</td>
      <td>${esc(g.name)}${g.album_type === "single" ? ` <span class="tag">single</span>` : ""}</td>
      <td>${esc(g.artist)}</td><td class="nowrap">${esc(g.release_date)}</td>
      <td class="nowrap">${g.count}/${g.total_tracks || "?"}</td>
      <td class="nowrap"><button class="small ${g.loose ? "ghost" : "on"}" data-act="toggle-group" data-id="${esc(g.id)}"
        title="${esc(g.reason)} — click to switch">${g.loose ? "loose" : "album"}${g.overridden ? " " + ic("edit") : ""}</button></td></tr>`).join("")}
    </tbody></table>

    <h3>Duplicates (${p.duplicates.length} groups)</h3>
    ${p.duplicates.length ? `<p class="hint">Checked items are removed when “Remove duplicates” is on${S.opts.dedupe ? "" : " (currently off)"}.</p>
    <div class="dups">${p.duplicates.map((d) => `<div class="dup"><div class="small muted">${d.kind === "uri" ? "Same track" : "Same name + artist, length within 2 s"}</div>
      ${d.tracks.map((t) => `<label class="check"><input type="checkbox" data-act="dup" data-id="${t.pos}" ${S.removePositions.has(t.pos) ? "checked" : ""}>
        #${t.pos + 1} ${esc(t.name)} <span class="muted">${esc(t.artist)} · ${esc(t.album_name)} · ${dur(t.duration_ms)}</span></label>`).join("")}</div>`).join("")}</div>`
      : `<p class="muted">None found.</p>`}

    <h3>Missing tracks of incomplete albums</h3>
    ${S.missing === null ? `<p class="hint">Use “Find missing tracks” in the options panel to look them up.</p>`
      : !S.missing.length ? `<p class="muted">Nothing missing.</p>`
      : S.missing.map((m) => `<div class="dup"><div class="row"><b>${esc(m.album.name)}</b>
          <span class="muted small">${esc(m.album.artist)} · ${m.album.count}/${m.album.total_tracks}</span>
          <div class="spacer"></div><button class="small ghost" data-act="add-all" data-id="${esc(m.album.id)}">toggle all</button></div>
        ${m.tracks.map((t) => `<label class="check"><input type="checkbox" data-act="add" data-id="${esc(t.uri)}" ${S.additions.has(t.uri) ? "checked" : ""}>
          ${t.disc}-${t.number} ${esc(t.name)} <span class="muted">${dur(t.duration_ms)}</span></label>`).join("")}</div>`).join("")}`;
}

// ---------- album finder ----------
function viewFind() {
  const f = S.find;
  const head = `<form class="findbar" data-act="find-submit">
      ${ic("search")}<input id="albumq" class="grow" placeholder="Search albums or artists, e.g. Pink Floyd" value="${esc(f.q)}" data-input="albumq" autocomplete="off">
    </form>`;
  let body;
  if (f.artist) {
    body = `<div class="row"><button class="small ghost" data-act="find-back">${ic("back")} Results</button>
      <b>${esc(f.artist.name)}</b><div class="spacer"></div>
      ${[["album", "Albums"], ["single", "Singles & EPs"], ["compilation", "Compilations"]].map(([g, l]) =>
        `<label class="check inline"><input type="checkbox" data-act="find-group" value="${g}" ${f.groups.includes(g) ? "checked" : ""}> ${l}</label>`).join("")}</div>
      ${f.loading ? spinnerLine("Loading discography…") : albumList(f.artist.albums)}`;
  } else if (f.error) {
    body = `<p class="hint warn">${ic("warn")} Search failed: ${esc(f.error)}</p>`;
  } else if (f.loading && !f.results) {
    body = spinnerLine("Searching…");
  } else if (f.results) {
    const r = f.results;
    body = `${r.artists.length ? `<div class="chips">${r.artists.map((a) => `<button class="chip" data-act="artist" data-id="${esc(a.id)}" data-name="${esc(a.name)}">
        ${a.image ? `<img src="${esc(a.image)}" alt="">` : ic("user")} ${esc(a.name)} <span class="muted small">all albums ${ic("chevron-right")}</span></button>`).join("")}</div>` : ""}
      ${albumList(r.albums)}
      ${r.next_offset != null ? `<div class="row center"><button class="small" data-act="find-more" ${f.loading ? "disabled" : ""}>Load more</button></div>` : ""}`;
  } else {
    body = `<p class="hint">Find albums to add to “${esc(S.playlist.name)}”, or remove the ones already in it.
      Every album is added or removed as a whole, in one click. Nothing is written to Spotify until you apply.</p>`;
  }
  const added = [...S.addedAlbums.values()];
  return `${head}
    ${added.length ? `<div class="addedbar">${added.map(({ album: a }) => `<span class="pill">${esc(a.name)}
      <button class="x" data-act="album-toggle" data-id="${esc(a.id)}" title="Undo">${ic("x")}</button></span>`).join("")}</div>` : ""}
    ${body}`;
}

function spinnerLine(t) { return `<p class="muted"><span class="spin"></span> ${t}</p>`; }

function albumList(albums) {
  if (!albums.length) return `<p class="muted">No albums found.</p>`;
  return `<div class="alist">${albums.map(albumRow).join("")}</div>`;
}

function albumRow(a) {
  const present = (S.preview.present_albums || {})[a.id];
  const removed = S.opts.remove_albums.includes(a.id);
  const added = S.addedAlbums.get(a.id);
  const busy = S.pendingAlbums.has(a.id);
  let status = "", actions;
  if (busy) actions = `<span class="spin"></span>`;
  else if (present && removed) {
    status = `<span class="tag bad">will be removed</span>`;
    actions = `<button class="small" data-act="album-remove" data-id="${esc(a.id)}">Undo</button>`;
  } else if (present) {
    const missing = (present.total || a.total_tracks) - present.count;
    status = `<span class="tag">in playlist ${present.count}/${present.total || a.total_tracks}</span>${added ? ` <span class="tag ok">+${added.uris.length}</span>` : ""}`;
    actions = `${missing > 0 ? `<button class="small ${added ? "on" : ""}" data-act="album-toggle" data-id="${esc(a.id)}">${added ? `${ic("check")} Completed` : `${ic("plus")} Complete`}</button>` : ""}
      <button class="small danger" data-act="album-remove" data-id="${esc(a.id)}">${ic("minus")} Remove</button>`;
  } else {
    actions = `<button class="small ${added ? "on" : "primary"}" data-act="album-toggle" data-id="${esc(a.id)}">${added ? `${ic("check")} Added` : `${ic("plus")} Add`}</button>`;
  }
  return `<div class="arow ${added ? "is-added" : ""} ${removed ? "is-removed" : ""}">
    ${a.image ? `<img src="${esc(a.image)}" alt="" loading="lazy">` : `<div class="noimg sm">${ic("music")}</div>`}
    <div class="grow"><div class="bt">${esc(a.name)}</div>
      <div class="muted small">${esc(a.artists.join(", "))} · ${year(a.release_date)} · ${a.total_tracks} tracks
        ${a.album_type !== "album" ? ` · <span class="tag">${esc(a.album_type)}</span>` : ""} ${status}</div></div>
    <div class="aact">${actions}</div></div>`;
}

let findTimer = null;
function scheduleFind() { clearTimeout(findTimer); findTimer = setTimeout(() => runFind(0), 400); }
async function runFind(offset) {
  const f = S.find, q = f.q.trim();
  f.artist = null;
  if (!q) { f.results = null; return render(); }
  f.loading = true; f.error = null; render();
  try {
    const r = await api(`/api/search?q=${encodeURIComponent(q)}&offset=${offset}`);
    if (q !== f.q.trim()) return;   // a newer query is running
    f.results = offset && f.results ? { ...r, artists: f.results.artists, albums: [...f.results.albums, ...r.albums] } : r;
  } catch (e) {
    if (q !== f.q.trim()) return;
    f.results = null;
    f.error = e.status === 404 ? "The server is outdated (search route not found). Restart the app." : e.message;
  }
  f.loading = false; render();
}
async function openArtist(id, name) {
  const f = S.find;
  f.artist = { id, name, albums: [] }; f.loading = true; render();
  try { f.artist.albums = await api(`/api/artists/${id}/albums?groups=${f.groups.join(",")}`); }
  catch (e) { toast(e.message, true); }
  f.loading = false; render();
}
function findAlbum(id) {
  const lists = [S.find.artist?.albums || [], S.find.results?.albums || [], [...S.addedAlbums.values()].map((x) => x.album)];
  for (const l of lists) { const a = l.find((x) => x.id === id); if (a) return a; }
}
async function toggleAlbum(id) {
  const cur = S.addedAlbums.get(id);
  if (cur) {
    cur.uris.forEach((u) => S.additions.delete(u));
    S.addedAlbums.delete(id);
    return changed();
  }
  S.pendingAlbums.add(id); render();
  try {
    const r = await api(`/api/playlists/${S.pid}/albums/${id}`, {});
    if (!r.count) toast(`“${r.album.name}” is already complete in this playlist.`);
    else {
      S.addedAlbums.set(id, { album: findAlbum(id) || r.album, uris: r.uris });
      r.uris.forEach((u) => S.additions.add(u));
    }
  } catch (e) { toast(e.message, true); }
  S.pendingAlbums.delete(id);
  changed();
}
function toggleRemoveAlbum(id) {
  const l = S.opts.remove_albums;
  S.opts.remove_albums = l.includes(id) ? l.filter((x) => x !== id) : [...l, id];
  changed();
}

function statsTable(s) {
  return `<table class="kv">
    <tr><td>Tracks</td><td>${s.tracks}</td></tr>
    <tr><td>Total length</td><td>${longDur(s.duration_ms)}</td></tr>
    <tr><td>Albums</td><td>${s.albums}</td></tr>
    <tr><td>Loose tracks</td><td>${s.loose}</td></tr>
    <tr><td>Artists</td><td>${s.artists}</td></tr>
    <tr><td>Years</td><td>${s.year_min ?? "—"} – ${s.year_max ?? "—"}</td></tr></table>`;
}
function viewStats() {
  const p = S.preview, top = p.stats.top_artists;
  const max = top.length ? top[0][1] : 1;
  return `<div class="statcols"><div><h3>Result</h3>${statsTable(p.stats)}</div>
    <div><h3>Original playlist</h3>${statsTable(p.source_stats)}</div></div>
    <h3>Artists with the most albums</h3>
    ${top.length ? `<div class="bars">${top.map(([a, n]) => `<div class="bar"><span class="bl">${esc(a)}</span>
      <span class="bv" style="width:${(n / max) * 100}%"></span><span class="small">${n}</span></div>`).join("")}</div>` : `<p class="muted">No albums.</p>`}`;
}

function viewReport() {
  const r = S.report;
  return `<div class="veil"><div class="card report">
    <h2>${r.ok ? ic("ok", "good") : ic("fail", "bad")} ${esc(r.title)}</h2>
    ${r.targets.map((t) => `<div class="rtarget"><div class="row"><b>${esc(t.name)}</b>
        <span class="muted small">${t.count} tracks${t.created ? " · new playlist" : ""}</span><div class="spacer"></div>
        ${t.url ? `<a href="${esc(t.url)}" target="_blank" rel="noopener">open in Spotify ${ic("external")}</a>` : ""}</div>
      <ul class="checks">${t.checks.map((c) => `<li>${c.ok ? ic("ok", "good") : ic("fail", "bad")} ${esc(c.name)}
        ${!c.ok && c.detail ? `<pre>${esc(c.detail)}</pre>` : ""}</li>`).join("")}</ul></div>`).join("")}
    ${r.backup ? `<p class="small muted">Backup saved: <code>backups/${esc(r.backup)}</code></p>` : ""}
    ${r.skipped_local ? `<p class="small warn">${r.skipped_local} local file(s) in the backup couldn't be restored (the API can't add them).</p>` : ""}
    <div class="row end">
      ${!r.ok && r.title !== "Restore result" ? `<button data-act="retry">Retry write</button>` : ""}
      ${!r.ok && r.backup ? `<button data-act="restore" data-id="${esc(r.backup)}">Restore backup</button>` : ""}
      <button class="primary" data-act="close-report">Close</button></div>
  </div></div>`;
}

// ---------- events ----------
document.addEventListener("click", (e) => {
  const el = e.target.closest("[data-act]");
  if (!el || el.tagName === "INPUT") return;
  const id = el.dataset.id;
  switch (el.dataset.act) {
    case "home": e.preventDefault(); S.pid = null; S.error = null; location.hash = ""; render(); break;
    case "logout": api("/api/logout", {}).then(() => { S.me = { configured: true, authenticated: false }; S.pid = null; render(); }); break;
    case "reload-list": loadPlaylists().then(render); break;
    case "open": openPlaylist(id); break;
    case "reload": openPlaylist(S.pid, true); break;
    case "tab": e.preventDefault(); S.tab = id; render(); break;
    case "dir": S.opts.direction = id; changed(); break;
    case "reshuffle": S.opts.seed = randSeed(); changed(); break;
    case "expand": S.expanded.has(id) ? S.expanded.delete(id) : S.expanded.add(id); render(); break;
    case "expand-all":
      if (S.expanded.size) S.expanded.clear(); else S.preview.blocks.forEach((b) => b.group && S.expanded.add(b.group));
      render(); break;
    case "toggle-group": {
      const g = S.preview.groups.find((x) => x.id === id);
      S.opts.overrides[id] = g.loose ? "album" : "loose";
      changed(); break;
    }
    case "reset-overrides": S.opts.overrides = {}; changed(); break;
    case "add-all": {
      const m = S.missing.find((x) => x.album.id === id);
      const all = m.tracks.every((t) => S.additions.has(t.uri));
      m.tracks.forEach((t) => all ? S.additions.delete(t.uri) : S.additions.add(t.uri));
      changed(); break;
    }
    case "missing": findMissing(); break;
    case "artist": openArtist(id, el.dataset.name); break;
    case "find-back": S.find.artist = null; render(); break;
    case "find-more": runFind(S.find.results.next_offset); break;
    case "album-toggle": toggleAlbum(id); break;
    case "album-remove": toggleRemoveAlbum(id); break;
    case "export": exportResult(id); break;
    case "apply": applyNow(); break;
    case "retry": retry(); break;
    case "restore": restore(id); break;
    case "close-report": S.report = null; render(); break;
  }
});

document.addEventListener("submit", (e) => {
  if (e.target.dataset.act === "find-submit") { e.preventDefault(); clearTimeout(findTimer); runFind(0); }
});

document.addEventListener("change", (e) => {
  const el = e.target;
  if (el.dataset.opt) {
    const k = el.dataset.opt;
    let v = el.type === "checkbox" ? el.checked : el.value;
    if (el.type === "number") { v = Number(v); if (!Number.isFinite(v)) return; }
    S.opts[k] = v;
    if (k === "mode" && !DIRECTIONS[v]) S.opts.direction = "asc";
    return changed();
  }
  switch (el.dataset.act) {
    case "target": S.target = el.value; render(); break;
    case "confirm-local": S.confirmLocal = el.checked; break;
    case "confirm-exclude": S.confirmExclude = el.checked; break;
    case "dup": { const p = Number(el.dataset.id); el.checked ? S.removePositions.add(p) : S.removePositions.delete(p); if (S.opts.dedupe) changed(); else render(); break; }
    case "find-group": {
      const g = S.find.groups.filter((x) => x !== el.value);
      if (el.checked) g.push(el.value);
      S.find.groups = g.length ? g : ["album"];
      openArtist(S.find.artist.id, S.find.artist.name); break;
    }
    case "add": el.checked ? S.additions.add(el.dataset.id) : S.additions.delete(el.dataset.id); changed(); break;
  }
});

document.addEventListener("input", (e) => {
  if (e.target.dataset.input === "albumq") { S.find.q = e.target.value; scheduleFind(); return; }
  if (e.target.dataset.input === "search") {
    S.search = e.target.value;
    const q = S.search.toLowerCase();
    $(".grid").innerHTML = S.playlists.filter((p) => p.name.toLowerCase().includes(q)).map(cardPlaylist).join("")
      || `<p class="muted">No playlists match.</p>`;
  }
});

function changed() { render(); schedulePreview(); }

window.addEventListener("hashchange", () => {
  const pid = location.hash.slice(1);
  if (S.me?.authenticated && pid && pid !== S.pid) openPlaylist(pid);
  if (!pid && S.pid) { S.pid = null; render(); }
});

boot().catch((e) => { $("#app").innerHTML = `<p class="center bad">${esc(e.message)}</p>`; });
