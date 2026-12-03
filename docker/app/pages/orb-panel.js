// NuOrb (Docker): Orb im Admin-Panel (M21), aufklappbar auf jeder Seite. Chat, Vorlesen und Sprache laufen über
// /api/orb/* (panel_chat.py) auf der vorhandenen Oberfläche, Aufgaben nur über /api/tasks. Hier steht nur die Anzeige.
// Der Orb kommt aus /static/orb-living.js und folgt beim Vorlesen der wirklich abgespielten Sprache. Verlauf, Gespräch und Belege gibt es nur im Arbeitsspeicher dieser Seite.
// Ausgabe nur über textContent, Ereignisse nur über addEventListener (CSP ohne Inline). Freigaben nur per echtem
// Klick auf die Karte, nie durch Text, Sprache oder ein Ereignis.
// Sprechen (Auftrag 010): Das Mikrofon geht nur nach einem echten Klick auf „Sprechen“ an und nach jeder Aufnahme wieder aus.
// Weiter zuhören nach einer gesprochenen Antwort nur, wenn der Benutzer es eingeschaltet hat, nur im Gespräch, nur bei offenem,
// sichtbarem Panel und nie, solange vorgelesen wird oder eine Freigabe wartet. Gesprochenes für eine Aufgabe landet nur im
// Eingabefeld, starten muss der Benutzer sie selbst.
// Die Logik (core) ist vom DOM getrennt und wird auch von Node geladen (Test): module.exports.
(function (root, factory) {
  const core = factory();
  if (typeof module === "object" && module.exports) module.exports = core;
  else core.mount(root);
})(typeof window !== "undefined" ? window : globalThis, function () {
  "use strict";
  const MAX_TRACK = 4e6;             // größere Tondateien spielen normal ab, der Orb folgt ihnen nur nicht
  const MAX_MESSAGES = 24;          // wie in der Oberfläche
  const MAX_CHARS = 200000;         // Anzeige einer Antwort
  const SPEAK_PART = 500;           // der Server liest höchstens 600 Zeichen je Aufruf
  const REC_MS = 30000;             // wie in der Oberfläche
  const CARD_MS = 800;              // so lange zählt „Einmal erlauben“ nach dem Erscheinen noch nicht
  const FOLLOW_MS = 700;            // Pause nach dem Vorlesen, bevor wieder zugehört wird (Nachhall, Lautsprecher)
  const VAD_MS = 60;                // so oft wird der Pegel beim Zuhören geprüft
  const MIMES = ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/webm", "audio/mp4"];   // wie in der Oberfläche
  const DONE = ["completed", "failed", "cancelled", "timed_out"];
  const PID = /^p_[0-9a-f]{16}$/;

  // ---------------- reine Helfer
  // Steuer-Reste und interne Systeminfo entfernen (wie cleanOut in app.js der Oberfläche)
  function clean(s) {
    return String(s || "").replace(/\[Systeminfo[^\]]{0,400}\]\s*/g, "").replace(/<\|?\/?(?:channel|tool_call|tool_response)\|?>|<\|"\|>/gi, "").trim();
  }
  // Unsichtbare und umkehrende Zeichen sichtbar machen: eine Freigabe darf nicht anders aussehen, als sie ist
  // (unsichtbare wie _UNSEEN in nuorb_code_view.py, ein Test vergleicht beide)
  const HIDDEN = new RegExp("[" + ("0-8 b-1f 7f-9f ad 34f 61c 115f-1160 17b4-17b5 180b-180f 200b-200f 2028-202e 2060-206f 2800 3164 "
    + "fe00-fe0f feff ffa0 e0000-e0fff").split(" ").map((r) => r.split("-").map((x) => "\\u{" + x + "}").join("-")).join("") + "]", "gu");
  function visible(s) {
    return String(s).replace(HIDDEN, (c) => "[U+" + c.codePointAt(0).toString(16).toUpperCase().padStart(4, "0") + "]");
  }
  // Alle Angaben einer Freigabe, ungekürzt: bekannte zuerst, danach jedes weitere Feld
  const CARD_FIRST = ["tool", "command", "args", "description", "reason"];
  function facts(ev) {
    const keys = [...CARD_FIRST, ...Object.keys(ev).filter((k) => !CARD_FIRST.includes(k) && k !== "event" && k !== "panel")];
    return keys.filter((k) => Object.prototype.hasOwnProperty.call(ev, k) && ev[k] !== null && ev[k] !== "")
      .map((k) => [visible(k), visible(typeof ev[k] === "string" ? ev[k] : JSON.stringify(ev[k], null, 1))]);
  }
  // Text zum Vorlesen in Stücke bis SPEAK_PART Zeichen teilen, möglichst an Satzenden
  function parts(text) {
    const out = [];
    let rest = String(text || "").trim();
    while (rest.length > SPEAK_PART) {
      const head = rest.slice(0, SPEAK_PART);
      let cut = Math.max(head.lastIndexOf(". "), head.lastIndexOf("! "), head.lastIndexOf("? "), head.lastIndexOf("\n"));
      if (cut < 60) cut = head.lastIndexOf(" ");
      if (cut < 60) cut = SPEAK_PART - 1;
      out.push(rest.slice(0, cut + 1).trim());
      rest = rest.slice(cut + 1).trim();
    }
    if (rest) out.push(rest);
    return out;
  }
  // Ereignisstrom: Textstücke hinein, geparste Ereignisse heraus. Kaputte Zeilen zählen nicht.
  function parser(handle) {
    let buf = "";
    return (chunk) => {
      buf += chunk;
      let i;
      while ((i = buf.indexOf("\n")) >= 0) {
        const line = buf.slice(0, i); buf = buf.slice(i + 1);
        if (!line.startsWith("data:")) continue;
        let ev = null;
        try { ev = JSON.parse(line.slice(5)); } catch (e) { continue; }
        if (ev && typeof ev.event === "string") handle(ev);
      }
    };
  }
  // Erlaubt das Panel das Mikrofon? Antwortkopf Permissions-Policy. Firefox und Safari werten ihn nicht aus, die Sperre
  // des Panels soll trotzdem in jedem Browser gelten. Ohne Angabe gilt der Standard „self“.
  function micAllowed(header) {
    const m = /(?:^|[,\s])microphone\s*=\s*(\*|self\b|\([^)]*\))/.exec(String(header || ""));
    if (!m) return !/microphone/.test(String(header || ""));
    return m[1] === "*" || m[1] === "self" || /[(\s](?:self|\*)[\s)]/.test(m[1]);
  }
  // Zustand des Orbs aus dem, was gerade läuft
  function phase(s) {
    if (s.listening) return "listening";
    if (s.hearing) return "thinking";
    if (s.speaking) return "speaking";
    if (s.waiting) return "approval";
    if (s.error) return "error";
    if (s.busy) return "thinking";
    if (s.online === false) return "offline";
    return s.asking ? "approval" : s.working ? "working" : "idle";
  }
  // Ende des Sprechens am Pegel des Mikrofons (0..1) erkennen. Gibt "speech" (es wurde gesprochen), "end" (danach lange genug
  // still: senden), "silent" (gar nichts gesprochen: verwerfen) oder null zurück. Die Schwelle folgt dem Grundrauschen.
  function createVad(o) {
    o = { wait: 8000, after: 1100, min: 250, on: 0.14, off: 0.08, ...(o || {}) };
    let t0 = null, last = null, voiced = 0, heard = false, quiet = null, floor = null;
    return (level, t) => {
      level = Math.max(0, Math.min(1, Number(level) || 0));
      if (t0 === null) t0 = t;
      const dt = last === null ? 0 : Math.max(0, t - last);
      last = t;
      const on = Math.max(o.on, (floor || 0) * 3), off = Math.max(o.off, (floor || 0) * 1.8);
      if (level >= on) {
        voiced += dt; quiet = null;
        if (voiced >= o.min) heard = true;
      } else {
        floor = floor === null ? level : floor + (level - floor) * 0.05;
        if (!heard) voiced = Math.max(0, voiced - dt);
        if (heard && level < off) { if (quiet === null) quiet = t; if (t - quiet >= o.after) return "end"; }
        else if (level >= off) quiet = null;
      }
      if (!heard && t - t0 >= o.wait) return "silent";
      return heard ? "speech" : null;
    };
  }
  // Fehler des Browsers beim Öffnen des Mikrofons -> Schlüssel der Meldung
  function micError(e) {
    const n = e && e.name;
    if (n === "NotFoundError" || n === "OverconstrainedError") return "micNone";
    if (n === "NotReadableError" || n === "AbortError") return "micBusy";
    return "micDenied";
  }
  // Was die Aufgabenliste des Servers wirklich sagt: wie viele gerade laufen und wie viele auf dich warten
  function taskCount(list) {
    const open = (Array.isArray(list) ? list : []).filter((x) => x.locked || !DONE.includes(x.state));
    const asks = (x) => !x.locked && !x.cancelling && (x.state === "waiting_for_approval" || !!x.waiting || !!x.input);
    const asking = open.filter(asks).length;
    return { open: open.length, asking, working: open.filter((x) => !x.locked && !asks(x) && (x.state === "running" || x.state === "planning")).length };
  }
  // Aufgabe aus dem Text im Eingabefeld (Budget: Vorgabe des Servers). Die Art kommt nur aus der Auswahl im Orb, nie aus
  // der geöffneten Seite (T13). Eine Projektaufgabe ohne gültiges Projekt gibt es nicht, auch nicht als allgemeine.
  function taskBody(text, kind, project, key) {
    if (kind !== "general" && !(kind === "coding" && PID.test(project || ""))) return null;
    const prompt = String(text || "").trim();
    const title = prompt.split("\n")[0].trim();
    return { title: title.length > 80 ? title.slice(0, 79) + "…" : title, prompt, idempotency_key: key,
             ...(kind === "coding" ? { kind, project } : { kind }) };
  }

  // ---------------- Gespräch
  // d: api(pfad, körper, opt) · stream(lauf, signal, handle) · message(art, text) -> {set(text)} · card(karte|null)
  //    say(text) · hush() · changed(zustand) · now() · t(schlüssel)
  function createChat(d) {
    let gen = 0, starting = false, stopStart = false, run = null, session = null, hearing = null, cards = [], error = false;
    const now = d.now || (() => Date.now());
    const state = () => ({ busy: starting || !!run, hearing: !!hearing, waiting: cards.length > 0, error, run: run ? run.id : null });
    const changed = () => d.changed(state());

    function showCard() {
      if (cards.length) { if (!cards[0].shown) cards[0].shown = now(); d.card(cards[0]); } else d.card(null);
      changed();
    }
    function end(job) {           // der Lauf ist sicher zu Ende
      job.over = true;
      job.ctl.abort();
      cards = cards.filter((c) => c.job !== job);
      if (run === job) run = null;
      showCard();
    }
    async function stopJob(job) {
      const r = await d.api(`/api/orb/runs/${encodeURIComponent(job.id)}/stop`, { ticket: job.ticket });
      if (!r.ok && !r.gone) throw new Error(d.t("stopFailed"));
    }

    async function send(text) {
      text = String(text || "").trim();
      if (!text || starting || run || hearing) return false;
      const my = gen;                                    // ändert sich nur beim Abmelden
      starting = true; stopStart = error = false;
      d.hush(); d.message("user", text); changed();
      let r;
      try {
        r = await d.api("/api/orb/ask", { text, ...(session || {}) });
      } catch (e) {
        if (my !== gen) return true;
        starting = false; error = true;
        if (e.code === "not_yours") session = null;      // beim nächsten Mal ein neues Gespräch
        d.message("err", e.message); changed();
        return true;
      }
      const job = { id: r.run_id, ticket: r.ticket, ctl: new AbortController(), over: false, stopping: false };
      if (my !== gen) return true;
      session = { session_id: r.session_id, session_ticket: r.session_ticket };
      starting = false; run = job; changed();
      follow(job);
      if (stopStart) await stop();                       // während des Starts gestoppt: jetzt ist die Kennung da
      return true;
    }

    async function follow(job) {
      let raw = "", full = "", out = null;
      const show = (s) => { if (!s) return; if (!out) out = d.message("ai", ""); out.set(s); };
      const handle = (ev) => {
        if (job.over) return;
        switch (ev.event) {
          case "message.delta":
            if (job.stopping || typeof ev.delta !== "string" || raw.length >= MAX_CHARS) break;
            raw = (raw + ev.delta).slice(0, MAX_CHARS); full = clean(raw); show(full);
            break;
          case "tool.started":
            d.message("tool", visible([ev.tool, ev.preview].filter((x) => typeof x === "string" && x).join(": ")));
            out = null; raw = "";                        // Text nach dem Werkzeug in einer neuen Zeile
            break;
          case "approval.request":
            cards.push({ job, rows: facts(ev), panel: ev.panel || null, shown: 0, sending: false });
            showCard();
            break;
          case "approval.responded": {                   // anderswo beantwortet. Ohne klare Kennung alle Karten weg.
            const id = ev.prompt_id || ev.request_id;
            cards = cards.filter((c) => c.job !== job || (id && c.panel && c.panel.request_id !== id));
            showCard();
            break;
          }
          case "run.completed": {
            const o = clean(ev.output);
            if (o && (!full || (o.length > full.length && o.startsWith(full)))) full = o.slice(0, MAX_CHARS);
            show(full);
            if (!full) d.message("sys", d.t("noAnswer"));
            const speak = !job.stopping;
            end(job);
            if (speak && full) d.say(full);
            break;
          }
          case "run.failed":
            error = true; d.message("err", visible(clean(typeof ev.error === "string" ? ev.error : "")) || d.t("failed")); end(job); break;
          case "run.cancelled": case "run.interrupted":
            d.message("sys", d.t("stopped")); end(job); break;
          case "panel.closed": job.closed = ev.code; break;
        }
      };
      try { await d.stream(job, job.ctl.signal, handle); } catch (e) { job.closed = job.closed || e.code || "lost"; }
      if (job.over) return;
      // Strom ohne Abschluss zu Ende: einmal nachsehen. Ist der Lauf nicht sicher zu Ende, bleibt Stopp möglich.
      try {
        const st = await d.api(`/api/orb/runs/${encodeURIComponent(job.id)}`, undefined, { ticket: job.ticket });
        if (job.over) return;
        if (st.output) { handle({ event: "run.completed", output: st.output }); return; }
        if (st.status === "failed") { handle({ event: "run.failed" }); return; }
        if (st.status === "cancelled" || st.status === "interrupted") { handle({ event: "run.cancelled" }); return; }
        if (st.status === "completed") { handle({ event: "run.completed" }); return; }
      } catch (e) { /* dann wie verloren */ }
      if (job.over) return;
      cards = cards.filter((c) => c.job !== job);        // ohne Strom ist nicht sicher, ob die Karte noch gilt
      error = true; job.lost = true;
      d.message("err", d.t("lost"));
      showCard();
    }

    // Stopp: Ton und Auswertung enden sofort, der Lauf nach Bestätigung des Servers. Klappt das nicht, bleibt der Knopf.
    async function stop() {
      d.hush();
      if (hearing) { hearing.abort(); hearing = null; }
      if (starting) {
        if (!stopStart) d.message("sys", d.t("stopping"));
        stopStart = true;
        return;
      }
      const job = run;
      if (!job || job.stopping) { error = error && !!job; changed(); return; }
      job.stopping = true;
      cards = cards.filter((c) => c.job !== job);
      showCard();
      try {
        await stopJob(job);
        if (!job.over) { error = false; d.message("sys", d.t("stopped")); end(job); }
      } catch (e) {
        if (!job.over) {
          error = true; d.message("err", e.message);
          if (e.code === "not_yours") end(job);          // von hier aus nicht mehr erreichbar, sonst hinge die Seite fest
        }
      } finally {
        job.stopping = false; changed();
      }
    }

    // Antwort auf genau die gezeigte Karte. trusted: echter Klick oder Tastendruck des Nutzers (event.isTrusted).
    async function answer(card, choice, trusted) {
      if (trusted !== true || !card || card !== cards[0] || card.sending || card.job.over || card.job.stopping || !card.panel
          || (choice !== "once" && choice !== "deny") || (choice === "once" && now() - card.shown < CARD_MS)) return false;
      card.sending = true; d.card(card);
      let drop = true;
      try {
        await d.api(`/api/orb/runs/${encodeURIComponent(card.job.id)}/approval`, {
          ticket: card.job.ticket, choice, request_id: card.panel.request_id,
          execution_generation: card.panel.execution_generation, approval_ticket: card.panel.ticket });
        d.message("sys", d.t(choice === "once" ? "allowed" : "denied"));
      } catch (e) {
        d.message("err", e.message);
        drop = e.status >= 400 && e.status < 500;        // sonst unklar: Karte bleibt, derselbe Knopf geht noch einmal
      }
      card.sending = false;
      if (drop) cards = cards.filter((c) => c !== card); else card.shown = now();
      showCard();
      return true;
    }

    // Aufnahme erkennen lassen und wie getippten Text senden. Mit into (Aufgaben) geht der Text nur dorthin, gesendet oder
    // gestartet wird dann nichts. Stopp bricht auch das ab. Ergebnis: true, wenn etwas erkannt wurde.
    async function hear(blob, type, into) {
      if (starting || run || hearing) return false;
      const ctl = hearing = new AbortController();
      error = false; changed();
      try {
        const r = await d.api("/api/orb/stt", blob, { type, signal: ctl.signal });
        if (hearing !== ctl) return false;
        hearing = null;
        const said = typeof r.text === "string" ? r.text.trim() : "";
        if (said && into) { into(said); changed(); return true; }
        if (said) { await send(said); return true; }
        d.message("sys", d.t("heardNothing"));
      } catch (e) {
        if (hearing !== ctl) return false;
        hearing = null; error = true; d.message("err", e.message);
      }
      changed();
      return false;
    }

    // Neues Gespräch nur, wenn nichts mehr läuft: sonst liefe der alte Lauf ohne Stopp-Knopf weiter
    function reset() {
      if (starting || run || hearing) return false;
      session = null; error = false; changed();
      return true;
    }
    // Abgemeldet: alles vergessen (der Server lässt ohne Anmeldung ohnehin nichts mehr zu)
    function forget() {
      gen++; starting = false; session = null; error = false;
      d.hush();
      if (hearing) { hearing.abort(); hearing = null; }
      if (run) end(run);
      cards = []; showCard();
    }
    return { send, stop, answer, hear, reset, forget, state };
  }

  // ---------------- Vorlesen: ein Stück nach dem anderen, höchstens eines im Voraus
  // d: load(text, signal) -> url|null · play(url) (endet am Ende oder bei halt) · halt() · free(url) · active(bool) · error(e)
  function createSpeech(d) {
    let gen = 0, ctl = null;
    function stop() {
      gen++;
      if (ctl) { ctl.abort(); ctl = null; d.halt(); d.active(false); }
    }
    // Ergebnis: true, wenn alles bis zum Ende vorgelesen wurde (nicht gestoppt, kein Fehler)
    async function say(text) {
      stop();
      const list = parts(text), my = gen;
      if (!list.length) return true;
      const me = ctl = new AbortController();
      const load = (i) => (i < list.length ? d.load(list[i], me.signal).then((url) => ({ url }), (e) => ({ e })) : null);
      let next = load(0), fine = true;
      d.active(true);
      for (let i = 0; next; i++) {
        const got = await next;
        next = my === gen && !got.e ? load(i + 1) : null;
        if (my === gen && got.e) { fine = false; d.error(got.e); break; }
        if (my === gen && got.url) { try { await d.play(got.url); } catch (e) { if (my === gen) { fine = false; d.error(e); } } }
        if (got.url) d.free(got.url);
        if (my !== gen) { if (next) next.then((x) => x.url && d.free(x.url)); return false; }
      }
      if (my === gen) { ctl = null; d.active(false); return fine; }
      return false;
    }
    return { say, stop };
  }

  // ---------------- Aufnahme: nur nach Klick. Das Mikrofon geht auf jedem Weg wieder aus.
  // d: open() -> Stream · recorder(stream) · started(stream) · ended() · done(stücke, typ) · error(e) · setTimeout/clearTimeout
  function createRecorder(d) {
    let cur = null;
    const later = d.setTimeout || ((f, ms) => setTimeout(f, ms)), never = d.clearTimeout || ((x) => clearTimeout(x));
    function release(me) {
      never(me.timer);
      if (me.stream) me.stream.getTracks().forEach((x) => x.stop());
      me.stream = null;
    }
    async function start() {
      if (cur) return;
      const me = cur = { stream: null, mr: null, timer: null, chunks: [] };
      try {
        me.stream = await d.open();
        if (cur !== me) { release(me); return; }          // abgebrochen, während der Browser gefragt hat
        me.mr = d.recorder(me.stream);
        me.mr.ondataavailable = (e) => { if (e.data && e.data.size) me.chunks.push(e.data); };
        me.mr.onerror = () => { if (cur === me) { cancel(); d.error(new Error("recorder")); } };
        me.mr.onstop = () => {
          release(me);
          if (cur !== me) return;
          cur = null; d.ended();
          if (me.chunks.length) d.done(me.chunks, me.mr.mimeType);
        };
        me.mr.start(250);
        me.timer = later(finish, REC_MS);
        d.started(me.stream);
      } catch (e) {
        release(me);
        if (cur === me) { cur = null; d.ended(); d.error(e); }
      }
    }
    function finish() {                                    // fertig gesprochen: senden
      const me = cur;
      if (!me || !me.mr || me.mr.state === "inactive") { cancel(); return; }
      try { me.mr.stop(); } catch (e) { cancel(); }
    }
    function cancel() {                                    // verwerfen
      const me = cur;
      if (!me) return;
      cur = null;
      try { if (me.mr && me.mr.state !== "inactive") me.mr.stop(); } catch (e) { /* schon beendet */ }
      release(me); me.chunks = [];
      d.ended();
    }
    return { start, finish, cancel, get active() { return !!cur; } };
  }

  // ---------------- Texte
  const EN = {
    title: "Orb", name: "{brand}", hello: "How can I help you?", open: "Open orb", close: "Close", needs: "Approval needed", new: "New conversation", new_t: "New conversation",
    log: "Conversation", max: "Large", dock: "Dock", kinds: "What would you like to do?",
    kind_chat: "Conversation", kind_general: "General task", kind_coding: "Project task", project: "Project", stop: "Stop", mic: "Speak", mic_send: "Done, send", mic_cancel: "Discard",
    read: "Read answers aloud", follow: "Keep listening after the answer", rec: "Microphone on", hint: "Enter does the same as the main button, Shift+Enter starts a new line. The conversation is not saved here and is gone after reloading.",
    appr_title: "Approval needed", appr_note: "Allow once runs exactly this one action. Check all details first.",
    appr_none: "This request has no clear ID and cannot be approved here. Use Stop to end the run.",
    once: "Allow once", deny: "Deny", tasks: "Tasks", more: "Status, next up and notes", jobs: "Next up", notes: "Notes",
  };
  const DE = {
    title: "Orb", name: "{brand}", hello: "Wie kann ich dir helfen?", open: "Orb öffnen", close: "Schließen", needs: "Freigabe nötig", new: "Neues Gespräch", new_t: "Neues Gespräch",
    log: "Gespräch", max: "Groß", dock: "Andocken", kinds: "Was möchtest du tun?",
    kind_chat: "Gespräch", kind_general: "Allgemeine Aufgabe", kind_coding: "Projektaufgabe", project: "Projekt", stop: "Stopp", mic: "Sprechen", mic_send: "Fertig, senden", mic_cancel: "Verwerfen",
    read: "Antworten vorlesen", follow: "Nach der Antwort weiter zuhören", rec: "Mikrofon an", hint: "Enter löst den Hauptknopf aus, Umschalt+Enter beginnt eine neue Zeile. Das Gespräch wird hier nicht gespeichert und ist nach dem Neuladen weg.",
    appr_title: "Freigabe nötig", appr_note: "Einmal erlauben führt genau diese eine Aktion aus. Prüfe vorher alle Angaben.",
    appr_none: "Diese Anfrage hat keine eindeutige Kennung und lässt sich hier nicht freigeben. Mit Stopp beendest du den Lauf.",
    once: "Einmal erlauben", deny: "Ablehnen", tasks: "Aufgaben", more: "Status, Nächstes und Notizen", jobs: "Als Nächstes", notes: "Notizen",
  };
  const M = {
    de: { who: { user: "Du", ai: "{brand}", tool: "Werkzeug", sys: "Hinweis", err: "Fehler" },
          phase: { idle: "Bereit", listening: "Hört zu", thinking: "Denkt nach", speaking: "Spricht", error: "Fehler", offline: "Nicht erreichbar",
                   working: "Arbeitet an einer Aufgabe", approval: "Wartet auf deine Freigabe" },
          link: { on: "Verbunden", off: "Nicht erreichbar" }, taskAsks: "Eine Aufgabe wartet auf dich",
          works: (n) => (n === 1 ? "Eine Aufgabe läuft" : `${n} Aufgaben laufen`),
          taskSum: (c) => [`Aufgaben: ${c.open}`, c.working && `${c.working} in Arbeit`, c.asking && (c.asking === 1 ? "1 wartet auf dich" : `${c.asking} warten auf dich`)].filter(Boolean).join(" · "), taskErr: "Aufgaben lassen sich nicht laden",
          hearing: "Erkenne Sprache", waiting: "Wartet auf deine Freigabe", stopping: "Wird gestoppt, sobald der Start bestätigt ist.", stopped: "Gestoppt.",
          stopFailed: "Stopp wurde nicht bestätigt. Der Lauf kann weiterlaufen. Bitte noch einmal versuchen.", failed: "Der Lauf ist fehlgeschlagen.",
          noAnswer: "Der Lauf ist fertig, aber ohne Antwort.", allowed: "Freigabe gesendet: einmal erlaubt.", denied: "Ablehnung gesendet.",
          lost: "Verbindung zum Lauf verloren. Er kann weiterlaufen. Mit Stopp beendest du ihn.", heardNothing: "Ich habe nichts verstanden.",
          net: "Keine Verbindung zum Server.", unclear: "Keine Antwort beim Start. Es ist unklar, ob der Lauf begonnen hat.", timeout: "Der Server hat nicht rechtzeitig geantwortet.", loggedOut: "Bitte neu anmelden.", http: (s) => `Fehler ${s}`, read: "Vorlesen", audio: "Der Ton lässt sich nicht abspielen.",
          micPolicy: "Sprechen ist hier aus: Das Panel sperrt das Mikrofon. Nutze dafür die Sprachoberfläche oder die App.",
          micBrowser: "Sprechen braucht HTTPS und einen Browser mit Aufnahmefunktion.", micDenied: "Kein Zugriff auf das Mikrofon. Erlaube es in den Website-Einstellungen des Browsers.",
          micNone: "Kein Mikrofon gefunden.", micBusy: "Das Mikrofon lässt sich nicht öffnen. Vielleicht benutzt es gerade ein anderes Programm.",
          dictated: "Erkannt und ins Eingabefeld übernommen. Prüfe den Auftrag und starte ihn selbst.",
          talkEnd: "Ich höre nicht mehr zu. Zum Weitersprechen wieder auf „Sprechen“ tippen.",
          parts: { brain_ok: "Sprachmodell", hermes: "Agent", stt: "Spracherkennung", tts: "Vorlesen" }, ok: "bereit", off: "aus", demo: "Demo-Modus",
          noTasks: "Keine offenen Aufgaben.", locked: "gesperrt", cancel: "Abbrechen", toCoding: "Unter Aufgaben öffnen",
          toApprove: "Freigabe unter Aufgaben prüfen", sureCancel: (x) => `Aufgabe „${x}“ abbrechen? Das lässt sich nicht fortsetzen.`,
          sureTask: (x, p) => `Als Aufgabe starten?\n\n${x}\n\n${p ? "Projektaufgabe im Projekt: " + p : "Allgemeine Aufgabe, kein Coding. Für Coding wähle „Projektaufgabe“."}\nEs gilt das Standardbudget.`,
          taskOk: (x) => `Aufgabe angelegt: ${x}`, taskText: "Schreibe den Auftrag zuerst in das Eingabefeld.",
          taskNoProject: "Dieses Projekt ist nicht mehr verfügbar. Wähle ein anderes. Die Aufgabe wurde nicht gestartet.",
          kind: { chat: "Direkte Antwort. Es entsteht keine Aufgabe.", general: "Läuft im Hintergrund, ohne Projekt und ohne Coding.", coding: "Läuft nur in der Coding-Sandbox des gewählten Projekts." },
          input: { chat: "Nachricht an {brand}", general: "Auftrag für die allgemeine Aufgabe", coding: "Auftrag für die Projektaufgabe" },
          go: { chat: "Senden", general: "Aufgabe starten", coding: "Projektaufgabe starten" },
          pick: "Projekt wählen …", pickFirst: "Wähle zuerst ein Projekt. Ohne Projekt startet keine Projektaufgabe.",
          noProjects: "Es gibt noch kein Sandbox-Projekt. Lege zuerst eines unter „Projekte“ an.", projectsFailed: "Die Projekte lassen sich nicht laden. Es startet keine Projektaufgabe.", nothing: "Nichts vorhanden.", more: (n) => `${n} weitere unter Aufgaben.` },
    en: { who: { user: "You", ai: "{brand}", tool: "Tool", sys: "Note", err: "Error" },
          phase: { idle: "Ready", listening: "Listening", thinking: "Thinking", speaking: "Speaking", error: "Error", offline: "Not reachable",
                   working: "Working on a task", approval: "Waiting for your approval" },
          link: { on: "Connected", off: "Not reachable" }, taskAsks: "A task is waiting for you",
          works: (n) => (n === 1 ? "One task is running" : `${n} tasks are running`),
          taskSum: (c) => [`Tasks: ${c.open}`, c.working && `${c.working} in progress`, c.asking && (c.asking === 1 ? "1 is waiting for you" : `${c.asking} are waiting for you`)].filter(Boolean).join(" · "), taskErr: "Tasks cannot be loaded",
          hearing: "Recognizing speech", waiting: "Waiting for your approval", stopping: "Will be stopped as soon as the start is confirmed.", stopped: "Stopped.",
          stopFailed: "Stop was not confirmed. The run may continue. Please try again.", failed: "The run has failed.",
          noAnswer: "The run has finished, but without an answer.", allowed: "Approval sent: allowed once.", denied: "Denial sent.",
          lost: "Connection to the run lost. It may continue. Use Stop to end it.", heardNothing: "I did not understand anything.",
          net: "No connection to the server.", unclear: "No answer when starting. It is unclear whether the run has started.", timeout: "The server did not answer in time.", loggedOut: "Please log in again.", http: (s) => `Error ${s}`, read: "Read aloud", audio: "The sound cannot be played.",
          micPolicy: "Speaking is off here: the panel blocks the microphone. Use the voice interface or the app instead.",
          micBrowser: "Speaking needs HTTPS and a browser that can record.", micDenied: "No access to the microphone. Allow it in the browser's site settings.",
          micNone: "No microphone found.", micBusy: "The microphone cannot be opened. Another program may be using it.",
          dictated: "Recognized and put into the input field. Check the instruction and start it yourself.",
          talkEnd: "I stopped listening. Tap “Speak” to continue.",
          parts: { brain_ok: "Language model", hermes: "Agent", stt: "Speech recognition", tts: "Read aloud" }, ok: "ready", off: "off", demo: "Demo mode",
          noTasks: "No open tasks.", locked: "locked", cancel: "Cancel", toCoding: "Open in Tasks",
          toApprove: "Review approval in Tasks", sureCancel: (x) => `Cancel the task “${x}”? It cannot be resumed.`,
          sureTask: (x, p) => `Start as task?\n\n${x}\n\n${p ? "Project task in project: " + p : "General task, not coding. For coding choose “Project task”."}\nThe default budget applies.`,
          taskOk: (x) => `Task created: ${x}`, taskText: "Write the instruction in the input field first.",
          taskNoProject: "This project is no longer available. Choose another one. The task was not started.",
          kind: { chat: "Direct answer. No task is created.", general: "Runs in the background, without a project and without coding.", coding: "Runs only in the coding sandbox of the chosen project." },
          input: { chat: "Message to {brand}", general: "Instruction for the general task", coding: "Instruction for the project task" },
          go: { chat: "Send", general: "Start task", coding: "Start project task" },
          pick: "Choose a project …", pickFirst: "Choose a project first. Without a project no project task starts.",
          noProjects: "There is no sandbox project yet. Create one under “Projects” first.", projectsFailed: "The projects cannot be loaded. No project task starts.", nothing: "Nothing here.", more: (n) => `${n} more in Tasks.` },
  };
  const LBL_EN = { queued: "Waiting to start", planning: "Planning", running: "Running", waiting_for_approval: "Waiting for approval",
                   paused: "Paused", interrupted: "Interrupted" };

  // ---------------- Seite
  function mount(win) {
    const doc = win.document, shell = doc.getElementById("shell");
    if (!shell || doc.getElementById("opRoot")) return;
    const loggedIn = () => shell.dataset.auth === "in";
    const lang = () => (win.I18N && (win.I18N.lang === "de" || win.I18N.lang === "en") ? win.I18N.lang : "en");
    let built = false, building = false, leave = null;
    async function check() {
      if (!loggedIn()) { if (leave) leave(); return; }
      if (built) { doc.getElementById("opRoot").hidden = false; return; }
      if (building) return;
      building = true;
      try {
        const r = await win.fetch("/static/docker/parts/orb-panel.html", { cache: "no-cache", credentials: "same-origin" });
        if (!r.ok || !loggedIn()) return;
        const part = new win.DOMParser().parseFromString(await r.text(), "text/html").getElementById("opRoot");   // festes Fragment
        const css = doc.createElement("link"); css.rel = "stylesheet"; css.href = "/static/docker/orb-panel.css";
        doc.head.append(css);
        doc.body.prepend(doc.adoptNode(part));             // vorn: siehe loadOrb()
        const slot = doc.getElementById("orbSlot"), toggle = doc.getElementById("opToggle");
        if (slot) slot.append(toggle);                     // der Einstieg sitzt fest in der Kopfzeile des Panels
        built = true;
        leave = page(win, doc, lang());
        if (!loggedIn()) leave();
      } catch (e) { /* Netz weg: beim nächsten Anmelden neu */ } finally { building = false; }
    }
    new win.MutationObserver(check).observe(shell, { attributes: true, attributeFilter: ["data-auth"] });
    check();
  }

  function page(win, doc, lang) {
    const $ = (id) => doc.getElementById(id), shell = $("shell"), toggle = $("opToggle");
    const m = M[lang], rootEl = $("opRoot"), panel = $("opPanel"), log = $("opLog"), text = $("opText");
    const brand = (s) => String(s).split("{brand}").join((win.I18N && win.I18N.brand) || "NuOrb");
    const el = (tag, cls, s) => { const e = doc.createElement(tag); if (cls) e.className = cls; if (s != null) e.textContent = s; return e; };
    const dict = lang === "de" ? DE : EN;
    rootEl.lang = lang;
    for (const part of [rootEl, toggle]) {                 // der Knopf steht in der Kopfzeile, nicht mehr in rootEl
      for (const e of part.querySelectorAll("[data-t]")) e.textContent = brand(dict[e.dataset.t]);
      for (const e of part.querySelectorAll("[data-t-label]")) e.setAttribute("aria-label", brand(dict[e.dataset.tLabel]));
    }
    toggle.lang = lang; toggle.setAttribute("data-noi18n", "");

    const on = { listening: false, speaking: false, online: true, working: 0, asking: 0 };
    let st = { busy: false, hearing: false, waiting: false, error: false }, shownCard = null, micPolicy = false, orb = null, labels = LBL_EN;
    let projects = null, timer = null, lastPhase = "", polling = false, known = false, view = "calm";
    let kind = "chat", size = "compact", starting = false;                   // beides ändert nur der Benutzer, nie eine Seite
    // Sprachsitzung: beginnt nur mit einem echten Klick auf „Sprechen“, endet bei Stopp, Verwerfen, Escape, Schließen,
    // verdeckter Seite, Abmelden, Fehler, Stille und Wechsel der Art. Nur solange sie läuft, wird weiter zugehört.
    const talk = { on: false, timer: null, auto: false };
    const KINDS = { chat: "opKindChat", general: "opKindGeneral", coding: "opKindCoding" };
    const project = () => (projects || []).find((p) => p.id === $("opProject").value) || null;

    // ---- Aufrufe. Nur eigene Pfade, jeder mit Zeitgrenze.
    async function raw(path, body, opt) {
      opt = opt || {};
      const ctl = new win.AbortController(), kill = () => ctl.abort();
      const limit = setTimeout(kill, opt.ms || 45000);
      if (opt.signal) { if (opt.signal.aborted) kill(); else opt.signal.addEventListener("abort", kill, { once: true }); }
      const headers = { "X-UI-Lang": lang, ...(opt.ticket ? { "X-NuOrb-Ticket": opt.ticket } : {}) };
      const init = { cache: "no-store", credentials: "same-origin", redirect: "error", signal: ctl.signal, headers };
      if (body !== undefined) {
        headers["X-NuOrb"] = "1"; headers["Content-Type"] = opt.type || "application/json";
        init.method = "POST"; init.body = opt.type ? body : JSON.stringify(body);
      }
      try {
        const r = await win.fetch(path, init);
        if (!r.ok) {
          const x = await r.json().catch(() => ({}));
          const e = new Error(r.status === 401 ? m.loggedOut : typeof x.detail === "string" && x.detail ? x.detail : m.http(r.status));
          e.status = r.status; e.code = x.code;
          throw e;
        }
        return opt.read ? await opt.read(r, () => clearTimeout(limit)) : await r.json();
      } catch (e) {
        if (e.status || e.name === "AbortError" && opt.signal && opt.signal.aborted) throw e;
        // Start ohne Antwort: der Lauf kann begonnen haben
        throw new Error(path === "/api/orb/ask" ? m.unclear : e.name === "AbortError" ? m.timeout : m.net);
      } finally {
        clearTimeout(limit);
        if (opt.signal) opt.signal.removeEventListener("abort", kill);
      }
    }
    const stream = (job, signal, handle) => raw(`/api/orb/runs/${encodeURIComponent(job.id)}/events`, undefined, {
      ticket: job.ticket, signal, read: async (r, open) => {
        open();                                            // ab hier begrenzt der Server die Dauer
        const reader = r.body.getReader(), dec = new TextDecoder(), feed = parser(handle);
        for (;;) {
          const { value, done } = await reader.read();
          if (done) return;
          feed(dec.decode(value, { stream: true }));
        }
      } });

    const still = win.matchMedia("(prefers-reduced-motion: reduce)");

    // ---- Verlauf (nur im DOM)
    function message(kind, s) {
      const box = el("div", "op-msg op-" + kind), body = el("div", "op-text", s);
      box.append(el("span", "op-who", brand(m.who[kind])), body);
      if (kind === "ai") {
        const b = el("button", "btn ghost small op-say", m.read); b.type = "button";
        b.addEventListener("click", () => { if (!on.listening) speech.say(body.textContent); });
        box.append(b);
      }
      const near = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
      log.append(box); look();
      while (log.children.length > MAX_MESSAGES) log.firstElementChild.remove();
      if (near || kind === "user") log.scrollTop = log.scrollHeight;
      return { set: (x) => {
        const low = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
        body.textContent = x;
        if (low) log.scrollTop = log.scrollHeight;
      } };
    }

    // ---- Freigabekarte: alle Felder, ungekürzt
    function card(c) {
      const fresh = c && c !== shownCard;
      shownCard = c;
      $("opCard").hidden = !c; look();
      if (!c) { $("opFacts").replaceChildren(); return; }
      if (fresh) {
        $("opFacts").replaceChildren(...c.rows.flatMap(([k, v]) => [el("dt", "mono", k), el("dd", "mono", v)]));
        $("opFacts").scrollTop = 0;
      }
      $("opOnce").hidden = $("opDeny").hidden = !c.panel;
      $("opNote").textContent = c.panel ? dict.appr_note : dict.appr_none;
      $("opOnce").disabled = $("opDeny").disabled = c.sending;
      if (fresh) showDecision();
      // Fokus nie auf „Einmal erlauben“ und nie mitten aus dem Schreiben heraus
      if (fresh && !panel.hidden && panel.contains(doc.activeElement) && doc.activeElement !== text) $("opCard").focus();
    }

    // Eine neue Freigabe rückt sofort ins Bild, auch wenn gerade geschrieben wird. Der Orb macht dafür Platz (orb-panel.css).
    function showDecision() {
      rootEl.dataset.alert = "true";
      $("opBody").scrollTop = $("opCard").offsetTop - $("opBody").offsetTop;
    }

    // ---- Anzeige
    function render() {
      const p = phase({ ...st, ...on }), busy = st.busy || st.hearing || on.speaking || on.listening;
      for (const e of [rootEl, toggle]) { e.dataset.state = p; e.dataset.alert = String(st.waiting); }
      const line = st.waiting ? m.waiting : st.hearing ? m.hearing : p === "approval" ? m.taskAsks : p === "working" ? m.works(on.working) : m.phase[p];
      if ($("opState").textContent !== line) $("opState").textContent = line;
      if (p !== lastPhase) { lastPhase = p; if (orb) orb.set({ state: p }); }
      // Verbindung erst zeigen, wenn der Server sie wirklich gemeldet hat
      $("opLink").hidden = !known; $("opLink").dataset.ok = String(on.online);
      const link = on.online ? m.link.on : m.link.off;
      if ($("opLinkText").textContent !== link) $("opLinkText").textContent = link;
      toggle.setAttribute("aria-label", st.waiting ? `${dict.open}. ${dict.needs}` : dict.open);
      if (!busy && doc.activeElement === $("opStop")) text.focus();      // der Knopf verschwindet, der Fokus nicht
      $("opStop").disabled = $("opStop").hidden = !busy;
      $("opSend").disabled = starting || st.busy || st.hearing || on.listening || (kind === "coding" && !project());
      if ($("opSend").textContent !== m.go[kind]) $("opSend").textContent = m.go[kind];
      $("opNew").disabled = st.busy || st.hearing || on.listening;
      const can = canRecord();
      // Im Gespräch wird Gesprochenes gesendet, bei einer Aufgabe nur ins Eingabefeld geschrieben. Beim Aufnehmen und
      // Erkennen bleibt die Art stehen.
      $("opMic").disabled = !can || (!on.listening && (st.busy || st.hearing || starting));
      for (const id of Object.values(KINDS)) $(id).disabled = on.listening || st.hearing;
      $("opMic").hidden = !can;                              // gesperrt: statt eines toten Knopfs steht unten der Grund
      $("opMic").textContent = on.listening ? dict.mic_send : dict.mic;
      $("opMic").setAttribute("aria-pressed", String(on.listening));
      $("opMicCancel").hidden = !on.listening;
      $("opMicNote").hidden = !!can;
      $("opMicNote").textContent = can ? "" : micPolicy ? m.micBrowser : m.micPolicy;
      $("opFollowRow").hidden = !can || kind !== "chat";
      $("opRec").hidden = !on.listening;                     // solange das Mikrofon offen ist, steht es sichtbar da
      log.setAttribute("aria-busy", String(st.busy));
    }

    // ---- Vorlesen
    // Der Orb bewegt sich nach genau der Datei, die gerade läuft, an ihrer Abspielposition (orb-living.js). Der Ton läuft
    // nie durch diese Auswertung: Klappt sie nicht, wird trotzdem vorgelesen, der Orb bleibt dann ruhig.
    const player = new win.Audio(), tracks = new Map();
    let played = null, voice = null;
    async function listenTo(blob, url) {
      try {
        if (!win.NuOrbLiving || blob.size > MAX_TRACK) return;
        const wav = win.NuOrbLiving.parseWav(await blob.arrayBuffer());
        if (wav) tracks.set(url, win.NuOrbLiving.analyse(wav.data, wav.rate));
      } catch (e) { /* ohne Auswertung */ }
    }
    const speech = createSpeech({
      load: (s, signal) => raw("/api/orb/tts", { text: s }, { signal, read: async (r) => {
        if (r.status === 204) return null;
        const blob = await r.blob(), url = win.URL.createObjectURL(blob);
        await listenTo(blob, url);
        return url;
      } }),
      play: (url) => new Promise((ok, bad) => {
        played = ok;
        player.onended = ok; player.onerror = () => bad(new Error(m.audio));
        player.src = url;
        if (voice) voice.play(tracks.get(url));
        player.play().catch(() => bad(new Error(m.audio)));
      }),
      halt: () => { player.pause(); if (voice) voice.stop(); if (played) played(); played = null; },
      free: (url) => { tracks.delete(url); win.URL.revokeObjectURL(url); },
      active: (x) => { on.speaking = x; if (!x && voice) voice.stop(); render(); },
      error: (e) => message("err", e.message),
    });

    const chat = createChat({
      api: raw, stream, message, card, t: (k) => m[k], hush: () => speech.stop(),
      // Gesprochene Frage: die Antwort wird vorgelesen. Weiter zugehört wird erst, wenn sie zu Ende gesprochen ist.
      say: (s) => {
        if (on.listening) return;
        if ($("opRead").checked || talk.on) speech.say(s).then((fine) => (fine ? follow() : endTalk()), endTalk);
        else follow();
      },
      changed: (x) => { const was = st.busy; st = x; if (x.error) endTalk(); render(); if (was && !x.busy) tasks(); },
    });

    // ---- Sprachsitzung
    function canRecord() {
      return !!(micPolicy && win.isSecureContext && win.navigator.mediaDevices && win.navigator.mediaDevices.getUserMedia && win.MediaRecorder);
    }
    function endTalk(note) {
      clearTimeout(talk.timer); talk.timer = null;
      if (talk.on && note) message("sys", m.talkEnd);
      talk.on = false;
    }
    function listen(auto) {
      if (rec.active || on.speaking || st.busy || st.hearing || starting || !canRecord()) return;
      talk.auto = !!auto;
      rec.start();
    }
    // Nach einer Antwort: nur weiter zuhören, wenn alles dafür spricht. Sonst endet die Sprachsitzung.
    function follow() {
      if (!talk.on) return;
      if (!$("opFollow").checked || kind !== "chat") { endTalk(); return; }
      clearTimeout(talk.timer);
      talk.timer = setTimeout(() => {
        talk.timer = null;
        const ok = talk.on && $("opFollow").checked && kind === "chat" && !panel.hidden && !doc.hidden && !st.busy && !st.hearing
          && !st.waiting && !st.error && !on.speaking && !on.listening && !starting && !!win.AudioContext;
        if (ok) listen(true); else endTalk();
      }, FOLLOW_MS);
    }

    // ---- Aufnahme. Pegel nur für den Orb, das Mikrofon geht nie an einen Ausgang.
    let meter = null;
    const rec = createRecorder({
      open: () => win.navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true,
                                                                     autoGainControl: true, channelCount: 1 } }),
      recorder: (s) => {
        const mime = MIMES.find((x) => win.MediaRecorder.isTypeSupported(x));
        return new win.MediaRecorder(s, mime ? { mimeType: mime, audioBitsPerSecond: 32000 } : undefined);
      },
      started: (s) => {
        on.listening = true;
        try {
          const ac = new win.AudioContext(), an = ac.createAnalyser();
          an.fftSize = 512; ac.createMediaStreamSource(s).connect(an);
          meter = { ac, an, buf: new Uint8Array(512) };
        } catch (e) { meter = null; }
        // Ende des Sprechens erkennen. Ohne Messung nur von Hand (oder nach 30 s), weiter zugehört wird dann nicht.
        if (meter) {
          const vad = createVad(), t = () => win.performance.now();
          vadTimer = setInterval(() => {
            const r = vad(loud(), t());
            if (r === "end") rec.finish();
            else if (r === "silent") { rec.cancel(); if (talk.auto) endTalk(true); else { message("sys", m.heardNothing); endTalk(); } }
          }, VAD_MS);
        } else if (talk.auto) { rec.cancel(); endTalk(true); }
        render();
      },
      ended: () => {
        on.listening = false;
        clearInterval(vadTimer); vadTimer = null;
        if (meter) meter.ac.close().catch(() => {});
        meter = null; render();
      },
      done: async (chunks, type) => {
        const blob = new win.Blob(chunks, { type });
        if (kind === "chat") { if (!(await chat.hear(blob, type))) endTalk(); return; }
        endTalk();                                         // Aufgabe: nur ins Eingabefeld, nie starten
        await chat.hear(blob, type, (said) => {
          text.value = (text.value.trim() ? text.value.trimEnd() + " " : "") + said;
          message("sys", m.dictated); text.focus();
        });
      },
      error: (e) => { endTalk(); message("err", m[micError(e)]); },
    });
    let vadTimer = null;

    // ---- Orb: Er zeichnet nur, solange das Panel offen ist. Ohne orb-living.js oder Grafik bleibt der Orb aus orb.css.
    function loadOrb() {
      if (orb || !win.NuOrbLiving) return;
      try {
        if (!voice) voice = win.NuOrbLiving.createFollower(player, () => win.performance.now());
        orb = win.NuOrbLiving.create($("opCanvas"), { win, area: $("opOrb"), voice: () => voice.read(), level: loud,
                                                      drawn: (ok) => { rootEl.dataset.orb = ok ? "canvas" : "css"; } });
        orb.set({ state: lastPhase });
      } catch (e) { orb = null; rootEl.dataset.orb = "css"; }
    }
    // Nach dem Aufräumen ist der Grafikkontext des Canvas verloren: Die nächste Anmeldung bekommt einen frischen
    function fresh() { const c = doc.createElement("canvas"); c.id = "opCanvas"; $("opCanvas").replaceWith(c); }
    // Pegel des Mikrofons, nur während einer echten Aufnahme. Ohne Messung reagiert der Orb auf nichts.
    function loud() {
      if (!meter) return 0;
      meter.an.getByteTimeDomainData(meter.buf);
      let sum = 0;
      for (const b of meter.buf) sum += ((b - 128) / 128) ** 2;
      return Math.min(1, Math.sqrt(sum / meter.buf.length) * 4.5);
    }
    // Ohne Inhalt steht der Orb groß in der Mitte. Gibt es etwas zu lesen oder zu entscheiden, macht er dafür Platz.
    function look() {
      const next = log.children.length || !$("opCard").hidden || ($("opTasksBox").open && !$("opTasksBox").hidden) || $("opMore").open ? "full" : "calm";
      if (next === view) return;
      const box = $("opOrb"), from = box.getBoundingClientRect && !panel.hidden && !still.matches ? box.getBoundingClientRect() : null;
      rootEl.dataset.view = view = next;
      if (!from || !box.animate) return;
      const to = box.getBoundingClientRect();
      if (!from.width || !to.width) return;
      const dx = from.left + from.width / 2 - to.left - to.width / 2, dy = from.top + from.height / 2 - to.top - to.height / 2;
      box.animate([{ transform: `translate(${dx}px, ${dy}px) scale(${from.width / to.width})` }, { transform: "none" }],
                  { duration: 620, easing: "cubic-bezier(.22, 1, .36, 1)" });
    }

    // ---- Status und Karten
    async function status() {
      try {
        const d = await raw("/api/orb/status", undefined, { ms: 15000, read: async (r) => {
          micPolicy = micAllowed(r.headers.get("permissions-policy")); return r.json(); } });
        on.online = d.hermes !== false; known = true;
        const list = Object.entries(m.parts).map(([k, name]) => [name, d[k] === true]);
        $("opStatus").replaceChildren(...list.map(([name, ok]) => {
          const li = el("li", "chip"), dot = el("span", "dot"); dot.setAttribute("aria-hidden", "true");
          li.dataset.ok = String(ok); li.append(dot, el("span", "", `${name}: ${ok ? m.ok : m.off}`));
          return li;
        }), ...(d.mode === "demo" ? [el("li", "chip", m.demo)] : []));
      } catch (e) {
        on.online = false; known = true;
        $("opStatus").replaceChildren(el("li", "chip", e.message));
      }
      render();
    }
    const fill = (ul, items) => ul.replaceChildren(...(items.length ? items : [m.nothing]).map((x) => el("li", "", x)));
    async function more() {
      if (!$("opMore").open) return;
      try {
        const d = await raw("/api/orb/cards", undefined, { ms: 15000 });
        const when = (v) => { const t = new Date(v); return v && !isNaN(t) ? t.toLocaleString(lang === "de" ? "de-DE" : "en-GB") : v; };
        fill($("opJobs"), d.jobs.map((j) => [j.name, when(j.next) || j.schedule].filter(Boolean).join(" · ")));
        fill($("opNotes"), d.notes);
      } catch (e) { fill($("opJobs"), [e.message]); fill($("opNotes"), []); }
    }

    // ---- Aufgaben: nur die vorhandenen Routen. Freigaben und Rückfragen nur unter „Aufgaben“ mit voller Anzeige.
    const tr = (s) => (lang === "en" && win.I18N && win.I18N.tr ? win.I18N.tr(String(s)) : String(s));
    async function tasks() {
      if (panel.hidden) return;
      const ul = $("opTasks");
      try {
        const d = await raw("/api/tasks", undefined, { ms: 15000 });
        if (lang === "de" && d.labels) labels = d.labels;
        const open = (Array.isArray(d.tasks) ? d.tasks : []).filter((x) => x.locked || !DONE.includes(x.state))
          .sort((a, b) => (b.updated_at || 0) - (a.updated_at || 0));
        const c = taskCount(d.tasks), asks = c.asking > on.asking;
        on.working = c.working; on.asking = c.asking;
        $("opTasksBox").hidden = !open.length; $("opTasksBox").dataset.alert = String(c.asking > 0);
        $("opTasksSum").textContent = m.taskSum(c);
        if (asks) $("opTasksBox").open = true;             // wartet neu etwas auf dich, ist der Weg dorthin sofort sichtbar
        render(); look();
        const sig = JSON.stringify(open.map((x) => [x.id, x.state, !!x.cancelling, x.locked, x.title, !!x.waiting, !!x.input]));
        if (ul.dataset.sig === sig) return;                // unverändert: Fokus auf einem Knopf bleibt erhalten
        ul.dataset.sig = sig;
        ul.replaceChildren(...open.slice(0, 5).map(taskRow));
        if (!open.length) ul.append(el("li", "muted", m.noTasks));
        if (open.length > 5) ul.append(el("li", "muted", m.more(open.length - 5)));
      } catch (e) {
        on.working = on.asking = 0;                        // unbekannt ist nicht „in Arbeit“
        $("opTasksBox").hidden = false; $("opTasksBox").dataset.alert = "true"; $("opTasksSum").textContent = m.taskErr;
        delete ul.dataset.sig; ul.replaceChildren(el("li", "warn", tr(e.message)));
        render(); look();
      }
    }
    function taskRow(x) {
      const li = el("li"), title = x.locked ? x.id : x.title;
      li.append(el("b", "", title), el("span", "muted", " " + (x.locked ? m.locked : x.cancelling ? (lang === "de" ? "Wird abgebrochen" : "Cancelling") : labels[x.state] || x.state) + " "));
      const a = el("a", "", x.state === "waiting_for_approval" ? m.toApprove : m.toCoding);
      a.href = "#coding/" + encodeURIComponent(x.id);      // öffnet genau diese Aufgabe
      a.addEventListener("click", () => { if (shell.inert) setSize(narrow.matches ? "compact" : "docked"); });   // sonst läge sie darunter
      li.append(a);
      if (!x.locked && !x.cancelling) {
        const b = el("button", "btn ghost small", m.cancel); b.type = "button";
        b.setAttribute("aria-label", `${m.cancel}: ${title}`);
        b.addEventListener("click", async () => {
          if (!win.confirm(m.sureCancel(visible(title)))) return;
          b.disabled = true;
          try { await raw(`/api/tasks/${encodeURIComponent(x.id)}/cancel`, { idempotency_key: key() }); }
          catch (e) { message("err", tr(e.message)); }
          delete $("opTasks").dataset.sig;
          tasks();
        });
        li.append(" ", b);
      }
      return li;
    }
    const key = () => (win.crypto && win.crypto.randomUUID ? win.crypto.randomUUID() : String(Date.now()) + Math.random().toString(16).slice(2));
    let taskKey = key(), taskFor = "";                     // gleicher Schlüssel, solange Text und Projekt gleich bleiben
    async function startTask() {
      const s = text.value.trim(), want = kind, chosen = project();
      if (!s) { message("sys", m.taskText); text.focus(); return; }
      if (want === "coding" && !chosen) { showProjects(); return; }
      if ($("opSend").disabled) return;
      starting = true; render();                           // auch eine Statusabfrage gibt den Knopf nicht vorher frei
      try {
        if (want === "coding") {                           // frisch prüfen, der Server prüft danach noch einmal selbst
          const known = usable((await raw("/api/projects", undefined, { ms: 15000 })).projects);
          if (!known.some((p) => p.id === chosen.id)) { message("err", m.taskNoProject); await loadProjects(); return; }
        }
        const pid = want === "coding" ? chosen.id : "";
        if (!win.confirm(m.sureTask(visible(s), pid && visible(chosen.name || pid)))) return;
        if (taskFor !== want + pid + "\n" + s) { taskFor = want + pid + "\n" + s; taskKey = key(); }
        const body = taskBody(s, want, pid, taskKey);
        if (!body) return;
        const r = await raw("/api/tasks", body);
        if (text.value.trim() === s) text.value = "";
        taskFor = "";
        message("sys", m.taskOk(r.task.title));
        tasks();
      } catch (e) { message("err", tr(e.message)); } finally { starting = false; render(); }
    }

    // ---- Art der Eingabe und Projekt
    const usable = (list) => (Array.isArray(list) ? list : []).filter((p) => p && PID.test(p.id || "") && p.kind === "sandbox" && !p.archived);
    function showProjects(wish) {
      const box = $("opProject"), keep = wish || box.value, first = el("option", "", m.pick);
      first.value = "";
      box.replaceChildren(first, ...(projects || []).map((p) => { const o = el("option", "", visible(p.name || p.id)); o.value = p.id; return o; }));
      box.value = (projects || []).some((p) => p.id === keep) ? keep : "";     // nie stillschweigend ein anderes Projekt
      $("opProjectNote").textContent = kind !== "coding" || project() ? "" : projects === null ? m.projectsFailed : projects.length ? m.pickFirst : m.noProjects;
      render();
    }
    async function loadProjects(wish) {
      if (wish && projects) { showProjects(wish); if (project()) wish = ""; }   // gleich setzen, eine Wahl währenddessen gilt
      try { projects = usable((await raw("/api/projects", undefined, { ms: 15000 })).projects); } catch (e) { projects = null; }
      showProjects(wish);
    }
    function setKind(k, wish) {
      kind = KINDS[k] ? k : "chat";
      for (const [name, id] of Object.entries(KINDS)) $(id).checked = name === kind;
      $("opKindNote").textContent = m.kind[kind]; $("opInput").textContent = text.placeholder = brand(m.input[kind]);
      $("opProjectRow").hidden = kind !== "coding";
      render();
      return kind === "coding" ? loadProjects(wish) : Promise.resolve();
    }

    // ---- Bedienung
    async function poll() {
      if (panel.hidden || doc.hidden || polling) return;
      polling = true;
      try { await Promise.all([status(), tasks()]); } finally { polling = false; }
    }
    // ---- Drei Größen: compact (nur der Knopf oben), docked (eigene Spalte), max (ganzes Fenster). Es bleiben dieselben
    // Elemente: Verlauf, Eingabe, Auswahl und laufender Auftrag überstehen jeden Wechsel. Schmal ist offen immer groß.
    const narrow = win.matchMedia("(max-width: 1180px)");
    function layout() {
      const full = size === "max" || (size === "docked" && narrow.matches);
      rootEl.dataset.size = size === "compact" ? size : full ? "max" : "docked";
      shell.dataset.dock = rootEl.dataset.size;
      shell.inert = full;                                  // darunter ist nichts bedienbar, der Fokus bleibt im Gespräch
      if (win.Orb && win.Orb.run) win.Orb.run(!full);      // der verdeckte Status-Orb ruht
      $("opSize").hidden = narrow.matches;
      $("opSize").textContent = full ? dict.dock : dict.max;
      if (orb) orb.run(!panel.hidden);                     // zugeklappt zeichnet der Orb nicht
    }
    function setSize(next) {
      const was = size;
      size = next;
      panel.hidden = size === "compact";
      toggle.setAttribute("aria-expanded", String(!panel.hidden));
      layout();
      if (panel.hidden) {
        clearInterval(timer); timer = null;
        on.working = on.asking = 0; render();              // zugeklappt fragt niemand nach: keinen alten Stand zeigen
        if (was !== "compact") { endTalk(); rec.cancel(); speech.stop(); toggle.focus(); }   // ein laufender Auftrag läuft weiter
      } else if (was === "compact") {
        loadOrb(); poll(); more(); timer = setInterval(poll, 15000);
        if (kind === "coding") loadProjects();
        if (shownCard) $("opCard").focus(); else text.focus();
      }
      log.scrollTop = log.scrollHeight;
      if (shownCard) showDecision();
    }
    narrow.addEventListener("change", layout);
    async function send() {
      if ($("opSend").disabled) return;
      const s = text.value;
      if (!s.trim()) return;
      text.value = "";
      await chat.send(s);
    }
    const stopAll = () => { endTalk(); rec.cancel(); return chat.stop(); };
    const submit = () => (kind === "chat" ? send() : startTask());
    toggle.addEventListener("click", () => setSize(panel.hidden ? "docked" : "compact"));
    $("opClose").addEventListener("click", () => setSize("compact"));
    $("opSize").addEventListener("click", () => setSize(rootEl.dataset.size === "max" ? "docked" : "max"));
    for (const [name, id] of Object.entries(KINDS)) $(id).addEventListener("change", () => { endTalk(); setKind(name); });
    $("opProject").addEventListener("change", () => showProjects());
    $("opForm").addEventListener("submit", (e) => { e.preventDefault(); submit(); });
    text.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); submit(); }
    });
    $("opStop").addEventListener("click", stopAll);
    $("opNew").addEventListener("click", () => { if (chat.reset()) { endTalk(); speech.stop(); log.replaceChildren(); look(); text.focus(); } });
    // Nur ein echter Klick öffnet das Mikrofon. Während vorgelesen wird, unterbricht er das Vorlesen.
    $("opMic").addEventListener("click", (e) => {
      if (!e.isTrusted) return;
      if (rec.active) { rec.finish(); return; }
      clearTimeout(talk.timer); talk.timer = null;
      speech.stop(); talk.on = true; listen(false);
    });
    $("opMicCancel").addEventListener("click", () => { endTalk(); rec.cancel(); $("opMic").focus(); });
    $("opFollow").addEventListener("change", () => { if (!$("opFollow").checked) { clearTimeout(talk.timer); talk.timer = null; } });
    $("opRead").addEventListener("change", () => { if (!$("opRead").checked) speech.stop(); });
    $("opMore").addEventListener("toggle", () => { look(); more(); });
    $("opTasksBox").addEventListener("toggle", look);
    $("opOnce").addEventListener("click", (e) => chat.answer(shownCard, "once", e.isTrusted));
    $("opDeny").addEventListener("click", (e) => chat.answer(shownCard, "deny", e.isTrusted));
    panel.addEventListener("keydown", (e) => {             // Escape: erst Aufnahme, dann Ton, dann eine Stufe kleiner
      if (e.key !== "Escape" || e.isComposing) return;
      e.preventDefault();
      if (rec.active || talk.on) { endTalk(); rec.cancel(); if (on.speaking) speech.stop(); }
      else if (on.speaking) speech.stop();
      else setSize(size === "max" && !narrow.matches ? "docked" : "compact");
    });
    win.addEventListener("pagehide", () => { endTalk(); rec.cancel(); speech.stop(); });
    // Verdeckte Seite: das Mikrofon geht sofort zu, die Sprachsitzung endet
    doc.addEventListener("visibilitychange", () => { if (doc.hidden && (rec.active || talk.on)) { endTalk(); rec.cancel(); } });
    // Abmelden: den Lauf vorher stoppen, danach darf diese Anmeldung es nicht mehr (Capture: vor dem Handler des Panels)
    const out = $("btnLogout");
    if (out) out.addEventListener("click", stopAll, true);
    setKind("chat"); layout(); render();
    // Einstieg für Knöpfe des Panels (Startseite, Projekte). Ohne „kind“ bleibt die gewählte Art stehen.
    win.NuOrb = { open(o) {
      o = o || {};
      if (shell.dataset.auth !== "in") return;
      if (KINDS[o.kind] && !on.listening && !st.hearing) setKind(o.kind, PID.test(o.project || "") ? o.project : "");
      if (panel.hidden || o.size) setSize(o.size === "max" ? "max" : "docked"); else text.focus();
    } };

    return () => {                                         // abgemeldet: alles vergessen
      endTalk(); rec.cancel(); chat.forget(); speech.stop();
      clearInterval(timer); timer = null;
      if (orb) { orb.destroy(); orb = null; rootEl.dataset.orb = "css"; fresh(); }
      tracks.clear(); on.working = on.asking = 0; known = false;
      panel.hidden = true; rootEl.hidden = true; size = "compact"; layout();
      toggle.setAttribute("aria-expanded", "false");
      text.value = ""; projects = null; $("opProject").replaceChildren(); setKind("chat"); taskFor = ""; $("opRead").checked = false; $("opFollow").checked = false; $("opMore").open = false;
      for (const id of ["opLog", "opTasks", "opJobs", "opNotes", "opStatus"]) $(id).replaceChildren();
      $("opTasksBox").open = false; $("opTasksBox").hidden = true;
      delete $("opTasks").dataset.sig;
      look(); render();
    };
  }

  return { clean, visible, facts, parts, parser, micAllowed, micError, createVad, phase, taskCount, taskBody, createChat, createSpeech,
           createRecorder, mount, EN, DE, M, CARD_MS, SPEAK_PART, FOLLOW_MS };
});
