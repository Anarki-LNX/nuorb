// NuOrb (Docker): Bereich „Aufgaben“ im Admin-Panel (Kennung: coding). Projektleiste aus /api/projects,
// Aufgaben je Projekt aus /api/tasks?project=, Aufgabe anlegen mit Budget-Vorschlag, Ereignisverlauf (alle 3 s, ohne laufende Aufgabe alle 15 s),
// Freigabekarte once/deny mit Werkzeug und Argumenten, Pausieren, Fortsetzen, Abbrechen. Code nur lesend: Diff der
// Aufgabe aus dem Ereignisprotokoll, sonst ein Hinweis. Hash #coding/<projekt-id> wählt das Projekt,
// #coding/<aufgaben-id> öffnet eine Aufgabe (NuAdmin.sub()).
// Ausgabe nur über textContent, Ereignisse nur über addEventListener (CSP ohne Inline).
(window.NuPages = window.NuPages || {}).coding = function () {
  const $ = (id) => document.getElementById(id);
  const I = window.NuI18n;
  const EN = {
    h_tasks: "Tasks", tech: "Technical details", write: "Write the instruction",
    output_note: "This text comes from the model. NuOrb has not checked it independently. That includes any test results it names. You find recorded commands and their output below under “Command output”.",
    code_note: "Only changes that tools reported as a diff. The list can be incomplete, for example after shell commands.",
    th_title: "Title", th_state: "State", th_updated: "Updated",
    appr_title: "Approval needed", appr_note: "Allow runs exactly this one action. Deny stops it; the task continues without it.",
    appr_once: "Allow once", appr_deny: "Deny", pause: "Pause", resume: "Resume", cancel: "Cancel",
    quarantine: "Move to quarantine", h_code: "Changed files", h_output: "Result", h_events: "Events", live: "Update live",
    th_time: "Time", th_event: "Event", th_text: "Details", h_new: "New project task", f_title: "Title", f_prompt: "Instruction",
    budget: "Budget (suggestion)", budget_note: "Suggested limits. When one is reached the task pauses and waits for you. Local models cost nothing. Model rounds cannot be limited per task, only per run (agent.max_turns, 200 in coding). Every resume starts a new run.",
    b_tokens: "Tokens", b_minutes: "Run time (minutes)", b_tools: "Tool calls", create: "Start project task",
    show_archived: "Show archived tasks", in_title: "The agent asks", in_answer: "Answer", in_send: "Send answer",
    steer_lbl: "Additional instruction for the running task", steer_send: "Send instruction", fork: "Branch off as new task",
    h_sessions: "Sessions", sessions_note: "Hermes sessions of this task (its own, the one it was branched from, its branches).",
    sessions_load: "Show sessions", verify: "Check event chain",
  };
  const DE = {
    h_tasks: "Aufgaben", tech: "Technische Details", write: "Auftrag schreiben",
    output_note: "Dieser Text kommt vom Modell. NuOrb hat ihn nicht unabhängig geprüft. Das gilt auch für Testergebnisse, die es nennt. Aufgezeichnete Befehle und ihre Ausgaben findest du weiter unten unter „Kommandoausgaben“.",
    code_note: "Nur Änderungen, die Werkzeuge als Diff gemeldet haben. Die Liste kann unvollständig sein, zum Beispiel nach Shell-Befehlen.",
    th_title: "Titel", th_state: "Zustand", th_updated: "Aktualisiert",
    appr_title: "Freigabe nötig", appr_note: "Erlauben führt genau diese eine Aktion aus. Ablehnen verhindert sie; die Aufgabe läuft ohne sie weiter.",
    appr_once: "Einmal erlauben", appr_deny: "Ablehnen", pause: "Pausieren", resume: "Fortsetzen", cancel: "Abbrechen",
    quarantine: "In Quarantäne verschieben", h_code: "Geänderte Dateien", h_output: "Ergebnis", h_events: "Ereignisse", live: "Live aktualisieren",
    th_time: "Zeit", th_event: "Ereignis", th_text: "Details", h_new: "Neue Projektaufgabe", f_title: "Titel", f_prompt: "Auftrag",
    budget: "Budget (Vorschlag)", budget_note: "Vorgeschlagene Grenzen. Ist eine erreicht, pausiert die Aufgabe und wartet auf dich. Lokale Modelle kosten nichts. Modellrunden lassen sich nicht je Aufgabe begrenzen, nur je Lauf (agent.max_turns, im Coding 200). Jedes Fortsetzen beginnt einen neuen Lauf.",
    b_tokens: "Token", b_minutes: "Laufzeit (Minuten)", b_tools: "Werkzeugaufrufe", create: "Projektaufgabe starten",
    show_archived: "Archivierte Aufgaben zeigen", in_title: "Der Agent fragt", in_answer: "Antwort", in_send: "Antwort senden",
    steer_lbl: "Zusatzanweisung für die laufende Aufgabe", steer_send: "Anweisung senden", fork: "Als neue Aufgabe abzweigen",
    h_sessions: "Sitzungen", sessions_note: "Hermes-Sitzungen dieser Aufgabe (eigene, Quelle einer Abzweigung, Abzweigungen).",
    sessions_load: "Sitzungen zeigen", verify: "Ereigniskette prüfen",
  };
  const M = {
    de: { all: "Alle Aufgaben", none: "Noch keine Aufgaben.", noProjects: "Noch keine Projekte. Lege eines unter „Projekte“ an.",
          manage: "Projekte verwalten", open: "Öffnen", locked: "gesperrt", busy: "Einen Moment …", saved: "Erledigt.",
          forProject: (n) => `Die Aufgabe gehört zum Projekt „${n}“.`, forNone: "Wähle zuerst oben ein Projekt. Coding-Aufgaben starten nur mit Projekt und laufen nur in der Coding-Sandbox.",
          forGone: "Dieses Projekt ist nicht verfügbar: nicht gefunden, archiviert oder die Projektliste lässt sich nicht laden. Hier startet keine Aufgabe.",
          notHere: "Der Aufgaben-Runner läuft nicht in diesem Prozess. Aufgaben werden gespeichert, aber nicht ausgeführt.",
          need: "Titel und Auftrag eintragen.", noDiff: "Noch kein Diff. Hier erscheinen die Änderungen am Code, sobald der Coding-Agent sie meldet.",
          diffFrom: (s, t) => `Stand ${t}${s ? " (" + s + ")" : ""}.`, diffCut: " Gekürzt.",
          sureCancel: "Aufgabe abbrechen? Ein laufender Schritt wird gestoppt. Das lässt sich nicht fortsetzen.",
          sureUnknown: (x) => `Bei früheren Aktionen ist unklar, ob sie ausgeführt wurden: ${x}. Prüfe das selbst. Trotzdem fortsetzen?`,
          sureQuar: "Die Aufgabe ist gesperrt, weil ihre Dateien nicht stimmen. In die Quarantäne verschieben? Es wird nichts gelöscht.",
          blockedBy: "wartet", routes: { voice: "Sprach-Gateway", coding: "Coding-Sandbox" },
          diffMore: "Unvollständig:", diffFiles: "Dateien:",
          kinds: { coding: "Projektaufgabe", general: "Allgemeine Aufgabe" }, noProject: "Ohne Projekt",
          facts: { kind: "Art", last: "Zuletzt", blocked: "Wartet, weil", route: "Weg", workdir: "Arbeitsordner", state: "Zustand", reason: "Grund", project: "Projekt", tokens: "Token", runtime: "Laufzeit", steps: "Modellschritte",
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
          sent: "Gesendet.", notAccepted: "Hermes hat nicht angenommen.",
          inChanged: "Die Rückfrage hat sich geändert. Dein Text gehörte zur vorigen und wurde verworfen.",
          codes: { approval_mismatch: "Das gehört zu einer anderen Freigabe oder Rückfrage. Es wurde nichts gesendet. Bitte die aktuelle Anzeige prüfen.",
                   approval_unbound: "Diese Freigabe lässt sich keinem Aufruf eindeutig zuordnen. Es wurde nichts freigegeben. Du kannst ablehnen.",
                   invalid_transition: "Das passt nicht mehr zum Zustand der Aufgabe. Es wurde nichts gesendet. Bitte die aktuelle Anzeige prüfen.",
                   outcome_unknown: "Unklar, ob es angekommen ist. Es wird nicht automatisch noch einmal gesendet. Prüfe zuerst den Stand der Aufgabe." },
          pv: { load: "Vorschau wird geladen …", none: "Keine Vorschau verfügbar. Was genau ausgeführt würde, ist nicht bekannt.",
                complete: "Alle Argumente werden gezeigt.", part: "UNVOLLSTÄNDIG: Nicht alle Argumente werden gezeigt.",
                clear: "Erkannte Wirkung. Das heißt nicht, dass die Aktion harmlos ist.", unclear: "UNKLAR: Was die Aktion bewirkt, steht nicht sicher fest.",
                effects: "Erkannte Wirkungen:", args: "Argumente:", targets: "Ziele:" } },
    en: { all: "All tasks", none: "No tasks yet.", noProjects: "No projects yet. Add one under “Projects”.",
          manage: "Manage projects", open: "Open", locked: "locked", busy: "One moment …", saved: "Done.",
          forProject: (n) => `The task belongs to the project “${n}”.`, forNone: "Choose a project above first. Coding tasks start only with a project and run only in the coding sandbox.",
          forGone: "This project is not available: not found, archived, or the project list cannot be loaded. No task starts here.",
          notHere: "The task runner does not run in this process. Tasks are stored but not executed.",
          need: "Enter a title and an instruction.", noDiff: "No diff yet. Code changes appear here as soon as the coding agent reports them.",
          diffFrom: (s, t) => `As of ${t}${s ? " (" + s + ")" : ""}.`, diffCut: " Shortened.",
          sureCancel: "Cancel the task? A running step is stopped. It cannot be resumed.",
          sureUnknown: (x) => `For earlier actions it is unclear whether they ran: ${x}. Check this yourself. Resume anyway?`,
          sureQuar: "The task is locked because its files do not match. Move it to quarantine? Nothing is deleted.",
          blockedBy: "waiting", routes: { voice: "Voice gateway", coding: "Coding sandbox" },
          diffMore: "Incomplete:", diffFiles: "Files:",
          kinds: { coding: "Project task", general: "General task" }, noProject: "No project",
          facts: { kind: "Type", last: "Latest", blocked: "Waiting because", route: "Route", workdir: "Working folder", state: "State", reason: "Reason", project: "Project", tokens: "Tokens", runtime: "Run time", steps: "Model steps",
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
          sent: "Sent.", notAccepted: "Hermes did not accept it.",
          inChanged: "The question has changed. Your text belonged to the previous one and was discarded.",
          codes: { approval_mismatch: "This belongs to another approval or question. Nothing was sent. Please check what is shown now.",
                   approval_unbound: "This approval cannot be matched to exactly one call. Nothing was approved. You can deny it.",
                   invalid_transition: "This no longer fits the state of the task. Nothing was sent. Please check what is shown now.",
                   outcome_unknown: "It is unclear whether this arrived. It is not sent again automatically. Check the state of the task first." },
          pv: { load: "Loading preview …", none: "No preview available. What exactly would run is not known.",
                complete: "All arguments are shown.", part: "INCOMPLETE: not all arguments are shown.",
                clear: "Detected effect. This does not mean the action is harmless.", unclear: "UNCLEAR: it is not certain what the action does.",
                effects: "Detected effects:", args: "Arguments:", targets: "Targets:" } },
  };
  const LBL_EN = { queued: "Waiting to start", planning: "Planning", running: "Running", waiting_for_approval: "Waiting for approval",
                   paused: "Paused", completed: "Completed", failed: "Failed", cancelled: "Cancelled", interrupted: "Interrupted",
                   timed_out: "Timed out" };
  const PID = /^p_[0-9a-f]{16}$/, TID = /^t_[0-9a-f]{16}$/;
  const DONE = ["completed", "failed", "cancelled", "timed_out"];
  // Gründe des Runners (nuorb_tasks/tasks_api, deutsch) und Hinweise zum Diff für Englisch
  const SRV_EN = { "Coding-Aufgabe ohne Projekt: Sie startet nicht. Wähle zuerst ein Projekt und lege die Aufgabe dort an.":
                     "Coding task without a project: it does not start. Choose a project first and create the task there.",
                   "Das Gerät, das diese Aufgabe angelegt hat, darf keine Coding-Aufgaben starten (Geräterecht „coding“)":
                     "The device that created this task is not allowed to start coding tasks (device right “coding”)",
                   "Coding-Recht des Geräts gerade nicht prüfbar": "The device's coding right cannot be checked right now",
                   "Coding-Gateway nicht eingerichtet": "Coding gateway not set up", "Projektliste nicht verfügbar": "Project list not available",
                   "Projekt unbekannt oder nicht lesbar": "Project unknown or not readable", "Projekt archiviert oder unbekannt": "Project archived or unknown",
                   "Projektordner ungültig": "Project folder invalid", "Projektart local wird noch nicht ausgeführt": "Projects of type local are not run yet",
                   "Projektart remote wird noch nicht ausgeführt": "Projects of type remote are not run yet",
                   "terminal: Änderungen durch Shell-Befehle sind nicht enthalten": "terminal: changes made by shell commands are not included",
                   "write_file: ohne Diff im Ergebnis": "write_file: no diff in the result", "patch: ohne Diff im Ergebnis": "patch: no diff in the result" };
  const srv = (x) => { const v = String(x || ""); if (I.lang !== "en") return v; if (SRV_EN[v]) return SRV_EN[v];
                       const mm = v.match(/^Diff nicht verfügbar für (\d+) Werkzeugaufruf\(e\)$/); return mm ? `Diff not available for ${mm[1]} tool call(s)` : I.tr(v); };
  let m = M.en, labels = LBL_EN, projects = [], project = null, tasks = [], sel = null, selTask = null, timer = null, busy = false;
  let view = null, lastDetail = null;   // Code-Ansicht (NuCode) und zuletzt gezeigte Aufgabe
  let inputSig = "", previewSig = "";   // gezeigte Rückfrage; Freigabe, zu der die Vorschau gehört
  let eventSig = "", cells = [];        // Stand der Ereignisliste; Stellen für geschwärzte Vorschauen {id, el}
  const sub = (window.NuAdmin && window.NuAdmin.sub && window.NuAdmin.sub()) || "";
  project = PID.test(sub) ? sub : null;

  const err = (e) => I.tr(String((e && e.message) || e));
  // Verständliche Meldung zu 409 und 504. Ohne Antwort des Servers ist der Ausgang genauso unklar wie bei 504.
  const unclearEnd = (e) => !(e && e.data) || e.data.code === "outcome_unknown";
  const cmdErr = (e) => (unclearEnd(e) ? m.codes.outcome_unknown : e.data.code === "not_accepted" ? m.notAccepted + " " + err(e) : m.codes[e.data.code] || err(e));
  let unclear = {};   // Inhalt → Schlüssel: Klickt der Mensch nach unklarem Ausgang noch einmal, erkennt der Server es wieder
  async function sendOnce(id, action, body) {
    const sig = JSON.stringify([id, action, body]), k = unclear[sig] || key();
    delete unclear[sig];
    try { return await I.api(`/api/tasks/${encodeURIComponent(id)}/${action}`, { idempotency_key: k, ...body }); }
    catch (e) { if (unclearEnd(e)) unclear[sig] = k; throw e; }
  }
  const key = () => (window.crypto && crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(16).slice(2));
  const fmtTime = (t) => (t ? new Date(t * 1000).toLocaleString(I.lang === "de" ? "de-DE" : "en-GB") : "");
  const fmtNum = (n) => Number(n || 0).toLocaleString(I.lang === "de" ? "de-DE" : "en-GB");
  // Abbruch verlangt, der Lauf ist aber noch nicht zu Ende (Server: cancelling, Zustand paused)
  const lbl = (s) => labels[s] || s || "";
  const lblOf = (t) => (t.cancelling ? (I.lang === "de" ? "Wird abgebrochen" : "Cancelling") : lbl(t.state));
  const projName = (id) => (projects.find((p) => p.id === id) || {}).name || id || "";
  const btn = (label, fn, cls) => { const b = document.createElement("button"); b.type = "button"; b.className = "btn" + (cls ? " " + cls : ""); b.textContent = label; b.addEventListener("click", fn); return b; };
  const row = (tb, k, v, mono) => {
    if (v === null || v === undefined || v === "") return;
    const tr = tb.insertRow(); tr.insertCell().textContent = k; const td = tr.insertCell();
    // Befehle und Argumente (auch in der Freigabekarte): unsichtbare Zeichen und Zeilenumbrüche sichtbar machen
    if (mono) { td.className = "mono"; window.NuCode.show(td, String(v)); } else td.textContent = String(v);
  };
  // Nur diese Seite, nicht eine neu geladene mit denselben IDs (#coding → #coding/<projekt-id>, T9 und T11)
  const own = $("cdTasks");
  const alive = () => !!own && window.NuAdmin && window.NuAdmin.current && window.NuAdmin.current() === "coding" && $("cdTasks") === own;
  // Unverändertes nicht neu aufbauen: Fokus, Markierung und Rollposition bleiben, nichts springt
  const shown = {};
  const once = (id, sig, fn) => { sig = JSON.stringify(sig); if (shown[id] !== sig) { shown[id] = sig; fn($(id)); } };
  const fill = (id, rows) => once(id, rows, (tb) => { tb.replaceChildren(); for (const r of rows) row(tb, ...r); });

  // ---------------- Projektleiste
  // Grund, warum hier keine Aufgabe starten kann, sonst "". Die Grenze selbst setzt der Server (T10).
  const noStart = () => (!project ? m.forNone : projects.some((x) => x.id === project && !x.archived) ? "" : m.forGone);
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
    $("cdNewFor").textContent = noStart() || m.forProject(projName(project));
    $("cdCreate").disabled = !!noStart();
    if (project) $("cdListTitle").textContent = `${I.lang === "de" ? "Aufgaben" : "Tasks"} · ${projName(project)}`;
  }

  // ---------------- Aufgabenliste
  function showTasks() {
    const list = tasks.map((t) => [t.id, t.title, t.state, t.cancelling, t.waiting, t.input, t.blocked, t.archived, t.retention_due, t.project, t.updated_at, t.locked]);
    once("cdTasks", [list, projects.map((p) => [p.id, p.name])], listTasks);
  }
  function listTasks(tb) {
    tb.replaceChildren();
    if (!tasks.length) { const td = tb.insertRow().insertCell(); td.colSpan = 4; td.className = "muted"; td.textContent = m.none; }
    for (const t of [...tasks].sort((a, b) => (b.updated_at || 0) - (a.updated_at || 0))) {
      const tr = tb.insertRow();
      if (t.locked) {
        tr.className = "muted";
        tr.insertCell().textContent = t.id; tr.insertCell().textContent = m.locked;
        tr.insertCell().textContent = I.tr(t.locked);
        tr.insertCell().append(btn(m.open, () => openLocked(t.id)));
        continue;
      }
      const name = window.NuCode.show(tr.insertCell(), t.title || ""), meta = document.createElement("span");
      meta.className = "cd-meta"; window.NuCode.show(meta, t.project ? `${m.kinds.coding} · ${projName(t.project)}` : m.noProject); name.append(meta);
      tr.insertCell().textContent = lblOf(t) + (t.waiting || t.input ? " !" : "") + (t.blocked ? ` · ${m.blockedBy}: ${srv(t.blocked)}` : "")
        + (t.archived ? ` · ${m.archived}${t.retention_due ? " (" + m.due + ")" : ""}` : "");
      tr.insertCell().textContent = fmtTime(t.updated_at);
      tr.insertCell().append(btn(m.open, () => select(t.id, true)));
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
    if (!alive()) return d;      // inzwischen steht hier eine andere Seite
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
      case "action.started": return d.tool || "";
      case "action.finished": return `${d.tool || ""} ${d.error ? m.failed : m.ok}`.trim();
      case "action.unknown": return d.id || "";
      case "approval.pending": return d.tool || "";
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
    $("cdDetail").hidden = false;
    once("cdTitle", [t.id, t.title], (e) => { e.replaceChildren(); window.NuCode.show(e, t.title || ""); });
    const f = m.facts, u = t.usage || {}, b = t.budget || {};
    const last = [...(d.events || [])].reverse().find((e) => !["run.cursor", "usage", "output"].includes(e.type));
    fill("cdMain", [
      [f.kind, m.kinds[t.kind] || ""], [f.project, t.project ? projName(t.project) : m.noProject, true], [f.state, lblOf(t)],
      [f.blocked, t.blocked ? srv(t.blocked) : ""], [f.reason, t.reason, true], [f.error, t.error],
      [f.last, last ? `${m.ev[last.type] || last.type} · ${fmtTime(last.ts)}` : ""]]);
    fill("cdFacts", [
      [f.route, t.run_route ? (m.routes[t.run_route] || t.run_route) : ""], [f.workdir, t.workdir, true],
      [f.tokens, `${fmtNum((u.tokens_in || 0) + (u.tokens_out || 0))}${b.max_tokens ? " " + m.of + " " + fmtNum(b.max_tokens) : ""}`],
      [f.runtime, `${Math.round((u.runtime_s || 0) / 60)} ${m.min}${b.max_runtime_s ? " " + m.of + " " + Math.round(b.max_runtime_s / 60) + " " + m.min : ""}`],
      [f.steps, u.steps ? fmtNum(u.steps) : ""],     // ohne Grenze: max_steps wirkt nicht, Hermes meldet meist keine
      [f.tools, `${fmtNum(u.tool_calls)}${b.max_tool_calls ? " " + m.of + " " + fmtNum(b.max_tool_calls) : ""}`],
      [f.cost, u.cost ? String(u.cost) + (u.cost_estimated ? m.estimate : "") : m.costLocal],
      [f.attempt, t.attempt || ""], [f.run, t.run_id, true], [f.created, fmtTime(t.created_at)], [f.by, t.created_by, true]]);
    // Freigabekarte
    const pa = t.state === "waiting_for_approval" ? t.pending_approval : null;
    $("cdApproval").hidden = !pa;
    once("cdApprFacts", pa && [t.id, pa.request_id, pa.execution_generation, pa.tool, pa.args, pa.command, pa.description], (at) => {
      at.replaceChildren(); if (!pa) return;
      row(at, m.appr.tool, pa.tool, true); row(at, m.appr.args, pa.args, true); row(at, m.appr.command, pa.command, true); row(at, m.appr.description, pa.description, true);
    });
    loadPreview(t.id, pa);
    // Knöpfe je Zustand
    const st = t.state;
    $("cdPause").hidden = !["queued", "planning", "running", "waiting_for_approval"].includes(st);
    $("cdResume").hidden = t.cancelling || !["paused", "interrupted"].includes(st);
    $("cdCancel").hidden = t.cancelling || ["completed", "failed", "cancelled", "timed_out"].includes(st);
    $("cdQuarantine").hidden = true;
    // Rückfrage des Agenten (Hermes clarify): Antwort per Auswahl oder Text
    const pi = st === "waiting_for_approval" ? t.pending_input : null;
    $("cdInput").hidden = !pi;
    // Wechselt die Frage beim Tippen, gehört der Text noch zur vorigen: verwerfen statt der neuen zuschlagen
    const inNow = pi ? JSON.stringify([t.id, pi.request_id, pi.execution_generation]) : "";
    if (inNow !== inputSig) {
      if (inputSig && pi && $("cdInText").value.trim()) $("cdMsg").textContent = m.inChanged;
      $("cdInText").value = ""; inputSig = inNow;
    }
    if (pi) {
      $("cdInQuestion").textContent = pi.question || "";
      once("cdInChoices", [inNow, pi.choices], (ch) => {
        ch.replaceChildren();
        for (const c of pi.choices || []) ch.append(btn(c, () => { $("cdInText").value = c; }), " ");
      });
    }
    $("cdSteerRow").hidden = st !== "running";
    $("cdFork").hidden = t.cancelling || ["planning", "running", "waiting_for_approval"].includes(st);
    const archivable = ["completed", "failed", "cancelled", "timed_out", "paused", "interrupted"].includes(st);
    $("cdArchive").hidden = !(t.archived || archivable);
    $("cdArchive").textContent = t.archived ? m.unarchive : m.archive;
    // Code (nur lesend): Dateien und Zeilen zeigt die Code-Ansicht. Den Rohtext nicht: Er zeigte auch zurückgehaltene Dateien.
    const diff = t.diff;
    lastDetail = d; if (view) view.task(d);
    let note = diff && diff.text ? m.diffFrom(diff.source, fmtTime(diff.at)) + (diff.truncated ? m.diffCut : "") : m.noDiff;
    if (diff && diff.files && diff.files.length) note += " " + m.diffFiles + " " + diff.files.join(", ") + ".";
    if (diff && diff.incomplete && diff.notes && diff.notes.length) note += " " + m.diffMore + " " + diff.notes.map(srv).join("; ") + ".";
    once("cdDiffNote", note, (e) => window.NuCode.showLines(e, note));
    once("cdOutput", t.output_tail || "", (e) => window.NuCode.showLines(e, t.output_tail || ""));
    showEvents(t.id, d.events || []);
  }
  // Vorschau der Freigabe (M29-06), nur Anzeige: einmal je Freigabe laden, eine verspätete Antwort nie zur nächsten
  // zeigen. Fehlt sie oder ist sie unvollständig oder unklar, steht das immer da.
  async function loadPreview(id, pa) {
    const sig = pa ? JSON.stringify([id, pa.request_id, pa.execution_generation]) : "", box = $("cdApprPreview");
    if (sig === previewSig) return;
    previewSig = sig; box.replaceChildren();
    if (!pa) return;
    box.textContent = m.pv.load;
    let v = null;
    try { v = (await I.api(`/api/tasks/${encodeURIComponent(id)}/preview`)).preview; } catch { /* unten: keine Vorschau */ }
    if (sig !== previewSig || !alive()) return;
    if (!v || v.request_id !== pa.request_id) v = null;
    showPreview(box, v);
  }
  function showPreview(box, v) {
    const p = (text, cls) => { const e = document.createElement("p"); if (cls) e.className = cls; window.NuCode.show(e, text); box.append(e); };
    const txt = (x) => (x && x[I.lang === "de" ? "de" : "en"]) || "";
    box.replaceChildren();
    if (!v) { p(m.pv.none, "warn"); return; }
    p(v.complete === true ? m.pv.complete : m.pv.part, v.complete === true ? "muted" : "warn");
    p(v.unclear === false ? m.pv.clear : m.pv.unclear, v.unclear === false ? "muted" : "warn");
    for (const r of v.unclear_reasons || []) p("· " + txt(r.text), "warn");
    if ((v.effects || []).length) p(m.pv.effects);
    for (const e of v.effects || []) {
      p(`· ${txt(e.label)}: ${e.action || ""}${(e.flags || []).length ? " [" + e.flags.join(", ") + "]" : ""}`
        + ((e.targets || []).length ? ` · ${m.pv.targets} ${e.targets.join(" · ")}` : ""));
    }
    if ((v.arguments || []).length) p(m.pv.args);
    for (const a of v.arguments || []) {
      p(a.name);
      const pre = document.createElement("pre"); pre.className = "mono"; window.NuCode.showLines(pre, a.value); box.append(pre);
    }
  }
  // Vorschauen (Befehle, Argumente) kommen geschwärzt aus der Code-Ansicht, nie aus dem Ereignis selbst. Unverändert
  // wird die Liste nicht neu aufgebaut, sonst verlöre der Knopf für das Original bei jeder Abfrage den Fokus.
  function showEvents(id, events) {
    const first = events[0] || {}, last = events[events.length - 1] || {};
    const now = last.seq === undefined ? "" : [id, events.length, first.seq, last.seq].join("|");
    if (now && now === eventSig) return;
    eventSig = now;
    const eb = $("cdEvents"), keys = window.NuCode.eventKeys(events); eb.replaceChildren(); cells = [];
    for (let i = events.length - 1; i >= 0; i--) {
      const e = events[i];
      if (e.type === "run.cursor") continue;
      const tr = eb.insertRow();
      tr.insertCell().textContent = fmtTime(e.ts);
      tr.insertCell().textContent = m.ev[e.type] || e.type;
      const c = tr.insertCell(); c.className = "mono"; window.NuCode.show(c, eventText(e));
      if (keys[i]) { const el = document.createElement("span"); c.append(" ", el); cells.push({ id: keys[i], el }); }
    }
    if (view) view.events(cells);
  }
  async function loadDetail() {
    if (!sel) return;
    const id = sel;
    try {
      const d = await I.api(`/api/tasks/${encodeURIComponent(id)}?limit=150`);
      if (id !== sel || !alive()) return;         // inzwischen ist eine andere Aufgabe gewählt
      showDetail(d);
      if (jump) { jump = false; toDetail(); }     // nur nach einem Klick, nie durch die laufende Abfrage
    } catch (e) { if (id === sel && alive()) $("cdMsg").textContent = err(e); }
  }
  let jump = false;
  function toDetail() { $("cdTitle").focus({ preventScroll: true }); $("cdDetail").scrollIntoView({ block: "start" }); }
  function select(id, show) {
    if (!TID.test(id)) return;
    sel = id; jump = !!show; $("cdMsg").textContent = ""; loadDetail();
  }
  function openLocked(id) {
    sel = null; selTask = { id };
    $("cdDetail").hidden = false; $("cdTitle").textContent = id;
    for (const x of ["cdMain", "cdFacts", "cdApprFacts", "cdEvents"]) $(x).replaceChildren();
    for (const x of Object.keys(shown)) if (x !== "cdTasks") delete shown[x];
    $("cdApproval").hidden = true; $("cdPause").hidden = true; $("cdResume").hidden = true; $("cdCancel").hidden = true;
    for (const x of ["cdInput", "cdSteerRow", "cdFork", "cdArchive"]) $(x).hidden = true;
    loadPreview("", null); inputSig = ""; $("cdInText").value = "";
    lastDetail = null; eventSig = ""; cells = []; if (view) { view.task(null); view.events(cells); }
    $("cdQuarantine").hidden = false; $("cdDiffNote").textContent = ""; $("cdOutput").textContent = "";
    $("cdMsg").textContent = m.locked;
    toDetail();
  }

  // ---------------- Befehle
  async function command(action, body) {
    if (!selTask || busy) return;
    busy = true; $("cdMsg").textContent = m.busy;
    const id = selTask.id;
    try {
      await sendOnce(id, action, body);
      $("cdMsg").textContent = m.saved;
    } catch (e) {
      if (action === "resume" && e.data && e.data.code === "needs_decision" && !body.acknowledge_unknown) {
        busy = false;
        if (confirm(m.sureUnknown(I.tr(e.message)))) return command("resume", { acknowledge_unknown: true });
        $("cdMsg").textContent = ""; return;
      }
      $("cdMsg").textContent = cmdErr(e);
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
      r = await sendOnce(selTask.id, action, body);
      $("cdMsg").textContent = m.sent; if (clear) $(clear).value = "";
    } catch (e) { $("cdMsg").textContent = cmdErr(e); }
    finally { busy = false; }
    await refresh();
    return r;
  }
  // Antwort nur auf die angezeigte Rückfrage, sonst lehnt der Server sie ab (409)
  $("cdInSend").addEventListener("click", () => {
    const a = $("cdInText").value.trim(), pi = selTask && selTask.pending_input;
    if (!a || !pi) return;
    const body = { answer: a, request_id: pi.request_id };
    if (pi.execution_generation !== null && pi.execution_generation !== undefined) body.execution_generation = pi.execution_generation;
    extra("answer", body, "cdInText");
  });
  $("cdSteerSend").addEventListener("click", () => { const x = $("cdSteerText").value.trim(); if (x) extra("steer", { text: x }, "cdSteerText"); });
  $("cdArchive").addEventListener("click", () => { if (selTask) extra(selTask.archived ? "unarchive" : "archive", {}); });
  $("cdFork").addEventListener("click", async () => {
    if (!selTask) return;
    const title = prompt(m.forkNote + "\n\n" + m.forkTitle, selTask.title || ""); if (!title) return;
    const text = prompt(m.forkPrompt, ""); if (!text) return;
    const r = await extra("fork", { title, prompt: text });
    if (r && r.task) select(r.task.id, true);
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
    $("cdBTokens").value = b.max_tokens ?? ""; $("cdBTools").value = b.max_tool_calls ?? "";
    $("cdBMinutes").value = b.max_runtime_s ? String(Math.round(b.max_runtime_s / 60)) : "";
  }
  function budgetBody() {
    const out = {}, num = (id) => { const v = $(id).value.trim(); return /^\d{1,9}$/.test(v) ? Number(v) : null; };
    const t = num("cdBTokens"), mi = num("cdBMinutes"), w = num("cdBTools");
    if (t !== null) out.max_tokens = t; if (mi !== null) out.max_runtime_s = mi * 60;
    if (w !== null) out.max_tool_calls = w;
    return out;
  }
  let createKey = key();   // gleicher Schlüssel bei Doppelklick oder Wiederholung nach Netzfehler
  for (const id of ["cdNTitle", "cdNPrompt"]) $(id).addEventListener("input", () => { createKey = key(); });
  $("cdCreate").addEventListener("click", async () => {
    const title = $("cdNTitle").value.trim(), prompt = $("cdNPrompt").value;
    if (noStart()) { $("cdNMsg").textContent = noStart(); return; }
    if (!title || !prompt.trim()) { $("cdNMsg").textContent = m.need; return; }
    $("cdCreate").disabled = true; $("cdNMsg").textContent = m.busy;
    try {
      const body = { title, prompt, kind: "coding", project, budget: budgetBody(), idempotency_key: createKey };
      const r = await I.api("/api/tasks", body);
      $("cdNTitle").value = ""; $("cdNPrompt").value = ""; createKey = key();
      $("cdNMsg").textContent = m.saved;
      await loadTasks(); select(r.task.id, true);
    } catch (e) { $("cdNMsg").textContent = err(e); }
    $("cdCreate").disabled = !!noStart();
  });

  // ---------------- Laden und Polling
  async function refresh() {
    if (!alive()) return stop();
    try { await loadTasks(); $("cdListMsg").hidden = true; } catch (e) { if (!alive()) return stop(); $("cdListMsg").hidden = false; $("cdListMsg").textContent = err(e); }
    if (sel) await loadDetail();
  }
  function stop() { if (timer) clearInterval(timer); timer = null; }
  let quiet = 0;                 // läuft keine Aufgabe, reicht jede fünfte Abfrage (15 statt 3 Sekunden)
  const working = () => tasks.some((t) => !t.locked && !DONE.includes(t.state)) || (sel && selTask && selTask.id === sel && !DONE.includes(selTask.state));
  timer = setInterval(() => {
    if (!alive()) return stop();
    if (document.hidden || !$("cdLive").checked || busy || (!working() && ++quiet % 5)) return;
    refresh();
  }, 3000);

  Promise.all([I.api("/api/projects").catch(() => ({ projects: [] })), I.api(listUrl())])
    .then(([pd, td]) => {
      if (!alive()) return stop();
      I.init(td, { en: EN, de: DE }, "h_tasks");
      m = M[I.lang] || M.en;
      labels = I.lang === "de" ? (td.labels || LBL_EN) : LBL_EN;
      projects = Array.isArray(pd.projects) ? pd.projects : [];
      tasks = Array.isArray(td.tasks) ? td.tasks : [];
      $("cdRunner").hidden = !!(td.runner && td.runner.here); $("cdRunner").textContent = m.notHere;
      fillBudget(td.default_budget);
      if (td.retention_days) $("cdRetention").textContent = m.retention(td.retention_days);
      showProjects(); showTasks();
      $("cdTech").open = !!(window.NuAdmin.mode && window.NuAdmin.mode() === "expert");   // nur Darstellung
      const locked = tasks.find((t) => t.id === sub && t.locked);
      if (locked) openLocked(sub); else select(sub, true);      // #coding/<aufgaben-id>
      // Code-Ansicht (NuCode, unten): Fragment nachladen, dann Projekt und schon gewählte Aufgabe übergeben
      return window.NuCode.mount($("cdDetail"), $("cdDiff"), project).then((v) => { view = v; if (v && lastDetail) { v.task(lastDetail); v.events(cells); } });
    })
    .catch((e) => { if (alive()) { $("cdListMsg").hidden = false; $("cdListMsg").textContent = err(e); } });
};

// ==================================================================== Code-Ansicht (M20-03, M20-05), rein lesend
// Dateibaum, Datei abschnittsweise, Textsuche, Änderungen und Kommandoausgaben einer Aufgabe. Daten nur über POST
// /api/code/* (nuorb_code_view.py), Fragment parts/coding-code.html. Inhalte kommen nur als Textknoten in die Seite,
// unsichtbare Zeichen und Zeichen für die Schreibrichtung werden als ⟦U+202E⟧ sichtbar.
// Bewusst ohne Syntaxhervorhebung: Abschnitte und Diffs beginnen oft mitten in Kommentaren oder Zeichenketten. Ein
// kleiner Einfärber läge dann falsch und könnte ausgeführten Code wie einen Kommentar aussehen lassen.
window.NuCode = (function () {
  // Steuer- und Formatzeichen, Zeilentrenner, Leerzeichen außer dem normalen, Surrogate, private und unsichtbare Zeichen
  const INV = /[\p{Cc}\p{Cf}\p{Zl}\p{Zp}\p{Zs}\p{Cs}\p{Co}\p{Default_Ignorable_Code_Point}⠀]/u;
  const BIDI = new Set([0x061c, 0x200e, 0x200f, 0x202a, 0x202b, 0x202c, 0x202d, 0x202e, 0x2066, 0x2067, 0x2068, 0x2069]);
  const MAX_MARKS = 2000;   // so viele Markierungen je Ansicht als eigenes Element, danach als normaler Text (nie unsichtbar)

  // Text in Stücke zerlegen: {t, inv, bidi}. count zählt mit: {left, inv, bidi}
  function pieces(text, count) {
    text = String(text);
    if (!/[^\x20-\x7e\t]/.test(text)) return text ? [{ t: text }] : [];
    const out = []; let plain = "";
    for (const ch of text) {
      if (ch === " " || ch === "\t" || !INV.test(ch)) { plain += ch; continue; }
      const cp = ch.codePointAt(0), bidi = BIDI.has(cp);
      const label = `⟦U+${cp.toString(16).toUpperCase().padStart(4, "0")}⟧`;
      count.inv++; if (bidi) count.bidi++;
      if (count.left <= 0) { plain += label; continue; }
      count.left--;
      if (plain) out.push({ t: plain });
      out.push({ t: label, inv: true, bidi }); plain = "";
    }
    if (plain) out.push({ t: plain });
    return out;
  }
  const counter = () => ({ left: MAX_MARKS, inv: 0, bidi: 0 });
  function show(el, text, count) {
    for (const p of pieces(text, count || counter())) {
      if (!p.inv) { el.append(document.createTextNode(p.t)); continue; }
      const s = document.createElement("span"); s.className = p.bidi ? "cv-inv bidi" : "cv-inv"; s.textContent = p.t; el.append(s);
    }
    return el;
  }
  // Ersetzt den Inhalt von el. Wie show, aber Zeilenumbrüche (\n und \r\n) bleiben Umbrüche.
  function showLines(el, text) {
    const c = counter(); el.replaceChildren();
    String(text).split(/\r?\n/).forEach((s, i) => { if (i) el.append("\n"); show(el, s, c); });
    return el;
  }
  // Schlüssel der geschwärzten Vorschauen je Ereignis oder null: seq|Art|Stelle, im Datensatz von hinten gezählt (so wie
  // preview_view in nuorb_code_view.py). Dadurch passt er auch, wenn vorn Ereignisse fehlen.
  function eventKeys(events) {
    const out = new Array(events.length).fill(null), count = {};
    for (let i = events.length - 1; i >= 0; i--) {
      const { seq, type } = events[i];
      if (!Number.isInteger(seq) || (type !== "action.started" && type !== "approval.pending")) continue;
      const k = `${seq}|${type}`; count[k] = (count[k] || 0) + 1; out[i] = `${k}|${count[k]}`;
    }
    return out;
  }
  // Nächster Eintrag im Dateibaum für eine Taste. rows: [{level, dir, expanded}]. {focus}, {toggle} oder null
  function treeKey(rows, i, key) {
    const r = rows[i];
    if (!r) return rows.length ? { focus: 0 } : null;
    switch (key) {
      case "ArrowDown": return { focus: Math.min(i + 1, rows.length - 1) };
      case "ArrowUp": return { focus: Math.max(i - 1, 0) };
      case "Home": return { focus: 0 };
      case "End": return { focus: rows.length - 1 };
      case "ArrowRight":
        if (!r.dir) return null;
        if (!r.expanded) return { toggle: true };
        return rows[i + 1] && rows[i + 1].level > r.level ? { focus: i + 1 } : null;
      case "ArrowLeft":
        if (r.dir && r.expanded) return { toggle: true };
        for (let k = i - 1; k >= 0; k--) if (rows[k].level < r.level) return { focus: k };
        return null;
      default: return null;
    }
  }
  // Ändert sich nur, wenn es für die Aufgabe etwas Neues zu holen gibt (sonst lüde jede Abfrage alles neu)
  function taskSig(d) {
    const t = d.task || {}, diff = t.diff || {};
    const acts = (d.events || []).filter((e) => /^(action\.|approval\.pending$|diff$)/.test(e.type));
    const last = acts.length ? acts[acts.length - 1] : {};
    return [t.id, diff.at || 0, (diff.text || "").length, last.seq || 0].join("|");
  }

  const T = {
    en: {
      h_files: "Project files", search: "Search", search_lbl: "Search in the project (plain text)", case: "Match case", tree: "Files",
      orig: "Show original", red: "redacted", hid: "hidden", open: "Original, recorded in the audit log", blocked: "Output not shown: the command names a key file.",
      files_note: "Read only. Links, devices, pipes, sockets and binary files with a known file extension are listed but never opened. Other binary files are only recognized by their content: they are read for this, but not shown. Files that may contain credentials are marked and only open when you confirm. Passwords and tokens in other files are shown here and in the search as they are, without redaction, confirmation or audit entry. Only the changes, commands and outputs of a task are redacted.",
      not_pinned: "The folder of this project is not pinned yet. Open the project once under “Projects”.",
      tree_help: "Arrow keys move, right opens a folder, left closes it, Enter opens.", reload: "Reload files", no_file: "No file open",
      reveal: "Show anyway", first: "Start of file", prev: "Previous section", next: "Next section", h_term: "Command output",
      term_note: "Read only, from the events of this task. Hermes shortens every output in the events to about 500 characters. Passwords, tokens and keys are redacted by known patterns and by the values stored for Hermes. This does not catch everything, for example a password without a name next to it.",
      busy: "One moment …", empty: "Empty folder.", listCut: "Not all entries are shown: the folder is too large.",
      kinds: { symlink: "link", fifo: "pipe", socket: "socket", device: "device", mount: "mount", hardlink: "hard link",
               binary: "binary", vcs: "internal", other: "special", file: "unusual name", dir: "not openable" },
      secret: "credentials", "key": "private key", keyNote: "Private keys are never shown.",
      inv: (n, b) => `${n} invisible or unusual characters are shown as ⟦U+…⟧.${b ? ` ${b} of them change the text direction: the code may look different from what is executed.` : ""}`,
      info: (a, b, s) => `Lines ${a} to ${b} · ${s} bytes`, emptyFile: "The file is empty.", contd: "The first line continues the previous section.",
      crlf: "Windows line endings.", bad: "Not valid UTF-8: invalid bytes are shown as �.", long: (n) => `${n} very long lines are shortened.`,
      shown: "This display was recorded in the audit log.",
      hits: (n, f) => `${n} hits, ${f} files searched.`, stop: { hits: "Stopped: too many hits.", entries: "Stopped: too many files.", bytes: "Stopped: too much data.", time: "Stopped: time limit." },
      skip: "Skipped:", why: { secret: "possible credentials", binary: "binary", large: "too large", special: "link or special file", unreadable: "not readable",
                               folder: "excluded folders", deep: "too deep", name: "unusual name", more: "files with more hits" },
      st: { added: "new", deleted: "deleted", renamed: "renamed", modified: "changed", meta: "header only", unknown: "unknown file" },
      wh: { secret: "May contain credentials.", unknown: "The file name is missing because the diff was shortened. The lines may contain credentials.", "key": "Private keys are never shown." },
      amb: "Shortened diff: these lines may belong to another file.", diffCut: "The diff is too long and is shown in part.", diffLong: "Very long lines are shortened.",
      noTerm: "No commands yet.", termCut: "Older commands are not shown.", cut: "(shortened)", termWh: "(private key in the output, not shown)",
      states: { running: "running or no result", unknown: "result unknown", done: "done", failed: "failed" }, exit: "exit code",
    },
    de: {
      h_files: "Projektdateien", search: "Suchen", search_lbl: "Im Projekt suchen (einfacher Text)", case: "Groß- und Kleinschreibung beachten", tree: "Dateien",
      orig: "Original zeigen", red: "geschwärzt", hid: "verborgen", open: "Original, steht im Audit-Protokoll", blocked: "Ausgabe nicht angezeigt: Das Kommando nennt eine Schlüsseldatei.",
      files_note: "Nur lesen. Links, Geräte, Pipes, Sockets und Binärdateien mit bekannter Endung werden angezeigt, aber nie geöffnet. Andere Binärdateien sind erst am Inhalt zu erkennen: Sie werden dafür gelesen, aber nicht angezeigt. Dateien, die Zugangsdaten enthalten können, sind markiert und öffnen sich nur nach Bestätigung. Passwörter und Token in anderen Dateien stehen hier und in der Suche im Klartext, ohne Schwärzung, Bestätigung oder Audit-Eintrag. Geschwärzt werden nur Änderungen, Kommandos und Ausgaben einer Aufgabe.",
      not_pinned: "Der Ordner dieses Projekts ist noch nicht festgehalten. Öffne das Projekt einmal unter „Projekte“.",
      tree_help: "Pfeiltasten bewegen, rechts öffnet einen Ordner, links schließt ihn, Enter öffnet.", reload: "Dateien neu laden", no_file: "Keine Datei geöffnet",
      reveal: "Trotzdem anzeigen", first: "Dateianfang", prev: "Voriger Abschnitt", next: "Nächster Abschnitt", h_term: "Kommandoausgaben",
      term_note: "Nur lesen, aus den Ereignissen dieser Aufgabe. Hermes kürzt jede Ausgabe in den Ereignissen auf etwa 500 Zeichen. Passwörter, Token und Schlüssel werden nach bekannten Mustern und den bei Hermes hinterlegten Werten geschwärzt. Das erkennt nicht alles, zum Beispiel kein Passwort, bei dem kein Name steht.",
      busy: "Einen Moment …", empty: "Leerer Ordner.", listCut: "Nicht alle Einträge werden gezeigt: Der Ordner ist zu groß.",
      kinds: { symlink: "Link", fifo: "Pipe", socket: "Socket", device: "Gerät", mount: "Mount", hardlink: "Hardlink",
               binary: "binär", vcs: "intern", other: "Sonderdatei", file: "ungewöhnlicher Name", dir: "nicht zu öffnen" },
      secret: "Zugangsdaten", "key": "privater Schlüssel", keyNote: "Private Schlüssel werden nie angezeigt.",
      inv: (n, b) => `${n} unsichtbare oder ungewöhnliche Zeichen sind als ⟦U+…⟧ dargestellt.${b ? ` ${b} davon ändern die Schreibrichtung: Der Code kann anders aussehen, als er ausgeführt wird.` : ""}`,
      info: (a, b, s) => `Zeilen ${a} bis ${b} · ${s} Byte`, emptyFile: "Die Datei ist leer.", contd: "Die erste Zeile setzt den vorigen Abschnitt fort.",
      crlf: "Windows-Zeilenenden.", bad: "Kein gültiges UTF-8: Ungültige Bytes erscheinen als �.", long: (n) => `${n} sehr lange Zeilen sind gekürzt.`,
      shown: "Diese Anzeige steht im Audit-Protokoll.",
      hits: (n, f) => `${n} Treffer, ${f} Dateien durchsucht.`, stop: { hits: "Abgebrochen: zu viele Treffer.", entries: "Abgebrochen: zu viele Dateien.", bytes: "Abgebrochen: zu viele Daten.", time: "Abgebrochen: Zeitgrenze erreicht." },
      skip: "Übersprungen:", why: { secret: "mögliche Zugangsdaten", binary: "binär", large: "zu groß", special: "Link oder Sonderdatei", unreadable: "nicht lesbar",
                                    folder: "ausgenommene Ordner", deep: "zu tief", name: "ungewöhnlicher Name", more: "Dateien mit weiteren Treffern" },
      st: { added: "neu", deleted: "gelöscht", renamed: "umbenannt", modified: "geändert", meta: "nur Kopf", unknown: "unbekannte Datei" },
      wh: { secret: "Kann Zugangsdaten enthalten.", unknown: "Der Dateiname fehlt, weil der Diff gekürzt ist. Die Zeilen können Zugangsdaten enthalten.", "key": "Private Schlüssel werden nie angezeigt." },
      amb: "Gekürzter Diff: Diese Zeilen können zu einer anderen Datei gehören.", diffCut: "Der Diff ist zu lang und wird nur teilweise gezeigt.", diffLong: "Sehr lange Zeilen sind gekürzt.",
      noTerm: "Noch keine Kommandos.", termCut: "Ältere Kommandos werden nicht gezeigt.", cut: "(gekürzt)", termWh: "(privater Schlüssel in der Ausgabe, wird nicht angezeigt)",
      states: { running: "läuft oder ohne Ergebnis", unknown: "Ergebnis unbekannt", done: "fertig", failed: "fehlgeschlagen" }, exit: "Exit-Code",
    },
  };

  // Fragment laden und einhängen: #cvTask hinter diffEl (in der Aufgabe), #cvBrowse hinter detailEl
  async function mount(detailEl, diffEl, project) {
    const I = window.NuI18n, L = T[I.lang] || T.en;
    const r = await fetch("/static/docker/parts/coding-code.html", { cache: "no-cache", credentials: "same-origin" });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const doc = new DOMParser().parseFromString(await r.text(), "text/html");   // festes Fragment aus dem Image
    if (!detailEl.isConnected) return null;   // inzwischen eine andere Ansicht oder ein anderes Projekt
    const browse = doc.getElementById("cvBrowse"), taskEl = doc.getElementById("cvTask");
    if (!document.querySelector('link[href="/static/docker/coding-code.css"]')) {
      const css = document.createElement("link"); css.rel = "stylesheet"; css.href = "/static/docker/coding-code.css"; document.head.append(css);
    }
    for (const part of [browse, taskEl]) part.querySelectorAll("[data-t]").forEach((el) => { if (L[el.dataset.t] !== undefined) el.textContent = L[el.dataset.t]; });
    diffEl.after(taskEl); detailEl.after(browse);
    const $ = (id) => document.getElementById(id);
    const alive = () => browse.isConnected;
    const api = (path, body) => I.api("/api/code/" + path, body);
    const err = (e) => I.tr(String((e && e.message) || e));
    const fmt = (n) => Number(n || 0).toLocaleString(I.lang === "de" ? "de-DE" : "en-GB");
    const make = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; };
    const note = (id, c) => { $(id).hidden = !c.inv; $(id).textContent = c.inv ? L.inv(fmt(c.inv), c.bidi ? fmt(c.bidi) : 0) : ""; };
    function line(cls, nos, sign, text, count) {
      const row = make("div", "cv-row" + (cls ? " " + cls : ""));
      for (const n of nos) { const s = make("span", "cv-no"); if (n !== null) s.dataset.n = String(n); row.append(s); }
      if (sign !== null) row.append(make("span", "cv-sign", sign));
      row.append(show(make("span", "cv-text"), text, count));
      return row;
    }

    // ---------------- Dateibaum
    let root = null, sel = "";      // root: Kinder des Projektordners; sel: Pfad des Eintrags mit Tastaturfokus
    const visible = (kids = root || [], out = []) => {
      for (const n of kids) { out.push(n); if (n.expanded && n.kids) visible(n.kids, out); }
      return out;
    };
    async function list(path, level) {
      const d = await api(`projects/${encodeURIComponent(project)}/list`, { path });
      $("cvPinned").hidden = d.pinned;
      $("cvTreeMsg").textContent = d.truncated ? L.listCut : d.entries.length ? "" : L.empty;
      return d.entries.map((e, i) => ({ ...e, path: path ? path + "/" + e.name : e.name, id: `${path}/${i}`, level, dir: e.type === "dir" && e.open,
                                        expanded: false, kids: null, pos: i + 1, of: d.entries.length }));
    }
    function drawTree(focus) {
      const rows = visible(), box = $("cvTree");
      if (!rows.some((n) => n.id === sel)) sel = rows.length ? rows[0].id : "";
      box.replaceChildren(...rows.map((n) => {
        const el = make("div", "cv-item"); el.setAttribute("role", "treeitem"); el.dataset.id = n.id;
        el.style.setProperty("--lv", String(n.level - 1));
        el.tabIndex = n.id === sel ? 0 : -1;
        for (const [k, v] of [["level", n.level], ["posinset", n.pos], ["setsize", n.of], ["selected", n.id === sel]]) el.setAttribute("aria-" + k, String(v));
        if (n.dir) el.setAttribute("aria-expanded", String(n.expanded));
        if (!n.open) { el.setAttribute("aria-disabled", "true"); el.dataset.off = "1"; }
        const mark = make("span", "", n.dir ? (n.expanded ? "▾" : "▸") : "·"); mark.setAttribute("aria-hidden", "true");
        el.append(mark, show(make("span", "cv-name"), n.name + (n.type === "dir" ? "/" : "")));
        if (!n.open) el.append(make("span", "cv-tag", L.kinds[n.type] || n.type));
        if (n.secret) el.append(make("span", "cv-tag lock", L[n.secret]));
        el.addEventListener("click", () => activate(n));
        return el;
      }));
      if (focus) { const el = box.querySelector('[tabindex="0"]'); if (el) el.focus(); }
    }
    async function toggle(n) {
      if (!n.expanded && !n.kids) {
        $("cvTreeMsg").textContent = L.busy;
        try { n.kids = await list(n.path, n.level + 1); } catch (e) { if (alive()) $("cvTreeMsg").textContent = err(e); return; }
        if (!alive()) return;
      }
      n.expanded = !n.expanded;
      drawTree($("cvTree").contains(document.activeElement));
    }
    function activate(n) {
      sel = n.id;
      if (n.dir) { drawTree(true); toggle(n); return; }
      drawTree(true);
      if (n.open) openFile(n.path, {}); else $("cvTreeMsg").textContent = L.kinds[n.type] || n.type;
    }
    $("cvTree").addEventListener("keydown", (ev) => {
      if (ev.ctrlKey || ev.altKey || ev.metaKey) return;
      const rows = visible(), i = rows.findIndex((n) => n.id === sel);
      if ((ev.key === "Enter" || ev.key === " ") && rows[i]) { ev.preventDefault(); activate(rows[i]); return; }
      const act = treeKey(rows, i, ev.key);
      if (!act) return;
      ev.preventDefault();
      if (act.toggle) { toggle(rows[i]); return; }
      sel = rows[act.focus].id; drawTree(true);
    });
    async function loadRoot() {
      $("cvTreeMsg").textContent = L.busy;
      try { root = await list("", 1); } catch (e) { root = []; if (alive()) $("cvTreeMsg").textContent = err(e); }
      if (alive()) drawTree(false);
    }
    $("cvReload").addEventListener("click", loadRoot);

    // ---------------- Datei, abschnittsweise (höchstens ein Abschnitt im DOM)
    let file = null, turn = 0;      // file: {path, reveal, version, target, at, back: [Anfänge], next}
    const hideNav = () => { for (const id of ["cvFirst", "cvPrev", "cvNext", "cvRevealRow", "cvInv"]) $(id).hidden = true; };
    function openFile(path, opt) {
      file = { path, reveal: false, version: undefined, target: opt.target || 0, at: opt.at || { offset: 0, line: 1 }, back: [], next: null };
      return load();
    }
    async function load() {
      const f = file, my = ++turn;
      $("cvFile").replaceChildren(); show($("cvFile"), f.path);
      $("cvCode").replaceChildren(); $("cvCode").hidden = true; hideNav();
      $("cvFileMsg").textContent = L.busy;
      const body = { path: f.path, offset: f.at.offset, line: f.at.line };
      if (f.version) body.version = f.version;
      if (f.reveal) body.reveal = true;         // nur für diese eine geöffnete Datei, jede andere fragt neu
      let d;
      try { d = await api(`projects/${encodeURIComponent(project)}/read`, body); } catch (e) {
        if (!alive() || my !== turn) return;
        $("cvFileMsg").textContent = err(e);
        const code = e.data && e.data.code;
        $("cvRevealRow").hidden = code !== "secret";
        if (code === "changed") { f.version = undefined; f.at = { offset: 0, line: 1 }; f.back = []; $("cvFirst").hidden = false; }
        return;
      }
      if (!alive() || my !== turn) return;
      f.version = d.version; f.next = d.next === null ? null : { offset: d.next, line: d.next_line };
      const c = counter(), box = $("cvCode");
      let hit = null;
      d.lines.forEach((s, i) => {
        const row = line("", [d.line + i], null, s, c);
        if (d.line + i === f.target) { row.classList.add("hit"); hit = row; }
        box.append(row);
      });
      box.hidden = !d.lines.length; box.scrollTop = 0;
      if (hit) hit.scrollIntoView({ block: "nearest" });
      if (hit || document.activeElement === document.body) box.focus({ preventScroll: true });   // Knopf mit Fokus ist inzwischen ausgeblendet
      $("cvFileMsg").textContent = [d.lines.length ? L.info(fmt(d.line), fmt(d.line + d.lines.length - 1), fmt(d.size)) : L.emptyFile,
        d.starts_mid ? L.contd : "", d.long.length ? L.long(fmt(d.long.length)) : "", d.crlf ? L.crlf : "", d.invalid_utf8 ? L.bad : "",
        d.secret ? L.shown : ""].filter(Boolean).join(" ");
      note("cvInv", c);
      $("cvFirst").hidden = f.at.offset === 0; $("cvPrev").hidden = !f.back.length; $("cvNext").hidden = !f.next;
    }
    $("cvReveal").addEventListener("click", () => { if (file) { file.reveal = true; load(); } });
    $("cvFirst").addEventListener("click", () => { if (file) { file.at = { offset: 0, line: 1 }; file.back = []; load(); } });
    $("cvPrev").addEventListener("click", () => { if (file && file.back.length) { file.at = file.back.pop(); load(); } });
    $("cvNext").addEventListener("click", () => { if (file && file.next) { file.back.push(file.at); file.at = file.next; load(); } });

    // ---------------- Suche
    $("cvSearch").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const q = $("cvQuery").value, hits = $("cvHits");
      $("cvGo").disabled = true; $("cvSearchMsg").textContent = L.busy; hits.replaceChildren(); hits.hidden = true;
      try {
        const d = await api(`projects/${encodeURIComponent(project)}/search`, { q, case: $("cvCase").checked });
        if (!alive()) return;
        const c = counter();
        for (const h of d.hits) {
          const b = make("button", "cv-hit"); b.type = "button";
          const where = show(make("b"), h.path, c); where.append(`:${h.line}`);
          b.append(where, show(make("span"), h.text, c));
          b.addEventListener("click", () => openFile(h.path, { at: { offset: h.offset, line: h.from_line }, target: h.line }));
          const li = make("li"); li.append(b); hits.append(li);
        }
        hits.hidden = !d.hits.length;
        const skipped = Object.entries(d.skipped).map(([k, n]) => `${L.why[k] || k} ${fmt(n)}`).join(", ");
        $("cvSearchMsg").textContent = [L.hits(fmt(d.hits.length), fmt(d.files)), d.stopped ? L.stop[d.stopped] || d.stopped : "",
          skipped ? `${L.skip} ${skipped}.` : ""].filter(Boolean).join(" ");
      } catch (e) { if (alive()) $("cvSearchMsg").textContent = err(e); }
      finally { if (alive()) $("cvGo").disabled = false; }
    });

    // ---------------- Änderungen und Kommandoausgaben einer Aufgabe
    const KIND = { "+": ["add", "+"], "-": ["del", "−"], " ": ["", " "], "@": ["hunk", " "], "~": ["meta", " "] };
    let tid = "", sig = "", asked = 0, revealed = new Set(), opened = new Map();
    function drawDiff(d) {
      const c = counter(), out = [];
      d.files.forEach((f, i) => {
        const box = make("details", "cv-file"), head = make("summary"), id = f.path + "|" + i;
        box.open = opened.has(id) ? opened.get(id) : i < 3;
        box.addEventListener("toggle", () => opened.set(id, box.open));
        if (f.old_path) { show(head, f.old_path, c); head.append(" → "); }
        show(head, f.path || L.st.unknown, c);
        head.append(` · ${L.st[f.status] || f.status} · +${fmt(f.added)} −${fmt(f.removed)} `);
        if (f.secret && L[f.secret]) head.append(make("span", "cv-tag lock", L[f.secret]));
        box.append(head);
        if (f.shown === "redacted" || f.shown === "revealed") {
          const p = make("p"); p.append(...marks({ shown: f.shown, "key": f.shown === "redacted" ? f.key : null }, $("cvDiff"))); box.append(p);
        }
        if (f.ambiguous) box.append(make("p", "warn", L.amb));
        if (f.withheld) {
          box.append(make("p", "warn", L.wh[f.secret] || L.wh.secret));
          if (f.secret !== "key") {
            const b = make("button", "btn danger small", L.reveal); b.type = "button";
            b.addEventListener("click", () => { opened.set(id, true); reveal(f.key, $("cvDiff")); });
            const p = make("p"); p.append(b); box.append(p);
          }
        } else {
          const code = make("div", "cv-code"); code.tabIndex = 0; code.setAttribute("role", "region"); code.setAttribute("aria-label", f.path || L.st.unknown);
          for (const [k, a, b, s] of f.lines) { const [cls, sign] = KIND[k] || KIND["~"]; code.append(line(cls, [a, b], sign, s, c)); }
          box.append(code);
        }
        out.push(box);
      });
      if (d.truncated) out.push(make("p", "warn", L.diffCut));
      if (d.long_lines) out.push(make("p", "muted", L.diffLong));
      $("cvDiff").replaceChildren(...out);
      note("cvDiffInv", c);
    }
    // Geschwärzter Eintrag (guard() im Server): Kennzeichen und, wenn es ein Original gibt, der Knopf dafür.
    let buttons = new Map(), previews = {}, cells = [];   // buttons: Kennung → Knopf, damit der Fokus beim Neuzeichnen bleibt
    function marks(g, target) {
      const out = [], tag = { redacted: L.red, hidden: L.hid, revealed: L.open }[g.shown];
      if (tag) out.push(" ", make("span", "cv-tag lock", tag));
      if (g.shown !== "key" && g.key) {
        const b = make("button", "btn small", L.orig); b.type = "button";
        b.addEventListener("click", () => reveal(g.key, target));
        buttons.set(g.key, b); out.push(" ", b);
      }
      return out;
    }
    function drawTerm(t) {
      const c = counter(), box = $("cvTerm"), end = box.scrollTop + box.clientHeight >= box.scrollHeight - 8, out = [];
      if (!t.entries.length) out.push(line("meta", [], null, L.noTerm, c));
      if (t.truncated) out.push(line("meta", [], null, L.termCut, c));
      for (const x of t.entries) {
        if (x.shown === "key") { out.push(line("meta", [], null, L.termWh, c)); continue; }
        x.command.split("\n").forEach((s, i) => out.push(line(i ? "hunk" : "cmd", [], i ? " " : "$", s, c)));
        if (x.output) for (const s of x.output.replace(/\n$/, "").split("\n")) out.push(line("", [], " ", s.replace(/\r$/, ""), c));
        const foot = line("meta", [], " ", [x.tool, L.states[x.state] || x.state, x.exit_code !== null ? `${L.exit} ${x.exit_code}` : "",
          x.cut ? L.cut : "", x.blocked ? L.blocked : ""].filter(Boolean).join(" · "), c);
        foot.append(...marks(x, box)); out.push(foot);
      }
      box.replaceChildren(...out);
      note("cvTermInv", c);
      if (end) box.scrollTop = box.scrollHeight;
    }
    function drawPreviews() {
      const c = counter();
      for (const { id, el } of cells) {
        const g = previews[id]; el.replaceChildren();
        if (!g) continue;                       // noch nicht geladen oder gefiltert: nur das Werkzeug
        el.tabIndex = -1;
        if (g.shown === "key") { show(el, L.termWh, c); continue; }
        show(el, g.command, c); if (g.cut) el.append(" " + L.cut);
        el.append(...marks(g, el));
      }
    }
    // el: Stellen in der Ereignisliste {id, el}, id aus eventKeys
    function events(list) { cells = list; drawPreviews(); }
    // Original eines Eintrags holen. Danach gibt es den Knopf nicht mehr, der Fokus geht an target.
    async function reveal(k, target) {
      revealed.add(k);
      await fetchTask();
      if (alive() && target.isConnected && document.activeElement === document.body) target.focus();
    }
    async function fetchTask(keepMsg) {
      const id = tid, my = ++asked, focus = document.activeElement;
      try {
        const d = await api(`tasks/${encodeURIComponent(id)}`, { reveal: [...revealed].slice(-50) });
        if (!alive() || my !== asked) return;
        if (!keepMsg) $("cvTaskMsg").hidden = true;
        const held = [...buttons].find(([, b]) => b === focus && b === document.activeElement);
        buttons = new Map(); previews = d.previews || {};
        drawDiff(d.diff); drawTerm(d.terminal); drawPreviews();
        if (held) { const b = buttons.get(held[0]); if (b) b.focus(); else document.activeElement.blur(); }
      } catch (e) {
        if (!alive() || my !== asked) return;
        $("cvTaskMsg").hidden = false; $("cvTaskMsg").textContent = err(e);
        if (e.data && e.data.code === "audit" && revealed.size) {
          revealed = new Set(); clear();        // ohne Audit kein Original: auch schon gezeigte verschwinden
          return fetchTask(true);
        }
        sig = "";                               // beim nächsten Abruf der Aufgabe noch einmal versuchen
      }
    }
    function clear() {
      $("cvDiff").replaceChildren(); $("cvTerm").replaceChildren(); previews = {}; buttons = new Map(); drawPreviews();
    }
    // d: Antwort von /api/tasks/<id> oder null (keine oder gesperrte Aufgabe)
    function task(d) {
      const id = d && d.task ? d.task.id : "";
      if (id !== tid) {
        tid = id; sig = ""; asked++; revealed = new Set(); opened = new Map(); clear();
        for (const x of ["cvDiffInv", "cvTermInv", "cvTaskMsg"]) $(x).hidden = true;
      }
      taskEl.hidden = !id;
      if (!id) return;
      const now = taskSig(d);
      if (now !== sig) { sig = now; fetchTask(); }
    }

    if (project) { browse.hidden = false; loadRoot(); }
    return { task, events };
  }

  return { pieces, counter, show, showLines, eventKeys, treeKey, taskSig, texts: T, mount };
})();
