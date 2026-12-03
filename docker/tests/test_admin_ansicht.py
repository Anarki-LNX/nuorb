"""Oberfläche des Panels (Auftrag 005): Standard/Experte, vollständige Navigation, Einstellungen, Direktlinks und ruhender Orb.

Führt Ausschnitte aus den echten Dateien mit node aus. Aussehen und Bedienung im Browser prüft es nicht."""
from __future__ import annotations

import re
import shutil
import subprocess
import unittest

from _lade import APP, SRC

ADMIN = (SRC / "admin/static/admin.js").read_text(encoding="utf-8")
HTML = (SRC / "admin/static/index.html").read_text(encoding="utf-8")
CSS = (SRC / "admin/static/admin.css").read_text(encoding="utf-8")
EXTRA = (APP / "pages/admin-extra.js").read_text(encoding="utf-8")
ORB = SRC / "ui/static/orb.js"
NODE = shutil.which("node")


def teil(text: str, von: str, bis: str) -> str:
    i = text.index(von)
    return text[i:text.index(bis, i)]


@unittest.skipUnless(NODE, "node nicht installiert")
class Logik(unittest.TestCase):
    def node(self, code: str) -> None:
        p = subprocess.run([str(NODE), "-"], input='const assert = require("assert");\n(async () => {\n' + code +
                           "\nconsole.log('fertig');\n})().catch((e) => { console.error(e); process.exit(1); });",
                           capture_output=True, text=True, timeout=60)
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "fertig"), p.stdout + p.stderr)

    def navigation(self, gespeichert: str, pruefung: str) -> None:
        """VIEWS, Zusatzansichten und Navigation aus den echten Dateien, ohne Anzeige."""
        render = re.sub(r"render: (\(v\) => .*?viewHome\(v\)\)|\w+)( \},)", r"render: null\2", teil(ADMIN, "const VIEWS = [", "\n];") + "\n];")
        extra = re.sub(r'render: page\("[a-z-]+"\)', "render: null", teil(EXTRA, "window.NUORB_HIDE_VIEWS =", "\n  ];") + "\n  ];")
        self.node("const window = {}, localStorage = { getItem: () => { " + gespeichert + " } };\n" + extra + "\n" + render + "\n" +
                  teil(ADMIN, "function allViews()", "// Zwei Navigationen") + teil(ADMIN, "const NAV_STANDARD", "const groupOf") + pruefung)

    def test_standard_ist_vorgabe(self):
        for wert in ("return null;", 'return "";', 'return "kaputt";', 'return "standard";', 'throw new Error("gesperrt");'):
            self.navigation(wert, """
                assert.equal(mode, "standard");
                assert.deepEqual(navGroups().flatMap(([, v]) => v.map((x) => x.label)),
                  ["Übersicht", "Gespräche", "Aufgaben", "Projekte", "Smart Home", "Einstellungen"]);""")

    def test_experte_zeigt_wirklich_alles(self):
        self.navigation('return "expert";', """
            assert.equal(mode, "expert");
            const ids = () => navGroups().flatMap(([, v]) => v.map((x) => x.id));
            assert.deepEqual([...ids()].sort(), allViews().map((v) => v.id).sort());
            assert.equal(new Set(ids()).size, ids().length);
            for (const id of ["modell", "anbieter", "ki-zugaenge", "regeln", "werkzeuge", "schluessel", "dienste", "protokolle", "sicherungen", "koppeln"])
              assert(ids().includes(id), id);
            // Auch eine Ansicht, die in keiner Liste steht, fehlt nie
            window.NUORB_EXTRA_VIEWS.push({ id: "neu", group: "Neu", label: "Neu", after: "ueber" });
            assert(ids().includes("neu"));""")

    def test_orb_zeichnet_nur_sichtbar_und_eingeschaltet(self):
        self.node("const src = require('fs').readFileSync(" + repr(str(ORB)) + """, "utf8");
            let bilder = [], sicht = null; const horcher = {};
            const ctx = new Proxy({}, { get: (t, k) => (k in t ? t[k] : /Gradient/.test(String(k)) ? () => ({ addColorStop() {} }) : () => {}), set: (t, k, v) => { t[k] = v; return true; } });
            const huelle = { dataset: {}, style: { setProperty() {} } };
            const canvas = { id: "orb", dataset: {}, style: {}, width: 1, height: 1, clientWidth: 100, clientHeight: 100, closest: () => huelle, addEventListener() {},
              getBoundingClientRect: () => ({ width: 100, height: 100 }), getContext: (a) => (a === "2d" ? ctx : null), replaceWith() {}, cloneNode() { return canvas; }, parentElement: huelle, parentNode: huelle };
            const document = { hidden: false, getElementById: () => canvas, querySelector: () => huelle, addEventListener: (n, f) => { horcher[n] = f; }, createElement: () => canvas, documentElement: huelle };
            const window = { devicePixelRatio: 1, addEventListener() {}, matchMedia: () => ({ matches: false, addEventListener() {} }), document };
            class IO { constructor(f) { sicht = f; } observe() {} disconnect() {} }
            window.IntersectionObserver = IO;
            const raf = (f) => bilder.push(f), caf = () => { bilder = []; };
            window.requestAnimationFrame = raf; window.cancelAnimationFrame = caf;
            new Function("window", "document", "requestAnimationFrame", "cancelAnimationFrame", "IntersectionObserver", "ResizeObserver", "matchMedia", "devicePixelRatio", "performance", "navigator", src)
              (window, document, raf, caf, IO, class { observe() {} }, window.matchMedia, 1, performance, {});
            const O = window.Orb; let t = 0;
            const bild = () => { const b = bilder; bilder = []; t += 40; b.forEach((f) => f(t)); };
            assert(O && typeof O.run === "function");
            bild(); assert(bilder.length === 1, "läuft, genau eine Schleife");
            O.run(true); O.set({ state: "idle" }); assert.equal(bilder.length, 1, "nie zwei Schleifen");
            O.run(false); bild(); bild(); assert.equal(bilder.length, 0, "ausgeschaltet"); assert.equal(O.drawing, false);
            O.set({ state: "thinking" }); bild(); assert.equal(bilder.length, 0, "ein Zustand schaltet ihn nicht ein");
            O.run(true); assert.equal(bilder.length, 1); assert.equal(O.drawing, true);
            sicht([{ target: canvas, isIntersecting: false }]); bild(); bild(); assert.equal(bilder.length, 0, "nicht im Bild");
            sicht([{ target: canvas, isIntersecting: true }]); assert.equal(bilder.length, 1);
            document.hidden = true; horcher.visibilitychange && horcher.visibilitychange(); bild(); bild(); assert.equal(bilder.length, 0, "Tab im Hintergrund");
            document.hidden = false; horcher.visibilitychange(); assert.equal(bilder.length, 1);""")


class Text(unittest.TestCase):
    def test_modus_ist_nur_darstellung(self):
        self.assertIn('<div id="shell" data-orb="css" data-state="idle" data-auth="unknown" data-mode="standard">', HTML)
        kopf = teil(HTML, 'class="topbar"', 'class="page-head"')
        for x in ('data-setmode="standard"', 'data-setmode="expert"', 'id="orbSlot"'):
            self.assertIn(x, kopf)
        fn = teil(ADMIN, "function setMode(m)", "\n}")
        for verboten in ("api(", "fetch(", "/api/"):
            self.assertNotIn(verboten, fn)
        # Kein Aufruf an den Server kennt den Modus, er ändert keine Rechte und keine Anfragen
        self.assertNotRegex(ADMIN, r"body: \{[^}]*\bmode: mode\b|headers[^\n]*MODE_KEY")
        for p in (APP / "admin_main.py", SRC / "admin/server.py", APP / "tasks_api.py"):
            self.assertNotIn("nuorb-admin-mode", p.read_text(encoding="utf-8"))
        # Nie per CSS versteckt: Warnungen, Freigaben und Hinweise gelten in beiden Modi
        for regel in re.findall(r"[^{}]*\[data-mode=[^{}]*\{[^}]*\}", CSS):
            self.assertNotIn("display: none", regel)

    def test_einstellungen_aendern_nur_die_coding_rolle(self):
        fn = teil(ADMIN, "async function viewSettings(view)", "/* ------------------------------------------------------------ Uebersicht (Experte)")
        speichern = fn[fn.index('$("#setSave", view).onclick'):]
        self.assertLess(speichern.index('await api("/api/providers")'), speichern.index('"/api/providers/routing"'))
        self.assertIn("Object.fromEntries(now.roles.filter((r) => r.rule).map((r) => [r.role, r.rule]))", speichern)
        self.assertIn("body: { roles, fallback: now.fallback, confirm_cloud: false }", speichern)
        self.assertNotIn("confirm_cloud: true", fn)
        self.assertNotIn("/api/providers/key", fn)
        self.assertIn("p.targets.filter((t) => !t.cloud || t.id === (rule || {}).target)", fn)
        self.assertIn('${all.filter((v) => !used.has(v.id)).map((v) => link(v.id)).join("")}', fn)   # kein Bereich geht verloren

    def test_direktlink_und_alte_antwort(self):
        self.assertIn("if (current) show(hashView() || current);", ADMIN)
        self.assertIn('if (current !== "uebersicht" || mode !== "expert") return;', ADMIN)
        self.assertIn('if (current !== "uebersicht" || mode === "expert") return;', ADMIN)

    def test_angedockt_verdeckt_nichts(self):
        self.assertRegex(CSS, r'@media \(min-width: 1181px\) \{\s*:root:has\(#shell\[data-dock="docked"\]\[data-auth="in"\]\) \{ --dock-w: 420px; \}')
        self.assertRegex(CSS, r"padding-right: var\(--dock-w\)")
        self.assertIn('win.matchMedia("(max-width: 1180px)")', (APP / "pages/orb-panel.js").read_text(encoding="utf-8"))
        self.assertIn("right: var(--dock-w, 0px)", (SRC / "admin/static/donate.css").read_text(encoding="utf-8"))

    def test_schutz_bleibt(self):
        server = (SRC / "admin/server.py").read_text(encoding="utf-8")
        self.assertIn('resp.headers["Permissions-Policy"] = "microphone=(self), camera=(), geolocation=()"', server)
        self.assertIn("\"default-src 'self'; img-src 'self' data:; style-src 'self'; \"", server)
        self.assertNotIn("unsafe-inline", server)
        self.assertNotRegex(HTML, r"\sstyle=|\son[a-z]+=|https?://(?!github\.com|www\.paypal|paypal)")

    def test_neue_texte_auf_englisch(self):
        en = (SRC / "admin/static/i18n-en.js").read_text(encoding="utf-8")
        for t in ("Gespräche", "Einstellungen", "Experte", "Projektaufgabe", "Allgemeine Aufgabe", "Ohne Projekt", "Weitere Bereiche",
                  "Bestätigungen sind ausgeschaltet. NUORB fragt vor gefährlichen Aktionen nicht nach.", "Zeit überschritten"):
            self.assertIn(f' "{t}": "', en, t)
        zeilen = re.findall(r'(?m)^ ("(?:[^"\\]|\\.)*"):', en)
        self.assertEqual(len(zeilen), len(set(zeilen)), "kein Schlüssel doppelt")


if __name__ == "__main__":
    unittest.main()
