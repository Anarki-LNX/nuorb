"""Code-Ansicht im Panel (coding.js, parts/coding-code.html, coding-code.css): Textprüfungen und Logik mit node.

Das kleine Ersatz-DOM unten prüft Ablauf und Textknoten. Darstellung, Fokus und Bedienung im echten Browser prüft es
nicht. Ohne node werden die JS-Tests übersprungen."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest

from _lade import APP

PAGES = APP / "pages"
JS = (PAGES / "coding.js").read_text(encoding="utf-8")
HTML = (PAGES / "parts/coding-code.html").read_text(encoding="utf-8")
CSS = (PAGES / "coding-code.css").read_text(encoding="utf-8")
NODE = shutil.which("node")

# Ersatz-DOM: nur, was coding.js benutzt. innerHTML gibt es absichtlich nicht.
DOM = r"""
const fs = require("fs"), vm = require("vm"), assert = require("assert");
const [, jsFile, htmlFile, pageFile] = process.argv;
class Node_ {}
class Text extends Node_ { constructor(t) { super(); this.t = String(t); } get textContent() { return this.t; } }
class El extends Node_ {
  constructor(tag) { super(); Object.assign(this, { tag, kids: [], attrs: {}, dataset: {}, listeners: {}, hidden: false, className: "", parent: null,
    tabIndex: -1, scrollTop: 0, clientHeight: 0, scrollHeight: 0, value: "", checked: false, style: { setProperty() {} } });
    this.classList = { add: (c) => { this.className += " " + c; } }; }
  append(...xs) { for (const x of xs) { const n = x instanceof Node_ ? x : new Text(x); n.parent = this; this.kids.push(n); } }
  replaceChildren(...xs) { for (const k of this.kids) k.parent = null; this.kids = []; this.append(...xs); }
  after(n) { const p = this.parent; n.parent = p; p.kids.splice(p.kids.indexOf(this) + 1, 0, n); }
  get textContent() { return this.kids.map((k) => k.textContent).join(""); }
  set textContent(v) { this.kids = []; if (v !== "") this.append(new Text(v)); }
  setAttribute(k, v) { this.attrs[k] = v; }
  addEventListener(t, f) { (this.listeners[t] ||= []).push(f); }
  async fire(t, ev = {}) { for (const f of this.listeners[t] || []) await f({ preventDefault() {}, ...ev }); }
  *all() { for (const k of this.kids) if (k instanceof El) { yield k; yield* k.all(); } }
  querySelectorAll(s) { assert.strictEqual(s, "[data-t]"); return [...this.all()].filter((e) => e.dataset.t !== undefined); }
  querySelector(s) { assert.strictEqual(s, '[tabindex="0"]'); return [...this.all()].find((e) => e.tabIndex === 0); }
  contains(n) { return n === this || [...this.all()].includes(n); }
  focus() { document.activeElement = this; }
  blur() { document.activeElement = document.body; }
  insertRow() { const r = new El("tr"); this.append(r); return r; }
  insertCell() { const c = new El("td"); this.append(c); return c; }
  scrollIntoView() {}
  get isConnected() { let n = this; while (n.parent) n = n.parent; return n === document.body; }
}
class Doc {
  constructor() { this.body = new El("body"); this.head = new El("head"); this.activeElement = this.body; }
  getElementById(id) { return [...this.body.all()].find((e) => e.attrs.id === id) || null; }
  createElement(t) { return new El(t); }
  createTextNode(t) { return new Text(t); }
  querySelector() { return this.head.kids[0] || null; }
}
function parse(html) {
  const d = new Doc(), stack = [d.body], empty = ["input", "br"];
  for (const m of html.replace(/<!--[\s\S]*?-->/g, "").matchAll(/<(\/?)([a-z0-9]+)([^>]*)>|([^<]+)/g)) {
    if (m[4] !== undefined) { if (m[4].trim()) stack.at(-1).append(new Text(m[4])); continue; }
    if (m[1]) { assert.strictEqual(stack.pop().tag, m[2], "HTML nicht sauber geschachtelt"); continue; }
    const e = new El(m[2]);
    for (const a of m[3].matchAll(/([a-z-]+)(?:="([^"]*)")?/g)) {
      e.attrs[a[1]] = a[2] ?? "";
      if (a[1] === "hidden") e.hidden = true;
      if (a[1] === "data-t") e.dataset.t = a[2];
    }
    stack.at(-1).append(e);
    if (!empty.includes(m[2])) stack.push(e);
  }
  assert.strictEqual(stack.length, 1);
  return d;
}
const document = new Doc();
const window = {};
const html = fs.readFileSync(htmlFile, "utf8");
class DOMParser { parseFromString(h, t) { assert.strictEqual(t, "text/html"); return parse(h); } }
const calls = [];
let zufall = () => "id";
let answer = async () => ({}), pageMode = false, current = "coding", sub = "";
const timers = [];
window.NuAdmin = { current: () => current, sub: () => sub };
window.NuI18n = { lang: "de", tr: (s) => s, api: async (p, b) => { if (p.startsWith("/api/code/")) p = p.slice(10); else assert(pageMode); calls.push([p, b === undefined ? null : JSON.parse(JSON.stringify(b))]); return answer(p, b); } };
vm.runInNewContext(fs.readFileSync(jsFile, "utf8"), { window, document, DOMParser, console, URLSearchParams, location: {}, crypto: { randomUUID: () => zufall() }, confirm: () => true, prompt: () => null,
  setInterval: (f) => { timers.push(f); return timers.length; }, clearInterval: (n) => { timers[n - 1] = null; },
  fetch: async (u) => { assert.strictEqual(u, "/static/docker/parts/coding-code.html"); return { ok: true, text: async () => html }; } });
const C = window.NuCode, $ = (id) => { const e = document.getElementById(id); assert(e, id); return e; };
const tick = async () => { for (let i = 0; i < 20; i++) await null; };
const plain = (x) => JSON.parse(JSON.stringify(x));
const PID = "p_" + "0".repeat(16), TID = "t_" + "0".repeat(16);
async function start(project = PID) {
  document.body.replaceChildren();
  const detail = new El("section"), pre = new El("pre");
  detail.append(pre); document.body.append(detail);
  const v = await C.mount(detail, pre, project);
  await tick();
  return v;
}
"""


@unittest.skipUnless(NODE, "node nicht installiert")
class Logik(unittest.TestCase):
    def js(self, code: str) -> None:
        skript = f"{DOM}\n(async () => {{\n{code}\n}})().catch((e) => {{ console.error(e); process.exit(1); }});"
        p = subprocess.run([str(NODE), "-", str(PAGES / "coding.js"), str(PAGES / "parts/coding-code.html"),
                            str(PAGES / "parts/coding.html")],
                           input=skript.replace("const [, jsFile", "const [, , jsFile"),
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_syntax(self):
        r = subprocess.run([str(NODE), "--check", str(PAGES / "coding.js")], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_unsichtbare_zeichen(self):
        self.js(r"""
          const c = C.counter();
          assert.deepStrictEqual(plain(C.pieces("if\u202e(x)\t y", c)),
            [{ t: "if" }, { t: "⟦U+202E⟧", inv: true, bidi: true }, { t: "(x)\t y" }]);
          assert.deepStrictEqual([c.inv, c.bidi], [1, 1]);
          for (const cp of [0, 0x07, 0x0a, 0x0d, 0x1b, 0x7f, 0x85, 0xa0, 0xad, 0x34f, 0x61c, 0x115f, 0x180e, 0x2003, 0x200b, 0x200c,
                            0x200d, 0x200e, 0x200f, 0x2028, 0x2029, 0x202a, 0x202b, 0x202c, 0x202d, 0x202e, 0x202f, 0x205f, 0x2060,
                            0x2064, 0x2066, 0x2067, 0x2068, 0x2069, 0x2800, 0x3000, 0x3164, 0xd800, 0xdfff, 0xe000, 0xfe0f, 0xfeff,
                            0xffa0, 0xfff9, 0xe0001, 0xe0041, 0xe0100]) {
            const p = C.pieces("a" + String.fromCodePoint(cp) + "b", C.counter());
            assert(p.length === 3 && p[1].inv, "U+" + cp.toString(16));
          }
          for (const s of ["", "normal 123", "Größe €", "日本語", "עברית", "é", "😀", "\t  x"]) {
            const k = C.counter();
            assert.strictEqual(C.pieces(s, k).map((x) => x.t).join(""), s); assert.strictEqual(k.inv, 0, s);
          }
          // Sehr viele: begrenzt viele Elemente, aber jedes Zeichen bleibt sichtbar
          const m = C.counter(), q = C.pieces("\u202e".repeat(50000), m);
          assert.strictEqual(q.filter((x) => x.inv).length, 2000); assert.strictEqual(m.inv, 50000);
          assert.strictEqual(q.map((x) => x.t).join(""), "⟦U+202E⟧".repeat(50000));
          const e = C.show(new El("span"), "<img src=x onerror=alert(1)>\u200b");
          assert.deepStrictEqual(e.kids.map((k) => k.textContent), ["<img src=x onerror=alert(1)>", "⟦U+200B⟧"]);
          assert(e.kids[0] instanceof Text);
        """)

    def test_tastatur_im_baum(self):
        self.js(r"""
          const r = [{ level: 1, dir: true, expanded: true }, { level: 2, dir: true, expanded: false }, { level: 2 }, { level: 1 }];
          const k = (i, key) => plain(C.treeKey(r, i, key));
          assert.deepStrictEqual(k(0, "ArrowDown"), { focus: 1 }); assert.deepStrictEqual(k(3, "ArrowDown"), { focus: 3 });
          assert.deepStrictEqual(k(0, "ArrowUp"), { focus: 0 }); assert.deepStrictEqual(k(2, "Home"), { focus: 0 });
          assert.deepStrictEqual(k(0, "End"), { focus: 3 }); assert.deepStrictEqual(k(0, "ArrowRight"), { focus: 1 });
          assert.deepStrictEqual(k(1, "ArrowRight"), { toggle: true }); assert.deepStrictEqual(k(0, "ArrowLeft"), { toggle: true });
          assert.deepStrictEqual(k(2, "ArrowLeft"), { focus: 0 }); assert.strictEqual(k(3, "ArrowRight"), null);
          assert.strictEqual(k(3, "ArrowLeft"), null); assert.strictEqual(k(0, "Tab"), null);
          assert.deepStrictEqual(k(-1, "ArrowDown"), { focus: 0 }); assert.strictEqual(C.treeKey([], -1, "End"), null);
        """)

    def test_aufgabe_nur_bei_neuem_laden(self):
        self.js(r"""
          const d = { task: { id: TID, diff: { at: 1, text: "ab" } }, events: [{ type: "action.started", seq: 4 }, { type: "output", seq: 5 }] };
          const a = C.taskSig(d);
          d.events.push({ type: "usage", seq: 6 }); assert.strictEqual(C.taskSig(d), a);
          d.events.push({ type: "action.finished", seq: 7 }); const b = C.taskSig(d); assert.notStrictEqual(b, a);
          d.task.diff.at = 2; assert.notStrictEqual(C.taskSig(d), b);
          C.taskSig({}); C.taskSig({ task: { id: TID, diff: null } });
        """)

    def test_baum_und_datei(self):
        self.js(r"""
          const e = (name, type, extra) => ({ name, type, open: type === "dir" || type === "file", size: 1, secret: null, ...extra });
          answer = async (p, b) => {
            if (p.endsWith("/list")) return b.path ? { entries: [e("x.py", "file")], truncated: false, pinned: true }
              : { entries: [e("src", "dir"), e(".env", "file", { secret: "secret" }), e("l\u202enk", "symlink")], truncated: true, pinned: false };
            if (b.path === ".env" && !b.reveal) { const x = new Error("Nur nach Bestätigung"); x.data = { code: "secret" }; throw x; }
            return { path: b.path, size: 9, version: "v1", offset: b.offset, line: b.line, lines: ["<b>eins</b>", "zw\u2066ei"], long: [],
                     starts_mid: false, next: b.offset ? null : 50, next_line: b.line + 2, crlf: false, invalid_utf8: false, secret: b.reveal ? "secret" : null };
          };
          await start();
          const tree = $("cvTree"), items = () => tree.kids;
          assert.strictEqual($("cvBrowse").hidden, false); assert.strictEqual($("cvPinned").hidden, false);
          assert.strictEqual($("cvGo").textContent, "Suchen");
          assert.deepStrictEqual(items().map((x) => x.attrs["aria-level"]), ["1", "1", "1"]);
          assert.strictEqual(items().filter((x) => x.tabIndex === 0).length, 1, "genau ein Eintrag in der Tab-Reihenfolge");
          assert.match(items()[1].textContent, /Zugangsdaten/); assert.match(items()[2].textContent, /l⟦U\+202E⟧nkLink/);
          // Ordner per Tastatur öffnen, Datei öffnen
          await tree.fire("keydown", { key: "ArrowRight" }); await tick();
          assert.deepStrictEqual(items().map((x) => x.attrs["aria-level"]), ["1", "2", "1", "1"]);
          assert.strictEqual(items()[0].attrs["aria-expanded"], "true");
          await tree.fire("keydown", { key: "ArrowDown" }); await tree.fire("keydown", { key: "Enter" }); await tick();
          assert.deepStrictEqual(calls.at(-1), [`projects/${PID}/read`, { path: "src/x.py", offset: 0, line: 1 }]);
          const code = $("cvCode");
          assert.strictEqual(code.kids[0].textContent, "<b>eins</b>"); assert.strictEqual(code.kids[1].textContent, "zw⟦U+2066⟧ei");
          assert.strictEqual(code.kids[1].kids[0].dataset.n, "2"); assert.match($("cvInv").textContent, /Schreibrichtung/);
          // Abschnitte: vor und zurück, mit Version
          await $("cvNext").fire("click"); await tick();
          assert.deepStrictEqual(calls.at(-1)[1], { path: "src/x.py", offset: 50, line: 3, version: "v1" });
          assert.deepStrictEqual([$("cvNext").hidden, $("cvPrev").hidden, $("cvFirst").hidden], [true, false, false]);
          await $("cvPrev").fire("click"); await tick(); assert.strictEqual(calls.at(-1)[1].offset, 0);
          // Zugangsdaten: erst nach Klick, danach fragt jede andere Datei wieder neu
          await items()[2].fire("click"); await tick();
          assert.strictEqual($("cvRevealRow").hidden, false); assert.strictEqual(code.hidden, true); assert.strictEqual(code.textContent, "");
          assert(!("reveal" in calls.at(-1)[1]));
          await $("cvReveal").fire("click"); await tick();
          assert.strictEqual(calls.at(-1)[1].reveal, true); assert.match($("cvFileMsg").textContent, /Audit/); assert.strictEqual($("cvRevealRow").hidden, true);
          await items()[1].fire("click"); await tick(); await items()[2].fire("click"); await tick();
          assert(!("reveal" in calls.at(-1)[1]), "die Bestätigung gilt nur für die geöffnete Datei");
          // Symlink: kein Aufruf
          const n = calls.length; await items()[3].fire("click"); await tick(); assert.strictEqual(calls.length, n);
        """)

    def test_suche_und_veraltete_antwort(self):
        self.js(r"""
          const wait = [];
          answer = async (p, b) => {
            if (p.endsWith("/list")) return { entries: [], truncated: false, pinned: true };
            if (p.endsWith("/search")) return { hits: [{ path: "a\u200b.py", line: 7, text: "<i>x</i>", offset: 12, from_line: 3 }],
                                                files: 1, stopped: "time", skipped: { secret: 2 } };
            return new Promise((res) => wait.push(() => res({ size: 1, version: "v", line: b.line, lines: [b.path, "", "", "", "t"], long: [],
              starts_mid: false, next: null, next_line: 9, crlf: false, invalid_utf8: false, secret: null })));
          };
          await start();
          $("cvQuery").value = "x"; await $("cvSearch").fire("submit");
          assert.deepStrictEqual(calls.at(-1), [`projects/${PID}/search`, { q: "x", case: false }]);
          assert.match($("cvSearchMsg").textContent, /1 Treffer.*Zeitgrenze.*mögliche Zugangsdaten 2/);
          const b = $("cvHits").kids[0].kids[0];
          assert.strictEqual(b.textContent, "a⟦U+200B⟧.py:7<i>x</i>");
          await b.fire("click"); await b.fire("click"); await tick();
          assert.deepStrictEqual(calls.at(-1)[1], { path: "a\u200b.py", offset: 12, line: 3 });
          wait[1](); await tick(); wait[0](); await tick();   // die ältere Antwort kommt zuletzt und wird verworfen
          assert.strictEqual($("cvCode").kids.length, 5); assert.match($("cvCode").kids[4].className, /hit/);
          assert.strictEqual(document.activeElement, $("cvCode"));
        """)

    def test_aenderungen_und_kommandos(self):
        self.js(r"""
          const file = (path, extra) => ({ path, old_path: null, status: "modified", secret: null, ambiguous: false, added: 1, removed: 1,
            key: "k-" + path, withheld: false, lines: [["@", null, null, "@@"], ["-", 3, null, "<u>"], ["+", null, 3, "n\u202eeu"]], ...extra });
          answer = async (p, b) => p.startsWith("tasks/") ? { diff: { files: [file("a.py"),
              file(".env", b.reveal.includes("k-.env") ? { secret: "secret" } : { secret: "secret", withheld: true, lines: [] }),
              file("id_rsa", { secret: "key", withheld: true, lines: [] }), file("", { status: "unknown", ambiguous: true })], truncated: true, long_lines: true },
            terminal: { entries: [{ tool: "terminal", command: "echo 1\nrm x", output: "eins\r\nz\u001b[2Jwei\n", exit_code: 1, state: "failed", cut: true, shown: "plain", key: null, blocked: false },
                                  { tool: "terminal", command: "", output: "", exit_code: 0, state: "done", cut: false, shown: "key", key: null, blocked: false }], truncated: true }, previews: {} }
            : { entries: [], truncated: false, pinned: true };
          const v = await start(null);
          assert.strictEqual($("cvBrowse").hidden, true, "ohne Projekt kein Dateibaum"); assert.strictEqual(calls.length, 0);
          const d = { task: { id: TID, diff: { at: 1, text: "x" } }, events: [] };
          v.task(d); await tick(); v.task(d); await tick();
          assert.deepStrictEqual(calls, [[`tasks/${TID}`, { reveal: [] }]], "unverändert wird nicht neu geladen");
          const boxes = $("cvDiff").kids.filter((x) => x.tag === "details");
          assert.deepStrictEqual(boxes.map((x) => x.open), [true, true, true, false]);
          const rows = boxes[0].kids[1].kids;
          assert.deepStrictEqual(rows.map((x) => x.className), ["cv-row hunk", "cv-row del", "cv-row add"]);
          assert.strictEqual(rows[1].textContent, "−<u>"); assert.strictEqual(rows[2].textContent, "+n⟦U+202E⟧eu");
          assert.deepStrictEqual([rows[1].kids[0].dataset.n, rows[1].kids[1].dataset.n], ["3", undefined]);
          const buttons = (x) => [...x.all()].filter((y) => y.tag === "button");
          assert.deepStrictEqual(boxes.map((x) => buttons(x).length), [0, 1, 0, 0], "private Schlüssel haben keinen Knopf");
          assert.match($("cvDiff").textContent, /nur teilweise.*Sehr lange Zeilen/);
          await buttons(boxes[1])[0].fire("click"); await tick();
          assert.deepStrictEqual(calls.at(-1)[1], { reveal: ["k-.env"] });
          assert.match($("cvDiff").kids[1].textContent, /<u>/);
          const term = $("cvTerm").kids.map((x) => x.textContent);
          assert.deepStrictEqual(term.slice(1, 5), ["$echo 1", " rm x", " eins", " z⟦U+001B⟧[2Jwei"]);
          assert.match(term[5], /terminal · fehlgeschlagen · Exit-Code 1 · \(gekürzt\)/); assert.match(term[6], /privater Schlüssel/);
          // Andere Aufgabe: Bestätigungen und alte Inhalte sind weg
          v.task({ task: { id: "t_" + "1".repeat(16), diff: null }, events: [] });
          assert.strictEqual($("cvDiff").kids.length, 0); await tick();
          assert.deepStrictEqual(calls.at(-1)[1], { reveal: [] });
          v.task(null); assert.strictEqual($("cvTask").hidden, true); assert.strictEqual($("cvTerm").kids.length, 0);
          // Fehler: Meldung, beim nächsten Abruf ein neuer Versuch
          answer = async () => { throw new Error("gesperrt"); };
          v.task(d); await tick(); assert.strictEqual($("cvTaskMsg").textContent, "gesperrt");
          const n = calls.length; v.task(d); await tick(); assert.strictEqual(calls.length, n + 1);
          // Ansicht verlassen: kein Absturz durch eine späte Antwort
          let late; answer = () => new Promise((res) => { late = res; });
          v.task({ ...d, task: { id: TID, diff: { at: 9, text: "y" } } }); await tick();
          document.body.replaceChildren(); late({ diff: null, terminal: null }); await tick();
        """)

    def test_original_nur_nach_klick(self):
        self.js(r"""
          const T1 = { tool: "terminal", command: "echo PASSWORD=***", output: "", exit_code: 0, state: "done", cut: false, shown: "redacted", key: "k1", blocked: false };
          const T2 = { ...T1, command: "cat id_rsa", key: null, shown: "plain", blocked: true }, T3 = { ...T1, command: "", shown: "hidden", key: "k3" };
          let auditKaputt = false;
          answer = async (p, b) => {
            if (auditKaputt && b.reveal.length) { const x = new Error("Audit"); x.data = { code: "audit" }; throw x; }
            const offen = b.reveal.includes("k1");
            return { diff: { files: [] }, terminal: { entries: [offen ? { ...T1, command: "echo PASSWORD=klartext", shown: "revealed", key: null } : T1, T2, T3] }, previews: {} };
          };
          const v = await start(null), d = { task: { id: TID }, events: [] };
          v.task(d); await tick();
          const term = $("cvTerm"), btns = () => [...term.all()].filter((x) => x.tag === "button");
          assert.match(term.textContent, /PASSWORD=\*\*\*/); assert(!term.textContent.includes("klartext"));
          assert.match(term.textContent, /geschwärzt/); assert.match(term.textContent, /verborgen/); assert.match(term.textContent, /Schlüsseldatei/);
          assert.strictEqual(btns().length, 2);
          btns()[0].focus(); await btns()[0].fire("click"); await tick();
          assert.deepStrictEqual(calls.at(-1)[1], { reveal: ["k1"] });
          assert.match(term.textContent, /klartext/); assert.match(term.textContent, /Audit-Protokoll/); assert.strictEqual(btns().length, 1);
          assert.strictEqual(document.activeElement, term, "der Fokus geht nicht verloren");
          // Audit nicht schreibbar: Meldung, alle Klicks verfallen, und der offene Klartext verschwindet
          auditKaputt = true; await btns()[0].fire("click"); await tick();
          assert.deepStrictEqual(calls.at(-1)[1], { reveal: [] });
          assert.strictEqual($("cvTaskMsg").textContent, "Audit"); assert.strictEqual($("cvTaskMsg").hidden, false);
          assert(!term.textContent.includes("klartext"));
        """)

    def test_ereignisschluessel_wie_auf_dem_server(self):
        self.js(r"""
          const ev = [[4, "action.started"], [4, "usage"], [4, "action.started"], [5, "approval.pending"], [undefined, "action.started"], [6, "output"]]
            .map(([seq, type]) => ({ seq, type }));
          const want = ["4|action.started|2", null, "4|action.started|1", "5|approval.pending|1", null, null];
          assert.deepStrictEqual(plain(C.eventKeys(ev)), want);
          assert.deepStrictEqual(plain(C.eventKeys(ev.slice(1))), want.slice(1));
        """)

    SEITE = r"""
      pageMode = true;
      const T0 = "t_" + "a".repeat(16), T1 = "t_" + "b".repeat(16);
      const task = (id, extra) => ({ id, title: `Titel \u202e ${id.slice(-1)}`, state: "running", usage: {}, budget: {}, updated_at: 1,
        output_tail: "Zeile 1\nZei\u200ble 2\r\n", diff: { at: 1, text: "ROHDIFF", files: ["a\u2066.py"] }, ...extra });
      const details = {
        [T0]: { task: task(T0, { state: "waiting_for_approval", pending_approval: { request_id: "r", tool: "terminal", args: "ARG=alles\u200b sichtbar",
                  command: "rm PASSWORD=sichtbar", description: "Be\u202eschreibung" } }),
                events: [{ seq: 1, ts: 1, type: "action.started", data: { id: "1", tool: "terminal", preview: "PASSWORD=ROHWERT" } },
                         { seq: 2, ts: 1, type: "approval.pending", data: { tool: "patch", command: "TOKEN=ROHWERT", description: "ROHWERT" } }] },
        [T1]: { task: { id: T1, title: "Gefiltert", state: "completed" }, events: [{ seq: 1, type: "action.started", data: { tool: "patch" } }, { seq: 2, type: "approval.pending" }] },
      };
      const prev = (command, extra) => ({ command, output: "", shown: "redacted", key: "k1", blocked: false, cut: false, ...extra });
      const view = { diff: { files: [] }, terminal: { entries: [] }, previews: { "1|action.started|1": prev("PASSWORD=***") } };
      let fehler = {};
      const base = async (p, b) => {
        if (fehler[p]) throw Object.assign(new Error(fehler[p]), { data: {} });
        if (p === "/api/projects") return { projects: [{ id: PID, name: "Projekt" }] };
        if (p.startsWith("/api/tasks?") || p === "/api/tasks") return { tasks: Object.values(details).map((d) => d.task), labels: {}, default_budget: {}, runner: { here: true } };
        if (p.startsWith("/api/tasks/")) return details[p.slice(11).split("?")[0]];
        if (p.endsWith("/list")) return { entries: [], truncated: false, pinned: true };
        if (p === `tasks/${T0}`) return b.reveal.includes("k1") ? { ...view, previews: { "1|action.started|1": prev("PASSWORD=klartext", { shown: "revealed", key: null }) } } : view;
        if (p === `tasks/${T1}`) return { diff: { files: [] }, terminal: { entries: [] }, previews: {} };
        throw new Error("unerwartet: " + p);
      };
      answer = base;
      window.NuI18n.init = () => {};
      const pageHtml = fs.readFileSync(pageFile, "utf8");
      const laden = async () => {
        document.body.replaceChildren(...parse(pageHtml).body.kids);
        window.NuPages.coding(); await tick(); await tick();
      };
      const poll = async () => { for (const f of timers) if (f) f(); await tick(); await tick(); };
      const oeffnen = async (i) => { await $("cdTasks").kids[i].kids.at(-1).kids[0].fire("click"); await tick(); await tick(); };
      const zeilen = () => Object.fromEntries($("cdEvents").kids.map((r) => [r.kids[1].textContent, r.kids[2]]));
    """

    def test_seite_laden_wechseln_und_gefilterte_antwort(self):
        """NuPages.coding läuft ganz (coding.html, Ersatz-DOM): laden, Aufgabe öffnen, Klick, Wechsel, gesperrt, verlassen."""
        self.js(self.SEITE + r"""
          sub = PID; await laden();
          $("cvBrowse"); assert.strictEqual($("cvBrowse").hidden, false);
          assert.match($("cdTasks").kids[0].kids[0].textContent, /Titel ⟦U\+202E⟧ [ab]/, "Titel in der Liste");
          $("cdLive").checked = true;
          await oeffnen(0);
          assert.strictEqual($("cdTitle").textContent, "Titel ⟦U+202E⟧ a");
          assert.strictEqual($("cdOutput").textContent, "Zeile 1\nZei⟦U+200B⟧le 2\r\n".replace("\r", ""));
          assert.match($("cdDiffNote").textContent, /Dateien: a⟦U\+2066⟧\.py\./);
          // Freigabekarte: alle Argumente ungeschwärzt, unsichtbare Zeichen sichtbar
          const karte = $("cdApprFacts").textContent;
          for (const t of ["ARG=alles⟦U+200B⟧ sichtbar", "rm PASSWORD=sichtbar", "Be⟦U+202E⟧schreibung"]) assert(karte.includes(t), t);
          // Ereignisse: geschwärzte Vorschau vom Server; ohne sie nur das Werkzeug, nie der Rohwert
          let z = zeilen();
          assert.match(z.Aktion.textContent, /^terminal PASSWORD=\*\*\*/); assert.strictEqual(z["Freigabe angefragt"].textContent.trim(), "patch");
          assert(!document.body.textContent.includes("ROHWERT")); assert(!document.body.textContent.includes("ROHDIFF"));
          const knopf = () => [...zeilen().Aktion.all()].find((x) => x.tag === "button");
          const vorher = knopf(); await poll(); assert.strictEqual(knopf(), vorher, "unverändert wird die Liste nicht neu aufgebaut");
          await knopf().fire("click"); await tick();
          assert.deepStrictEqual(calls.filter((c) => c[0] === `tasks/${T0}`).at(-1)[1], { reveal: ["k1"] });
          assert.match(zeilen().Aktion.textContent, /klartext/);
          // Andere Aufgabe mit später gefilterter Antwort (ohne diff, usage, Vorschau, data): läuft, nichts Altes bleibt
          await oeffnen(1);
          assert.strictEqual($("cdTitle").textContent, "Gefiltert"); assert.strictEqual($("cdApproval").hidden, true);
          assert(!document.body.textContent.includes("klartext")); assert.strictEqual($("cdOutput").textContent, "");
          assert.strictEqual(zeilen().Aktion.textContent.trim(), "patch"); assert.strictEqual($("cdMsg").textContent, "");
          await oeffnen(0); assert(!document.body.textContent.includes("klartext"), "der Klick gilt nach dem Wechsel nicht mehr");
          // Gesperrte Aufgabe
          details[T1] = { task: { id: T1, locked: "Kette gebrochen" } }; await poll(); await oeffnen(1);
          assert.strictEqual($("cvTask").hidden, true); assert.strictEqual($("cdEvents").kids.length, 0);
          // Danach dieselbe Aufgabe wieder: die Ereignisse sind wieder da
          await oeffnen(0); assert.strictEqual($("cdEvents").kids.length, 2);
          // Ansicht verlassen: die Abfrage endet
          current = "projekte"; await poll(); assert(timers.every((t) => t === null));
        """)

    def test_neue_aufgabe_nur_mit_projekt(self):
        """T10: Ohne gültiges Projekt erklärt das Formular den Grund und sendet nichts. Mit Projekt sagt es kind: coding."""
        self.js(self.SEITE + r"""
          const alteAntwort = answer;
          answer = async (p, b) => (p === "/api/projects" ? { projects: [{ id: PID, name: "Web", kind: "sandbox" }, { id: "p_" + "1".repeat(16), name: "Alt", archived: true }] }
            : p === "/api/tasks" && b !== undefined ? { task: { id: T0 } } : alteAntwort(p, b));
          const posts = () => calls.filter((c) => c[0] === "/api/tasks" && c[1] !== null).map((c) => c[1]);
          const klick = async () => { $("cdNTitle").value = "T"; $("cdNPrompt").value = "Auftrag"; await $("cdCreate").fire("click"); await tick(); };
          for (const [s, text] of [["", /Wähle zuerst oben ein Projekt/], ["kaputt", /Wähle zuerst oben ein Projekt/],
                                   ["p_" + "1".repeat(16), /archiviert/], ["p_" + "f".repeat(16), /nicht gefunden/]]) {
            sub = s; await laden();
            assert.strictEqual($("cdCreate").disabled, true, s); assert.match($("cdNewFor").textContent, text);
            await klick();      // auch wenn der Klick trotzdem ankommt
            assert.match($("cdNMsg").textContent, text); assert.deepStrictEqual(posts(), [], s);
          }
          sub = PID; await laden();
          assert.strictEqual($("cdCreate").disabled, false); assert.match($("cdNewFor").textContent, /„Web“/);
          await klick();
          assert.deepStrictEqual(posts().map((b) => [b.kind, b.project, b.title]), [["coding", PID, "T"]]);
          assert.strictEqual($("cdCreate").disabled, false);
        """)

    def test_verlassene_seite_schreibt_nie_in_die_naechste(self):
        """T9 und T11: Nach #coding → #coding/<projekt> darf der Takt der alten Seite die neue Liste nicht überschreiben."""
        self.js(self.SEITE + r"""
          const alle = [task(T0, { title: "Fremd" }), task(T1, { title: "Eigen" })], eigen = [alle[1]], alteAntwort = answer;
          let halten = null;
          answer = async (p, b) => {
            if (p === "/api/tasks") { if (halten) await halten; return { tasks: alle }; }
            return p === "/api/tasks?project=" + PID ? { tasks: eigen } : alteAntwort(p, b);
          };
          const titel = () => $("cdTasks").kids.map((r) => r.kids[0].kids[0].textContent);
          sub = ""; await laden(); $("cdLive").checked = true; assert.strictEqual(titel().length, 2);
          // Eine Antwort der alten Seite ist noch unterwegs, während die neue Seite schon steht
          let frei; halten = new Promise((r) => { frei = r; }); await poll();
          sub = PID; await laden(); $("cdLive").checked = true; assert.deepStrictEqual(titel(), ["Eigen"]);
          frei(); halten = null; await tick(); await tick();
          assert.deepStrictEqual(titel(), ["Eigen"], "verspätete Antwort der alten Seite");
          const vorher = calls.filter((c) => c[0] === "/api/tasks").length, zeile = $("cdTasks").kids[0];
          for (let i = 0; i < 6; i++) { await poll(); assert.deepStrictEqual(titel(), ["Eigen"], "Takt der alten Seite"); }
          assert.strictEqual(calls.filter((c) => c[0] === "/api/tasks").length, vorher, "die alte Seite fragt nicht mehr ab");
          assert.strictEqual(timers.filter(Boolean).length, 1, "nur der Takt der neuen Seite läuft");
          assert.strictEqual($("cdTasks").kids[0], zeile, "unverändert wird die Liste nicht neu aufgebaut");
        """)

    def test_abfrage_nur_so_oft_wie_noetig(self):
        """Läuft keine Aufgabe, fragt die Seite nur jedes fünfte Mal. Mit laufender Aufgabe jedes Mal."""
        self.js(self.SEITE + r"""
          let zustand = "completed"; const alteAntwort = answer;
          answer = async (p, b) => (p === "/api/tasks" ? { tasks: [task(T0, { state: zustand })] } : alteAntwort(p, b));
          const n = () => calls.filter((c) => c[0] === "/api/tasks").length;
          sub = ""; await laden(); $("cdLive").checked = true;
          let start = n(); for (let i = 0; i < 10; i++) await poll(); assert.strictEqual(n() - start, 2);
          zustand = "running"; for (let i = 0; i < 5; i++) await poll();
          start = n(); for (let i = 0; i < 4; i++) await poll(); assert.strictEqual(n() - start, 4);
        """)

    def test_seite_fehler_beim_abruf(self):
        self.js(self.SEITE + r"""
          await laden();
          assert.strictEqual($("cvBrowse").hidden, true, "ohne Projekt kein Dateibaum");
          $("cdLive").checked = true;
          fehler[`tasks/${T0}`] = "Ansicht weg"; await oeffnen(0);
          assert.strictEqual($("cvTaskMsg").textContent, "Ansicht weg"); assert.strictEqual($("cvTaskMsg").hidden, false);
          assert.strictEqual(zeilen().Aktion.textContent.trim(), "terminal"); assert(!document.body.textContent.includes("ROHWERT"));
          fehler = {}; await poll();
          assert.strictEqual($("cvTaskMsg").hidden, true); assert.match(zeilen().Aktion.textContent, /\*\*\*/);
          fehler[`/api/tasks/${T0}?limit=150`] = "Details weg"; await poll(); assert.strictEqual($("cdMsg").textContent, "Details weg");
          fehler = { "/api/tasks": "Liste weg" }; await poll(); assert.strictEqual($("cdListMsg").textContent, "Liste weg");
          fehler = {}; await poll(); assert.strictEqual($("cdListMsg").hidden, true);
          // Fehler schon beim Laden der Seite, Projekte nicht lesbar
          fehler = { "/api/tasks": "Start weg" }; await laden(); assert.strictEqual($("cdListMsg").textContent, "Start weg");
          fehler = { "/api/projects": "x" }; await laden(); assert.strictEqual($("cdProjMsg").hidden, false); await oeffnen(0);
          assert.match(zeilen().Aktion.textContent, /\*\*\*/);
        """)

    def test_antwort_nur_auf_die_gezeigte_rueckfrage(self):
        self.js(self.SEITE + r"""
          const url = `/api/tasks/${T0}/answer`, posts = () => calls.filter((c) => c[0] === url).map((c) => c[1]);
          const frage = (rid, gen) => { details[T0] = { task: task(T0, { state: "waiting_for_approval",
            pending_input: { request_id: rid, execution_generation: gen, question: "Frage " + rid, choices: [] } }), events: [] }; };
          let fehlerCode = "";
          answer = async (p, b) => {
            if (p === url) { if (fehlerCode === "netz") throw new TypeError("fetch"); if (fehlerCode) throw Object.assign(new Error("Servertext"), { data: { code: fehlerCode } }); return { task: {} }; }
            return base(p, b);
          };
          frage("q1", 3); await laden(); $("cdLive").checked = true; await oeffnen(0);
          $("cdInText").value = " ja "; await $("cdInSend").fire("click"); await tick();
          const { idempotency_key, ...body } = posts()[0];
          assert.deepStrictEqual(body, { answer: "ja", request_id: "q1", execution_generation: 3 }); assert(idempotency_key);
          assert.strictEqual($("cdInText").value, "");
          // Verständliche Meldung, nie automatisch noch einmal gesendet, auch nicht durch die laufende Abfrage
          const texte = { approval_mismatch: /anderen Freigabe oder Rückfrage.*nichts gesendet/, invalid_transition: /nichts gesendet/,
                          not_accepted: /Hermes hat nicht angenommen/, outcome_unknown: /Unklar.*nicht automatisch/, netz: /Unklar.*nicht automatisch/ };
          for (const [code, re] of Object.entries(texte)) {
            const n = posts().length; fehlerCode = code; $("cdInText").value = "Antwort " + code;
            await $("cdInSend").fire("click"); await tick(); await poll(); await poll();
            assert.match($("cdMsg").textContent, re, code); assert.strictEqual(posts().length, n + 1, code);
            assert.strictEqual($("cdInText").value, "Antwort " + code, "der Text bleibt für den Menschen stehen");
          }
          // Die Frage wechselt beim Tippen: der alte Text geht nie an die neue
          fehlerCode = ""; const n = posts().length; $("cdInText").value = "gehört zu q1";
          frage("q2", 4); await poll();
          assert.strictEqual($("cdInQuestion").textContent, "Frage q2"); assert.strictEqual($("cdInText").value, "");
          assert.match($("cdMsg").textContent, /hat sich geändert/);
          await $("cdInSend").fire("click"); assert.strictEqual(posts().length, n);
          frage("q3", null); await poll(); $("cdInText").value = "x"; await $("cdInSend").fire("click"); await tick();
          assert.deepStrictEqual(Object.keys(posts().at(-1)).sort(), ["answer", "idempotency_key", "request_id"]);
        """)

    def test_neuer_klick_nach_unklarem_ausgang_behaelt_den_schluessel(self):
        self.js(self.SEITE + r"""
          const url = `/api/tasks/${T0}/steer`, keys = () => calls.filter((c) => c[0] === url).map((c) => c[1].idempotency_key);
          let code = "outcome_unknown";
          answer = async (p, b) => { if (p === url) { if (code) throw Object.assign(new Error("x"), { data: { code } }); return {}; } return base(p, b); };
          let nr = 0; zufall = () => "id" + ++nr;
          details[T0] = { task: task(T0, {}), events: [] };
          await laden(); await oeffnen(0);
          const senden = async (t) => { $("cdSteerText").value = t; await $("cdSteerSend").fire("click"); await tick(); };
          await senden("a"); await senden("a"); code = ""; await senden("a"); await senden("a"); await senden("b");
          const k = keys();
          assert.strictEqual(k.length, 5);
          assert(k[0] === k[1] && k[1] === k[2], "gleicher Inhalt nach unklarem Ausgang: der Server erkennt ihn wieder");
          assert(new Set([k[2], k[3], k[4]]).size === 3, "nach einer klaren Antwort ein neuer Schlüssel");
        """)

    def test_vorschau_der_freigabe(self):
        self.js(self.SEITE + r"""
          const url = `/api/tasks/${T0}/preview`, n = () => calls.filter((c) => c[0] === url).length;
          const t = (s) => ({ de: s, en: s });
          let antwort = { request_id: "r", complete: false, unclear: true, unclear_reasons: [{ code: "redacted", text: t("Teile fehlen") }],
            effects: [{ label: t("Git-Push"), action: "git push", flags: ["force"], targets: ["origin", "ma‮in"] }],
            arguments: [{ name: "command", value: "git push <img src=x>\nzweite Zeile" }] };
          let warte = null;
          answer = async (p, b) => { if (p === url) { if (warte) await warte; if (!antwort) throw Object.assign(new Error("x"), { data: {} }); return { preview: antwort }; } return base(p, b); };
          const box = () => $("cdApprPreview").textContent;
          await laden(); $("cdLive").checked = true; await oeffnen(0);
          for (const s of ["UNVOLLSTÄNDIG", "UNKLAR", "Teile fehlen", "Git-Push: git push [force]", "origin · ma⟦U+202E⟧in", "<img src=x>", "zweite Zeile"]) assert(box().includes(s), s + " in " + box());
          assert(![...$("cdApprPreview").all()].some((e) => e.tag === "img"));
          await poll(); await poll(); assert.strictEqual(n(), 1, "einmal je Freigabe, nicht im Takt");
          const neu = (rid) => { details[T0].task.pending_approval = { ...details[T0].task.pending_approval, request_id: rid }; };
          neu("r2"); antwort = { ...antwort, request_id: "r2", complete: true, unclear: false, unclear_reasons: [] }; await poll();
          assert.match(box(), /Alle Argumente werden gezeigt/); assert.match(box(), /nicht, dass die Aktion harmlos ist/);
          assert(!/UNKLAR|UNVOLL/.test(box()));
          neu("r3"); await poll(); assert.match(box(), /Keine Vorschau verfügbar/, "Vorschau einer anderen Freigabe wird nie gezeigt");
          neu("r4"); antwort = null; await poll(); assert.match(box(), /Keine Vorschau verfügbar/);
          neu("r5"); antwort = { request_id: "r5" }; await poll(); assert.match(box(), /UNVOLLSTÄNDIG.*UNKLAR/, "fehlende Angaben gelten nie als gut");
          // Verspätete Antwort zur vorigen Freigabe
          let frei; warte = new Promise((r) => { frei = r; }); neu("r6"); await poll(); assert.match(box(), /wird geladen/);
          const alt = warte; warte = null; antwort = { request_id: "r7", complete: true, unclear: false, effects: [{ label: t("Neu") }] };
          neu("r7"); await poll(); assert.match(box(), /Neu/); antwort = { request_id: "r6", effects: [{ label: t("Alt") }] }; frei(); await alt; await tick();
          assert(!box().includes("Alt") && box().includes("Neu"));
          await oeffnen(1); assert.strictEqual(box(), "");
        """)

    def test_geschwaerzter_diff_mit_klick_fuer_das_original(self):
        self.js(r"""
          const datei = (shown, text) => ({ path: "app.py", old_path: null, status: "modified", secret: null, ambiguous: false, added: 1, removed: 0,
            withheld: false, shown, key: "d1", lines: [["+", null, 1, text]] });
          answer = async (p, b) => p.startsWith("tasks/")
            ? { diff: { files: [b.reveal.includes("d1") ? datei("revealed", "pw=klartext") : datei("redacted", "pw=***")] }, terminal: { entries: [] }, previews: {} }
            : { entries: [], truncated: false, pinned: true };
          const v = await start(); v.task({ task: { id: TID, diff: { at: 1, text: "x" } }, events: [] }); await tick(); await tick();
          const b = [...$("cvDiff").all()].find((e) => e.tag === "button");
          assert.strictEqual(b.textContent, C.texts.de.orig); assert.match($("cvDiff").textContent, /geschwärzt.*pw=\*\*\*/);
          await b.fire("click"); await tick(); await tick();
          assert.match($("cvDiff").textContent, /Audit-Protokoll.*pw=klartext/);
          assert(![...$("cvDiff").all()].some((e) => e.tag === "button"));
        """)

    def test_texte_vollstaendig(self):
        self.js(r"""
          const shape = (o) => Object.entries(o).map(([k, v]) => [k, typeof v === "object" ? shape(v) : typeof v]).sort((a, b) => (a[0] < b[0] ? -1 : 1));
          assert.deepStrictEqual(shape(C.texts.de), shape(C.texts.en));
          for (const m of html.matchAll(/data-t="([^"]+)"/g)) assert.strictEqual(typeof C.texts.en[m[1]], "string", m[1]);
          for (const m of html.matchAll(/data-t="([^"]+)"[^>]*>([^<]*)</g)) assert.strictEqual(C.texts.en[m[1]], m[2].trim(), m[1]);
        """)

    def test_texte_kennen_alle_codes_des_servers(self):
        server = (APP / "nuorb_code_view.py").read_text(encoding="utf-8")
        codes = {"why": sorted(set(re.findall(r's\.skip\((?:"large" if [^"]+"too_large" else )?"(\w+)"', server)) | {"large"}),
                 "stop": sorted(set(re.findall(r'\.stop = "(\w+)"', server))),
                 "kinds": ["binary", "device", "dir", "fifo", "file", "hardlink", "mount", "other", "socket", "symlink", "vcs"]}
        self.assertIn("folder", codes["why"])
        self.assertEqual(codes["stop"], ["bytes", "entries", "hits", "time"])
        self.js(f"const codes = {json.dumps(codes)};\n" +
                "for (const [k, v] of Object.entries(codes)) for (const c of v) assert(C.texts.en[k][c], k + ' ' + c);")


class Text(unittest.TestCase):
    def test_sicherheit_und_sprache(self):
        for verboten in ("innerHTML", "outerHTML", "insertAdjacentHTML", "createContextualFragment", "eval(", "new Function",
                         "document.write", "onclick=", "localStorage", "sessionStorage", "http://", "https://"):
            self.assertNotIn(verboten, JS, verboten)
        self.assertNotRegex(HTML, r"<script|\son[a-z]+=|\sstyle=|https?://|src=|href=")
        self.assertNotRegex(CSS, r"url\(|@import|https?:")
        self.assertEqual(JS.count("parseFromString("), 1, "nur für das feste Fragment")
        self.assertNotIn("diff.text ? diff.text", JS, "der Rohtext des Diffs wird nicht mehr angezeigt")
        for name, text in (("coding.js", JS), ("coding-code.html", HTML), ("coding-code.css", CSS),
                           ("nuorb_code_view.py", (APP / "nuorb_code_view.py").read_text(encoding="utf-8"))):
            self.assertNotRegex(text, "[–—]", f"{name}: Gedankenstrich")
            # Die Quellen selbst enthalten keine unsichtbaren Zeichen, sie stehen nur als \\u…
            self.assertNotRegex(text, "[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]", name)

    def test_ids(self):
        ids = re.findall(r'id="([^"]+)"', HTML)
        self.assertEqual(len(ids), len(set(ids)))
        benutzt = set(re.findall(r'"(cv[A-Z][A-Za-z]+)"', JS))
        self.assertEqual(benutzt - set(ids), set())
        alt = set(re.findall(r'id="([^"]+)"', (PAGES / "parts/coding.html").read_text(encoding="utf-8")))
        self.assertEqual(alt & set(ids), set(), "keine ID doppelt mit coding.html")

    def test_barrierefreiheit_und_schreibrichtung(self):
        for muster in ('role="tree"', 'role="search"', 'role="status"', 'role="log"', 'for="cvQuery"', 'aria-labelledby="cvTreeTitle"'):
            self.assertIn(muster, HTML)
        for muster in ('"treeitem"', '"aria-expanded"', '"aria-" + k', "el.tabIndex = n.id === sel ? 0 : -1"):
            self.assertIn(muster, JS)
        self.assertIn(":focus-visible", CSS)
        self.assertRegex(CSS, r"\.cv-text \{[^}]*unicode-bidi: isolate; direction: ltr")

    def test_hinweise_sagen_was_wirklich_passiert(self):
        self.assertNotIn("sockets and binary files are listed but never opened", JS + HTML)
        self.assertNotIn("Sockets und Binärdateien werden angezeigt, aber nie geöffnet", JS)
        self.assertIn("binary files with a known file extension are listed but never opened. Other binary files are only "
                      "recognized by their content: they are read for this, but not shown.", HTML)
        self.assertIn("Binärdateien mit bekannter Endung werden angezeigt, aber nie geöffnet. Andere Binärdateien sind erst "
                      "am Inhalt zu erkennen: Sie werden dafür gelesen, aber nicht angezeigt.", JS)
        # Grenzen der Schwärzung, in beiden Sprachen
        self.assertRegex(HTML, r"redacted by known patterns.*does not catch everything")
        self.assertRegex(JS, r"nach bekannten Mustern.*erkennt nicht alles")

    def test_freigabekarte_zeigt_unsichtbare_zeichen(self):
        self.assertIn('if (mono) { td.className = "mono"; window.NuCode.show(td, String(v)); }', JS)
        self.assertIn("row(at, m.appr.command, pa.command, true)", JS)


if __name__ == "__main__":
    unittest.main()
