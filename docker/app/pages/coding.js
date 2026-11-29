// NuOrb (Docker): Coding-Bereich im Admin-Panel (Masterauftrag Abschnitt 20, Phase 1). Projektleiste aus /api/projects,
// Aufgaben je Projekt aus /api/tasks?project=, Aufgabe anlegen mit Budget-Vorschlag, Ereignisverlauf (Polling alle 3 s),
// Freigabekarte once/deny mit Werkzeug und Argumenten, Pausieren, Fortsetzen, Abbrechen. Code nur lesend: Diff der
// Aufgabe aus dem Ereignisprotokoll, sonst ein Hinweis. Hash #coding/<projekt-id> wählt das Projekt (NuAdmin.sub()).
// Ausgabe nur über textContent, Ereignisse nur über addEventListener (CSP ohne Inline).
(window.NuPages = window.NuPages || {}).coding = function () {
  const $ = (id) => document.getElementById(id);
  const I = window.NuI18n;
  const EN = {
    h_projects: "Projects", projects_note: "Choose a project. Projects are managed under “Projects”.",
    h_tasks: "Tasks", th_title: "Title", th_state: "State", th_usage: "Usage", th_updated: "Updated",
    appr_title: "Approval needed", appr_note: "Allow runs exactly this one action. Deny stops it; the task continues without it.",
    appr_once: "Allow once", appr_deny: "Deny", pause: "Pause", resume: "Resume", cancel: "Cancel",
    quarantine: "Move to quarantine", h_code: "Code", h_output: "Output", h_events: "Events", live: "Update live",
    th_time: "Time", th_event: "Event", th_text: "Details", h_new: "New task", f_title: "Title", f_prompt: "Instruction",
    budget: "Budget (suggestion)", budget_note: "Suggested limits. When one is reached the task pauses and waits for you. Local models cost nothing.",
    b_tokens: "Tokens", b_minutes: "Run time (minutes)", b_steps: "Model steps", b_tools: "Tool calls", create: "Start task",
    show_archived: "Show archived tasks", in_title: "The agent asks", in_answer: "Answer", in_send: "Send answer",
    steer_lbl: "Additional instruction for the running task", steer_send: "Send instruction", fork: "Branch off as new task",
    h_sessions: "Sessions", sessions_note: "Hermes sessions of this task (its own, the one it was branched from, its branches).",
    sessions_load: "Show sessions", verify: "Check event chain",
  };
  const DE = {
    h_projects: "Projekte", projects_note: "Wähle ein Projekt. Projekte verwaltest du unter „Projekte“.",
    h_tasks: "Aufgaben", th_title: "Titel", th_state: "Zustand", th_usage: "Verbrauch", th_updated: "Aktualisiert",
    appr_title: "Freigabe nötig", appr_note: "Erlauben führt genau diese eine Aktion aus. Ablehnen verhindert sie; die Aufgabe läuft ohne sie weiter.",
    appr_once: "Einmal erlauben", appr_deny: "Ablehnen", pause: "Pausieren", resume: "Fortsetzen", cancel: "Abbrechen",
    quarantine: "In Quarantäne verschieben", h_code: "Code", h_output: "Ausgabe", h_events: "Ereignisse", live: "Live aktualisieren",
    th_time: "Zeit", th_event: "Ereignis", th_text: "Details", h_new: "Neue Aufgabe", f_title: "Titel", f_prompt: "Auftrag",
    budget: "Budget (Vorschlag)", budget_note: "Vorgeschlagene Grenzen. Ist eine erreicht, pausiert die Aufgabe und wartet auf dich. Lokale Modelle kosten nichts.",
    b_tokens: "Token", b_minutes: "Laufzeit (Minuten)", b_steps: "Modellschritte", b_tools: "Werkzeugaufrufe", create: "Aufgabe starten",
    show_archived: "Archivierte Aufgaben zeigen", in_title: "Der Agent fragt", in_answer: "Antwort", in_send: "Antwort senden",
    steer_lbl: "Zusatzanweisung für die laufende Aufgabe", steer_send: "Anweisung senden", fork: "Als neue Aufgabe abzweigen",
    h_sessions: "Sitzungen", sessions_note: "Hermes-Sitzungen dieser Aufgabe (eigene, Quelle einer Abzweigung, Abzweigungen).",
    sessions_load: "Sitzungen zeigen", verify: "Ereigniskette prüfen",
  };
  const M = {
    de: { all: "Alle Aufgaben", none: "Noch keine Aufgaben.", noProjects: "Noch keine Projekte. Lege eines unter „Projekte“ an.",
          manage: "Projekte verwalten", open: "Öffnen", locked: "gesperrt", busy: "Einen Moment …", saved: "Erledigt.",
          forProject: (n) => `Die Aufgabe gehört zum Projekt „${n}“.`, forNone: "Die Aufgabe gehört zu keinem Projekt.",
          notHere: "Der Aufgaben-Runner läuft nicht in diesem Prozess. Aufgaben werden gespeichert, aber nicht ausgeführt.",
          need: "Titel und Auftrag eintragen.", noDiff: "Noch kein Diff. Hier erscheinen die Änderungen am Code, sobald der Coding-Agent sie meldet.",
          diffFrom: (s, t) => `Stand ${t}${s ? " (" + s + ")" : ""}.`, diffCut: " Gekürzt.",
          sureCancel: "Aufgabe abbrechen? Ein laufender Schritt wird gestoppt. Das lässt sich nicht fortsetzen.",
          sureUnknown: (x) => `Bei früheren Aktionen ist unklar, ob sie ausgeführt wurden: ${x}. Prüfe das selbst. Trotzdem fortsetzen?`,
          sureQuar: "Die Aufgabe ist gesperrt, weil ihre Dateien nicht stimmen. In die Quarantäne verschieben? Es wird nichts gelöscht.",
          blockedBy: "wartet", routes: { voice: "Sprach-Gateway", coding: "Coding-Sandbox" },
          diffMore: "Unvollständig:", diffFiles: "Dateien:",
          facts: { blocked: "Wartet, weil", route: "Weg", workdir: "Arbeitsordner", state: "Zustand", reason: "Grund", project: "Projekt", tokens: "Token", runtime: "Laufzeit", steps: "Modellschritte",
                   tools: "Werkzeugaufrufe", cost: "Kosten", attempt: "Versuch", created: "Angelegt", by: "Von", error: "Fehler", run: "Run" },
          appr: { tool: "Werkzeug", args: "Argumente", command: "Befehl", description: "Beschreibung" },
          costLocal: "0 (lokal)", estimate: " (geschätzt)", min: "min", of: "von",
          ev: { "task.created": "Angelegt", transition: "Zustand", command: "Befehl", "budget.set": "Budget", usage: "Verbrauch",
                "run.submitting": "Run startet", "run.linked": "Run", "run.ended": "Run beendet", "action.started": "Aktion",
                "action.finished": "Aktion fertig", "action.unknown": "Ergebnis unbekannt", "actions.acknowledged": "Bestätigt",
                "approval.pending": "Freigabe angefragt", "approval.settled": "Freigabe beantwortet", output: "Ausgabe", note: "Notiz", diff: "Diff" },
          failed: "fehlgeschlagen", ok: "fertig",
          archive: "Archivieren", unarchive: "Zurückholen", archived: "archiviert", due: "Frist abgelaufen",
          retention: (n) => `Archivierte Aufgaben bleiben erhalten. Nach ${n} Tagen werden sie nur markiert, gelöscht wird nie automatisch.`,
          forkTitle: "Titel der neuen Aufgabe:", forkPrompt: "Auftrag für die neue Aufgabe:",
          forkNote: "Hermes kopiert die ganze bisherige Sitzung in die neue und beendet die alte als abgezweigt.",
          sessRel: { own: "eigene", parent: "Quelle", fork: "Abzweigung" },
          sessSt: { ok: "", not_started: "noch nicht gestartet", not_found: "bei Hermes nicht gefunden", unreachable: "Hermes nicht erreichbar", unsupported: "nicht verfügbar", unknown: "unbekannt" },
          chainOk: (n, s) => `Kette in Ordnung: ${n} Einträge, ${s} ältere Segmente.`, chainBad: (e) => `Kette gebrochen: ${e}`,
          sent: "Gesendet.", notAccepted: "Hermes hat nicht angenommen." },
    en: { all: "All tasks", none: "No tasks yet.", noProjects: "No projects yet. Add one under “Projects”.",
          manage: "Manage projects", open: "Open", locked: "locked", busy: "One moment …", saved: "Done.",
          forProject: (n) => `The task belongs to the project “${n}”.`, forNone: "The task belongs to no project.",
          notHere: "The task runner does not run in this process. Tasks are stored but not executed.",
          need: "Enter a title and an instruction.", noDiff: "No diff yet. Code changes appear here as soon as the coding agent reports them.",
          diffFrom: (s, t) => `As of ${t}${s ? " (" + s + ")" : ""}.`, diffCut: " Shortened.",
          sureCancel: "Cancel the task? A running step is stopped. It cannot be resumed.",
          sureUnknown: (x) => `For earlier actions it is unclear whether they ran: ${x}. Check this yourself. Resume anyway?`,
          sureQuar: "The task is locked because its files do not match. Move it to quarantine? Nothing is deleted.",
          blockedBy: "waiting", routes: { voice: "Voice gateway", coding: "Coding sandbox" },
          diffMore: "Incomplete:", diffFiles: "Files:",
          facts: { blocked: "Waiting because", route: "Route", workdir: "Working folder", state: "State", reason: "Reason", project: "Project", tokens: "Tokens", runtime: "Run time", steps: "Model steps",
                   tools: "Tool calls", cost: "Cost", attempt: "Attempt", created: "Created", by: "By", error: "Error", run: "Run" },
          appr: { tool: "Tool", args: "Arguments", command: "Command", description: "Description" },
          costLocal: "0 (local)", estimate: " (estimated)", min: "min", of: "of",
          ev: { "task.created": "Created", transition: "State", command: "Command", "budget.set": "Budget", usage: "Usage",
                "run.submitting": "Run starting", "run.linked": "Run", "run.ended": "Run ended", "action.started": "Action",
                "action.finished": "Action done", "action.unknown": "Result unknown", "actions.acknowledged": "Acknowledged",
                "approval.pending": "Approval requested", "approval.settled": "Approval answered", output: "Output", note: "Note", diff: "Diff" },
          failed: "failed", ok: "done",
          archive: "Archive", unarchive: "Restore", archived: "archived", due: "retention period over",
          retention: (n) => `Archived tasks are kept. After ${n} days they are only marked, nothing is ever deleted automatically.`,
          forkTitle: "Title of the new task:", forkPrompt: "Instruction for the new task:",
          forkNote: "Hermes copies the whole session so far into the new one and ends the old one as branched.",
          sessRel: { own: "own", parent: "source", fork: "branch" },
          sessSt: { ok: "", not_started: "not started yet", not_found: "not found in Hermes", unreachable: "Hermes not reachable", unsupported: "not available", unknown: "unknown" },
          chainOk: (n, s) => `Chain intact: ${n} entries, ${s} older segments.`, chainBad: (e) => `Chain broken: ${e}`,
          sent: "Sent.", notAccepted: "Hermes did not accept it." },
  };
  const LBL_EN = { queued: "Waiting to start", planning: "Planning", running: "Running", waiting_for_approval: "Waiting for approval",
                   paused: "Paused", completed: "Completed", failed: "Failed", cancelled: "Cancelled", interrupted: "Interrupted",
                   timed_out: "Timed out" };
  const PID = /^p_[0-9a-f]{16}$/, TID = /^t_[0-9a-f]{16}$/;
  // Gründe des Runners (nuorb_tasks/tasks_api, deutsch) und Hinweise zum Diff für Englisch
  const SRV_EN = { "Coding-Gateway nicht eingerichtet": "Coding gateway not set up", "Projektliste nicht verfügbar": "Project list not available",
                   "Projekt unbekannt oder nicht lesbar": "Project unknown or not readable", "Projekt archiviert oder unbekannt": "Project archived or unknown",
                   "Projektordner ungültig": "Project folder invalid", "Projektart local wird noch nicht ausgeführt": "Projects of type local are not run yet",
                   "Projektart remote wird noch nicht ausgeführt": "Projects of type remote are not run yet",
                   "terminal: Änderungen durch Shell-Befehle sind nicht enthalten": "terminal: changes made by shell commands are not included",
                   "write_file: ohne Diff im Ergebnis": "write_file: no diff in the result", "patch: ohne Diff im Ergebnis": "patch: no diff in the result" };
  const srv = (x) => { const v = String(x || ""); if (I.lang !== "en") return v; if (SRV_EN[v]) return SRV_EN[v];
                       const mm = v.match(/^Diff nicht verfügbar für (\d+) Werkzeugaufruf\(e\)$/); return mm ? `Diff not available for ${mm[1]} tool call(s)` : I.tr(v); };
  let m = M.en, labels = LBL_EN, projects = [], project = null, tasks = [], sel = null, selTask = null, timer = null, busy = false;
  const sub = (window.NuAdmin && window.NuAdmin.sub && window.NuAdmin.sub()) || "";
  project = PID.test(sub) ? sub : null;

  const err = (e) => I.tr(String((e && e.message) || e));
  const key = () => (window.crypto && crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(16).slice(2));
  const fmtTime = (t) => (t ? new Date(t * 1000).toLocaleString(I.lang === "de" ? "de-DE" : "en-GB") : "");
  const fmtNum = (n) => Number(n || 0).toLocaleString(I.lang === "de" ? "de-DE" : "en-GB");
  const lbl = (s) => labels[s] || s || "";
  const projName = (id) => (projects.find((p) => p.id === id) || {}).name || id || "";
  const btn = (label, fn, cls) => { const b = document.createElement("button"); b.type = "button"; b.className = "btn" + (cls ? " " + cls : ""); b.textContent = label; b.addEventListener("click", fn); return b; };
  const row = (tb, k, v, mono) => {
    if (v === null || v === undefined || v === "") return;
    const tr = tb.insertRow(); tr.insertCell().textContent = k; const td = tr.insertCell(); td.textContent = String(v); if (mono) td.className = "mono";
  };
  const alive = () => window.NuAdmin && window.NuAdmin.current && window.NuAdmin.current() === "coding" && document.getElementById("cdTasks");

  // ---------------- Projektleiste
  function showProjects() {
    const bar = $("cdProjects"); bar.replaceChildren();
    const all = btn(m.all, () => { location.hash = "coding"; }, project ? "" : "primary");
    bar.append(all);
    for (const p of projects.filter((x) => !x.archived)) {
      bar.append(" ", btn(p.name, () => { location.hash = "coding/" + p.id; }, p.id === project ? "primary" : ""));
    }
    const a = document.createElement("a"); a.href = "#projekte"; a.textContent = m.manage;
    bar.append(" ", a);
    $("cdProjMsg").hidden = projects.length > 0; $("cdProjMsg").textContent = projects.length ? "" : m.noProjects;
    $("cdNewFor").textContent = project ? m.forProject(projName(project)) : m.forNone;
    if (project) $("cdListTitle").textContent = `${I.lang === "de" ? "Aufgaben" : "Tasks"} · ${projName(project)}`;
  }

  // ---------------- Aufgabenliste
  function usageText(t) {
    const u = t.usage || {}, b = t.budget || {};
    return `${fmtNum((u.tokens_in || 0) + (u.tokens_out || 0))}${b.max_tokens ? " " + m.of + " " + fmtNum(b.max_tokens) : ""} Token · ${fmtNum(u.steps)} / ${fmtNum(u.tool_calls)}`;
  }
  function showTasks() {
    const tb = $("cdTasks"); tb.replaceChildren();
    if (!tasks.length) { const td = tb.insertRow().insertCell(); td.colSpan = 5; td.className = "muted"; td.textContent = m.none; }
    for (const t of [...tasks].sort((a, b) => (b.updated_at || 0) - (a.updated_at || 0))) {
      const tr = tb.insertRow();
      if (t.locked) {
        tr.className = "muted";
        tr.insertCell().textContent = t.id; tr.insertCell().textContent = m.locked;
        const r = tr.insertCell(); r.colSpan = 2; r.textContent = I.tr(t.locked);
        tr.insertCell().append(btn(m.open, () => openLocked(t.id)));
        continue;
      }
      tr.insertCell().textContent = t.title;
      tr.insertCell().textContent = lbl(t.state) + (t.waiting || t.input ? " !" : "") + (t.blocked ? ` · ${m.blockedBy}: ${srv(t.blocked)}` : "")
        + (t.archived ? ` · ${m.archived}${t.retention_due ? " (" + m.due + ")" : ""}` : "");
      tr.insertCell().textContent = usageText(t);
      tr.insertCell().textContent = fmtTime(t.updated_at);
      tr.insertCell().append(btn(m.open, () => select(t.id)));
    }
  }
  const listUrl = () => {
    const q = new URLSearchParams();
    if (project) q.set("project", project);
    if ($("cdShowArchived").checked) q.set("archived", "all");
    const s = q.toString();
    return "/api/tasks" + (s ? "?" + s : "");
  };
  async function loadTasks() {
    const d = await I.api(listUrl());
    if (d.retention_days) $("cdRetention").textContent = m.retention(d.retention_days);
    tasks = Array.isArray(d.tasks) ? d.tasks : [];
    $("cdRunner").hidden = !!(d.runner && d.runner.here); $("cdRunner").textContent = m.notHere;
    showTasks();
    return d;
  }

  // ---------------- Details
  function eventText(e) {
    const d = e.data || {};
    switch (e.type) {
      case "task.created": return d.title || "";
      case "transition": return `${lbl(d.from)} → ${lbl(d.to)}${d.reason ? " (" + d.reason + ")" : ""}${d.error ? ": " + d.error : ""}`;
      case "command": return `${d.cmd || ""}${d.source ? " · " + d.source : ""}`;
      case "usage": return Object.entries(d).filter(([, v]) => v).map(([k, v]) => `${k} ${v}`).join(", ");
      case "run.submitting": return `#${d.attempt || ""}`;
      case "run.linked": return d.run_id || "";
      case "run.ended": return `${d.status || ""}${d.error ? ": " + d.error : ""}`;
      case "action.started": return `${d.tool || ""} ${d.preview || ""}`.trim();
      case "action.finished": return `${d.tool || ""} ${d.error ? m.failed : m.ok}`.trim();
      case "action.unknown": return d.id || "";
      case "approval.pending": return `${d.tool ? d.tool + ": " : ""}${d.command || d.description || ""}`;
      case "approval.settled": return d.choice || d.by || "";
      case "output": return String(d.text || "").slice(0, 200);
      case "note": return d.text || "";
      case "budget.set": return Object.entries(d.budget || {}).map(([k, v]) => `${k} ${v}`).join(", ");
      case "diff": return d.truncated ? m.diffCut.trim() : "";
      default: return "";
    }
  }
  function showDetail(d) {
    const t = d.task; selTask = t;
    $("cdDetail").hidden = false; $("cdTitle").textContent = t.title;
    const tb = $("cdFacts"); tb.replaceChildren(); const f = m.facts, u = t.usage || {}, b = t.budget || {};
    row(tb, f.state, lbl(t.state)); row(tb, f.blocked, t.blocked ? srv(t.blocked) : ""); row(tb, f.reason, t.reason, true);
    row(tb, f.route, t.run_route ? (m.routes[t.run_route] || t.run_route) : ""); row(tb, f.workdir, t.workdir, true);
    row(tb, f.project, t.project ? projName(t.project) : "");
    row(tb, f.tokens, `${fmtNum((u.tokens_in || 0) + (u.tokens_out || 0))}${b.max_tokens ? " " + m.of + " " + fmtNum(b.max_tokens) : ""}`);
    row(tb, f.runtime, `${Math.round((u.runtime_s || 0) / 60)} ${m.min}${b.max_runtime_s ? " " + m.of + " " + Math.round(b.max_runtime_s / 60) + " " + m.min : ""}`);
    row(tb, f.steps, `${fmtNum(u.steps)}${b.max_steps ? " " + m.of + " " + fmtNum(b.max_steps) : ""}`);
    row(tb, f.tools, `${fmtNum(u.tool_calls)}${b.max_tool_calls ? " " + m.of + " " + fmtNum(b.max_tool_calls) : ""}`);
    row(tb, f.cost, u.cost ? String(u.cost) + (u.cost_estimated ? m.estimate : "") : m.costLocal);
    row(tb, f.attempt, t.attempt || ""); row(tb, f.run, t.run_id, true);
    row(tb, f.created, fmtTime(t.created_at)); row(tb, f.by, t.created_by, true); row(tb, f.error, t.error);
    // Freigabekarte
    const pa = t.state === "waiting_for_approval" ? t.pending_approval : null;
    $("cdApproval").hidden = !pa;
    const at = $("cdApprFacts"); at.replaceChildren();
    if (pa) { row(at, m.appr.tool, pa.tool, true); row(at, m.appr.args, pa.args, true); row(at, m.appr.command, pa.command, true); row(at, m.appr.description, pa.description); }
    // Knöpfe je Zustand
    const st = t.state;
    $("cdPause").hidden = !["queued", "planning", "running", "waiting_for_approval"].includes(st);
    $("cdResume").hidden = !["paused", "interrupted"].includes(st);
    $("cdCancel").hidden = ["completed", "failed", "cancelled", "timed_out"].includes(st);
    $("cdQuarantine").hidden = true;
    // Rückfrage des Agenten (Hermes clarify): Antwort per Auswahl oder Text
    const pi = st === "waiting_for_approval" ? t.pending_input : null;
    $("cdInput").hidden = !pi;
    if (pi) {
      $("cdInQuestion").textContent = pi.question || "";
      const ch = $("cdInChoices"); ch.replaceChildren();
      for (const c of pi.choices || []) ch.append(btn(c, () => { $("cdInText").value = c; }), " ");
    }
    $("cdSteerRow").hidden = st !== "running";
    $("cdFork").hidden = ["planning", "running", "waiting_for_approval"].includes(st);
    const archivable = ["completed", "failed", "cancelled", "timed_out", "paused", "interrupted"].includes(st);
    $("cdArchive").hidden = !(t.archived || archivable);
    $("cdArchive").textContent = t.archived ? m.unarchive : m.archive;
    // Code (nur lesend)
    const diff = t.diff;
    $("cdDiff").hidden = !(diff && diff.text);
    $("cdDiff").textContent = diff && diff.text ? diff.text : "";
    let note = diff && diff.text ? m.diffFrom(diff.source, fmtTime(diff.at)) + (diff.truncated ? m.diffCut : "") : m.noDiff;
    if (diff && diff.files && diff.files.length) note += " " + m.diffFiles + " " + diff.files.join(", ") + ".";
    if (diff && diff.incomplete && diff.notes && diff.notes.length) note += " " + m.diffMore + " " + diff.notes.map(srv).join("; ") + ".";
    $("cdDiffNote").textContent = note;
    $("cdOutput").textContent = t.output_tail || "";
    const eb = $("cdEvents"); eb.replaceChildren();
    for (const e of [...(d.events || [])].filter((x) => x.type !== "run.cursor").reverse()) {
      const tr = eb.insertRow();
      tr.insertCell().textContent = fmtTime(e.ts);
      tr.insertCell().textContent = m.ev[e.type] || e.type;
      const c = tr.insertCell(); c.className = "mono"; c.textContent = eventText(e);
    }
  }
  async function loadDetail() {
    if (!sel) return;
    try { showDetail(await I.api(`/api/tasks/${encodeURIComponent(sel)}?limit=150`)); }
    catch (e) { $("cdMsg").textContent = err(e); }
  }
  function select(id) {
    if (!TID.test(id)) return;
    sel = id; $("cdMsg").textContent = ""; loadDetail();
  }
  function openLocked(id) {
    sel = null; selTask = { id };
    $("cdDetail").hidden = false; $("cdTitle").textContent = id;
    for (const x of ["cdFacts", "cdApprFacts", "cdEvents"]) $(x).replaceChildren();
    $("cdApproval").hidden = true; $("cdPause").hidden = true; $("cdResume").hidden = true; $("cdCancel").hidden = true;
    for (const x of ["cdInput", "cdSteerRow", "cdFork", "cdArchive"]) $(x).hidden = true;
    $("cdQuarantine").hidden = false; $("cdDiff").hidden = true; $("cdDiffNote").textContent = ""; $("cdOutput").textContent = "";
    $("cdMsg").textContent = m.locked;
  }

  // ---------------- Befehle
  async function command(action, body) {
    if (!selTask || busy) return;
    busy = true; $("cdMsg").textContent = m.busy;
    const id = selTask.id;
    try {
      await I.api(`/api/tasks/${encodeURIComponent(id)}/${action}`, { idempotency_key: key(), ...body });
      $("cdMsg").textContent = m.saved;
    } catch (e) {
      if (action === "resume" && e.data && e.data.code === "needs_decision" && !body.acknowledge_unknown) {
        busy = false;
        if (confirm(m.sureUnknown(I.tr(e.message)))) return command("resume", { acknowledge_unknown: true });
        $("cdMsg").textContent = ""; return;
      }
      $("cdMsg").textContent = err(e);
    } finally { busy = false; }
    await refresh();
  }
  // Antwort immer an genau die angezeigte Freigabe (request_id, execution_generation); passt sie nicht mehr: 409
  const approval = (decision) => {
    const pa = selTask && selTask.pending_approval;
    if (!pa) return;
    const body = { decision, request_id: pa.request_id };
    if (pa.execution_generation !== null && pa.execution_generation !== undefined && pa.execution_generation !== "") {
      body.execution_generation = /^\d+$/.test(String(pa.execution_generation)) ? Number(pa.execution_generation) : pa.execution_generation;
    }
    command("approval", body);
  };
  $("cdOnce").addEventListener("click", () => approval("once"));
  $("cdDeny").addEventListener("click", () => approval("deny"));
  $("cdPause").addEventListener("click", () => command("pause", {}));
  $("cdResume").addEventListener("click", () => command("resume", {}));
  $("cdCancel").addEventListener("click", () => { if (confirm(m.sureCancel)) command("cancel", {}); });
  // Rückfrage beantworten, Zusatzanweisung, Abzweigen, Archiv
  async function extra(action, body, clear) {
    if (!selTask || busy) return null;
    busy = true; $("cdMsg").textContent = m.busy;
    let r = null;
    try {
      r = await I.api(`/api/tasks/${encodeURIComponent(selTask.id)}/${action}`, { idempotency_key: key(), ...body });
      $("cdMsg").textContent = m.sent; if (clear) $(clear).value = "";
    } catch (e) { $("cdMsg").textContent = e.data && e.data.code === "not_accepted" ? m.notAccepted + " " + err(e) : err(e); }
    finally { busy = false; }
    await refresh();
    return r;
  }
  $("cdInSend").addEventListener("click", () => { const a = $("cdInText").value.trim(); if (a) extra("answer", { answer: a }, "cdInText"); });
  $("cdSteerSend").addEventListener("click", () => { const x = $("cdSteerText").value.trim(); if (x) extra("steer", { text: x }, "cdSteerText"); });
  $("cdArchive").addEventListener("click", () => { if (selTask) extra(selTask.archived ? "unarchive" : "archive", {}); });
  $("cdFork").addEventListener("click", async () => {
    if (!selTask) return;
    const title = prompt(m.forkNote + "\n\n" + m.forkTitle, selTask.title || ""); if (!title) return;
    const text = prompt(m.forkPrompt, ""); if (!text) return;
    const r = await extra("fork", { title, prompt: text });
    if (r && r.task) select(r.task.id);
  });
  $("cdShowArchived").addEventListener("change", () => refresh());
  $("cdSessLoad").addEventListener("click", async () => {
    if (!selTask) return;
    const tb = $("cdSess"); tb.replaceChildren();
    try {
      const d = await I.api(`/api/tasks/${encodeURIComponent(selTask.id)}/sessions`);
      for (const x of d.sessions || []) {
        const tr = tb.insertRow(), sv = x.session || {};
        tr.insertCell().textContent = m.sessRel[x.relation] || x.relation;
        const c = tr.insertCell(); c.className = "mono"; c.textContent = x.id;
        tr.insertCell().textContent = [m.sessSt[x.status] ?? x.status, sv.title, sv.message_count != null ? sv.message_count + " msg" : "",
                                       sv.end_reason || ""].filter(Boolean).join(" · ");
      }
    } catch (e) { const td = tb.insertRow().insertCell(); td.textContent = err(e); }
  });
  $("cdVerify").addEventListener("click", async () => {
    if (!selTask) return;
    $("cdVerifyMsg").textContent = m.busy;
    try {
      const v = await I.api(`/api/tasks/${encodeURIComponent(selTask.id)}/verify`);
      $("cdVerifyMsg").textContent = v.ok ? m.chainOk(v.records, v.segments) : m.chainBad(v.error || "");
    } catch (e) { $("cdVerifyMsg").textContent = err(e); }
  });
  $("cdQuarantine").addEventListener("click", async () => {
    if (!selTask || !confirm(m.sureQuar)) return;
    try { await I.api(`/api/tasks/${encodeURIComponent(selTask.id)}/quarantine`, { confirm: true }); $("cdMsg").textContent = m.saved; $("cdDetail").hidden = true; selTask = null; }
    catch (e) { $("cdMsg").textContent = err(e); }
    await refresh();
  });

  // ---------------- Anlegen mit Budget-Vorschlag
  function fillBudget(b) {
    b = b || {};
    $("cdBTokens").value = b.max_tokens ?? ""; $("cdBSteps").value = b.max_steps ?? ""; $("cdBTools").value = b.max_tool_calls ?? "";
    $("cdBMinutes").value = b.max_runtime_s ? String(Math.round(b.max_runtime_s / 60)) : "";
  }
  function budgetBody() {
    const out = {}, num = (id) => { const v = $(id).value.trim(); return /^\d{1,9}$/.test(v) ? Number(v) : null; };
    const t = num("cdBTokens"), mi = num("cdBMinutes"), s = num("cdBSteps"), w = num("cdBTools");
    if (t !== null) out.max_tokens = t; if (mi !== null) out.max_runtime_s = mi * 60;
    if (s !== null) out.max_steps = s; if (w !== null) out.max_tool_calls = w;
    return out;
  }
  let createKey = key();   // gleicher Schlüssel bei Doppelklick oder Wiederholung nach Netzfehler
  for (const id of ["cdNTitle", "cdNPrompt"]) $(id).addEventListener("input", () => { createKey = key(); });
  $("cdCreate").addEventListener("click", async () => {
    const title = $("cdNTitle").value.trim(), prompt = $("cdNPrompt").value;
    if (!title || !prompt.trim()) { $("cdNMsg").textContent = m.need; return; }
    $("cdCreate").disabled = true; $("cdNMsg").textContent = m.busy;
    try {
      const body = { title, prompt, budget: budgetBody(), idempotency_key: createKey };
      if (project) body.project = project;
      const r = await I.api("/api/tasks", body);
      $("cdNTitle").value = ""; $("cdNPrompt").value = ""; createKey = key();
      $("cdNMsg").textContent = m.saved;
      await loadTasks(); select(r.task.id);
    } catch (e) { $("cdNMsg").textContent = err(e); }
    $("cdCreate").disabled = false;
  });

  // ---------------- Laden und Polling
  async function refresh() {
    if (!alive()) return stop();
    try { await loadTasks(); $("cdListMsg").hidden = true; } catch (e) { $("cdListMsg").hidden = false; $("cdListMsg").textContent = err(e); }
    if (sel) await loadDetail();
  }
  function stop() { if (timer) clearInterval(timer); timer = null; }
  timer = setInterval(() => { if (!alive()) return stop(); if (!document.hidden && $("cdLive").checked && !busy) refresh(); }, 3000);

  Promise.all([I.api("/api/projects").catch(() => ({ projects: [] })), I.api(listUrl())])
    .then(([pd, td]) => {
      I.init(td, { en: EN, de: DE }, "h_tasks");
      m = M[I.lang] || M.en;
      labels = I.lang === "de" ? (td.labels || LBL_EN) : LBL_EN;
      projects = Array.isArray(pd.projects) ? pd.projects : [];
      tasks = Array.isArray(td.tasks) ? td.tasks : [];
      $("cdRunner").hidden = !!(td.runner && td.runner.here); $("cdRunner").textContent = m.notHere;
      fillBudget(td.default_budget);
      if (td.retention_days) $("cdRetention").textContent = m.retention(td.retention_days);
      showProjects(); showTasks();
    })
    .catch((e) => { $("cdListMsg").hidden = false; $("cdListMsg").textContent = err(e); });
};
