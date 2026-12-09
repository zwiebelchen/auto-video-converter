"use strict";

// ---------------------------------------------------------------- Hilfen
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

async function api(path, opts = {}) {
  const init = { ...opts, headers: { "Content-Type": "application/json" } };
  if (opts.body && typeof opts.body !== "string") init.body = JSON.stringify(opts.body);
  const r = await fetch(path, init);
  const data = r.headers.get("content-type")?.includes("json") ? await r.json() : null;
  if (!r.ok) throw new Error(data?.detail ? (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail)) : r.statusText);
  return data;
}

function toast(msg, isErr = false) {
  const d = document.createElement("div");
  d.textContent = msg;
  if (isErr) d.className = "err";
  $("#toast").appendChild(d);
  setTimeout(() => d.remove(), isErr ? 8000 : 4000);
}
const guard = (fn) => async (...a) => { try { await fn(...a); } catch (e) { toast(e.message, true); } };

function fmtSize(b) {
  if (b == null) return "";
  const u = ["B", "KB", "MB", "GB", "TB"]; let i = 0;
  while (b >= 1024 && i < u.length - 1) { b /= 1024; i++; }
  return `${b.toFixed(i > 1 ? 1 : 0)} ${u[i]}`;
}
function fmtDur(s) {
  if (s == null) return "";
  s = Math.round(s);
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(x).padStart(2, "0")}` : `${m}:${String(x).padStart(2, "0")}`;
}
const fmtTime = (t) => (t ? new Date(t * 1000).toLocaleString("de-DE", { dateStyle: "short", timeStyle: "short" }) : "–");
const STATUS = { queued: "wartet", running: "läuft", done: "fertig", failed: "Fehler", skipped: "übersprungen", cancelled: "abgebrochen" };
const badge = (s) => `<span class="badge ${esc(s)}">${esc(STATUS[s] || s)}</span>`;
const short = (p) => esc(p).replace(/^(.*\/)/, '<span class="muted">$1</span>');

// ---------------------------------------------------------------- Navigation
let current = "overview";
const loaders = {};
function show(view) {
  current = view;
  $$("#nav a").forEach((a) => a.classList.toggle("active", a.dataset.view === view));
  $$(".view").forEach((v) => v.classList.toggle("hidden", v.id !== `view-${view}`));
  location.hash = view;
  loaders[view]?.();
}
$$("#nav a").forEach((a) => a.addEventListener("click", () => show(a.dataset.view)));

// ---------------------------------------------------------------- Profile-Cache
let profiles = [];
async function loadProfiles() {
  profiles = await api("/api/profiles");
  const opts = profiles.map((p) => `<option value="${p.id}">${esc(p.name)}</option>`).join("");
  for (const sel of [$("#enq-profile"), $("#form-job [name=profile_id]")]) {
    const v = sel.value; sel.innerHTML = opts; if (v) sel.value = v;
  }
}

// ---------------------------------------------------------------- Übersicht
loaders.overview = guard(async () => {
  const [s, queue] = await Promise.all([api("/api/status"), api("/api/tasks?status=queued&limit=100")]);
  $("#version").textContent = "v" + s.version;
  const c = s.counts;
  $("#cards").innerHTML = [
    ["läuft", c.running || 0], ["wartet", c.queued || 0], ["fertig", c.done || 0],
    ["Fehler", c.failed || 0], ["übersprungen", c.skipped || 0],
  ].map(([l, n]) => `<div class="card"><div class="n">${n}</div><div class="l">${l}</div></div>`).join("");

  const w = $("#workers");
  if (document.activeElement !== w) { w.value = s.workers; w.max = s.max_workers; }
  $("#btn-pause").textContent = s.paused ? "▶ Fortsetzen" : "⏸ Pausieren";
  $("#btn-pause").dataset.paused = s.paused ? "1" : "";

  $("#running").innerHTML = s.running.length
    ? s.running.map((t) => `<div class="task"><div class="row"><span class="path">${short(t.path)}</span><span class="spacer"></span>
        <span class="muted">${esc(t.profile)} · ${Math.round(t.progress * 100)} % · seit ${fmtDur(Date.now() / 1000 - t.started_at)}</span>
        <button class="link" data-log="${t.id}">Log</button><button class="link danger" data-cancel="${t.id}">Abbrechen</button></div>
        <div class="progress"><div style="width:${(t.progress * 100).toFixed(1)}%"></div></div></div>`).join("")
    : `<p class="muted">${s.paused ? "Pausiert." : "Gerade läuft nichts."}</p>`;

  $("#activities").innerHTML = s.activities.length
    ? `<table class="list"><tbody>${s.activities.map((a) => `<tr><td>${esc(a.label)}</td>
        <td>${a.status === "running" ? '<span class="badge running">läuft</span>' : a.status === "error" ? '<span class="badge failed">Fehler</span>' : '<span class="badge done">fertig</span>'}</td>
        <td>${a.scanned} gefunden, ${a.queued} ${a.kind.startsWith("preview") ? "würden eingereiht" : "eingereiht"}, ${a.skipped} übersprungen ${a.error ? `<span class="error">${esc(a.error)}</span>` : ""}</td>
        <td class="muted">${fmtTime(a.started)}</td></tr>`).join("")}</tbody></table>`
    : "–";

  $("#queue").innerHTML = queue.length
    ? `<table class="list"><tbody>${queue.map((t) => `<tr><td class="path">${short(t.path)}</td><td>${esc(t.profile)}</td>
        <td class="num">${fmtSize(t.size_before)}</td><td class="num"><button class="link danger" data-cancel="${t.id}">Entfernen</button></td></tr>`).join("")}</tbody></table>`
    : '<p class="muted">Leer.</p>';
});

$("#workers").addEventListener("change", guard(async (e) => {
  await api("/api/settings", { method: "PUT", body: { workers: +e.target.value } });
  toast(`Parallele Jobs: ${e.target.value}`);
}));
$("#btn-pause").addEventListener("click", guard(async (e) => {
  await api("/api/settings", { method: "PUT", body: { paused: !e.target.dataset.paused } });
  loaders.overview();
}));
$("#btn-cancel-queued").addEventListener("click", guard(async () => {
  if (!confirm("Alle wartenden Aufgaben abbrechen?")) return;
  const r = await api("/api/tasks/cancel-queued", { method: "POST" });
  toast(`${r.cancelled} abgebrochen`); loaders.overview();
}));

document.addEventListener("click", guard(async (e) => {
  const t = e.target;
  if (t.dataset.cancel) {
    const row = t.closest(".task, tr");
    const name = row?.querySelector(".path")?.textContent || `Task ${t.dataset.cancel}`;
    const running = t.textContent.includes("Abbrechen");
    if (!confirm(`${running ? "Laufende Kodierung abbrechen" : "Aus der Warteschlange entfernen"}?\n\n${name}`)) return;
    await api(`/api/tasks/${t.dataset.cancel}/cancel`, { method: "POST" });
    loaders[current]?.();
  } else if (t.dataset.log) {
    const task = await api(`/api/tasks/${t.dataset.log}`);
    $("#log-title").textContent = task.path;
    $("#log-body").textContent = `Status: ${STATUS[task.status]}\n${task.message || ""}\n${task.output_path ? "Ausgabe: " + task.output_path + "\n" : ""}\n${task.log || "(noch kein Log)"}`;
    $("#dlg-log").showModal();
  } else if (t.dataset.retry) {
    await api(`/api/tasks/${t.dataset.retry}/retry`, { method: "POST" });
    toast("Erneut eingereiht (erzwungen)"); loaders[current]?.();
  }
}));

// ---------------------------------------------------------------- Dateien
let browsePath = "";
let listing = { dirs: [], files: [] };
const selected = new Set();

loaders.files = guard(async () => { await loadProfiles(); await browse(browsePath); });

async function browse(path) {
  listing = await api(`/api/browse?path=${encodeURIComponent(path)}`);
  if (browsePath !== listing.path) selected.clear();
  browsePath = listing.path;
  renderFiles();
}

function renderFiles() {
  const crumbs = ['<a data-go="">Library</a>'];
  if (browsePath && listing.root) {
    crumbs.push(`<a data-go="${esc(listing.root)}">${esc(listing.root)}</a>`);
    let acc = listing.root;
    for (const part of browsePath.slice(listing.root.length).split("/").filter(Boolean)) {
      acc += "/" + part;
      crumbs.push(`<a data-go="${esc(acc)}">${esc(part)}</a>`);
    }
  }
  $("#crumbs").innerHTML = crumbs.join('<span class="sep">/</span>');
  const f = $("#file-filter").value.toLowerCase();
  const match = (n) => !f || n.toLowerCase().includes(f);
  const rows = [];
  if (listing.parent !== null && listing.parent !== undefined && browsePath)
    rows.push(`<tr><td></td><td class="dir" data-go="${esc(listing.parent)}">⬑ ..</td><td colspan="4"></td></tr>`);
  for (const d of listing.dirs.filter((d) => match(d.name)))
    rows.push(`<tr><td>${browsePath ? `<input type="checkbox" data-sel="${esc(d.path)}" ${selected.has(d.path) ? "checked" : ""}>` : ""}</td>
      <td class="dir" data-go="${esc(d.path)}">📁 ${esc(d.name)}</td><td colspan="4"></td></tr>`);
  for (const x of listing.files.filter((x) => match(x.name)))
    rows.push(`<tr><td><input type="checkbox" data-sel="${esc(x.path)}" ${selected.has(x.path) ? "checked" : ""}></td>
      <td class="path">${esc(x.name)}</td><td>${esc(x.vcodec || "")}</td><td>${x.width ? `${x.width}×${x.height}` : ""}</td>
      <td>${fmtDur(x.duration)}</td><td class="num">${fmtSize(x.size)}</td></tr>`);
  if (!rows.length) rows.push('<tr><td colspan="6" class="muted">Keine Videodateien in diesem Ordner.</td></tr>');
  $("#file-table tbody").innerHTML = rows.join("");
  $("#sel-all").checked = false;
  updateSel();
}

function updateSel() {
  $("#sel-count").textContent = selected.size ? `${selected.size} ausgewählt` : (browsePath ? "aktueller Ordner" : "nichts ausgewählt");
}
$("#file-filter").addEventListener("input", renderFiles);
$("#file-table").addEventListener("click", guard(async (e) => {
  const go = e.target.closest("[data-go]");
  if (go && !e.target.matches("input")) return browse(go.dataset.go);
}));
$("#file-table").addEventListener("change", (e) => {
  const p = e.target.dataset.sel;
  if (!p) return;
  e.target.checked ? selected.add(p) : selected.delete(p);
  updateSel();
});
$("#crumbs").addEventListener("click", guard(async (e) => { if (e.target.dataset.go !== undefined) await browse(e.target.dataset.go); }));
$("#sel-all").addEventListener("change", (e) => {
  $$("#file-table [data-sel]").forEach((cb) => { cb.checked = e.target.checked; e.target.checked ? selected.add(cb.dataset.sel) : selected.delete(cb.dataset.sel); });
  updateSel();
});

function selectionPaths() {
  if (selected.size) return [...selected];
  if (browsePath) return [browsePath];
  throw new Error("Bitte einen Ordner öffnen oder Dateien auswählen.");
}

async function pollActivity(id, onUpdate) {
  for (;;) {
    const a = await api(`/api/activities/${id}`);
    onUpdate(a);
    if (a.status !== "running") return a;
    await new Promise((r) => setTimeout(r, 700));
  }
}

$("#btn-preview").addEventListener("click", guard(async () => {
  const act = await api("/api/enqueue", { method: "POST", body: { paths: selectionPaths(), profile_id: +$("#enq-profile").value, force: $("#enq-force").checked, dry_run: true } });
  await pollActivity(act.id, renderPreview);
}));
$("#btn-enqueue").addEventListener("click", guard(async () => {
  const act = await api("/api/enqueue", { method: "POST", body: { paths: selectionPaths(), profile_id: +$("#enq-profile").value, force: $("#enq-force").checked } });
  $("#preview").innerHTML = '<p class="muted">Suche läuft …</p>';
  const a = await pollActivity(act.id, (a) => { $("#preview").innerHTML = `<p class="muted">${a.scanned} gefunden, ${a.queued} eingereiht …</p>`; });
  $("#preview").innerHTML = "";
  if (a.error) throw new Error(a.error);
  toast(`${a.queued} eingereiht, ${a.skipped} übersprungen`);
  selected.clear(); renderFiles();
}));
$("#btn-to-job").addEventListener("click", guard(async () => {
  openJob(null, { paths: selectionPaths(), profile_id: +$("#enq-profile").value });
}));

function renderPreview(a) {
  const reasons = Object.entries(a.reasons || {}).map(([r, n]) => `${n}× ${esc(r)}`).join(", ");
  const items = (a.items || []).slice(0, 500);
  $("#preview").innerHTML = `<p><strong>${a.queued}</strong> würden eingereiht, ${a.skipped} übersprungen
      ${a.status === "running" ? "(sucht noch …)" : ""}${reasons ? `<br><span class="muted small">${reasons}</span>` : ""}</p>
    ${items.length ? `<table class="list"><tbody>${items.map((i) => `<tr><td>${i.action === "queue" ? '<span class="badge queued">neu</span>' : '<span class="badge skipped">überspringen</span>'}</td>
      <td class="path">${short(i.path)}</td><td>${esc(i.vcodec || "")}</td><td class="num">${fmtSize(i.size)}</td><td class="muted">${esc(i.reason)}</td></tr>`).join("")}</tbody></table>` : ""}
    ${(a.items || []).length > 500 ? '<p class="muted">… gekürzt</p>' : ""}`;
}

// ---------------------------------------------------------------- Jobs
let editingJob = null;
loaders.jobs = guard(async () => {
  await loadProfiles();
  const jobs = await api("/api/jobs");
  const pname = (id) => profiles.find((p) => p.id === id)?.name ?? "?";
  $("#job-table tbody").innerHTML = jobs.length ? jobs.map((j) => `<tr>
      <td>${esc(j.name)} ${j.enabled ? "" : '<span class="badge">inaktiv</span>'}</td><td>${esc(pname(j.profile_id))}</td>
      <td class="path small">${j.paths.map(esc).join("<br>")}</td><td>${j.cron ? `<code>${esc(j.cron)}</code>` : '<span class="muted">manuell</span>'}</td>
      <td>${fmtTime(j.next_run)}</td><td>${fmtTime(j.last_run)}<br><span class="muted small">${esc(j.last_result || "")}</span></td>
      <td class="num"><button class="link" data-run="${j.id}">Jetzt starten</button><button class="link" data-prev="${j.id}">Vorschau</button>
        <button class="link" data-edit="${j.id}">Bearbeiten</button><button class="link danger" data-del="${j.id}">Löschen</button></td></tr>`).join("")
    : '<tr><td colspan="7" class="muted">Noch keine Jobs. Tipp: Im Tab „Dateien“ Ordner wählen und „Als Job speichern“.</td></tr>';
  $("#job-table").onclick = guard(async (e) => {
    const d = e.target.dataset;
    const job = jobs.find((j) => j.id === +(d.run || d.prev || d.edit || d.del));
    if (!job) return;
    if (d.run) { await api(`/api/jobs/${job.id}/run`, { method: "POST" }); toast(`Job „${job.name}“ gestartet`); show("overview"); }
    else if (d.prev) {
      const a = await api(`/api/jobs/${job.id}/run?dry_run=true`, { method: "POST" });
      $("#log-title").textContent = `Vorschau: ${job.name}`;
      $("#log-body").textContent = "Suche läuft …";
      $("#dlg-log").showModal();
      await pollActivity(a.id, (a) => {
        $("#log-body").textContent = `${a.queued} würden eingereiht, ${a.skipped} übersprungen${a.status === "running" ? " (sucht noch …)" : ""}\n` +
          Object.entries(a.reasons || {}).map(([r, n]) => `  ${n}× ${r}`).join("\n") + "\n\n" +
          (a.items || []).filter((i) => i.action === "queue").map((i) => i.path).join("\n");
      });
    }
    else if (d.edit) openJob(job);
    else if (d.del && confirm(`Job „${job.name}“ löschen?`)) { await api(`/api/jobs/${job.id}`, { method: "DELETE" }); loaders.jobs(); }
  });
});

async function openJob(job, preset = {}) {
  await loadProfiles();
  editingJob = job;
  const f = $("#form-job");
  const j = job || { name: "", cron: "", enabled: true, ...preset };
  f.name.value = j.name; f.cron.value = j.cron || ""; f.enabled.checked = j.enabled;
  f.paths.value = (j.paths || []).join("\n");
  if (j.profile_id) f.profile_id.value = j.profile_id;
  $("#job-error").textContent = "";
  $("#dlg-job").showModal();
}
$("#btn-new-job").addEventListener("click", () => openJob(null));
$("#btn-save-job").addEventListener("click", guard(async (e) => {
  e.preventDefault();
  const f = $("#form-job");
  const body = { name: f.name.value.trim(), profile_id: +f.profile_id.value, cron: f.cron.value.trim(), enabled: f.enabled.checked,
                 paths: f.paths.value.split("\n").map((s) => s.trim()).filter(Boolean) };
  try {
    await api(editingJob ? `/api/jobs/${editingJob.id}` : "/api/jobs", { method: editingJob ? "PUT" : "POST", body });
  } catch (err) { $("#job-error").textContent = err.message; return; }
  $("#dlg-job").close(); toast("Job gespeichert"); show("jobs");
}));

// ---------------------------------------------------------------- Profile
let editingProfile = null;
// gleiche Regel wie needs_tonemap() im Backend
const tonemaps = (p) => p.video_codec !== "copy" && (p.hdr_to_sdr === "always" ||
  (p.hdr_to_sdr === "auto" && (p.video_codec === "h264" || ["vaapi", "qsv"].includes(p.hw))));
const SRC = { keep: "behalten", move: "→ Archiv", delete: "löschen" };
loaders.profiles = guard(async () => {
  await loadProfiles();
  $("#profile-table tbody").innerHTML = profiles.map((p) => `<tr>
    <td>${esc(p.name)}</td>
    <td>${esc(p.video_codec)} · ${esc(p.hw)} · q${p.quality}${p.max_height ? ` · ≤${p.max_height}p` : ""}${tonemaps(p) ? " · HDR→SDR" : ""}</td>
    <td>${esc(p.container)}</td><td>${esc(p.audio)}</td>
    <td class="small">${p.target_mode === "in_place" ? "neben Quelle" : esc(p.output_dir)}${p.suffix ? ` (${esc(p.suffix)})` : ""}</td>
    <td class="small">${SRC[p.source_action]}${p.source_action === "move" ? ` ${esc(p.archive_dir)}` : ""}</td>
    <td class="num"><button class="link" data-pedit="${p.id}">Bearbeiten</button><button class="link" data-pcopy="${p.id}">Kopieren</button>
      <button class="link danger" data-pdel="${p.id}">Löschen</button></td></tr>`).join("");
  $("#profile-table").onclick = guard(async (e) => {
    const d = e.target.dataset;
    const p = profiles.find((x) => x.id === +(d.pedit || d.pcopy || d.pdel));
    if (!p) return;
    if (d.pedit) openProfile(p);
    else if (d.pcopy) openProfile({ ...p, id: undefined, name: p.name + " (Kopie)" });
    else if (d.pdel && confirm(`Profil „${p.name}“ löschen?`)) { await api(`/api/profiles/${p.id}`, { method: "DELETE" }); loaders.profiles(); }
  });
});

function openProfile(p) {
  editingProfile = p.id ? p : null;
  $("#dlg-profile-title").textContent = p.id ? "Profil bearbeiten" : "Neues Profil";
  const f = $("#form-profile");
  for (const el of f.elements) {
    if (!el.name || !(el.name in p)) continue;
    const v = p[el.name];
    if (el.type === "checkbox") el.checked = !!v;
    else el.value = Array.isArray(v) ? v.join(",") : v ?? "";
  }
  $("#profile-error").textContent = "";
  syncProfileForm();
  $("#dlg-profile").showModal();
}
function syncProfileForm() {
  const f = $("#form-profile");
  f.output_dir.disabled = f.target_mode.value !== "output_dir";
  f.archive_dir.disabled = f.source_action.value !== "move";
  f.vaapi_device.disabled = !["vaapi", "qsv"].includes(f.hw.value);
  f.hdr_to_sdr.disabled = f.tonemap.disabled = f.video_codec.value === "copy";
}
$("#form-profile").addEventListener("change", syncProfileForm);
$("#btn-new-profile").addEventListener("click", guard(async () => openProfile(await api("/api/profiles/defaults"))));
$("#btn-save-profile").addEventListener("click", guard(async (e) => {
  e.preventDefault();
  const f = $("#form-profile");
  const body = {};
  for (const el of f.elements) {
    if (!el.name) continue;
    if (el.type === "checkbox") body[el.name] = el.checked;
    else if (el.type === "number") body[el.name] = el.value === "" ? null : +el.value;
    else body[el.name] = el.value;
  }
  if (body.min_size_mb == null) body.min_size_mb = 0;
  if (body.min_savings_percent == null) body.min_savings_percent = 0;
  try {
    await api(editingProfile ? `/api/profiles/${editingProfile.id}` : "/api/profiles", { method: editingProfile ? "PUT" : "POST", body });
  } catch (err) { $("#profile-error").textContent = err.message; return; }
  $("#dlg-profile").close(); toast("Profil gespeichert"); loaders.profiles();
}));

// ---------------------------------------------------------------- Verlauf
loaders.history = guard(async () => {
  const rows = await api(`/api/tasks?status=${$("#hist-status").value}&limit=300`);
  $("#hist-table tbody").innerHTML = rows.length ? rows.map((t) => `<tr>
    <td class="path">${short(t.path)}${t.output_path && t.output_path !== t.path ? `<br><span class="small">→ ${esc(t.output_path)}</span>` : ""}</td>
    <td class="small">${esc(t.profile)}</td><td>${badge(t.status)}</td><td class="small">${esc(t.message || "")}</td>
    <td class="num">${fmtSize(t.size_before)}</td><td class="num">${fmtSize(t.size_after)}</td>
    <td>${t.started_at && t.finished_at ? fmtDur(t.finished_at - t.started_at) : ""}<br><span class="muted small">${fmtTime(t.finished_at)}</span></td>
    <td class="num"><button class="link" data-log="${t.id}">Log</button><button class="link" data-retry="${t.id}">Wiederholen</button></td></tr>`).join("")
    : '<tr><td colspan="8" class="muted">Noch nichts.</td></tr>';
});
$("#hist-status").addEventListener("change", loaders.history);
$("#btn-clear-hist").addEventListener("click", guard(async () => {
  if (!confirm("Verlauf (abgeschlossene Einträge) löschen? Erledigt-Markierungen bleiben erhalten.")) return;
  await api(`/api/tasks?status=${$("#hist-status").value}`, { method: "DELETE" });
  loaders.history();
}));

// ---------------------------------------------------------------- System
loaders.system = guard(async () => {
  const [c, s] = await Promise.all([api("/api/capabilities"), api("/api/status")]);
  $("#sysinfo").innerHTML = `<table class="list"><tbody>
    <tr><td>ffmpeg</td><td>${esc(c.ffmpeg)}</td></tr>
    <tr><td>Encoder</td><td>${c.encoders.map((e) => `<code>${esc(e)}</code>`).join(" ")}</td></tr>
    <tr><td>GPU-Geräte (/dev/dri)</td><td>${c.render_devices.length ? c.render_devices.map(esc).join(", ") : '<span class="muted">keine – nur CPU</span>'}</td></tr>
    <tr><td>NVIDIA</td><td>${c.nvidia ? "erkannt" : '<span class="muted">nein</span>'}</td></tr>
    <tr><td>Library</td><td>${s.library_roots.map(esc).join("<br>")}</td></tr>
  </tbody></table>
  <p class="muted small">Hinweis: Dass ein Encoder in ffmpeg enthalten ist, heißt noch nicht, dass die Hardware ihn kann. Im Zweifel ein Profil an einer Testdatei ausprobieren.</p>`;
});

// ---------------------------------------------------------------- Start
const initial = location.hash.slice(1);
show(loaders[initial] ? initial : "overview");
// Nicht neu zeichnen, solange die Maus über den Listen steht: sonst verrutschen
// die Zeilen unter dem Mauszeiger und ein Klick trifft die falsche Aufgabe.
const hovering = () => ["#running", "#queue"].some((s) => $(s).matches(":hover"));
setInterval(() => {
  if (current === "overview" && !document.querySelector("dialog[open]") && !hovering()) loaders.overview();
}, 2000);
