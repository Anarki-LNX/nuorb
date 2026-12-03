"""Orb im Admin-Panel (M21): Seite orb-panel.js, Fragment und CSS.

Die Logik läuft mit node (ohne Browser, ohne DOM). Ohne node werden diese Tests übersprungen, die Textprüfungen laufen
immer. Aussehen, Tastatur, Ton und Mikrofon im echten Browser prüft hier nichts."""
from __future__ import annotations

import re
import shutil
import subprocess
import unicodedata
import unittest

from _lade import APP, SRC

PAGES = APP / "pages"
LIVING = SRC / "admin/static/orb-living.js"
JS, HTML, CSS = PAGES / "orb-panel.js", PAGES / "parts/orb-panel.html", PAGES / "orb-panel.css"
NODE = shutil.which("node")

VORSPANN = r"""
const assert = require("assert"), O = require(process.argv[1]);
const Z = String.fromCodePoint;
const ruhe = async () => { for (let i = 0; i < 20; i++) await new Promise((r) => setImmediate(r)); };
// Gespräch mit Ersatz für Server und Anzeige. api[pfad] ist eine Funktion oder ein Wert.
function aufbau(api) {
  const x = { rufe: [], texte: [], karten: [], gesagt: [], zustand: null, uhr: 10000, senden: null, stroeme: [], still: 0 };
  const start = { run_id: "r1", ticket: "T1", session_id: "s1", session_ticket: "S1" };
  x.api = { "/api/orb/ask": start, "/api/orb/runs/r1/stop": { ok: true }, "/api/orb/runs/r1": { status: "running", output: null },
            "/api/orb/runs/r1/approval": { ok: true }, ...api };
  x.chat = O.createChat({
    api: async (pfad, body, opt) => { x.rufe.push([pfad, body, opt]); const a = x.api[pfad]; return typeof a === "function" ? a(body, opt) : a; },
    stream: (job, signal, handle) => new Promise((ok, bad) => {
      const s = { job, handle, ende: ok, bruch: bad, ab: false }; x.stroeme.push(s); x.senden = handle;
      signal.addEventListener("abort", () => { s.ab = true; bad(Object.assign(new Error("x"), { name: "AbortError" })); });
    }),
    message: (art, s) => { const e = [art, s]; x.texte.push(e); return { set: (t) => { e[1] = t; } }; },
    card: (c) => x.karten.push(c), say: (s) => x.gesagt.push(s), hush: () => { x.still++; },
    changed: (z) => { x.zustand = z; }, now: () => x.uhr, t: (k) => "<" + k + ">",
  });
  x.pfade = () => x.rufe.map((r) => r[0]);
  x.karte = () => x.karten[x.karten.length - 1];
  return x;
}
const fehler = (msg, f) => () => { throw Object.assign(new Error(msg), f); };
const karte = (id, extra) => ({ event: "approval.request", command: "rm x", panel: { request_id: id, execution_generation: 2, ticket: "K-" + id }, ...extra });
"""

# Kleiner Ersatz-DOM: genug, um mount() und page() wirklich laufen zu lassen. Kein Layout, kein Aussehen, kein Browser.
DOM = r"""
const fs = require("fs");
let aktiv = null;
class El {
  constructor(tag) { this.tag = tag; this.kinder = []; this.attr = {}; this.dataset = {}; this.hoerer = {}; this.parent = null; this.text = "";
    this.hidden = this.disabled = this.checked = this.open = false; this.value = ""; this.id = ""; this.className = "";
    this.scrollTop = this.scrollHeight = this.clientHeight = 0; }
  get children() { return this.kinder; }
  get firstElementChild() { return this.kinder[0]; }
  get textContent() { return this.text + this.kinder.map((k) => k.textContent).join(""); }
  set textContent(t) { this.kinder = []; this.text = String(t); }
  append(...x) { for (const k of x) { if (typeof k === "string") { const e = new El("#"); e.text = k; k2(this, e); } else k2(this, k); } }
  prepend(k) { k2(this, k); this.kinder.unshift(this.kinder.pop()); }
  replaceChildren(...x) { this.kinder = []; this.text = ""; this.append(...x); }
  replaceWith(k) { const l = this.parent.kinder; k.parent = this.parent; l[l.indexOf(this)] = k; }
  remove() { if (this.parent) this.parent.kinder = this.parent.kinder.filter((k) => k !== this); }
  contains(e) { for (; e; e = e.parent) if (e === this) return true; return false; }
  alle() { return [this, ...this.kinder.flatMap((k) => k.alle())]; }
  querySelectorAll(sel) { const k = { "[data-t]": "t", "[data-t-label]": "tLabel" }[sel]; return this.alle().filter((e) => k in e.dataset); }
  setAttribute(n, v) { this.attr[n] = String(v); }
  addEventListener(n, f) { (this.hoerer[n] = this.hoerer[n] || []).push(f); }
  feuer(n, ev) { ev = { isTrusted: true, preventDefault() {}, ...ev }; return Promise.all((this.hoerer[n] || []).map((f) => f(ev))); }
  focus() { aktiv = this; }
}
function k2(p, k) { k.remove(); k.parent = p; p.kinder.push(k); }
function parse(html) {
  const wurzel = new El("html"), leer = new Set(["input", "br"]);
  let cur = wurzel;
  for (const [, zu, tag, attr, text] of html.replace(/<!--[^]*?-->/g, "").matchAll(/<(\/?)([a-z0-9]+)([^>]*)>|([^<]+)/g)) {
    if (text !== undefined) { if (text.trim() && !cur.kinder.length) cur.text += text.trim(); continue; }
    if (zu) { cur = cur.parent; continue; }
    const e = new El(tag); cur.append(e);
    for (const [, n, v] of attr.matchAll(/([a-z-]+)(?:="([^"]*)")?/g)) {
      if (n === "id") e.id = v; else if (["hidden", "disabled", "open"].includes(n)) e[n] = true;
      else if (n.startsWith("data-")) e.dataset[n.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = v || ""; else e.attr[n] = v || "";
    }
    if (!leer.has(tag)) cur = e;
  }
  assert.equal(cur, wurzel, "Tags sind nicht richtig geschlossen");
  return wurzel;
}
function browser(lang, policy) {
  const w = { rufe: [], beob: [], frage: [], ja: true, bodys: {}, medien: 0 }, html = new El("html"), head = new El("head"), body = new El("body");
  const shell = new El("div"), raus = new El("button"); shell.id = "shell"; shell.dataset.auth = "out"; raus.id = "btnLogout";
  html.append(head, body); body.append(shell); shell.append(raus);
  const finde = (w2, id) => w2.alle().find((e) => e.id === id) || null;
  w.docHoerer = {};
  const doc = { head, body, hidden: false, get activeElement() { return aktiv; }, getElementById: (id) => finde(html, id),
                createElement: (t) => new El(t), adoptNode: (e) => e,
                addEventListener: (n, f) => { (w.docHoerer[n] = w.docHoerer[n] || []).push(f); } };
  w.antwort = { "/api/orb/status": { hermes: true, brain_ok: true, stt: true, tts: false, mode: "demo" }, "/api/projects": { projects: [] },
    "/api/tasks": { tasks: [] }, "/api/orb/ask": { run_id: "r1", ticket: "T1", session_id: "s", session_ticket: "S" },
    "/api/orb/runs/r1/approval": { ok: true }, "/api/orb/runs/r1/stop": { ok: true }, "/api/orb/cards": { jobs: [], notes: ["<b>Notiz</b>"] } };
  w.status = {}; w.schmal = { matches: false, addEventListener(n, f) { w.umbruch = f; } };
  const win = { document: doc, I18N: { lang, brand: "NuOrb" }, Orb: { wem: "Statusanzeige" }, isSecureContext: true,
    navigator: { mediaDevices: { getUserMedia: async () => { w.medien++; throw new Error("x"); } } }, MediaRecorder: class {},
    MutationObserver: class { constructor(f) { w.beob.push(f); } observe() {} }, AbortController, URL: { createObjectURL: () => "u", revokeObjectURL() {} },
    DOMParser: class { parseFromString(t) { const r = parse(t); return { getElementById: (id) => finde(r, id) }; } },
    Audio: class { pause() { w.pause = (w.pause || 0) + 1; } async play() { this.onended(); } }, crypto: { randomUUID: () => "uuid" },
    matchMedia: (q) => (q.includes("max-width") ? w.schmal : { matches: true, addEventListener() {} }), cancelAnimationFrame() {}, requestAnimationFrame: () => 1,
    performance, confirm: (t) => { w.frage.push(t); return w.ja; }, addEventListener() {},
    fetch: async (pfad, init) => {
      w.rufe.push([pfad, init]);
      if (pfad.endsWith("orb-panel.html")) return { ok: true, text: async () => fs.readFileSync(process.argv[2], "utf8") };
      if (pfad.endsWith("/events")) return { ok: true, status: 200, body: { getReader: () => ({ read: () => new Promise((r, bad) => {
        w.sende = (e) => r({ done: false, value: new TextEncoder().encode("data: " + JSON.stringify(e) + "\n\n") });
        init.signal.addEventListener("abort", () => bad(Object.assign(new Error("x"), { name: "AbortError" }))); }) }) } };
      const st = w.status[pfad] || 200;
      return { ok: st < 400, status: st, json: async () => w.antwort[pfad], blob: async () => ({}), headers: { get: () => policy } };
    } };
  // Orb: Zeichnen ersetzt, Sprachanalyse und Abspieluhr sind die echten aus orb-living.js
  const L = require(process.argv[3]);
  w.orbs = [];
  win.NuOrbLiving = { ...L, create: (canvas, opt) => {
    const o = { canvas, opt, states: [], lauf: [], weg: 0, set: (x) => o.states.push(x.state), run: (x) => o.lauf.push(x), destroy: () => o.weg++ };
    w.orbs.push(o); return o;
  } };
  w.win = win; w.$ = (id) => finde(html, id); w.shell = shell; w.raus = raus; w.head = head; w.body = body;
  w.auth = async (a) => { shell.dataset.auth = a; w.beob.forEach((f) => f()); await ruhe(); };
  w.sag = async (e) => { w.sende(e); await ruhe(); };
  return w;
}
"""


@unittest.skipUnless(NODE, "node nicht installiert: Logiktests von orb-panel.js laufen nur mit node")
class Ablauf(unittest.TestCase):
    """mount() und page() im Ersatz-DOM (siehe DOM). Das echte Verhalten im Browser bleibt ungeprüft."""

    def node(self, skript: str) -> None:
        code = VORSPANN + DOM + "(async () => {\n" + skript + \
            "\nconsole.log('fertig'); process.exit(0);\n})().catch((e) => { console.error(e); process.exit(1); });"
        p = subprocess.run([str(NODE), "-e", code, str(JS), str(HTML), str(LIVING)], capture_output=True, text=True, timeout=60)
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "fertig"), p.stdout + p.stderr)

    def test_anmeldung_gespraech_freigabe_abmelden(self):
        self.node(r"""
const w = browser("de", "microphone=(), camera=()"), $ = w.$;
O.mount(w.win); await ruhe();
assert.deepEqual([w.rufe, $("opRoot")], [[], null]);            // vor der Anmeldung gar nichts
await w.auth("in"); await w.auth("in");
assert.equal(w.rufe.length, 1);
assert.deepEqual([w.body.children[0].id, $("opPanel").hidden, $("opToggle").attr["aria-label"]], ["opRoot", true, "Orb öffnen"]);
assert.ok(w.body.textContent.includes("Nachricht an NuOrb") && !w.body.textContent.includes("{brand}"));

await $("opToggle").feuer("click"); await ruhe();
assert.deepEqual([$("opPanel").hidden, $("opToggle").attr["aria-expanded"], aktiv.id], [false, "true", "opText"]);
// Orb: genau einer, auf dem eigenen Canvas. window.Orb gehört weiter der Statusanzeige.
const orb = w.orbs[0], gesetzt = orb.states;
assert.deepEqual([w.orbs.length, orb.canvas === $("opCanvas"), w.win.Orb.wem, orb.opt.level()], [1, true, "Statusanzeige", 0]);
assert.equal($("opRoot").dataset.orb, "css"); orb.opt.drawn(true); assert.equal($("opRoot").dataset.orb, "canvas");
orb.opt.drawn(false); assert.equal($("opRoot").dataset.orb, "css");               // ohne Grafik bleibt der CSS-Orb
// Mikrofon: das Panel sperrt es, also aus, auch wenn der Browser es könnte. Auch ein Klick öffnet nichts.
assert.deepEqual([$("opMic").disabled, $("opMicNote").hidden, $("opStop").disabled, $("opStop").hidden, $("opMic").hidden], [true, false, true, true, true]);
assert.ok($("opMicNote").textContent.includes("sperrt das Mikrofon"));
assert.ok($("opStatus").textContent.includes("Sprachmodell: bereit") && $("opStatus").textContent.includes("Vorlesen: aus"));
assert.equal(w.medien, 0);

$("opText").value = "Hallo <img src=x>";
await $("opText").feuer("keydown", { key: "Enter", isComposing: true });     // Eingabehilfe: noch nicht senden
await $("opText").feuer("keydown", { key: "Enter", shiftKey: true });
assert.equal($("opText").value, "Hallo <img src=x>");
await $("opText").feuer("keydown", { key: "Enter" }); await ruhe();
assert.deepEqual([$("opText").value, $("opSend").disabled, $("opStop").disabled, $("opState").textContent], ["", true, false, "Denkt nach"]);
assert.equal(gesetzt.at(-1), "thinking");
const ask = w.rufe.find((r) => r[0] === "/api/orb/ask")[1];
assert.deepEqual([ask.method, ask.headers["X-NuOrb"], ask.redirect, ask.credentials], ["POST", "1", "error", "same-origin"]);
assert.equal(w.rufe.find((r) => r[0].endsWith("/events"))[1].headers["X-NuOrb-Ticket"], "T1");
await w.sag({ event: "message.delta", delta: "<b>fett</b>" });
assert.ok($("opLog").textContent.includes("DuHallo <img src=x>") && $("opLog").textContent.includes("NuOrb<b>fett</b>"));
assert.ok(!$("opLog").alle().some((e) => ["b", "img"].includes(e.tag)));

// Freigabe: alle Felder, Fokus bleibt beim Schreiben, nur ein echter Klick zählt
aktiv = $("opText");
await w.sag({ event: "approval.request", command: "x".repeat(9000), reason: "r", panel: { request_id: "q", execution_generation: 1, ticket: "K" } });
assert.deepEqual([$("opCard").hidden, $("opRoot").dataset.alert, aktiv.id, $("opFacts").textContent],
                 [false, "true", "opText", "command" + "x".repeat(9000) + "reasonr"]);
assert.equal($("opState").textContent, "Wartet auf deine Freigabe");
const frei = () => w.rufe.filter((r) => r[0].endsWith("/approval")).length;
await $("opOnce").feuer("click", { isTrusted: false }); await $("opOnce").feuer("click");   // unecht, dann zu früh
assert.equal(frei(), 0);
await new Promise((r) => setTimeout(r, O.CARD_MS + 30));
await $("opOnce").feuer("click", { isTrusted: false });
assert.equal(frei(), 0);
await $("opOnce").feuer("click"); await ruhe();
assert.deepEqual([frei(), $("opCard").hidden, $("opFacts").textContent], [1, true, ""]);
// ohne Beleg: anzeigen, aber ohne Knöpfe. Fokus auf die Karte, nie auf „Einmal erlauben“.
aktiv = $("opClose");
await w.sag({ event: "approval.request", command: "y", panel: null });
assert.deepEqual([$("opOnce").hidden, $("opDeny").hidden, aktiv.id], [true, true, "opCard"]);

// Zuklappen lässt den Lauf weiterlaufen, Stopp beendet ihn
await $("opPanel").feuer("keydown", { key: "Escape" });
assert.deepEqual([$("opPanel").hidden, aktiv.id, $("opToggle").attr["aria-label"]], [true, "opToggle", "Orb öffnen. Freigabe nötig"]);
assert.equal(w.rufe.filter((r) => r[0].endsWith("/stop")).length, 0);
await $("opToggle").feuer("click"); await ruhe();
assert.equal(aktiv.id, "opCard");
await $("opStop").feuer("click"); await ruhe();
assert.deepEqual([$("opStop").disabled, $("opCard").hidden, $("opSend").disabled], [true, true, false]);

// Abmelden: erst Stopp, dann ist alles weg
$("opText").value = "Entwurf"; await $("opForm").feuer("submit"); await ruhe();
const vorher = w.rufe.filter((r) => r[0].endsWith("/stop")).length;
await w.raus.feuer("click"); await ruhe();
assert.equal(w.rufe.filter((r) => r[0].endsWith("/stop")).length, vorher + 1);
$("opMore").open = true; await $("opMore").feuer("toggle"); await ruhe();
assert.ok($("opNotes").textContent.includes("<b>Notiz</b>"));
$("opText").value = "privat";
await w.auth("out");
assert.deepEqual([$("opRoot").hidden, $("opPanel").hidden, $("opLog").textContent, $("opNotes").textContent, $("opText").value],
                 [true, true, "", "", ""]);
const n = w.rufe.length;
await w.auth("in");
assert.deepEqual([$("opRoot").hidden, w.rufe.length], [false, n]);          // wieder da, leer, nichts neu geladen
// Der Orb ist nach dem Abmelden abgebaut. Beim nächsten Öffnen entsteht genau ein neuer auf einem frischen Canvas.
assert.deepEqual([orb.weg, w.orbs.length, $("opRoot").dataset.view], [1, 1, "calm"]);
await $("opToggle").feuer("click"); await ruhe();
assert.deepEqual([w.orbs.length, w.orbs[1].canvas === $("opCanvas"), w.orbs[1].canvas !== orb.canvas, w.orbs[1].weg], [2, true, true, 0]);
""")

    def test_aufgaben_nur_ueber_die_vorhandenen_routen(self):
        self.node(r"""
const w = browser("en", "microphone=(self)"), $ = w.$, P = "p_0123456789abcdef";
w.antwort["/api/tasks"] = { labels: { running: "Läuft" }, task: { title: "Neu" }, tasks: [
  { id: "t_1", title: "Eins", state: "running", project: P, updated_at: 2 }, { id: "t_2", title: "Fertig", state: "completed" },
  { id: "t_3", title: "Zwei <i>", state: "waiting_for_approval", project: "../x", updated_at: 1 }, { id: "t_4", locked: "kaputt" }] };
O.mount(w.win); await w.auth("in");
await $("opToggle").feuer("click"); await ruhe();
assert.deepEqual([$("opMic").disabled, $("opMicNote").hidden], [false, true]);   // nur wenn das Panel es erlaubt
await $("opMic").feuer("click", { isTrusted: false }); assert.equal(w.medien, 0);
await $("opMic").feuer("click"); await ruhe(); assert.equal(w.medien, 1);
assert.ok($("opLog").textContent.includes("No access to the microphone."));
const li = $("opTasks").children;
assert.deepEqual(li.map((x) => x.children[0].textContent), ["Eins", "Zwei <i>", "t_4"]);
assert.deepEqual(li.map((x) => x.children[2].href), ["#coding/t_1", "#coding/t_3", "#coding/t_4"]);
assert.ok(li[0].textContent.includes("Running") && li[1].textContent.includes("Review approval in Tasks"));
assert.ok(!w.body.alle().some((e) => e.tag === "i" && e.textContent));
const knoepfe = $("opTasks").alle().filter((e) => e.tag === "button");
assert.deepEqual(knoepfe.map((b) => b.textContent), ["Cancel", "Cancel"]);       // keine Freigabe, keine gesperrte Aufgabe
const posts = () => w.rufe.filter((r) => r[1].method === "POST").map((r) => [r[0], JSON.parse(r[1].body)]);
w.ja = false; await knoepfe[0].feuer("click"); assert.deepEqual(posts(), []);     // ohne Ja nichts
w.ja = true; w.antwort["/api/tasks/t_1/cancel"] = {}; await knoepfe[0].feuer("click");
assert.deepEqual(posts(), [["/api/tasks/t_1/cancel", { idempotency_key: "uuid" }]]);
w.status["/api/orb/ask"] = 503; w.antwort["/api/orb/ask"] = { detail: "No brain", code: "no_brain" };
$("opText").value = "Hi"; await $("opForm").feuer("submit"); await ruhe();
assert.ok($("opLog").textContent.endsWith("ErrorNo brain"));
assert.deepEqual([$("opSend").disabled, $("opState").textContent], [false, "Error"]);
""")

    def test_art_waehlt_nur_der_mensch(self):
        """T13: Gespräch, allgemeine Aufgabe und Projektaufgabe sind ausdrücklich gewählt. Die offene Seite zählt nie."""
        self.node(r"""
const w = browser("de", "microphone=(self)"), $ = w.$, P = "p_0123456789abcdef", Q = "p_00000000000000aa";
const sand = (id, name, extra) => ({ id, name, kind: "sandbox", ...extra });
w.win.NuAdmin = { current: () => { throw new Error("die Seite darf nicht zählen"); }, sub: () => { throw new Error("die Seite darf nicht zählen"); } };
w.antwort["/api/projects"] = { projects: [sand(P, "Web"), sand(Q, "Zweites"), sand("p_00000000000000bb", "Alt", { archived: true }),
  { id: "p_00000000000000cc", name: "Lokal", kind: "local" }, { id: "p_00000000000000dd", name: "Fern", kind: "remote" }, sand("../x", "Böse")] };
w.antwort["/api/tasks"] = { tasks: [], task: { title: "Neu" } };
const posts = (pfad) => w.rufe.filter((r) => r[1].method === "POST" && r[0] === pfad).map((r) => JSON.parse(r[1].body));
const gewaehlt = () => ["opKindChat", "opKindGeneral", "opKindCoding"].filter((id) => $(id).checked);
const waehle = async (id) => { await $(id).feuer("change"); await ruhe(); };
const enter = async (t) => { $("opText").value = t; await $("opText").feuer("keydown", { key: "Enter" }); await ruhe(); };
O.mount(w.win); await w.auth("in"); await $("opToggle").feuer("click"); await ruhe();
assert.ok(!$("opTask"), "es gibt nur einen Hauptknopf");
// Vorgabe ist das Gespräch, es entsteht keine Aufgabe
assert.deepEqual([gewaehlt(), $("opSend").textContent, $("opProjectRow").hidden, $("opMic").disabled], [["opKindChat"], "Senden", true, false]);
await enter("Hallo");
assert.deepEqual([posts("/api/orb/ask").length, posts("/api/tasks").length], [1, 0]);
await $("opStop").feuer("click"); await ruhe();
// Allgemeine Aufgabe: ausdrücklich general und nie mit Projekt. Sprechen schreibt dann nur ins Eingabefeld (Auftrag 010).
await waehle("opKindGeneral");
assert.deepEqual([gewaehlt(), $("opSend").textContent, $("opProjectRow").hidden, $("opMic").disabled, $("opFollowRow").hidden],
                 [["opKindGeneral"], "Aufgabe starten", true, false, true]);
w.ja = false; await enter("Räum auf");
assert.deepEqual([posts("/api/tasks"), $("opText").value], [[], "Räum auf"]);     // ohne Ja nichts
assert.ok(w.frage.at(-1).includes("kein Coding")); w.ja = true;
await enter("Räum auf");
assert.deepEqual(posts("/api/tasks"), [{ title: "Räum auf", prompt: "Räum auf", idempotency_key: "uuid", kind: "general" }]);
assert.deepEqual([posts("/api/orb/ask").length, gewaehlt()], [1, ["opKindGeneral"]]);   // kein Gespräch, die Wahl bleibt
// Projektaufgabe: ohne Auswahl gesperrt, nur passende Projekte, nichts vorausgewählt
await waehle("opKindCoding");
assert.deepEqual([$("opProjectRow").hidden, $("opProject").children.map((o) => [o.value, o.textContent])],
  [false, [["", "Projekt wählen …"], [P, "Web"], [Q, "Zweites"]]]);
assert.deepEqual([$("opProject").value, $("opSend").disabled, $("opSend").textContent], ["", true, "Projektaufgabe starten"]);
assert.ok($("opProjectNote").textContent.includes("Wähle zuerst ein Projekt"));
const fragen = w.frage.length;
await enter("Bau es"); await $("opForm").feuer("submit"); await ruhe();
assert.deepEqual([posts("/api/tasks").length, posts("/api/orb/ask").length, w.frage.length, $("opText").value], [1, 1, fragen, "Bau es"]);
$("opProject").value = Q; await $("opProject").feuer("change");
assert.deepEqual([$("opSend").disabled, $("opProjectNote").textContent], [false, ""]);
await enter("Bau es");
assert.ok(w.frage.at(-1).includes("Projektaufgabe im Projekt: Zweites"));
assert.deepEqual(posts("/api/tasks")[1], { title: "Bau es", prompt: "Bau es", idempotency_key: "uuid", kind: "coding", project: Q });
// Das gewählte Projekt gibt es nicht mehr: kein Start, kein anderes Projekt, kein anderer Weg
w.antwort["/api/projects"] = { projects: [sand(P, "Web")] };
await enter("Noch eins");
assert.deepEqual([posts("/api/tasks").length, posts("/api/orb/ask").length, $("opProject").value, $("opSend").disabled, $("opText").value], [2, 1, "", true, "Noch eins"]);
assert.ok($("opLog").textContent.includes("nicht mehr verfügbar"));
// Keine Projekte und eine nicht ladbare Liste: gesperrt und erklärt
w.antwort["/api/projects"] = { projects: [] }; await waehle("opKindCoding");
assert.ok($("opProjectNote").textContent.includes("noch kein Sandbox-Projekt") && $("opSend").disabled);
w.status["/api/projects"] = 503; await waehle("opKindCoding");
assert.ok($("opProjectNote").textContent.includes("nicht laden") && $("opSend").disabled);
delete w.status["/api/projects"]; w.antwort["/api/projects"] = { projects: [sand(P, "Web"), sand(Q, "Zweites")] };
// Knöpfe des Panels wählen Art und Projekt sichtbar. Ohne Angabe oder mit unbekannter Art bleibt die Wahl.
w.win.NuOrb.open({ kind: "coding", project: P }); await ruhe();
assert.deepEqual([gewaehlt(), $("opProject").value, $("opSend").disabled], [["opKindCoding"], P, false]);
w.win.NuOrb.open(); w.win.NuOrb.open({ kind: "shell" }); await ruhe();
assert.deepEqual([gewaehlt(), $("opProject").value], [["opKindCoding"], P]);
w.win.NuOrb.open({ kind: "coding", project: "p_ffffffffffffffff" }); await ruhe();
assert.deepEqual([$("opProject").value, $("opSend").disabled], ["", true], "unbekanntes Projekt wird nie ersetzt");
// Doppelt ausgelöst: nur ein Start, auch wenn eine Abfrage dazwischen neu zeichnet
await waehle("opKindGeneral"); $("opText").value = "Einmal";
const n = posts("/api/tasks").length, doppelt = [$("opForm").feuer("submit"), $("opForm").feuer("submit")];
w.beob.forEach((f) => f()); await Promise.all(doppelt); await ruhe();
assert.equal(posts("/api/tasks").length, n + 1);
// Nach dem Abmelden beginnt alles wieder mit dem Gespräch, und öffnen geht nicht
await w.auth("out"); w.win.NuOrb.open({ kind: "coding", project: P, size: "max" }); await ruhe();
assert.deepEqual([gewaehlt(), $("opPanel").hidden, $("opProject").children.length], [["opKindChat"], true, 0]);
""")

    def test_drei_groessen_und_der_verlauf_bleibt(self):
        self.node(r"""
const w = browser("de", "microphone=()"), $ = w.$, lauf = [];
const slot = new El("div"); slot.id = "orbSlot"; w.shell.append(slot);
w.win.Orb = { run: (x) => lauf.push(x) };
O.mount(w.win); await w.auth("in");
assert.equal($("opToggle").parent, slot, "der Einstieg sitzt in der Kopfzeile");
const lage = () => [$("opPanel").hidden, $("opRoot").dataset.size, w.shell.dataset.dock, !!w.shell.inert, lauf.at(-1)];
assert.deepEqual(lage(), [true, "compact", "compact", false, true]);
await $("opToggle").feuer("click"); await ruhe();
assert.deepEqual([...lage(), $("opSize").textContent], [false, "docked", "docked", false, true, "Groß"]);
// Eigener Orb: er zeichnet nur, solange das Panel offen ist. Es bleibt bei jedem Wechsel derselbe.
const eigen = w.orbs[0].lauf;
$("opText").value = "Frage"; await $("opForm").feuer("submit"); await ruhe();
await w.sag({ event: "message.delta", delta: "Ant" });
$("opText").value = "Entwurf"; await $("opKindGeneral").feuer("change");
const knoten = $("opLog").children[0];
const bleibt = () => assert.deepEqual([$("opLog").children[0] === knoten, $("opLog").textContent.includes("Frage"), $("opText").value, $("opKindGeneral").checked], [true, true, "Entwurf", true]);
await $("opSize").feuer("click");
assert.deepEqual([...lage(), $("opSize").textContent], [false, "max", "max", true, false, "Andocken"]); bleibt();
await w.sag({ event: "message.delta", delta: "wort" }); assert.ok($("opLog").textContent.includes("Antwort"), "der Lauf geht weiter");
await $("opPanel").feuer("keydown", { key: "Escape" });                      // eine Stufe kleiner
assert.deepEqual(lage(), [false, "docked", "docked", false, true]); bleibt(); assert.deepEqual([eigen.at(-1), w.orbs.length], [true, 1]);
await $("opPanel").feuer("keydown", { key: "Escape" });
assert.deepEqual([...lage(), eigen.at(-1), aktiv.id], [true, "compact", "compact", false, true, false, "opToggle"]); bleibt();
assert.equal(w.rufe.filter((r) => r[0].endsWith("/stop")).length, 0);
w.win.NuOrb.open({ size: "max" }); await ruhe(); assert.equal($("opRoot").dataset.size, "max"); bleibt();
await $("opClose").feuer("click"); assert.deepEqual(lage(), [true, "compact", "compact", false, true]);
// Fenster wird schmal, während angedockt ist: ganzes Fenster statt verdecktem Inhalt, danach wieder angedockt
await $("opToggle").feuer("click"); w.schmal.matches = true; w.umbruch();
assert.deepEqual([...lage(), $("opSize").hidden], [false, "max", "max", true, false, true]); bleibt();
w.schmal.matches = false; w.umbruch();
assert.deepEqual([...lage(), $("opSize").hidden], [false, "docked", "docked", false, true, false]); bleibt();
// Abmelden in der großen Ansicht: die Anmeldung muss wieder bedienbar sein
await $("opSize").feuer("click"); await w.auth("out");
assert.deepEqual([...lage(), $("opLog").textContent, $("opText").value], [true, "compact", "compact", false, true, "", ""]);
""")


    def test_orb_folgt_der_abgespielten_sprache(self):
        """Echte Auswertung und echte Abspieluhr, nur Player und Zeichnen sind ersetzt."""
        self.node(r"""
const w = browser("de", "microphone=()"), $ = w.$, spieler = [];
// WAV, 16 Bit: 0,5 s Stille, 0,5 s Ton, 0,5 s Stille
const rate = 16000, n = rate * 1.5, wav = Buffer.alloc(44 + n * 2);
wav.write("RIFF", 0); wav.writeUInt32LE(36 + n * 2, 4); wav.write("WAVEfmt ", 8); wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20); wav.writeUInt16LE(1, 22);
wav.writeUInt32LE(rate, 24); wav.writeUInt32LE(rate * 2, 28); wav.writeUInt16LE(2, 32); wav.writeUInt16LE(16, 34); wav.write("data", 36); wav.writeUInt32LE(n * 2, 40);
for (let i = rate / 2; i < rate; i++) wav.writeInt16LE(Math.round(9000 * Math.sin(i * 2 * Math.PI * 180 / rate) + 6000 * Math.sin(i * 2 * Math.PI * 900 / rate)), 44 + i * 2);
let datei = { size: wav.length, arrayBuffer: async () => wav.buffer.slice(wav.byteOffset, wav.byteOffset + wav.length) }, frei = 0, nr = 0;
w.win.URL = { createObjectURL: () => "u" + ++nr, revokeObjectURL: () => frei++ };
w.win.Audio = class { constructor() { this.paused = true; this.ended = false; this.currentTime = 0; this.volume = 1; this.playbackRate = 1; spieler.push(this); }
  pause() { this.paused = true; } async play() { this.paused = this.ended = false; this.currentTime = 0; } };
const altesFetch = w.win.fetch;
w.win.fetch = async (pfad, init) => (pfad === "/api/orb/tts" ? { ok: true, status: 200, blob: async () => datei } : altesFetch(pfad, init));
O.mount(w.win); await w.auth("in"); await $("opToggle").feuer("click"); await ruhe();
const orb = w.orbs[0], a = spieler[0], hoere = orb.opt.voice;
const ende = async () => { a.ended = true; a.paused = true; a.onended(); await ruhe(); };
assert.deepEqual([spieler.length, hoere()], [1, null], "ohne Wiedergabe bewegt nichts den Orb");
$("opRead").checked = true;
const frage = async () => { $("opText").value = "Hallo"; await $("opForm").feuer("submit"); await ruhe(); await w.sag({ event: "run.completed", output: "Antwort" }); };
await frage();
assert.deepEqual([a.src, a.paused, orb.states.at(-1), $("opState").textContent, $("opStop").hidden], ["u1", false, "speaking", "Spricht", false]);
a.currentTime = 0.25; assert.ok(hoere().level < 0.02, "Stille am Anfang bleibt still");
a.currentTime = 0.75; const laut = hoere(); assert.ok(laut.level > 0.5 && laut.low > 0.3 && laut.mid > 0.2 && laut.high < 0.2, JSON.stringify(laut));
a.volume = 0.5; assert.ok(Math.abs(hoere().level - laut.level / 2) < 0.06); a.volume = 1;
a.muted = true; assert.equal(hoere().level, 0); a.muted = false;
a.paused = true; assert.equal(hoere().level, 0, "Pause"); a.paused = false;
a.currentTime = 1.4; assert.ok(hoere().level < 0.05, "Stille am Ende");
await ende();
assert.deepEqual([hoere(), orb.states.at(-1), frei, $("opStop").hidden], [null, "idle", 1, true]);
// Stopp mitten im Satz: Ton und Bewegung enden sofort
await frage(); a.currentTime = 0.75; assert.ok(hoere().level > 0.5);
await $("opStop").feuer("click"); await ruhe();
assert.deepEqual([a.paused, hoere(), orb.states.at(-1), frei], [true, null, "idle", 2]);
// Ist die Datei nicht auswertbar, kaputt oder zu groß, wird trotzdem vorgelesen. Der Orb bleibt dann ruhig.
for (const x of [{ size: 9, arrayBuffer: async () => new Uint8Array([1, 2, 3]).buffer }, { size: 9, arrayBuffer: async () => { throw new Error("x"); } },
                 { size: 5e6, arrayBuffer: () => { throw new Error("darf nicht gelesen werden"); } }, {}]) {
  datei = x; await frage();
  assert.deepEqual([a.paused, a.src, orb.states.at(-1), hoere()], [false, "u" + nr, "speaking", null]);
  await ende();
}
assert.ok(!$("opLog").textContent.includes("lässt sich nicht abspielen"));
delete w.win.NuOrbLiving.parseWav; await frage(); assert.equal(a.paused, false); await ende();
assert.equal(frei, nr, "jede Adresse wird wieder freigegeben");
""")

    def test_sprachgespraech(self):
        """Auftrag 010: Ersatz für Mikrofon, Aufnahme und Lautsprecher, echte Pegelerkennung mit echter Zeit."""
        self.node(r"""
const w = browser("de", "microphone=(self), camera=()"), $ = w.$, spuren = [], rek = [], spieler = [];
const schlaf = (ms) => new Promise((r) => setTimeout(r, ms));
let pegel = 0, fehler = null;
w.win.navigator.mediaDevices.getUserMedia = async (c) => {
  w.medien++; w.wunsch = c;
  if (fehler) { const e = new Error("x"); e.name = fehler; throw e; }
  const t = { stopped: false, stop() { this.stopped = true; } }; spuren.push(t); return { getTracks: () => [t] };
};
w.win.MediaRecorder = class { static isTypeSupported(x) { return x === "audio/webm;codecs=opus"; }
  constructor(s, o) { this.state = "inactive"; this.mimeType = o.mimeType; rek.push(this); }
  start() { this.state = "recording"; } stop() { this.state = "inactive"; this.ondataavailable({ data: { size: 5 } }); this.onstop(); } };
w.win.AudioContext = class { createAnalyser() { return { getByteTimeDomainData(b) { const a = Math.round(pegel * 128 / 4.5); for (let i = 0; i < b.length; i++) b[i] = 128 + (i % 2 ? a : -a); } }; }
  createMediaStreamSource() { return { connect() {} }; } close() { w.acZu = (w.acZu || 0) + 1; return Promise.resolve(); } };
w.win.Blob = class { constructor(c, o) { this.size = 5; this.type = o.type; } };
w.win.Audio = class { constructor() { this.paused = true; spieler.push(this); } pause() { this.paused = true; } async play() { this.paused = false; } };
w.antwort["/api/orb/stt"] = { text: "Wie spät ist es?" };
const posts = (pfad) => w.rufe.filter((r) => r[1].method === "POST" && r[0] === pfad);
const offen = () => spuren.filter((t) => !t.stopped).length;
O.mount(w.win); await w.auth("in"); await $("opToggle").feuer("click"); await ruhe();
const orb = w.orbs[0], a = spieler[0];
// bereit: Knopf da, Mikrofon zu, Weiterhören aus
assert.deepEqual([$("opMic").hidden, $("opMic").disabled, $("opRec").hidden, $("opFollowRow").hidden, $("opFollow").checked, w.medien],
                 [false, false, true, false, false, 0]);
// nur ein echter Klick öffnet das Mikrofon
await $("opMic").feuer("click", { isTrusted: false }); await ruhe(); assert.equal(w.medien, 0);
await $("opMic").feuer("click"); await ruhe();
assert.deepEqual([w.medien, offen(), $("opRec").hidden, $("opState").textContent, orb.states.at(-1), $("opMic").textContent],
                 [1, 1, false, "Hört zu", "listening", "Fertig, senden"]);
assert.ok(w.wunsch.audio.echoCancellation, "Echounterdrückung gegen die eigene Stimme");
assert.ok(["opKindChat", "opKindGeneral", "opKindCoding"].every((id) => $(id).disabled), "beim Zuhören bleibt die Art stehen");
pegel = 0.5; assert.ok(orb.opt.level() > 0.4, "der Orb folgt dem echten Pegel");
// sprechen, dann still: die Aufnahme endet von selbst, das Mikrofon geht zu
await schlaf(450); pegel = 0.01; await schlaf(1500); await ruhe();
assert.deepEqual([offen(), $("opRec").hidden, w.acZu, posts("/api/orb/stt").length], [0, true, 1, 1]);
const st = posts("/api/orb/stt")[0][1];
assert.deepEqual([st.headers["Content-Type"], st.headers["X-NuOrb"], st.credentials, st.redirect], ["audio/webm;codecs=opus", "1", "same-origin", "error"]);
assert.deepEqual(posts("/api/orb/ask").map((r) => JSON.parse(r[1].body).text), ["Wie spät ist es?"]);
assert.ok($("opLog").textContent.includes("DuWie spät ist es?"));
// während des Laufs kein Mikrofon, auch nicht für eine Freigabe
assert.equal($("opMic").disabled, true);
await w.sag(karte("q1")); assert.deepEqual([$("opCard").hidden, $("opMic").disabled], [false, true]);
await w.sag({ event: "approval.responded", request_id: "q1" });
// Antwort: gesprochene Frage, gesprochene Antwort, auch ohne „Antworten vorlesen“
await w.sag({ event: "run.completed", output: "Es ist zwölf." }); await ruhe();
assert.deepEqual([$("opRead").checked, a.paused, $("opState").textContent, posts("/api/orb/tts").length], [false, false, "Spricht", 1]);
a.onended(); await ruhe(); await schlaf(900);
assert.deepEqual([w.medien, $("opState").textContent], [1, "Bereit"], "ohne „weiter zuhören“ endet das Gespräch nach der Antwort");

// Weiter zuhören: erst nach dem Ende des Vorlesens, nie während
$("opFollow").checked = true;
await $("opMic").feuer("click"); await ruhe(); assert.equal(w.medien, 2);
await $("opMic").feuer("click"); await ruhe();                    // „Fertig, senden“
assert.deepEqual([offen(), posts("/api/orb/ask").length], [0, 2]);
await w.sag({ event: "run.completed", output: "Gern." }); await ruhe();
await schlaf(900); assert.equal(w.medien, 2, "solange vorgelesen wird, hört NuOrb nicht zu");
a.onended(); await ruhe(); assert.equal(w.medien, 2);
await schlaf(O.FOLLOW_MS + 200); await ruhe();
assert.deepEqual([w.medien, offen(), $("opRec").hidden], [3, 1, false], "danach hört NuOrb von selbst weiter zu");
// Escape: Mikrofon zu, Sprachsitzung vorbei, Panel bleibt offen
await $("opPanel").feuer("keydown", { key: "Escape" }); await ruhe();
assert.deepEqual([offen(), $("opRec").hidden, $("opPanel").hidden], [0, true, false]);
assert.equal(posts("/api/orb/stt").length, 2, "verworfen heißt: nichts gesendet");
w.antwort["/api/orb/ask"] = { run_id: "r1", ticket: "T1", session_id: "s", session_ticket: "S" };

// Wiederholte Runden: jede Runde öffnet und schließt das Mikrofon genau einmal
for (let i = 0; i < 3; i++) {
  await $("opMic").feuer("click"); await ruhe(); await $("opMic").feuer("click"); await ruhe();
  await w.sag({ event: "run.completed", output: "Runde " + i }); await ruhe(); a.onended(); await ruhe();
  await schlaf(O.FOLLOW_MS + 150); await ruhe();
  assert.equal(offen(), 1, "Runde " + i);
  await $("opMicCancel").feuer("click"); await ruhe();
  assert.equal(offen(), 0);
}
// Verdeckte Seite schließt das Mikrofon
await $("opMic").feuer("click"); await ruhe(); assert.equal(offen(), 1);
w.win.document.hidden = true; w.docHoerer.visibilitychange.forEach((f) => f()); await ruhe();
assert.deepEqual([offen(), $("opRec").hidden], [0, true]); w.win.document.hidden = false;
// Schließen des Panels schließt das Mikrofon
await $("opMic").feuer("click"); await ruhe(); assert.equal(offen(), 1);
await $("opClose").feuer("click"); await ruhe();
assert.deepEqual([offen(), $("opPanel").hidden], [0, true]);
await $("opToggle").feuer("click"); await ruhe();
// Stopp beendet Aufnahme und Sprachsitzung
await $("opMic").feuer("click"); await ruhe(); await $("opStop").feuer("click"); await ruhe();
assert.deepEqual([offen(), $("opRec").hidden], [0, true]);

// Abgemeldet beim Erkennen: ehrliche Meldung, kein Weiterhören
w.status["/api/orb/stt"] = 401; const vor401 = w.medien;
await $("opMic").feuer("click"); await ruhe(); await $("opMic").feuer("click"); await ruhe(); await schlaf(O.FOLLOW_MS + 150);
assert.deepEqual([offen(), $("opLog").textContent.endsWith("FehlerBitte neu anmelden."), w.medien - vor401], [0, true, 1]);
delete w.status["/api/orb/stt"];
// Verbindung weg beim Erkennen
const altesFetch = w.win.fetch;
w.win.fetch = async (pfad, init) => { if (pfad === "/api/orb/stt") throw new TypeError("weg"); return altesFetch(pfad, init); };
await $("opMic").feuer("click"); await ruhe(); await $("opMic").feuer("click"); await ruhe();
assert.ok($("opLog").textContent.endsWith("FehlerKeine Verbindung zum Server.")); w.win.fetch = altesFetch;
// Mikrofon verweigert oder nicht vorhanden
for (const [name, text] of [["NotAllowedError", "Kein Zugriff auf das Mikrofon"], ["NotFoundError", "Kein Mikrofon gefunden"],
                            ["NotReadableError", "anderes Programm"]]) {
  fehler = name; await $("opMic").feuer("click"); await ruhe();
  assert.ok($("opLog").textContent.includes(text), name); assert.deepEqual([offen(), $("opRec").hidden], [0, true]);
}
fehler = null;

// Aufgaben: Gesprochenes landet nur im Eingabefeld, gestartet wird nichts
const fragen = w.frage.length, asks = posts("/api/orb/ask").length;
await $("opKindGeneral").feuer("change"); await ruhe();
assert.deepEqual([$("opMic").disabled, $("opFollowRow").hidden], [false, true]);
$("opText").value = "Bitte";
w.antwort["/api/orb/stt"] = { text: "räum den Downloads-Ordner auf" };
await $("opMic").feuer("click"); await ruhe(); await $("opMic").feuer("click"); await ruhe(); await schlaf(O.FOLLOW_MS + 150);
assert.deepEqual([$("opText").value, posts("/api/tasks").length, posts("/api/orb/ask").length, w.frage.length, offen()],
                 ["Bitte räum den Downloads-Ordner auf", 0, asks, fragen, 0]);
assert.ok($("opLog").textContent.includes("Prüfe den Auftrag und starte ihn selbst"));
// „ja“ beim Erkennen bestätigt nie etwas: auch hier nur Text
w.antwort["/api/orb/stt"] = { text: "Ja" };
await $("opMic").feuer("click"); await ruhe(); await $("opMic").feuer("click"); await ruhe();
assert.deepEqual([posts("/api/tasks").length, w.frage.length], [0, fragen]);
// Abmelden: Mikrofon zu
await $("opKindChat").feuer("change"); await ruhe();
await $("opMic").feuer("click"); await ruhe(); assert.equal(offen(), 1);
await w.auth("out");
assert.deepEqual([offen(), $("opFollow").checked], [0, false]);
""")

    def test_zustaende_nur_aus_echten_aufgaben(self):
        self.node(r"""
const w = browser("de", "microphone=()"), $ = w.$, A = "/api/tasks";
const t = (nr, state, extra) => ({ id: "t_" + nr, title: "Aufgabe " + nr, state, updated_at: nr, ...extra });
O.mount(w.win); await w.auth("in");
const neu = async (tasks) => { w.antwort[A] = { tasks }; if (!$("opPanel").hidden) await $("opClose").feuer("click"); await $("opToggle").feuer("click"); await ruhe(); };
const lage = () => [$("opRoot").dataset.state, $("opState").textContent, $("opTasksBox").hidden];
assert.equal($("opLink").hidden, true, "vor der ersten Antwort keine Aussage zur Verbindung");
// Nichts läuft: keine leere Aufgabenliste, der Orb steht frei
await neu([t(1, "completed"), t(2, "failed")]);
assert.deepEqual([...lage(), $("opRoot").dataset.view, $("opLink").hidden, $("opLinkText").textContent], ["idle", "Bereit", true, "calm", false, "Verbunden"]);
// Wartet nur auf den Start, ist pausiert oder gesperrt: sichtbar, aber nicht „in Arbeit“
await neu([t(1, "queued"), t(2, "paused"), t(3, "running", { locked: true })]);
assert.deepEqual([...lage(), $("opTasksSum").textContent], ["idle", "Bereit", false, "Aufgaben: 3"]);
await neu([t(1, "running")]);
assert.deepEqual([...lage(), $("opTasksSum").textContent, $("opTasksBox").open], ["working", "Eine Aufgabe läuft", false, "Aufgaben: 1 · 1 in Arbeit", false]);
assert.equal(w.orbs[0].states.at(-1), "working");
// Wartet etwas auf dich, geht der Weg dorthin sofort auf. Freigaben gibt es weiter nur unter „Aufgaben“.
await neu([t(1, "running"), t(2, "waiting_for_approval")]);
assert.deepEqual([...lage(), $("opTasksBox").open, $("opTasksBox").dataset.alert, $("opRoot").dataset.view],
  ["approval", "Eine Aufgabe wartet auf dich", false, true, "true", "full"]);
assert.ok($("opTasksSum").textContent.includes("1 wartet auf dich") && $("opTasks").textContent.includes("Freigabe unter Aufgaben prüfen"));
assert.equal($("opCard").hidden, true);
// Zugeklappt fragt niemand nach: kein alter Stand am Knopf
await $("opClose").feuer("click"); assert.equal($("opToggle").dataset.state, "idle");
// Liste nicht ladbar: keine erfundene Arbeit, aber ein sichtbarer Fehler
await $("opToggle").feuer("click"); await ruhe();
w.status[A] = 500; await $("opClose").feuer("click"); await $("opToggle").feuer("click"); await ruhe();
assert.deepEqual([...lage(), $("opTasksSum").textContent], ["idle", "Bereit", false, "Aufgaben lassen sich nicht laden"]);
delete w.status[A];
// Keine Verbindung: das zählt mehr als eine laufende Aufgabe
w.antwort["/api/orb/status"] = { hermes: false }; await neu([t(1, "running")]);
assert.deepEqual([lage()[0], $("opLinkText").textContent, $("opLink").dataset.ok], ["offline", "Nicht erreichbar", "false"]);
""")


@unittest.skipUnless(NODE, "node nicht installiert: Logiktests von orb-panel.js laufen nur mit node")
class Logik(unittest.TestCase):
    def node(self, skript: str) -> None:
        code = VORSPANN + "(async () => {\n" + skript + "\nconsole.log('fertig');\n})().catch((e) => { console.error(e); process.exit(1); });"
        p = subprocess.run([str(NODE), "-e", code, str(JS)], capture_output=True, text=True, timeout=60)
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "fertig"), p.stdout + p.stderr)

    def test_js_syntax(self):
        for p in (JS, PAGES / "admin-extra.js"):
            r = subprocess.run([str(NODE), "--check", str(p)], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_ende_des_sprechens(self):
        self.node(r"""
const lauf = (folge, o) => { const v = O.createVad(o); let t = 0, r = null; for (const [p, ms] of folge) for (let i = 0; i < ms; i += 60) { r = v(p, t); t += 60; if (r === "end" || r === "silent") return [r, t]; } return [r, t]; };
// sprechen, dann still: Ende nach gut einer Sekunde Stille
let [r, t] = lauf([[0.01, 300], [0.5, 800], [0.02, 3000]]);
assert.equal(r, "end"); assert.ok(t >= 1100 + 1100 && t < 1100 + 1400, String(t));
// gar nichts gesagt: still nach der Wartezeit, nie "end"
[r, t] = lauf([[0.02, 9000]]); assert.deepEqual([r, t >= 8000 && t < 8200], ["silent", true]);
// ein kurzes Knacken ist kein Sprechen
[r] = lauf([[0.9, 120], [0.02, 9000]]); assert.equal(r, "silent");
// Pausen beim Sprechen beenden nichts
[r] = lauf([[0.5, 600], [0.02, 700], [0.5, 600], [0.02, 700], [0.5, 400]]); assert.equal(r, "speech");
// lautes Grundrauschen hebt die Schwelle: Rauschen allein ist kein Sprechen
[r] = lauf([[0.12, 9000]]); assert.equal(r, "silent");
[r] = lauf([[0.12, 2000], [0.7, 800], [0.12, 2000]]); assert.equal(r, "end");
// kaputte Werte
[r] = lauf([[NaN, 9000]]); assert.equal(r, "silent");
for (const [n, k] of [["NotAllowedError", "micDenied"], ["SecurityError", "micDenied"], ["NotFoundError", "micNone"], ["OverconstrainedError", "micNone"],
                      ["NotReadableError", "micBusy"], ["AbortError", "micBusy"], [undefined, "micDenied"]]) assert.equal(O.micError(n && { name: n }), k, n);
assert.equal(O.micError(null), "micDenied");
for (const l of ["de", "en"]) for (const k of ["micDenied", "micNone", "micBusy", "dictated", "talkEnd", "heardNothing"]) assert.ok(O.M[l][k], l + k);
""")

    def test_vorlesen_meldet_ob_es_fertig_ist(self):
        self.node(r"""
const spiel = [], fehl = [];
const sp = O.createSpeech({ load: async (s) => (s === "kaputt" ? Promise.reject(new Error("x")) : "u:" + s),
  play: (u) => new Promise((ok) => spiel.push(ok)), halt: () => { spiel.splice(0).forEach((f) => f()); }, free() {}, active() {}, error: (e) => fehl.push(e) });
const ruhe2 = () => new Promise((r) => setImmediate(r));
let p = sp.say("Hallo."); await ruhe2(); spiel.shift()(); assert.equal(await p, true);
p = sp.say("Hallo."); await ruhe2(); sp.stop(); assert.equal(await p, false);
assert.equal(await sp.say("kaputt"), false); assert.equal(fehl.length, 1);
assert.equal(await sp.say(""), true);
""")

    def test_erkennen_fuer_aufgaben_sendet_nichts(self):
        self.node(r"""
const x = aufbau({ "/api/orb/stt": { text: " Bau die Seite " } }), rein = [];
assert.equal(await x.chat.hear("blob", "audio/webm", (t) => rein.push(t)), true);
assert.deepEqual([rein, x.pfade()], [["Bau die Seite"], ["/api/orb/stt"]]);
x.api["/api/orb/stt"] = { text: "" };
assert.equal(await x.chat.hear("blob", "audio/webm", (t) => rein.push(t)), false);
assert.deepEqual([rein.length, x.texte.at(-1)], [1, ["sys", "<heardNothing>"]]);
x.api["/api/orb/stt"] = { text: "Hallo" };
assert.equal(await x.chat.hear("blob", "audio/webm"), true);
assert.deepEqual(x.pfade().filter((p) => p === "/api/orb/ask").length, 1);
""")

    def test_helfer(self):
        self.node(r"""
assert.equal(O.clean("[Systeminfo, nicht vorlesen: x] Hallo <|channel|>"), "Hallo");
assert.equal(O.visible("a" + Z(0x202e) + "b" + Z(0x200b) + "c" + Z(0) + Z(13) + Z(0xe0041) + Z(10) + Z(9) + "ä"),
  "a[U+202E]b[U+200B]c[U+0000][U+000D][U+E0041]" + Z(10) + Z(9) + "ä");
for (const c of [0xad, 0x61c, 0x200f, 0x2028, 0x2066, 0x2069, 0x3164, 0xfe0f, 0xfeff, 0x85]) assert.ok(O.visible(Z(c)).startsWith("[U+"), String(c));
for (const c of "Grüße, 5 € (中文) 👍\"'<>&") assert.equal(O.visible(c), c);
assert.deepEqual(O.parts(""), []);
assert.deepEqual(O.parts(" Hallo. "), ["Hallo."]);
for (const t of ["Ein Satz mit Wörtern. ".repeat(100), "x".repeat(1801), "wort ".repeat(400), "Zeile\n".repeat(300)]) {
  const p = O.parts(t);
  assert.ok(p.length > 1 && p.every((s) => s && s.length <= O.SPEAK_PART));
  assert.equal(p.join("").replace(/\s/g, ""), t.replace(/\s/g, ""));
}
assert.ok(O.parts("Ein Satz mit Wörtern. ".repeat(100)).every((s) => s.endsWith(".")));
for (const [h, soll] of [["microphone=(), camera=()", false], ["camera=(), microphone=()", false], ["microphone=(self), camera=()", true],
    ["microphone=self", true], ["microphone=*", true], ['microphone=("https://boese.example")', false],
    ['microphone=(self "https://x.example")', true], ["microphone=kaputt", false], ["camera=()", true], ["", true], [null, true]])
  assert.equal(O.micAllowed(h), soll, String(h));
const P = O.phase;
assert.equal(P({}), "idle"); assert.equal(P({ online: false }), "offline"); assert.equal(P({ busy: true, online: false }), "thinking");
assert.equal(P({ listening: true, busy: true }), "listening"); assert.equal(P({ hearing: true }), "thinking");
assert.equal(P({ speaking: true }), "speaking"); assert.equal(P({ error: true, busy: true }), "error");
""")

    def test_ereignisstrom(self):
        self.node(r"""
const ev = [], feed = O.parser((e) => ev.push(e));
const roh = ': ping\n\ndata: {"event":"a","x":"Grüße"}\n\ndata: kaputt\n\ndata: [1]\n\ndata: null\n\nevent: x\ndata: {"event":"b"}\n\n';
for (const c of roh) feed(c);                        // Zeichen für Zeichen
feed('data: {"event":"unvollstaendig"}');
assert.deepEqual(ev, [{ event: "a", x: "Grüße" }, { event: "b" }]);
""")

    def test_aufgabe_aus_dem_text(self):
        self.node(r"""
const p = "p_0123456789abcdef";
assert.deepEqual(O.taskBody(" Prüfe den Code\nund mehr ", "coding", p, "k"), { title: "Prüfe den Code", prompt: "Prüfe den Code\nund mehr", idempotency_key: "k", kind: "coding", project: p });
for (const x of ["", null, undefined, "x", "../p", p + "/x"]) assert.equal(O.taskBody("a", "coding", x, "k"), null, "nie stillschweigend allgemein: " + x);
assert.deepEqual(O.taskBody("a", "general", p, "k"), { title: "a", prompt: "a", idempotency_key: "k", kind: "general" });   // nie mit Projekt
for (const x of ["", null, undefined, "chat", "shell"]) assert.equal(O.taskBody("a", x, p, "k"), null, String(x));
assert.equal(O.taskBody("x".repeat(300), "general", "", "k").title.length, 80);
""")

    def test_frage_antwort_und_fortsetzung(self):
        self.node(r"""
const x = aufbau();
assert.equal(await x.chat.send("   "), false);
assert.equal(await x.chat.send(" Hallo "), true);
assert.deepEqual(x.rufe[0].slice(0, 2), ["/api/orb/ask", { text: "Hallo" }]);
assert.equal(x.stroeme[0].job.ticket, "T1");
assert.equal(await x.chat.send("noch eine"), false);            // ein Lauf zur Zeit
assert.equal(x.chat.reset(), false);                            // und kein neues Gespräch, solange er läuft
x.senden({ event: "message.delta", delta: "Guten " }); x.senden({ event: "message.delta", delta: 5 });
x.senden({ event: "message.delta", delta: "Tag." });
x.senden({ event: "tool.started", tool: "wetter", preview: "Ort" + Z(0x202e) });
x.senden({ event: "message.delta", delta: "Es regnet." });
assert.equal(x.zustand.busy, true);
x.senden({ event: "run.completed", output: "Es regnet. Nimm einen Schirm." });
await ruhe();
assert.deepEqual(x.texte, [["user", "Hallo"], ["ai", "Guten Tag."], ["tool", "wetter: Ort[U+202E]"], ["ai", "Es regnet. Nimm einen Schirm."]]);
assert.deepEqual(x.gesagt, ["Es regnet. Nimm einen Schirm."]);
assert.deepEqual([x.zustand.busy, x.zustand.error, x.stroeme[0].ab], [false, false, true]);
x.senden({ event: "message.delta", delta: "zu spät" });         // nach dem Ende zählt nichts mehr
assert.equal(x.texte.length, 4);
await x.chat.send("weiter");
assert.deepEqual(x.rufe.at(-1)[1], { text: "weiter", session_id: "s1", session_ticket: "S1" });
x.senden({ event: "run.completed", output: "" });
assert.deepEqual(x.texte.at(-1), ["sys", "<noAnswer>"]);
assert.equal(x.chat.reset(), true);
await x.chat.send("neu");
assert.deepEqual(x.rufe.at(-1)[1], { text: "neu" });
x.senden({ event: "run.failed", error: "kaputt" });
assert.deepEqual([x.texte.at(-1), x.zustand.error, x.zustand.busy], [["err", "kaputt"], true, false]);
""")

    def test_fehler_beim_start(self):
        self.node(r"""
let x = aufbau({ "/api/orb/ask": fehler("unklar", { status: 504, code: "unclear" }) });
await x.chat.send("a");
assert.deepEqual([x.texte.at(-1), x.zustand.busy, x.zustand.error], [["err", "unklar"], false, true]);
assert.equal(x.rufe.length, 1);                                 // nie von selbst wiederholt
x = aufbau();
await x.chat.send("a"); x.senden({ event: "run.completed", output: "b" });
x.api["/api/orb/ask"] = fehler("fremd", { status: 409, code: "not_yours" });
await x.chat.send("c"); await x.chat.send("d");
assert.ok(!("session_id" in x.rufe.at(-1)[1]));                 // danach ein neues Gespräch
""")

    def test_stopp(self):
        self.node(r"""
let x = aufbau();
await x.chat.send("a");
x.senden({ event: "message.delta", delta: "Text" });
await x.chat.stop();
assert.deepEqual(x.rufe.at(-1).slice(0, 2), ["/api/orb/runs/r1/stop", { ticket: "T1" }]);
assert.deepEqual([x.texte.at(-1), x.zustand.busy, x.stroeme[0].ab, x.gesagt.length], [["sys", "<stopped>"], false, true, 0]);
await ruhe();
assert.equal(x.pfade().filter((p) => p === "/api/orb/runs/r1").length, 0);

// nicht bestätigt: der Knopf bleibt, der zweite Versuch klappt. Während des Versuchs kein Text und kein Ton mehr.
for (const antwort of [{ ok: false, gone: false }, fehler("weg", { status: 503 })]) {
  x = aufbau({ "/api/orb/runs/r1/stop": antwort });
  await x.chat.send("a");
  const s = x.chat.stop();
  x.senden({ event: "message.delta", delta: "spät" });
  await s;
  assert.deepEqual([x.texte.at(-1)[0], x.zustand.busy, x.zustand.error], ["err", true, true]);
  assert.ok(!x.texte.some((t) => t[0] === "ai"));
  x.api["/api/orb/runs/r1/stop"] = { ok: false, gone: true };   // schon zu Ende zählt als gestoppt
  await x.chat.stop();
  assert.equal(x.zustand.busy, false);
}
// der Lauf wird während des Stopps fertig: nicht vorlesen
x = aufbau();
await x.chat.send("a");
let frei; x.api["/api/orb/runs/r1/stop"] = () => new Promise((r) => { frei = r; });
const s = x.chat.stop(); await ruhe();
await x.chat.stop();                                            // zweiter Klick: kein zweiter Aufruf
x.senden({ event: "run.completed", output: "fertig" });
frei({ ok: false, gone: true }); await s;
assert.deepEqual([x.gesagt, x.zustand.busy, x.pfade().filter((p) => p.endsWith("/stop")).length], [[], false, 1]);
// von dieser Anmeldung nicht mehr erreichbar: ehrlich melden, Seite bleibt bedienbar
x = aufbau({ "/api/orb/runs/r1/stop": fehler("fremd", { status: 409, code: "not_yours" }) });
await x.chat.send("a"); await x.chat.stop();
assert.deepEqual([x.texte.at(-1), x.zustand.busy], [["err", "fremd"], false]);
""")

    def test_stopp_waehrend_des_starts(self):
        self.node(r"""
for (const geht of [true, false]) {
  let los; const x = aufbau({ "/api/orb/ask": () => new Promise((r) => { los = r; }) });
  if (!geht) x.api["/api/orb/runs/r1/stop"] = fehler("weg", { status: 503 });
  const s = x.chat.send("a"); await ruhe();
  await x.chat.stop(); await x.chat.stop();
  assert.equal(x.texte.filter((t) => t[1] === "<stopping>").length, 1);
  assert.equal(await x.chat.send("b"), false);                  // erst muss der Start geklärt sein
  los({ run_id: "r1", ticket: "T1", session_id: "s1", session_ticket: "S1" });
  await s;
  assert.deepEqual(x.pfade(), ["/api/orb/ask", "/api/orb/runs/r1/stop"]);
  assert.equal(x.zustand.busy, !geht);                          // nicht gestoppt: Lauf und Knopf bleiben
}
""")

    def test_strom_bricht_ab(self):
        self.node(r"""
for (const [st, soll] of [[{ status: "completed", output: "Antwort" }, ["ai", "Antwort"]], [{ status: "failed", output: null }, ["err", "<failed>"]],
    [{ status: "cancelled", output: null }, ["sys", "<stopped>"]], [{ status: "completed", output: "" }, ["sys", "<noAnswer>"]]]) {
  const x = aufbau({ "/api/orb/runs/r1": st });
  await x.chat.send("a"); x.stroeme[0].ende(); await ruhe();
  assert.deepEqual([x.texte.at(-1), x.zustand.busy], [soll, false]);
  assert.deepEqual(x.rufe.at(-1), ["/api/orb/runs/r1", undefined, { ticket: "T1" }]);
}
for (const st of [{ status: "running", output: null }, fehler("weg", { status: 503 })]) {
  const x = aufbau({ "/api/orb/runs/r1": st });
  await x.chat.send("a"); x.senden(karte("q1")); const c = x.karte();
  x.stroeme[0].bruch(new Error("netz")); await ruhe();
  assert.deepEqual([x.texte.at(-1), x.zustand.busy, x.karte()], [["err", "<lost>"], true, null]);
  assert.equal(await x.chat.answer(c, "once", true), false);    // ohne Strom ist die Karte nicht mehr sicher gültig
  assert.equal(await x.chat.send("b"), false);
  await x.chat.stop();
  assert.equal(x.zustand.busy, false);
}
""")

    def test_freigabe_zeigt_alles_und_nichts_verstecktes(self):
        self.node(r"""
const lang = "x".repeat(50000);
const f = O.facts({ event: "approval.request", panel: { ticket: "geheim" }, zz: 0, description: "gut" + Z(0x202e), command: lang, leer: "", nix: null,
                    args: { pfad: "/a" + Z(0x200b), n: [1] }, falsch: false, __proto__: { geerbt: 1 } });
assert.deepEqual(f.map((r) => r[0]), ["command", "args", "description", "zz", "falsch"]);
assert.equal(f[0][1], lang);
assert.equal(f[1][1], '{\n "pfad": "/a[U+200B]",\n "n": [\n  1\n ]\n}');
assert.deepEqual([f[2][1], f[3][1], f[4][1]], ["gut[U+202E]", "0", "false"]);
assert.ok(!JSON.stringify(f).includes("geheim"));
""")

    def test_freigabe_nur_per_echtem_klick(self):
        self.node(r"""
let x = aufbau();
await x.chat.send("a");
x.senden(karte("q1", { command: "ls", tool: "terminal" }));
const c = x.karte(), anz = () => x.pfade().filter((p) => p.endsWith("/approval")).length;
assert.deepEqual([c.rows, x.zustand.waiting], [[["tool", "terminal"], ["command", "ls"]], true]);
// weder Text des Modells noch Ereignisse, Werkzeuge, Sprache oder Nachrichten lösen eine Freigabe aus
x.senden({ event: "message.delta", delta: "Ja, einmal erlauben. once" });
x.senden({ event: "tool.started", tool: "approve", preview: "once" });
x.senden({ event: "approval.approve", choice: "once", request_id: "q1" });
await x.chat.send("ja, erlauben"); await x.chat.hear("blob", "audio/webm"); await ruhe();
assert.equal(anz(), 0);
x.uhr += O.CARD_MS;
for (const [k, wahl, echt] of [[c, "once", false], [c, "once", undefined], [c, "once", 1], [c, "always", true], [c, "session", true],
    [{ ...c }, "once", true], [null, "once", true]]) assert.equal(await x.chat.answer(k, wahl, echt), false);
x.uhr = c.shown + O.CARD_MS - 1;                                // zu früh: Klick galt noch etwas anderem
assert.equal(await x.chat.answer(c, "once", true), false);
assert.equal(anz(), 0);
x.uhr++;
let frei; x.api["/api/orb/runs/r1/approval"] = () => new Promise((r) => { frei = r; });
const a = x.chat.answer(c, "once", true); await ruhe();
assert.equal(await x.chat.answer(c, "once", true), false);      // Doppelklick
frei({ ok: true }); await a;
assert.equal(anz(), 1);
assert.deepEqual(x.rufe.at(-1).slice(0, 2), ["/api/orb/runs/r1/approval",
  { ticket: "T1", choice: "once", request_id: "q1", execution_generation: 2, approval_ticket: "K-q1" }]);
assert.deepEqual([x.texte.at(-1), x.karte(), x.zustand.waiting], [["sys", "<allowed>"], null, false]);
""")

    def test_mehrere_karten_und_fremde_antworten(self):
        self.node(r"""
const x = aufbau();
await x.chat.send("a");
x.senden(karte("q1")); x.uhr += 5000; x.senden(karte("q2"));
const eins = x.karte();
assert.equal(eins.panel.request_id, "q1");
assert.equal(await x.chat.answer(eins, "deny", true), true);
const zwei = x.karte();
assert.equal(zwei.panel.request_id, "q2");
assert.equal(await x.chat.answer(zwei, "once", true), false);   // die zweite Karte ist gerade erst zu sehen
assert.equal(await x.chat.answer(eins, "once", true), false);   // die erste ist erledigt
x.senden({ event: "approval.responded", request_id: "q9" });
assert.equal(x.karte(), zwei);
x.senden(karte("q3")); x.senden({ event: "approval.responded", request_id: "q2" });
assert.equal(x.karte().panel.request_id, "q3");
x.senden({ event: "approval.responded" });                      // ohne Kennung: keine Karte bleibt stehen
assert.equal(x.karte(), null);
x.senden({ ...karte("q4"), panel: null });                      // ohne Beleg: nur anzeigen
x.uhr += 5000;
for (const wahl of ["once", "deny"]) assert.equal(await x.chat.answer(x.karte(), wahl, true), false);
// unklarer Fehler: Karte bleibt. Abgelehnt vom Server (4xx): Karte weg.
x.senden({ event: "approval.responded" }); x.senden(karte("q5")); x.uhr += 5000;
x.api["/api/orb/runs/r1/approval"] = fehler("weg", { status: 503 });
await x.chat.answer(x.karte(), "once", true);
assert.equal(x.karte().panel.request_id, "q5");
assert.equal(x.karte().sending, false);
x.uhr += 5000; x.api["/api/orb/runs/r1/approval"] = fehler("schon beantwortet", { status: 409 });
await x.chat.answer(x.karte(), "once", true);
assert.deepEqual([x.karte(), x.texte.at(-1)], [null, ["err", "schon beantwortet"]]);
// Stopp nimmt die Karte sofort weg, auch solange der Server noch nicht geantwortet hat
x.senden(karte("q6")); const sechs = x.karte(); x.uhr += 5000;
x.api["/api/orb/runs/r1/stop"] = fehler("weg", { status: 503 });
const s = x.chat.stop();
assert.equal(x.karte(), null);
assert.equal(await x.chat.answer(sechs, "once", true), false);
await s;
""")

    def test_gesprochenes_und_abmelden(self):
        self.node(r"""
let x = aufbau({ "/api/orb/stt": { text: "Licht an" } });
await x.chat.hear("blob", "audio/webm");
assert.deepEqual([x.rufe[0][0], x.rufe[0][1], x.rufe[0][2].type], ["/api/orb/stt", "blob", "audio/webm"]);
assert.deepEqual([x.rufe[1].slice(0, 2), x.texte], [["/api/orb/ask", { text: "Licht an" }], [["user", "Licht an"]]]);
x = aufbau({ "/api/orb/stt": { text: "" } });
await x.chat.hear("b", "t");
assert.deepEqual([x.texte, x.zustand.hearing, x.rufe.length], [[["sys", "<heardNothing>"]], false, 1]);
// Stopp während der Erkennung: abbrechen, ein spätes Ergebnis wird nie gesendet
let frei, sig; x = aufbau({ "/api/orb/stt": (b, o) => { sig = o.signal; return new Promise((r) => { frei = r; }); } });
const h = x.chat.hear("b", "t"); await ruhe();
assert.equal(x.zustand.hearing, true);
assert.equal(await x.chat.send("a"), false);
await x.chat.stop();
assert.deepEqual([sig.aborted, x.zustand.hearing], [true, false]);
frei({ text: "zu spät" }); await h;
assert.deepEqual(x.pfade(), ["/api/orb/stt"]);

// Abmelden vergisst alles, auch einen Start, der noch unterwegs ist
x = aufbau(); await x.chat.send("a"); x.senden(karte("q1")); const c = x.karte();
x.chat.forget(); await ruhe();
assert.deepEqual([x.stroeme[0].ab, x.karte(), x.zustand.busy, x.rufe.length], [true, null, false, 1]);
assert.equal(await x.chat.answer(c, "once", true), false);
await x.chat.send("b");
assert.deepEqual(x.rufe.at(-1)[1], { text: "b" });
let los; x = aufbau({ "/api/orb/ask": () => new Promise((r) => { los = r; }) });
const s = x.chat.send("a"); await ruhe(); x.chat.forget();
los({ run_id: "r1", ticket: "T1", session_id: "s1", session_ticket: "S1" }); await s;
assert.deepEqual([x.stroeme.length, x.zustand.busy], [0, false]);
""")

    def test_vorlesen(self):
        self.node(r"""
function ton(load) {
  const t = { log: [], frei: [], aktiv: null, fertig: null, fehler: [] };
  t.speech = O.createSpeech({ load: (s, sig) => { t.log.push("laden " + s.length); t.sig = sig; return load(s, sig); },
    play: (u) => { t.log.push("spielen " + u); return new Promise((r) => { t.fertig = r; }); },
    halt: () => { t.log.push("halt"); if (t.fertig) t.fertig(); }, free: (u) => t.frei.push(u), active: (a) => { t.aktiv = a; },
    error: (e) => t.fehler.push(e.message) });
  return t;
}
let n = 0, t = ton(async () => "u" + ++n);
let s = t.speech.say("x".repeat(1100)); await ruhe();
assert.deepEqual([t.log, t.aktiv], [["laden 500", "spielen u1", "laden 500"].sort(), true].map((v, i) => (i ? v : t.log)));
assert.equal(t.log.filter((l) => l.startsWith("laden")).length, 2);   // höchstens ein Stück im Voraus
t.fertig(); await ruhe(); t.fertig(); await ruhe(); t.fertig(); await s;
assert.deepEqual([t.frei, t.aktiv, n], [["u1", "u2", "u3"], false, 3]);

// Stopp: Wiedergabe endet, Abruf wird abgebrochen, auch der vorausgeladene Ton wird freigegeben, nichts spielt mehr
n = 0; t = ton(async () => "u" + ++n);
s = t.speech.say("x".repeat(1100)); await ruhe();
t.speech.stop(); await s; await ruhe();
assert.deepEqual([t.sig.aborted, t.aktiv, t.frei.sort(), t.log.filter((l) => l.startsWith("spielen")).length], [true, false, ["u1", "u2"], 1]);
// Stopp während des Ladens
let frei; t = ton(() => new Promise((r) => { frei = r; }));
s = t.speech.say("Hallo"); await ruhe(); t.speech.stop(); frei("spaet"); await s;
assert.deepEqual([t.frei, t.log.filter((l) => l.startsWith("spielen")), t.fehler], [["spaet"], [], []]);
// Fehler einmal melden und aufhören. Ein leeres Stück (204) wird übersprungen.
t = ton(async () => { throw new Error("aus"); });
await t.speech.say("x".repeat(1100));
assert.deepEqual([t.fehler, t.aktiv, t.log.filter((l) => l.startsWith("laden")).length], [["aus"], false, 1]);
t = ton(async () => null);
await t.speech.say("x".repeat(600));
assert.deepEqual([t.fehler, t.aktiv, t.frei], [[], false, []]);
""")

    def test_aufnahme_gibt_das_mikrofon_immer_frei(self):
        self.node(r"""
function mikro(opt) {
  opt = opt || {};
  const k = { aus: 0, log: [], zeit: null };
  k.stream = { getTracks: () => [{ stop: () => { k.aus++; } }] };
  k.rec = O.createRecorder({
    open: opt.open || (async () => k.stream),
    recorder: () => { if (opt.kaputt) throw new Error("kaputt");
      return k.mr = { state: "inactive", mimeType: "audio/webm", start() { this.state = "recording"; },
        stop() { this.state = "inactive"; const me = this; setImmediate(() => { me.ondataavailable({ data: { size: 5 } }); me.onstop(); }); } }; },
    started: () => k.log.push("an"), ended: () => k.log.push("aus"), done: (c, t) => k.log.push(`fertig ${c.length} ${t}`),
    error: (e) => k.log.push("Fehler " + e.message), setTimeout: (f, ms) => { k.zeit = [f, ms]; return 1; }, clearTimeout: () => { k.zeit = null; } });
  return k;
}
let k = mikro();
k.rec.finish(); k.rec.cancel();
assert.deepEqual([k.log, k.rec.active], [[], false]);           // ohne Klick passiert nichts
await k.rec.start(); await k.rec.start();
assert.deepEqual([k.log, k.zeit[1], k.rec.active], [["an"], 30000, true]);
k.rec.finish(); await ruhe();
assert.deepEqual([k.log, k.aus, k.rec.active, k.zeit], [["an", "aus", "fertig 1 audio/webm"], 1, false, null]);
k = mikro(); await k.rec.start(); k.zeit[0](); await ruhe();    // Zeitgrenze sendet wie „Fertig“
assert.deepEqual([k.log.at(-1), k.aus], ["fertig 1 audio/webm", 1]);
k = mikro(); await k.rec.start(); k.rec.cancel(); await ruhe(); // verwerfen: nichts wird gesendet
assert.deepEqual([k.log, k.aus, k.rec.active], [["an", "aus"], 1, false]);
let ja; k = mikro({ open: () => new Promise((r) => { ja = r; }) });
const s = k.rec.start(); await ruhe(); k.rec.cancel(); ja(k.stream); await s;   // abgebrochen, während der Browser fragt
assert.deepEqual([k.log, k.aus, k.mr], [["aus"], 1, undefined]);
k = mikro({ open: async () => { throw new Error("verweigert"); } }); await k.rec.start();
assert.deepEqual([k.log, k.rec.active], [["aus", "Fehler verweigert"], false]);
k = mikro({ kaputt: true }); await k.rec.start();
assert.deepEqual([k.log, k.aus, k.rec.active], [["aus", "Fehler kaputt"], 1, false]);
k = mikro(); await k.rec.start(); k.mr.onerror(); await ruhe();
assert.deepEqual([k.log, k.aus], [["an", "aus", "Fehler recorder"], 1]);
""")

    def test_texte_vollstaendig(self):
        self.node(r"""
assert.deepEqual(Object.keys(O.EN).sort(), Object.keys(O.DE).sort());
const form = (o) => Object.fromEntries(Object.entries(o).sort().map(([k, v]) => [k, typeof v === "object" ? form(v) : typeof v]));
assert.deepEqual(form(O.M.de), form(O.M.en));
for (const k of ["stopped", "stopping", "stopFailed", "failed", "noAnswer", "allowed", "denied", "lost", "heardNothing"]) assert.equal(typeof O.M.de[k], "string", k);
""")


class Seite(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js, cls.html, cls.css = (p.read_text(encoding="utf-8") for p in (JS, HTML, CSS))
        cls.code = re.sub(r"(?m)(^|\s)//[^\n]*", "", cls.js)

    def test_ausgabe_nur_ueber_textcontent(self):
        for verboten in ("innerHTML", "outerHTML", "insertAdjacentHTML", "createContextualFragment", "eval(", "new Function",
                         "document.write", "srcdoc", ".style.", "cssText"):
            self.assertNotIn(verboten, self.code)
        self.assertNotRegex(self.html, r"(?i)<script|<iframe|\son[a-z]+=|style=|javascript:")
        # der einzige Parser liest das feste Fragment aus dem Image
        self.assertEqual(self.code.count("parseFromString"), 1)
        self.assertIn('win.fetch("/static/docker/parts/orb-panel.html"', self.code)

    def test_keine_unsichtbaren_zeichen_im_quelltext(self):
        for name, text in (("js", self.js), ("html", self.html), ("css", self.css)):
            funde = [hex(ord(c)) for c in text if c != "\n" and unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp", "Co", "Cn")]
            self.assertEqual(funde, [], name)

    def test_keine_speicherung(self):
        for verboten in ("localStorage", "sessionStorage", "indexedDB", "document.cookie", "caches.", "serviceWorker", "sendBeacon",
                         "history.", "postMessage", "BroadcastChannel"):
            self.assertNotIn(verboten, self.code)

    def test_nichts_fremdes_und_nur_bekannte_pfade(self):
        for name, text in (("js", self.js), ("html", self.html), ("css", self.css)):
            self.assertNotRegex(text, r"https?://|wss?://|\burl\(|@import|EventSource|WebSocket|XMLHttpRequest", name)
            self.assertFalse({chr(0x2013), chr(0x2014)} & set(text), f"{name}: Gedankenstrich")
        pfade = set(re.findall(r'["`](/(?:api|static|ui|internal)[^"`]*)["`]', self.code))
        run = "/api/orb/runs/${encodeURIComponent("
        self.assertEqual(pfade, {
            "/static/docker/parts/orb-panel.html", "/static/docker/orb-panel.css",
            "/api/orb/ask", "/api/orb/stt", "/api/orb/tts", "/api/orb/status", "/api/orb/cards",
            run + "job.id)}", run + "job.id)}/stop", run + "job.id)}/events", run + "card.job.id)}/approval",
            "/api/tasks", "/api/tasks/${encodeURIComponent(x.id)}/cancel", "/api/projects"})
        self.assertEqual(self.code.count("win.fetch("), 2)
        self.assertIn('redirect: "error"', self.code)

    def test_freigabe_und_mikrofon_nur_im_klick(self):
        self.assertEqual(re.findall(r"chat\.answer\([^;]*\)", self.code),
                         ['chat.answer(shownCard, "once", e.isTrusted))', 'chat.answer(shownCard, "deny", e.isTrusted))'])
        self.assertEqual(self.code.count('chat.answer('), 2)
        self.assertEqual(self.code.count("rec.start()"), 1)
        self.assertEqual(self.code.count("getUserMedia({"), 1)
        # Aufnahme nur über listen(): von Hand nach einem echten Klick, von selbst nur in follow() und nur in einer
        # Sprachsitzung, die allein dieser Klick beginnt (talk.on = true)
        self.assertEqual(re.findall(r"listen\((true|false)\)", self.code), ["true", "false"])
        self.assertEqual(self.code.count("talk.on = true"), 1)
        mic = self.code[self.code.index('$("opMic").addEventListener("click"'):]
        self.assertLess(mic.index("if (!e.isTrusted) return;"), mic.index("talk.on = true"))
        self.assertLess(mic.index("talk.on = true"), mic.index("listen(false)"))
        fol = self.code[self.code.index("function follow()"):self.code.index("const rec = createRecorder(")]
        for bed in ("talk.on", '$("opFollow").checked', 'kind === "chat"', "!panel.hidden", "!doc.hidden", "!st.waiting",
                    "!on.speaking", "!on.listening", "!st.busy", "!st.error"):
            self.assertIn(bed, fol)
        self.assertNotIn(".click()", self.code)
        self.assertNotIn('$("opOnce").focus', self.code)
        # Das Mikrofon geht nie an einen Ausgang
        self.assertNotIn(".destination", self.code)
        # Mikrofon nur für das Panel selbst (Auftrag 010), Kamera und Ort bleiben gesperrt, keine fremden Frames
        server = (SRC / "admin/server.py").read_text(encoding="utf-8")
        self.assertIn('"microphone=(self), camera=(), geolocation=()"', server)
        self.assertIn("frame-ancestors 'none'", server)
        self.assertIn("script-src 'self';", server)

    def test_ids_und_texte_passen(self):
        ids = re.findall(r'id="([^"]+)"', self.html)
        self.assertEqual(len(ids), len(set(ids)))
        benutzt = set(re.findall(r'\$\("(op[A-Za-z]+)"\)', self.js)) | set(re.findall(r'"(op[A-Z][A-Za-z]+)"', self.code))
        self.assertTrue(benutzt)
        self.assertEqual(benutzt - set(ids), set())
        en = re.search(r"const EN = \{(.*?)\n  \};", self.js, re.S)
        assert en is not None
        keys = set(re.findall(r"(\w+): \"", en.group(1)))
        self.assertEqual(set(re.findall(r'data-t(?:-label)?="([^"]+)"', self.html)) - keys, set())
        verweise = set(" ".join(re.findall(r'(?:aria-controls|aria-labelledby|aria-describedby|for)="([^"]+)"', self.html)).split())
        self.assertEqual(verweise - set(ids), set())

    def test_bedienbar_und_ruhig(self):
        for knopf in re.findall(r"<button[^>]*>", self.html):
            self.assertIn('type="', knopf)
        self.assertNotRegex(self.html, r'tabindex="[1-9]')
        for muster in (r'role="log"', r'role="status"', r'aria-expanded="false"', r'<label[^>]*for="opText"', r"data-noi18n"):
            self.assertRegex(self.html, muster)
        self.assertIn(":focus-visible", self.css)
        self.assertIn("@media (max-width: 560px)", self.css)
        self.assertRegex(self.css, r"prefers-reduced-motion: reduce\) \{[^\n]*animation: none !important")
        self.assertIn("(prefers-reduced-motion: reduce)", self.js)
        # Freigabe: nichts abschneiden
        self.assertNotRegex(self.css, r"text-overflow|line-clamp")
        for regel in re.findall(r"(?m)^([^\n{}@]+)\{", self.css):
            for teil in regel.split(","):
                self.assertTrue(teil.strip().startswith(".op"), f"wirkt außerhalb: {teil}")

    def test_orb_kommt_aus_dem_panel(self):
        """Ein Baustein für Übersicht und Gespräch. /ui/orb.js bleibt der Orb von Sprachoberfläche, App und Gerät."""
        seite, admin = (SRC / "admin/static/index.html").read_text(encoding="utf-8"), (SRC / "admin/static/admin.js").read_text(encoding="utf-8")
        self.assertEqual(seite.count('<script src="/static/orb-living.js"></script>'), 1)
        self.assertLess(seite.index("/static/orb-living.js"), seite.index("/static/admin.js"))
        self.assertNotIn("/ui/orb.js", seite + admin + self.js)
        self.assertEqual(admin.count("NuOrbLiving.create("), 1)
        self.assertEqual(self.code.count("NuOrbLiving.create("), 1)
        self.assertIn("orb.js", (SRC / "ui/static/index.html").read_text(encoding="utf-8"))
        self.assertIn('/ui/orb.css', seite)                                      # Ersatz ohne Grafik
        self.assertIn("doc.body.prepend(", self.js)
        self.assertNotIn('class="orb-wrap"', self.html)                          # moveOrb() des Panels nimmt die erste .orb-wrap
        # Beide Dateien rechnen mit derselben Canvasgröße
        living = LIVING.read_text(encoding="utf-8")
        self.assertIn("EXT = 1.62;", living)
        self.assertEqual(self.css.count("calc(var(--d) * 1.62)"), 2)

    def test_keine_gespielte_sprechbewegung(self):
        """Der Orb bewegt sich beim Sprechen nur nach der abgespielten Datei, beim Zuhören nur nach dem echten Pegel."""
        for verboten in ("Math.sin", "opWave", "op-wave"):
            self.assertNotIn(verboten, self.js + self.html + self.css, verboten)
        self.assertEqual(re.findall(r".*Math\.random.*", self.code), re.findall(r".*const key = \(\) =>.*", self.code))   # nur der Ersatz für randomUUID
        self.assertIn("if (!meter) return 0;", self.code)

    def test_eingehaengt_erst_nach_der_anmeldung(self):
        t = (PAGES / "admin-extra.js").read_text(encoding="utf-8")
        self.assertEqual(t.count("/static/docker/orb-panel.js"), 1)
        fn = t[t.index("async function checkOnce()"):]
        self.assertLess(fn.index("if (!r.ok) return false;"), fn.index("/static/docker/orb-panel.js"))
        self.assertIn('shell.dataset.auth === "in"', self.js)


if __name__ == "__main__":
    unittest.main()
