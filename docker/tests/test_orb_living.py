"""Orb des Admin-Panels (orb-living.js): Bewegung, Sprachauswertung, Abspieluhr und Lebenszyklus.

Läuft mit node und einem kleinen Ersatz für den Browser (2D statt WebGL). Shader, Aussehen und Bildrate im echten
Browser prüft hier nichts."""
from __future__ import annotations

import re
import shutil
import subprocess
import unicodedata
import unittest

from _lade import SRC

JS = SRC / "admin/static/orb-living.js"
NODE = shutil.which("node")

VORSPANN = r"""
const assert = require("assert"), L = require(process.argv[1]), RATE = 22050;
const ton = (teile) => {            // [Sekunden, Stärke, Frequenz]
  const out = [];
  for (const [s, a, f] of teile) for (let i = 0; i < s * RATE; i++) out.push(a * Math.sin(i / RATE * 2 * Math.PI * f));
  return Float32Array.from(out);
};
const im = (spur, k, von, bis) => { const a = spur[k].slice(Math.round(von / spur.hop), Math.round(bis / spur.hop)); return a.reduce((x, y) => x + y, 0) / a.length; };
// Ersatz für den Browser: zählt Schleifen, Horcher und Beobachter
function welt({ ruhig = false, webgl = null } = {}) {
  const w = { t: 0, offen: new Map(), id: 0, horcher: 0, wach: 0, bilder: 0, f: {}, media: { matches: ruhig } };
  const ziel = (name) => ({ addEventListener(n, f) { w.horcher++; (w.f[name + n] = w.f[name + n] || []).push(f); },
    removeEventListener(n, f) { w.horcher--; w.f[name + n] = w.f[name + n].filter((x) => x !== f); } });
  const verlauf = { addColorStop() {} };
  const ctx = new Proxy({ getImageData: () => ({ data: [0, 0, 0, 255] }) }, { get: (o, k) => o[k] || (/Gradient$/.test(String(k)) ? () => verlauf : () => {}),
    set: () => true });
  const canvas = () => ({ dataset: {}, width: 1, height: 1, clientWidth: 400, clientHeight: 400, addEventListener() {}, removeEventListener() {}, cloneNode: canvas, replaceWith() { w.ersetzt = true; },
    getContext: (k) => (k === "2d" ? ctx : webgl), getBoundingClientRect: () => ({ left: 0, top: 0, width: 400, height: 400 }) });
  const beob = (art) => class { constructor(f) { w[art] = f; } observe(e) { w.wach++; w.ziel = e; } unobserve() { w.wach--; } disconnect() { w.wach = 0; } };
  w.win = { ...ziel("win."), devicePixelRatio: 1, console: { warn() {} }, performance: { now: () => w.t },
    matchMedia: () => Object.assign(w.media, ziel("media.")), ResizeObserver: beob("groesse"), IntersectionObserver: beob("sicht"),
    requestAnimationFrame: (f) => { w.offen.set(++w.id, f); return w.id; }, cancelAnimationFrame: (id) => w.offen.delete(id),
    document: { ...ziel("doc."), hidden: false, documentElement: ziel("html.") } };
  w.laufe = (n, ms = 16.7) => { for (let i = 0; i < n; i++) { w.t += ms; const alle = [...w.offen.values()]; w.offen.clear(); assert.ok(alle.length <= 1, "nur eine Schleife"); alle.forEach((f) => f(w.t)); } };
  w.ereignis = (name, e = {}) => (w.f[name] || []).forEach((f) => f({ pointerType: "mouse", ...e }));
  w.canvas = canvas();
  return w;
}
"""


@unittest.skipUnless(NODE, "node nicht installiert: Logiktests von orb-living.js laufen nur mit node")
class Logik(unittest.TestCase):
    def node(self, skript: str) -> None:
        p = subprocess.run([str(NODE), "-e", VORSPANN + skript + "\nconsole.log('fertig');", str(JS)], capture_output=True, text=True, timeout=60)
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "fertig"), p.stdout + p.stderr)

    def test_feder_schwingt_nach_und_bleibt_stabil(self):
        self.node(r"""
const weich = L.spring(26, .46), zart = L.spring(16, 1);
let hoch = 0, ueber = 0;
for (let i = 0; i < 240; i++) { hoch = Math.max(hoch, weich.step([1], 1 / 60)[0]); ueber = Math.max(ueber, zart.step([1], 1 / 60)[0]); }
assert.ok(hoch > 1.02 && hoch < 1.35, "weiches Nachschwingen " + hoch); assert.ok(ueber < 1.001, "kritisch gedämpft ohne Überschwingen");
assert.ok(Math.abs(weich.x[0] - 1) < .01 && Math.abs(zart.x[0] - 1) < .01);
for (let i = 0; i < 240; i++) weich.step([0], 1 / 60);
assert.ok(Math.abs(weich.x[0]) < .01, "kehrt zurück");
const f = L.spring(60, .48); for (let i = 0; i < 50; i++) f.step([1], .1);      // lange Bilder: kein Aufschaukeln
assert.ok(Math.abs(f.x[0] - 1) < .05);
// Gleiche Bewegung bei 30 und 120 Bildern je Sekunde
const a = L.spring(34, .62), b = L.spring(34, .62);
for (let i = 0; i < 9; i++) a.step([1], 1 / 30); for (let i = 0; i < 36; i++) b.step([1], 1 / 120);
assert.ok(Math.abs(a.x[0] - b.x[0]) < .03);
""")

    def test_zeiger_wirkt_nur_in_der_naehe(self):
        self.node(r"""
assert.deepEqual([L.attention(0, 0).near, L.attention(.9, 0).near, L.attention(3.5, 0).near, L.attention(40, 40).look], [1, 1, 0, [0, 0]]);
let vorher = 1;
for (let d = 0; d < 4; d += .05) { const a = L.attention(d, 0); assert.ok(a.near <= vorher && vorher - a.near < .06, "ohne Sprung"); vorher = a.near; }
for (const [x, y] of [[9, 2], [1, 1], [-2, .5], [0, -1.4]]) assert.ok(Math.hypot(...L.attention(x, y).look) <= 1.0001);
assert.ok(L.attention(-1, 0).look[0] < 0 && L.attention(0, 1).look[1] > 0);
""")

    def test_wav_lesen(self):
        self.node(r"""
function wav(bits, art, kanaele, werte, extra = 0) {
  const b = bits / 8, d = Buffer.alloc(44 + extra + werte.length * b); d.write("RIFF", 0); d.write("WAVE", 8);
  let o = 12; if (extra) { d.write("LIST", o); d.writeUInt32LE(extra - 8, o + 4); o += extra; }
  d.write("fmt ", o); d.writeUInt32LE(16, o + 4); d.writeUInt16LE(art, o + 8); d.writeUInt16LE(kanaele, o + 10); d.writeUInt32LE(RATE, o + 12);
  d.writeUInt32LE(RATE * b * kanaele, o + 16); d.writeUInt16LE(b * kanaele, o + 20); d.writeUInt16LE(bits, o + 22); d.write("data", o + 24); d.writeUInt32LE(werte.length * b, o + 28);
  werte.forEach((v, i) => (art === 3 ? d.writeFloatLE(v, o + 32 + i * 4) : d.writeIntLE(Math.round(v * (2 ** (bits - 1) - 1)), o + 32 + i * b, b)));
  return d.buffer.slice(d.byteOffset, d.byteOffset + d.length);
}
for (const [bits, art] of [[16, 1], [24, 1], [32, 1], [32, 3]]) {
  const r = L.parseWav(wav(bits, art, 1, [0, .5, -.5, 1])); assert.equal(r.rate, RATE);
  [0, .5, -.5, 1].forEach((v, i) => assert.ok(Math.abs(r.data[i] - v) < .001, bits + " Bit"));
}
const s = L.parseWav(wav(16, 1, 2, [.5, 0, .2, .4], 18));                      // zwei Kanäle, vorher ein fremder Abschnitt
assert.equal(s.data.length, 2); assert.ok(Math.abs(s.data[0] - .25) < .001 && Math.abs(s.data[1] - .3) < .001);
const gut = wav(16, 1, 1, [0, .5]);
for (const x of [new ArrayBuffer(0), new Uint8Array([1, 2, 3]).buffer, gut.slice(0, 30), Buffer.from("ID3 kein WAV, sondern etwas ganz anderes als Ton").buffer.slice(0, 48)]) {
  let r = null; try { r = L.parseWav(x); } catch (e) { r = null; }
  assert.ok(!r || r.data.length <= 2, "kaputte Daten ergeben nie erfundenen Ton");
}
""")

    def test_baender_pausen_und_betonung(self):
        """Tiefen, Mitten und Höhen kommen aus dem Ton. Was in der Aufnahme fehlt, wird nicht hochgezogen."""
        self.node(r"""
const pause = [.4, 0, 1];
for (const [f, stark, ...schwach] of [[150, "low", "mid", "high"], [1000, "mid", "low", "high"], [6000, "high", "low", "mid"]]) {
  const s = L.analyse(ton([pause, [.5, .4, f], pause]), RATE);
  assert.ok(im(s, stark, .55, .85) > .6, f + " Hz: " + stark + " " + im(s, stark, .55, .85));
  for (const k of schwach) assert.ok(im(s, k, .55, .85) < im(s, stark, .55, .85) * .75, f + " Hz: " + k + " " + im(s, k, .55, .85));
  // Keine erfundenen Höhen. Bei 1000 Hz lässt das Filter (24 dB je Oktave ab 2600 Hz) noch einen kleinen Rest durch.
  if (stark !== "high") assert.ok(im(s, "high", .55, .85) < (f < 500 ? .01 : .25), f + " Hz: high " + im(s, "high", .55, .85));
  assert.ok(im(s, "level", .1, .35) < .01 && im(s, "level", 1.2, 1.3) < .05, "Pausen sind still");
}
// Nur Stille und nur leises Rauschen: keine Bewegung, keine Silben
let r = 1; const rausch = Float32Array.from({ length: RATE }, () => { r = (r * 16807) % 2147483647; return (r / 2147483647 - .5) * .002; });
for (const x of [new Float32Array(RATE), rausch]) { const s = L.analyse(x, RATE); assert.deepEqual(s.hits, []); assert.ok(Math.max(...s.level) < .1, "Rauschen " + Math.max(...s.level)); }
// Fünf gleich laute Silben, die vierte betont: genau fünf Impulse an den richtigen Stellen, der vierte am stärksten
const silben = []; for (let i = 0; i < 5; i++) silben.push([.18, 0, 1], [.16, i === 3 ? .6 : .25, 500]);
const s = L.analyse(ton(silben), RATE);
assert.equal(s.hits.length, 5);
s.hits.forEach((h, i) => assert.ok(Math.abs(h.t - (.18 + i * .34)) < .05, "Silbe " + i + " bei " + h.t));
assert.ok(s.hits.every((h, i) => i === 3 || h.s < s.hits[3].s - .1), JSON.stringify(s.hits));
// Langsamer gesprochen heißt weniger Impulse je Sekunde, leise heißt weniger Bewegung
const tempo = (p) => { const t = []; for (let i = 0; i < 6; i++) t.push([p, 0, 1], [p, .4, 500]); const x = L.analyse(ton(t), RATE); return x.hits.length / x.length; };
assert.ok(tempo(.12) > tempo(.3) * 1.8);
const laut = L.analyse(ton([pause, [.5, .5, 500]]), RATE), leise = L.analyse(ton([pause, [.5, .03, 500]]), RATE);
assert.ok(im(leise, "level", .6, .85) < im(laut, "level", .6, .85) * .85);
""")

    def test_abspieluhr(self):
        """Immer an der Position des Players: Pause, Ende, Tempo, Stummschaltung und Sprünge."""
        self.node(r"""
let ms = 0; const p = { currentTime: 0, paused: false, ended: false, volume: 1, muted: false, playbackRate: 1 };
const silben = []; for (let i = 0; i < 10; i++) silben.push([.2, 0, 1], [.2, .4, 500]);
const spur = L.analyse(ton(silben), RATE), f = L.createFollower(p, () => ms);
assert.equal(f.read(), null); f.play(spur);
assert.equal(f.read().level, 0, "vor dem ersten Ton still");
p.currentTime = 1.1; assert.equal(f.read().t, 1.1);
ms += 50; assert.ok(Math.abs(f.read().t - 1.15) < 1e-9, "zwischen zwei Meldungen vorausgerechnet");
ms += 5000; assert.ok(Math.abs(f.read().t - 1.22) < 1e-9, "hängt der Player, läuft der Orb höchstens 0,12 s voraus");
p.playbackRate = 2; p.currentTime = 1.3; f.read(); ms += 30; assert.ok(Math.abs(f.read().t - 1.36) < 1e-9); p.playbackRate = 1;
p.paused = true; assert.deepEqual([f.read().level, f.read().hits.length], [0, 0]); p.paused = false;
// Jede Silbe genau einmal, auch bei vielen Bildern. Nach einem Sprung wird nichts nachgeholt, zurück zählt neu.
p.currentTime = 0; f.play(spur); let n = 0;
for (let t = .01; t < 2; t += .01) { p.currentTime = t; n += f.read().hits.length; }
assert.equal(n, spur.hits.filter((h) => h.t <= 1.99).length);
p.currentTime = 3.95; assert.ok(f.read().hits.length <= 1);
p.currentTime = .1; f.read(); n = 0; for (let t = .11; t < 1; t += .01) { p.currentTime = t; n += f.read().hits.length; }
assert.ok(n >= 2);
p.muted = true; p.currentTime = 1.1; assert.equal(f.read().level, 0); p.muted = false;
p.ended = true; assert.equal(f.read(), null); p.ended = false;
f.stop(); assert.equal(f.read(), null); f.play(undefined); assert.equal(f.read(), null, "ohne Auswertung keine Bewegung");
""")

    def test_eine_schleife_pausen_und_aufraeumen(self):
        self.node(r"""
const w = welt(), gezeichnet = [], o = L.create(w.canvas, { win: w.win, drawn: (x) => gezeichnet.push(x) });
assert.deepEqual([o.renderer, w.ersetzt, o.drawing], ["2d", true, true], "ohne WebGL zeichnet der 2D-Ersatz");
w.laufe(5); assert.deepEqual(gezeichnet, [true]);
for (let i = 0; i < 5; i++) { o.run(true); o.set({ state: "thinking" }); }
assert.equal(w.offen.size, 1);
const steht = (grund) => { const n = o.stats().frames; assert.deepEqual([w.offen.size, o.drawing], [0, false], grund); w.laufe(3); assert.equal(o.stats().frames, n, grund); };
o.run(false); steht("zugeklappt"); o.run(true); assert.equal(w.offen.size, 1);
w.win.document.hidden = true; w.ereignis("doc.visibilitychange"); steht("Tab im Hintergrund");
w.win.document.hidden = false; w.ereignis("doc.visibilitychange"); assert.equal(w.offen.size, 1);
w.sicht([{ target: w.ziel, isIntersecting: false }]); steht("nicht im Bild"); w.sicht([{ target: w.ziel, isIntersecting: true }]);
w.laufe(3); assert.equal(w.offen.size, 1);
assert.ok(w.horcher > 4); o.destroy(); o.destroy();
assert.deepEqual([w.horcher, w.wach, w.offen.size, o.drawing], [0, 0, 0, false], "nichts bleibt zurück");
o.run(true); w.sicht([]); w.laufe(2); assert.equal(w.offen.size, 0, "nach dem Abbau startet nichts mehr");
// Viele Auf- und Abbauten hintereinander
const v = welt(); for (let i = 0; i < 30; i++) { const x = L.create(v.canvas, { win: v.win }); v.laufe(2); x.destroy(); }
assert.deepEqual([v.horcher, v.wach, v.offen.size], [0, 0, 0]);
// Kaputter Shader: kein Absturz, sondern der Ersatz
const k = welt({ webgl: { createShader() { throw new Error("x"); }, isContextLost: () => false } });
const kaputt = L.create(k.canvas, { win: k.win }); k.laufe(3); assert.equal(kaputt.renderer, "2d"); kaputt.destroy();
""")

    def test_bewegung_nur_aus_echten_quellen(self):
        self.node(r"""
const summe = (o) => Object.values(o.stats().audio).reduce((a, b) => a + b, 0);
// Sprechen ohne Ton: nichts. Andere Zustände lesen die Sprachspur nicht.
const w = welt(); let ton1 = null, gelesen = 0, pegel = 0;
const o = L.create(w.canvas, { win: w.win, voice: () => { gelesen++; return ton1; }, level: () => pegel });
o.set({ state: "speaking" }); w.laufe(60); assert.deepEqual([summe(o), o.stats().pulses], [0, 0]); assert.ok(gelesen > 50);
ton1 = { level: 1, low: .8, mid: .5, high: .2, hits: [] }; w.laufe(20);
let a = o.stats().audio; assert.ok(a.level > .95 && a.low > .75 && a.mid > .45 && a.high > .15 && a.high < .21);
ton1 = { ...ton1, hits: [.9] }; w.laufe(1); ton1.hits = []; w.laufe(3); assert.equal(o.stats().pulses, 1);
ton1 = null; w.laufe(1); assert.ok(o.stats().audio.level > .5, "klingt weich aus statt abzubrechen"); w.laufe(180); assert.ok(summe(o) < .01);
for (const s of ["idle", "thinking", "working", "approval", "error", "offline", "unsinn"]) {
  o.set({ state: s }); gelesen = 0; pegel = 1; ton1 = { level: 1, low: 1, mid: 1, high: 1, hits: [1] }; w.laufe(30);
  assert.deepEqual([gelesen, o.stats().pulses, summe(o) < .01], [0, 0, true], s);
}
assert.equal(o.stats().state, "idle", "unbekannte Zustände gelten als Ruhe");
o.set({ state: "listening" }); pegel = 0; w.laufe(30); assert.ok(summe(o) < .01); pegel = .8; w.laufe(60); assert.ok(o.stats().audio.level > .7);
// Zeiger: kommt begrenzt entgegen, kehrt zurück, Berührung zählt nur auf der Fläche
o.set({ state: "idle" }); w.ereignis("win.pointermove", { clientX: 260, clientY: 200 }); w.laufe(90);
let s = o.stats(); assert.ok(s.near > .9 && s.off[0] > .005 && Math.hypot(...s.off) < .08, JSON.stringify(s.off));
w.ereignis("win.blur"); w.laufe(240); s = o.stats(); assert.ok(s.near < .01 && Math.hypot(...s.off) < .01);
w.ereignis("win.pointermove", { pointerType: "touch", clientX: 200, clientY: 200 }); w.laufe(30); assert.ok(o.stats().near < .01);
o.destroy();
// Weniger Bewegung: kein Folgen, keine Impulse, deutlich weniger Bilder. Die Lautstärke bleibt als Helligkeit sichtbar.
const r = welt({ ruhig: true }), p = L.create(r.canvas, { win: r.win, voice: () => ({ level: 1, low: 1, mid: 1, high: 1, hits: [1] }) });
p.set({ state: "speaking" }); p.pulse(1); r.ereignis("win.pointermove", { clientX: 200, clientY: 200 }); r.laufe(120);
s = p.stats(); assert.deepEqual([s.pulses, s.near, s.off], [0, 0, [0, 0]]); assert.ok(s.frames < 35, "Bilder: " + s.frames); assert.ok(s.audio.level > .9);
p.destroy();
""")


class Datei(unittest.TestCase):
    def test_lokal_ohne_fremde_teile(self):
        t = JS.read_text(encoding="utf-8")
        code = re.sub(r"(?m)(^|\s)//[^\n]*", "", t)
        for verboten in ("http:", "https:", "import ", "import(", "fetch(", "XMLHttpRequest", "WebSocket", "eval(", "new Function", "innerHTML",
                         "localStorage", "getUserMedia", "createMediaElementSource", "AudioContext", ".destination", ".src =", "document.cookie"):
            self.assertNotIn(verboten, code, verboten)
        # Horcht nur: kein Ereignis wird abgefangen (preventDefault nur beim verlorenen Grafikkontext)
        self.assertEqual(re.findall(r".*preventDefault.*", code), re.findall(r'.*"webglcontextlost".*', code))
        self.assertNotIn("stopPropagation", code)
        self.assertEqual(code.count("requestAnimationFrame("), 2)
        # Zufall nur für die Startform, nie für eine Bewegung
        self.assertEqual(code.count("Math.random"), 1)
        self.assertIn("opt.seed === undefined ? Math.random()", code)
        self.assertEqual([hex(ord(c)) for c in t if c != "\n" and unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp", "Co", "Cn")], [])
        self.assertFalse({chr(0x2013), chr(0x2014)} & set(t))


if __name__ == "__main__":
    unittest.main()
