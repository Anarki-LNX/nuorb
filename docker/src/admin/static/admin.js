/* Admin – Oberflaeche (ohne Framework). Alle Daten werden escaped eingesetzt (esc), CSP erlaubt nur 'self'. */
"use strict";
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const shell = $("#shell");
const T = (s, v) => I18N.t(s, v);  // Texte, die nicht ueber den DOM laufen (Titel, <pre>)
let current = null, refreshTimer = null, lastStatus = null;

/* ------------------------------------------------------------ Hilfen */
async function api(path, { method = "GET", body, raw = false } = {}) {
  const opt = { method, headers: { "X-NUORB": "1" }, credentials: "same-origin" };
  if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  const r = await fetch(path, opt);
  if (r.status === 401) { showLogin(); throw new Error("Bitte anmelden."); }
  if (raw) { if (!r.ok) throw new Error(`Fehler ${r.status}`); return r; }
  let d = null; try { d = await r.json(); } catch { /* leer */ }
  if (!r.ok) throw new Error((d && (typeof d.detail === "string" ? d.detail : JSON.stringify(d.detail))) || `Fehler ${r.status}`);
  return d;
}
function toast(msg, kind = "ok", ms = 4200) {
  const t = document.createElement("div"); t.className = "toast"; t.dataset.kind = kind; t.textContent = msg;
  $("#toasts").append(t); setTimeout(() => t.remove(), ms);
}
function setHTML(el, html) { el.innerHTML = html; $$("[data-w]", el).forEach((b) => { b.style.width = Math.max(0, Math.min(100, +b.dataset.w)) + "%"; }); return el; }
const dec = (s) => (I18N.lang === "de" ? s.replace(".", ",") : s);
const fmtBytes = (n) => n == null ? "-" : n >= 1e9 ? dec((n / 1073741824).toFixed(1)) + " GiB" : n >= 1e6 ? (n / 1048576).toFixed(0) + " MiB" : (n / 1024).toFixed(0) + " KiB";
const fmtDur = (s) => { s = Math.floor(s); const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60); return d ? `${d} ${I18N.lang === "de" ? "T" : "d"} ${h} h` : h ? `${h} h ${m} min` : `${m} min`; };
const fmtTime = (iso) => { if (!iso) return "-"; const d = new Date(iso); return isNaN(d) ? String(iso) : d.toLocaleString(I18N.locale, { dateStyle: "short", timeStyle: "short" }); };
const fmtAgo = (iso) => {
  const d = new Date(iso); if (!iso || isNaN(d)) return "-";
  const m = Math.round((Date.now() - d) / 60000);
  return m < 1 ? T("gerade eben") : m < 60 ? T("vor {0} min", [m]) : m < 1440 ? T("vor {0} h", [Math.round(m / 60)]) : fmtTime(iso);
};
const busy = async (btn, fn) => { const t = btn.textContent; btn.disabled = true; btn.textContent = "…"; try { return await fn(); } catch (e) { toast(e.message, "err"); } finally { btn.disabled = false; btn.textContent = t; } };
const dot = (ok) => `<span class="dot" data-ok="${ok === true ? "true" : ok === false ? "false" : "warn"}"></span>`;
const sw = (name, on, extra = "") => `<label class="switch"><input type="checkbox" ${on ? "checked" : ""} data-sw="${esc(name)}" ${extra}><i></i></label>`;

const ICONS = {
  home: '<path d="M3 11l9-7 9 7"/><path d="M5 10v10h14V10"/>',
  brain: '<path d="M9 4a3 3 0 0 0-3 3v.5A3 3 0 0 0 4 13a3 3 0 0 0 2 5 3 3 0 0 0 6 0V5a1 1 0 0 0-3-1z"/><path d="M15 4a3 3 0 0 1 3 3v.5A3 3 0 0 1 20 13a3 3 0 0 1-2 5 3 3 0 0 1-6 0"/>',
  soul: '<circle cx="12" cy="8" r="4"/><path d="M4 21c1.5-4 4.5-6 8-6s6.5 2 8 6"/>',
  mem: '<rect x="4" y="4" width="16" height="16" rx="3"/><path d="M8 9h8M8 13h8M8 17h5"/>',
  skill: '<path d="M13 3L4 14h7l-1 7 9-11h-7z"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  plug: '<path d="M9 2v6M15 2v6M6 8h12v3a6 6 0 0 1-12 0zM12 17v5"/>',
  shield: '<path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z"/><path d="M9 12l2 2 4-4"/>',
  wave: '<path d="M3 12h2M7 8v8M11 5v14M15 8v8M19 11v2"/>',
  key: '<circle cx="8" cy="15" r="4"/><path d="M11 12l9-9M17 6l3 3M15 8l2 2"/>',
  phone: '<rect x="7" y="2" width="10" height="20" rx="2.5"/><path d="M11 18h2"/>',
  gear: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>',
  log: '<path d="M4 6h16M4 10h16M4 14h10M4 18h7"/>',
  bulb: '<path d="M9 18h6M10 21h4"/><path d="M12 3a6 6 0 0 0-4 10.5c.8.8 1 1.5 1 2.5h6c0-1 .2-1.7 1-2.5A6 6 0 0 0 12 3z"/>',
  chat: '<path d="M4 5h16v11H10l-5 4v-4H4z"/>',
  task: '<path d="M10 6h11M10 12h11M10 18h11"/><circle cx="5" cy="6" r="1.5"/><circle cx="5" cy="12" r="1.5"/><circle cx="5" cy="18" r="1.5"/>',
  folder: '<path d="M3 6h7l2 3h9v10H3z"/>',
  backup: '<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5M12 7v5l3 2"/>',
};
const ico = (n) => `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true">${ICONS[n] || (window.NUORB_EXTRA_ICONS || {})[n] || ""}</svg>`;

/* ------------------------------------------------------------ Aenderungsvorschau */
function diffHTML(diff) {
  return `<div class="diff">${diff.split("\n").map((l) => {
    const c = l.startsWith("+++") || l.startsWith("---") || l.startsWith("@@") ? "h" : l.startsWith("+") ? "a" : l.startsWith("-") ? "d" : "";
    return `<div class="${c}">${esc(l) || " "}</div>`;
  }).join("")}</div>`;
}
function openModal({ file = "", title, bodyHTML, buttons }) {
  $("#modalFile").textContent = file; $("#modalTitle").textContent = title;
  setHTML($("#modalBody"), bodyHTML);
  const foot = $("#modalFoot"); foot.innerHTML = "";
  for (const b of buttons) {
    const el = document.createElement("button"); el.type = "button"; el.className = "btn " + (b.cls || ""); el.textContent = b.label;
    el.addEventListener("click", () => b.onClick(el)); foot.append(el);
  }
  $("#modal").hidden = false; setTimeout(() => foot.lastChild?.focus(), 30);
}
const closeModal = () => { $("#modal").hidden = true; };
$("#modalX").addEventListener("click", closeModal);
$("#modal").addEventListener("click", (e) => { if (e.target.id === "modal") closeModal(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("#modal").hidden) closeModal(); });

function confirmBox(title, text, okLabel = "Ja, ausführen", danger = false) {
  return new Promise((res) => openModal({
    title, bodyHTML: `<p class="hint">${esc(text)}</p>`,
    buttons: [{ label: "Abbrechen", cls: "ghost", onClick: () => { closeModal(); res(false); } },
      { label: okLabel, cls: danger ? "danger" : "primary", onClick: () => { closeModal(); res(true); } }],
  }));
}

/** Startet eine Aenderung: req() liefert die Vorschau vom Server, dann Diff + Bestaetigung. */
async function change(req, onDone) {
  let pv;
  try { pv = await req(); } catch (e) { toast(e.message, "err"); return; }
  openModal({
    file: pv.file, title: pv.desc || "Änderung prüfen",
    bodyHTML: `${pv.danger ? `<div class="note danger">${esc(pv.danger)}</div>` : ""}
      <p class="hint">Vorschau der Änderung an <span class="mono">${esc(pv.path)}</span>. Vorher wird automatisch eine Sicherung angelegt, die du unter „Sicherungen“ wiederherstellen kannst.</p>
      ${diffHTML(pv.diff)}${pv.effect ? `<div class="note">${esc(pv.effect)}</div>` : ""}`,
    buttons: [
      { label: "Verwerfen", cls: "ghost", onClick: () => { api(`/api/change/${pv.preview}`, { method: "DELETE" }).catch(() => {}); closeModal(); } },
      { label: "Übernehmen", cls: pv.danger ? "danger" : "primary", onClick: (b) => busy(b, async () => {
        const r = await api(`/api/change/${pv.preview}/apply`, { method: "POST", body: {} });
        closeModal();
        if (r.check && !r.check.ok) {
          openModal({ file: pv.file, title: "Gespeichert, aber die Prüfung meldet Probleme", bodyHTML:
            `<div class="note warn">„hermes config check“ hat Hinweise. Falls etwas nicht stimmt: Sicherungen → Wiederherstellen.</div><pre class="out">${esc(r.check.output)}</pre>`,
            buttons: [{ label: "Rückgängig machen", cls: "ghost", onClick: () => { closeModal(); change(() => api(`/api/backups/${r.backup}/restore`, { method: "POST", body: {} }), onDone); } },
              { label: "OK", cls: "primary", onClick: closeModal }] });
        } else toast("Gespeichert. Sicherung angelegt.");
        if (r.restart) needRestart(r.restart);
        onDone && onDone();
      }) },
    ],
  });
}
function needRestart(unit) {
  const b = $("#banner");
  setHTML(b, `<span>Einige Änderungen wirken erst nach einem Neustart des Hermes-Gateways (laufende Gespräche werden beendet).</span>
    <span class="inline"><button class="btn small ghost" data-later>Später</button><button class="btn small primary" data-now>Jetzt neu starten</button></span>`);
  b.hidden = false;
  $("[data-later]", b).onclick = () => { b.hidden = true; };
  $("[data-now]", b).onclick = (e) => busy(e.target, async () => { await restartUnit(unit, true); b.hidden = true; });
}
async function restartUnit(id, skipConfirm = false) {
  if (!skipConfirm && !await confirmBox("Dienst neu starten?", `Der Dienst wird kurz unterbrochen. ${id === "hermes" ? "Laufende Gespräche mit NUORB werden abgebrochen." : ""}`, "Neu starten")) return;
  const r = await api(`/api/services/${id}/restart`, { method: "POST", body: {} });
  if (r.self) { toast("Verwaltung startet neu. Die Seite lädt gleich neu."); setTimeout(() => location.reload(), 5000); return; }
  if (r.ok) toast("Neu gestartet."); else toast(r.pending ? "Neustart läuft noch. Status unter Dienste." : "Neustart fehlgeschlagen.", r.pending ? "ok" : "err");
}

/* ------------------------------------------------------------ Bereiche */
const VIEWS = [
  { id: "uebersicht", group: "System", label: "Übersicht", icon: "home", title: "Übersicht", lead: "Zustand von Gehirn, Diensten und Smartphones auf einen Blick.", render: (v) => (mode === "expert" ? viewOverview(v) : viewHome(v)) },
  { id: "gespraeche", group: "Assistent", label: "Gespräche", icon: "chat", title: "Gespräche", lead: "Mit NUORB schreiben. Das Gespräch bleibt beim Wechseln der Seiten erhalten.", render: viewChat },
  { id: "einstellungen", group: "System", label: "Einstellungen", icon: "gear", title: "Einstellungen", lead: "Alle Einstellungen an einem Ort. Technische Details stehen unter „Weitere Bereiche“ und im Expertenmodus.", render: viewSettings },
  { id: "modell", group: "Gehirn", label: "Modell & Fallback", icon: "brain", title: "Modell & Fallback", lead: "Welches Sprachmodell NUORB nutzt und worauf es ausweicht, wenn der PC aus ist.", render: viewModel },
  { id: "anbieter", group: "Gehirn", label: "Anbieter & Routing", icon: "plug", title: "Anbieter & Routing", lead: "Cloud-Anbieter, eigene Endpunkte und welches Modell für welche Aufgabe.", render: viewProviders },
  { id: "persona", group: "Gehirn", label: "Persönlichkeit", icon: "soul", title: "Persönlichkeit", lead: "Wer NUORB ist und wie er spricht.", render: viewPersona },
  { id: "gedaechtnis", group: "Gehirn", label: "Gedächtnis", icon: "mem", title: "Gedächtnis", lead: "Was NUORB sich dauerhaft merkt: über sich, die Umgebung und dich.", render: viewMemory },
  { id: "skills", group: "Fähigkeiten", label: "Skills", icon: "skill", title: "Skills", lead: "Anleitungen, die NUORB bei Bedarf lädt. Aktivieren, deaktivieren, neue eintragen.", render: viewSkills },
  { id: "zeitplaene", group: "Fähigkeiten", label: "Zeitpläne", icon: "clock", title: "Zeitpläne", lead: "Aufgaben, die NUORB regelmäßig selbst erledigt.", render: viewJobs },
  { id: "mcp", group: "Fähigkeiten", label: "MCP-Server", icon: "plug", title: "MCP-Server", lead: "Externe Werkzeuge, mit denen sich NUORB verbindet.", render: viewMcp },
  { id: "smarthome", group: "Fähigkeiten", label: "Smart Home", icon: "bulb", title: "Smart Home", lead: "Home Assistant und ioBroker anbinden: Zugang, Test, an/aus.", render: viewSmartHome },
  { id: "regeln", group: "Sicherheit", label: "Bestätigungen", icon: "shield", title: "Bestätigungsregeln", lead: "Wann NUORB vor gefährlichen Aktionen fragen muss.", render: viewApprovals },
  { id: "schluessel", group: "Sicherheit", label: "Schlüssel", icon: "key", title: "Schlüssel & Variablen", lead: "API-Schlüssel werden nie angezeigt, nur ob sie gesetzt sind. Überschreiben ist jederzeit möglich.", render: viewEnv },
  { id: "sprache", group: "Geräte", label: "Sprache", icon: "wave", title: "Sprache", lead: "Stimme, Sprechtempo und Spracherkennung.", render: viewVoice },
  { id: "koppeln", group: "Geräte", label: "Smartphones koppeln", icon: "phone", title: "Smartphones koppeln", lead: "NuOrb-App auf einem oder mehreren Smartphones per QR-Code verbinden.", render: viewPair },
  { id: "handy", group: "Geräte", label: "Kiosk-Gerät", icon: "phone", title: "Kiosk-Gerät", lead: "Kiosk-Gerät (Xiaomi) mit NixOS: Zustand, Neustart, Kiosk.", render: viewPhone },
  { id: "dienste", group: "System", label: "Dienste", icon: "gear", title: "Dienste & Prüfungen", lead: "Dienste neu starten und Hermes-Selbsttests ausführen.", render: viewServices },
  { id: "protokolle", group: "System", label: "Protokolle", icon: "log", title: "Protokolle", lead: "Gefilterte Logs. Schlüssel werden automatisch unkenntlich gemacht.", render: viewLogs },
  { id: "sicherungen", group: "System", label: "Sicherungen", icon: "backup", title: "Sicherungen & Konto", lead: "Jede Änderung legt eine Sicherung an. Hier rückgängig machen, exportieren und das Passwort ändern.", render: viewBackups },
];

// Erweiterungspunkt für Fassungen mit zusätzlichen Bereichen (z. B. das Docker-Image, admin-extra.js):
//   window.NUORB_EXTRA_VIEWS = [{ id, group, label, icon, title, lead, render, after }]  eingefügt hinter der Ansicht „after“
//   window.NUORB_EXTRA_VIEWS = [{ id, group, label, icon, goto, after }]                 Verweis auf eine andere Ansicht
//   window.NUORB_HIDE_VIEWS = ["handy", …]                                                 eingebaute Ansichten ausblenden
// Ohne diese Angaben bleibt alles wie bisher.
function allViews() {
  const hide = new Set(window.NUORB_HIDE_VIEWS || []);
  const out = VIEWS.filter((v) => !hide.has(v.id));
  for (const x of window.NUORB_EXTRA_VIEWS || []) {
    const i = out.findIndex((v) => v.id === x.after);
    if (i >= 0) out.splice(i + 1, 0, x); else out.push(x);
  }
  return out;
}
// Zwei Navigationen für dieselben Ansichten. Der Modus ist nur Darstellung: Er ändert weder Rechte noch Freigaben oder
// Schutzregeln, und jede Ansicht bleibt in beiden Modi über ihre Adresse und die Einstellungen erreichbar.
const NAV_STANDARD = ["uebersicht", "gespraeche", "coding", "projekte", "smarthome", "einstellungen"];
const NAV_EXPERT = [
  ["Assistent", ["uebersicht", "gespraeche", "coding", "projekte"]],
  ["KI & Modelle", ["modell", "anbieter", "ki-zugaenge", "persona", "gedaechtnis"]],
  ["Fähigkeiten", ["skills", "zeitplaene", "mcp", "smarthome", "wetter", "werkzeuge-verweis"]],
  ["Sicherheit", ["regeln", "werkzeuge", "schluessel"]],
  ["Geräte", ["sprache", "koppeln", "handy"]],
  ["System", ["einstellungen", "einrichtung", "dienste", "protokolle", "sicherungen", "ueber"]],
];
const MODEL_TABS = ["modell", "anbieter", "ki-zugaenge"];
const MODE_KEY = "nuorb-admin-mode";
let mode = "standard";
try { if (localStorage.getItem(MODE_KEY) === "expert") mode = "expert"; } catch (e) { /* privat */ }
// [Gruppe, Ansichten]. Experte: Was in keiner Liste steht, kommt mit seiner eigenen Gruppe ans Ende, damit nichts fehlt.
function navGroups() {
  const all = allViews(), by = (ids) => ids.map((id) => all.find((v) => v.id === id)).filter(Boolean);
  if (mode !== "expert") return [["", by(NAV_STANDARD)]];
  const known = new Set(NAV_EXPERT.flatMap(([, ids]) => ids)), out = NAV_EXPERT.map(([g, ids]) => [g, by(ids)]);
  for (const v of all.filter((x) => !known.has(x.id))) {
    const g = out.find(([name]) => name === v.group);
    if (g) g[1].push(v); else out.push([v.group, [v]]);
  }
  return out.filter(([, views]) => views.length);
}
const groupOf = (v) => (NAV_EXPERT.find(([, ids]) => ids.includes(v.id)) || [v.group])[0];
function buildNav() {
  setHTML($("#nav"), navGroups().map(([g, views]) => (g ? `<div class="nav-group">${esc(g)}</div>` : "") + views.map((v) =>
    v.goto ? `<button type="button" class="nav-alias" data-goto="${esc(v.goto)}">${ico(v.icon)}<span>${esc(v.label)}</span></button>`
           : `<button type="button" data-view="${v.id}">${ico(v.icon)}<span>${esc(v.label)}</span></button>`).join("")).join(""));
  $$("#nav button").forEach((b) => b.addEventListener("click", () => {
    const id = b.dataset.view || b.dataset.goto;
    if (id === "gespraeche" && hashView() === id) openOrb(); else location.hash = id;   // schon dort: Gespräch wieder öffnen
  }));
  markNav();
}
// Im Standardmodus gehören die technischen Bereiche zu „Einstellungen“
function markNav() {
  const inNav = $$("#nav button").some((b) => b.dataset.view === current), id = inNav ? current : "einstellungen";
  $$("#nav button").forEach((b) => { if (current && b.dataset.view === id) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current"); });
}
function showTabs(id) {
  const all = allViews(), tabs = MODEL_TABS.includes(id) ? MODEL_TABS : [], el = $("#pageTabs");
  const back = id !== "einstellungen" && (tabs.length || (mode !== "expert" && !NAV_STANDARD.includes(id)));
  el.hidden = !back;
  setHTML(el, !back ? "" : `<a href="#einstellungen"><span aria-hidden="true">‹ </span><span>${esc("Einstellungen")}</span></a>` + tabs.map((t) => all.find((v) => v.id === t)).filter(Boolean)
    .map((v) => `<a href="#${v.id}" ${v.id === id ? 'aria-current="page"' : ""}>${esc(v.label)}</a>`).join(""));
}
function setMode(m) {
  m = m === "expert" ? "expert" : "standard";
  const changed = m !== mode;
  mode = m; shell.dataset.mode = m;
  $$("[data-modetoggle] button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.setmode === m)));
  if (!changed) return;
  try { localStorage.setItem(MODE_KEY, m); } catch (e) { /* privat: gilt bis zum Neuladen */ }
  buildNav();
  if (current) { showTabs(current); if (current === "uebersicht") show(current); }   // sonst bleibt die offene Ansicht stehen
}
document.addEventListener("click", (e) => { const b = e.target.closest && e.target.closest("[data-setmode]"); if (b) setMode(b.dataset.setmode); });
$("#skip").addEventListener("click", () => $("#main").focus());
// Orb-Gespräch (orb-panel.js, nur im Image). Öffnen nur nach einer Aktion des Benutzers, die Art bleibt seine Wahl.
function openOrb(opt) { if (window.NuOrb) window.NuOrb.open(opt || {}); else toast("Der Orb ist noch nicht bereit. Bitte gleich noch einmal versuchen.", "err"); }
// Nach dem Registrieren zusätzlicher Ansichten: Navigation neu, die offene Ansicht nur neu zeigen, wenn schon eine offen ist
// (die Adresse zählt: #projekte gibt es beim ersten Anzeigen vielleicht noch nicht; ohne offene Ansicht nichts tun, sonst startete hier die Übersicht und überschriebe später die Ansicht, die start() gerade lädt).
// Hash „#ansicht/rest“: der Teil vor „/“ wählt die Ansicht, der Rest gehört ihr (z. B. #coding/<projekt-id>). Ohne „/“ wie bisher.
const hashView = () => location.hash.slice(1).split("/")[0];
window.NuAdmin = { mode: () => mode, rebuildNav: () => { if ($("#nav").children.length) { buildNav(); if (current) show(hashView() || current); } }, current: () => current,
                   sub: () => location.hash.slice(1).split("/").slice(1).join("/") };
let rendering = false;
// quiet = Hintergrund-Aktualisierung derselben Ansicht: kein „Lade …“, alte Ansicht bleibt bei Fehlern stehen.
async function show(id, quiet = false) {
  const views = allViews().filter((x) => !x.goto);
  const v = views.find((x) => x.id === id) || views[0];
  if (quiet) {
    if (v.id !== current || rendering || !$("#modal").hidden) return;
    rendering = true; clearInterval(refreshTimer);
    try { await v.render($("#view")); } catch (e) { toast("Aktualisieren fehlgeschlagen: " + e.message, "err"); }
    finally { rendering = false; }
    return;
  }
  if (current !== v.id) window.scrollTo(0, 0);       // neue Ansicht beginnt oben, dieselbe bleibt stehen
  current = v.id; clearInterval(refreshTimer); closeModal(); placeOrb(false);   // Orb zuerst aus der alten Ansicht holen
  shell.dataset.view = v.id; markNav(); showTabs(v.id);
  $("#pageEyebrow").textContent = groupOf(v); $("#pageTitle").textContent = v.title; $("#pageLead").textContent = v.lead;
  $("#pageActions").innerHTML = "";
  const view = $("#view"); setHTML(view, `<div class="panel span-12 empty">Lade …</div>`);
  document.title = `${T(v.title)} · ${I18N.brand} ${T("Verwaltung")}`;
  rendering = true;
  try { await v.render(view); } catch (e) { setHTML(view, `<div class="panel span-12"><div class="note danger">${esc(e.message)}</div></div>`); } finally { rendering = false; }
}
window.addEventListener("hashchange", () => show(hashView()));
function actions(html) { setHTML($("#pageActions"), html); return $("#pageActions"); }

/* ------------------------------------------------------------ Orb + Statuschip */
// Ohne orb-living.js oder Grafik bleibt der Orb aus orb.css stehen. orb-panel.js schaltet ihn ab, solange er verdeckt ist.
try { if (window.NuOrbLiving) window.Orb = NuOrbLiving.create($("#orb"), { drawn: (ok) => { shell.dataset.orb = ok ? "canvas" : "css"; } }); } catch { /* CSS-Orb */ }
function applyStatus(s) {
  lastStatus = s;
  const hermesOn = s.hermes.online, remote = s.mode === "remote", brainOn = remote || s.brain.online;
  const state = !hermesOn ? "error" : !brainOn ? (s.fallback.length ? "thinking" : "offline") : "idle";
  shell.dataset.state = state; window.Orb && Orb.set({ state });
  const kb = $('#nav button[data-view="handy"]'); if (kb && s.kiosk) kb.hidden = !s.kiosk.configured;
  const chip = $("#chipBrain");
  chip.dataset.ok = !hermesOn ? "false" : brainOn ? "true" : "warn";
  chip.lastElementChild.textContent = !hermesOn ? "Hermes aus" : remote ? "Remote · Claude" : s.brain.online ? (s.mode === "local" ? "Lokal · online" : "Gehirn online") : s.fallback.length ? "PC aus · Claude" : "Gehirn offline";
}
async function pollStatus() { try { applyStatus(await api("/api/status")); } catch { /* Login o. Netz */ } }

// Es gibt nur einen Status-Orb (ein Canvas). Er sitzt in der Anmeldung, groß auf der Startseite oder klein in der Leiste.
function placeOrb(toLogin, hero) {
  const w = $(".orb-wrap"), to = toLogin ? $("#loginOrbSlot") : hero || $(".side-head");
  if (w.parentElement !== to) to.prepend(w);
}

/* ------------------------------------------------------------ Startseite (Standard) */
const TASK_DONE = ["completed", "failed", "cancelled", "timed_out"];
const TASK_TONE = { completed: "ok", failed: "bad", timed_out: "bad", cancelled: "off", waiting_for_approval: "warn", interrupted: "warn", paused: "warn" };
const soft = (p) => api(p).catch(() => null);   // Zusatzdaten: Fehlen sie, bleibt der Rest nutzbar
function taskRow(t, labels, projects) {
  const name = (projects.find((p) => p.id === t.project) || {}).name;
  const label = t.cancelling ? "Wird abgebrochen" : labels[t.state] || t.state;
  return `<a class="item" href="#coding/${esc(t.id)}">${ico(t.project ? "code" : "task")}<span class="grow"><b data-noi18n><bdi>${esc(t.title)}</bdi></b>
    <span class="meta">${t.project ? `<span>${esc("Projektaufgabe")}</span> · <bdi data-noi18n>${esc(name || t.project)}</bdi>` : `<span>${esc("Ohne Projekt")}</span>`} · <span>${esc(fmtAgo(t.updated_at ? new Date(t.updated_at * 1000).toISOString() : ""))}</span></span></span>
    <span class="pill" data-tone="${TASK_TONE[t.state] || "run"}">${esc(label)}</span></a>`;
}
function homeWarnings(s, tasks) {
  const w = [], add = (tone, text, href, label) => w.push(`<div class="note ${tone}"><span>${esc(text)}</span>${href ? ` <a href="${href}">${esc(label)}</a>` : ""}</div>`);
  if (!s.hermes.online) add("danger", "Hermes antwortet nicht. Gespräche und Aufgaben sind gerade nicht möglich.", "#dienste", "Dienste ansehen");
  if (s.mode !== "remote" && !s.brain.online) add(s.fallback.length ? "warn" : "danger", s.fallback.length ? "Das lokale Sprachmodell antwortet nicht. NUORB kann auf das eingerichtete Ausweichmodell wechseln." : "Das lokale Sprachmodell antwortet nicht.", "#modell", "Modell prüfen");
  if (s.approvals === "off") add("danger", "Bestätigungen sind ausgeschaltet. NUORB fragt vor gefährlichen Aktionen nicht nach.", "#regeln", "Bestätigungen ansehen");
  if (!s.stt.online || !s.ui.online) add("warn", "Spracherkennung oder Sprachoberfläche antwortet nicht.", "#dienste", "Dienste ansehen");
  if (s.units.some((u) => u.active === "failed")) add("danger", "Mindestens ein Dienst ist ausgefallen.", "#dienste", "Dienste ansehen");
  if (s.system.disk_total && (s.system.disk_total - s.system.disk_free) / s.system.disk_total > .85) add("warn", "Der Speicherplatz wird knapp.", "#sicherungen", "Sicherungen ansehen");
  const ask = tasks.filter((t) => t.waiting || t.input), locked = tasks.filter((t) => t.locked).length;
  for (const t of ask) w.unshift(`<div class="note warn"><span>${esc("Diese Aufgabe wartet auf dich:")}</span> <bdi data-noi18n>${esc(t.title)}</bdi> <a href="#coding/${esc(t.id)}">${esc("Prüfen")}</a></div>`);
  if (locked) add("danger", "Mindestens eine Aufgabe ist gesperrt, weil ihre Dateien nicht stimmen.", "#coding", "Aufgaben ansehen");
  return w.join("");
}
// Das Gerüst bleibt stehen, danach ändern sich nur die Inhalte: nichts springt, und der Orb zeichnet weiter.
async function viewHome(view) {
  const [s, td, pd] = await Promise.all([api("/api/status"), soft("/api/tasks"), soft("/api/projects")]);
  applyStatus(s);
  if (current !== "uebersicht" || mode === "expert") return;
  if (!$("#home", view)) {
    setHTML(view, `<div id="home" class="home span-12">
      <section class="hero"><div id="heroOrb"></div><h2>Willkommen bei <span class="accent" data-noi18n>${esc(I18N.brand)}</span></h2>
        <p class="lead">Dein persönlicher KI-Assistent für Gespräche, Aufgaben und Projekte.</p></section>
      <div id="homeWarn" class="notes" role="status"></div>
      ${window.NUORB_EXTRA_VIEWS ? `<section class="kinds" aria-label="Was möchtest du tun?">
        <button type="button" class="kind" data-kind="chat">${ico("chat")}<b>Gespräch</b><span>Fragen stellen und direkt Antworten erhalten. Es entsteht keine Aufgabe.</span></button>
        <button type="button" class="kind" data-kind="general">${ico("task")}<b>Allgemeine Aufgabe</b><span>Ein Auftrag im Hintergrund, ohne Projekt und ohne Coding.</span></button>
        <button type="button" class="kind" data-kind="coding">${ico("code")}<b>Projektaufgabe</b><span>Code im gewählten Projekt bearbeiten und testen, nur in der Coding-Sandbox.</span></button></section>` : ""}
      <div class="home-grid">
        <section class="panel"><div class="panel-head"><h3>Aktive Aufgaben</h3><a href="#coding">Alle Aufgaben</a></div><div id="homeActive" class="items"></div></section>
        <section class="panel"><div class="panel-head"><h3>Letzte Ergebnisse</h3><a href="#coding">Alle Aufgaben</a></div><div id="homeDone" class="items"></div></section>
        <section class="panel"><div class="panel-head"><h3>Verbindung</h3><a href="#einstellungen">Einstellungen</a></div><div id="homeConn" class="facts"></div></section>
      </div></div>`);
    $$("[data-kind]", view).forEach((b) => b.addEventListener("click", () => openOrb({ kind: b.dataset.kind })));
  }
  placeOrb(false, $("#heroOrb", view));
  const tasks = (td && td.tasks) || [], projects = (pd && pd.projects) || [], labels = (td && td.labels) || {};
  const list = tasks.filter((t) => !t.locked).sort((a, b) => (b.updated_at || 0) - (a.updated_at || 0));
  const put = (id, html) => { const e = $(id, view); if (e.dataset.sig !== html) { e.dataset.sig = html; setHTML(e, html); } };
  const rows = (x, none) => (td ? x.slice(0, 5).map((t) => taskRow(t, labels, projects)).join("") || `<p class="empty">${esc(none)}</p>` : `<p class="empty">${esc("Aufgaben lassen sich gerade nicht laden.")}</p>`);
  put("#homeActive", rows(list.filter((t) => !TASK_DONE.includes(t.state)), "Gerade läuft keine Aufgabe."));
  put("#homeDone", rows(list.filter((t) => TASK_DONE.includes(t.state)), "Noch keine Ergebnisse."));
  put("#homeWarn", homeWarnings(s, tasks));
  const remote = s.mode === "remote", on = remote ? s.hermes.online : s.hermes.online && s.brain.online, ph = s.phones || { paired: 0, online: 0 };
  const fact = (k, v) => `<div><span>${esc(k)}</span><b>${v}</b></div>`;
  put("#homeConn", fact("Erreichbarkeit", `${dot(on)} ${esc(on ? "Dienste antworten" : "Nicht vollständig erreichbar")}`)
    + fact("Aktives Modell", `<span data-noi18n>${esc(s.model.default || "-")}</span>`)
    + fact("Betriebsart", esc({ local: "Lokal", auto: "Automatisch", remote: "Remote" }[s.mode] || "-"))
    + fact("Sprache", esc(s.stt.online && s.ui.online ? "Dienste antworten" : "Nicht vollständig erreichbar"))
    + fact("Geräte", esc(T("{0} gekoppelt · {1} online", [ph.paired, ph.online]))));
  clearInterval(refreshTimer);
  refreshTimer = setInterval(() => { if (current === "uebersicht" && !document.hidden) show("uebersicht", true); }, 20000);
}

/* ------------------------------------------------------------ Gespräche */
async function viewChat(view) {
  setHTML(view, `<section class="panel span-12 chat-page"><h3>Dein Gespräch läuft im Orb</h3>
    <p class="hint">Der Orb bleibt beim Wechseln der Seiten offen. Beim Verkleinern, Vergrößern und Schließen bleibt das Gespräch erhalten. Es wird im Panel nicht gespeichert und ist nach dem Neuladen oder Abmelden weg.</p>
    <div class="inline"><button class="btn primary" type="button" id="chatDock">Gespräch öffnen</button><button class="btn" type="button" id="chatMax">Groß öffnen</button></div></section>`);
  $("#chatDock").onclick = () => openOrb({ size: "docked" });
  $("#chatMax").onclick = () => openOrb({ size: "max" });
  if (window.NuOrb) openOrb();
}

/* ------------------------------------------------------------ Einstellungen */
async function viewSettings(view) {
  const [s, br, p, tg] = await Promise.all([api("/api/status"), soft("/api/brain"), soft("/api/providers"), soft("/api/llm-clients/targets")]);
  if (current !== "einstellungen") return;
  const all = allViews().filter((v) => !v.goto), used = new Set(["einstellungen", "uebersicht", "gespraeche", "coding", "projekte"]);
  const link = (id) => { const v = all.find((x) => x.id === id); if (!v) return ""; used.add(id);
    return `<a class="item" href="#${v.id}">${ico(v.icon)}<span class="grow"><b>${esc(v.label)}</b><span class="meta">${esc(v.lead)}</span></span><span aria-hidden="true">›</span></a>`; };
  const fact = (k, v) => `<div><span>${esc(k)}</span><b>${v}</b></div>`, code = (x) => `<span data-noi18n>${esc(x)}</span>`;
  const rule = p && (p.roles.find((r) => r.role === "coding") || {}).rule, fb = s.fallback.map((f) => f.model).filter(Boolean);
  const aim = rule && p.targets.find((t) => t.id === rule.target), seen = rule && tg && (tg.targets || []).find((t) => t.id === rule.target);
  const on = s.mode === "remote" ? s.hermes.online : s.brain.online;
  setHTML(view, `
    <section class="panel span-6"><h3>KI-Modelle</h3><div class="facts">
      ${fact("Verbindung", `${dot(on)} ${esc(on ? "antwortet" : "antwortet nicht")}`)}
      ${fact("Betriebsart", br ? esc(br.label) : "-")}${fact("Hauptmodell", code(s.model.default || "-"))}
      ${fact("Coding-Modell", rule ? `${code(rule.model)} · ${aim ? code(aim.label) : esc("Ziel nicht gefunden")}` : esc("nicht zugewiesen"))}
      ${fact("Ausweichmodell", fb.length ? code(fb.join(", ")) : esc("keines"))}</div>
      ${seen && seen.state !== "ok" ? `<div class="note warn">${esc("Die Adresse für Coding ist noch nicht bestätigt.")} <a href="#ki-zugaenge">${esc("Unter KI-Zugänge bestätigen")}</a></div>` : ""}
      <div class="items">${MODEL_TABS.map(link).join("")}</div></section>
    ${p ? `<section class="panel span-6"><h3>Coding-Modell ändern</h3>
      <p class="hint">Gilt für neue Projektaufgaben. Andere Rollen und das Ausweichmodell bleiben, wie sie sind. Cloud-Ziele bestätigst du unter „Anbieter & Routing“.</p>
      ${p.problem ? `<div class="note danger">${esc(p.problem)}</div>` : ""}
      <label class="field"><span>Ziel</span><select id="setTarget"><option value="">(bitte wählen)</option>${p.targets.filter((t) => !t.cloud || t.id === (rule || {}).target)
        .map((t) => `<option value="${esc(t.id)}" ${t.id === (rule || {}).target ? "selected" : ""} ${t.cloud ? "disabled" : ""}>${esc(t.label)} · ${t.cloud ? "Cloud" : "lokal"}</option>`).join("")}</select></label>
      <label class="field"><span>Modell</span><input id="setModel" class="mono" list="setModels" value="${esc((rule || {}).model || "")}" spellcheck="false" autocomplete="off"></label>
      <datalist id="setModels"></datalist><p class="err" id="setMsg" role="alert"></p>
      <div class="inline"><button class="btn ghost" type="button" id="setLoad">Modelle laden</button><button class="btn primary" type="button" id="setSave" ${p.problem ? "disabled" : ""}>Speichern …</button></div></section>` : ""}
    <section class="panel span-6"><h3>Assistent</h3><div class="items">${["persona", "gedaechtnis", "sprache"].map(link).join("")}</div></section>
    <section class="panel span-6"><h3>Geräte</h3><div class="facts">${fact("Smartphones", esc(T("{0} gekoppelt · {1} online", [(s.phones || {}).paired || 0, (s.phones || {}).online || 0])))}</div>
      <div class="items">${["koppeln", "smarthome", "wetter"].map(link).join("")}</div></section>
    <section class="panel span-6"><h3>Sicherheit</h3><div class="facts">${fact("Bestätigungen", esc({ manual: "immer fragen", smart: "smart", off: "AUS" }[s.approvals] || s.approvals || "-"))}</div>
      ${s.approvals === "off" ? `<div class="note danger">${esc("Bestätigungen sind ausgeschaltet. NUORB fragt vor gefährlichen Aktionen nicht nach.")}</div>` : ""}
      <div class="items">${["regeln", "werkzeuge", "sicherungen"].map(link).join("")}</div></section>
    <section class="panel span-6"><h3>Ansicht</h3><p class="hint">Standard zeigt das Wichtigste, Experte alle technischen Bereiche. Das ändert nur die Darstellung, keine Rechte und keine Schutzregeln. Die Wahl gilt in diesem Browser. Umschalten kannst du oben rechts.</p>
      <div class="items">${["einrichtung", "ueber"].map(link).join("")}</div></section>
    <section class="panel span-12"><details id="setMore" ${mode === "expert" ? "open" : ""}><summary>Weitere Bereiche</summary>
      <div class="items two">${all.filter((v) => !used.has(v.id)).map((v) => link(v.id)).join("")}</div></details></section>`);
  if (!p) return;
  const msg = $("#setMsg", view), target = $("#setTarget", view), model = $("#setModel", view);
  $("#setLoad", view).onclick = (e) => busy(e.target, async () => {
    msg.textContent = "";
    if (!target.value) { msg.textContent = "Wähle zuerst ein Ziel."; return; }
    const r = await api("/api/providers/models", { method: "POST", body: { target: target.value, refresh: true } });
    if (!r.ok) { msg.textContent = r.error || "Fehler"; return; }
    setHTML($("#setModels", view), r.models.map((m) => `<option value="${esc(m.id)}"></option>`).join(""));
    toast(T("{0} Modelle", [r.models.length]));
  });
  $("#setSave", view).onclick = (e) => busy(e.target, async () => {
    msg.textContent = "";
    const t = target.value, m = model.value.trim();
    if (!t || !m) { msg.textContent = "Wähle ein Ziel und trage ein Modell ein."; return; }
    const now = await api("/api/providers");      // frisch laden: nur die Coding-Rolle ändert sich, alles andere bleibt
    if (now.problem) { msg.textContent = now.problem; return; }
    const roles = Object.fromEntries(now.roles.filter((r) => r.rule).map((r) => [r.role, r.rule]));
    roles.coding = { target: t, model: m };
    let r;
    try { r = await api("/api/providers/routing", { method: "POST", body: { roles, fallback: now.fallback, confirm_cloud: false } }); }
    catch (err) { msg.textContent = err.message; return; }
    toast("Coding-Modell gespeichert.");
    if (r.preview) change(async () => r, () => show("einstellungen")); else show("einstellungen");
  });
}

/* ------------------------------------------------------------ Uebersicht (Experte) */
async function viewOverview(view) {
  const s = await api("/api/status"); applyStatus(s);
  if (current !== "uebersicht" || mode !== "expert") return;   // inzwischen andere Ansicht oder anderer Modus
  actions(`<button class="btn ghost" id="btnRefresh">Aktualisieren</button>`).querySelector("#btnRefresh").onclick = (e) => busy(e.target, () => show("uebersicht", true));
  const sys = s.system, memUsed = sys.mem_total - sys.mem_avail, diskUsed = sys.disk_total - sys.disk_free;
  const wantCtx = Math.max(+(s.model.num_ctx || 0), +(s.model.context || 0), 65536);
  const loaded = s.brain.loaded.map((m) => `<div class="row"><div class="grow"><div class="title mono">${esc(m.name)}</div>
      <div class="meta">VRAM ${fmtBytes(m.vram)} von ${fmtBytes(m.size)}${m.ctx ? ` · ${esc(T("Kontext {0}", [m.ctx]))}` : ""} · bleibt bis ${esc(fmtTime(m.until))}</div>
      ${m.ctx && m.ctx < wantCtx ? `<div class="note warn small mt">${esc(T("Modell {0} läuft nur mit {1} Token Kontext. Lange Gespräche können abgeschnitten werden. Ollama begrenzt auf das Trainingsfenster des Modells; ein größeres Modell wählen.", [m.name, m.ctx]))}</div>` : ""}</div>
      <button class="btn small ghost" data-unload="${esc(m.name)}">Entladen</button></div>`).join("");
  const p = s.phone || {}, ps = p.status || {}, kw = "span-3", ph = s.phones || { paired: 0, online: 0 };
  const phoneLine = !p.reachable ? "nicht erreichbar" : !p.configured ? "erreichbar · Steuerung nicht eingerichtet" : p.error ? esc(p.error) : `Akku ${esc(ps.akku_prozent ?? "?")} %${ps.laedt ? " · lädt" : ""}`;
  const units = s.units.map((u) => `<div class="row">${dot(u.active === "active" ? true : u.active === "activating" ? null : false)}
      <div class="grow"><div class="title">${esc(u.label)}</div><div class="meta mono">${esc(u.unit)} · ${esc(u.active)}/${esc(u.sub)}${u.memory ? " · " + fmtBytes(u.memory) : ""}</div></div>
      <button class="btn small ghost" data-restart="${esc(u.id)}">Neu starten</button></div>`).join("");
  setHTML(view, `
    <div class="panel ${kw} kpi"><span class="label">Gehirn · Modus <b>${esc({ local: "Lokal", auto: "Automatisch", remote: "Remote" }[s.mode] || "-")}</b></span><span class="value">${dot(s.mode === "remote" ? true : s.brain.online)}${s.mode === "remote" ? "Claude" : s.brain.online ? "PC online" : "PC offline"}</span>
      <span class="sub mono">${esc(s.model.default || "-")}</span><span class="sub">${s.brain.type === "openai" ? `<span data-noi18n>${esc(s.brain.server || "")}</span>` : s.brain.version ? "Ollama " + esc(s.brain.version) : esc(s.brain.url)}</span></div>
    <div class="panel ${kw} kpi"><span class="label">Hermes-Agent</span><span class="value">${dot(s.hermes.online)}${s.hermes.online ? "Bereit" : "Aus"}</span>
      <span class="sub">Bestätigungen: <b>${esc({ manual: "immer fragen", smart: "smart", off: "AUS" }[s.approvals] || s.approvals || "-")}</b></span>
      <span class="sub">Fallback: ${s.fallback.length ? s.fallback.map((f) => esc(f.model)).join(", ") : "keiner"}</span></div>
    <div class="panel ${kw} kpi"><span class="label">Sprache</span><span class="value">${dot(s.stt.online && s.ui.online)}${s.stt.online && s.ui.online ? "Bereit" : "Gestört"}</span>
      <span class="sub">Erkennung ${s.stt.online ? "ok" : "aus"} · Oberfläche ${s.ui.online ? "ok" : "aus"}</span></div>
    <div class="panel span-3 kpi"><span class="label">Smartphones</span>
      ${!ph.paired ? `<span class="value"><span class="dot"></span>Keine gekoppelt</span><span class="sub"><a href="#koppeln">Smartphones koppeln →</a></span>`
        : `<span class="value">${ph.online ? dot(true) : '<span class="dot"></span>'}${ph.online ? `${ph.online} online` : "Nicht aktiv"}</span>
      <span class="sub">${ph.paired} gekoppelt · ${ph.online} online</span>${ph.last ? `<span class="sub">${esc(ph.last.name)} · zuletzt ${esc(fmtAgo(ph.last.last_seen))}</span>` : ""}`}</div>

    ${s.brain.type === "openai" ? `<div class="panel ${s.phone ? "span-5" : "span-7"}"><h3>Lokales Gehirn</h3>
      <div class="rows"><div class="row"><div class="grow"><div class="title" data-noi18n>${esc(s.brain.server || "")}</div><div class="meta mono">${esc(s.brain.url || "-")}</div></div>${dot(s.brain.online)}</div></div>
      <p class="hint small">Geladene Modelle und Grafikspeicher zeigt nur Ollama an.</p></div>` : `<div class="panel ${s.phone ? "span-5" : "span-7"}"><div class="panel-head"><h3>Geladene Modelle (VRAM auf dem PC)</h3>${s.gpu_label ? `<span class="tag">${esc(s.gpu_label)}</span>` : ""}</div>
      <div class="rows">${loaded || `<div class="empty">${s.brain.online ? "Kein Modell geladen. Die erste Frage lädt es (~4 s)." : "PC/Ollama nicht erreichbar."}</div>`}</div>
      <p class="hint small">Tipp: Für Spiele am PC das Modell entladen; NUORB lädt es bei der nächsten Frage selbst wieder.</p></div>`}
    <div class="panel ${s.phone ? "span-4" : "span-5"}"><h3>Server</h3>
      <div class="kpi"><span class="label">Arbeitsspeicher ${fmtBytes(memUsed)} / ${fmtBytes(sys.mem_total)}</span><div class="bar"><i data-w="${memUsed / sys.mem_total * 100}"></i></div></div><br>
      <div class="kpi"><span class="label">Speicher ${fmtBytes(diskUsed)} / ${fmtBytes(sys.disk_total)}</span><div class="bar" ${diskUsed / sys.disk_total > .85 ? "data-warn" : ""}><i data-w="${diskUsed / sys.disk_total * 100}"></i></div></div><br>
      <div class="sub muted">Last ${esc(sys.load.join(" · "))} (${sys.cpus} Kerne) · läuft seit ${fmtDur(sys.uptime)}</div></div>
    ${s.phone ? `<div class="panel span-3 kpi"><span class="label">Kiosk-Gerät</span><span class="value">${dot(p.reachable && !p.error ? true : p.reachable ? null : false)}${p.reachable ? "Im WLAN" : "Offline"}</span>
      <span class="sub">${phoneLine}</span>${ps.wlan_signal_dbm != null ? `<span class="sub">WLAN ${esc(ps.wlan_ssid || "")} ${esc(ps.wlan_signal_dbm)} dBm</span>` : ""}
      <span class="sub"><a href="#handy">Details →</a></span></div>` : ""}
    <div class="panel span-12"><div class="panel-head"><h3>Dienste</h3><a href="#dienste" class="small">Prüfungen →</a></div><div class="rows">${units}</div></div>`);
  $$("[data-restart]", view).forEach((b) => b.onclick = () => busy(b, () => restartUnit(b.dataset.restart).then(() => show("uebersicht", true))));
  $$("[data-unload]", view).forEach((b) => b.onclick = () => busy(b, async () => { await api("/api/models/unload", { method: "POST", body: { name: b.dataset.unload } }); toast("Modell entladen."); show("uebersicht", true); }));
  clearInterval(refreshTimer);
  refreshTimer = setInterval(() => { if (current === "uebersicht" && !document.hidden) show("uebersicht", true); }, 20000);
}

/* ------------------------------------------------------------ Gehirn & Modell */
const usd = (n) => "$" + dec(n.toFixed(2));
/* ------------------------------------------------------------ Anbieter & Routing (PK4) */
// Schlüssel werden nie angezeigt, nur „gesetzt“. Speichern geht wie überall über Vorschau und Sicherung (change).
// Modelllisten kommen live von der /models-API des Anbieters (Zeitlimit, Cache), Fehler stehen so da, wie sie kamen.
async function viewProviders(view) {
  const p = await api("/api/providers");
  const models = {};   // Ziel -> geladene Modell-IDs (für die Auswahllisten im Routing)
  const tgOpts = (sel) => `<option value="">(keine Regel)</option>` + p.targets.map((t) =>
    `<option value="${esc(t.id)}" ${t.id === sel ? "selected" : ""}>${esc(t.label)}${t.cloud ? " · Cloud" : " · lokal"}</option>`).join("");
  const keyCell = (id, set, hint) => `<span class="inline"><span class="tag ${set ? "cyan" : ""}">${set ? "gesetzt" : "nicht gesetzt"}</span>
      <input class="mono grow" type="password" autocomplete="off" spellcheck="false" data-key="${esc(id)}" placeholder="${esc(hint || "")}">
      <button class="btn ghost small" type="button" data-keysave="${esc(id)}">Speichern …</button>
      ${set ? `<button class="btn ghost small" type="button" data-keydel="${esc(id)}">Entfernen …</button>` : ""}</span>`;
  const applies = { hermes: "in Hermes wirksam", brain: "über Gehirn-Modus (Modell & Fallback)", stored: "gespeichert, noch nicht wirksam" };
  const roleRow = (r) => `<tr><td>${esc(r.label)}</td><td class="small muted">${esc(applies[r.applies])}</td>
      <td><select data-rt="${esc(r.role)}">${tgOpts(r.rule?.target)}</select></td>
      <td><input class="mono" data-rm="${esc(r.role)}" list="dl-${esc(r.rule?.target || "")}" value="${esc(r.rule?.model || "")}" spellcheck="false"></td>
      <td class="small mono">${r.effective && (r.effective.provider || r.effective.model) ? esc(`${r.effective.provider || "auto"} / ${r.effective.model || "-"}`) : "-"}</td></tr>`;
  const fbRow = (f, i) => `<div class="inline mt" data-fbrow="${i}"><select data-ft="${i}">${tgOpts(f?.target)}</select>
      <input class="mono grow" data-fm="${i}" list="dl-${esc(f?.target || "")}" value="${esc(f?.model || "")}" spellcheck="false"></div>`;
  setHTML(view, `
    <div class="panel span-12"><h3>Cloud-Anbieter</h3>
      <p class="hint">Nur offizielle API-Schlüssel. Kosten fallen beim Anbieter nach Verbrauch an; ein Chat-Abo (z. B. ChatGPT Plus) gilt hier nicht.</p>
      <div class="rows">${p.catalog.map((c) => `<div class="row"><div class="grow">
        <div class="title">${esc(c.label)} <span class="muted small mono" data-noi18n>${esc(c.key_env)}</span></div>
        <div class="meta">${esc(c.access)}</div><div class="meta">Schnittstelle: ${esc(c.native)}</div>
        <div class="mt">${keyCell(c.id, c.key_set, c.key_hint)}</div>
        <div class="small mt" data-mres="${esc(c.id)}"></div></div>
        <button class="btn ghost small" type="button" data-models="${esc(c.id)}">Modelle laden</button></div>`).join("")}</div></div>
    <div class="panel span-12"><h3>Eigene Endpunkte (OpenAI-kompatibel)</h3>
      <p class="hint">Weitere Server mit /v1/models und /v1/chat/completions, z. B. LocalAI, vLLM oder ein Anbieter mit OpenAI-Schnittstelle. Das lokale Gehirn steht unter „Modell & Fallback“.</p>
      <div class="rows">${p.endpoints.length ? p.endpoints.map((e) => `<div class="row"><div class="grow">
        <div class="title">${esc(e.label)} <span class="tag">${e.cloud ? "Cloud" : "Heimnetz"}</span></div>
        <div class="meta mono" data-noi18n>${esc(e.url)}</div>
        ${e.key_env ? `<div class="mt">${keyCell(e.id, e.key_set, "")}</div>` : `<div class="meta">ohne Schlüssel</div>`}
        <div class="small mt" data-mres="${esc(e.id)}"></div></div>
        <span class="inline"><button class="btn ghost small" type="button" data-models="${esc(e.id)}">Modelle laden</button>
        <button class="btn ghost small" type="button" data-epdel="${esc(e.name)}">Austragen …</button></span></div>`).join("") : `<div class="empty">Noch keine eigenen Endpunkte.</div>`}</div>
      <div class="grid2 mt"><label class="field"><span>Name (für die Konfiguration)</span><input id="epName" class="mono" placeholder="localai" spellcheck="false"></label>
        <label class="field"><span>Anzeigename</span><input id="epLabel" placeholder="LocalAI im Keller"></label></div>
      <label class="field"><span>Adresse</span><input id="epUrl" class="mono" placeholder="http://192.168.1.50:8080/v1" spellcheck="false"></label>
      <label class="small"><input type="checkbox" id="epKey"> Server verlangt einen API-Schlüssel</label>
      <div class="inline mt"><span class="grow"></span><button class="btn primary" type="button" id="epSave">Eintragen …</button></div></div>
    <div class="panel span-12"><h3>Modellrouting</h3>
      <p class="hint">Welches Modell für welche Aufgabe. In Hermes wirksam sind heute Subagenten, Zusammenfassungen und die Fallback-Kette; die anderen Rollen werden gespeichert und später vom Coding-Bereich genutzt. Es gibt keine automatische Wahl: Cloud-Ziele musst du ausdrücklich bestätigen.</p>
      ${p.problem ? `<div class="note warn">${esc(p.problem)}</div>` : ""}
      <table><thead><tr><th>Aufgabe</th><th>Wirkung</th><th>Ziel</th><th>Modell</th><th>Heute in Hermes</th></tr></thead>
        <tbody>${p.roles.map(roleRow).join("")}</tbody></table>
      <h3 class="mt">Fallback-Kette <span class="muted small">(der Reihe nach, wenn das Hauptmodell nicht antwortet; leer = wie im Gehirn-Modus)</span></h3>
      <div id="fbRows">${[0, 1, 2, 3, 4].map((i) => fbRow(p.fallback[i], i)).join("")}</div>
      <div id="dls"></div>
      <div class="note warn mt" id="cloudNote" hidden></div>
      <label class="small mt"><input type="checkbox" id="rtCloud"> Ich weiß, dass bei Cloud-Zielen Gesprächstexte an diese Anbieter gehen.</label>
      <div class="inline mt"><span class="grow"></span><button class="btn primary" type="button" id="rtSave">Übernehmen …</button></div></div>`);
  const reload = () => show("anbieter", true);
  const dls = () => setHTML($("#dls", view), Object.entries(models).map(([t, ms]) =>
    `<datalist id="dl-${esc(t)}">${ms.map((m) => `<option value="${esc(m.id)}">${m.free ? "kostenlos" : ""}</option>`).join("")}</datalist>`).join(""));
  // Datalist folgt dem gewählten Ziel
  $$("select[data-rt], select[data-ft]", view).forEach((s) => s.addEventListener("change", () => {
    const inp = s.dataset.rt ? $(`input[data-rm="${s.dataset.rt}"]`, view) : $(`input[data-fm="${s.dataset.ft}"]`, view);
    inp.setAttribute("list", "dl-" + s.value);
  }));
  $$("[data-models]", view).forEach((b) => b.onclick = () => busy(b, async () => {
    const id = b.dataset.models, out = $(`[data-mres="${id}"]`, view);
    const r = await api("/api/providers/models", { method: "POST", body: { target: id, refresh: true } });
    if (!r.ok) { setHTML(out, `<span class="danger-text">${esc(r.error || "Fehler")}</span>`); return; }
    models[id] = r.models; dls();
    const free = r.models.filter((m) => m.free).length;
    setHTML(out, `<details><summary>${esc(T("{0} Modelle", [r.models.length]))}${free ? " · " + esc(T("{0} kostenlos", [free])) : ""}</summary>
      <div class="mono small" data-noi18n>${r.models.slice(0, 400).map((m) => esc(m.id) + (m.context ? ` (${esc(m.context)})` : "")).join("<br>")}</div></details>`);
  }));
  $$("[data-keysave]", view).forEach((b) => b.onclick = () => {
    const id = b.dataset.keysave, inp = $(`input[data-key="${id}"]`, view);
    change(() => api("/api/providers/key", { method: "POST", body: { provider: id, value: inp.value } }), reload);
    inp.value = "";
  });
  $$("[data-keydel]", view).forEach((b) => b.onclick = () =>
    change(() => api("/api/providers/key", { method: "POST", body: { provider: b.dataset.keydel, remove: true } }), reload));
  $$("[data-epdel]", view).forEach((b) => b.onclick = () =>
    change(() => api("/api/providers/endpoint", { method: "POST", body: { name: b.dataset.epdel, remove: true } }), reload));
  $("#epSave", view).onclick = () => change(() => api("/api/providers/endpoint", { method: "POST", body: {
    name: $("#epName", view).value.trim(), label: $("#epLabel", view).value.trim(), url: $("#epUrl", view).value.trim(),
    with_key: $("#epKey", view).checked } }), reload);
  $("#rtSave", view).onclick = (e) => busy(e.target, async () => {
    const roles = {}, fallback = [];
    for (const s of $$("select[data-rt]", view)) {
      const m = $(`input[data-rm="${s.dataset.rt}"]`, view).value.trim();
      if (s.value && m) roles[s.dataset.rt] = { target: s.value, model: m };
    }
    for (const s of $$("select[data-ft]", view)) {
      const m = $(`input[data-fm="${s.dataset.ft}"]`, view).value.trim();
      if (s.value && m) fallback.push({ target: s.value, model: m });
    }
    let r;
    try { r = await api("/api/providers/routing", { method: "POST", body: { roles, fallback, confirm_cloud: $("#rtCloud", view).checked } }); }
    catch (err) { const n = $("#cloudNote", view); n.textContent = err.message; n.hidden = false; return; }
    $("#cloudNote", view).hidden = true;
    if (r.preview) change(async () => r, reload); else { toast("Gespeichert. In Hermes ändert sich nichts."); reload(); }
  });
}

async function viewModel(view) {
  const [m, br] = await Promise.all([api("/api/models"), api("/api/brain")]);
  const cur = br.local_model || m.model.default || "";
  const opts = [...new Set([cur, ...m.ollama].filter(Boolean))].map((n) => `<option ${n === cur ? "selected" : ""} value="${esc(n)}">${esc(n)}${m.sizes[n] ? ` (${fmtBytes(m.sizes[n])})` : ""}</option>`).join("");
  const modes = [
    ["local", "Lokal", "Nur das lokale Modell auf deinem PC. Keine Cloud. Ist der PC aus, meldet NUORB „Gehirn offline“."],
    ["auto", "Automatisch", "Zuerst das lokale Modell auf dem PC; antwortet es nicht, übernimmt Claude."],
    ["remote", "Remote", "Nur Claude. Der PC und seine Grafikkarte werden geschont."]];
  const claudeCards = (name, sel) => Object.entries(br.models).map(([id, c]) => `<label class="choice small-choice">
      <input type="radio" name="${esc(name)}" value="${esc(id)}" ${id === sel ? "checked" : ""}><span class="c-title">${esc(c.name)}</span>
      <span class="c-sub">${usd(c.in)} Eingabe / ${usd(c.out)} Ausgabe pro Mio. Token</span><span class="c-sub muted">${esc(c.hint)}</span></label>`).join("");
  setHTML(view, `
    <div class="panel span-12"><div class="panel-head"><h3>Gehirn-Modus</h3><span class="tag cyan">aktiv: ${esc(br.label)} · ${esc(br.models[br.active_model]?.name || br.active_model || "")}${br.mode === "auto" ? " (Ausweich: " + esc(br.models[br.fallback_model]?.name || "") + ")" : ""}</span></div>
      <div class="choices">${modes.map(([v, t, h]) => `<label class="choice"><input type="radio" name="bmode" value="${v}" ${br.mode === v ? "checked" : ""}>
        <span class="c-title">${t}${br.mode === v ? ' <span class="tag cyan">aktiv</span>' : ""}</span><span class="c-sub">${h}</span>${v !== "local" && !br.anthropic_key ? `<span class="c-sub muted">${esc(T("Braucht einen Anthropic-Schlüssel."))}</span>` : ""}</label>`).join("")}</div>
      <div id="pickRemote"><h3 class="mt">Remote-Hauptmodell <span class="muted small">(antwortet bei Remote auf alles)</span></h3>
        <div class="choices">${claudeCards("bremote", br.remote_model)}</div></div>
      <div id="pickFallback"><h3 class="mt">Ausweich-Modell <span class="muted small">(bei Automatisch, wenn der PC nicht antwortet)</span></h3>
        <div class="choices">${claudeCards("bfallback", br.fallback_model)}</div></div>
      <div class="note danger mt" id="keyNeeded" hidden role="status">Für Remote und Automatisch braucht NUORB einen Anthropic-Schlüssel. Bitte zuerst unten eintragen. <button class="btn ghost small" type="button" id="keyGo">Zum Schlüsselfeld</button></div>
      <div class="note warn mt" id="privacyNote">Datenschutz: Bei Remote und beim Ausweichen auf Claude gehen die Gesprächstexte an Anthropic (USA). Audio, Spracherkennung und Sprachausgabe bleiben lokal.</div>
      <p class="hint small mt">Umschalten wirkt ab der nächsten Frage, ohne Neustart und ohne PC-Last. Auch am Smartphone umschaltbar (Einstellungen oder Sprachbefehl).</p>
      <div class="inline mt"><span class="muted small">Anthropic-Schlüssel: ${br.anthropic_key ? `<b>${esc(br.anthropic_key)}</b>` : `<button type="button" class="linkbtn" id="akeyFocus">nicht gesetzt</button>`}</span><span class="grow"></span>
        <button class="btn ghost small" id="fbCheck">Prüfen</button><button class="btn ghost small" id="fbLive" title="Eine Mini-Anfrage an Claude">Live prüfen (&lt; 0,1 Cent)</button>
        <button class="btn primary" id="brainSave">Übernehmen …</button></div>
      <pre class="out mt" id="fbOut" hidden></pre>
      <label class="field mt" for="akey"><span>${br.anthropic_key ? "Anthropic-Schlüssel ersetzen" : "Anthropic-Schlüssel eintragen"}</span>
        <span class="inline"><input id="akey" class="mono grow" type="password" autocomplete="off" spellcheck="false" placeholder="sk-ant-…">
          <button class="btn ghost" type="button" id="akeySave">Speichern …</button>${br.anthropic_key ? '<button class="btn ghost" type="button" id="akeyDel">Löschen …</button>' : ""}</span>
        <small>Von console.anthropic.com. Wird nie angezeigt, nur ob er gesetzt ist. Danach „Live prüfen“.</small><small class="danger-text" id="akeyMsg" role="alert"></small></label></div>
    <div class="panel span-7"><h3>Lokales Modell</h3>
      ${br.mode === "remote" ? `<div class="note">Im Modus Remote ruht das lokale Modell. Diese Auswahl gilt wieder, sobald du auf Lokal oder Automatisch stellst.</div><br>` : ""}
      <label class="field"><span>Server-Typ</span><select id="lType">
        <option value="ollama" ${m.llm_type !== "openai" ? "selected" : ""}>Ollama</option>
        <option value="openai" ${m.llm_type === "openai" ? "selected" : ""}>${esc(T("OpenAI-kompatibel (llama.cpp, vLLM, LM Studio …)"))}</option></select></label>
      <label class="field"><span>Adresse</span><span class="inline"><input id="oUrl" class="mono grow" value="${esc(m.ollama_url || "")}" spellcheck="false"><button class="btn ghost" id="oTest" type="button">Verbindung testen</button></span>
        <small id="oHint"></small></label>
      <label class="field" id="lKeyF"><span>API-Key (optional)</span><input id="lKey" type="password" autocomplete="off" placeholder="${esc(m.api_key_set ? T("hinterlegt, leer lassen = unverändert") : T("nur wenn der Server einen verlangt"))}">
        ${m.api_key_set ? `<label class="small muted"><input type="checkbox" id="lKeyClr"> ${esc(T("Gespeicherten Key entfernen"))}</label>` : ""}</label>
      <div id="oRes" class="small"></div>
      <label class="field"><span>Modell auf dem Server (<span data-noi18n id="oSrv">${esc(m.llm_server || "Ollama")}</span> <span id="oState">${m.online ? "erreichbar" : "nicht erreichbar"}</span>)</span><select id="mDefault" ${br.mode === "remote" ? "disabled" : ""}>${opts}</select></label>
      <div id="lHelp" class="note small" hidden>Für Tool-Aufrufe: llama.cpp mit <code>--jinja</code> starten, vLLM mit <code>--enable-auto-tool-choice --tool-call-parser …</code>. NuOrb braucht mindestens 64k Kontext: llama.cpp <code>-c 65536</code>, vLLM <code>--max-model-len 65536</code>.
        <br><button class="btn small ghost mt" id="lTools" type="button">Werkzeuge prüfen</button> <span id="lToolsRes"></span></div><br>
      <div class="grid2">
        <label class="field"><span>Kontextlänge (Token)</span><input id="mCtx" type="number" min="64000" max="1048576" step="any" value="${esc(m.model.context_length || "")}"><small>64k = 65536. Mehr Kontext braucht mehr VRAM. NuOrb braucht mindestens 64k.</small></label>
        <label class="field"><span>Denktiefe (global)</span><select id="mReason">${["none", "low", "medium", "high"].map((r) => `<option ${r === m.reasoning ? "selected" : ""} value="${r}">${{ none: "aus", low: "niedrig", medium: "mittel", high: "hoch" }[r]}</option>`).join("")}</select>
          <small>Sprachfragen vom Smartphone denken immer ohne, das hält die Antwort schnell.</small></label></div>
      <div class="note warn">Modelle, die nicht in den Grafikspeicher passen, machen den PC träge.</div><br>
      <button class="btn primary" id="saveModel">Speichern …</button></div>
    <div class="panel span-5"><h3>Projekt-Claude</h3>
      <p class="hint">Claude Code für Programmier-Aufträge („NUORB, frag Claude …“). Kosten fallen nur bei Nutzung an.</p>
      ${br.projekt ? `<div class="choices one">${claudeCards("pclaude", br.projekt)}</div><br><button class="btn primary" id="pcSave">Übernehmen …</button>` : `<div class="note">Projekt-Claude ist nicht eingerichtet.</div>`}</div>`);
  const upd = () => {
    const md = $("input[name=bmode]:checked", view)?.value;
    $("#pickRemote").hidden = md !== "remote"; $("#pickFallback").hidden = md !== "auto"; $("#privacyNote").hidden = md === "local";
    // Ohne Schlüssel würde „Übernehmen“ abgelehnt: das vorher sagen statt nur kurz per Meldung
    const noKey = md !== "local" && !br.anthropic_key;
    $("#keyNeeded").hidden = !noKey; $("#brainSave").disabled = noKey;
  };
  // Anthropic-Schlüssel direkt hier: gleiche Prüfung wie in der Einrichtung, Speichern über Vorschau und Sicherung
  const akeyFocus = () => { const i = $("#akey"); i.scrollIntoView({ block: "center" }); i.focus(); };
  $("#keyGo").onclick = akeyFocus;
  if ($("#akeyFocus")) $("#akeyFocus").onclick = akeyFocus;
  $("#akeySave").onclick = () => {
    const v = $("#akey").value.trim();
    if (!/^sk-ant-[A-Za-z0-9_-]{20,300}$/.test(v)) { $("#akeyMsg").textContent = T("Das sieht nicht wie ein Anthropic-Schlüssel aus (sk-ant-…)."); $("#akey").focus(); return; }
    $("#akeyMsg").textContent = "";
    change(() => api("/api/env/save", { method: "POST", body: { name: "ANTHROPIC_API_KEY", value: v } }), () => show("modell"));
  };
  if ($("#akeyDel")) $("#akeyDel").onclick = () => change(() => api("/api/env/save", { method: "POST", body: { name: "ANTHROPIC_API_KEY", remove: true } }), () => show("modell"));
  $$("input[name=bmode]", view).forEach((r) => r.onchange = upd); upd();
  $("#brainSave").onclick = () => change(() => api("/api/brain/save", { method: "POST", body: { mode: $("input[name=bmode]:checked", view).value, remote_model: $("input[name=bremote]:checked", view)?.value, fallback_model: $("input[name=bfallback]:checked", view)?.value } }), () => { show("modell"); pollStatus(); });
  const lt = () => $("#lType").value;
  const typeUi = () => {
    const o = lt() === "openai";
    $("#oUrl").placeholder = o ? "http://192.168.1.50:8080" : "http://192.168.1.50:11434";
    $("#oHint").textContent = o ? T("Basis-Adresse des Servers, ohne /v1. Port angeben: llama.cpp 8080, vLLM 8000, LM Studio 1234, LocalAI 8080.")
      : T("Adresse des PCs mit Ollama im Heimnetz. Ohne Port wird 11434 angenommen.");
    $("#lKeyF").hidden = !o && !m.api_key_set; $("#lHelp").hidden = !o;
  };
  $("#lType").onchange = typeUi; typeUi();
  const llmBody = () => ({ type: lt(), url: $("#oUrl").value, api_key: $("#lKey").value, api_key_clear: !!($("#lKeyClr") && $("#lKeyClr").checked) });
  $("#oTest").onclick = (e) => busy(e.target, async () => {
    const res = $("#oRes");
    try {
      const r = await api("/api/llm/test", { method: "POST", body: llmBody() });
      if (r.base) $("#oUrl").value = r.base;
      const warn = r.warn ? `<div class="note warn">${esc(r.warn)}</div>` : "";
      const fw = r.firewall ? `<div class="note small"><b>Firewall auf dem LLM-Rechner freigeben</b> (Port <span data-noi18n>${esc(r.firewall.port)}</span> für diesen NuOrb-Server <span data-noi18n>${esc(r.firewall.ip)}</span>):
        <div class="muted">Linux (ufw):</div><pre class="code mono">${esc(r.firewall.ufw)}</pre>
        <div class="muted">Linux (firewalld):</div><pre class="code mono">${esc(r.firewall.firewalld)}</pre>
        <div class="muted">Windows (PowerShell als Administrator):</div><pre class="code mono">${esc(r.firewall.windows)}</pre>
        <div class="muted">Außerdem muss der Server im Netz lauschen: llama.cpp/vLLM mit --host 0.0.0.0, Ollama mit OLLAMA_HOST=0.0.0.0.</div></div>` : "";
      if (!r.ok) { setHTML(res, `<div class="note danger">${esc(r.error)}</div>${fw}${warn}`); $("#oState").textContent = T("nicht erreichbar"); return; }
      const facts = [r.version && `${r.server} ${r.version}`, !r.version && r.server, (r.models.length === 1 ? T("1 Modell") : T("{0} Modelle", [r.models.length])), r.ctx && T("Kontext {0}", [r.ctx])].filter(Boolean).join(" · ");
      setHTML(res, `<div class="note">${dot(true)} <span data-noi18n>${esc(T("Erkannt:"))} ${esc(facts)}</span></div>${warn}`);
      $("#oSrv").textContent = r.server;
      const keep = r.models.includes($("#mDefault").value) ? $("#mDefault").value : r.models[0] || $("#mDefault").value;
      setHTML($("#mDefault"), [...new Set([keep, ...r.models].filter(Boolean))].map((n) => `<option ${n === keep ? "selected" : ""} value="${esc(n)}">${esc(n)}${r.sizes && r.sizes[n] ? ` (${fmtBytes(r.sizes[n])})` : ""}</option>`).join(""));
      $("#oState").textContent = T("erreichbar");
    } catch (ex) { setHTML(res, `<div class="note danger">${esc(ex.message)}</div>`); $("#oState").textContent = T("nicht erreichbar"); }
  });
  $("#lTools").onclick = (e) => busy(e.target, async () => {
    const r = await api("/api/llm/tools", { method: "POST", body: { ...llmBody(), model: $("#mDefault").value } });
    setHTML($("#lToolsRes"), r.ok ? `${dot(true)} ${esc(T("Tool-Aufrufe funktionieren."))}` : `<span class="dot" data-ok="warn"></span> ${esc(T(r.error || ""))} ${esc(T("Startoptionen oben prüfen."))}`);
  });
  $("#saveModel").onclick = () => change(() => api("/api/models/save", { method: "POST", body: { llm_type: lt(), url: $("#oUrl").value, api_key: $("#lKey").value, api_key_clear: !!($("#lKeyClr") && $("#lKeyClr").checked), ...(br.mode === "remote" ? {} : { default: $("#mDefault").value }), context_length: $("#mCtx").value ? +$("#mCtx").value : null, reasoning: $("#mReason").value } }), () => show("modell"));
  if ($("#pcSave")) $("#pcSave").onclick = () => change(() => api("/api/brain/projekt", { method: "POST", body: { model: $("input[name=pclaude]:checked", view).value } }), () => show("modell"));
  const check = (live) => (e) => busy(e.target, async () => { const o = $("#fbOut"); o.hidden = false; o.textContent = T("Prüfe …"); const r = await api("/api/models/check", { method: "POST", body: { live } }); o.textContent = (r.ok ? T("✓ Nutzbar") : T("✗ Probleme gefunden")) + (r.notes || []).map((n) => "\nℹ " + T(n)).join("") + "\n\n" + r.output; });
  $("#fbCheck").onclick = check(false); $("#fbLive").onclick = check(true);
}

/* ------------------------------------------------------------ Persoenlichkeit */
async function viewPersona(view) {
  const p = await api("/api/persona");
  setHTML(view, `
    <div class="panel span-7"><div class="panel-head"><h3>SOUL.md: Identität von Hermes/NUORB</h3><span class="counter" id="soulCount"></span></div>
      <p class="hint">Steht an erster Stelle im System-Prompt und gilt überall (Smartphone, Zeitpläne, Chat).</p>
      <textarea id="soul" class="mono" rows="18" spellcheck="true">${esc(p.soul)}</textarea><br><br>
      <button class="btn primary" id="saveSoul">Speichern …</button></div>
    <div class="panel span-5"><h3>Sprach-Persona am Smartphone</h3>
      <p class="hint">Zusätzliche Anweisungen nur für Sprachgespräche über das Smartphone (kurz, gesprochen, ohne Markdown). Leer lassen = Standard der Oberfläche.</p>
      ${p.ui_supported ? "" : `<div class="note warn">Die Smartphone-Oberfläche liest diese Einstellung noch nicht (Datei ui.json fehlt). Sie wird beim Speichern angelegt.</div><br>`}
      <textarea id="uiPersona" rows="12">${esc(p.ui_persona || "")}</textarea><br><br>
      <button class="btn primary" id="saveUiPersona">Speichern …</button>
      <div class="note small">Jede Änderung an der Persönlichkeit macht die erste Antwort danach einmalig ~8 s langsamer (Prompt-Cache).</div></div>
    <div class="panel span-7"><h3>Name des Assistenten</h3>
      <p class="hint">So sprichst du ihn an. Das Weckwort bleibt „${esc(p.wake_phrase)}“.</p>
      <div class="inline"><input id="asName" maxlength="24" value="${esc(p.assistant_name)}" pattern="[A-Za-zÄÖÜäöüß][A-Za-zÄÖÜäöüß0-9 .\-]{0,23}"><button class="btn primary" id="saveName">Speichern …</button></div>
      <p class="hint small">1-24 Zeichen: mit einem Buchstaben beginnen, danach Buchstaben, Ziffern, Leerzeichen, Punkt oder Bindestrich. Standard: ${esc(p.brand_name)}.</p></div>
    <div class="panel span-5"><h3>Begrüßung</h3>
      <p class="hint">${p.onboarded ? "Die Begrüßung ist erledigt." : "Beim nächsten Öffnen der Oberfläche stellt sich der Assistent vor."}</p>
      <button class="btn ghost" id="redoOnboard" ${p.onboarded ? "" : "disabled"}>Begrüßung beim nächsten Öffnen wiederholen …</button>
      <p class="muted small mt">Marke ${esc(p.brand_name)} · Weckwort „${esc(p.wake_phrase)}“ · Sprache ${esc(p.ui_lang)} (fest eingestellt)</p></div>`);
  const cnt = () => { $("#soulCount").textContent = `${$("#soul").value.length} Zeichen`; };
  $("#soul").addEventListener("input", cnt); cnt();
  $("#saveSoul").onclick = () => change(() => api("/api/persona/save", { method: "POST", body: { soul: $("#soul").value } }), () => show("persona"));
  $("#saveName").onclick = () => change(() => api("/api/persona/save", { method: "POST", body: { assistant_name: $("#asName").value } }), () => show("persona"));
  $("#redoOnboard").onclick = () => change(() => api("/api/persona/save", { method: "POST", body: { onboarded: false } }), () => show("persona"));
  $("#saveUiPersona").onclick = () => change(() => api("/api/persona/save", { method: "POST", body: { ui_persona: $("#uiPersona").value } }), () => show("persona"));
}

/* ------------------------------------------------------------ Gedaechtnis */
async function viewMemory(view) {
  const m = await api("/api/memory");
  const block = (key, title, hint) => `<div class="panel span-6"><div class="panel-head"><h3>${title}</h3><span class="counter" id="cnt-${key}"></span></div>
      <p class="hint">${hint}${m.enabled[key] ? "" : " <b>(in der Konfiguration abgeschaltet)</b>"}</p>
      <div class="list-edit" id="list-${key}">${m[key].map((e) => memItem(e)).join("")}</div><br>
      <div class="inline"><button class="btn ghost small" data-add="${key}">+ Eintrag</button><span class="grow"></span><button class="btn primary small" data-save="${key}">Speichern …</button></div></div>`;
  const memItem = (t = "") => `<div class="item"><textarea rows="2">${esc(t)}</textarea><button class="icon-btn" data-del title="Entfernen">✕</button></div>`;
  setHTML(view, block("memory", "Notizen von NUORB (MEMORY.md)", "Fakten zur Umgebung, Abläufe, Gelerntes.") + block("user", "Über dich (USER.md)", "Vorlieben, Gewohnheiten, wie du angesprochen werden willst."));
  for (const key of ["memory", "user"]) {
    const list = $(`#list-${key}`), lim = m.limits[key];
    const upd = () => { const n = $$("textarea", list).reduce((a, t) => a + t.value.trim().length, 0) + Math.max(0, $$("textarea", list).length - 1) * 3; const c = $(`#cnt-${key}`); c.textContent = `${n} / ${lim} Zeichen`; c.toggleAttribute("data-over", n > lim); };
    const wire = () => { $$("[data-del]", list).forEach((b) => b.onclick = () => { b.parentNode.remove(); upd(); }); $$("textarea", list).forEach((t) => t.oninput = upd); upd(); };
    wire();
    $(`[data-add=${key}]`).onclick = () => { list.insertAdjacentHTML("beforeend", memItem()); wire(); $$("textarea", list).pop().focus(); };
    $(`[data-save=${key}]`).onclick = () => change(() => api("/api/memory/save", { method: "POST", body: { which: key, entries: $$("textarea", list).map((t) => t.value) } }), () => show("gedaechtnis"));
  }
}

/* ------------------------------------------------------------ Skills */
let skillFilter = { q: "", cat: "", only: "" };
async function viewSkills(view) {
  const d = await api("/api/skills");
  actions(`<button class="btn primary" id="newSkill">+ Neuer Skill</button>`).querySelector("#newSkill").onclick = () => skillEditor(null, d.categories);
  const on = d.items.filter((s) => s.enabled).length;
  setHTML(view, `<div class="panel span-12">
      <div class="toolbar"><input id="sq" placeholder="Suchen …" value="${esc(skillFilter.q)}">
        <select id="scat"><option value="">Alle Kategorien</option>${d.categories.map((c) => `<option ${c === skillFilter.cat ? "selected" : ""}>${esc(c)}</option>`).join("")}</select>
        <select id="sonly"><option value="">Alle</option><option value="on">Nur aktive</option><option value="off">Nur deaktivierte</option><option value="own">Nur eigene</option></select>
        <span class="grow"></span><span class="tag cyan">${on} von ${d.items.length} aktiv</span></div>
      ${d.truncated ? `<div class="note warn">Es gibt sehr viele Skills. Die Liste zeigt nur die ersten 500.</div>` : ""}
      <div class="skill-grid" id="sgrid"></div></div>`);
  $("#sonly").value = skillFilter.only;
  const draw = () => {
    const q = skillFilter.q.toLowerCase();
    const items = d.items.filter((s) => (!skillFilter.cat || s.category === skillFilter.cat) && (!q || (s.name + s.description + s.tags.join(" ")).toLowerCase().includes(q))
      && (!skillFilter.only || (skillFilter.only === "on" ? s.enabled : skillFilter.only === "off" ? !s.enabled : s.own)));
    setHTML($("#sgrid"), items.map((s) => `<div class="skill" ${s.enabled ? "" : "data-off"}>
        <div class="top"><div class="grow"><div class="name">${esc(s.name)}</div><div class="meta muted small">${esc(s.category || "-")}${s.version ? " · v" + esc(s.version) : ""}</div></div>${sw("skill:" + s.name, s.enabled, `data-name="${esc(s.name)}"`)}</div>
        <div class="d">${esc(s.description)}</div>
        ${s.mcp ? `<div class="meta small">${s.mcp_enabled == null ? `<span class="tag">Werkzeuge nicht eingerichtet</span>` : s.mcp_enabled === s.enabled ? `<span class="tag cyan">mit Werkzeug ${esc(s.mcp_present.join(" + "))}</span>` : `<span class="tag amber">Werkzeuge ${s.mcp_enabled === "gemischt" ? "teils an" : s.mcp_enabled ? "an" : "aus"} · Schalter gleicht an</span>`}${s.access == null ? "" : s.access ? ' <span class="tag cyan">Zugang hinterlegt</span>' : ' <span class="tag amber">Kein Zugang hinterlegt, nur Lesen</span>'}</div>` : ""}
        <div class="foot">${s.own ? '<span class="tag cyan">eigener</span>' : ""}${s.tags.slice(0, 3).map((t) => `<span class="tag">${esc(t)}</span>`).join("")}<span class="grow"></span>
          ${s.probe ? `<button class="btn small ghost" data-probe="${esc(s.name)}">Testen</button>` : ""}${s.editable ? `<button class="btn small ghost" data-edit="${esc(s.dir)}">Bearbeiten</button>` : ""}${s.own ? `<button class="btn small danger" data-del="${esc(s.dir)}">Löschen</button>` : ""}</div></div>`).join("") || `<div class="empty">Keine Skills gefunden.</div>`);
    $$("[data-sw]", $("#sgrid")).forEach((c) => c.onchange = () => { const want = c.checked; c.checked = !want; change(() => api("/api/skills/toggle", { method: "POST", body: { name: c.dataset.name, enabled: want } }), () => show("skills")); });
    $$("[data-probe]", $("#sgrid")).forEach((b) => b.onclick = () => {
      const sk = d.items.find((x) => x.name === b.dataset.probe), LBL = { wetter: "Wetter", heizung: "Heizung", raeume: "Räume", klima: "Klima", energie: "Strom" };
      openModal({ title: `Test: ${sk.name}`, buttons: [{ label: "Schließen", onClick: closeModal }],
        bodyHTML: `<p class="muted small">Nur lesend: fragt die aktuellen Werte ab und zeigt den Satz, den NUORB sprechen würde.</p>
          <div class="inline">${sk.probe.map((t) => `<button class="btn small ghost" data-topic="${esc(t)}">${esc(LBL[t] || t)}</button>`).join("")}</div><div id="probeOut"><br><div class="empty">Thema wählen.</div></div>` });
      $$("[data-topic]", $("#modalBody")).forEach((t) => t.onclick = () => busy(t, async () => {
        const r = await api("/api/skills/probe", { method: "POST", body: { name: sk.name, topic: t.dataset.topic } });
        setHTML($("#probeOut"), `<br><p>${esc(r.sentence || "Keine Antwort.")}</p>${r.ok ? "" : `<pre class="mono small">${esc(r.output)}</pre>`}`);
      }));
    });
    $$("[data-edit]", $("#sgrid")).forEach((b) => b.onclick = () => skillEditor(b.dataset.edit, d.categories));
    $$("[data-del]", $("#sgrid")).forEach((b) => b.onclick = () => change(() => api("/api/skills/delete", { method: "POST", body: { dir: b.dataset.del } }), () => show("skills")));
  };
  $("#sq").oninput = (e) => { skillFilter.q = e.target.value; draw(); };
  $("#scat").onchange = (e) => { skillFilter.cat = e.target.value; draw(); };
  $("#sonly").onchange = (e) => { skillFilter.only = e.target.value; draw(); };
  draw();
}
async function skillEditor(dir, cats) {
  if (dir) {
    const c = await api(`/api/skills/content?dir=${encodeURIComponent(dir)}`);
    openModal({ file: `Skill ${dir}`, title: "Skill bearbeiten", bodyHTML: `<p class="hint">Kompletter Inhalt von SKILL.md inkl. Kopfbereich (name, description).</p><textarea id="skText" class="mono" rows="22">${esc(c.text)}</textarea>`,
      buttons: [{ label: "Abbrechen", cls: "ghost", onClick: closeModal }, { label: "Weiter zur Vorschau", cls: "primary", onClick: () => { const t = $("#skText").value; closeModal(); change(() => api("/api/skills/save", { method: "POST", body: { dir, text: t } }), () => show("skills")); } }] });
    return;
  }
  openModal({ file: "Neuer Skill", title: "Skill eintragen", bodyHTML: `
      <div class="grid2"><label class="field"><span>Name (Kurzname)</span><input id="skName" class="mono" placeholder="z. B. einkaufsliste"></label>
      <label class="field"><span>Kategorie</span><input id="skCat" class="mono" list="skCats" value="nuorb"><datalist id="skCats">${cats.map((c) => `<option value="${esc(c)}">`).join("")}</datalist></label></div>
      <label class="field"><span>Beschreibung: Wann soll NUORB den Skill nutzen?</span><input id="skDesc" placeholder="z. B. Einkaufsliste führen: hinzufügen, vorlesen, leeren."><small>Daran erkennt NUORB, wann der Skill passt. Max. 300 Zeichen.</small></label>
      <label class="field"><span>Anleitung (Markdown)</span><textarea id="skBody" rows="12" placeholder="## Wann nutzen&#10;…&#10;&#10;## Ablauf&#10;1. …"></textarea></label>`,
    buttons: [{ label: "Abbrechen", cls: "ghost", onClick: closeModal }, { label: "Weiter zur Vorschau", cls: "primary", onClick: () => {
      const b = { name: $("#skName").value, category: $("#skCat").value, description: $("#skDesc").value, body: $("#skBody").value };
      closeModal(); change(() => api("/api/skills/save", { method: "POST", body: b }), () => show("skills")); } }] });
}

/* ------------------------------------------------------------ Zeitplaene */
async function viewJobs(view) {
  let d, err = "";
  try { d = await api("/api/jobs"); } catch (e) { err = e.message; d = {}; }
  const jobs = Array.isArray(d) ? d : d.jobs || d.items || [];
  const sched = (j) => typeof j.schedule === "string" ? j.schedule : j.schedule?.display || j.schedule?.expr || j.schedule_display || JSON.stringify(j.schedule || "");
  setHTML(view, `
    <div class="panel span-7"><h3>Geplante Aufgaben</h3>${err ? `<div class="note danger">${esc(err)}</div>` : ""}
      <div class="rows">${jobs.map((j) => { const paused = j.paused || j.enabled === false || j.state === "paused"; return `<div class="row">${dot(paused ? null : true)}
        <div class="grow"><div class="title">${esc(j.name || j.id)}</div><div class="desc">${esc((j.prompt || "").slice(0, 160))}</div>
          <div class="meta mono">${esc(sched(j))}${j.next_run_at ? " · nächster Lauf " + esc(fmtTime(j.next_run_at)) : ""}${j.last_status ? " · zuletzt " + esc(j.last_status) : ""}</div></div>
        <div class="inline"><button class="btn small ghost" data-job="run" data-id="${esc(j.id)}">Jetzt</button>
          <button class="btn small ghost" data-job="${paused ? "resume" : "pause"}" data-id="${esc(j.id)}">${paused ? "Fortsetzen" : "Pausieren"}</button>
          <button class="btn small danger" data-job="delete" data-id="${esc(j.id)}">Löschen</button></div></div>`; }).join("") || `<div class="empty">Noch keine Zeitpläne.</div>`}</div></div>
    <div class="panel span-5"><h3>Neuer Zeitplan</h3>
      <label class="field"><span>Name</span><input id="jName" placeholder="z. B. Morgenbriefing"></label>
      <label class="field"><span>Zeitplan</span><input id="jSched" class="mono" placeholder="0 7 * * 1-5  ·  every 2h  ·  30m"><small>Cron-Ausdruck (Min Std Tag Monat Wochentag), „every 2h“ oder einmalig „30m“.</small></label>
      <label class="field"><span>Auftrag an NUORB</span><textarea id="jPrompt" rows="5" placeholder="Fasse mir das Wetter und meine Termine für heute zusammen."></textarea></label>
      <div class="note small">Zeitpläne laufen ohne Rückfrage: gefährliche Befehle werden dort automatisch abgelehnt (siehe Bestätigungen).</div><br>
      <button class="btn primary" id="jCreate">Anlegen</button></div>`);
  $$("[data-job]", view).forEach((b) => b.onclick = () => busy(b, async () => {
    if (b.dataset.job === "delete" && !await confirmBox("Zeitplan löschen?", "Der Zeitplan wird entfernt. Das lässt sich nicht rückgängig machen.", "Löschen", true)) return;
    await api(`/api/jobs/${encodeURIComponent(b.dataset.id)}/${b.dataset.job}`, { method: "POST", body: {} }); toast("Erledigt."); show("zeitplaene");
  }));
  $("#jCreate").onclick = (e) => busy(e.target, async () => {
    await api("/api/jobs", { method: "POST", body: { name: $("#jName").value, schedule: $("#jSched").value, prompt: $("#jPrompt").value } });
    toast("Zeitplan angelegt."); show("zeitplaene");
  });
}

/* ------------------------------------------------------------ MCP */
/* Freigabe je lokalem Server (mcp-allow.json): im engen Modus läuft nur, was NuOrb gehört oder freigegeben ist */
function mcpApproval(s, mode) {
  if (!s.approval) return "";
  const narrow = mode !== "extended";
  const txt = s.approval === "own" ? "NuOrb-eigener Server, läuft immer"
    : s.approval === "approved" ? (narrow ? "Freigegeben, läuft im engen Modus" : "Freigegeben")
    : narrow ? "Nicht freigegeben, wird beim nächsten Start abgeschaltet" : "Nicht freigegeben (nur im erweiterten Modus nötig)";
  return `<div class="meta small"><span class="tag ${s.approval === "not_approved" && narrow ? "amber" : "cyan"}">${esc(T(txt))}</span></div>`;
}

async function viewMcp(view) {
  const d = await api("/api/mcp");
  setHTML(view, `
    <div class="panel span-7"><h3>Eingetragene Server</h3><div class="rows">${d.items.map((s) => `<div class="row">${sw("mcp:" + s.name, s.enabled, `data-name="${esc(s.name)}"`)}
        <div class="grow"><div class="title">${esc(s.name)}</div><div class="meta mono">${esc(s.url || [s.command, ...s.args].join(" "))}</div>${mcpApproval(s, d.mode)}</div>
        <button class="btn small danger" data-rm="${esc(s.name)}">Entfernen</button></div>`).join("") || `<div class="empty">Keine MCP-Server eingetragen.</div>`}</div></div>
    <div class="panel span-5"><h3>Server eintragen</h3>
      <label class="field"><span>Name</span><input id="mcName" class="mono" placeholder="z. B. homeassistant"></label>
      <label class="field"><span>Art</span><select id="mcType"><option value="url">Entfernt (HTTP-URL)</option><option value="cmd">Lokal (Befehl)</option></select></label>
      <label class="field" id="fUrl"><span>URL</span><input id="mcUrl" class="mono" placeholder="http://homeassistant.local:8123/mcp_server/sse"></label>
      <div id="fCmd" hidden><label class="field"><span>Befehl</span><input id="mcCmd" class="mono" placeholder="npx"></label>
        <label class="field"><span>Argumente (eins pro Zeile)</span><textarea id="mcArgs" class="mono" rows="4"></textarea></label></div>
      <div class="note small">Zugangsdaten für den Server als Variable unter „Schlüssel“ ablegen.</div><br>
      <button class="btn primary" id="mcSave">Weiter zur Vorschau</button></div>`);
  $("#mcType").onchange = (e) => { $("#fUrl").hidden = e.target.value !== "url"; $("#fCmd").hidden = e.target.value === "url"; };
  $$("[data-sw]", view).forEach((c) => c.onchange = () => { const want = c.checked; c.checked = !want; change(() => api("/api/mcp/save", { method: "POST", body: { name: c.dataset.name, action: "toggle", enabled: want } }), () => show("mcp")); });
  $$("[data-rm]", view).forEach((b) => b.onclick = () => change(() => api("/api/mcp/save", { method: "POST", body: { name: b.dataset.rm, action: "remove" } }), () => show("mcp")));
  $("#mcSave").onclick = () => change(() => api("/api/mcp/save", { method: "POST", body: $("#mcType").value === "url"
    ? { name: $("#mcName").value, url: $("#mcUrl").value } : { name: $("#mcName").value, command: $("#mcCmd").value, args: $("#mcArgs").value.split("\n").map((s) => s.trim()).filter(Boolean) } }), () => show("mcp"));
}

/* ------------------------------------------------------------ Smart Home (Home Assistant + ioBroker) */
async function viewSmartHome(view) {
  const sh = await api("/api/smarthome"), a = sh.access, kept = (b) => (b ? T("hinterlegt, leer lassen = unverändert") : "");
  const st = sh.enabled === true ? `<span class="tag cyan">an</span>` : sh.enabled === "gemischt" ? `<span class="tag amber">teils an</span>` : `<span class="tag">aus</span>`;
  const local = sh.brain_mode !== "remote", tsOff = String(sh.tool_search).toLowerCase() === "off";
  if (!sh.installed) { setHTML(view, `<div class="panel span-12"><div class="note">Das Smart-Home-Modul fehlt auf diesem Server.</div></div>`); return; }
  setHTML(view, `
    <div class="panel span-12"><div class="panel-head"><h3>Smart Home</h3>${st}</div>
      <p class="hint">Licht, Steckdosen, Szenen und Sensoren per Sprache. Abfragen gehen direkt; jede Schaltaktion zeigt eine Bestätigungskarte, erst dein Ja schaltet.</p>
      <div class="inline"><span class="small muted">Smart Home aktiv</span>${sw("smarthome", sh.enabled === true, 'id="shOn"')}<span class="grow"></span>
        <button class="btn ghost" id="shTest" ${a.exists && (a.ha_on || a.iob_on) ? "" : "disabled"}>Verbindung testen</button></div>
      <div id="shOut"></div>
      <div class="note ${local && !tsOff ? "warn" : ""} mt">Mit Claude (Remote/Automatisch) funktioniert Smart Home zuverlässig. Mit dem lokalen Modell nur eingeschränkt und nur bei ausgeschalteter Werkzeugsuche (tools.tool_search.enabled: off).
        ${local && !tsOff ? `<br><button class="btn small ghost mt" id="shTsOff">Werkzeugsuche ausschalten …</button>` : ""}</div></div>
    <div class="panel span-6"><div class="panel-head"><h3>Home Assistant</h3>${sw("ha", a.ha_on, 'id="shHaOn"')}</div>
      <label class="field"><span>Adresse</span><input id="shHaUrl" class="mono" value="${esc(a.ha_url)}" placeholder="http://homeassistant.local:8123" spellcheck="false"></label>
      <label class="field"><span>Zugriffstoken (Long-Lived Access Token)</span><input id="shHaTok" type="password" autocomplete="off" placeholder="${esc(kept(a.ha_token))}"><small>Home Assistant → Profil → Sicherheit → Langlebige Zugriffstoken.</small></label></div>
    <div class="panel span-6"><div class="panel-head"><h3>ioBroker</h3>${sw("iob", a.iob_on, 'id="shIobOn"')}</div>
      <label class="field"><span>Adresse (Adapter rest-api, Port 8093)</span><input id="shIobUrl" class="mono" value="${esc(a.iob_url)}" placeholder="http://iobroker.local:8093" spellcheck="false"></label>
      <div class="grid2"><label class="field"><span>Benutzer</span><input id="shIobUser" autocomplete="off" placeholder="${esc(kept(a.iob_user))}"></label>
        <label class="field"><span>Passwort</span><input id="shIobPass" type="password" autocomplete="off" placeholder="${esc(kept(a.iob_pass))}"></label></div>
      <details><summary class="muted small">Stattdessen ein Token verwenden</summary><label class="field"><span>Token</span><input id="shIobTok" type="password" autocomplete="off" placeholder="${esc(kept(a.iob_token))}"><small>OAuth2-Tokens laufen ab. Benutzer und Passwort sind dauerhafter.</small></label></details></div>
    <div class="panel span-12"><div class="inline"><span class="small muted">Zugangsdaten werden wie Schlüssel geschützt gespeichert und nie angezeigt.</span><span class="grow"></span><button class="btn primary" id="shSave">Zugang speichern …</button></div></div>`);
  $("#shSave").onclick = () => change(() => api("/api/smarthome/access", { method: "POST", body: {
    ha_on: $("#shHaOn").checked, ha_url: $("#shHaUrl").value, ha_token: $("#shHaTok").value,
    iob_on: $("#shIobOn").checked, iob_url: $("#shIobUrl").value, iob_user: $("#shIobUser").value, iob_pass: $("#shIobPass").value, iob_token: $("#shIobTok").value } }), () => show("smarthome"));
  $("#shTest").onclick = (e) => busy(e.target, async () => {
    const r = await api("/api/smarthome/test", { method: "POST", body: {} });
    setHTML($("#shOut"), `<div class="note ${!r.ok ? "danger" : /Achtung|nicht erreichbar/.test(r.output || "") ? "warn" : ""} mt">${r.ok ? dot(true) + " " : ""}${esc(r.ok ? T("Verbindung ok:") : T("Verbindung fehlgeschlagen:"))} ${esc(r.output || "")}</div>`);
  });
  $("#shOn").onchange = (e) => { const want = e.target.checked; e.target.checked = !want;
    change(() => api("/api/smarthome/toggle", { method: "POST", body: { enabled: want } }), () => show("smarthome")); };
  if ($("#shTsOff")) $("#shTsOff").onclick = () => change(() => api("/api/config/set", { method: "POST", body: { path: "tools.tool_search.enabled", value: '"off"' } }), () => show("smarthome"));
}

/* ------------------------------------------------------------ Bestaetigungen */
async function viewApprovals(view) {
  const a = await api("/api/approvals");
  const modes = [["manual", "Immer fragen", "Jeder als gefährlich erkannte Befehl braucht dein Ja (empfohlen)."],
    ["smart", "Smart", "Ein Hilfsmodell schätzt das Risiko ein und fragt nur bei echten Gefahren."],
    ["off", "Aus", "Keine Rückfragen. Nicht empfohlen."]];
  setHTML(view, `
    <div class="panel span-7"><h3>Gefährliche Befehle</h3>
      <div class="rows">${modes.map(([v, t, h]) => `<label class="row"><input type="radio" name="mode" value="${v}" ${a.mode === v ? "checked" : ""}>
        <div class="grow"><div class="title">${t}${v === "manual" ? ' <span class="tag cyan">aktuell empfohlen</span>' : v === "off" ? ' <span class="tag red">riskant</span>' : ""}</div><div class="desc">${h}</div></div></label>`).join("")}</div>
      <div class="grid3"><label class="field"><span>Wartezeit auf Antwort (s)</span><input id="apT" type="number" min="15" max="3600" value="${esc(a.timeout)}"></label>
        <label class="field"><span>Zeitpläne</span><select id="apCron"><option value="deny">ablehnen</option><option value="approve">erlauben</option></select></label>
        <label class="field"><span>API/Webhooks</span><select id="apUn"><option value="deny">ablehnen</option><option value="approve">erlauben</option></select></label></div>
      <button class="btn primary" id="apSave">Speichern …</button></div>
    <div class="panel span-5"><h3>Immer verbieten</h3><p class="hint">Muster (eins pro Zeile, * als Platzhalter). Diese Befehle blockt Hermes immer, auch mit Bestätigung.</p>
      <textarea id="apDeny" class="mono" rows="10" placeholder="git push --force*&#10;dd if=* of=/dev/*">${esc(a.deny.join("\n"))}</textarea><br><br>
      <button class="btn primary" id="apDenySave">Speichern …</button></div>`);
  $("#apCron").value = a.cron_mode; $("#apUn").value = a.unattended_mode;
  $("#apSave").onclick = () => change(() => api("/api/approvals/save", { method: "POST", body: { mode: $("input[name=mode]:checked", view)?.value, timeout: +$("#apT").value, cron_mode: $("#apCron").value, unattended_mode: $("#apUn").value } }), () => show("regeln"));
  $("#apDenySave").onclick = () => change(() => api("/api/approvals/save", { method: "POST", body: { deny: $("#apDeny").value.split("\n") } }), () => show("regeln"));
}

/* ------------------------------------------------------------ Schluessel */
async function viewEnv(view) {
  const d = await api("/api/env");
  setHTML(view, `
    <div class="panel span-8"><h3>Variablen in ~/.hermes/.env</h3><div class="rows">${d.items.map((v) => `<div class="row">
        <div class="grow"><div class="title mono">${esc(v.name)}</div><div class="meta mono">${esc(v.value || "(leer)")}</div></div>
        ${v.protected ? '<span class="tag amber">gesperrt</span>' : `${v.secret ? '<span class="tag">geheim</span>' : ""}<button class="btn small ghost" data-set="${esc(v.name)}" data-secret="${v.secret ? 1 : ""}">Ändern</button><button class="btn small danger" data-rm="${esc(v.name)}">Entfernen</button>`}</div>`).join("")}</div></div>
    <div class="panel span-4"><h3>Hinzufügen / überschreiben</h3>
      <label class="field"><span>Name</span><input id="evName" class="mono" placeholder="OPENROUTER_API_KEY" autocomplete="off"></label>
      <label class="field"><span>Wert</span><input id="evVal" type="password" class="mono" autocomplete="new-password"><small>Wird nur an den Server geschickt, nie wieder angezeigt.</small></label>
      <button class="btn primary" id="evSave">Weiter zur Vorschau</button>
      <div class="note small">API_SERVER_* verbinden Hermes mit der Smartphone-Oberfläche und sind gesperrt.</div></div>`);
  const save = (name, value, remove = false) => change(() => api("/api/env/save", { method: "POST", body: { name, value, remove } }), () => show("schluessel"));
  $$("[data-set]", view).forEach((b) => b.onclick = () => { $("#evName").value = b.dataset.set; $("#evVal").type = b.dataset.secret ? "password" : "text"; $("#evVal").focus(); });
  $$("[data-rm]", view).forEach((b) => b.onclick = () => save(b.dataset.rm, "", true));
  $("#evSave").onclick = () => { const v = $("#evVal").value; $("#evVal").value = ""; save($("#evName").value, v); };
}

/* ------------------------------------------------------------ Sprache */
async function viewVoice(view) {
  const [u, c] = await Promise.all([api("/api/ui-settings"), api("/api/config")]);
  const s = u.settings, cfg = c.config;
  const ls = s.length_scale ?? 0.95;
  const stops = (cfg.voice?.stop_phrases || []).join(", ");
  setHTML(view, `
    <div class="panel span-6"><h3>Stimme am Smartphone</h3>
      ${u.exists ? "" : `<div class="note warn">Noch keine ui.json: Standardwerte der Oberfläche aktiv. Speichern legt sie an.</div><br>`}
      <label class="field"><span>Piper-Stimme</span><select id="vVoice">${u.voices.map((v) => `<option ${v === (s.piper_voice || "de_DE-thorsten-medium") ? "selected" : ""}>${esc(v)}</option>`).join("")}</select><small>„high“ klingt natürlicher, braucht aber mehr Rechenzeit.</small></label>
      <label class="field"><span>Sprechtempo <b id="vLsOut"></b></span><input id="vLs" type="range" min="0.7" max="1.3" step="0.05" value="${esc(ls)}"><small>Kleiner = schneller (length_scale).</small></label>
      <div class="row"><div class="grow"><div class="title">Bei Sprachfragen nachdenken</div><div class="desc">Aus = schnelle Antworten (~2 s). An = gründlicher, aber deutlich langsamer.</div></div>${sw("reason", !!s.reasoning_voice, 'id="vReason"')}</div>
      <div class="row"><div class="grow"><div class="title">Wecken mit „${esc(u.wake_phrase || I18N.wake)}“</div><div class="desc">Das Mikro läuft dann ständig mit, aber nichts wird aufgezeichnet oder gesendet, bevor „${esc(u.wake_phrase || I18N.wake)}“ erkannt ist (nur kurzer Puffer im Arbeitsspeicher des Smartphones).</div></div>${sw("wake", !!s.wake_word, 'id="vWake"')}</div>
      <div class="row"><div class="grow"><div class="title">Nach Antwort weiter zuhören</div><div class="desc">NUORB fragt nach jeder Antwort kurz nach und hört einige Sekunden ohne „${esc(u.wake_phrase || I18N.wake)}“ zu. Beenden mit „Nein danke“, „Das war’s“ oder „Gute Nacht“.</div></div>${sw("followup", s.follow_up ?? true, 'id="vFollow"')}</div>
      <label class="field"><span>Wartezeit auf Antwort (Sekunden)</span><input id="vFollowT" type="number" min="4" max="30" step="1" value="${esc(s.follow_up_timeout_s ?? 8)}"><small>4 bis 30 Sekunden, Standard 8.</small></label>
      <label class="field"><span>Betriebsmodus</span><select id="vMode"><option value="live">Live (echtes Gehirn)</option><option value="demo">Demo (ohne Sprachmodell)</option></select></label>
      <div class="inline"><button class="btn ghost" id="vTest">▶ Probehören</button><span class="grow"></span><button class="btn primary" id="vSave">Speichern …</button></div>
      <audio id="vAudio" hidden></audio></div>
    <div class="panel span-6"><h3>Hermes-Sprache</h3>
      <div class="grid2"><label class="field"><span>Erkennungssprache</span><input id="hLang" class="mono" value="${esc(cfg.stt?.language || "de")}"></label>
        <label class="field"><span>STT-Modell</span><input id="hStt" class="mono" value="${esc(cfg.stt?.openai?.model || "")}" disabled><small>Parakeet über den STT-Router.</small></label></div>
      <label class="field"><span>Stopp-Wörter (durch Komma getrennt)</span><input id="hStop" value="${esc(stops)}"><small>Beenden eine laufende Sprachausgabe.</small></label>
      <button class="btn primary" id="hSave">Speichern …</button></div>`);
  $("#vMode").value = s.mode || "live";
  const out = () => { $("#vLsOut").textContent = dec((+$("#vLs").value).toFixed(2)); }; $("#vLs").oninput = out; out();
  $("#vSave").onclick = () => change(() => api("/api/ui-settings/save", { method: "POST", body: { piper_voice: $("#vVoice").value, length_scale: +$("#vLs").value, reasoning_voice: $("#vReason").checked, wake_word: $("#vWake").checked, follow_up: $("#vFollow").checked, follow_up_timeout_s: Math.round(+$("#vFollowT").value), mode: $("#vMode").value } }), () => show("sprache"));
  $("#hSave").onclick = () => change(() => api("/api/config/multi", { method: "POST", body: { desc: "Hermes-Spracheinstellungen", changes: { "stt.language": $("#hLang").value.trim() || "de", "voice.stop_phrases": $("#hStop").value.split(",").map((x) => x.trim()).filter(Boolean) } } }), () => show("sprache"));
  $("#vTest").onclick = (e) => busy(e.target, async () => {
    const r = await api("/api/tts-test", { method: "POST", body: { text: "Guten Tag. Alle Systeme sind bereit.", piper_voice: $("#vVoice").value, length_scale: +$("#vLs").value }, raw: true });
    const a = $("#vAudio"); a.src = URL.createObjectURL(await r.blob()); await a.play();
  });
}

/* ------------------------------------------------------------ Geraet koppeln */
let pairTimer = null;
async function viewPair(view) {
  clearInterval(pairTimer);
  const [l, dv] = await Promise.all([api("/api/pairing/link"), api("/api/pairing/devices")]);
  const fp = (x) => (x ? esc(x.match(/.{2}/g).join(":")) : "kein eigenes Zertifikat gefunden");
  const devRows = dv.devices.map((x) => `<div class="row"><div class="grow"><div class="title">${esc(x.name)}</div>
      <div class="meta">${esc(x.platform || "")} · gekoppelt ${esc(fmtTime(x.created))} · zuletzt ${esc(fmtAgo(x.last_seen))}${x.ip ? ` · ${esc(x.ip)}` : ""}</div></div>
      <button class="btn small ghost" data-revoke="${esc(x.id)}" data-name="${esc(x.name)}">Entkoppeln …</button></div>`).join("");
  setHTML(view, `
    <div class="panel span-5"><h3>Neues Smartphone koppeln</h3>
      ${l.pairing_supported
        ? `<p class="hint">Für jedes Smartphone einen eigenen QR-Code erzeugen und in der NuOrb-App unter „Koppeln“ scannen. Der Code gilt 10 Minuten und nur einmal.</p>
           <button class="btn primary" id="pairNew">QR-Code erzeugen</button><div id="pairOut"></div>`
        : `<p class="hint">In der NuOrb-App „Koppeln“ wählen und diesen Code scannen. Er funktioniert für beliebig viele Smartphones: einfach nacheinander scannen.</p>
           <img class="qr" src="${esc(l.qr)}" alt="QR-Code zum Koppeln">`}</div>
    <div class="panel span-7"><h3>Oder von Hand eingeben</h3>
      <div class="rows">
        <div class="row"><div class="grow"><div class="title">Adresse</div><div class="desc mono">${esc(l.url)}</div></div></div>
        <div class="row"><div class="grow"><div class="title">Name</div><div class="desc mono">${esc(l.name)}</div></div></div>
        <div class="row"><div class="grow"><div class="title">Zertifikats-Fingerabdruck (SHA-256 der Heim-CA)</div><div class="desc mono">${fp(l.fingerprint)}</div></div></div>
        <div class="row" id="pairCodeRow" hidden><div class="grow"><div class="title">Kopplungscode</div><div class="desc mono" id="pairCode"></div></div></div>
      </div>
      ${l.pairing_supported ? "" : `<div class="note small">Hier ist kein Kopplungscode nötig: Die Oberfläche ist im Heimnetz ohne Code erreichbar. Der Fingerabdruck sorgt dafür, dass die App nur diesem Server vertraut.</div>`}
      <p class="hint small mt">Öffne die Ports 8443/8444 nicht ins Internet. Für unterwegs: VPN ins Heimnetz (z. B. WireGuard oder Tailscale).</p>
      <details><summary class="muted small">Link anzeigen</summary><div class="mono small" id="pairUri">${esc(l.uri)}</div></details></div>
    <div class="panel span-12"><div class="panel-head"><h3>Gekoppelte Smartphones</h3><span class="tag">${dv.devices.length}</span></div>
      <div class="rows" id="pairDevs">${devRows || `<div class="empty">${l.pairing_supported ? "Noch keine Smartphones gekoppelt." : "Die Geräteliste erscheint, sobald die Oberfläche Kopplungscodes unterstützt."}</div>`}</div></div>`);
  $$("[data-revoke]", view).forEach((b) => b.onclick = async () => {
    if (!await confirmBox("Smartphone entkoppeln?", `„${b.dataset.name}“ verliert sofort den Zugriff und muss neu gekoppelt werden.`, "Entkoppeln", true)) return;
    busy(b, async () => { await api("/api/pairing/revoke", { method: "POST", body: { id: b.dataset.revoke } }); toast("Entkoppelt."); show("koppeln", true); });
  });
  if (!$("#pairNew")) return;
  $("#pairNew").onclick = (e) => busy(e.target, async () => {
    const d = await api("/api/pairing/new", { method: "POST", body: {} });
    setHTML($("#pairOut"), `<img class="qr" src="${esc(d.qr)}" alt="QR-Code zum Koppeln"><p class="center"><span class="mono" data-noi18n>${esc(d.code || "")}</span> · <span id="pairLeft"></span></p>`);
    $("#pairCodeRow").hidden = !d.code; $("#pairCode").textContent = d.code || ""; $("#pairUri").textContent = d.uri;
    const n0 = dv.devices.length;
    clearInterval(pairTimer);
    pairTimer = setInterval(async () => {
      if (current !== "koppeln") return clearInterval(pairTimer);
      const s = Math.max(0, Math.round(d.expires - Date.now() / 1000));
      $("#pairLeft").textContent = s ? T("noch {0} min gültig", [`${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`]) : T("abgelaufen");
      if (!s) { clearInterval(pairTimer); $("#pairOut img").style.opacity = ".15"; }
      if (s % 5 === 0) { const x = await api("/api/pairing/devices").catch(() => null); if (x && x.devices.length > n0) { clearInterval(pairTimer); toast(T("Smartphone gekoppelt: {0}", [x.devices[0].name])); show("koppeln", true); } }
    }, 1000);
  }).then(() => { e.target.textContent = T("Weiteren QR-Code erzeugen"); });
}

/* ------------------------------------------------------------ Kiosk-Gerät */
async function viewPhone(view) {
  const p = await api("/api/phone"), s = p.status || {};
  actions(`<button class="btn ghost" id="phRefresh">Aktualisieren</button>`).querySelector("#phRefresh").onclick = () => show("handy");
  const kv = (k, v) => `<div class="row"><div class="grow desc">${k}</div><div class="mono">${v ?? "-"}</div></div>`;
  if (p.paused) {
    setHTML(view, `<div class="panel span-12"><div class="panel-head"><h3>Zustand</h3><span class="dot"></span></div>
      <p class="hint">Das Kiosk-Gerät ist pausiert. Es wird nicht geprüft und erscheint nicht in der Übersicht.</p>
      <p class="muted small">Zum Fortsetzen KIOSK_PAUSED in der Dienst-Konfiguration der Verwaltung entfernen.</p></div>`);
    return;
  }
  setHTML(view, `
    <div class="panel span-5"><div class="panel-head"><h3>Zustand</h3>${dot(p.reachable && !p.error ? true : p.reachable ? null : false)}</div>
      ${!p.configured || p.error ? `<div class="note ${p.reachable ? "warn" : "danger"}">${!p.reachable ? `Kiosk-Gerät (${esc(p.host)}) ist nicht erreichbar.` : !p.configured ? "Die Kiosk-Steuerung ist noch nicht eingerichtet." : esc(p.error)}</div><br>` : ""}
      ${s.akku_prozent != null ? `<div class="kpi"><span class="label">Akku ${esc(s.akku_prozent)} %${s.laedt ? " · lädt" : ""}${s.akku_temp != null ? ` · ${esc(s.akku_temp)} °C` : ""}</span><div class="bar"><i data-w="${+s.akku_prozent}"></i></div></div><br>` : ""}
      <div class="rows">${kv("IP-Adresse", esc(s.ip || p.host))}${kv("WLAN", s.wlan_ssid ? `${esc(s.wlan_ssid)} · ${esc(s.wlan_signal_dbm)} dBm` : null)}
        ${kv("Läuft seit", s.uptime_s != null ? fmtDur(s.uptime_s) : null)}${kv("Kiosk", s.kiosk_laeuft == null ? null : s.kiosk_laeuft ? "läuft" : "aus")}${kv("NixOS-Generation", esc(s.nixos_generation))}</div></div>
    <div class="panel span-7"><h3>Steuerung</h3>
      <div class="inline"><button class="btn" data-ph="kiosk-reload">Kiosk neu laden</button><button class="btn ghost" data-ph="bildschirm" data-v="an">Bildschirm an</button>
        <button class="btn ghost" data-ph="bildschirm" data-v="aus">Bildschirm aus</button><span class="grow"></span><button class="btn danger" id="phReboot">Kiosk-Gerät neu starten</button></div><br>
      <div class="grid2"><label class="field"><span>Helligkeit <b id="brOut">${esc(s.helligkeit_prozent ?? "-")}</b> %</span><input type="range" id="phBr" min="5" max="100" step="5" value="${esc(s.helligkeit_prozent ?? 60)}"></label>
        <label class="field"><span>Lautstärke <b id="voOut">${esc(s.lautstaerke_prozent ?? "-")}</b> %</span><input type="range" id="phVo" min="0" max="100" step="5" value="${esc(s.lautstaerke_prozent ?? 70)}"></label></div>
      <p class="hint small">Neustart dauert bis zur fertigen NUORB-Oberfläche etwa 100 Sekunden.</p>
      ${p.pubkey ? `<details><summary class="small muted">Technik: eingeschränkter SSH-Schlüssel der Verwaltung</summary><pre class="code mono">${esc(p.pubkey)}</pre>
        <p class="hint small">Auf dem Kiosk-Gerät nur mit command=-Restriktion (status, reboot, kiosk-reload, helligkeit, lautstaerke, bildschirm) hinterlegt.</p></details>` : ""}</div>`);
  const act = (action, body = {}) => api(`/api/phone/${action}`, { method: "POST", body }).then(() => toast("Erledigt."));
  $$("[data-ph]", view).forEach((b) => b.onclick = () => busy(b, () => act(b.dataset.ph, { value: b.dataset.v })));
  $("#phReboot").onclick = async () => { if (await confirmBox("Kiosk-Gerät neu starten?", "Das Kiosk-Gerät startet neu. NUORB ist am Kiosk-Gerät etwa 100 Sekunden nicht erreichbar.", "Neu starten", true)) busy($("#phReboot"), () => act("reboot", { confirm: "NEUSTART" })); };
  const slider = (id, outId, action) => { let t; $(id).oninput = (e) => { $(outId).textContent = e.target.value; clearTimeout(t); t = setTimeout(() => act(action, { value: +e.target.value }).catch((er) => toast(er.message, "err")), 400); }; };
  slider("#phBr", "#brOut", "helligkeit"); slider("#phVo", "#voOut", "lautstaerke");
}

/* ------------------------------------------------------------ Dienste */
async function viewServices(view) {
  const d = await api("/api/services");
  const checks = [["config", "Konfiguration prüfen", "hermes config check"], ["doctor", "Hermes-Doktor", "hermes doctor"], ["status", "Komponenten-Status", "hermes status"], ["cron", "Zeitplaner", "hermes cron status"], ["skills", "Skill-Liste", "hermes skills list"]];
  setHTML(view, `
    <div class="panel span-6"><h3>Dienste</h3>${d.ctl ? "" : `<div class="note warn">Neustart-Helfer nicht eingerichtet.</div>`}
      <div class="rows">${d.units.map((u) => `<div class="row">${dot(u.active === "active" ? true : u.active === "activating" ? null : false)}
        <div class="grow"><div class="title">${esc(u.label)}</div><div class="meta mono">${esc(u.unit)} · seit ${esc(/^\d{4}-\d\d-\d\dT/.test(u.since || "") ? fmtTime(u.since) : u.since || "-")}${u.restarts && u.restarts !== "0" ? ` · ${esc(u.restarts)} Abstürze` : ""}</div></div>
        <button class="btn small" data-restart="${esc(u.id)}" ${d.ctl ? "" : "disabled"}>Neu starten</button></div>`).join("")}</div>
      ${d.last ? `<p class="hint small">Letzter Neustart: ${esc(d.last.unit)} · ${esc(d.last.message)} (${esc(fmtTime(d.last.time))})</p>` : ""}</div>
    <div class="panel span-6"><h3>Prüfungen</h3><div class="inline">${checks.map(([k, l, c]) => `<button class="btn small ghost" data-check="${k}" title="${esc(c)}">${esc(l)}</button>`).join("")}</div><br>
      <pre class="out" id="chkOut">${esc(T("Eine Prüfung wählen …"))}</pre></div>`);
  $$("[data-restart]", view).forEach((b) => b.onclick = () => busy(b, () => restartUnit(b.dataset.restart).then(() => show("dienste"))));
  $$("[data-check]", view).forEach((b) => b.onclick = () => busy(b, async () => { $("#chkOut").textContent = T("Läuft …"); const r = await api("/api/doctor", { method: "POST", body: { which: b.dataset.check } }); $("#chkOut").textContent = (r.ok ? "✓ " : "✗ ") + b.textContent + "\n\n" + r.output; }));
}

/* ------------------------------------------------------------ Protokolle */
let logOpt = { source: "agent", level: "", q: "", lines: 300, live: false };
async function viewLogs(view) {
  setHTML(view, `<div class="panel span-12"><div class="toolbar">
      <select id="lgSrc"></select><select id="lgLvl"><option value="">Alle Stufen</option><option value="warning">Warnungen + Fehler</option><option value="error">Nur Fehler</option></select>
      <input id="lgQ" placeholder="Filtern …" value="${esc(logOpt.q)}"><select id="lgN"><option>100</option><option>300</option><option>1000</option><option>3000</option></select>
      <label class="inline small">${sw("live", logOpt.live, 'id="lgLive"')} Live</label><span class="grow"></span><button class="btn small ghost" id="lgGo">Neu laden</button></div>
      <div class="log" id="lgOut"></div></div>`);
  $("#lgLvl").value = logOpt.level; $("#lgN").value = String(logOpt.lines);
  const load = async () => {
    const d = await api(`/api/logs?source=${encodeURIComponent(logOpt.source)}&level=${logOpt.level}&lines=${logOpt.lines}&q=${encodeURIComponent(logOpt.q)}`);
    const sel = $("#lgSrc"); if (!sel.options.length) { setHTML(sel, Object.entries(d.sources).map(([k, v]) => `<option value="${esc(k)}">${esc(v)}</option>`).join("")); sel.value = logOpt.source; }
    const out = $("#lgOut"), atEnd = out.scrollTop + out.clientHeight >= out.scrollHeight - 30;
    setHTML(out, d.lines.map((l) => `<div data-l="${/ERROR|CRITICAL|Traceback|Fehler/.test(l) ? "e" : /WARNING|WARN/.test(l) ? "w" : ""}">${esc(l)}</div>`).join("") || `<div class="empty">Keine Einträge.</div>`);
    if (atEnd || !out.dataset.init) { out.scrollTop = out.scrollHeight; out.dataset.init = 1; }
  };
  $("#lgSrc").onchange = (e) => { logOpt.source = e.target.value; load(); };
  $("#lgLvl").onchange = (e) => { logOpt.level = e.target.value; load(); };
  $("#lgN").onchange = (e) => { logOpt.lines = +e.target.value; load(); };
  let t; $("#lgQ").oninput = (e) => { logOpt.q = e.target.value; clearTimeout(t); t = setTimeout(load, 350); };
  $("#lgGo").onclick = load;
  $("#lgLive").onchange = (e) => { logOpt.live = e.target.checked; };
  refreshTimer = setInterval(() => { if (logOpt.live && current === "protokolle" && !document.hidden) load().catch(() => {}); }, 3000);
  await load();
}

/* ------------------------------------------------------------ Sicherungen, Experte, Konto */
async function viewBackups(view) {
  const [b, au] = await Promise.all([api("/api/backups"), api("/api/audit")]);
  actions(`<a class="btn" href="/api/export" download>Export herunterladen</a>`);
  setHTML(view, `
    <div class="panel span-7"><h3>Sicherungen</h3><div class="rows">${b.items.slice(0, 60).map((x) => `<div class="row"><div class="grow"><div class="title">${esc(x.file)}</div>
        <div class="desc">${esc(x.reason)}</div><div class="meta">${esc(fmtTime(x.time))} · ${fmtBytes(x.size)} · Stand <b>vor</b> der Änderung</div></div>
        <button class="btn small ghost" data-restore="${esc(x.id)}">Wiederherstellen …</button></div>`).join("") || `<div class="empty">Noch keine Änderungen über die Verwaltung.</div>`}</div></div>
    <div class="panel span-5"><h3>Expertenmodus: Einstellung setzen</h3>
      <p class="hint">Beliebiger Pfad in config.yaml, Wert als YAML. Auch hier: Vorschau, Sicherung, Prüfung.</p>
      <label class="field"><span>Pfad</span><input id="exPath" class="mono" placeholder="agent.max_turns"></label>
      <label class="field"><span>Wert (YAML)</span><textarea id="exVal" class="mono" rows="3" placeholder="200"></textarea></label>
      <div class="inline"><button class="btn danger small" id="exRm">Entfernen …</button><span class="grow"></span><button class="btn primary" id="exSet">Setzen …</button></div>
      <br><h3>Konto</h3>
      <label class="field"><span>Bisheriges Passwort</span><input id="pwOld" type="password" autocomplete="current-password"></label>
      <label class="field"><span>Neues Passwort (mind. 10 Zeichen)</span><input id="pwNew" type="password" autocomplete="new-password"></label>
      <div class="inline"><button class="btn ghost small" id="pwAll">Alle Geräte abmelden</button><span class="grow"></span><button class="btn primary small" id="pwSave">Passwort ändern</button></div></div>
    <div class="panel span-12"><h3>Änderungsprotokoll</h3><div class="log">${au.lines.slice().reverse().map((l) => { const [tm, who, ...w] = l.split("\t"); return w.length ? `<div><span class="muted" data-noi18n>${esc(fmtTime(tm))} · ${esc(who)}</span> <span>${esc(w.join(" "))}</span></div>` : `<div>${esc(l)}</div>`; }).join("") || `<div class="empty">Leer.</div>`}</div></div>`);
  $$("[data-restore]", view).forEach((x) => x.onclick = () => change(() => api(`/api/backups/${encodeURIComponent(x.dataset.restore)}/restore`, { method: "POST", body: {} }), () => show("sicherungen")));
  $("#exSet").onclick = () => change(() => api("/api/config/set", { method: "POST", body: { path: $("#exPath").value, value: $("#exVal").value } }), () => show("sicherungen"));
  $("#exRm").onclick = () => change(() => api("/api/config/set", { method: "POST", body: { path: $("#exPath").value, remove: true } }), () => show("sicherungen"));
  $("#pwSave").onclick = (e) => busy(e.target, async () => { await api("/api/auth/password", { method: "POST", body: { old: $("#pwOld").value, new: $("#pwNew").value } }); $("#pwOld").value = $("#pwNew").value = ""; toast("Passwort geändert. Andere Geräte sind abgemeldet."); });
  $("#pwAll").onclick = async () => { if (await confirmBox("Überall abmelden?", "Alle angemeldeten Browser werden abgemeldet, auch dieser.", "Abmelden")) { await api("/api/auth/logout-all", { method: "POST", body: {} }); showLogin(); } };
}

/* ------------------------------------------------------------ Login */
let setupMode = false;
function moveOrb(toLogin) { placeOrb(toLogin); }
async function showLogin() {
  clearInterval(refreshTimer); shell.dataset.auth = "out"; $("#login").hidden = false; moveOrb(true); closeModal();
  let st = { configured: true }; try { st = await (await fetch("/api/auth/state")).json(); } catch { /* */ }
  applyCfg(st.ui);
  setupMode = !st.configured;
  $("#setupFields").hidden = !setupMode; $("#pw2Field").hidden = !setupMode;
  $("#pwLabel").textContent = setupMode ? "Neues Passwort (mind. 10 Zeichen)" : "Passwort";
  $("[name=password]").autocomplete = setupMode ? "new-password" : "current-password";
  $("#loginBtn").textContent = setupMode ? "Passwort festlegen" : "Anmelden";
  $("#setupHint").textContent = st.setupHint || "";
  shell.dataset.state = "idle"; window.Orb && Orb.set({ state: "idle" });
  setTimeout(() => (setupMode ? $("[name=code]") : $("[name=password]")).focus(), 50);
}
$("#loginForm").addEventListener("submit", async (e) => {
  e.preventDefault(); const f = e.target, err = $("#loginErr"); err.textContent = "";
  if (setupMode && f.password.value !== f.password2.value) { err.textContent = "Die Passwörter stimmen nicht überein."; return; }
  shell.dataset.state = "thinking"; window.Orb && Orb.set({ state: "thinking" });
  try {
    await api(setupMode ? "/api/auth/setup" : "/api/auth/login", { method: "POST", body: { password: f.password.value, code: f.code.value } });
    f.reset(); start();
  } catch (ex) { err.textContent = ex.message; shell.dataset.state = "error"; window.Orb && Orb.set({ state: "error" }); }
});
$("#btnLogout").addEventListener("click", async () => { await api("/api/auth/logout", { method: "POST", body: {} }).catch(() => {}); showLogin(); });

/* ------------------------------------------------------------ Sprache + Marke */
function applyCfg(c) {
  I18N.configure(c);
  $$("[data-brand]").forEach((e) => { e.textContent = I18N.brand; });
  $$("[data-server]").forEach((e) => { e.textContent = I18N.server; });
  langToggles();
  if (!current) document.title = `${I18N.brand} ${T("Verwaltung")}`;
}
// DE | EN: aktive Sprache hervorgehoben; ohne gespeicherte Wahl gilt ui_lang bzw. die Browser-Sprache.
function langToggles() {
  $$("[data-langtoggle] button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.lang === I18N.lang)));
}
function setLang(l) {
  if (l === I18N.lang && I18N.choice === l) return;
  I18N.setLang(l);
  location.reload();  // einfach und einheitlich mit den Zusatzseiten des Docker-Images
}
$$("[data-langtoggle] button").forEach((b) => b.addEventListener("click", () => setLang(b.dataset.lang)));
langToggles();

/* ------------------------------------------------------------ Start */
function tick() { $("#clock").textContent = new Date().toLocaleTimeString(I18N.locale, { hour: "2-digit", minute: "2-digit" }); }
async function start() {
  const st = await (await fetch("/api/auth/state")).json();
  applyCfg(st.ui);
  if (!st.loggedIn) return showLogin();
  $("#login").hidden = true; shell.dataset.auth = "in"; moveOrb(false);
  if (!$("#nav").children.length) buildNav();
  await show(hashView() || "uebersicht");
  pollStatus();
}
setMode(mode); buildNav(); tick(); setInterval(tick, 10000); setInterval(() => { if (shell.dataset.auth === "in" && !document.hidden) pollStatus(); }, 15000);
start();
