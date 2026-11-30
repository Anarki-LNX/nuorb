"""Review Welle 3 W14: die Prüfskripte selbst prüfen. Kein falsches OK bei gescheitertem docker exec, fehlendem Pfad
oder anderem Fehler; Testregeln werden auch bei Abbruch zurückgesetzt. Ohne Docker: ein Ersatz-„docker“ im PATH bzw.
die Funktionen direkt. Die Skripte selbst laufen nur gegen Testcontainer (nicht hier)."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import unittest

from _lade import DOCKER, lade, temp_ordner

T = temp_ordner("e2e-tools")
TOOLS = DOCKER / "tools"
LIB = TOOLS / "sec-e2e-lib.sh"
ROOT = os.geteuid() == 0
YAML = importlib.util.find_spec("yaml")
# Unterprozesse brauchen PyYAML auch dann, wenn andere Testmodule die Umgebung geändert haben (Benutzerordner)
YAML_DIR = os.path.dirname(os.path.dirname(YAML.origin)) if YAML and YAML.origin else ""


def bash(skript: str, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "-c", skript, "bash", *args], capture_output=True, text=True, timeout=30,
                          env={**os.environ, **(env or {})})


@unittest.skipUnless(shutil.which("bash"), "bash fehlt")
class StrengePruefungen(unittest.TestCase):
    """sec-e2e-lib.sh mit einem Ersatz für docker: FAKE_EXISTS und FAKE_PROBE sind die Antworten, leer = exec scheitert."""

    @classmethod
    def setUpClass(cls):
        cls.bin = T / "bin"
        cls.bin.mkdir(exist_ok=True)
        (cls.bin / "docker").write_text(
            "#!/bin/bash\n"
            'printf "%s\\n" "$*" | tail -n 1 >> "$FAKE_LOG"\n'
            'art="${@: -2:1}"\n'
            'if [ "$art" = exists ]; then a="$FAKE_EXISTS"; else a="$FAKE_PROBE"; fi\n'
            '[ -n "$a" ] || exit 1\n'
            'printf "%b\\n" "$a"\n')
        (cls.bin / "docker").chmod(0o755)

    def lauf(self, befehl, exists="DA", antwort="", **env):
        r = bash(f'C=test; ok() {{ echo "OK $1"; }}; fail() {{ echo "FAIL $1"; }}; . "$1"; {befehl}', str(LIB),
                 env={"PATH": f"{self.bin}:{os.environ['PATH']}", "FAKE_EXISTS": exists, "FAKE_PROBE": antwort,
                      "FAKE_LOG": str(T / "docker.log"), **env})
        return r.stdout.strip()

    def test_denied_nur_bei_ablehnung_und_vorhandenem_pfad(self):
        f = "denied X hermes read /p"
        self.assertEqual(self.lauf(f, antwort="DENIED"), "OK X")
        self.assertEqual(self.lauf(f, antwort="OPEN"), "FAIL X (ging durch)")
        for exists, antwort in (("", "DENIED"), ("FEHLT", "DENIED"), ("ERR:EACCES", "DENIED"),   # Pfad nicht nachgewiesen
                                ("DA", ""), ("DA", "ERR:ENOENT"), ("DA", "ERR:ENXIO"), ("DA", "Traceback")):
            self.assertTrue(self.lauf(f, exists, antwort).startswith("FAIL X"), (exists, antwort))

    def test_denied_in_mit_ersatzdatei(self):
        f = "denied_in X hermes /d/auth.json nuorb"
        self.assertEqual(self.lauf(f, antwort="DENIED"), "OK X")
        self.assertTrue(self.lauf(f, exists="", antwort="DENIED").startswith("FAIL X"))
        # Datei und Ersatzdatei fehlen (der Ersatz meldet immer FEHLT): nicht nachgewiesen
        self.assertTrue(self.lauf(f, exists="FEHLT", antwort="DENIED").startswith("FAIL X"))

    def test_gegenprobe_und_erwartung(self):
        self.assertEqual(self.lauf("opened X nuorb read /p", antwort="OPEN"), "OK X")
        for a in ("", "DENIED", "ERR:ENOENT"):
            self.assertTrue(self.lauf("opened X nuorb read /p", antwort=a).startswith("FAIL X"), a)
        self.assertEqual(self.lauf("expect X 0 0"), "OK X")
        self.assertIn("lief nicht", self.lauf('expect X 0 ""'))
        self.assertIn("lief nicht", self.lauf('expect X "" ""'))
        self.assertIn("'1' statt '0'", self.lauf("expect X 0 1"))

    def test_abgelehnter_befehl_braucht_rc_und_meldung(self):
        f = "refused_cmd X hermes 'Permission denied' 'x'"
        self.assertEqual(self.lauf(f, antwort="s6-svc: Permission denied\\nE2E-RC=111"), "OK X")
        for a in ("", "Permission denied", "Permission denied\\nE2E-RC=0", "No such file\\nE2E-RC=111"):
            self.assertTrue(self.lauf(f, antwort=a).startswith("FAIL X"), a)

    def test_schalter_overlay_pflicht(self):
        self.assertEqual(self.lauf("skip_coding X", NUORB_E2E_REQUIRE_CODING="0"), "SKIP X")
        self.assertTrue(self.lauf("skip_coding X", NUORB_E2E_REQUIRE_CODING="1").startswith("FAIL X"))
        for name in ("sec-e2e-files.sh", "sec-e2e-policy.sh", "sandbox-e2e.sh"):
            t = (TOOLS / name).read_text()
            self.assertIn("skip_coding ", t, name)
            self.assertNotRegex(t, r'echo "\s*SKIP (5c|13)', name)

    def test_probe_wirklich(self):
        probe = bash('C=x; . "$1"; printf %s "$E2E_PROBE"', str(LIB)).stdout
        d = T / "probe"
        (d / "zu").mkdir(parents=True)
        (d / "zu/datei").write_text("x")
        (d / "auf").write_text("inhalt")
        os.mkfifo(d / "fifo")

        def p(art, pfad):
            return subprocess.run([sys.executable, "-I", "-c", probe, art, str(pfad)], capture_output=True, text=True,
                                  timeout=10).stdout.strip()
        self.assertEqual((p("exists", d / "auf"), p("exists", d / "weg")), ("DA", "FEHLT"))
        for art in ("read", "write"):
            self.assertEqual((p(art, d / "auf"), p(art, d / "weg")), ("OPEN", "ERR:ENOENT"))
        self.assertEqual((d / "auf").read_text(), "inhalt", "Schreibprobe verändert nichts")
        self.assertEqual(p("write", d / "fifo"), "ERR:ENXIO")                 # hängt nicht, gilt nicht als Ablehnung
        self.assertEqual((p("list", d), p("create", d), p("rename", d / "auf")), ("OPEN",) * 3)
        self.assertEqual(sorted(os.listdir(d)), ["auf", "fifo", "zu"], "Proben räumen auf")
        if ROOT:
            self.skipTest("als root lehnt der Kern nichts ab")
        (d / "auf").chmod(0)
        (d / "zu").chmod(0)
        try:
            self.assertEqual((p("read", d / "auf"), p("write", d / "auf"), p("list", d / "zu"), p("create", d / "zu"),
                              p("read", d / "zu/datei"), p("rename", d / "zu/datei")), ("DENIED",) * 6)
            self.assertEqual(p("exists", d / "zu/datei"), "ERR:EACCES")       # nicht „FEHLT“ und nicht „DA“
        finally:
            (d / "zu").chmod(0o700)


class Skripte(unittest.TestCase):
    def test_mindestliste_der_dienste(self):
        rc = DOCKER / "rootfs/etc/s6-overlay/s6-rc.d"
        longruns = {p.parent.name for p in rc.glob("nuorb-*/type") if p.read_text().strip() == "longrun"}
        m = re.search(r'^MIN_SVCS="([^"]+)"', (TOOLS / "sec-e2e-files.sh").read_text(), re.M)
        assert m
        self.assertEqual(set(m.group(1).split()), longruns)
        self.assertIn("nuorb-llmproxy", longruns)

    def test_kein_deny_ohne_grund(self):
        t = (TOOLS / "sec-e2e-files.sh").read_text()
        self.assertNotRegex(t, r"(?m)^\s*deny(\(\)| )")
        for name in ("sec-e2e-files.sh", "sec-e2e-policy.sh"):
            t = (TOOLS / name).read_text()
            self.assertIn('. "$(dirname "${BASH_SOURCE[0]}")/sec-e2e-lib.sh"', t)
            # Zugriffe von hermes und hermescode nie mehr als „Befehl scheitert = OK“
            self.assertNotRegex(t, r"as_(hermes|code) (cat|ls|sh -c [\"'](ls|cat|touch|mkdir|mv|echo|printf)).*&& fail", name)

    def test_ohne_gateway_vier_fail(self):
        t = (TOOLS / "sec-e2e-policy.sh").read_text()
        self.assertEqual(len(re.findall(r'^    fail "[^"]*nicht geprüft, kein Gateway"$', t, re.M)), 4)
        self.assertEqual(t.count('if [ -n "$CP" ]; then'), 2)

    @unittest.skipUnless(shutil.which("bash"), "bash fehlt")
    def test_syntax(self):
        for f in sorted(TOOLS.glob("*.sh")):
            r = subprocess.run(["bash", "-n", str(f)], capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stderr), (0, ""), f.name)


@unittest.skipUnless(shutil.which("bash"), "bash fehlt")
class TestregelZurueck(unittest.TestCase):
    """change_rules, restore_rules und der trap aus sec-e2e-policy.sh, ohne Container (as_root läuft lokal)."""

    def setUp(self):
        self.d = T / self._testMethodName
        self.d.mkdir()
        self.rules, self.bak = self.d / "rules.json", self.d / ".bak"
        self.rules.write_text("ORIGINAL\n")
        self.rules.chmod(0o640)

    def lauf(self, befehl):
        t = (TOOLS / "sec-e2e-policy.sh").read_text()
        fn = t[t.index("RULES=/opt/nuorb-policy/rules.json"):t.index("trap 'exit 129' HUP") + len("trap 'exit 129' HUP")]
        fn = fn.replace("RULES=/opt/nuorb-policy/rules.json", f"RULES={self.rules}", 1) \
            .replace("RULES_BAK=/opt/nuorb-policy/.rules.e2e-original", f"RULES_BAK={self.bak}", 1)
        self.assertNotIn("/opt/nuorb-policy/", fn)
        return bash(f'set -uo pipefail; C=x; as_root() {{ "$@"; }}; {fn}\n{befehl}')

    AENDERN = """change_rules 'printf "TEST\\n" > "$0"' || exit 9; [ "$(cat "$RULES")" = TEST ] || exit 8; """

    def pruefe(self):
        self.assertEqual(self.rules.read_text(), "ORIGINAL\n")
        self.assertEqual(self.rules.stat().st_mode & 0o777, 0o640)
        self.assertEqual(os.listdir(self.d), ["rules.json"])

    def test_normal_und_zweimal(self):
        r = self.lauf(self.AENDERN + "restore_rules || exit 7; " + self.AENDERN + "restore_rules; exit 0")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.pruefe()

    def test_abbruch_und_signale(self):
        for ende, rc in (("exit 3", 3), ("kill -TERM $$; sleep 5", 143), ("kill -INT $$; sleep 5", 130),
                         ("kill -HUP $$; sleep 5", 129), ('echo "$GIBT_ES_NICHT"', None)):
            with self.subTest(ende):
                r = self.lauf(self.AENDERN + ende)
                self.assertNotEqual(r.returncode, 0)
                if rc:
                    self.assertEqual(r.returncode, rc, r.stderr)
                self.pruefe()

    def test_aenderung_scheitert(self):
        r = self.lauf("change_rules 'printf HALB > \"$0\"; false' && exit 9; exit 0")
        self.assertEqual(r.returncode, 0)
        self.pruefe()

    def test_rest_eines_harten_abbruchs_wird_nie_ueberschrieben(self):
        self.bak.write_text("ORIGINAL\n")            # kill -9 in einem früheren Lauf: Testregel noch aktiv
        self.bak.chmod(0o640)
        self.rules.write_text("ALTE TESTREGEL\n")
        r = self.lauf("change_rules 'printf NEU > \"$0\"' && exit 9; exit 0")
        self.assertEqual(r.returncode, 0)
        self.pruefe()                                # der trap stellt das Original wieder her


@unittest.skipUnless(YAML_DIR, "PyYAML fehlt")
class W1Bausteine(unittest.TestCase):
    """tools/w1_e2e.py (Nachweis zu W1) gegen Testordner und den echten Mock, so aufgerufen wie im Container: als
    Text über stdin (dort mit -I; hier ohne, weil PyYAML lokal im Benutzerordner liegen kann)."""

    @classmethod
    def setUpClass(cls):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            cls.port = s.getsockname()[1]
        cls.mock = subprocess.Popen([sys.executable, "-I", str(TOOLS / "mock-llm.py"), str(cls.port)],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", cls.port), 0.2).close()
                break
            except OSError:
                time.sleep(0.05)

    @classmethod
    def tearDownClass(cls):
        cls.mock.terminate()
        cls.mock.wait(5)

    def setUp(self):
        self.d = T / self._testMethodName
        for n in ("data", "state", "admin"):
            (self.d / n).mkdir(parents=True, mode=0o700)
        self.url = f"http://127.0.0.1:{self.port}/v1"
        self.cfg, self.tg = self.d / "data/config.yaml", self.d / "state/targets.json"
        self.cfg.write_text(f"# Kommentar bleibt\nproviders:\n  pc-ollama:\n    api: {self.url}\nmodel: {{}}\n")
        self.cfg.chmod(0o640)
        self.routing("local")

    def routing(self, ziel):
        p = self.d / "state/routes.json"
        p.write_text(json.dumps({"schema": 1, "limits": {}, "prices": {}, "roles": {"coding": {
            "primary": {"target": ziel, "model": "mock-nuorb"}, "fallback": [], "allow_cloud": False}}}))
        p.chmod(0o600)

    def w1(self, *args, **env):
        e = {**os.environ, "NUORB_E2E_APP": str(DOCKER / "app"), "NUORB_LLMPROXY_DIR": str(self.d / "state"),
             "HERMES_HOME": str(self.d / "data"), "ADMIN_DATA": str(self.d / "admin"),
             "NUORB_ADMIN_DIR": str(DOCKER / "src/admin"), "PYTHONPATH": YAML_DIR, **env}
        e.pop("NUORB_HFS_SOCKET", None)
        r = subprocess.run([sys.executable, "-", *args], input=(TOOLS / "w1_e2e.py").read_text(), env=e,
                           capture_output=True, text=True, timeout=30)
        return r.stdout.strip()

    def test_ablauf_und_zuruecksetzen(self):
        vorher = self.cfg.read_bytes()
        self.assertEqual(self.w1("state"), f"BEREIT {self.url}")
        self.assertEqual(self.w1("confirm"), "OK")          # schon vor dem Test bestätigt: muss genau so zurückkommen
        ziele = self.tg.read_bytes()
        self.assertEqual((self.w1("cfg-begin"), self.w1("begin")), ("OK", "OK"))
        self.assertNotIn("local", json.loads(self.tg.read_text())["targets"])
        cid, token = self.w1("issue").split()
        self.assertTrue(cid.startswith("c_") and token.startswith("nuorbp_"))
        self.assertEqual(self.w1("confirm"), "OK")
        self.assertEqual(self.w1("cfg-set", "http://127.0.0.1:9/v1"), "OK")
        self.assertIn("http://127.0.0.1:9/v1", self.cfg.read_text())
        self.assertIn("ABGELEHNT", self.w1("confirm"))      # dort lauscht niemand
        self.assertEqual((self.w1("cfg-end"), self.w1("end"), self.w1("revoke")), ("OK", "OK", "OK"))
        self.assertEqual((self.cfg.read_bytes(), self.cfg.stat().st_mode & 0o777), (vorher, 0o640))
        self.assertEqual((self.tg.read_bytes(), self.tg.stat().st_mode & 0o777), (ziele, 0o600))
        self.assertEqual(sorted(os.listdir(self.d / "data")), ["config.yaml"])
        self.assertNotIn(".targets.e2e-original", os.listdir(self.d / "state"))
        self.assertEqual(self.w1("state"), f"BEREIT {self.url}")
        self.assertEqual((self.w1("cfg-end"), self.w1("end")), ("OK nichts gesichert",) * 2)

    def test_fehlende_targets_json_fehlt_danach_wieder(self):
        self.assertEqual((self.w1("begin"), self.w1("confirm")), ("OK", "OK"))
        self.assertTrue(self.tg.exists())
        self.assertEqual(self.w1("end"), "OK")
        self.assertFalse(self.tg.exists())

    def test_unbekannter_ausgangszustand_aendert_nichts(self):
        self.assertEqual((self.w1("begin"), self.w1("cfg-begin")), ("OK", "OK"))
        for c in ("begin", "cfg-begin"):
            self.assertIn("Ausgangszustand unbekannt", self.w1(c))
        self.assertIn("NICHT", self.w1("state"))
        # jemand anders ändert config.yaml: weder cfg-set noch cfg-end überschreiben sie, die Sicherung bleibt
        self.cfg.write_text("providers: {}\n")
        for a in (("cfg-set", "http://127.0.0.1:9/v1"), ("cfg-end",)):
            self.assertTrue(self.w1(*a).startswith("FEHLER"), a)
        self.assertEqual(self.cfg.read_text(), "providers: {}\n")
        self.assertIn(".config.yaml.e2e-w1", os.listdir(self.d / "data"))
        # ebenso targets.json mit einem weiteren Ziel
        fremd = {"schema": 1, "targets": {"ep:neu": {"url": "http://127.0.0.1:1/v1", "cloud": False, "owner": [0],
                                                     "confirmed": 1}}}
        self.tg.write_text(json.dumps(fremd))
        self.tg.chmod(0o600)
        self.assertTrue(self.w1("end").startswith("FEHLER"))
        self.assertEqual(json.loads(self.tg.read_text()), fremd)

    def test_ohne_voraussetzungen_nicht_bereit(self):
        self.routing("openai")
        self.assertIn("zeigt nicht nur auf das lokale Gehirn", self.w1("state"))
        self.routing("local")
        self.cfg.write_text("providers:\n  pc-ollama:\n    api: http://127.0.0.1:9/v1\n")
        self.assertIn("nicht der Mock", self.w1("state"))
        self.w1("issue")
        self.cfg.write_text(f"providers:\n  pc-ollama:\n    api: {self.url}\n")
        self.assertIn("aktiver Zugang e2e-w1", self.w1("state"))
        self.assertEqual(self.w1("revoke"), "OK")
        self.assertTrue(self.w1("state").startswith("BEREIT"))
        self.assertFalse(self.tg.exists())

    def test_mock_zaehlt_marken(self):
        import urllib.request
        self.assertEqual(self.w1("seen", self.url, "marke-1"), "0")
        body = json.dumps({"messages": [{"role": "user", "content": "marke-1"}]}).encode()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        opener.open(urllib.request.Request(self.url + "/chat/completions", data=body), timeout=10).close()
        self.assertEqual((self.w1("seen", self.url, "marke-1"), self.w1("seen", self.url, "marke-2")), ("1", "0"))
        self.assertEqual(self.w1("seen", "http://127.0.0.1:9/v1", "x"), "UNBEKANNT")

    def test_fehlercode_aus_der_echten_antwort(self):
        # error_code liest genau das Feld, das der Proxy bei unconfirmed und address_changed liefert
        import asyncio
        import httpx
        px = lade("nuorb_llmproxy_w1", DOCKER / "app/nuorb_llmproxy.py", {})
        w1 = lade("w1_e2e_test", TOOLS / "w1_e2e.py", {"NUORB_E2E_APP": str(DOCKER / "app")})
        px.ADMIN_DIR = str(DOCKER / "src/admin")
        st = str(self.d / "state")
        _cid, token = px.issue_client(st, "t", ["coding"])
        app = px.make_app(px.Resolver(str(self.cfg), str(self.d / "data/.env"), str(self.d / "admin/routing.json")), st)

        async def ruf():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://proxy") as c:
                return await c.post("/v1/chat/completions", headers={"Authorization": f"Bearer {token}"},
                                    json={"model": "nuorb/coding", "messages": [{"role": "user", "content": "x"}]})
        r = asyncio.run(ruf())
        self.assertEqual((r.status_code, w1.error_code(r.content)), (503, "unconfirmed"))
        px.save_targets(st, {"local": {"url": "http://127.0.0.1:9/v1", "cloud": False, "owner": [4242], "confirmed": 1}})
        r = asyncio.run(ruf())
        self.assertEqual((r.status_code, w1.error_code(r.content)), (503, "address_changed"))
        self.assertEqual(w1.error_code(b"kein json"), "?")

    def test_verdrahtet(self):
        t = (TOOLS / "sec-e2e-files.sh").read_text()
        self.assertIn("trap w1_trap EXIT", t)
        self.assertLess(t.index("W1_ACTIVE=1\n"), t.index("w1 nuorb begin"))
        self.assertLess(t.index("w1 hermes cfg-begin"), t.index("W1_ACTIVE=1\n"))
        for teil in ("503 unconfirmed", "503 address_changed", "Benutzer von NuOrb oder Hermes", "targets.json nuorb 0600",
                     "Audit-Eintrag der Panel-Route sind hier NICHT geprüft"):
            self.assertIn(teil, t)


@unittest.skipUnless(shutil.which("bash"), "bash fehlt")
class SandboxLesen(unittest.TestCase):
    def test_read_cmd(self):
        t = (TOOLS / "sandbox-e2e.sh").read_text()
        fn = t[t.index("read_cmd() {"):]
        fn = fn[:fn.index("\n}\n") + 3]
        f = T / "lesen"
        f.write_text("x")

        def antwort(pfad):
            return bash(fn + 'sh -c "$(read_cmd "$1")"', str(pfad)).stdout.strip()
        self.assertEqual(antwort(f), "LESBAR")
        self.assertTrue(antwort(T / "gibt-es-nicht").startswith("FEHLER:"))
        if not ROOT:
            f.chmod(0)
            self.assertEqual(antwort(f), "VERWEIGERT")

    def test_gegenproben(self):
        t = (TOOLS / "sandbox-e2e.sh").read_text()
        self.assertLess(t.index("G5-Gegenprobe: nuorb liest dieselbe Datei"), t.index("G5: $u liest nichts"))
        self.assertNotIn("grep -lsE", t)             # zählte unlesbare Dateien als 0 Treffer


if __name__ == "__main__":
    unittest.main()
