// Tests der Rundenzeiten (nuorb-ui/static/runden.js), ohne Browser. Aufruf: node runden_test.js <pfad zu runden.js>
// Ausgabe je Test eine Zeile "OK name" oder "FAIL name: Grund"; Exit 1 bei Fehlern.
"use strict";
const assert = require("assert");
const path = require("path");
const modul = require(path.resolve(process.argv[2]));

let t = 0;
const uhr = () => t;
const neu = (o) => modul.create(Object.assign({ now: uhr }, o || {}));
const tests = {};
const test = (n, f) => { tests[n] = f; };

test("sprache_voller_ablauf", () => {
  const m = neu(); t = 1000;
  const id = m.begin("sprache", 900); // Aufnahmeende bei 900, Runde beginnt bei 1000
  t = 1010; m.mark(id, "upload_start");
  t = 1210; m.mark(id, "stt_done"); m.sttMs(id, 180);
  t = 1215; m.route(id, "modell");
  t = 1800; m.mark(id, "ttft");
  t = 1810; assert.ok(m.hold(id)); assert.ok(m.mark(id, "tts_req"));
  t = 1850; m.mark(id, "tts_resp");
  t = 1900; m.mark(id, "play_start");
  t = 2000; m.finish(id, "ok");
  const r = m.lesen()[0];
  assert.strictEqual(r.offen, true); // noch offen: ein Satz läuft
  assert.strictEqual(r.ergebnis, null);
  t = 3000; m.release(id);
  const e = m.lesen()[0];
  assert.strictEqual(e.ergebnis, "ok"); assert.strictEqual(e.offen, false);
  assert.strictEqual(e.art, "sprache"); assert.strictEqual(e.route, "modell");
  assert.strictEqual(e.stt_ms, 180);
  assert.strictEqual(e.spannen.upload_stt, 200);
  assert.strictEqual(e.spannen.bis_route, 315);   // ab Aufnahmeende (900) bis Route (1215)
  assert.strictEqual(e.spannen.ttft, 585);
  assert.strictEqual(e.spannen.tts_antwort, 40);
  assert.strictEqual(e.spannen.ttfa, 1000);       // 1900 - 900
  assert.strictEqual(e.spannen.gesamt, 2100);     // 3000 - 900
});

test("fehlende_marken_bleiben_null", () => {
  const m = neu(); t = 0;
  const id = m.begin("sprache"); // ohne Aufnahmeende
  t = 50; m.finish(id, "leer");
  const e = m.lesen()[0];
  assert.strictEqual(e.marken.rec_end, null);
  for (const n of ["upload_start", "stt_done", "route", "ttft", "tts_req", "tts_resp", "play_start", "abort"]) assert.strictEqual(e.marken[n], null, n);
  assert.strictEqual(e.stt_ms, null);
  assert.strictEqual(e.spannen.ttfa, null); assert.strictEqual(e.spannen.ttft, null); assert.strictEqual(e.spannen.bis_route, null);
  assert.strictEqual(e.ergebnis, "leer");
});

test("keine_null_statt_fehlend", () => {
  const m = neu(); t = 0;
  const id = m.begin("text"); // Marke start liegt bei 0 und ist eine echte 0
  m.finish(id, "ok");
  const e = m.lesen()[0];
  assert.strictEqual(e.marken.start, 0);
  assert.strictEqual(e.marken.ttft, null); // nicht 0
  assert.strictEqual(e.spannen.ttfa, null);
});

test("text_runde_ohne_sprachausgabe", () => {
  const m = neu(); t = 100;
  const id = m.begin("text");
  t = 120; m.route(id, "modell");
  t = 700; m.mark(id, "ttft");
  t = 900; m.finish(id, "ok"); // nie ein Satz gehalten
  const e = m.lesen()[0];
  assert.strictEqual(e.art, "text"); assert.strictEqual(e.ergebnis, "ok");
  assert.strictEqual(e.marken.play_start, null); assert.strictEqual(e.spannen.ttfa, null);
  assert.strictEqual(e.spannen.bis_route, 20); assert.strictEqual(e.spannen.ttft, 580); assert.strictEqual(e.spannen.gesamt, 800);
});

test("erste_marke_gewinnt", () => {
  const m = neu(); t = 0; const id = m.begin("text");
  t = 10; assert.ok(m.mark(id, "ttft"));
  t = 99; assert.ok(!m.mark(id, "ttft"));
  assert.strictEqual(m.lesen()[0].marken.ttft, 10);
  t = 20; assert.ok(m.route(id, "modell")); assert.ok(!m.route(id, "direkt"));
  assert.strictEqual(m.lesen()[0].route, "modell");
});

test("direktbefehl", () => {
  const m = neu(); t = 0; const id = m.begin("sprache", 0);
  t = 5; m.mark(id, "upload_start"); t = 100; m.mark(id, "stt_done");
  assert.strictEqual(m.routeVon(id), null);
  t = 101; m.route(id, "direkt"); m.finish(id, "ok");
  const e = m.lesen()[0];
  assert.strictEqual(e.route, "direkt"); assert.strictEqual(e.ergebnis, "ok");
  assert.strictEqual(e.marken.ttft, null); assert.strictEqual(e.marken.tts_req, null);
});

test("abbruch_schliesst_sofort_und_ignoriert_spaetes", () => {
  const m = neu(); t = 0; const id = m.begin("sprache", 0);
  m.route(id, "modell"); m.hold(id);
  t = 500; m.abort(id);
  t = 900; m.mark(id, "ttft"); m.mark(id, "play_start"); m.finish(id, "ok"); m.release(id);
  const e = m.lesen()[0];
  assert.strictEqual(e.ergebnis, "abbruch"); assert.strictEqual(e.marken.abort, 500);
  assert.strictEqual(e.marken.ttft, null); assert.strictEqual(e.marken.play_start, null);
  assert.strictEqual(e.marken.end, null); assert.strictEqual(e.spannen.gesamt, null);
});

test("abortAll_laesst_ausgenommene_runde_offen", () => {
  const m = neu(); t = 0;
  const a = m.begin("text"), b = m.begin("text"), c = m.begin("text");
  m.abortAll(b);
  const l = m.lesen();
  assert.strictEqual(l[0].ergebnis, "abbruch"); assert.strictEqual(l[1].offen, true); assert.strictEqual(l[2].ergebnis, "abbruch");
  assert.ok(a && c);
});

test("fehler_runde", () => {
  const m = neu(); t = 0; const id = m.begin("text");
  m.hold(id); m.finish(id, "fehler"); // Fehler schließt auch mit offenem Satz sofort
  const e = m.lesen()[0];
  assert.strictEqual(e.ergebnis, "fehler"); assert.strictEqual(e.offen, false);
});

test("ueberlappung_alte_antwort_landet_nicht_in_neuer_runde", () => {
  const m = neu(); t = 0;
  const alt = m.begin("sprache", 0); m.route(alt, "modell");
  t = 100; m.abort(alt); // Nutzer unterbricht, sofort neue Runde
  const neu_ = m.begin("sprache", 100); m.route(neu_, "modell");
  t = 150; m.mark(alt, "ttft"); m.mark(alt, "tts_req"); m.mark(alt, "play_start"); m.sttMs(alt, 5); // verspätet, gehört zur alten Runde
  t = 400; m.mark(neu_, "ttft");
  const [a, n] = m.lesen();
  assert.strictEqual(a.marken.ttft, null); assert.strictEqual(a.marken.tts_req, null); assert.strictEqual(a.stt_ms, null);
  assert.strictEqual(n.marken.ttft, 300); // relativ zum Start der neuen Runde (100)
  assert.strictEqual(n.marken.tts_req, null); assert.strictEqual(n.marken.play_start, null);
});

test("zwei_offene_runden_getrennt", () => {
  const m = neu(); t = 0;
  const a = m.begin("text"), b = m.begin("text");
  m.hold(a); m.hold(b);
  t = 10; m.mark(a, "play_start"); t = 20; m.mark(b, "play_start");
  m.finish(a, "ok"); m.finish(b, "ok");
  t = 30; m.release(a);
  const [x, y] = m.lesen();
  assert.strictEqual(x.offen, false); assert.strictEqual(y.offen, true);
  assert.strictEqual(x.marken.play_start, 10); assert.strictEqual(y.marken.play_start, 20);
});

test("runde_schliesst_erst_wenn_alle_saetze_fertig", () => {
  const m = neu(); t = 0; const id = m.begin("text");
  m.hold(id); m.hold(id); m.finish(id, "ok");
  t = 10; m.release(id); assert.strictEqual(m.lesen()[0].offen, true);
  t = 20; m.release(id); assert.strictEqual(m.lesen()[0].offen, false); assert.strictEqual(m.lesen()[0].marken.end, 20);
  m.release(id); // doppeltes release schadet nicht
});

test("hoechstens_50_runden_aelteste_faellt_weg", () => {
  const m = neu(); t = 0; const ids = [];
  for (let i = 0; i < 60; i++) { ids.push(m.begin("text")); m.finish(ids[i], "ok"); }
  const l = m.lesen();
  assert.strictEqual(l.length, 50); assert.strictEqual(l[0].nr, 11); assert.strictEqual(l[49].nr, 60);
  assert.ok(!m.mark(ids[0], "ttft")); // Marke einer verworfenen Runde wird ignoriert, nichts crasht
  assert.strictEqual(modul.MAX_RUNDEN, 50);
});

test("lesen_liefert_kopie", () => {
  const m = neu(); t = 0; const id = m.begin("text"); m.route(id, "modell");
  const k = m.lesen(); k[0].route = "manipuliert"; k[0].marken.ttft = 123; k.length = 0;
  const e = m.lesen();
  assert.strictEqual(e.length, 1); assert.strictEqual(e[0].route, "modell"); assert.strictEqual(e[0].marken.ttft, null);
});

test("nur_zeiten_keine_inhalte", () => {
  const m = neu(); t = 0; const id = m.begin("sprache", 0);
  m.mark(id, "text_der_nicht_erlaubt_ist", 5); m.mark(id, "name", 5); m.route(id, "frei erfundene Route"); m.sttMs(id, "Hallo Welt"); m.sttMs(id, NaN); m.sttMs(id, -3);
  const e = m.lesen()[0];
  assert.deepStrictEqual(Object.keys(e).sort(), ["art", "ergebnis", "marken", "nr", "offen", "route", "spannen", "stt_ms"]);
  assert.strictEqual(e.route, null); assert.strictEqual(e.stt_ms, null);
  const alles = JSON.stringify(e);
  assert.ok(!/Hallo|erfunden|nicht_erlaubt/.test(alles));
  for (const v of Object.values(e.marken)) assert.ok(v === null || typeof v === "number");
  m.sttMs(id, 0); assert.strictEqual(m.lesen()[0].stt_ms, 0); // 0 ms vom Server ist ein echter Wert
});

test("unbekannte_runde_und_null_id_sind_harmlos", () => {
  const m = neu();
  assert.ok(!m.mark(null, "ttft")); assert.ok(!m.mark(undefined, "ttft")); assert.ok(!m.mark(999, "ttft"));
  assert.ok(!m.hold(null)); m.release(null); m.finish(null, "ok"); m.abort(7); m.abortAll();
  assert.strictEqual(m.lesen().length, 0);
});

test("leeren", () => {
  const m = neu(); m.begin("text"); m.leeren(); assert.strictEqual(m.lesen().length, 0);
});

test("echte_uhr_ohne_injektion", () => {
  const m = modul.create(); const id = m.begin("text"); m.mark(id, "ttft"); m.finish(id, "ok");
  const e = m.lesen()[0]; assert.ok(typeof e.marken.ttft === "number" && e.marken.ttft >= 0);
});

let fehler = 0;
for (const [n, f] of Object.entries(tests)) {
  try { f(); console.log("OK " + n); } catch (e) { fehler++; console.log("FAIL " + n + ": " + (e && e.message)); }
}
console.log(`${Object.keys(tests).length - fehler}/${Object.keys(tests).length}`);
process.exit(fehler ? 1 : 0);
