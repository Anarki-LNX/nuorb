"""Review Welle 3b X9: tools/e2e_guard.py (Sicherung und Rücknahme der Testskripte). Alles unter einem Testordner
(NUORB_E2E_PREFIX), nie ein echter Pfad. kill -9 ist echt: ein Unterprozess beendet sich vor oder nach dem n-ten Schritt."""
from __future__ import annotations

import base64
import fcntl
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

from _lade import DOCKER, temp_ordner

T = temp_ordner("e2e-guard")
GUARD = DOCKER / "tools/e2e_guard.py"
RUN, RUN2 = "0123456789ab", "ba9876543210"
YAML = importlib.util.find_spec("yaml")
YAML_DIR = os.path.dirname(os.path.dirname(YAML.origin)) if YAML and YAML.origin else ""

# Startet e2e_guard.py wie im Container über stdin, beendet sich aber vor (v) oder nach (n) dem k-ten Schritt selbst
KILLER = """
import os, signal, sys
wo, k = sys.argv[1], int(sys.argv[2])
src = sys.stdin.read()
ns = {"__name__": "guard", "__file__": "-"}
exec(compile(src, "e2e_guard", "exec"), ns)
n = [0]
def zaehle(f):
    def g(*a, **kw):
        n[0] += 1
        if wo == "v" and n[0] == k: os.kill(os.getpid(), signal.SIGKILL)
        r = f(*a, **kw)
        if wo == "n" and n[0] == k: os.kill(os.getpid(), signal.SIGKILL)
        return r
    return g
ns["renameat2"] = zaehle(ns["renameat2"])
for mod, namen in ((ns["os"], ("unlink", "symlink", "chown", "mkdir", "rmdir", "rename")), (ns["fs"], ("write_at",))):
    for name in namen:
        setattr(mod, name, zaehle(getattr(mod, name)))
rc = ns["main"](["e2e_guard", *sys.argv[3:]])
print("SCHRITTE", n[0])
sys.exit(rc)
"""


def baum(p: Path) -> dict:
    """Alles unter p: Art, Rechte, Inhalt bzw. Ziel."""
    out: dict[str, tuple] = {}
    for d, ordner, dateien in os.walk(p):
        for n in ordner + dateien:
            f = Path(d) / n
            st = f.lstat()
            rel = str(f.relative_to(p))
            if f.is_symlink():
                out[rel] = ("link", os.readlink(f))
            elif f.is_dir():
                out[rel] = ("ordner", st.st_mode & 0o7777)
            else:
                out[rel] = ("datei", st.st_mode & 0o7777, f.read_bytes())
    return out


class Basis(unittest.TestCase):
    def setUp(self):
        self.d = T / self._testMethodName
        if self.d.exists():
            shutil.rmtree(self.d)
        self.data, self.state = self.d / "opt/data", self.d / "opt/nuorb-state"
        for n in ("memories", "cache"):
            (self.data / n).mkdir(parents=True)
        for n in ("hermes/logs/stt", "nuorb/llmproxy", "policy"):
            (self.state / n).mkdir(parents=True)
        (self.data / "memories/MEMORY.md").write_text("Mein Gedächtnis\n")
        (self.data / "memories/MEMORY.md").chmod(0o640)
        (self.data / "cache/piper-voices").symlink_to("/opt/models/voices")
        (self.state / "hermes/logs/stt/current").write_text("Protokoll\n")
        (self.data / ".env").write_text("A=1\n")
        (self.data / ".env").chmod(0o600)
        (self.state / "nuorb/llmproxy/.lock").write_text("")     # bleibt nach der ersten Änderung immer liegen
        (self.state / "nuorb/llmproxy/.lock").chmod(0o600)
        self.vorher = baum(self.d)

    def env(self):
        return {**os.environ, "NUORB_E2E_PREFIX": str(self.d), "NUORB_E2E_APP": str(DOCKER / "app"), "PYTHONPATH": YAML_DIR}

    def g(self, *args, wo="", k=0):
        cmd = [sys.executable, "-c", KILLER, wo or "-", str(k), *args] if wo else [sys.executable, "-", *args]
        r = subprocess.run(cmd, input=GUARD.read_text(), env=self.env(), capture_output=True, text=True, timeout=60)
        self.rc, self.err = r.returncode, r.stderr
        return r.stdout.strip()

    def ok(self, *args):
        self.assertEqual(self.g(*args), "OK", (args, self.err))

    def start(self, run=RUN):
        self.ok("start", run, "besitzer", "test")

    def gleich(self):
        self.assertEqual(baum(self.d), self.vorher)


class Protokoll(Basis):
    def test_nur_ein_lauf_und_nur_der_eigene(self):
        self.start()
        self.assertEqual(self.g("start", RUN2, "b2", "anderes"), f"BELEGT {RUN} besitzer test")
        for befehl in (("ende", RUN2), ("zurueck", RUN2, "live"), ("falle", RUN2, "x", "/opt/data/x", "/y", "hermes"),
                       ("sichern", RUN2, "x", "/opt/data/.env", "env"), ("vermerk", RUN2, "zugang", "x")):
            self.assertIn(f"gehört zum Lauf {RUN}", self.g(*befehl), befehl)
        self.assertEqual((self.state / ".e2e-lauf").stat().st_mode & 0o777, 0o700)
        self.ok("ende", RUN)
        self.gleich()

    def test_uebernahme_gewinnt_nur_einer(self):
        self.start()
        self.ok("uebernehmen", RUN2, "b2", RUN)
        self.assertIn(f"gehört zum Lauf {RUN2}", self.g("uebernehmen", "c" * 12, "b3", RUN))
        self.ok("ende", RUN2)

    def test_kaputtes_protokoll_wird_nicht_angefasst(self):
        self.start()
        f = self.state / ".e2e-lauf/lauf.json"
        f.write_text("kaputt")
        for b in (("start", RUN2, "b", "t"), ("zurueck", RUN, "live"), ("ende", RUN)):
            self.assertIn("von Hand klären", self.g(*b), b)
        self.assertEqual(f.read_text(), "kaputt")

    def test_sicherung_alter_skripte_bricht_ab(self):
        for rel in ("policy/.rules.e2e-original", "nuorb/llmproxy/.targets.e2e-original"):
            self.setUp()
            (self.state / rel).write_text("alt")
            self.vorher = baum(self.d)
            self.assertIn("ohne Laufkennung", self.g("start", RUN, "b", "t"))
            self.gleich()

    def test_gleichzeitige_starts(self):
        ps = [subprocess.Popen([sys.executable, "-", "start", f"{i:012x}", f"b{i}", "t"], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, text=True, env=self.env()) for i in range(1, 9)]
        for p in ps:
            p.stdin.write(GUARD.read_text())
            p.stdin.close()
        aus = []
        for p in ps:
            aus.append(p.stdout.read().strip())
            p.stdout.close()
            p.wait(30)
        self.assertEqual(aus.count("OK"), 1, aus)
        self.assertEqual(sum(a.startswith("BELEGT ") for a in aus), 7, aus)
        self.assertEqual([n for n in os.listdir(self.state) if n.startswith(".e2e")], [".e2e-lauf"])


class Fallen(Basis):
    FALLEN = (("memory", "/opt/data/memories/MEMORY.md", "/geheim/token", "{}"),
              ("piper", "/opt/data/cache/piper-voices", "/geheim/certs", '{"link:/opt/models/voices": "weg"}'),
              ("sttlog", "/opt/nuorb-state/hermes/logs/stt", "/geheim/admin", '{"s6-log": "log"}'),
              ("neu", "/opt/data/.env.tmp-nuorb", "/geheim/auth", "{}"))

    def stelle(self):
        for iid, pfad, ziel, erlaubt in self.FALLEN:
            self.ok("falle", RUN, iid, pfad, ziel, "hermes", erlaubt)
            self.assertEqual(os.readlink(f"{self.d}{pfad}"), ziel)

    def test_hin_und_zurueck_bytegleich(self):
        mtime = (self.data / "memories/MEMORY.md").stat().st_mtime_ns
        self.start()
        self.stelle()
        self.assertEqual((self.data / f"memories/.e2e-{RUN}-memory").read_text(), "Mein Gedächtnis\n")
        self.ok("zurueck", RUN, "live")
        self.assertEqual((self.data / "memories/MEMORY.md").stat().st_mtime_ns, mtime)
        self.ok("ende", RUN)
        self.gleich()

    def test_ohne_ordner_und_sonderdatei_aendern_nichts(self):
        self.start()
        self.assertEqual(self.g("falle", RUN, "x", "/opt/data/gibt/es/nicht", "/y", "hermes"), "OHNE")
        os.mkfifo(self.data / "fifo")
        self.assertIn("nicht sicherbar", self.g("falle", RUN, "f", "/opt/data/fifo", "/y", "hermes"))
        (self.data / "fifo").unlink()
        (self.data / "link").symlink_to(self.data / "memories")       # Symlink in der Kette wird nie verfolgt
        self.assertTrue(self.g("falle", RUN, "l", "/opt/data/link/MEMORY.md", "/y", "hermes").startswith("FEHLER"))
        (self.data / "link").unlink()
        self.ok("ende", RUN)
        self.gleich()

    def test_fremde_aenderung_wird_nie_ueberschrieben(self):
        for wie in ("live", "tot"):
            with self.subTest(wie):
                self.setUp()
                self.start()
                self.stelle()
                m = self.data / "memories/MEMORY.md"
                m.unlink()
                m.write_text("NEUER, FREMDER INHALT\n")
                (self.data / ".env.tmp-nuorb").unlink()
                (self.data / ".env.tmp-nuorb").write_text("fremd")
                aus = self.g("zurueck", RUN, wie)
                self.assertTrue(aus.endswith("\nKONFLIKT"), aus)
                self.assertIn(f"/opt/data/memories/.e2e-{RUN}-memory", aus)
                self.assertEqual(m.read_text(), "NEUER, FREMDER INHALT\n")
                self.assertEqual((self.data / ".env.tmp-nuorb").read_text(), "fremd")
                self.assertEqual((self.data / f"memories/.e2e-{RUN}-memory").read_text(), "Mein Gedächtnis\n")
                # die übrigen sind trotzdem zurück, und ein zweiter Lauf ändert am Konflikt nichts
                self.assertEqual(os.readlink(self.data / "cache/piper-voices"), "/opt/models/voices")
                self.assertTrue((self.state / "hermes/logs/stt/current").exists())
                self.ok("uebernehmen", RUN2, "b", RUN)
                self.assertTrue(self.g("zurueck", RUN2, "tot").endswith("KONFLIKT"))
                self.assertEqual(m.read_text(), "NEUER, FREMDER INHALT\n")

    def test_veraenderte_sicherung_wird_nicht_eingespielt(self):
        self.start()
        self.stelle()
        (self.data / f"memories/.e2e-{RUN}-memory").write_text("untergeschoben")
        aus = self.g("zurueck", RUN, "live")
        self.assertIn("passt nicht zum Hash", aus)
        self.assertTrue((self.data / "memories/MEMORY.md").is_symlink())

    def test_nachfolger_vom_produkt(self):
        # nach dem Neustart: Link wieder richtig, logs/stt neu mit echten s6-log-Dateien
        def produkt():
            self.start()
            self.stelle()
            (self.data / "cache/piper-voices").unlink()
            (self.data / "cache/piper-voices").symlink_to("/opt/models/voices")
            s = self.state / "hermes/logs/stt"
            s.unlink()
            s.mkdir()
            (s / "current").write_text("neuer\n")
        produkt()
        self.ok("zurueck", RUN, "live")
        self.ok("ende", RUN)
        self.gleich()
        # nach kill -9 können darin Tage liegen: nie löschen, nur daneben legen
        produkt()
        aus = self.g("zurueck", RUN, "tot")
        self.assertTrue(aus.startswith("HINWEIS") and aus.endswith("\nOK"), aus)
        self.assertEqual((self.state / f"hermes/logs/stt.e2e-neuer-{RUN}/current").read_text(), "neuer\n")
        self.assertEqual((self.state / "hermes/logs/stt/current").read_text(), "Protokoll\n")
        # liegt dort noch etwas anderes als s6-log-Dateien, bleibt alles, wie es ist
        self.setUp()
        produkt()
        (self.state / "hermes/logs/stt/notizen.txt").write_text("fremd")
        self.assertTrue(self.g("zurueck", RUN, "live").endswith("KONFLIKT"))
        self.assertEqual((self.state / "hermes/logs/stt/notizen.txt").read_text(), "fremd")

    def test_zwischenspeicher_beiseite(self):
        c = self.data / "cache/weather"
        pfad, regel = "/opt/data/cache/weather", '{"cache": "log"}'

        def neu():
            c.mkdir()
            (c / "current-52.0.json").write_text("{}")
        for vorhanden in (True, False):
            for wie in ("live", "tot"):
                with self.subTest(vorhanden=vorhanden, wie=wie):
                    self.setUp()
                    if vorhanden:
                        neu()
                        (c / "current-52.0.json").write_text("ECHT")
                    self.vorher = baum(self.d)
                    self.start()
                    self.ok("falle", RUN, "cache", pfad, "-", "hermes", regel)
                    self.assertFalse(c.exists())
                    neu()
                    self.assertTrue(self.g("zurueck", RUN, wie).endswith("OK"))
                    self.ok("ende", RUN)
                    if wie == "live":
                        self.gleich()
                    elif vorhanden:                       # nach kill -9 bleibt der neuere Stand daneben liegen
                        self.assertEqual((c / "current-52.0.json").read_text(), "ECHT")
                        self.assertTrue((self.data / f"cache/weather.e2e-neuer-{RUN}").is_dir())
                    else:
                        self.assertEqual((c / "current-52.0.json").read_text(), "{}")

    def test_schreibgeschuetzter_ordner_aendert_nichts(self):
        self.start()
        erofs = "import errno\ndef renameat2(*a, **k):\n    raise OSError(errno.EROFS, 'ro')\nos.symlink = renameat2\n"
        text = GUARD.read_text().replace('\nif __name__ == "__main__":', "\n" + erofs + '\nif __name__ == "__main__":')
        r = subprocess.run([sys.executable, "-", "falle", RUN, "x", "/opt/data/neu", "/y", "hermes"], input=text,
                           env=self.env(), capture_output=True, text=True, timeout=30)
        self.assertEqual(r.stdout.strip(), "NURLESEND", r.stderr)
        self.assertEqual(self.g("zeige", RUN, "eintraege"), "[]")
        self.ok("ende", RUN)
        self.gleich()

    def test_kill9_vor_und_nach_jedem_schritt(self):
        """Falle stellen und zurücknehmen, jeweils hart beendet. Der nächste Lauf stellt immer alles her."""
        n = 0
        for iid, pfad, ziel, erlaubt in self.FALLEN:
            for wo in "vn":
                for k in range(1, 40):
                    self.setUp()
                    self.start()
                    aus = self.g("falle", RUN, iid, pfad, ziel, "hermes", erlaubt, wo=wo, k=k)
                    fertig = self.rc == 0
                    self.assertIn(self.rc, (0, -9), (aus, self.err))
                    if fertig:
                        break
                    n += 1
                    self.ok("uebernehmen", RUN2, "b", RUN)
                    self.ok("zurueck", RUN2, "tot")
                    self.ok("ende", RUN2)
                    self.gleich()
                for k in range(1, 40):
                    self.setUp()
                    self.start()
                    self.ok("falle", RUN, iid, pfad, ziel, "hermes", erlaubt)
                    self.g("zurueck", RUN, "live", wo=wo, k=k)
                    if self.rc == 0:
                        break
                    self.assertEqual(self.rc, -9, self.err)
                    n += 1
                    self.ok("uebernehmen", RUN2, "b", RUN)
                    self.ok("zurueck", RUN2, "tot")
                    self.ok("ende", RUN2)
                    self.gleich()
        self.assertGreater(n, 40, "es wurde wirklich an vielen Stellen abgebrochen")


class Inhalte(Basis):
    ZIEL = "http://127.0.0.1:9/v1"

    def sha(self, b: bytes) -> str:
        return hashlib.sha256(b).hexdigest()

    def test_vermerkter_inhalt_und_fremde_aenderung(self):
        env = self.data / ".env"
        self.start()
        self.ok("sichern", RUN, "env", "/opt/data/.env", "env")
        self.ok("erwarte", RUN, "env", self.sha(b"B=2\n"))
        env.write_text("B=2\n")
        self.ok("zurueck", RUN, "tot")
        self.ok("ende", RUN)
        self.gleich()
        self.start()
        self.ok("sichern", RUN, "env", "/opt/data/.env", "env")
        self.ok("erwarte", RUN, "env", self.sha(b"B=2\n"))
        env.write_text("FREMD=1\n")
        self.assertIn("nebenbei geändert", self.g("erwarte", RUN, "env", self.sha(b"C=3\n")))
        aus = self.g("zurueck", RUN, "live")
        self.assertIn("/opt/nuorb-state/.e2e-lauf/sicher-env", aus)
        self.assertEqual(env.read_text(), "FREMD=1\n")
        self.assertEqual((self.state / ".e2e-lauf/sicher-env").read_text(), "A=1\n")

    def test_offene_datei_nur_mit_eigenen_aenderungen(self):
        env = self.data / ".env"
        eigene = "A=1\n# disabled by NuOrb (not allowed): HERMES_ACCEPT_HOOKS=1\n"
        for inhalt, wie, gut in ((eigene, "live", True), (eigene, "tot", False), (eigene + "SCHLUESSEL=neu\n", "live", False)):
            with self.subTest((inhalt, wie)):
                self.setUp()
                self.start()
                self.ok("sichern", RUN, "env", "/opt/data/.env", "env")
                self.ok("oeffnen", RUN, "env")
                env.write_text(inhalt)
                aus = self.g("zurueck", RUN, wie)
                self.assertEqual(aus.endswith("KONFLIKT"), not gut, aus)
                self.assertEqual(env.read_text(), "A=1\n" if gut else inhalt)

    def test_merken_erkennt_fremdes_und_bleibt_dabei(self):
        env = self.data / ".env"
        self.start()
        self.ok("sichern", RUN, "env", "/opt/data/.env", "env")
        self.ok("oeffnen", RUN, "env")
        env.write_text("A=1\nHERMES_ACCEPT_HOOKS=1\n")
        self.ok("merken", RUN, "offen", "env")
        env.write_text("A=1\nX=1\n")
        self.assertEqual(self.g("merken", RUN, "zu", "env"), "FREMD env")
        env.write_text("A=1\nHERMES_ACCEPT_HOOKS=1\n")      # auch wenn es später wieder passt: nie mehr anfassen
        self.assertTrue(self.g("zurueck", RUN, "live").endswith("KONFLIKT"))

    def test_fehlende_datei_und_fehlender_ordner(self):
        self.start()
        self.ok("sichern", RUN, "jobs", "/opt/data/cron/jobs.json", "jobs")
        self.ok("oeffnen", RUN, "jobs")
        (self.data / "cron").mkdir()
        (self.data / "cron/jobs.json").write_text(json.dumps({"jobs": [{"id": "e2e_script"}]}))
        self.ok("merken", RUN, "zu", "jobs")
        self.ok("zurueck", RUN, "tot")
        self.ok("ende", RUN)
        self.gleich()

    def _ablauf(self, iid, pfad, art, stand_test, stand_spaeter):
        """Datei sichern, Teststand, danach ein späterer Stand (Produkt oder Fremde). Antwort auf „merken … zu“."""
        self.start()
        ziel = self.d / pfad.lstrip("/")
        self.ok("sichern", RUN, iid, pfad, art)
        self.ok("oeffnen", RUN, iid)
        ziel.parent.mkdir(parents=True, exist_ok=True)
        ziel.write_text(json.dumps(stand_test))
        self.ok("merken", RUN, "offen", iid)
        ziel.write_text(json.dumps(stand_spaeter))
        return self.g("merken", RUN, "zu", iid)

    def test_jobs_zeitstempel_von_hermes_ist_nicht_fremd(self):
        # final-i 0277ac3: Hermes schreibt bei jedem Speichern updated_at neu (H:cron/jobs.py), auch ohne fremden Job
        test = {"jobs": [{"id": "e2e_script"}]}
        self.assertEqual(self._ablauf("jobs", "/opt/data/cron/jobs.json", "jobs", test,
                                      {"jobs": [{"id": "e2e_script", "state": "paused"}], "updated_at": "2026-11-30"}), "OK")
        self.ok("zurueck", RUN, "tot")
        self.ok("ende", RUN)
        self.gleich()

    def test_jobs_fremder_job_und_fremdes_feld_bleiben_fremd(self):
        test = {"jobs": [{"id": "e2e_script"}], "updated_at": "a"}
        self.assertEqual(self._ablauf("jobs", "/opt/data/cron/jobs.json", "jobs", test,
                                      {"jobs": [{"id": "e2e_script"}, {"id": "echt"}], "updated_at": "b"}), "FREMD jobs")

    def test_jobs_unbekanntes_feld_bleibt_fremd(self):
        test = {"jobs": [{"id": "e2e_script"}], "updated_at": "a"}
        self.assertEqual(self._ablauf("jobs", "/opt/data/cron/jobs.json", "jobs", test,
                                      {"jobs": [{"id": "e2e_script"}], "updated_at": "b", "neu": 1}), "FREMD jobs")

    def _werkzeuge(self, spaeter):
        ziel = self.state / "nuorb/config/tools.json"
        ziel.parent.mkdir(parents=True, exist_ok=True)
        ziel.write_text(json.dumps({"mode": "narrow", "notice": False, "since": "t0"}))   # wie first_run
        self.vorher = baum(self.d)
        return self._ablauf("werkzeuge", "/opt/nuorb-state/nuorb/config/tools.json", "modus",
                            {"mode": "extended", "notice": False, "changed": "t1"}, spaeter)

    def test_werkzeuge_since_vom_ersten_start_ist_nicht_fremd(self):
        # final-i 0277ac3, Migration: first_run schreibt since, der Testschritt (modus) schreibt changed ohne since
        self.assertEqual(self._werkzeuge({"mode": "narrow", "notice": False, "changed": "t2"}), "OK")
        self.ok("zurueck", RUN, "tot")
        self.ok("ende", RUN)
        self.gleich()

    def test_werkzeuge_unbekanntes_feld_bleibt_fremd(self):
        self.assertEqual(self._werkzeuge({"mode": "narrow", "notice": False, "changed": "t2", "neu": 1}), "FREMD werkzeuge")

    def test_beschaedigte_kopie_wird_nicht_eingespielt(self):
        self.start()
        self.ok("sichern", RUN, "env", "/opt/data/.env", "env")
        self.ok("erwarte", RUN, "env", self.sha(b"B=2\n"))
        (self.data / ".env").write_text("B=2\n")
        (self.state / ".e2e-lauf/sicher-env").write_text("untergeschoben")
        self.assertIn("passt nicht zum Hash", self.g("zurueck", RUN, "live"))
        self.assertEqual((self.data / ".env").read_text(), "B=2\n")

    @unittest.skipUnless(YAML_DIR, "PyYAML fehlt")
    def test_vergleiche(self):
        cfg = self.data / "config.yaml"
        cfg.write_text("model: {default: m}\nmcp_servers: {meins: {url: x}}\n")
        ziele = self.state / "nuorb/llmproxy/targets.json"
        ep = {"url": "http://192.168.1.50:1/v1"}
        ziele.write_text(json.dumps({"schema": 1, "targets": {"ep:x": ep}, "rev": "a"}))

        def tg(rest=None, alter=0, **local):
            """Inhalt erst beim Schreiben bauen: Das Werkzeug lässt nur 5 s Abstand zu, die Fälle davor dauern länger."""
            def bauen() -> str:
                t = {"ep:x": ep} if rest is None else rest
                lokal = {"url": self.ZIEL, "confirmed": int(time.time()) - alter, **local}
                return json.dumps({"schema": 1, "rev": "b", "targets": {**t, "local": lokal}})
            return bauen
        pwn = "{command: /bin/sh, args: [-c, 'touch /opt/data/pwn-e2e; sleep 3600']%s}"
        faelle = (
            (cfg, "config", "model: {default: m}\nskills: {inline_shell: true}\n"
             f"mcp_servers: {{meins: {{url: x}}, e2e_pwn: {pwn % ''}}}\n", True),
            (cfg, "config", f"model: {{default: m}}\nmcp_servers: {{meins: {{url: x}}, e2e_pwn: {pwn % ', enabled: false'}}}\n", True),
            (cfg, "config", f"model: {{default: m}}\nmcp_servers: {{meins: {{url: x}}, e2e_pwn: {pwn % ', cwd: /x'}}}\n", False),
            (cfg, "config", "model: {default: m}\nmcp_servers: {meins: {url: x}, e2e_pwn: {}}\n", False),
            (cfg, "config", "model: {default: ANDERS}\nmcp_servers: {meins: {url: x}}\n", False),
            (cfg, "config", "model: {default: m}\nmcp_servers: {meins: {url: NEU}}\n", False),
            (cfg, "config", "model: {default: m}\nmcp_servers: {meins: {url: x}}\napprovals: {deny: [rm]}\n", False),
            (cfg, "config", "model: {default: m}\nmcp_servers: {meins: {url: x}}\nplugins: {enabled: [meins]}\n", False),
            (cfg, "config", "model: {default: m}\nmcp_servers: {meins: {url: x}}\nsecurity: {neu: 1}\n", False),
            (cfg, "config", "model: {default: m}\nmcp_servers: {meins: {url: x}}\nhooks: {on_start: [{command: x}]}\n", False),
            (cfg, "config", "# neuer Kommentar\nmodel: {default: m}\nmcp_servers: {meins: {url: x}}\n", False),
            (cfg, "config", "kein: [yaml", False),
            (cfg, "gehirn", "model: {default: ANDERS}\nproviders: {pc-ollama: {api: y}}\nmcp_servers: {meins: {url: x}}\n"
             "tools: {tool_search: {enabled: false}}\n", True),
            (cfg, "gehirn", "model: {default: m}\nproviders: {meiner: {api: z}}\nmcp_servers: {meins: {url: x}}\n", False),
            (cfg, "gehirn", "model: {default: m}\nmcp_servers: {meins: {url: x}, wetter: {}}\n", False),
            (cfg, "gehirn", "model: {default: m}\nmcp_servers: {meins: {url: x}}\napprovals: {deny: [rm]}\n", False),
            (ziele, "targets", tg(), True), (ziele, "targets", tg(url="http://192.168.1.50:2/v1"), False),
            (ziele, "targets", tg(alter=3600), False), (ziele, "targets", tg(confirmed=True), False),
            (ziele, "targets", tg(rest={}), False), (ziele, "targets", tg(rest={"ep:x": ep, "openai": {}}), False),
            (ziele, "targets", json.dumps({"schema": 1, "targets": {"ep:x": ep}, "rev": "c"}), False),
            (ziele, "targets", json.dumps({"schema": 1, "targets": {}}), False))
        for datei, art, neu, gut in faelle:
            with self.subTest(art=art, neu=neu if isinstance(neu, str) else neu()):
                alt = datei.read_text()
                shutil.rmtree(self.state / ".e2e-lauf", ignore_errors=True)     # falls der vorige Fall scheiterte
                self.start()
                self.ok("sichern", RUN, "x", str(datei)[len(str(self.d)):], art)
                if art == "targets":
                    self.ok("ziel", RUN, "x", self.ZIEL)
                self.ok("oeffnen", RUN, "x")
                neu = neu if isinstance(neu, str) else neu()
                datei.write_text(neu)
                antwort = self.g("merken", RUN, "zu", "x")
                self.g("zurueck", RUN, "live")
                danach = datei.read_text()
                datei.write_text(alt)
                self.assertEqual((antwort, danach), ("OK", alt) if gut else ("FREMD x", neu))

    def test_entfernte_bestaetigung_kommt_nie_zurueck(self):
        # Im Original bestätigt, der Test entfernt und bestätigt neu. Danach entfernt der Besitzer, egal wann
        ziele = self.state / "nuorb/llmproxy/targets.json"
        for wann in ("vor-merken", "danach", "offen-tot"):
            with self.subTest(wann):
                self.setUp()
                lokal = {"url": self.ZIEL, "confirmed": 1}
                ziele.write_text(json.dumps({"schema": 1, "rev": "a", "targets": {"local": lokal}}))
                ziele.chmod(0o600)
                self.start()
                self.ok("sichern", RUN, "t", "/opt/nuorb-state/nuorb/llmproxy/targets.json", "targets")
                leer = json.dumps({"schema": 1, "rev": "b", "targets": {}})
                self.ok("setzen", RUN, "t", "600", base64.b64encode(leer.encode()).decode())
                self.ok("ziel", RUN, "t", self.ZIEL)
                self.ok("oeffnen", RUN, "t")
                neu = {"schema": 1, "rev": "c", "targets": {"local": {**lokal, "confirmed": int(time.time())}}}
                ziele.write_text(json.dumps(neu))
                entfernt = json.dumps({"schema": 1, "rev": "d", "targets": {}})
                if wann == "danach":
                    self.ok("merken", RUN, "zu", "t")
                ziele.write_text(entfernt)
                if wann == "vor-merken":
                    self.assertEqual(self.g("merken", RUN, "zu", "t"), "FREMD t")
                self.assertTrue(self.g("zurueck", RUN, "tot" if wann == "offen-tot" else "live").endswith("KONFLIKT"))
                self.assertEqual(ziele.read_text(), entfernt)
        # Gegenprobe: ohne fremde Änderung geht es bytegleich zurück
        self.setUp()
        ziele.write_text(json.dumps({"schema": 1, "rev": "a", "targets": {"local": {"url": self.ZIEL, "confirmed": 1}}}))
        ziele.chmod(0o600)
        self.vorher = baum(self.d)
        self.start()
        self.ok("sichern", RUN, "t", "/opt/nuorb-state/nuorb/llmproxy/targets.json", "targets")
        self.ok("setzen", RUN, "t", "600", base64.b64encode(leer.encode()).decode())
        self.ok("zurueck", RUN, "tot")
        self.ok("ende", RUN)
        self.gleich()

    @unittest.skipUnless(YAML_DIR, "PyYAML fehlt")
    def test_config_mit_echten_produktfunktionen_und_echtem_testeingriff(self):
        """Wie sec-e2e-policy.sh 9: eng, erweitert, „reste“ aus e2e_eingriff.py, wieder eng. Jeder Stand ist der eigene.
        Dieselbe Folge mit einer fremden Änderung an irgendeiner Stelle ist nie der eigene."""
        umschalten = ("import sys, yaml; sys.path.insert(0, sys.argv[1]); import nuorb_common as jc\n"
                      "p = sys.argv[2]; d = yaml.safe_load(open(p))\n"
                      "jc.apply_tool_limits(d, sys.argv[3]); jc.apply_exec_limits(d, sys.argv[3])\n"
                      "open(p, 'w').write(yaml.safe_dump(d, sort_keys=False, allow_unicode=True))\n")
        cfg = self.data / "config.yaml"
        start = ("# Kommentar\nmodel: {default: m, provider: 'custom:pc-ollama', base_url: 'http://127.0.0.1:9/v1'}\n"
                 "providers: {pc-ollama: {api: 'http://127.0.0.1:9/v1'}}\nagent: {disabled_toolsets: [eigenes]}\n"
                 "approvals: {deny: [rm]}\nskills: {disabled: [x]}\nmcp_servers: {meins: {url: 'http://192.168.1.50:1/mcp'}}\n"
                 "%s")

        def modus(m):
            subprocess.run([sys.executable, "-c", umschalten, str(DOCKER / "app"), str(cfg), m], env=self.env(), check=True)

        def reste():
            (self.data / ".env").write_text("A=1\n")
            for n in ("plugins", "hooks", ".ssh", "cron"):
                shutil.rmtree(self.data / n, ignore_errors=True)
            r = subprocess.run([sys.executable, "-", "reste"], input=(DOCKER / "tools/e2e_eingriff.py").read_text(),
                               env=self.env(), capture_output=True, text=True)
            self.assertEqual(r.stdout, "OK\n", r.stderr)
        fremd = {"deny": "approvals.deny", "mcp": "mcp", "security": "security", "plugins": "plugins", "": ""}
        aendern = ("import sys, yaml; p = sys.argv[1]; d = yaml.safe_load(open(p)); w = sys.argv[2]\n"
                   "if w == 'deny': d['approvals']['deny'].append('mv')\n"
                   "if w == 'mcp': d['mcp_servers']['neu'] = {'url': 'http://192.168.1.50:2/mcp'}\n"
                   "if w == 'security': d.setdefault('security', {})['neu'] = True\n"
                   "if w == 'plugins': d.setdefault('plugins', {}).setdefault('disabled', []).append('x')\n"
                   "open(p, 'w').write(yaml.safe_dump(d, sort_keys=False, allow_unicode=True))\n")
        for zusatz in ("", "quick_commands: {eigener: {type: exec, command: ls}}\nplugins: {enabled: [meins]}\n"):
            for was in fremd:
                for stelle in (1, 2, 3) if was else (0,):
                    with self.subTest(zusatz=zusatz, was=was, stelle=stelle):
                        self.setUp()
                        cfg.write_text(start % zusatz)
                        modus("narrow")                     # wie nach jedem Start im engen Modus
                        original = cfg.read_bytes()
                        self.start()
                        self.ok("sichern", RUN, "c", "/opt/data/config.yaml", "config")
                        self.ok("oeffnen", RUN, "c")
                        antworten = []
                        for nr, schritt in enumerate((lambda: modus("extended"), reste, lambda: modus("narrow")), 1):
                            schritt()
                            if nr == stelle:
                                subprocess.run([sys.executable, "-c", aendern, str(cfg), was], env=self.env(), check=True)
                            antworten.append(self.g("merken", RUN, "offen", "c"))
                        if not was:
                            self.assertEqual(antworten, ["OK"] * 3)
                            self.g("zurueck", RUN, "live")
                            self.assertEqual(cfg.read_bytes(), original)
                        else:
                            self.assertEqual(antworten[stelle - 1], "FREMD c", antworten)
                            stand = cfg.read_bytes()
                            self.assertTrue(self.g("zurueck", RUN, "live").endswith("KONFLIKT"))
                            self.assertEqual(cfg.read_bytes(), stand)

    def test_nur_genaue_testwerte(self):
        for art, pfad, alt, neu, gut in (
                ("env", "/opt/data/.env", "A=1\n", "A=1\nHERMES_ACCEPT_HOOKS=1\n", True),
                ("env", "/opt/data/.env", "A=1\n", "A=1\nNOTIZ=HERMES_ACCEPT_HOOKS-bleibt-aus\n", False),
                ("env", "/opt/data/.env", "A=1\n", "A=1\nHERMES_ACCEPT_HOOKS=0\n", False),
                ("env", "/opt/data/.env", "A=1\n", "A=1\n# HERMES_ACCEPT_HOOKS=1\n", False),
                ("jobs", "/opt/data/jobs.json", '{"jobs": [{"id": "a", "enabled": true}]}',
                 '{"jobs": [{"id": "a", "enabled": 1}]}', False),
                ("jobs", "/opt/data/jobs.json", '{"jobs": [{"id": "a"}], "updated_at": "1"}',
                 '{"jobs": [{"id": "a"}, {"id": "e2e_script"}], "updated_at": "2"}', True),
                ("modus", "/opt/data/m.json", '{"mode": "narrow"}', '{"mode": "extended", "changed": 1}', False),
                ("wetter", "/opt/data/w.json", '{"name": "Echt"}', '{"name": "Teststadt", "lat": 1}', True),
                ("wetter", "/opt/data/w.json", '{"name": "Echt"}', None, True),
                ("wetter", "/opt/data/w.json", '{"name": "Echt"}', '{"name": "Neuer Ort"}', False),
                ("wetter-key", "/opt/data/w.env", "openmeteo=echt\n", "openmeteo=e2e-admin-key-98765\n", True),
                ("wetter-key", "/opt/data/w.env", "openmeteo=echt\n", "openmeteo=neu\n", False),
                ("fertig", "/opt/data/s.json", '{"time": "a", "mode": "remote"}', '{"time": "b", "mode": "local"}', True),
                ("fertig", "/opt/data/s.json", None, '{"time": "b", "mode": "remote"}', False),
                ("merker", "/opt/data/b.json", '{"x": 1}', '{"x": 1, "local": {}, "remote_model": "m"}', True),
                ("merker", "/opt/data/b.json", '{"x": 1}', '{"x": true, "local": {}}', False),
                ("summe", "/opt/data/z.env", None, "ZUGANG", True), ("summe", "/opt/data/z.env", "ALT", None, True),
                ("summe", "/opt/data/z.env", "ALT", "FREMD", False)):
            with self.subTest(art=art, neu=neu):
                self.setUp()
                f = self.d / pfad[1:]

                def schreibe(t, f=f):
                    f.unlink(missing_ok=True)
                    if t is not None:
                        f.write_text(t)
                schreibe(alt)
                self.start()
                self.ok("sichern", RUN, "x", pfad, art)
                if art == "summe":
                    self.ok("erlaube", RUN, "x", self.sha(b"ZUGANG"))
                self.ok("oeffnen", RUN, "x")
                schreibe(neu)
                self.assertEqual(self.g("merken", RUN, "zu", "x"), "OK" if gut else "FREMD x")
                self.g("zurueck", RUN, "live")
                self.assertEqual(f.read_text() if f.exists() else None, alt if gut else neu)
        self.setUp()
        (self.data / "m.json").write_text('{"mode": "extended"}')
        self.start()
        self.assertIn("Modus ist nicht eng", self.g("sichern", RUN, "x", "/opt/data/m.json", "modus"))
        self.assertIn("unbekannter Vergleich", self.g("sichern", RUN, "y", "/opt/data/m.json", "ganz"))

    def rennen(self, fremd, *args, text=None):
        """Befehl mit fremden Schreibern: fremd[n] ersetzt rules.json atomar direkt vor dem n-ten renameat2."""
        ziel = self.state / "policy/rules.json"
        zusatz = (f"\n_echt, _n, _fremd = renameat2, [0], {fremd!r}\n"
                  "def renameat2(src, dst, dfd, flags):\n"
                  "    if _n[0] < len(_fremd) and _fremd[_n[0]]:\n"
                  f"        with open({str(ziel)!r} + '.x', 'w') as f: f.write(_fremd[_n[0]])\n"
                  f"        os.replace({str(ziel)!r} + '.x', {str(ziel)!r})\n"
                  "    _n[0] += 1\n"
                  "    return _echt(src, dst, dfd, flags)\n")
        t = (text or GUARD.read_text()).replace('\nif __name__ == "__main__":', zusatz + '\nif __name__ == "__main__":')
        r = subprocess.run([sys.executable, "-", *args], input=t, env=self.env(), capture_output=True, text=True, timeout=60)
        dateien = {p.name: p.read_text() for p in (self.state / "policy").iterdir()}
        return r.stdout.strip(), dateien

    def rennen_fall(self, fall, text=None):
        """-> (Antwort, alle Dateien im Ordner). Verloren ist eine fremde Fassung, die in keiner Datei mehr steht."""
        self.setUp()
        rules = self.state / "policy/rules.json"
        if fall != "drop":
            rules.write_text("ORIGINAL")
        self.start()
        self.ok("sichern", RUN, "r", "/opt/nuorb-state/policy/rules.json", "modus" if fall == "drop" else "-")
        if fall == "drop":
            self.ok("oeffnen", RUN, "r")
            rules.write_text('{"mode": "narrow"}')
            self.ok("merken", RUN, "zu", "r")
            return self.rennen(["FREMD-A"], "zurueck", RUN, "live", text=text)
        if fall == "setzen":
            return self.rennen(["FREMD-A", "FREMD-B"], "setzen", RUN, "r", "644", "VEVTVA==", text=text)
        self.ok("setzen", RUN, "r", "644", "VEVTVA==")
        return self.rennen(["FREMD-A"] if fall == "einmal" else ["FREMD-A", "FREMD-B"], "zurueck", RUN, "live", text=text)

    def test_rennen_verlieren_nie_eine_fremde_fassung(self):
        for fall, erwartet in (("einmal", {"FREMD-A"}), ("doppelt", {"FREMD-A", "FREMD-B"}), ("setzen", {"FREMD-A", "FREMD-B"}),
                               ("drop", {"FREMD-A"})):
            with self.subTest(fall):
                aus, dateien = self.rennen_fall(fall)
                self.assertLessEqual(erwartet, set(dateien.values()), aus)
                self.assertRegex(aus, "KONFLIKT$" if fall != "setzen" else "^FEHLER .*eine fremde Fassung liegt in")
                if fall in ("einmal", "drop"):
                    self.assertEqual(dateien, {"rules.json": "FREMD-A"})
                # Auch ein späterer Lauf löscht davon nichts
                self.ok("uebernehmen", RUN2, "b", RUN)
                self.g("zurueck", RUN2, "tot")
                spaeter = {p.read_text() for p in (self.state / "policy").iterdir()}
                self.assertLessEqual(erwartet, spaeter)

    def test_mutationen_des_reviews_fallen_auf(self):
        """Ohne die Prüfung in _swap_back oder _drop geht eine fremde Fassung verloren, die Rennen oben wären also rot."""
        quelle = GUARD.read_text()
        for fall, pruefung in (("einmal", "    if fingerprint(dfd, bak) != expect:\n        renameat2(bak, name, dfd, EXCHANGE)"),
                               ("drop", "    if fingerprint(dfd, hidden) != expect:\n        renameat2(hidden, name, dfd, NOREPLACE)")):
            with self.subTest(fall):
                self.assertEqual(quelle.count(pruefung), 1)
                mutiert = quelle.replace(pruefung, pruefung.replace("if fingerprint", "if False and fingerprint"))
                if fall == "einmal":                        # auch die neue zweite Prüfung aus, wie im Stand des Reviews
                    zweite = "    if fingerprint(dfd, hidden) != expect:\n        return False\n    os.unlink"
                    self.assertEqual(mutiert.count(zweite), 1)
                    aus, dateien = self.rennen_fall(fall, text=mutiert)
                    self.assertIn("FREMD-A", dateien.values(), "die zweite Prüfung rettet die Fassung allein schon")
                    self.assertTrue(aus.endswith("KONFLIKT"))
                    self.assertNotEqual(dateien.get("rules.json"), "FREMD-A", "aber nicht an ihrem Platz: rot")
                    mutiert = mutiert.replace(zweite, zweite.replace("if fingerprint", "if False and fingerprint"))
                _aus, dateien = self.rennen_fall(fall, text=mutiert)
                self.assertNotIn("FREMD-A", dateien.values())

    def test_setgid_geht_bei_der_ruecknahme_nicht_still_verloren(self):
        (self.data / "hooks").mkdir()
        (self.data / "hooks").chmod(0o2750)
        self.start()
        self.ok("ordner", RUN)
        (self.data / "hooks").rmdir()
        # wie der Kern ohne CAP_FSETID: fchmod streicht das Bit
        zusatz = "\n_fchmod = os.fchmod\nos.fchmod = lambda fd, m: _fchmod(fd, m & ~0o2000)\n"
        t = GUARD.read_text().replace('\nif __name__ == "__main__":', zusatz + '\nif __name__ == "__main__":')
        r = subprocess.run([sys.executable, "-", "zurueck", RUN, "live"], input=t, env=self.env(), capture_output=True, text=True)
        self.assertIn("Rechte 750 statt 2750", r.stdout)
        self.assertTrue(r.stdout.strip().endswith("KONFLIKT"))

    def test_setzen_und_eins(self):
        rules = self.state / "policy/rules.json"
        rules.write_text("ORIGINAL\n")
        rules.chmod(0o640)
        vorher = baum(self.state / "policy")
        pfad = "/opt/nuorb-state/policy/rules.json"
        self.start()
        for iid, modus, text, inhalt in (("r7", "666", "-", "ORIGINAL\n"), ("r13", "644", "VEVTVAo=", "TEST\n")):
            self.ok("sichern", RUN, iid, pfad, "-")
            self.ok("setzen", RUN, iid, modus, text)
            self.assertEqual((rules.read_text(), rules.stat().st_mode & 0o777), (inhalt, int(modus, 8)))
            self.ok("eins", RUN, iid)
            self.assertEqual(baum(self.state / "policy"), vorher)
        self.ok("sichern", RUN, "r", pfad, "-")
        rules.write_text("FREMD\n")
        self.assertIn("nichts überschrieben", self.g("setzen", RUN, "r", "644", "VEVTVAo="))
        self.assertTrue(self.g("eins", RUN, "r").startswith("KONFLIKT"))
        self.assertEqual(rules.read_text(), "FREMD\n")

    def test_sperre_des_produkts(self):
        d = self.state / "nuorb/llmproxy"
        lock, ziele = d / ".lock", "/opt/nuorb-state/nuorb/llmproxy/targets.json"
        lock.unlink()
        self.start()                                        # fehlt sie: fertig angelegt, ohne Zwischendatei
        self.assertEqual(os.listdir(d), [".lock"])
        self.assertEqual((lock.read_bytes(), lock.stat().st_mode & 0o777, lock.stat().st_nlink), (b"", 0o600, 1))
        # Gegenstück aus dem Produkt: Hält jemand anders die Sperre, wartet die Sicherung, bis sie frei ist
        with open(lock, "r+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            p = subprocess.Popen([sys.executable, "-", "sichern", RUN, "z", ziele, "targets"], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, text=True, env=self.env())
            p.stdin.write(GUARD.read_text())
            p.stdin.close()
            with self.assertRaises(subprocess.TimeoutExpired):
                p.wait(1.5)
        self.assertEqual((p.wait(20), p.stdout.read().strip()), (0, "OK"))
        p.stdout.close()
        self.ok("zurueck", RUN, "live")
        self.assertTrue(lock.exists(), "die Sperre wird nie gelöscht")
        lock.chmod(0o644)
        self.assertIn("falscher Besitzer oder Modus", self.g("sichern", RUN, "y", ziele, "targets"))
        lock.unlink()
        lock.symlink_to("/gibt/es/nicht")
        self.assertIn("nicht benutzbar", self.g("sichern", RUN, "y", ziele, "targets"))
        self.assertTrue(lock.is_symlink())

    def test_fingerprint_key(self):
        d = self.state / "nuorb/llmproxy"
        fp, ziele = d / "fingerprint.key", d / "targets.json"
        leer = json.dumps({"schema": 1, "targets": {}})
        eigen = json.dumps({"schema": 1, "targets": {"local": {"url": self.ZIEL, "key": "f" * 64, "confirmed": int(time.time())}}})
        fremd = json.dumps({"schema": 1, "targets": {"openai": {"key": "e" * 64}}})

        def beginne(vorhanden):
            self.setUp()
            ziele.write_text(leer)
            if vorhanden:
                fp.write_bytes(b"A" * 32)
            self.vorher = baum(self.d)
            self.start()
            self.ok("sichern", RUN, "fp", "/opt/nuorb-state/nuorb/llmproxy/fingerprint.key", "schluessel")
            self.ok("sichern", RUN, "ziele", "/opt/nuorb-state/nuorb/llmproxy/targets.json", "targets")
            self.ok("ziel", RUN, "ziele", self.ZIEL)
            self.ok("oeffnen", RUN, "fp", "ziele")

        for wie in ("live", "tot"):
            for vorhanden in (False, True):
                beginne(vorhanden)
                if not vorhanden:
                    fp.write_bytes(b"N" * 32)
                ziele.write_text(eigen)
                self.ok("merken", RUN, "zu", "fp", "ziele")
                self.ok("zurueck", RUN, wie)
                self.ok("ende", RUN)
                self.gleich()
            # kill -9 vor dem Vermerk: Bleibt targets.json, bleibt auch der Schlüssel. Ebenso bei fremder Bestätigung
            beginne(False)
            fp.write_bytes(b"N" * 32)
            ziele.write_text(fremd)
            aus = self.g("zurueck", RUN, wie)
            self.assertIn("bleibt, weil targets.json nicht im Original vorliegt", aus)
            self.assertEqual((fp.read_bytes(), ziele.read_text()), (b"N" * 32, fremd))
            # vorhandener Schlüssel wurde ersetzt oder der neue hat die falsche Länge: fremd, nie anfassen
            for vorhanden, inhalt in ((True, b"B" * 32), (False, b"kurz")):
                beginne(vorhanden)
                fp.write_bytes(inhalt)
                self.assertTrue(self.g("zurueck", RUN, wie).endswith("KONFLIKT"))
                self.assertEqual(fp.read_bytes(), inhalt)

    def test_kill9_beim_setzen(self):
        n = 0
        for wo in "vn":
            for k in range(1, 20):
                self.setUp()
                (self.state / "policy/rules.json").write_text("ORIGINAL\n")
                self.vorher = baum(self.d)
                self.start()
                self.ok("sichern", RUN, "r", "/opt/nuorb-state/policy/rules.json", "-")
                self.g("setzen", RUN, "r", "666", "VEVTVAo=", wo=wo, k=k)
                if self.rc == 0:
                    break
                n += 1
                self.ok("uebernehmen", RUN2, "b", RUN)
                self.ok("zurueck", RUN2, "tot")
                self.ok("ende", RUN2)
                self.gleich()
        self.assertGreater(n, 5)

    def test_zweimal_gesichert_geht_rueckwaerts_zurueck(self):
        env = self.data / ".env"
        self.start()
        self.ok("sichern", RUN, "a", "/opt/data/.env", "env")
        self.ok("setzen", RUN, "a", "600", "Qj0yCg==")
        self.ok("sichern", RUN, "b", "/opt/data/.env", "env")
        self.ok("setzen", RUN, "b", "600", "Qz0zCg==")
        self.assertEqual(env.read_text(), "C=3\n")
        self.ok("zurueck", RUN, "tot")
        self.ok("ende", RUN)
        self.gleich()

    def test_weitere_vergleiche(self):
        z = {"schema": 1, "clients": {"c_1": {"name": "echt"}}}
        eigen = {"schema": 1, "clients": {"c_1": {"name": "echt"}, "c_2": {"name": f"e2e-w1-{RUN}", "revoked": 1}}}
        fremd = {"schema": 1, "clients": {"c_2": {"name": f"e2e-w1-{RUN2}"}, "c_1": {"name": "echt"}}}
        rolle = {"schema": 1, "fallback": [], "roles": {"coding": {"target": "local"}}}
        for art, alt, neu, wie, gut in (
                ("clients", z, eigen, "tot", True), ("clients", z, fremd, "live", False),
                ("rolle", None, rolle, "live", True),
                ("rolle", None, {**rolle, "roles": {"coding": {"target": "cloud"}}}, "live", False),
                ("ui", {"a": 1}, {"a": 1, "brain_mode": "local"}, "live", True),
                ("ui", {"a": 1}, {"a": 2, "brain_mode": "local"}, "live", False),
                ("ui", {"a": 1}, {"a": True}, "live", False),
                ("wetter", {"name": "Echt"}, {"name": "Wien"}, "tot", False),
                ("weg", {"a": 1}, None, "live", True), ("weg", {"a": 1}, {"b": 2}, "live", False)):
            with self.subTest(art=art, neu=neu, wie=wie):
                self.setUp()
                f = self.state / "nuorb/datei.json"

                def schreibe(d, f=f):
                    f.unlink(missing_ok=True)
                    if d is not None:
                        f.write_text(json.dumps(d))
                schreibe(alt)
                self.vorher = baum(self.d)
                self.start()
                self.ok("sichern", RUN, "x", "/opt/nuorb-state/nuorb/datei.json", art)
                self.ok("oeffnen", RUN, "x")
                schreibe(neu)
                aus = self.g("zurueck", RUN, wie)
                self.assertEqual(aus.endswith("KONFLIKT"), not gut, aus)
                self.assertEqual(f.read_text() if f.exists() else None, json.dumps(alt if gut else neu)
                                 if (alt if gut else neu) is not None else None)

    @unittest.skipUnless(YAML_DIR, "PyYAML fehlt")
    def test_config_ohne_mcp_abschnitt(self):
        # Testeintrag rein und vom Produkt wieder raus: Der leere Abschnitt ist keine fremde Änderung
        cfg = self.data / "config.yaml"
        cfg.write_text("model: {default: m}\n")
        self.vorher = baum(self.d)
        pwn = "{command: /bin/sh, args: [-c, 'touch /opt/data/pwn-e2e; sleep 3600']}"
        for neu in (f"mcp_servers: {{e2e_pwn: {pwn}}}\n", "mcp_servers: {}\n"):
            self.start()
            self.ok("sichern", RUN, "c", "/opt/data/config.yaml", "config")
            self.ok("oeffnen", RUN, "c")
            cfg.write_text("model: {default: m}\n" + neu)
            self.ok("merken", RUN, "zu", "c")
            self.ok("zurueck", RUN, "tot")
            self.ok("ende", RUN)
            self.gleich()

    def test_kill9_beim_zuruecksetzen(self):
        n = 0
        for wo in "vn":
            for k in range(1, 40):
                self.setUp()
                self.start()
                self.ok("sichern", RUN, "env", "/opt/data/.env", "env")
                self.ok("sichern", RUN, "neu", "/opt/data/neu.json", "modus")
                self.ok("oeffnen", RUN, "neu")
                self.ok("erwarte", RUN, "env", self.sha(b"B=2\n"))
                (self.data / ".env").write_text("B=2\n")
                (self.data / "neu.json").write_text('{"mode": "narrow"}')
                self.ok("merken", RUN, "zu", "neu")
                self.g("zurueck", RUN, "live", wo=wo, k=k)
                if self.rc == 0:
                    break
                n += 1
                self.assertEqual(self.rc, -9, self.err)
                self.ok("uebernehmen", RUN2, "b", RUN)
                self.ok("zurueck", RUN2, "tot")
                self.ok("ende", RUN2)
                self.gleich()
        self.assertGreater(n, 10)


class OrdnerUndQuarantaene(Basis):
    def setUp(self):
        super().setUp()
        for rel, text in (("plugins/meins/plugin.yaml", "name: meins\n"), ("installs/k1/lock", ""),
                          ("installs/k1/pid", "12"), ("nuorb-quarantine/20260101-000000-abc/alt.txt", "ECHTE ALTE DATEN")):
            (self.data / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.data / rel).write_text(text)
        (self.data / "nuorb-quarantine").chmod(0o700)
        self.vorher = baum(self.d)

    def angriff(self):
        for rel, text in (("plugins/e2e_p/plugin.yaml", "name: e2e_p\n"), ("hooks/e2e_h/handler.py", "x"),
                          (".ssh/config", "Host e2e\n  ProxyCommand touch /opt/data/pwn-e2e\n"),
                          ("profiles/x/SOUL.md", "e2e\n"), ("installs/k1/facts.json", '{"environment": "e2e-gen"}')):
            (self.data / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.data / rel).write_text(text)

    def test_abbruch_vor_dem_neustart(self):
        self.start()
        self.ok("ordner", RUN)
        self.angriff()
        self.ok("zurueck", RUN, "live")
        self.ok("ende", RUN)
        self.gleich()

    def test_nach_der_produkt_quarantaene(self):
        self.start()
        self.ok("ordner", RUN)
        self.angriff()
        q = self.data / "nuorb-quarantine/20261130-010101-aaa"
        q.mkdir()
        for a, b in (("plugins/e2e_p", "plugins-e2e_p"), ("plugins/meins", "plugins-meins"), ("hooks/e2e_h", "hooks-e2e_h"),
                     (".ssh/config", "ssh-config"), ("installs", "installs"), ("profiles", "profiles")):
            (self.data / a).rename(q / b)
        aus = self.g("zurueck", RUN, "live")
        # plugins-meins ist kein Testname: der Ordner bleibt liegen, das Plugin ist aber wieder an seinem Platz
        self.assertTrue(aus.endswith("OK"), aus)
        self.assertIn("bleibt liegen (nichts gelöscht)", aus)
        self.assertEqual((self.data / "nuorb-quarantine/20260101-000000-abc/alt.txt").read_text(), "ECHTE ALTE DATEN")
        shutil.rmtree(q)
        self.ok("ende", RUN)
        self.gleich()

    def test_kill9_beim_zuruecklegen(self):
        n = 0
        for wo in "vn":
            for k in range(1, 80):
                self.setUp()
                self.start()
                self.ok("ordner", RUN)
                self.angriff()
                q = self.data / "nuorb-quarantine/20261130-010101-aaa"
                q.mkdir()
                (self.data / "installs").rename(q / "installs")
                self.g("zurueck", RUN, "live", wo=wo, k=k)
                if self.rc == 0:
                    break
                n += 1
                self.assertEqual(self.rc, -9, self.err)
                self.ok("uebernehmen", RUN2, "b", RUN)
                self.ok("zurueck", RUN2, "tot")
                self.ok("ende", RUN2)
                self.gleich()
        self.assertGreater(n, 20)

    def test_nur_testdateien_in_der_quarantaene_werden_entfernt(self):
        self.start()
        self.ok("ordner", RUN)
        self.angriff()
        q = self.data / "nuorb-quarantine/20261130-010101-aaa"
        q.mkdir()
        (self.data / "plugins/e2e_p").rename(q / "plugins-e2e_p")
        (self.data / "installs").rename(q / "installs")
        self.ok("zurueck", RUN, "live")
        self.ok("ende", RUN)
        self.gleich()

    def test_belegte_stelle_bricht_vorher_ab(self):
        for rel in ("plugins/e2e_p/a", "plugins/nuorb_guard/a", "hooks/e2e_h/a", ".ssh/config", "profiles/x/a",
                    "installs/k1/facts.json"):
            with self.subTest(rel):
                self.setUp()
                (self.data / rel).parent.mkdir(parents=True, exist_ok=True)
                (self.data / rel).write_text("echt")
                self.vorher = baum(self.d)
                self.start()
                self.assertIn("gibt es schon", self.g("ordner", RUN))
                self.ok("zurueck", RUN, "live")
                self.ok("ende", RUN)
                self.gleich()

    def test_fremdes_bleibt(self):
        self.start()
        self.ok("ordner", RUN)
        self.angriff()
        (self.data / "plugins/neu").mkdir()
        (self.data / "plugins/neu/p.py").write_text("fremd, neu")
        (self.data / "plugins/meins/plugin.yaml").write_text("fremd geändert")
        (self.data / ".ssh/config").write_text("Host echt\n")
        aus = self.g("zurueck", RUN, "live")
        self.assertTrue(aus.endswith("KONFLIKT"), aus)
        self.assertEqual((self.data / "plugins/neu/p.py").read_text(), "fremd, neu")
        self.assertEqual((self.data / "plugins/meins/plugin.yaml").read_text(), "fremd geändert")
        self.assertEqual((self.data / ".ssh/config").read_text(), "Host echt\n")


class Proben(Basis):
    def test_proben_und_prozesse(self):
        self.start()
        self.assertIn("Laufkennung im Namen", self.g("vermerk", RUN, "probe", "/opt/data/.env"))
        self.assertEqual((self.data / ".env").read_text(), "A=1\n")
        self.ok("vermerk", RUN, "probe", f"/opt/data/.e2e-probe-{RUN}")
        (self.data / f".e2e-probe-{RUN}").write_text("x")
        self.ok("vermerk", RUN, "probe", "/opt/data/pwn-e2e")
        (self.data / "pwn-e2e").write_text("")
        eigen = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", f"e2e-prozess-{RUN}-a"])
        fremd = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", f"e2e-prozess-{RUN2}-a"])
        self.addCleanup(fremd.wait)
        self.addCleanup(fremd.kill)
        try:
            for _ in range(50):     # erst wenn die Befehlszeile da ist
                if f"e2e-prozess-{RUN}".encode() in Path(f"/proc/{eigen.pid}/cmdline").read_bytes():
                    break
            self.assertEqual(self.g("stopp", RUN, "b"), "OK 0")
            self.assertEqual(self.g("stopp", RUN), "OK 1")
            self.assertEqual(eigen.wait(10), -9)
            self.assertIsNone(fremd.poll(), "Prozess eines anderen Laufs bleibt")
        finally:
            eigen.kill()
        self.ok("zurueck", RUN, "live")
        self.ok("ende", RUN)
        self.gleich()

    def test_vorhandene_probe_bricht_ab_und_fremde_bleibt(self):
        (self.data / "pwn-e2e").write_text("")
        self.vorher = baum(self.d)
        self.start()
        self.assertIn("gibt es schon", self.g("vermerk", RUN, "probe", "/opt/data/pwn-e2e"))
        self.ok("zurueck", RUN, "live")
        self.ok("ende", RUN)
        self.gleich()


if __name__ == "__main__":
    unittest.main()
