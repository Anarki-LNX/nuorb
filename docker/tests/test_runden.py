"""Rundenzeiten der Sprachoberfläche (M42-01): Logik in ui/static/runden.js, Tests mit node (ohne Browser).

Ohne node werden die JS-Tests übersprungen. Die Einbindungsprüfungen (Reihenfolge der Skripte, Haken in app.js,
keine Speicherung) sind reine Textprüfungen und laufen immer.
"""
import re
import shutil
import subprocess
import unittest
from pathlib import Path

HIER = Path(__file__).resolve().parent
STATIC = HIER.parent / "src/ui/static"
QUELLE = HIER.parent.parent / "nuorb-ui/static"   # nur im privaten Projekt vorhanden
NODE = shutil.which("node")


class RundenLogik(unittest.TestCase):
    @unittest.skipUnless(NODE, "node nicht installiert: Logiktests von runden.js laufen nur mit node")
    def test_node_suite(self):
        p = subprocess.run([NODE, str(HIER / "runden_test.js"), str(STATIC / "runden.js")], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertRegex(p.stdout, r"\n(\d+)/\1\n$")  # alle bestanden


class Einbindung(unittest.TestCase):
    def setUp(self):
        self.app = (STATIC / "app.js").read_text(encoding="utf-8")
        self.html = (STATIC / "index.html").read_text(encoding="utf-8")
        self.mod = (STATIC / "runden.js").read_text(encoding="utf-8")

    def test_skript_vor_app_js_und_nur_eigene_quelle(self):
        # CSP der Oberfläche erlaubt script-src 'self': eigene Datei, kein Inline, kein Fremdhost
        self.assertIn('<script src="runden.js"></script>', self.html)
        self.assertLess(self.html.index("runden.js"), self.html.index('src="app.js"'))

    def test_build_kennung_umfasst_alle_eingebundenen_dateien(self):
        # Review 3b X8: sonst bleibt die Kennung gleich, wenn sich nur diese Datei ändert, und die App lädt sich nicht neu
        dateien = set(re.findall(r'<(?:script src|link rel="stylesheet" href)="([^"?]+)"', self.html))
        self.assertIn("runden.js", dateien)
        server = (STATIC.parent / "server.py").read_text(encoding="utf-8")
        m = re.search(r"_BUILD_FILES = \((.*?)\)", server, re.S)
        self.assertIsNotNone(m)
        self.assertEqual(dateien - set(re.findall(r'"([^"]+)"', m.group(1))), set())

    def test_keine_speicherung_und_kein_netz(self):
        # Nur Arbeitsspeicher: weder localStorage noch Netz noch Cookies im Modul
        code = re.sub(r"/\*.*?\*/|//[^\n]*", "", self.mod, flags=re.S)  # Kommentare dürfen die Wörter nennen
        for verboten in ("localStorage", "sessionStorage", "indexedDB", "fetch(", "XMLHttpRequest", "sendBeacon", "document.cookie", "WebSocket"):
            self.assertNotIn(verboten, code, verboten)
        self.assertNotIn("TM.lesen", self.app)           # app.js liest nie aus
        self.assertNotRegex(self.app, r"store\.set\([^)]*(runden|TM)")
        self.assertNotRegex(self.app, r"clog\([^)]*TM\.")  # nichts ins Server-Journal

    def test_haken_in_app_js(self):
        a = self.app
        for muster in (
            r'TM\.begin\("sprache"', r'TM\.begin\("text"\)', r'rec\.endT = performance\.now\(\)',
            r'TM\.mark\(rid, "upload_start"\)', r'TM\.mark\(rid, "stt_done"\)', r'TM\.sttMs\(rid, d\.ms\)',
            r'TM\.route\(rid, "modell"\)', r'TM\.route\(rid, "direkt"\)', r'TM\.mark\(rid, "ttft"\)',
            r'TM\.mark\(item\.rid, "tts_req"\)', r'TM\.mark\(item\.rid, "tts_resp"\)',
            r'player\.onplaying = ', r'TM\.abortAll\(keepRid\)', r'TM\.finish\(rid',
        ):
            self.assertRegex(a, muster)
        # TTFA aus dem Wiedergabe-Ereignis, nicht aus dem play()-Aufruf
        self.assertNotRegex(a, r'player\.play\(\)[^;\n]*play_start')

    def test_saetze_der_runde_tragen_die_runde(self):
        a = self.app
        i = a.index("async function streamRun")
        lauf = a[i:i + 9000]
        self.assertNotRegex(lauf, r"speech\.say\([^,()]*(\([^()]*\))?[^,()]*\);\s*spoken")  # kein say() ohne rid beim Schneiden
        self.assertIn("speech.say(rest.slice(0, cut), rid)", lauf)
        self.assertIn("speech.say(rest, rid)", lauf)

    def test_kopie_gleich_quelle(self):
        if not QUELLE.is_dir():
            self.skipTest("nuorb-ui/ gibt es nur im privaten Projekt")
        for n in ("app.js", "runden.js", "index.html"):
            self.assertEqual((STATIC / n).read_bytes(), (QUELLE / n).read_bytes(), n + " weicht von nuorb-ui/static ab (prepare-src.py)")

    def test_kein_service_worker_der_eine_liste_braucht(self):
        for p in STATIC.iterdir():
            if p.suffix in (".js", ".html"):
                self.assertNotRegex(p.read_text(encoding="utf-8"), r"serviceWorker\.register", p.name)


if __name__ == "__main__":
    unittest.main()
