// NuOrb (Docker): ergänzt das Admin-Panel um die Bereiche des Images. Seit v0.7.5 sind es normale Ansichten im Panel
// (kein Seitenwechsel): Einrichtung und Über unter „System“, Gerät koppeln unter „Geräte“, Wetter unter „Fähigkeiten“,
// Werkzeuge unter „Sicherheit“ (mit Verweis aus „Fähigkeiten“). Die Inhalte liegen als Fragmente unter
// /static/docker/parts/, die Logik in <name>.js (NuPages.<name>). Läuft nach admin.js, nutzt dessen Erweiterungspunkt.
(function () {
  const ok = (v) => (v === "de" || v === "en" ? v : null);
  const stored = () => { const q = ok(new URLSearchParams(location.search).get("lang")); if (q) return q;
                         try { return ok(localStorage.getItem("nuorb-admin-lang")); } catch (e) { return null; } };
  const browser = () => (String(navigator.language || "en").toLowerCase().startsWith("de") ? "de" : "en");
  let lang = stored() || browser();
  const vlang = () => (window.I18N && ok(window.I18N.lang)) || lang;

  // Englische Texte der Navigation (Schlüssel = deutscher Text, wie i18n-en.js des Panels)
  const EN = {
    "Einrichtung": "Setup", "Gerät koppeln": "Pair device", "Wetter": "Weather", "Werkzeuge": "Tools", "Über": "About",
    "Werkzeuge (unter Sicherheit)": "Tools (under Security)",
    "Drei Schritte: Sprache, Gehirn, Gerät koppeln. Alles lässt sich später hier ändern.": "Three steps: language, brain, pair a device. Everything can be changed here later.",
    "Verbinde die NuOrb-App oder einen Browser mit diesem Server. Der Code gilt 10 Minuten und nur einmal.": "Connect the NuOrb app or a browser to this server. The code is valid for 10 minutes and only once.",
    "Einmal den Ort eintragen. Danach beantwortet NUORB Wetterfragen mit aktuellen Werten, Vorhersage und amtlichen Warnungen. Alle Abfragen gehen von diesem Server direkt an den Wetterdienst.": "Set your place once. NUORB then answers weather questions with current values, forecast and official warnings. All requests go from this server directly to the weather service.",
    "Welche Werkzeuge das Sprachmodell benutzen darf, wenn du mit NUORB sprichst: Shell, Dateien, Browser.": "Which tools the language model may use when you talk to NUORB: shell, files, browser.",
    "Version, Sprachmodelle mit Lizenzen und Updates.": "Version, speech models with licenses, and updates.",
    "Projekte": "Projects",
    "KI-Zugänge": "AI access",
    "Zugänge für Coding-Runtime und Hintergrunddienste zum NuOrb-Proxy: Rollen, Cloud-Freigabe, Tagesbudget und Verbrauch. Die Schlüssel der Anbieter bleiben auf dem Server.": "Access for the coding runtime and background services to the NuOrb proxy: roles, cloud permission, daily budget and usage. Provider keys stay on the server.",
    "Coding": "Coding", "Aufgaben": "Tasks",
    "Stand, Ergebnis und geänderte Dateien deiner Aufgaben. Freigaben prüfst du hier. Projektaufgaben laufen nur in der Coding-Sandbox.":
      "State, result and changed files of your tasks. You review approvals here. Project tasks run only in the coding sandbox.",
    "Softwareprojekte für Coding-Aufgaben: Sandbox, dieser Server oder ein freigegebener Linux-Rechner. Entfernen löscht keine Dateien.": "Software projects for coding tasks: sandbox, this server or an authorized Linux machine. Removing deletes no files.",
  };
  if (window.I18N_EN) for (const [k, v] of Object.entries(EN)) window.I18N_EN[k] ||= v;

  // Symbole wie die des Panels (24er Raster, nur Linien)
  window.NUORB_EXTRA_ICONS = {
    setup: '<path d="M4 6h16M4 12h10M4 18h6"/><circle cx="18" cy="16" r="3"/>',
    cloud: '<path d="M7 18h10a4 4 0 0 0 .5-8 6 6 0 0 0-11.5 1.5A3.5 3.5 0 0 0 7 18z"/>',
    tool: '<path d="M14 6a4 4 0 0 0 5 5l-8 8a2 2 0 0 1-3-3l8-8a4 4 0 0 0-2-2z"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5v.5"/>',
    code: '<path d="M8 7l-5 5 5 5M16 7l5 5-5 5M14 4l-4 16"/>',
    gate: '<rect x="4" y="10" width="16" height="10" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3M12 14v2"/>',
  };

  // Skripte der Bereiche einmal laden (nuorb-lang.js zuerst), danach Fragment einsetzen und NuPages.<name>() aufrufen
  const loaded = {};
  function script(src) {
    if (!loaded[src]) loaded[src] = new Promise((res, rej) => {
      const sc = document.createElement("script"); sc.src = src; sc.addEventListener("load", res); sc.addEventListener("error", rej);
      document.head.append(sc);
    });
    return loaded[src];
  }
  function page(name) {
    return async (view) => {
      const [html] = await Promise.all([
        fetch(`/static/docker/parts/${name}.html`, { cache: "no-cache", credentials: "same-origin" }).then((r) => {
          if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.text(); }),
        script("/static/docker/nuorb-lang.js").then(() => script(`/static/docker/${name}.js`)),
      ]);
      // Inzwischen eine andere Ansicht gewählt (schnelles Klicken): nichts mehr hineinschreiben
      if (window.NuAdmin && window.NuAdmin.current && window.NuAdmin.current() !== name) return;
      view.innerHTML = html;          // festes Fragment aus dem Image, keine Nutzerdaten
      window.NuPages[name]();
    };
  }
  window.NUORB_HIDE_VIEWS = ["handy", "koppeln"];   // Kiosk-Gerät gibt es im Image nicht, Koppeln ersetzt „Gerät koppeln“
  window.NUORB_EXTRA_VIEWS = [
    { id: "einrichtung", group: "System", label: "Einrichtung", icon: "setup", title: "Einrichtung", after: "uebersicht",
      lead: "Drei Schritte: Sprache, Gehirn, Gerät koppeln. Alles lässt sich später hier ändern.", render: page("einrichtung") },
    { id: "wetter", group: "Fähigkeiten", label: "Wetter", icon: "cloud", title: "Wetter", after: "smarthome",
      lead: "Einmal den Ort eintragen. Danach beantwortet NUORB Wetterfragen mit aktuellen Werten, Vorhersage und amtlichen Warnungen. Alle Abfragen gehen von diesem Server direkt an den Wetterdienst.", render: page("wetter") },
    { id: "werkzeuge-verweis", group: "Fähigkeiten", label: "Werkzeuge (unter Sicherheit)", icon: "tool", goto: "werkzeuge", after: "wetter" },
    // PK6: eigene Gruppe „Coding“ zwischen Fähigkeiten und Sicherheit (projekte.js, API /api/projects/*)
    { id: "projekte", group: "Coding", label: "Projekte", icon: "folder", title: "Projekte", after: "werkzeuge-verweis",
      lead: "Softwareprojekte für Coding-Aufgaben: Sandbox, dieser Server oder ein freigegebener Linux-Rechner. Entfernen löscht keine Dateien.", render: page("projekte") },
    // Aufgaben (Kennung bleibt coding): #coding, #coding/<projekt-id> und #coding/<aufgaben-id> (Teil nach „/“ liest coding.js über NuAdmin.sub())
    { id: "coding", group: "Coding", label: "Aufgaben", icon: "task", title: "Aufgaben", after: "projekte",
      lead: "Stand, Ergebnis und geänderte Dateien deiner Aufgaben. Freigaben prüfst du hier. Projektaufgaben laufen nur in der Coding-Sandbox.", render: page("coding") },
    // LLM-Proxy (nuorb-llmproxy): Client-Tokens, Rollen, Cloud-Freigabe, Tagesbudget, Verbrauch (ki-zugaenge.js)
    { id: "ki-zugaenge", group: "Coding", label: "KI-Zugänge", icon: "gate", title: "KI-Zugänge", after: "coding",
      lead: "Zugänge für Coding-Runtime und Hintergrunddienste zum NuOrb-Proxy: Rollen, Cloud-Freigabe, Tagesbudget und Verbrauch. Die Schlüssel der Anbieter bleiben auf dem Server.", render: page("ki-zugaenge") },
    { id: "werkzeuge", group: "Sicherheit", label: "Werkzeuge", icon: "tool", title: "Werkzeuge", after: "regeln",
      lead: "Welche Werkzeuge das Sprachmodell benutzen darf, wenn du mit NUORB sprichst: Shell, Dateien, Browser.", render: page("werkzeuge") },
    { id: "koppeln", group: "Geräte", label: "Gerät koppeln", icon: "phone", title: "Gerät koppeln", after: "sprache",
      lead: "Verbinde die NuOrb-App oder einen Browser mit diesem Server. Der Code gilt 10 Minuten und nur einmal.", render: page("koppeln") },
    { id: "ueber", group: "System", label: "Über", icon: "info", title: "Über", after: "sicherungen",
      lead: "Version, Sprachmodelle mit Lizenzen und Updates.", render: page("ueber") },
  ];
  const css = document.createElement("link"); css.rel = "stylesheet"; css.href = "/static/docker/nu-page.css"; document.head.append(css);
  if (window.NuAdmin) window.NuAdmin.rebuildNav();   // falls die Navigation schon steht

  let checking = null;   // nur eine Prüfung gleichzeitig (der MutationObserver feuert bei jeder Änderung am DOM)
  function check() {
    if (!checking) checking = checkOnce().finally(() => { checking = null; });
    return checking;
  }
  async function checkOnce() {
    try {
      const r = await fetch("/api/setup", { cache: "no-store", headers: { "X-UI-Lang": lang } });
      if (!r.ok) return false;              // noch nicht angemeldet
      const s = await r.json();
      lang = vlang() || stored() || ok(s.ui_lang) || browser();
      toolsNotice();
      versionBar();
      script("/static/docker/orb-panel.js").catch(() => {});   // M21: aufklappbarer Orb auf jeder Seite, nur nach Anmeldung
      if (!s.done && !sessionStorage.getItem("jl.setupSkipped") && location.hash !== "#einrichtung") location.hash = "einrichtung";
      return true;
    } catch (e) { return false; }
  }
  // Hinweis nach dem Update auf v0.7.1: enger Werkzeug-Standard (S5/S6), bis der Bereich „Werkzeuge“ geöffnet wurde
  const NOTICE = {
    de: { text: "Sicherheit: Seit v0.7.1 darf das Sprachmodell standardmäßig keine Shell, keine Dateien und keinen Browser mehr benutzen. Nach fremden Inhalten braucht jede Aktion eine Bestätigung.", link: "Werkzeuge ansehen" },
    en: { text: "Security: since v0.7.1 the language model may no longer use the shell, files or the browser by default. After outside content, every action needs a confirmation.", link: "View tools" },
  };
  let noticeStarted = false;   // check() läuft mehrfach parallel (direkt und über den MutationObserver)
  async function toolsNotice() {
    const main = document.getElementById("main");
    if (!main || noticeStarted || document.getElementById("toolsNotice")) return;
    noticeStarted = true;
    try {
      const r = await fetch("/api/tools", { cache: "no-store" });
      if (!r.ok || !(await r.json()).notice) return;
    } catch (e) { return; }
    const n = NOTICE[vlang()] || NOTICE.en;
    const div = document.createElement("div"); div.className = "banner"; div.id = "toolsNotice"; div.setAttribute("role", "status");
    div.setAttribute("data-noi18n", "");
    const span = document.createElement("span"); span.textContent = n.text;
    const a = document.createElement("a"); a.href = "#werkzeuge"; a.textContent = n.link;
    a.addEventListener("click", () => div.remove());
    div.append(span, a);
    const vb = document.getElementById("verBar");   // unter die Versionszeile, nicht darüber
    const top = main.querySelector(".topbar");
    if (vb) vb.after(div); else if (top) top.after(div); else main.prepend(div);
  }
  // Versionszeile oben (update-bar.js), einmal für das ganze Panel: Servername, „Auf Update prüfen“, „Jetzt aktualisieren“
  let versionStarted = false;
  async function versionBar() {
    const main = document.getElementById("main");
    if (!main || versionStarted) return;
    versionStarted = true;
    const bar = document.createElement("div"); bar.className = "ver-bar"; bar.id = "verBar"; bar.setAttribute("data-noi18n", "");
    const top = main.querySelector(".topbar");
    if (top) top.after(bar); else main.prepend(bar);
    const go = () => {
      const ub = window.NuUpdate.mount(bar, vlang);
      document.addEventListener("click", (e) => { if (e.target.closest && e.target.closest("[data-langtoggle] button")) setTimeout(ub.reload, 50); });
    };
    if (window.NuUpdate) go(); else script("/static/docker/update-bar.js").then(go);
  }
  // Nach dem Login baut admin.js die Navigation; so lange beobachten
  const mo = new MutationObserver(() => { if (document.getElementById("nav")?.children.length) check().then((r) => r && mo.disconnect()); });
  mo.observe(document.body, { childList: true, subtree: true });
  check();
})();
