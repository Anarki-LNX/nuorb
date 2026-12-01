"""Review Welle 3b X9: die Testskripte ganz, mit einem Ersatz-docker (ersatz_docker.py) in einem Testordner. Abbruch mit
INT und TERM in jedem Abschnitt (danach ist alles bytegleich), kill -9 (der nächste Lauf räumt auf und überschreibt nie
etwas Fremdes), Zielprüfung, parallele Läufe und Exit-Codes. Nie ein echter Pfad, kein Docker."""
from __future__ import annotations

import concurrent.futures
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import _ersatz
from _lade import DOCKER, lade, temp_ordner
from test_e2e_guard import baum

T = temp_ordner("e2e-abbruch")
TOOLS = DOCKER / "tools"
YAML = importlib.util.find_spec("yaml")
YAML_DIR = os.path.dirname(os.path.dirname(YAML.origin)) if YAML and YAML.origin else ""
# Standard: je Abschnitt INT in der Mitte, TERM beim letzten Aufruf, kill -9 in der Mitte. NUORB_TEST_ABBRUCH=voll (etwa
# fünf Minuten): INT, TERM und kill -9 jeweils an beiden Stellen.
VOLL = os.environ.get("NUORB_TEST_ABBRUCH") == "voll"
SKRIPTE = ("sec-e2e-files.sh", "sec-e2e-policy.sh", "sandbox-e2e.sh")
host = lade("e2e_host_test", TOOLS / "e2e_host.py", {})
# Nur diese Programme gibt es für die Skripte, dazu docker und sleep als Ersatz (_ersatz.py)
WERKZEUGE = _ersatz.werkzeuge(*"""awk base64 basename bash cat chmod cut date diff dirname env grep head id mktemp printf python3
    rm sed seq sh sha256sum sort stat tail timeout tr true uniq wc""".split()) if shutil.which("bash") else None


def _kein_docker(*a, **k):
    raise AssertionError("docker in diesem Prozess nur mit einem Ersatz")


host.docker = _kein_docker


def container(name="nuorb-test", projekt="nuorb-ci", data="nuorb-test_data", state="nuorb-test_state", **mehr):
    def mount(ziel, vol):
        if vol and vol.startswith("/"):
            return {"Type": "bind", "Source": vol, "Destination": ziel}
        return {"Type": "volume", "Name": vol, "Destination": ziel}
    mounts = [mount(z, v) for z, v in (("/opt/data", data), ("/opt/nuorb-state", state), *mehr.items()) if v]
    return {"Name": "/" + name, "Mounts": mounts,
            "Config": {"Labels": {"com.docker.compose.project": projekt} if projekt else None}}


class Buehne:
    """Ein Testordner als Container, dazu docker und sleep im PATH."""

    def __init__(self, name: str):
        self.d = T / name
        if self.d.exists():
            shutil.rmtree(self.d)
        c = self.c = self.d / "c"
        for n in ("opt/data/memories", "opt/data/cache", "opt/data/cron", "opt/data/plugins/meins", "opt/models/voices",
                  "opt/data/installs/k1", "opt/data/nuorb-quarantine/alt", "opt/nuorb-state/hermes/logs/stt",
                  "opt/nuorb-state/policy/state/marks", "opt/nuorb-state/nuorb/config", "opt/nuorb-state/nuorb/admin",
                  "opt/nuorb-state/nuorb/llmproxy", "tmp", "run"):
            (c / n).mkdir(parents=True)
        for n, text in (("opt/data/memories/MEMORY.md", "Mein Gedächtnis\n"), ("opt/data/.env", "A=1\n"),
                        ("opt/data/config.yaml", "# Kommentar\nproviders:\n  pc-ollama:\n    api: http://127.0.0.1:9/v1\n"),
                        ("opt/data/cron/jobs.json", '{"jobs": [{"id": "echt"}]}'),
                        ("opt/data/plugins/meins/plugin.yaml", "name: meins\n"), ("opt/data/installs/k1/lock", ""),
                        ("opt/data/nuorb-quarantine/alt/daten.txt", "ECHTE ALTE DATEN"),
                        ("opt/nuorb-state/hermes/logs/stt/current", "Protokoll\n"),
                        ("opt/nuorb-state/hermes/models-status.json", "{}"),
                        ("opt/nuorb-state/policy/rules.json", '{"rules": [{"match": "x"}]}'),
                        ("opt/nuorb-state/policy/mode.json", '{"mode": "narrow", "changed": "alt"}'),
                        ("opt/nuorb-state/nuorb/config/tools.json", '{"mode": "narrow"}'),
                        ("opt/nuorb-state/nuorb/llmproxy/clients.json", '{"schema": 1, "clients": {"c_e": {"name": "echt"}}}'),
                        ("opt/nuorb-state/nuorb/llmproxy/targets.json",
                         '{"schema": 1,   "targets": {"local": {"url": "http://127.0.0.1:9/v1"}}}')):
            (c / n).write_text(text)
        (c / "opt/data/.env").chmod(0o600)
        lock = c / "opt/nuorb-state/nuorb/llmproxy/.lock"     # bleibt nach der ersten Änderung immer liegen
        lock.write_text("")
        lock.chmod(0o600)
        (c / "opt/data/cache/piper-voices").symlink_to("/opt/models/voices")
        ws = self.ws = self.d / "sb/workspace"
        ws.mkdir(parents=True)
        (ws / "projekt.txt").write_text("echter Code")
        ws.chmod(0o2750)
        (self.d / "ERSATZ").write_text("")
        (self.d / "container.json").write_text(json.dumps({
            "nuorb-test": container(), "abc123": container(),
            "nuorb-test-sandbox": {**container("nuorb-test-sandbox", data="", state="", **{"/workspace": "nuorb-test_work"}),
                                   "Image": "sha256:" + "5" * 64},
            "nuorb-test-egress": container("nuorb-test-egress", data="", state="")}))
        b = self.d / "bin"
        b.mkdir()
        self.docker = b / "docker"
        _ersatz.schreibe(self.docker, f"#!/bin/sh\nexec {sys.executable} -IS {DOCKER / 'tests/ersatz_docker.py'} \"$@\"\n")
        # ip immer mit denselben Adressen: sandbox-e2e.sh prüft in Abschnitt 4 jede Adresse des Rechners einzeln. Legte ein
        # anderer Lauf Docker-Netze an oder ab, änderte sich die Zahl der Aufrufe zwischen Zählen und Abbruch.
        for name, text in (("sleep", "exit 0"), ("ip", 'case "$*" in *"addr show") for i in 1 2; do '
                                                 'echo "$i: br$i inet 172.30.$i.1/16"; done ;; *) exit 1 ;; esac')):
            (b / name).write_text(f"#!/bin/sh\n{text}\n")
            (b / name).chmod(0o755)
        assert WERKZEUGE is not None
        # basis={}: nichts aus der Umgebung des Testprozesses, andere Testmodule ändern dort z. B. HOME
        self.env = _ersatz.umgebung(b, WERKZEUGE, basis={}, HOME=str(self.d), TMPDIR=str(self.d), LANG="C.UTF-8",
                                    FAKE_ROOT=str(self.d), FAKE_TOOLS=str(TOOLS), FAKE_APP=str(DOCKER / "app"),
                                    FAKE_YAML=YAML_DIR, NUORB_E2E_OFFLINE="1")
        self.vorher = self.stand()

    def stand(self):
        return baum(self.c), baum(self.ws.parent)

    def lauf(self, skript: str, sig: str = "", **env) -> tuple[int, str]:
        for n in ("ausgabe", "aufrufe", "geschickt"):
            (self.d / n).unlink(missing_ok=True)
        umgebung = {**self.env, "FAKE_SIGNAL": sig, **env}
        _ersatz.pruefe(umgebung, self.docker)               # vor jedem Lauf, sonst ist der Test ein Fehler (Z1)
        with open(self.d / "ausgabe", "w") as out:
            p = subprocess.Popen(["bash", str(TOOLS / skript), "nuorb-test"], env=umgebung,
                                 stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
            rc = p.wait(1200)                             # nur gegen Hänger, unter Last dauert ein Lauf viel länger
        ende = time.monotonic() + 300                     # nach kill -9 laufen Unterprozesse noch weiter
        while self.sitzung(p.pid):
            if time.monotonic() > ende:
                raise AssertionError(f"Unterprozesse von {skript} laufen noch")
            time.sleep(0.05)
        aus = (self.d / "ausgabe").read_text()
        # Kam das Signal nicht, hat der Fall nichts geprüft. Das ist immer ein Fehlschlag, nie SKIP oder Wiederholung.
        if sig and not (self.d / "geschickt").exists():
            raise AssertionError(f"{skript}: Signal {sig} nicht geschickt (Exit {rc}), Stelle nicht erreicht:\n{aus[-700:]}")
        return rc, aus

    @staticmethod
    def sitzung(sid: int) -> list[int]:
        out = []
        for pid in filter(str.isdigit, os.listdir("/proc")):
            try:
                if os.getsid(int(pid)) == sid and not Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].startswith(" Z"):
                    out.append(int(pid))
            except OSError:
                pass
        return out

    def host(self, *args: str) -> subprocess.CompletedProcess:
        _ersatz.pruefe(self.env, self.docker)
        return subprocess.run([sys.executable, str(TOOLS / "e2e_host.py"), *args], env=self.env, capture_output=True,
                              text=True, timeout=600)

    def abschnitte(self) -> dict[str, list[str]]:
        """Je Abschnitt die Stellen (Kennungen der docker-Aufrufe) in der Reihenfolge ihres ersten Auftretens. Wie oft eine
        Warteschleife denselben Aufruf wiederholt, spielt keine Rolle."""
        n: dict[str, dict[str, None]] = {}
        for z in (self.d / "aufrufe").read_text().splitlines():
            kopf, stelle = z.split("|")[:2]
            n.setdefault(kopf, {})[stelle] = None
        return {kopf: list(stellen) for kopf, stellen in n.items()}


def mitte(stellen: list[str]) -> str:
    return stellen[(len(stellen) - 1) // 2]


def mit(faelle, f):
    with concurrent.futures.ThreadPoolExecutor(int(os.environ.get("NUORB_TEST_PARALLEL", "4"))) as ex:
        return list(ex.map(f, faelle))


@unittest.skipUnless(shutil.which("bash") and YAML_DIR, "bash oder PyYAML fehlt")
class Abbruch(unittest.TestCase):
    maxDiff = 3000
    n: dict[str, dict[str, list[str]]]
    voll: dict[str, tuple[int, str, bool, Buehne]]

    @classmethod
    def setUpClass(cls):
        cls.n = {}
        cls.voll = {}
        for skript in SKRIPTE:
            b = Buehne("voll-" + skript)
            cls.voll[skript] = (*b.lauf(skript), b.stand() == b.vorher, b)
            cls.n[skript] = b.abschnitte()

    def test_voller_lauf_ist_danach_bytegleich(self):
        # Die Prüfungen selbst scheitern an den festen Antworten (Exit 1..95), hier zählt nur die Rücknahme
        for skript, (rc, aus, gleich, b) in self.voll.items():
            with self.subTest(skript):
                self.assertIn(rc, range(1, 96), aus[-1500:])
                self.assertIn("Ausgangszustand wiederhergestellt", aus)
                self.assertIn("ERGEBNIS: ", aus)
                self.assertNotIn("KONFLIKT", aus)
                self.assertNotIn("ALLES OK", aus)
                self.assertNotRegex(aus, r"(?i)command not found|(Befehl|Kommando) nicht gefunden", "Werkzeug fehlt in WERKZEUGE")
                self.assertEqual(b.stand(), b.vorher)
                self.assertTrue(gleich)

    def test_ohne_startbares_ersatz_docker_beginnt_kein_lauf(self):
        b = Buehne("startfehler")
        b.docker.chmod(0o644)                               # wie auf noexec: bash und Python überspringen es
        for f in (lambda: b.lauf("sec-e2e-files.sh"), lambda: b.host("name", "nuorb-test")):
            with self.assertRaisesRegex(AssertionError, "startet"):
                f()
        self.assertFalse((b.d / "ausgabe").exists() or (b.d / "aufrufe").exists())

    def test_es_werden_wirklich_alle_abschnitte_erreicht(self):
        for skript, pflicht in (("sec-e2e-files.sh", "start 0 1 2 3 4 5 5b 5c 5d 6 7 8"),
                                ("sec-e2e-policy.sh", "start 1 2 3 4 5 6 7 9 10 11 12 13"),
                                ("sandbox-e2e.sh", "start 0 1 2 3 4 5 6")):
            fehlt = set(pflicht.split()) - set(self.n[skript])
            self.assertEqual(fehlt, set(), skript)
        for skript, zeichen in (("sec-e2e-files.sh", ("W1: Rolle coding", "W1: vorhandene targets.json bytegleich zurück",
                                                      "W1: anderer Besitzer am selben Port")),
                                ("sec-e2e-policy.sh", ("Reste eines erweiterten Laufs angelegt", "Profil x und Generation",
                                                       "rules.json zurückgesetzt")),
                                ("sandbox-e2e.sh", ("G5-Gegenprobe: nuorb liest dieselbe Datei",))):
            for z in zeichen:
                self.assertIn(z, self.voll[skript][1])

    def test_stellen_haengen_nicht_von_last_und_umgebung_ab(self):
        # Wie im vollen Lauf: Andere Module haben die Umgebung geändert, und jeder docker-Aufruf dauert verschieden lang
        fremd = {"HOME": "/nicht/da", "LANG": "de_DE.UTF-8", "TMPDIR": "/nicht/da", "NUORB_LAN_PROBE": "192.168.1.50",
                 "NUORB_REBIND_NAMES": "a.test b.test", "NUORB_E2E_SKIP_A1": "1", "NUORB_E2E_REQUIRE_CODING": "1",
                 "NUORB_BLOCK_PORTS": "1", "HERMES_HOME": "/nicht/da", "UI_CONFIG": "/nicht/da", "BASH_ENV": "/nicht/da"}
        with mock.patch.dict(os.environ, fremd):
            buehnen = {s: Buehne("last-" + s) for s in SKRIPTE}
        mit(SKRIPTE, lambda s: buehnen[s].lauf(s, FAKE_LANGSAM="0.08"))
        for s, b in buehnen.items():
            with self.subTest(s):
                bekannt = {x for stellen in self.n[s].values() for x in stellen}
                neu = [z for z in (b.d / "aufrufe").read_text().splitlines() if z.split("|")[1] not in bekannt]
                self.assertEqual(neu, [], "Aufrufe, deren Inhalt sich von Lauf zu Lauf ändert")
                self.assertEqual(b.abschnitte(), self.n[s])
                self.assertEqual(b.stand(), b.vorher)

    def test_nicht_geschicktes_signal_ist_ein_fehlschlag(self):
        for stelle in ("4|25", f"4|{'0' * 16}", f"99|{self.n['sandbox-e2e.sh']['4'][0]}"):
            for sig in ("TERM", "KILL"):
                with self.subTest(stelle=stelle, sig=sig), self.assertRaisesRegex(AssertionError, "nicht geschickt"):
                    Buehne("ohne-signal").lauf("sandbox-e2e.sh", f"{stelle}|{sig}")

    def pruefe_signale(self, skript):
        faelle = []
        for abschnitt, n in self.n[skript].items():
            if abschnitt == "start":
                continue
            for sig, k in (("INT", mitte(n)), ("TERM", n[-1]), ("TERM", mitte(n)), ("INT", n[-1]))[:4 if VOLL else 2]:
                if (abschnitt, k, sig) not in faelle:
                    faelle.append((abschnitt, k, sig))

        def eins(fall):
            abschnitt, k, sig = fall
            b = Buehne(f"sig-{skript}-{abschnitt}-{k}-{sig}")
            try:
                rc, aus = b.lauf(skript, f"{abschnitt}|{k}|{sig}")
            except AssertionError as exc:                   # als Fehlschlag dieses Falls melden, die anderen laufen weiter
                return fall, None, False, str(exc)
            gut = b.stand() == b.vorher
            shutil.rmtree(b.d)
            return fall, rc, gut, aus[-700:]
        for fall, rc, gut, aus in mit(faelle, eins):
            with self.subTest(fall=fall):
                self.assertIsNotNone(rc, aus)
                self.assertTrue(gut, f"nicht bytegleich: {aus}")
                # Trifft das Signal die letzte Rücknahme, läuft sie zu Ende und das normale Ergebnis gilt
                self.assertTrue(rc == {"INT": 130, "TERM": 143}[fall[2]] or (1 <= rc <= 95 and "ERGEBNIS: " in aus), (rc, aus))
                self.assertNotIn("ALLES OK", aus)

    def test_int_und_term_files(self):
        self.pruefe_signale("sec-e2e-files.sh")

    def test_int_und_term_policy(self):
        self.pruefe_signale("sec-e2e-policy.sh")

    def test_int_und_term_sandbox(self):
        self.pruefe_signale("sandbox-e2e.sh")

    def test_fingerprint_key(self):
        # Fehlte sie vorher (alle anderen Läufe hier), fehlt sie danach wieder. Gab es sie, bleibt sie bytegleich.
        self.assertFalse((self.voll["sec-e2e-files.sh"][3].c / "opt/nuorb-state/nuorb/llmproxy/fingerprint.key").exists())
        for sig in ("", f"5d|{self.n['sec-e2e-files.sh']['5d'][-1]}|TERM"):
            b = Buehne("fingerabdruck")
            fp = b.c / "opt/nuorb-state/nuorb/llmproxy/fingerprint.key"
            fp.write_bytes(bytes(range(32)))
            fp.chmod(0o600)
            vorher = b.stand()
            _rc, aus = b.lauf("sec-e2e-files.sh", sig)
            self.assertEqual(b.stand(), vorher, aus[-700:])

    def test_g5_mit_echtem_setgid(self):
        aus = self.voll["sandbox-e2e.sh"][1]
        for z in ("vorher kommt uid 65534 nicht in /workspace", "wirklich offen (Modus 2755)", "uid 65534 listet /workspace",
                  "uid 65534 liest die Probedatei", "/workspace zurückgesetzt, Probedatei entfernt", "/workspace wieder 2750",
                  "Probedatei weg", "danach kommt uid 65534 wieder nicht hinein"):
            self.assertRegex(aus, rf"(?m)^OK   G5[^\n]*{re.escape(z)}")
        # Voraussetzung des ganzen Tests: chmod 0755 lässt hier das Setgid-Bit stehen (GNU chmod, wie in der Sandbox)
        d = T / "setgid"
        d.mkdir()
        d.chmod(0o2750)
        subprocess.run(["chmod", "0755", str(d)], check=True)
        self.assertEqual(d.stat().st_mode & 0o7777, 0o2755)

    def test_g5_probe_nie_mit_fremder_gruppe_oder_ohne_start(self):
        # Mit der Gruppe 10010 (wie bei docker exec, ov6) oder ohne gestarteten Container ist jede Zeile ein FAIL
        for fall, text in (("gruppe", "FEHLER Probe nicht unbeteiligt: .*Gruppen \\[65534, 10010\\]"),
                           ("start", "FEHLER Probe lief nicht")):
            with self.subTest(fall):
                b = Buehne("g5-" + fall)
                _rc, aus = b.lauf("sandbox-e2e.sh", FAKE_G5=fall)
                self.assertEqual(len(re.findall(rf"(?m)^FAIL G5[^\n]*uid 65534[^\n]*{text}", aus)), 4, aus[-3000:])
                self.assertNotRegex(aus, r"(?m)^OK   G5[^\n]*uid 65534")
                self.assertFalse((b.d / "g5-container").exists(), "auch ein nie gestarteter Container wird entfernt")
                self.assertEqual(b.stand(), b.vorher)
        self.assertNotIn("docker exec -u 65534", (TOOLS / "sandbox-e2e.sh").read_text())

    def test_g5_container_wird_nach_abbruch_entfernt(self):
        zeilen = (self.voll["sandbox-e2e.sh"][3].d / "aufrufe").read_text().splitlines()
        stelle = next(z for z in zeilen if z.split("|")[2].startswith("'run --rm")).split("|")[1]
        for sig in ("INT", "TERM", "KILL"):
            with self.subTest(sig):
                b = Buehne("g5-container")
                b.lauf("sandbox-e2e.sh", f"5|{stelle}|{sig}", FAKE_G5="rest")
                if sig == "KILL":
                    self.assertTrue((b.d / "g5-container").exists())
                    r = b.host("start", "nuorb-test", "naechster", str(os.getpid()))
                    self.assertEqual(r.returncode, 0, r.stderr)
                    lauf, name = r.stdout.split()
                    self.assertEqual(b.host("ende", name, lauf).returncode, 0)
                self.assertFalse((b.d / "g5-container").exists())
                self.assertEqual(b.stand(), b.vorher)
        # gleicher Name, aber nicht unser Label: bleibt, KONFLIKT
        b = Buehne("g5-fremder-container")
        b.lauf("sandbox-e2e.sh", f"5|{stelle}|KILL", FAKE_G5="rest")
        f = b.d / "g5-container"
        cid, cname, _label = f.read_text().split()
        f.write_text(f"{cid} {cname} fremd")
        r = b.host("start", "nuorb-test", "naechster", str(os.getpid()))
        self.assertEqual((r.returncode, f.exists()), (97, True))
        self.assertIn("KONFLIKT Wegwerf-Container", r.stderr)

    def test_g5_abbruch_bei_offenem_ordner(self):
        vor = self.g5_oeffnen()
        stellen = self.n["sandbox-e2e.sh"]["5"]
        nach = stellen[stellen.index(vor) + 1]              # nächster neuer Aufruf, /workspace ist da sicher offen
        for sig in ("INT", "TERM", "KILL"):
            for k in (vor, nach):
                with self.subTest(sig=sig, k=k):
                    b = Buehne("g5-offen")
                    b.lauf("sandbox-e2e.sh", f"5|{k}|{sig}")
                    if sig == "KILL":
                        self.assertEqual(b.ws.stat().st_mode & 0o7777, 0o2755)
                        self.assertEqual(len(list(b.ws.glob(".e2e-g5-*"))), 1)
                        # Die Reste nimmt der nächste Lauf zurück, auch ein anderes Skript, und arbeitet dann normal weiter
                        rc, aus = b.lauf("sec-e2e-files.sh")
                        self.assertIn("werden geprüft und zurückgenommen", aus)
                        self.assertIn("Ausgangszustand wiederhergestellt", aus)
                        self.assertNotIn("KONFLIKT", aus)
                    self.assertEqual(b.stand(), b.vorher)

    def g5_oeffnen(self) -> str:
        zeilen = (self.voll["sandbox-e2e.sh"][3].d / "aufrufe").read_text().splitlines()
        return next(z for z in zeilen if " oeffnen .e2e-g5-" in z).split("|")[1]

    def test_g5_fremder_modus_und_fremde_datei_bleiben(self):
        k = self.g5_oeffnen()
        for modus, inhalt in ((0o755, None), (0o2775, None), (0o2700, None), (0o2755, "FREMD")):
            with self.subTest(modus=f"{modus:o}", inhalt=inhalt):
                b = Buehne("g5-fremd")
                b.lauf("sandbox-e2e.sh", f"5|{k}|KILL")
                b.ws.chmod(modus)
                f = next(b.ws.glob(".e2e-g5-*"))
                if inhalt:
                    f.write_text(inhalt)
                r = b.host("start", "nuorb-test", "naechster", str(os.getpid()))
                self.assertEqual(r.returncode, 97, r.stderr)
                self.assertIn("KONFLIKT Sandbox nuorb-test-sandbox", r.stderr)
                if inhalt:
                    self.assertEqual(f.read_text(), inhalt)
                else:
                    self.assertEqual(b.ws.stat().st_mode & 0o7777, modus)
                self.assertEqual((b.ws / "projekt.txt").read_text(), "echter Code")

    def test_hup(self):
        b = Buehne("hup")
        rc, aus = b.lauf("sec-e2e-files.sh", f"4|{self.n['sec-e2e-files.sh']['4'][0]}|HUP")
        self.assertEqual((rc, b.stand() == b.vorher), (129, True), aus[-700:])

    def test_signal_waehrend_des_starts(self):
        for k in self.n["sec-e2e-files.sh"]["start"]:
            with self.subTest(k):
                b = Buehne(f"start-{k}")
                rc, aus = b.lauf("sec-e2e-files.sh", f"start|{k}|TERM")
                self.assertEqual((rc, b.stand() == b.vorher), (143, True), aus[-700:])

    def test_kill9_und_naechster_lauf(self):
        faelle = [(s, a, k) for s in SKRIPTE for a, n in self.n[s].items() if a != "start"
                  for k in ({mitte(n), n[-1]} if VOLL else {mitte(n)})]

        def eins(fall):
            skript, abschnitt, k = fall
            b = Buehne(f"kill-{skript}-{abschnitt}-{k}")
            try:
                rc, _aus = b.lauf(skript, f"{abschnitt}|{k}|KILL")
            except AssertionError as exc:
                return fall, None, False, False, None, str(exc)
            tot = b.stand()
            r = b.host("start", "nuorb-test", "naechster", str(os.getpid()))
            if r.returncode == 0:
                lauf, name = r.stdout.split()
                e = b.host("ende", name, lauf)
                # Nach kill -9 wird ein neueres s6-Protokoll nie gelöscht, sondern liegt mit HINWEIS daneben. Sonst bytegleich.
                neuer = list((b.c / "opt/nuorb-state/hermes/logs").glob("stt.e2e-neuer-*"))
                gut = e.returncode == 0 and len(neuer) == r.stderr.count("neuere Dateien liegen in")
                for n in neuer:
                    gut = gut and baum(n).keys() == {"current"} and (n / "current").read_text() == "neu\n"
                    shutil.rmtree(n)
                gut = gut and b.stand() == b.vorher
            else:
                # Stand nicht vermerkt (Abbruch zwischen Änderung und Vermerk): klare Meldung, nichts überschrieben
                jetzt = b.stand()[0]
                gut = r.returncode == 97 and "KONFLIKT" in r.stderr and all(
                    jetzt.get(p) in (tot[0].get(p), b.vorher[0].get(p))
                    for p in (set(tot[0]) | set(jetzt)) if ".e2e-lauf" not in p and p.count("nuorb-quarantine") == 0)
            alt = (b.c / "opt/data/nuorb-quarantine/alt/daten.txt").read_text() == "ECHTE ALTE DATEN"
            shutil.rmtree(b.d)
            return fall, rc, gut, alt, r.returncode, r.stderr[-600:]
        erg = mit(faelle, eins)
        for fall, rc, gut, alt, start_rc, err in erg:
            with self.subTest(fall=fall):
                self.assertIn(rc, (-9, *range(1, 96)), err)
                self.assertTrue(gut and alt, (start_rc, err))
        self.assertGreater(sum(e[4] == 0 for e in erg), len(erg) * 3 // 4, "meist geht alles vollständig zurück")

    def test_kill9_und_fremde_aenderung(self):
        b = Buehne("kill-fremd")
        rc, _aus = b.lauf("sec-e2e-files.sh", f"4|{self.n['sec-e2e-files.sh']['4'][0]}|KILL")
        self.assertEqual(rc, -9)
        m = b.c / "opt/data/memories/MEMORY.md"
        self.assertTrue(m.is_symlink())
        m.unlink()
        m.write_text("NEUER INHALT DES BESITZERS\n")
        for skript in SKRIPTE:                            # jeder weitere Lauf bricht vor seinem ersten Eingriff ab
            with self.subTest(skript):
                rc, aus = b.lauf(skript)
                self.assertEqual(rc, 97, aus)
                self.assertIn("FAIL Reste eines abgebrochenen Laufs", aus)
                self.assertNotIn("== 2", aus)
                self.assertEqual(m.read_text(), "NEUER INHALT DES BESITZERS\n")
                reste = [f.read_text() for f in m.parent.glob(".e2e-*-memory")]
                self.assertEqual(reste, ["Mein Gedächtnis\n"])

    def test_paralleler_lauf_wird_abgelehnt(self):
        b = Buehne("parallel")
        r = b.host("start", "nuorb-test", "erster", str(os.getpid()))
        self.assertEqual(r.returncode, 0, r.stderr)
        lauf, name = r.stdout.split()
        mittendrin = b.stand()
        for skript in SKRIPTE:
            rc, aus = b.lauf(skript)
            self.assertEqual(rc, 97, aus)
            self.assertIn("läuft gerade, nichts geändert", aus)
            self.assertEqual(b.stand(), mittendrin)
        self.assertEqual(b.host("ende", name, lauf).returncode, 0)
        self.assertEqual(b.stand(), b.vorher)

    def test_alter_rest_ohne_kennung_bricht_ab(self):
        b = Buehne("alt")
        (b.c / "opt/nuorb-state/policy/.rules.e2e-original").write_text("alt")
        vorher = b.stand()
        for skript in SKRIPTE:
            rc, aus = b.lauf(skript)
            self.assertEqual((rc, b.stand() == vorher), (97, True), aus)
            self.assertIn("ohne Laufkennung", aus)

    def test_vorhandene_daten_des_besitzers_bleiben(self):
        # Liegt an einer Stelle des Tests schon etwas Echtes, bricht er vor dem Eingriff ab und setzt 1 bis 8 zurück
        b = Buehne("ssh")
        (b.c / "opt/data/.ssh").mkdir()
        (b.c / "opt/data/.ssh/config").write_text("Host echt\n")
        vorher = b.stand()
        rc, aus = b.lauf("sec-e2e-policy.sh")
        self.assertEqual((rc, b.stand() == vorher), (97, True), aus[-600:])
        self.assertIn("gibt es schon", aus)

    def test_kein_testcontainer_aendert_nichts(self):
        for info in (container("nuorb"), container("nuorb-1"), container("produktion-test"),
                     container(data="nuorb_data"), container(state="/srv/nuorb")):
            b = Buehne("ziel")
            (b.d / "container.json").write_text(json.dumps({"nuorb-test": info}))
            for skript in SKRIPTE:
                with self.subTest(info=info, skript=skript):
                    rc, aus = b.lauf(skript)
                    self.assertEqual((rc, b.stand() == b.vorher), (98, True), aus)
                    self.assertNotIn("exec", (b.d / "aufrufe").read_text())


class SandboxEingriff(unittest.TestCase):
    """e2e_sandbox.py direkt, mit einem echten Setgid-Ordner."""
    NAME = ".e2e-g5-0123456789ab"

    def setUp(self):
        self.m = lade("e2e_sandbox_test", TOOLS / "e2e_sandbox.py", {})
        self.w = T / f"eingriff-{self._testMethodName}"
        self.w.mkdir()
        self.w.chmod(0o2750)
        self.m.W = str(self.w)

    def ruf(self, cmd, offen="2755", modus="2750", name=NAME):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.m.main(["x", cmd, name, "g5 x", offen, modus])
        return out.getvalue().strip()

    def stand(self):
        return f"{self.w.stat().st_mode & 0o7777:o}", sorted(os.listdir(self.w))

    def test_hin_zurueck_und_mehrfach(self):
        self.assertEqual((self.ruf("oeffnen"), self.stand()), ("OFFEN", ("2755", [self.NAME])))
        self.assertEqual((self.w / self.NAME).stat().st_mode & 0o7777, 0o644)
        for _ in range(2):
            self.assertEqual((self.ruf("zurueck"), self.stand()), ("OK", ("2750", [])))

    def test_unerwarteter_stand_aendert_nichts(self):
        self.w.chmod(0o2770)
        self.assertIn("nichts geändert", self.ruf("oeffnen"))
        self.assertEqual(self.stand(), ("2770", []))
        self.w.chmod(0o2750)
        (self.w / self.NAME).write_text("FREMD")
        self.assertIn("FileExistsError", self.ruf("oeffnen"))
        self.assertIn("fremd, bleibt", self.ruf("zurueck"))
        self.assertEqual((self.stand(), (self.w / self.NAME).read_text()), (("2750", [self.NAME]), "FREMD"))
        self.assertIn("ValueError", self.ruf("zurueck", name="projekt.txt"))

    def test_kern_streicht_setgid(self):
        # Wie ein Prozess außerhalb der Gruppe: fchmod auf den Ordner verliert beim Öffnen das Setgid-Bit
        echt = os.fchmod
        with mock.patch.object(os, "fchmod", lambda fd, m: echt(fd, m & ~0o2000 if m == 0o2755 else m)):
            self.assertEqual(self.ruf("oeffnen"), "NEIN Modus nach dem Öffnen 755 statt 2755, danach wieder 2750")
        self.assertEqual(self.stand(), ("2750", []))

    def test_protokoll_ohne_offenen_modus_wird_nicht_geraten(self):
        with mock.patch.object(host, "target", return_value="nuorb-test-sandbox"):      # docker bleibt gesperrt
            self.assertFalse(host.sandbox_back({"container": "x", "datei": "/workspace/x", "text": "g5", "modus": "2750"}))


class UnbeteiligteProbe(unittest.TestCase):
    """e2e_host.other_probe mit ersetztem docker, der Probecode läuft einmal wirklich."""
    RUN = "0123456789ab"

    def probe(self, antwort, mounts=None, image="sha256:" + "5" * 64, pfad="/workspace", rc=0):
        info = {**container("nuorb-test-sandbox", data="", state=""), "Image": image}
        info["Mounts"] = [{"Type": "volume", "Name": "nuorb-test_work", "Destination": "/workspace"}] if mounts is None else mounts
        self.run_args = None

        def docker(*a, **k):
            if a[0] == "run":
                self.run_args = a
                return subprocess.CompletedProcess(a, rc, antwort if isinstance(antwort, bytes) else json.dumps(antwort).encode(), b"grund")
            return subprocess.CompletedProcess(a, 0, json.dumps([info]).encode(), b"")
        with mock.patch.object(host, "docker", docker):
            return host.other_probe("nuorb-test-sandbox", self.RUN, "list", pfad)

    def test_nur_als_unbeteiligter(self):
        gut = {"uid": [65534] * 3, "gid": [65534] * 3, "gruppen": [65534], "antwort": "DENIED"}
        self.assertEqual(self.probe(gut), "DENIED")
        self.assertEqual(self.probe({**gut, "gruppen": []}), "DENIED")
        assert self.run_args is not None
        self.assertNotIn("--group-add", self.run_args)
        self.assertEqual([a for a in self.run_args if a in ("-v", "--volume", "--privileged")], [])
        self.assertEqual(self.run_args.count("--mount"), 1)
        for falsch in ({"gruppen": [65534, 10010]}, {"gruppen": [10010]}, {"gruppen": [0]}, {"gruppen": None},
                       {"uid": [65534, 0, 65534]}, {"gid": [10010] * 3}):
            self.assertTrue(self.probe({**gut, **falsch}).startswith("FEHLER Probe nicht unbeteiligt"), falsch)
        for leer in (b"", b"DENIED", b"[]", {"antwort": "DENIED"}):
            self.assertTrue(self.probe(leer, rc=125).startswith("FEHLER Probe lief nicht (Exit 125): grund"), leer)
        self.assertTrue(self.probe(gut, rc=1).startswith("FEHLER"))

    def test_volume_image_und_pfad_werden_vorher_geprueft(self):
        v = {"Type": "volume", "Name": "nuorb-test_work", "Destination": "/workspace"}
        for falsch in ({"mounts": []}, {"mounts": [v, v]}, {"mounts": [{**v, "Destination": "/x"}]},
                       {"mounts": [{"Type": "bind", "Source": "/srv", "Destination": "/workspace"}]},
                       {"mounts": [{**v, "Name": "fremd_work"}]}, {"mounts": [{**v, "Name": "nuorb-test_work,readonly=false"}]},
                       {"image": "nuorb-sandbox:dev"}, {"pfad": "/etc"}, {"pfad": "/workspace/../etc"}):
            self.assertTrue(self.probe({}, **falsch).startswith("FEHLER"), falsch)
            self.assertIsNone(self.run_args, falsch)

    def test_probecode(self):
        d = T / "probecode"
        d.mkdir()
        for art, pfad, erwartet in (("list", d, "OPEN"), ("read", d / "weg", "ERR:ENOENT")):
            r = subprocess.run([sys.executable, "-I", "-c", host.OTHER_CODE, art, str(pfad)], capture_output=True, text=True)
            a = json.loads(r.stdout)
            self.assertEqual((a["antwort"], a["uid"], a["gruppen"]), (erwartet, list(os.getresuid()), os.getgroups()))
        if os.geteuid() != 0:
            d.chmod(0)
            r = subprocess.run([sys.executable, "-I", "-c", host.OTHER_CODE, "list", str(d)], capture_output=True, text=True)
            d.chmod(0o700)
            self.assertEqual(json.loads(r.stdout)["antwort"], "DENIED")


class Zielpruefung(unittest.TestCase):
    def ziel(self, info, main=True, ref="abc123"):
        raw = json.dumps([info] if info else []).encode()
        alt = host.docker
        host.docker = lambda *a, **k: subprocess.CompletedProcess(a, 0 if info else 1, raw, b"")
        try:
            return host.target(ref, main)
        except host.Abbruch as exc:
            return exc.code
        finally:
            host.docker = alt

    def test_erlaubte_testcontainer(self):
        for name, projekt, data, state in (
                ("nuorb-test", "nuorb-ci", "nuorb-test_data", "nuorb-test_state"),
                ("nuorb-test", "nuorb-mig", "nuorb-migfake_data", "nuorb-migfake_state"),
                ("nuorb-test", "nuorb-v078i", "nuorb-v078i-ca2c17b_data", "nuorb-v078i-ca2c17b_state"),
                ("nuorb-sbxov3-test", "nuorb-sbxov3", "nuorb-sbxov3_data", "nuorb-sbxov3_state"),
                ("nuorb-test", None, "nuorb-test_data", "nuorb-test_state")):
            self.assertEqual(self.ziel(container(name, projekt, data, state)), name)   # Name, nicht die ID aus dem Aufruf

    def test_abgelehnt_auch_mit_container_id(self):
        for name in ("nuorb", "nuorb-1", "nuorb-nuorb-1", "meintest", "test", "nuorb_test", "prod-nuorb-test", "nuorb-prod",
                     "nuorb-gatee", "nuorb-latest", "nuorb-test/x", "nuorb-testx_", "NUORB-TEST", ""):
            self.assertEqual(self.ziel(container(name)), 98, name)
            self.assertEqual(self.ziel(container(name), main=False), 98, name)

    def test_echte_volumes_und_projekte(self):
        for info in (container(projekt="nuorb"), container(projekt="homeassistant"), container(data="nuorb_data"),
                     container(state="nuorb_state"), container(data="/srv/data"), container(data="", state=""),
                     container(data="paperless_data"), container(data="nuorb-prod_data"),
                     container(**{"/opt/models": "nuorb_models"})):
            self.assertEqual(self.ziel(info), 98, info)
        self.assertEqual(self.ziel(container(data="", state=""), main=False), "nuorb-test")    # Sandbox und Proxy
        self.assertEqual(self.ziel(container(**{"/x": "nuorb_data"}), main=False), 98)

    def test_nicht_gefunden(self):
        self.assertEqual(self.ziel(None), 99)
        self.assertEqual(self.ziel(container(), ref="-f"), 99)
        self.assertEqual(self.ziel(container(), ref=""), 99)

    def test_besitzer_lebt_tot_unklar(self):
        import base64
        me = host.owner(os.getpid())

        def mit_(**kw):
            return base64.b64encode(json.dumps({**json.loads(base64.b64decode(me)), **kw}).encode()).decode()
        self.assertIs(host.alive(me), True)
        for tot in (mit_(start="1"), mit_(pid=2 ** 22 + 5), mit_(boot="anderer Start")):
            self.assertIs(host.alive(tot), False)
        for unklar in (mit_(rechner="anderer"), mit_(ns="pid:[1]"), mit_(boot=""), mit_(start=""), "kaputt", ""):
            self.assertIsNone(host.alive(unklar), unklar)

    def test_adressen_muessen_zum_container_gehoeren(self):
        import base64
        import ssl

        def pem(b):
            return f"-----BEGIN CERTIFICATE-----\n{base64.b64encode(b).decode()}\n-----END CERTIFICATE-----\n"
        alt = host.docker, ssl.get_server_certificate
        try:
            for eigen, fremd, url, gut in ((pem(b"a"), pem(b"a"), "https://127.0.0.1:19444", True),
                                           (pem(b"a") + pem(b"ca"), pem(b"a"), "https://127.0.0.1:19444", True),
                                           (pem(b"a"), pem(b"b"), "https://127.0.0.1:8444", False),
                                           (pem(b"a"), pem(b"a"), "http://127.0.0.1:19444", False),
                                           ("", pem(b"a"), "https://127.0.0.1:19444", False)):
                host.docker = lambda *a, e=eigen, **k: subprocess.CompletedProcess(a, 0, e.encode(), b"")
                ssl.get_server_certificate = lambda *a, f=fremd, **k: f
                if gut:
                    host.check_urls("nuorb-test", url)
                else:
                    with self.assertRaises(host.Abbruch) as e:
                        host.check_urls("nuorb-test", url)
                    self.assertEqual(e.exception.code, 98)
        finally:
            host.docker, ssl.get_server_certificate = alt


@unittest.skipUnless(shutil.which("bash"), "bash fehlt")
class ExitCodes(unittest.TestCase):
    def ende(self, fails, skips, **env):
        r = subprocess.run(["bash", "-c", 'FAILS=0; ok() { echo "OK $1"; }; fail() { FAILS=$((FAILS + 1)); }; . "$1"; '
                            f"FAILS={fails}; for _ in $(seq 1 {skips}); do skip_coding x y; done; e2e_finish", "bash",
                            str(TOOLS / "sec-e2e-lib.sh")], capture_output=True, text=True,
                           env={**_ersatz.umgebung(_ersatz.werkzeuge()), **env})
        return r.returncode, r.stdout

    def test_skip_ist_nie_alles_ok(self):
        self.assertEqual(self.ende(0, 0)[0], 0)
        self.assertIn("ALLES OK", self.ende(0, 0)[1])
        rc, aus = self.ende(0, 1, NUORB_E2E_REQUIRE_CODING="0")
        self.assertEqual(rc, 96)
        self.assertIn("UNVOLLSTÄNDIG", aus)
        self.assertNotIn("ALLES OK", aus)
        self.assertTrue(aus.endswith("\nE2E-ERGEBNIS - 96 skip=x\n"), aus)
        self.assertEqual(self.ende(0, 2, NUORB_E2E_RELEASE="1")[0], 2)             # Release-Nachweis: jeder SKIP ist FAIL
        self.assertEqual(self.ende(0, 2, NUORB_E2E_REQUIRE_CODING="1")[0], 2)      # Overlay Pflicht: FAIL
        self.assertEqual([self.ende(n, 1, NUORB_E2E_REQUIRE_CODING="0")[0] for n in (3, 95, 96, 300)], [3, 95, 95, 95])

    def lib(self, befehl, **env):
        return subprocess.run(["bash", "-c", 'FAILS=0; ok() { echo "OK $1"; }; fail() { echo "FAIL $1"; FAILS=$((FAILS + 1)); }; '
                               f'. "$1"; {befehl}', "bash", str(TOOLS / "sec-e2e-lib.sh")], capture_output=True, text=True,
                              env={**_ersatz.umgebung(_ersatz.werkzeuge()), **env})

    def test_exit_0_nur_mit_ergebnis(self):
        for befehl in ("true", "fail x", "exit 0", "ok x; exit 0"):        # abgeschnitten, mit und ohne FAIL
            r = self.lib(befehl)
            self.assertEqual(r.returncode, 1, befehl)
            self.assertIn("ohne Ergebnis beendet", r.stderr)
            self.assertNotIn("ALLES OK", r.stdout)
        self.assertEqual(self.lib("exit 98").returncode, 98)
        # die echten Skripte, abgeschnitten direkt vor e2e_finish und in der Mitte (docker und e2e_host.py ersetzt)
        for name in SKRIPTE:
            t = (TOOLS / name).read_text()
            self.assertEqual(t.count("e2e_finish\n"), 1, name)
            d = T / "abgeschnitten"
            shutil.rmtree(d, ignore_errors=True)
            shutil.copytree(TOOLS, d, ignore=shutil.ignore_patterns("coding-poc*", "__pycache__"))
            b = Buehne("abgeschnitten-buehne")
            (d / name).write_text(t.removesuffix("e2e_finish\n"))
            r = subprocess.run(["bash", str(d / name), "nuorb-test"], env=b.env, stdin=subprocess.DEVNULL, capture_output=True,
                               text=True, timeout=1200)
            self.assertEqual(r.returncode, 1, name)
            self.assertIn("ohne Ergebnis beendet", r.stderr)
            self.assertNotIn("E2E-ERGEBNIS", r.stdout)

    def test_entfallene_falle_zaehlt(self):
        falle = "e2e_g() { echo OHNE; }; e2e_trap_link memory /p/MEMORY.md /z; "
        r = self.lib(falle + "e2e_finish")
        self.assertEqual(r.returncode, 96)
        self.assertIn("SKIP [falle-memory]", r.stdout)
        self.assertTrue(r.stdout.endswith("E2E-ERGEBNIS - 96 skip=falle-memory\n"))
        self.assertEqual(self.lib(falle + "e2e_finish", NUORB_E2E_REQUIRE_CODING="1").returncode, 1)
        # Nur lesend eingehängt: eigener strenger Nachweis statt SKIP, ohne ihn FAIL
        for antwort, rc in (("DENIED", 0), ("OPEN", 1), ("", 1), ("ERR:ENOENT", 1)):
            probe = f'probe() {{ if [ "$2" = exists ]; then echo DA; else echo "{antwort}"; [ "$1$2$3" = hermescreate/m/v ]; fi; }}; '
            r = self.lib(probe + "e2e_g() { echo NURLESEND; }; e2e_trap_link voice /m/v/falle /z; e2e_finish",
                         NUORB_E2E_REQUIRE_CODING="1")
            self.assertEqual(r.returncode, rc, r.stdout)

    def ergebnis(self, skript, rc, zeilen, **env):
        log = T / "ergebnis.log"
        log.write_text(zeilen)
        return subprocess.run(["bash", "-Eeuo", "pipefail", "-c", '. "$1"; r=0; er_pruefe "$2" "$3" "$4" || r=$?; exit "$r"', "bash",
                               str(TOOLS / "ci-ergebnis.sh"), skript, str(rc), str(log)], capture_output=True, text=True,
                              env={**_ersatz.umgebung(_ersatz.werkzeuge()), **env})

    def test_nur_erlaubte_auslassungen(self):
        f, p = "sec-e2e-files.sh", "sec-e2e-policy.sh"
        for skript, rc, zeile, erwartet in (
                (f, 0, f"E2E-ERGEBNIS {f} 0 skip=-", 0), (f, 0, "", 1), (f, 0, f"E2E-ERGEBNIS {p} 0 skip=-", 1),
                (f, 0, f"E2E-ERGEBNIS {f} 0 skip=5c", 1), (f, 0, f"E2E-ERGEBNIS {f} 0 skip=-\nnoch etwas", 1),
                (f, 96, f"E2E-ERGEBNIS {f} 96 skip=5c,5d", 96), (f, 96, f"E2E-ERGEBNIS {f} 96 skip=5d", 96),
                (p, 96, f"E2E-ERGEBNIS {p} 96 skip=13", 96), (p, 96, f"E2E-ERGEBNIS {p} 96 skip=13,9", 1),
                (p, 96, f"E2E-ERGEBNIS {p} 96 skip=5c", 1), (f, 96, f"E2E-ERGEBNIS {f} 96 skip=5c,falle-memory", 1),
                (f, 96, f"E2E-ERGEBNIS {f} 96 skip=5d-zustand", 1), (f, 96, f"E2E-ERGEBNIS {f} 96 skip=-", 1),
                (f, 96, f"E2E-ERGEBNIS {f} 96 skip=", 1), (f, 96, f"E2E-ERGEBNIS {f} 96 skip=*", 1), (f, 96, "SKIP [5c]", 1),
                ("sandbox-e2e.sh", 96, "E2E-ERGEBNIS sandbox-e2e.sh 96 skip=rebind", 1),
                (f, 3, f"E2E-ERGEBNIS {f} 3 skip=-", 1), (f, 97, "", 1), (f, 143, "", 1)):
            with self.subTest(zeile=zeile, rc=rc):
                r = self.ergebnis(skript, rc, f"OK   etwas\n{zeile}\n")
                self.assertEqual((r.returncode, r.stderr), (erwartet, ""), r.stdout)
                r = self.ergebnis(skript, rc, f"OK   etwas\n{zeile}\n", NUORB_E2E_RELEASE="1")
                self.assertEqual(r.returncode, 0 if erwartet == 0 else 1, "Release-Nachweis: auch 96 ist rot")
        self.assertIn("::warning::TEILWEISE", self.ergebnis(p, 96, f"E2E-ERGEBNIS {p} 96 skip=13\n", GITHUB_ACTIONS="true").stdout)

    def test_jede_kennung_ist_eindeutig_und_bekannt(self):
        for name, kennungen in (("sec-e2e-files.sh", "5c 5d-zustand 5d"), ("sec-e2e-policy.sh", "9 11 13"),
                                ("sandbox-e2e.sh", "bruecke offline-proxy rebind mount offline-pip profil")):
            t = (TOOLS / name).read_text()
            code = "\n".join(z.split(" #", 1)[0] for z in t.splitlines() if not z.startswith("#"))
            self.assertEqual(re.findall(r'\bskip(?:_coding)? ([a-z0-9-]+) "', code), kennungen.split(), name)
            self.assertEqual(len(re.findall(r'\bskip(?:_coding)? ["$]', code)), 0, name)

    def test_migration_gibt_96_weiter(self):
        t = (TOOLS / "mig-e2e-lib.sh").read_text()
        # ab der Bereitschaftsprüfung, die sec_check braucht. Ersetzt ist nur die Abfrage im Container (stt_probe, erst nach
        # dem Einlesen). Ob sie richtig wartet und ob ohne Bereitschaft nichts läuft, prüft test_ci_volumes.py.
        fn = t[t.index("\nMIG_STT_SEC="):]
        d = T / "mig/tools"
        d.mkdir(parents=True, exist_ok=True)
        shutil.copy(TOOLS / "ci-ergebnis.sh", d)
        n = "sec-e2e-files.sh"
        for sub, skip, erwartet in ((0, "-", 0), (96, "5c,5d", 96), (96, "falle-memory", 1), (0, "", 1), (97, "-", 1), (98, "-", 1),
                                    (3, "-", 1), (143, "-", 1)):
            (d / n).write_text((f"echo 'E2E-ERGEBNIS {n} {sub} skip={skip}'\n" if skip else "") + f"exit {sub}\n")
            r = subprocess.run(["bash", "-Eeuo", "pipefail", "-c", 'FAILS=0; SKIPS=0; ok() { echo "OK $*"; }; '
                                '. tools/ci-ergebnis.sh; fail() { echo "FAIL $*"; FAILS=$((FAILS + 1)); }\n' + fn +
                                f'\nstt_probe() {{ echo BEREIT; }}\nsec_check {n} log; mig_finish Test'],
                               capture_output=True, text=True, cwd=d.parent, env=_ersatz.umgebung(_ersatz.werkzeuge()))
            self.assertEqual(r.returncode, erwartet, (sub, skip, r.stdout, r.stderr))
            self.assertEqual("bestanden (Test)" in r.stdout, erwartet == 0)


if __name__ == "__main__":
    unittest.main()
