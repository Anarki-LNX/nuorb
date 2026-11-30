/* NUORB – Rundenzeiten der Sprachoberfläche (M42-01).
 * Erfasst je Gesprächsrunde nur Zeitmarken (performance.now) und die Art der Runde. Nie Text, Audio, Namen oder Kennungen.
 * Nur im Arbeitsspeicher, höchstens die letzten 50 Runden. Nichts an den Server, nichts in localStorage, keine Oberfläche.
 * Auslesen nur ausdrücklich: window.NuOrbRunden.lesen() liefert eine Kopie (z. B. in der Konsole oder per Test).
 * Fehlende Marken bleiben null; es wird nie geschätzt und nie 0 eingesetzt. Marken tragen die Nummer ihrer Runde,
 * Meldungen einer alten oder schon abgeschlossenen Runde landen deshalb nie in einer neuen. Erste Marke gewinnt.
 * Wird auch von Node geladen (Test): module.exports. */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.NuOrbRunden = api.create();
})(typeof window !== "undefined" ? window : globalThis, function () {
  "use strict";
  const MAX_RUNDEN = 50;
  // Erlaubte Marken (alles andere wird verworfen, damit keine freien Texte hineinkommen)
  const MARKEN = ["start", "rec_end", "upload_start", "stt_done", "route", "ttft", "tts_req", "tts_resp", "play_start", "run_end", "end", "abort"];
  const ARTEN = ["sprache", "text"];
  const ROUTEN = ["direkt", "modell", "offline"];
  const ERGEBNISSE = ["ok", "fehler", "abbruch", "leer"];

  function create(opt) {
    opt = opt || {};
    const jetzt = opt.now || (() => (typeof performance !== "undefined" && performance.now ? performance.now() : Date.now()));
    const max = opt.max || MAX_RUNDEN;
    let zaehler = 0;
    const runden = [];

    const finde = (id) => (id == null ? null : runden.find((r) => r.id === id) || null);
    const offen = (r) => r && !r.zu;

    function zeit(t) { return typeof t === "number" && isFinite(t) ? t : jetzt(); }

    // Neue Runde. art: "sprache" | "text". t0 (optional): Zeitpunkt des Aufnahmeendes (Sprache), sonst jetzt.
    function begin(art, t0) {
      if (!ARTEN.includes(art)) art = "text";
      const t = jetzt();
      const r = { id: ++zaehler, art, route: null, ergebnis: null, marken: {}, stt_ms: null, halten: 0, fertig: false, zu: false, t0: t };
      r.marken.start = t;
      if (art === "sprache" && typeof t0 === "number" && isFinite(t0) && t0 <= t) r.marken.rec_end = t0;
      runden.push(r);
      while (runden.length > max) runden.shift();
      return r.id;
    }

    // Marke setzen; die erste gewinnt. Liefert true, wenn sie jetzt neu gesetzt wurde.
    function mark(id, name, t) {
      const r = finde(id);
      if (!offen(r) || !MARKEN.includes(name) || name in r.marken) return false;
      r.marken[name] = zeit(t);
      return true;
    }

    function setRoute(id, route) {
      const r = finde(id);
      if (!offen(r) || r.route || !ROUTEN.includes(route)) return false;
      r.route = route; r.marken.route = jetzt();
      return true;
    }
    const routeVon = (id) => { const r = finde(id); return r ? r.route : null; };

    // Vom Server gemeldete STT-Zeit in ms (nur eine endliche Zahl >= 0, sonst bleibt sie leer)
    function sttMs(id, ms) {
      const r = finde(id);
      if (!offen(r) || r.stt_ms !== null || typeof ms !== "number" || !isFinite(ms) || ms < 0) return false;
      r.stt_ms = ms; return true;
    }

    function schliessen(r, ergebnis) {
      if (r.zu) return;
      r.zu = true; r.ergebnis = ergebnis;
      if (ergebnis === "abbruch") { if (!("abort" in r.marken)) r.marken.abort = jetzt(); }
      else if (!("end" in r.marken)) r.marken.end = jetzt();
    }
    function pruefeEnde(r) { if (r && !r.zu && r.fertig && r.halten <= 0) schliessen(r, r.ergebnisWunsch); }

    // Wiedergabe-Posten (ein Satz) gehört zur Runde: sie endet erst, wenn alle Posten gespielt, übersprungen oder verworfen sind.
    function hold(id) { const r = finde(id); if (!offen(r)) return false; r.halten++; return true; }
    function release(id) { const r = finde(id); if (!offen(r)) return; r.halten = Math.max(0, r.halten - 1); pruefeEnde(r); }

    // Runde ist von der Seite der Antwort her fertig (Lauf zu Ende, Direktbefehl, Fehler). Schließt, sobald nichts mehr wartet.
    function finish(id, ergebnis) {
      const r = finde(id);
      if (!offen(r) || r.fertig) return;
      if (!ERGEBNISSE.includes(ergebnis)) ergebnis = "ok";
      r.fertig = true; r.ergebnisWunsch = ergebnis;
      if (!("run_end" in r.marken)) r.marken.run_end = jetzt();
      if (ergebnis !== "ok") { r.halten = 0; }
      pruefeEnde(r);
    }

    // Nutzer bricht ab: sofort schließen (verspätete Meldungen werden danach ignoriert). keep: Runde, die offen bleibt.
    function abort(id) { const r = finde(id); if (offen(r)) schliessen(r, "abbruch"); }
    function abortAll(keep) { for (const r of runden) if (offen(r) && r.id !== keep) schliessen(r, "abbruch"); }

    const rel = (r, n) => (n in r.marken ? Math.round((r.marken[n] - r.t0) * 10) / 10 : null);
    const diff = (r, a, b) => (a in r.marken && b in r.marken ? Math.round((r.marken[b] - r.marken[a]) * 10) / 10 : null);

    // Kopie aller gespeicherten Runden (älteste zuerst). Zeiten in ms relativ zum Rundenstart, fehlende Marken null.
    function lesen() {
      return runden.map((r) => {
        const basis = r.art === "sprache" ? "rec_end" : "start"; // Sprache: ab Ende der Aufnahme, Text: ab Absenden
        const t = {}; for (const n of MARKEN) t[n] = rel(r, n);
        return {
          nr: r.id, art: r.art, route: r.route, ergebnis: r.ergebnis, offen: !r.zu, stt_ms: r.stt_ms, marken: t,
          spannen: {
            upload_stt: diff(r, "upload_start", "stt_done"),
            bis_route: diff(r, basis, "route"),
            ttft: diff(r, "route", "ttft"),
            tts_antwort: diff(r, "tts_req", "tts_resp"),
            ttfa: diff(r, basis, "play_start"),
            gesamt: r.ergebnis === "abbruch" ? null : diff(r, basis, "end"),
          },
        };
      });
    }
    function leeren() { runden.length = 0; }

    return { begin, mark, route: setRoute, routeVon, sttMs, hold, release, finish, abort, abortAll, lesen, leeren, MAX_RUNDEN: max };
  }
  return { create, MAX_RUNDEN };
});
