"""Review Welle 3 W14: die Prüfskripte selbst prüfen. Kein falsches OK bei gescheitertem docker exec, fehlendem Pfad
oder anderem Fehler. Ohne Docker: ein Ersatz-„docker“ im PATH bzw. die Funktionen direkt. Ganze Skriptläufe mit Abbruch
in jedem Abschnitt stehen in test_e2e_abbruch.py, Sicherung und Rücknahme in test_e2e_guard.py (X9)."""
from __future__ import annotations

import base64
import hashlib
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
from unittest import mock

import _ersatz
from _lade import DOCKER, lade, temp_ordner

T = temp_ordner("e2e-tools")
TOOLS = DOCKER / "tools"
LIB = TOOLS / "sec-e2e-lib.sh"
ROOT = os.geteuid() == 0
YAML = importlib.util.find_spec("yaml")
# Unterprozesse brauchen PyYAML auch dann, wenn andere Testmodule die Umgebung geändert haben (Benutzerordner)
YAML_DIR = os.path.dirname(os.path.dirname(YAML.origin)) if YAML and YAML.origin else ""


def bash(skript: str, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    """Immer abgeschottet (_ersatz.py): ohne Ersatzprogramm gibt es hier gar kein docker."""
    return subprocess.run(["bash", "-c", skript, "bash", *args], capture_output=True, text=True, timeout=30,
                          env={**_ersatz.umgebung(_ersatz.werkzeuge()), **(env or {})})


@unittest.skipUnless(shutil.which("bash"), "bash fehlt")
class StrengePruefungen(unittest.TestCase):
    """sec-e2e-lib.sh mit einem Ersatz für docker: FAKE_EXISTS und FAKE_PROBE sind die Antworten, leer = exec scheitert."""

    @classmethod
    def setUpClass(cls):
        cls.bin = T / "bin"
        cls.bin.mkdir(exist_ok=True)
        _ersatz.schreibe(
            cls.bin / "docker", "#!/bin/bash\n"
            'printf "%s\\n" "$*" | tail -n 1 >> "$FAKE_LOG"\n'
            'if [[ " $* " == *" - vermerk 0123456789ab probe "* ]]; then cat > /dev/null; echo "${FAKE_VERMERK-OK}"; exit; fi\n'
            'art="${@: -3:1}"\n'
            'if [ "$art" = exists ]; then a="$FAKE_EXISTS"; else a="$FAKE_PROBE"; fi\n'
            '[ -n "$a" ] || exit 1\n'
            'printf "%b\\n" "$a"\n')

    def lauf(self, befehl, exists="DA", antwort="", **env):
        umgebung = _ersatz.umgebung(self.bin, _ersatz.werkzeuge(), FAKE_EXISTS=exists, FAKE_PROBE=antwort,
                                    FAKE_LOG=str(T / "docker.log"), **env)
        _ersatz.pruefe(umgebung, self.bin / "docker")
        r = bash(f'C=test; ok() {{ echo "OK $1"; }}; fail() {{ echo "FAIL $1"; }}; . "$1"; E2E_RUN=0123456789ab; {befehl}', str(LIB),
                 env=umgebung)
        return r.stdout.strip()

    def test_denied_nur_bei_ablehnung_und_vorhandenem_pfad(self):
        f = "denied X hermes read /p"
        self.assertEqual(self.lauf(f, antwort="DENIED"), "OK X")
        self.assertEqual(self.lauf(f, antwort="OPEN"), "FAIL X (ging durch)")
        for exists, antwort in (("", "DENIED"), ("FEHLT", "DENIED"), ("ERR:EACCES", "DENIED"),   # Pfad nicht nachgewiesen
                                ("DA", ""), ("DA", "ERR:ENOENT"), ("DA", "ERR:ENXIO"), ("DA", "Traceback")):
            self.assertTrue(self.lauf(f, exists, antwort).startswith("FAIL X"), (exists, antwort))

    def test_anlegen_nur_mit_vermerk_im_protokoll(self):
        f = "denied X hermes create /d"
        self.assertEqual(self.lauf(f, antwort="DENIED"), "OK X")
        for v in ("", "FEHLER gibt es schon"):
            self.assertTrue(self.lauf(f, antwort="DENIED", FAKE_VERMERK=v).startswith("FAIL X"), v)
            self.assertIn("nicht anlegbar", self.lauf("denied_in X hermes /d/a nuorb", "FEHLT", "DENIED", FAKE_VERMERK=v))

    def test_falle_ohne_angabe_bekommt_leeres_json(self):
        aus = self.lauf('e2e_g() { printf "%s|" "$@" >&2; echo OK; }; e2e_trap_link a /p /z 2>&1; '
                        'e2e_trap_link b /p /z \'{"datei": "weg"}\' 2>&1')
        self.assertEqual(aus, 'falle|a|/p|/z|hermes|{}|falle|b|/p|/z|hermes|{"datei": "weg"}|')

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
        self.assertEqual(self.lauf("skip_coding 13 X", NUORB_E2E_REQUIRE_CODING="0"), "SKIP [13] X")
        self.assertTrue(self.lauf("skip_coding 13 X", NUORB_E2E_REQUIRE_CODING="1").startswith("FAIL [13] X"))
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
            return subprocess.run([sys.executable, "-I", "-c", probe, art, str(pfad), "0123456789ab"], capture_output=True,
                                  text=True, timeout=10).stdout.strip()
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
class HermesGateways(unittest.TestCase):
    """Abschnitt 5 von sec-e2e-files.sh: Gegenproben zu den Hermes-Gateways (Benutzer und Fähigkeiten)."""

    GW = "HERMES-GATEWAY gateway run"
    NULL, VOLL = "0" * 16, "0" * 15 + "1"
    DIENSTE = [(10010, "admin_main.py"), (10010, "ui_main.py"), (10010, "nuorb_llmproxy.py"), (10011, "nuorb_policyd.py"),
               (10000, "nuorb_hfs.py"), (10000, "stt_router.py")]

    @classmethod
    def setUpClass(cls):
        cls.t = (TOOLS / "sec-e2e-files.sh").read_text()

    def lauf(self, overlay, *gateways):
        fn = self.t[self.t.index("while read -r u e pr a c; do"):self.t.index('rm -f "$PROCS"\n')]
        f = T / "prozesse"
        zeilen = [(u, self.NULL, n) for u, n in self.DIENSTE] + [(u, caps, self.GW) for u, caps in gateways]
        f.write_text("".join(f"{u} {caps} {caps} {self.NULL} {n}\n" for u, caps, n in zeilen))
        r = bash('PROCS=$1; C=x; docker() { echo "$OVERLAY"; }; ok() { :; }; bad() { echo "BAD $1"; }; ' + fn, str(f),
                 env={"OVERLAY": overlay})
        self.assertEqual(r.stderr, "")
        return r.stdout

    def test_gegenproben(self):
        n, v = self.NULL, self.VOLL
        self.assertEqual(self.lauf("", (10000, n)), "")
        self.assertEqual(self.lauf("1", (10000, n), (10020, n)), "")
        self.assertIn("Sprach-Gateway (uid 10000) nicht gefunden", self.lauf(""))
        self.assertIn("Sprach-Gateway (uid 10000) nicht gefunden", self.lauf("1", (10020, n)))
        self.assertIn("Coding-Gateway (uid 10020) nicht gefunden", self.lauf("1", (10000, n)))
        for overlay in ("", "1"):
            gut = [(10000, n)] + ([(10020, n)] if overlay else [])
            for uid in (10010, 0):                        # falscher Benutzer, root (ohne und mit Fähigkeiten)
                self.assertIn(f"uid {uid} statt 10000", self.lauf(overlay, *gut, (uid, n)))
                self.assertIn(f"uid {uid} statt 10000", self.lauf(overlay, *gut, (uid, v)))
            self.assertIn("Fähigkeiten bei uid 10000", self.lauf(overlay, *gut, (10000, v)))
        self.assertIn("Fähigkeiten bei uid 10020", self.lauf("1", (10000, n), (10020, v)))
        self.assertIn("uid 10020 statt 10000", self.lauf("", (10000, n), (10020, n)))

    def test_erkennung_vor_dem_kuerzen(self):
        zeile = next(z for z in self.t.splitlines() if 'c="HERMES-GATEWAY gateway run"' in z)
        for befehl, gilt in (("/opt/hermes/.venv/bin/python -c " + "x" * 200 + " gateway run --no-supervise", True),
                             ("/bin/sh /run/s6/basedir/scripts/rc.init top hermes gateway run", False),
                             ("/opt/hermes/.venv/bin/python -c pass", False)):
            r = bash(f'f=$1; c=rest; {zeile}; echo "$c"', befehl)
            self.assertEqual(r.stdout.strip(), self.GW if gilt else "rest", befehl)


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
        (self.d / "state/send.gate").touch(0o600)      # wie nuorb-init beim ersten Start (Bündel B3)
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

    def test_bestaetigen_umlenken_entfernen(self):
        self.assertEqual(self.w1("state"), f"BEREIT {self.url}")
        self.assertEqual(self.w1("remove-plan"), "NICHTS")  # nichts bestätigt: legt auch nichts an
        self.assertFalse(self.tg.exists())
        self.assertEqual(self.w1("confirm"), "OK")
        self.assertIn("local", json.loads(self.tg.read_text())["targets"])
        sha = self.w1("cfg-sha", "http://127.0.0.1:9/v1")
        self.assertEqual(self.w1("cfg-set", "http://127.0.0.1:9/v1", sha), "OK")
        self.assertEqual((hashlib.sha256(self.cfg.read_bytes()).hexdigest(), self.cfg.stat().st_mode & 0o777), (sha, 0o640))
        self.assertIn("ABGELEHNT", self.w1("confirm"))      # dort lauscht niemand
        self.assertIn("weicht schon vor dem Test ab", self.w1("state"))
        vorher = self.tg.read_bytes()
        plan = self.w1("remove-plan")
        self.assertEqual(self.tg.read_bytes(), vorher, "der Plan ändert nichts")
        self.tg.write_bytes(base64.b64decode(plan, validate=True))       # so schreibt ihn e2e_guard.py setzen
        self.assertNotIn("local", json.loads(self.tg.read_text())["targets"])
        self.assertEqual((self.w1("remove-plan"), len(json.loads(self.tg.read_text())["rev"])), ("NICHTS", 32))

    def test_fremde_aenderung_an_config_yaml_bleibt(self):
        sha = self.w1("cfg-sha", "http://127.0.0.1:9/v1")
        fremd = f"providers:\n  pc-ollama:\n    api: {self.url}\nneu: 1\n"
        self.cfg.write_text(fremd)
        self.assertIn("nebenbei geändert", self.w1("cfg-set", "http://127.0.0.1:9/v1", sha))
        self.assertEqual(self.cfg.read_text(), fremd)

    def test_zugaenge_nur_nach_eigenem_namen(self):
        a, b = "e2e-w1-0123456789ab", "e2e-sec-ba9876543210"
        self.assertEqual(self.w1("zugaenge"), "KEINE")
        cid, token = self.w1("issue", a).split()
        self.assertTrue(cid.startswith("c_") and token.startswith("nuorbp_"))
        self.w1("issue", b)
        self.assertIn("schon aktiv", self.w1("issue", a))
        self.assertEqual(self.w1("zugaenge"), f"{b} {a}")
        self.assertEqual((self.w1("revoke", a), self.w1("revoke", a)), ("OK", "OK"))
        self.assertEqual(self.w1("zugaenge"), b)
        for c in ("issue", "revoke"):
            self.assertTrue(self.w1(c, "mein-echter-zugang").startswith("FEHLER"))
        self.assertEqual(self.w1("revoke", b), "OK")
        self.assertEqual(self.w1("zugaenge"), "KEINE")

    def test_rolle_nur_wenn_routing_json_fehlt(self):
        (self.d / "state/routes.json").unlink()             # wie nach einer Ersteinrichtung
        self.assertEqual(self.w1("state"), f"ROLLE {self.url} mock-nuorb")
        self.assertEqual(self.w1("role-set", "mock-nuorb"), "OK")
        r = self.d / "admin/routing.json"
        self.assertEqual((json.loads(r.read_text())["roles"]["coding"]["target"], r.stat().st_mode & 0o777), ("local", 0o600))
        self.assertEqual(self.w1("state"), f"BEREIT {self.url}")
        vorher = r.read_bytes()
        self.assertIn("gibt es schon", self.w1("role-set", "anderes"))
        self.assertEqual(r.read_bytes(), vorher)
        r.write_text(json.dumps({"schema": 1, "roles": {}, "fallback": []}))     # vorhanden, aber ohne coding
        self.assertTrue(self.w1("state").startswith("NICHT Rolle coding hat kein Ziel, und routing.json gibt es schon"))

    def test_ohne_voraussetzungen_nicht_bereit(self):
        self.routing("openai")
        self.assertIn("schon anders zugewiesen", self.w1("state"))
        self.routing("local")
        self.cfg.write_text("providers:\n  pc-ollama:\n    api: http://127.0.0.1:9/v1\n")
        self.assertIn("nicht der Mock", self.w1("state"))
        self.assertFalse(self.tg.exists())
        self.assertEqual(os.listdir(self.d / "admin"), [])

    def test_lauscher_schreibt_in_neue_datei(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        f = self.d / "anfragen"
        p = subprocess.Popen([sys.executable, "-I", "-c", (TOOLS / "w1_e2e.py").read_text(), "lausche", str(port), str(f), "x"],
                             env={**os.environ, "NUORB_E2E_APP": str(DOCKER / "app")}, stdout=subprocess.DEVNULL)
        try:
            import urllib.request
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            for _ in range(100):
                try:
                    opener.open(f"http://127.0.0.1:{port}/a", data=b"marke", timeout=5).close()
                    break
                except OSError:
                    time.sleep(0.05)
            self.assertEqual([json.loads(z)[2] for z in f.read_text().splitlines()], ["marke"])
        finally:
            p.kill()
            p.wait(5)
        f.write_text("fremd")                               # vorhandene Datei: nie überschreiben
        self.assertTrue(self.w1("lausche", str(port), str(f), "x").startswith("FEHLER"))
        self.assertEqual(f.read_text(), "fremd")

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
        for teil in ("503 unconfirmed", "503 address_changed", "503 listener", "Benutzer von NuOrb oder Hermes",
                     "check_confirm_file targets.json da", "check_confirm_file fingerprint.key da",
                     "check_confirm_file .lock da", "VORAUSSETZUNG: Während des Laufs bestätigt niemand", "der Audit-Eintrag der Panel-Route sind hier NICHT geprüft"):
            self.assertIn(teil, t)
        # gesichert wird vor der ersten Änderung
        fn = t[t.index("w1_check() {"):]
        for davor, danach in (("sichern fingerabdruck ", "sichern targets "), ("sichern targets ", "w1_remove targets"), ("sichern config ", "w1_remove targets"),
                              ("vermerk zugang", "nuorb issue"), ("sichern rolle ", "nuorb role-set")):
            self.assertLess(fn.index(davor), fn.index(danach), davor)

    def test_gemeinsamer_rahmen_ohne_eigenes_aufraeumen(self):
        for name in ("sec-e2e-files.sh", "sec-e2e-policy.sh", "sandbox-e2e.sh"):
            t = (TOOLS / name).read_text()
            self.assertRegex(t, rf'(?m)^e2e_begin "\$[^"]*" {re.escape(name)}')
            self.assertTrue(t.endswith("\ne2e_finish\n"), name)
            self.assertNotRegex(t, r"(?m)^\s*trap [^#\n]*EXIT$", name)        # nur der trap der Bibliothek
            self.assertNotRegex(t, r"rm -rf? [^\n]*(nuorb-quarantine|\"?\$Q\b)", name)
        # Kein Test verlässt sich auf die Sperrmeldung der Sandbox (2-s-Takt, oft zu kurz sichtbar)
        self.assertNotIn("docker logs", (TOOLS / "sandbox-e2e.sh").read_text())
        for name in ("weather-e2e.py", "smarthome-e2e.py"):
            t = (TOOLS / name).read_text()
            self.assertLess(t.index("e2e_host.check_urls("), t.index("with lauf:"), name)
            self.assertLess(t.index("e2e_host.check_urls("), t.index("/api/auth/login"), name)
            self.assertLess(t.index("lauf.oeffnen("), t.index("/api/setup/apply"), name)
        self.assertLess(t.index("lauf.oeffnen("), t.index("cat > /opt/data/smarthome.env"))
        t = (TOOLS / "weather-e2e.py").read_text()
        self.assertLess(t.index('"falle", lauf.run, "cache"'), t.index("rm -f {CONF}/weather.json"))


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



class Adresswechsel(unittest.TestCase):
    """e2e-test.py, „Gehirn nutzt die neue Adresse“: echtes ask() an einem Ersatz für die Oberfläche, mit simulierter Uhr.
    So war es in der CI: Hermes startet etwa 9 s lang neu, solange kommt 503. Schon vorher treffen fremde POST ein."""

    def setUp(self):
        self.m, self.t, self.fragen, self.neu = lade("e2e_test_py", TOOLS / "e2e-test.py", {}), 0.0, 0, []
        for ziel, name, ersatz in ((self.m.time, "sleep", self.schlaf), (self.m.time, "monotonic", lambda: self.t),
                                   (self.m, "mock_saw", lambda port, marke: any(marke in x for x in self.neu))):
            p = mock.patch.object(ziel, name, ersatz)
            p.start()
            self.addCleanup(p.stop)

    def schlaf(self, s):
        self.t += s

    def req(self, methode, pfad, body=None, **k):
        if pfad != "/api/ask":
            return [f"data: {json.dumps(self.ereignis)}".encode()]
        self.fragen += 1
        self.neu.append("fremde Anfrage")
        if self.t < self.bereit:
            return self.gesperrt, {"detail": "Hermes nicht erreichbar"}
        self.angenommen += 1
        if self.angenommen > self.alt:
            self.neu.append(body["text"])
        return 200, {"run_id": "r1"}

    def lauf(self, *, bereit=0.0, gesperrt=503, alt=0, ereignis=None):
        self.bereit, self.gesperrt, self.alt, self.angenommen = bereit, gesperrt, alt, 0
        self.ereignis = ereignis or {"event": "run.completed", "output": "Testantwort"}
        self.t, self.fragen, self.neu = 0.0, 0, []
        return self.m.ask_moved(self, 18438)

    def test_neustart_und_langsamer_neustart(self):
        for bereit in (0, 9.1, 12, 60):
            ja, verlauf = self.lauf(bereit=bereit)
            self.assertTrue(ja, verlauf)
            self.assertEqual((self.angenommen, verlauf.count("HTTP 503")), (1, self.fragen - 1))

    def test_hermes_kommt_nie_wieder(self):
        ja, verlauf = self.lauf(bereit=10**6)
        self.assertEqual((ja, "angekommen, Antwort='Test" in verlauf), (False, False))
        self.assertTrue(90 <= self.t < 95, self.t)

    def test_andere_ablehnung_wird_nicht_wiederholt(self):
        for code in (400, 401, 403, 404, 409, 429, 500):
            ja, verlauf = self.lauf(bereit=5, gesperrt=code)
            self.assertEqual((ja, self.fragen), (False, 1), verlauf)
            self.assertIn(f"HTTP {code}", verlauf)

    def test_alte_adresse_hoechstens_zweimal(self):
        for alt, erwartet, fragen in ((1, True, 2), (2, True, 3), (3, False, 3), (99, False, 3)):
            ja, verlauf = self.lauf(bereit=9.1, alt=alt)
            self.assertEqual((ja, self.angenommen), (erwartet, fragen), verlauf)      # 503 verbraucht keinen dieser Versuche

    def test_leere_oder_gescheiterte_antwort_der_neuen_adresse_ist_ein_fehler(self):
        for ereignis in ({"event": "run.completed", "output": ""}, {"event": "run.failed"}, {"event": "run.cancelled"}, {"event": "anders"}):
            ja, verlauf = self.lauf(ereignis=ereignis)
            self.assertEqual((ja, self.fragen), (False, 1), verlauf)
            self.assertIn("HTTP 200, angekommen", verlauf)

    def test_mock_zaehlt_nur_diese_frage(self):
        mock.patch.stopall()
        antwort = mock.MagicMock()
        antwort.__enter__.return_value.read.return_value = b'{"texts": ["\\"Wie spaet? Kennung-1a2b\\"", "Titel"]}'
        m = lade("e2e_test_py2", TOOLS / "e2e-test.py", {})
        with mock.patch.object(m.urllib.request, "urlopen", return_value=antwort) as auf:
            self.assertEqual((m.mock_saw(18438, "Kennung-1a2b"), m.mock_saw(18438, "Kennung-ffff")), (True, False))
        self.assertEqual(auf.call_args.args[0], "http://127.0.0.1:18438/mock/seen")


if __name__ == "__main__":
    unittest.main()
