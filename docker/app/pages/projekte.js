// NuOrb (Docker): Verwaltungsseite „Projekte“ (PK6). Coding-Projekte und Remote-Workspaces, API /api/projects/*.
// Ausgabe nur über textContent, Ereignisse nur über addEventListener (CSP ohne Inline). Entfernen trägt nur aus,
// Dateien bleiben. remove und rebind schicken confirm: true erst nach Rückfrage; ein Remote-Workspace wird erst
// gespeichert, wenn der angezeigte Fingerabdruck bestätigt ist (confirm_fingerprint).
// Die spätere Coding-Ansicht öffnet ein Projekt über #coding/<id> (Feld „coding“ der API).
(window.NuPages = window.NuPages || {}).projekte = function () {
  const $ = (id) => document.getElementById(id);
  const I = window.NuI18n;
  const EN = {
    h_list: "Projects", start_task: "Start project task", see_tasks: "Show tasks", keep: "Removing a project only takes it off this list. Files and Git repositories stay untouched.",
    th_name: "Name", th_kind: "Type", th_path: "Folder", th_state: "State", show_archived: "Show archived projects",
    rebind_note: "After restoring a folder from a backup it has a new identity. Then use “Rebind” once so NuOrb accepts the restored folder.",
    rename: "Rename", rebind: "Rebind", remove: "Remove from list",
    h_new: "New project", f_name: "Name", f_kind: "Type", k_sandbox: "Sandbox (recommended)", k_local: "Local on this server",
    k_remote: "Remote workspace", f_remote: "Remote workspace", f_path: "Folder (relative to the workspace)",
    f_existing: "Use an existing folder", more: "More fields", f_git: "Git remote (optional)", f_model: "Default model (optional)",
    f_profile: "Default profile (optional)", f_desc: "Description (optional)", create: "Add project",
    h_remotes: "Remote workspaces", remote_note: "A Linux machine you authorize for coding tasks. NuOrb stores the fixed host key and checks it on every connection. Nothing connects yet.",
    th_host: "Host", th_root: "Root folder", th_fp: "Host key fingerprint", add_remote: "Add remote workspace",
    f_host: "Host name or IP address", f_port: "SSH port", f_user: "User", f_root: "Root folder on that machine",
    f_key: "Host key (one line from known_hosts or ssh-keyscan)",
    key_help: "On that machine: cat /etc/ssh/ssh_host_ed25519_key.pub. Compare the fingerprint below with ssh-keygen -lf on that machine before you confirm.",
    check: "Check", fp_lbl: "Fingerprint (SHA256):", confirm_save: "Fingerprint matches: save",
  };
  const DE = {
    h_list: "Projekte", start_task: "Projektaufgabe starten", see_tasks: "Aufgaben ansehen", keep: "Entfernen nimmt ein Projekt nur aus dieser Liste. Dateien und Git-Repositorys bleiben unberührt.",
    th_name: "Name", th_kind: "Art", th_path: "Ordner", th_state: "Zustand", show_archived: "Archivierte Projekte zeigen",
    rebind_note: "Nach der Wiederherstellung eines Ordners aus einer Sicherung hat er eine neue Kennung. Dann einmal „Neu zuordnen“, damit NuOrb den wiederhergestellten Ordner annimmt.",
    rename: "Umbenennen", rebind: "Neu zuordnen", remove: "Aus der Liste entfernen",
    h_new: "Neues Projekt", f_name: "Name", f_kind: "Art", k_sandbox: "Sandbox (empfohlen)", k_local: "Lokal auf diesem Server",
    k_remote: "Remote-Workspace", f_remote: "Remote-Workspace", f_path: "Ordner (relativ zum Workspace)",
    f_existing: "Vorhandenen Ordner übernehmen", more: "Weitere Felder", f_git: "Git-Remote (optional)", f_model: "Standard-Modell (optional)",
    f_profile: "Standard-Profil (optional)", f_desc: "Beschreibung (optional)", create: "Projekt hinzufügen",
    h_remotes: "Remote-Workspaces", remote_note: "Ein Linux-Rechner, den du für Coding-Aufgaben freigibst. NuOrb speichert den festen Host-Schlüssel und prüft ihn bei jeder Verbindung. Noch wird nichts verbunden.",
    th_host: "Host", th_root: "Wurzelordner", th_fp: "Fingerabdruck des Host-Schlüssels", add_remote: "Remote-Workspace hinzufügen",
    f_host: "Hostname oder IP-Adresse", f_port: "SSH-Port", f_user: "Benutzer", f_root: "Wurzelordner auf dem Rechner",
    f_key: "Host-Schlüssel (eine Zeile aus known_hosts oder ssh-keyscan)",
    key_help: "Auf dem Rechner: cat /etc/ssh/ssh_host_ed25519_key.pub. Vergleiche den Fingerabdruck unten vor dem Bestätigen mit ssh-keygen -lf auf dem Rechner.",
    check: "Prüfen", fp_lbl: "Fingerabdruck (SHA256):", confirm_save: "Fingerabdruck stimmt: speichern",
  };
  const M = {
    de: { kind: { sandbox: "Sandbox", local: "Lokal", remote: "Remote" }, archived: "archiviert", pending: "wird beim ersten Lauf angelegt",
          ok: "bereit", details: "Details", unregister: "Austragen", archive: "Archivieren", unarchive: "Zurückholen", none: "Noch keine Projekte.",
          noRemotes: "Noch keine Remote-Workspaces.", busy: "Einen Moment …", saved: "Gespeichert.", newName: "Neuer Name:",
          sureRemove: (n) => `„${n}“ aus der Liste entfernen? Dateien und Git-Repository bleiben erhalten.`,
          sureRebind: (n) => `Den Ordner, der jetzt unter dem Pfad von „${n}“ liegt, als dieses Projekt annehmen? Nur nach einer bewussten Wiederherstellung.`,
          sureRemote: (n) => `Remote-Workspace „${n}“ austragen? Die gespeicherte known_hosts-Datei bleibt liegen.`,
          removed: "Aus der Liste entfernt. Die Dateien sind unverändert.",
          note: { sandbox: "Der Ordner liegt in der Coding-Sandbox. Gibt es ihn noch nicht, legt ihn der Coding-Agent beim ersten Lauf an.",
                  local: "Der Ordner liegt auf diesem Server unter dem Workspace von NuOrb.", remote: "Der Ordner liegt auf dem gewählten Remote-Rechner. NuOrb prüft den Pfad nur der Form nach." },
          rows: { path: "Ordner", workspace: "Workspace", git: "Git-Remote", model: "Modell", profile: "Profil", created: "Angelegt", desc: "Beschreibung",
                  files: "Dateien", dirs: "Ordner", size: "Größe", symlinks: "Symlinks (nicht gefolgt)", mounts: "Andere Dateisysteme (übersprungen)",
                  host: "Host", fp: "Fingerabdruck", truncated: "Zählung abgebrochen (Grenze erreicht)", verified: "Geprüft" },
          yes: "ja", no: "nein", noRoot: "Wurzel hier nicht eingehängt" },
    en: { kind: { sandbox: "Sandbox", local: "Local", remote: "Remote" }, archived: "archived", pending: "created on the first run",
          ok: "ready", details: "Details", unregister: "Remove", archive: "Archive", unarchive: "Restore", none: "No projects yet.",
          noRemotes: "No remote workspaces yet.", busy: "One moment …", saved: "Saved.", newName: "New name:",
          sureRemove: (n) => `Remove “${n}” from the list? Files and Git repository are kept.`,
          sureRebind: (n) => `Accept the folder that now sits at the path of “${n}” as this project? Only after a deliberate restore.`,
          sureRemote: (n) => `Remove remote workspace “${n}”? The stored known_hosts file stays.`,
          removed: "Removed from the list. The files are unchanged.",
          note: { sandbox: "The folder is in the coding sandbox. If it does not exist yet, the coding agent creates it on the first run.",
                  local: "The folder is on this server under the NuOrb workspace.", remote: "The folder is on the chosen remote machine. NuOrb only checks the form of the path." },
          rows: { path: "Folder", workspace: "Workspace", git: "Git remote", model: "Model", profile: "Profile", created: "Created", desc: "Description",
                  files: "Files", dirs: "Folders", size: "Size", symlinks: "Symlinks (not followed)", mounts: "Other file systems (skipped)",
                  host: "Host", fp: "Fingerprint", truncated: "Count stopped (limit reached)", verified: "Checked" },
          yes: "yes", no: "no", noRoot: "root not mounted here" },
  };
  let m = M.en, data = { projects: [], remotes: [] }, current = null, preview = null;
  const err = (e) => I.tr(String((e && e.message) || e));
  const fmtSize = (b) => { const u = ["B", "KB", "MB", "GB", "TB"]; let i = 0; b = Number(b) || 0; while (b >= 1024 && i < u.length - 1) { b /= 1024; i++; } return (i ? b.toFixed(1) : String(b)) + " " + u[i]; };
  const fmtTime = (t) => (t ? new Date(t * 1000).toLocaleString(I.lang === "de" ? "de-DE" : "en-GB") : "");
  const btn = (label, fn) => { const b = document.createElement("button"); b.type = "button"; b.className = "btn"; b.textContent = label; b.addEventListener("click", fn); return b; };
  const remoteName = (id) => (data.remotes.find((r) => r.id === id) || {}).name || id;

  function stateText(p) { return p.archived ? m.archived : p.pending ? m.pending : m.ok; }

  // Projektaufgaben laufen nur in Sandbox-Projekten. Der Server prüft das beim Anlegen und beim Start noch einmal.
  const usable = (p) => p.kind === "sandbox" && !p.archived;
  const startTask = (p) => { if (window.NuOrb) window.NuOrb.open({ kind: "coding", project: p.id }); else location.hash = "coding/" + p.id; };
  $("dTask").addEventListener("click", () => { if (current && usable(current)) startTask(current); });

  function showList() {
    const tb = $("projBody"); tb.replaceChildren();
    const list = data.projects.filter((p) => $("showArchived").checked || !p.archived);
    if (!list.length) { const td = tb.insertRow().insertCell(); td.colSpan = 4; td.className = "muted"; td.textContent = m.none; }
    for (const p of list) {
      const tr = tb.insertRow(); if (p.archived) tr.className = "muted";
      tr.insertCell().textContent = p.name;
      tr.insertCell().textContent = (m.kind[p.kind] || p.kind) + (p.kind === "remote" ? " · " + remoteName(p.workspace) : "");
      tr.insertCell().textContent = stateText(p);
      const go = tr.insertCell(); go.className = "acts";
      if (usable(p)) go.append(btn(I.lang === "de" ? DE.start_task : EN.start_task, () => startTask(p)), " ");
      go.append(btn(m.details, () => details(p.id).then(() => $("detail").scrollIntoView({ block: "start" }))));
    }
    const sel = $("nRemote"); sel.replaceChildren();
    for (const r of data.remotes) { const o = document.createElement("option"); o.value = r.id; o.textContent = r.name; sel.append(o); }
    const rb = $("remBody"); rb.replaceChildren();
    if (!data.remotes.length) { const td = rb.insertRow().insertCell(); td.colSpan = 5; td.className = "muted"; td.textContent = m.noRemotes; }
    for (const r of data.remotes) {
      const tr = rb.insertRow();
      tr.insertCell().textContent = r.name;
      const h = tr.insertCell(); h.className = "mono"; h.textContent = `${r.user}@${r.host}:${r.port}`;
      const ro = tr.insertCell(); ro.className = "mono"; ro.textContent = r.root;
      const f = tr.insertCell(); f.className = "mono"; f.textContent = r.fingerprint;
      tr.insertCell().append(btn(m.unregister, async () => {
        if (!confirm(m.sureRemote(r.name))) return;
        try { await I.api(`/api/projects/remotes/${encodeURIComponent(r.id)}/remove`, { confirm: true }); await load(); }
        catch (e) { $("listMsg").hidden = false; $("listMsg").textContent = err(e); }
      }));
    }
  }

  function row(tb, k, v, mono) {
    if (v === null || v === undefined || v === "") return;
    const tr = tb.insertRow(); tr.insertCell().textContent = k; const td = tr.insertCell(); td.textContent = String(v); if (mono) td.className = "mono";
  }

  async function details(id) {
    $("detail").hidden = false; $("dMsg").textContent = m.busy;
    let p;
    try { p = (await I.api(`/api/projects/${encodeURIComponent(id)}`)).project; }
    catch (e) { $("dMsg").textContent = err(e); return; }
    current = p; $("dMsg").textContent = "";
    $("dTitle").textContent = p.name; $("dTask").hidden = !usable(p); $("dTasks").href = "#coding/" + p.id;
    const tb = $("dBody"); tb.replaceChildren(); const r = m.rows;
    row(tb, r.path, p.path, true);
    row(tb, r.workspace, p.kind === "remote" ? remoteName(p.workspace) : m.kind[p.kind]);
    row(tb, r.git, p.git_remote, true); row(tb, r.model, p.model, true); row(tb, r.profile, p.profile, true);
    row(tb, r.created, fmtTime(p.created)); row(tb, r.desc, p.description);
    if (p.kind !== "remote") row(tb, r.verified, p.verified ? m.yes : m.no);
    if (p.stats) {
      row(tb, r.files, p.stats.files); row(tb, r.dirs, p.stats.dirs); row(tb, r.size, fmtSize(p.stats.bytes));
      if (p.stats.symlinks) row(tb, r.symlinks, p.stats.symlinks);
      if (p.stats.mounts) row(tb, r.mounts, p.stats.mounts);
      if (p.stats.truncated) row(tb, r.truncated, m.yes);
    }
    if (p.remote) { row(tb, r.host, `${p.remote.user}@${p.remote.host}:${p.remote.port} ${p.remote.root}`, true); row(tb, r.fp, p.remote.fingerprint, true); }
    $("dWarn").hidden = !p.error; $("dWarn").textContent = p.error ? I.tr(p.error) : "";
    $("dHint").hidden = !p.hint; $("dHint").textContent = p.hint ? (p.hint === "wird beim ersten Lauf angelegt" ? m.pending : I.tr(p.hint)) : "";
    $("dArchive").textContent = p.archived ? m.unarchive : m.archive;
    $("dRebind").hidden = p.kind === "remote";
  }

  async function act(fn, okText) {
    $("dMsg").textContent = m.busy;
    try { await fn(); await load(); $("dMsg").textContent = okText || m.saved; return true; }
    catch (e) { $("dMsg").textContent = err(e); return false; }
  }
  $("dRename").addEventListener("click", () => {
    if (!current) return;
    const n = prompt(m.newName, current.name); if (!n || n === current.name) return;
    const id = current.id;
    act(() => I.api(`/api/projects/${encodeURIComponent(id)}/rename`, { name: n })).then((ok) => ok && details(id));
  });
  $("dArchive").addEventListener("click", () => {
    if (!current) return;
    const id = current.id, arch = !current.archived;
    act(() => I.api(`/api/projects/${encodeURIComponent(id)}/archive`, { archived: arch })).then((ok) => ok && details(id));
  });
  $("dRebind").addEventListener("click", () => {
    if (!current || !confirm(m.sureRebind(current.name))) return;
    const id = current.id;
    act(() => I.api(`/api/projects/${encodeURIComponent(id)}/rebind`, { confirm: true })).then((ok) => ok && details(id));
  });
  $("dRemove").addEventListener("click", async () => {
    if (!current || !confirm(m.sureRemove(current.name))) return;
    const id = current.id;
    if (await act(() => I.api(`/api/projects/${encodeURIComponent(id)}/remove`, { confirm: true }), m.removed)) {
      current = null; $("detail").hidden = true; $("listMsg").hidden = false; $("listMsg").textContent = m.removed;
    }
  });
  $("showArchived").addEventListener("change", showList);

  const kindNote = () => {
    const k = $("nKind").value;
    $("nRemoteRow").hidden = k !== "remote";
    $("nKindNote").textContent = m.note[k] || "";
    const avail = (data.roots || {})[k];
    if (avail && !avail.available && k !== "remote") $("nKindNote").textContent += " (" + m.noRoot + ")";
  };
  $("nKind").addEventListener("change", kindNote);

  $("nCreate").addEventListener("click", async () => {
    const kind = $("nKind").value;
    const body = { name: $("nName").value, kind, path: $("nPath").value.trim(), existing: $("nExisting").checked,
                   git_remote: $("nGit").value.trim() || null, model: $("nModel").value.trim() || null,
                   profile: $("nProfile").value.trim() || null, description: $("nDesc").value };
    if (kind === "remote") body.workspace = $("nRemote").value || null;
    $("nCreate").disabled = true; $("nMsg").textContent = m.busy;
    try {
      const p = (await I.api("/api/projects/create", body)).project;
      $("nMsg").textContent = p.pending ? m.saved + " " + m.pending + "." : m.saved;
      for (const id of ["nName", "nPath", "nGit", "nModel", "nProfile", "nDesc"]) $(id).value = "";
      $("nExisting").checked = false;
      await load();
    } catch (e) { $("nMsg").textContent = err(e); }
    $("nCreate").disabled = false;
  });

  const remoteBody = () => ({ name: $("rName").value, host: $("rHost").value.trim(), port: Number($("rPort").value || 22),
                              user: $("rUser").value.trim(), root: $("rRoot").value.trim(), host_key: $("rKey").value.trim() });
  for (const id of ["rName", "rHost", "rPort", "rUser", "rRoot", "rKey"]) $(id).addEventListener("input", () => { preview = null; $("rConfirm").hidden = true; });
  $("rPreview").addEventListener("click", async () => {
    $("rMsg").textContent = m.busy; $("rConfirm").hidden = true; preview = null;
    try {
      const b = remoteBody();
      const pv = (await I.api("/api/projects/remotes/preview", b)).preview;
      preview = { body: b, fp: pv.fingerprint };
      $("rFp").textContent = pv.fingerprint; $("rKh").textContent = pv.known_hosts;
      $("rConfirm").hidden = false; $("rMsg").textContent = "";
    } catch (e) { $("rMsg").textContent = err(e); }
  });
  $("rSave").addEventListener("click", async () => {
    if (!preview) return;
    $("rMsg").textContent = m.busy;
    try {
      await I.api("/api/projects/remotes/add", { ...preview.body, confirm_fingerprint: preview.fp });
      preview = null; $("rConfirm").hidden = true; $("rMsg").textContent = m.saved;
      for (const id of ["rName", "rHost", "rUser", "rRoot", "rKey"]) $(id).value = "";
      $("rPort").value = "22";
      await load();
    } catch (e) { $("rMsg").textContent = err(e); }
  });

  async function load() {
    data = await I.api("/api/projects");
    showList(); kindNote();
  }

  I.api("/api/projects").then((d) => {
    I.init(d, { en: EN, de: DE }, "h_list");
    m = M[I.lang] || M.en;
    data = d;
    $("nKind").value = d.default_kind || "sandbox";
    showList(); kindNote();
  }).catch((e) => { $("listMsg").hidden = false; $("listMsg").textContent = err(e); });
};
