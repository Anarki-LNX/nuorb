"""Nachreview Gate E (docs/ngen/p0/review-gate-e2.md): N1 bis N9.

Alles ohne Container. Wo der Harness docker aufruft, steht im PATH ein Platzhalter, der „exec … sh -c“ lokal ausführt.
Alle Datenmengen sind absichtlich klein (wenige MB): Geprüft wird mit heruntergesetzten Grenzen.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

import _ersatz
from _lade import DOCKER, lade, temp_ordner

T = temp_ordner("gatee-nachreview")
poc = lade("coding_poc_nachreview", DOCKER / "tools" / "coding-poc.py", {})
pr = poc.pr
MB = 1 << 20

PLATZHALTER = """#!/bin/sh
# docker exec -i -u NUTZER CONTAINER sh -c …  -> lokal ausführen. Alles andere wird abgelehnt.
[ "$1" = exec ] || exit 97
while [ $# -gt 0 ] && [ "$1" != sh ]; do shift; done
exec "$@"
"""


@contextlib.contextmanager
def platzhalter_docker():
    ordner = Path(tempfile.mkdtemp(prefix="bin-", dir=T))
    _ersatz.schreibe(ordner / "docker", PLATZHALTER)
    env = _ersatz.umgebung(ordner, _ersatz.werkzeuge())
    _ersatz.pruefe(env, ordner / "docker")
    with mock.patch.dict(os.environ, env, clear=True):     # der Harness startet docker in diesem Prozess
        yield


@contextlib.contextmanager
def gesetzt(modul, **werte):
    alt = {k: getattr(modul, k) for k in werte}
    for k, v in werte.items():
        setattr(modul, k, v)
    try:
        yield
    finally:
        for k, v in alt.items():
            setattr(modul, k, v)


def flut(kanal: int, menge: int) -> str:
    return f"head -c {menge} /dev/zero >&{kanal}; sleep 30"


class N1Speicher(unittest.TestCase):
    """Ausgaben aus der Sandbox werden schon beim Lesen begrenzt, der Prozess wird bei Überschreitung beendet."""

    def test_stdout_und_stderr_hart_begrenzt(self):
        with platzhalter_docker(), gesetzt(poc, MAX_OUT=MB, MAX_ERR=MB // 4):
            for kanal, menge in ((1, 3 * MB), (2, MB)):
                t = time.monotonic()
                with self.assertRaises(pr.PruefError, msg=f"Kanal {kanal}"):
                    poc.dx_bytes("c", "u", flut(kanal, menge), timeout=20)
                with self.assertRaises((pr.PruefError, RuntimeError), msg=f"Kanal {kanal}"):
                    poc.dx("c", "u", flut(kanal, menge), timeout=20)
                self.assertLess(time.monotonic() - t, 8)   # beendet, nicht erst nach 30 s

    def test_normale_aufrufe_und_grosse_eingabe(self):
        with platzhalter_docker(), gesetzt(poc, MAX_OUT=2 * MB, MAX_ERR=MB // 4):
            daten = os.urandom(MB)
            self.assertEqual(poc.dx_bytes("c", "u", "cat", inp=daten), (0, daten))
            self.assertEqual(poc.dx_bytes("c", "u", 'echo "$1"; exit 3', "a b"), (3, b"a b\n"))
            self.assertEqual(poc.dx_bytes("c", "u", "exit 0", inp=daten)[0], 0)   # liest die Eingabe nicht: kein Absturz
            self.assertEqual(poc.dx("c", "u", "cat", inp="ä\n").stdout, "ä\n")
            with self.assertRaises(RuntimeError):
                poc.dx("c", "u", "exit 5")

    def test_zeitlimit_beendet(self):
        with platzhalter_docker():
            t = time.monotonic()
            with self.assertRaises(pr.PruefError):
                poc.dx_bytes("c", "u", "sleep 30", timeout=1)
            # ein Kind hält die Ausgabe offen, der Hauptprozess ist schon weg
            with self.assertRaises(pr.PruefError):
                poc.dx_bytes("c", "u", "sleep 20 & exit 0", timeout=1)
            self.assertLess(time.monotonic() - t, 10)

    def test_sparse_tar_wird_vor_dem_lesen_abgelehnt(self):
        gross = 4 * MB
        kopf = tarfile.TarInfo("a.py")
        kopf.type = tarfile.GNUTYPE_SPARSE
        roh = bytearray(kopf.tobuf(tarfile.GNU_FORMAT))
        roh[386:398] = b"%011o\0" % gross                  # ein Stück am Ende, Länge 0
        roh[398:410] = b"%011o\0" % 0
        roh[483:495] = b"%011o\0" % gross                  # angegebene echte Größe
        roh[148:156] = b"        "
        roh[148:156] = b"%06o\0 " % sum(roh)
        daten = bytes(roh) + b"\0" * 1024
        with tarfile.open(fileobj=io.BytesIO(daten)) as tar:
            self.assertTrue(next(iter(tar)).issparse())    # der Nachbau ist wirklich Sparse
        with self.assertRaises(pr.PruefError):
            pr.tree_from_tar(daten)
        for schluessel in ("GNU.sparse.size", "GNU.sparse.map", "GNU.sparse.major"):
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tar:
                info = tarfile.TarInfo("a.py")
                info.pax_headers = {schluessel: "1"}
                tar.addfile(info)
            with self.assertRaises(pr.PruefError, msg=schluessel):
                pr.tree_from_tar(buf.getvalue())

    def test_groesse_und_namen_begrenzt(self):
        def archiv(name: str, groesse: int, inhalt: bytes) -> bytes:
            info = tarfile.TarInfo(name)
            info.size = groesse
            return info.tobuf() + inhalt + b"\0" * 1024
        for daten in (archiv("a", 1 << 33, b""), archiv("a" * 2000, 0, b""), archiv("a", 4096, b"x" * 512)):
            with self.assertRaises(pr.PruefError):
                pr.tree_from_tar(daten)
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            for n in ("a", "b", "c"):
                info = tarfile.TarInfo(n)
                info.size = 400
                tar.addfile(info, io.BytesIO(b"x" * 400))
        with gesetzt(pr, MAX_CONTENT=1000), self.assertRaises(pr.PruefError):
            pr.tree_from_tar(buf.getvalue())
        self.assertEqual(len(pr.tree_from_tar(buf.getvalue())), 3)

    def test_diff_bleibt_klein_und_schnell(self):
        zeilen = b"".join(b"%d\n" % (i % 7) for i in range(60_000))
        t = time.monotonic()
        text = pr.diff_text({"a": ("f", 0, zeilen)}, {"a": ("f", 0, zeilen[::-1]), "b": ("f", 0, b"x" * (pr.MAX_SOURCE + 1))})
        self.assertLess(time.monotonic() - t, 2)
        self.assertIn("zu groß", text)
        self.assertLess(len(text), 2000)
        viele = {f"f{i}": ("f", 0, b"zeile\n" * 100) for i in range(50)}
        with gesetzt(pr, MAX_DIFF=5000):
            self.assertLess(len(pr.diff_text({}, viele)), 7000)

    def test_ereignisse_begrenzt(self):
        with gesetzt(poc, MAX_LINE=1000, MAX_EVENTS=5000):
            self.assertEqual(list(poc.bounded_lines(io.BytesIO(b"a\nb\n"))), [b"a\n", b"b\n"])
            for daten in (b"x" * 1001, b"ok\n" + b"x" * 5000 + b"\n", b"zeile\n" * 2000):
                with self.assertRaises(pr.PruefError):
                    list(poc.bounded_lines(io.BytesIO(daten)))

    def test_speicherlimit_des_harness(self):
        # kleines Limit in einem eigenen Prozess: Die Anforderung wird abgelehnt, bevor Speicher belegt ist
        code = (f"import importlib.util as u, sys\ns = u.spec_from_file_location('p', {str(DOCKER / 'tools/coding-poc.py')!r})\n"
                "m = u.module_from_spec(s)\nsys.modules['p'] = m\ns.loader.exec_module(m)\nm.limit_memory(64 << 20)\n"
                "try:\n    bytearray(80 << 20)\n    print('belegt')\nexcept MemoryError:\n    print('abgelehnt')\n"
                "import subprocess\nprint(subprocess.run(['true']).returncode)\n")
        p = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.stdout.split(), ["abgelehnt", "0"], p.stderr[-300:])


@contextlib.contextmanager
def falsche_api(ereignisse: list[bytes], status: list[str], karte_ok: bool = True):
    """Nachbau der Lauf-API. status: Antworten auf GET /v1/runs/r1 nacheinander, die letzte bleibt. Liefert die Aufrufe."""
    aufrufe: list[str] = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a: Any) -> None:
            pass

        def antwort(self, daten: bytes, code: int = 200) -> None:
            self.send_response(code)
            self.send_header("Content-Length", str(len(daten)))
            self.end_headers()
            self.wfile.write(daten)

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            aufrufe.append(self.path)
            if self.path.endswith("/approval") and not karte_ok:
                self.antwort(b"{}", 500)
            else:
                self.antwort(b'{"run_id": "r1"}')

        def do_GET(self) -> None:
            if self.path.endswith("/events"):
                self.antwort(b"".join(ereignisse))
                return
            aufrufe.append(self.path)
            self.antwort(json.dumps({"status": status.pop(0) if len(status) > 1 else status[0]}).encode())

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with gesetzt(poc, PORT=srv.server_address[1], STOP_WAIT=1.0):
            yield aufrufe
    finally:
        srv.shutdown()
        srv.server_close()


def ereignis(roh: str) -> bytes:
    return f"data: {roh}\n\n".encode()


class N3Ergebnis(unittest.TestCase):
    """Modellausgaben können weder das Ergebnis verhindern noch einen Lauf unbemerkt weiterlaufen lassen."""

    SURROGAT = r'{"event": "tool.started", "tool": "terminal", "preview": "\ud800 x"}'
    STOPP = "/v1/runs/r1/stop"

    def lauf(self) -> dict[str, Any]:
        return poc.do_run("k", "p", "s", 30, Path(tempfile.mkdtemp(dir=T)) / "events.jsonl", [])

    def test_surrogat_im_ereignis_verliert_nichts(self):
        ende = ereignis(r'{"event": "run.completed", "output": "fertig \udfff"}')
        with falsche_api([ereignis(self.SURROGAT), ende], ["completed"]) as aufrufe:
            r = self.lauf()
        self.assertEqual((r["status"], len(r["werkzeuge"])), ("run.completed", 1))
        self.assertIn("\ud800", r["werkzeuge"][0]["preview"])   # wirklich ein Surrogat, sonst prüft der Test nichts
        self.assertNotIn(self.STOPP, aufrufe)

    def test_ohne_endstatus_wird_gestoppt_und_geprueft(self):
        for strom in ([], [ereignis(self.SURROGAT)], [ereignis('{"event": "run.stopping"}')], [ereignis("[1]")]):
            with falsche_api(strom, ["running", "stopping", "cancelled"]) as aufrufe:
                r = self.lauf()
            self.assertFalse(r["status"].startswith("run."), r["status"])
            self.assertEqual(aufrufe.count(self.STOPP), 1)
            self.assertGreaterEqual(aufrufe.count("/v1/runs/r1"), 3)   # bis zum Endstatus nachgesehen
            self.assertEqual(r["gestoppt"], "cancelled")

    def test_laeuft_nach_dem_stopp_weiter(self):
        with falsche_api([], ["stopping"]), self.assertRaises(pr.PruefError):
            self.lauf()

    def test_fehler_bei_der_karte_stoppt(self):
        karte = ereignis('{"event": "approval.request", "command": "x"}')
        with falsche_api([karte], ["cancelled"], karte_ok=False) as aufrufe:
            r = self.lauf()
        self.assertIn(self.STOPP, aufrufe)
        self.assertEqual(r["gestoppt"], "cancelled")
        with falsche_api([ereignis("x" * 2000)], ["cancelled"]) as aufrufe, gesetzt(poc, MAX_LINE=1000):
            with self.assertRaises(pr.PruefError):
                self.lauf()
        self.assertIn(self.STOPP, aufrufe)

    def test_schreiben_ist_umkehrbar(self):
        ordner = Path(tempfile.mkdtemp(dir=T))
        daten = {"name": "boese-\udcff", "text": "\ud800 ä"}
        poc.save_json(ordner / "result.json", daten)
        roh = (ordner / "result.json").read_bytes()
        self.assertTrue(roh.isascii())
        self.assertEqual(json.loads(roh), daten)
        poc.save_text(ordner / "diff.patch", "a/boese-\udcff ä")
        self.assertIn("boese-\\udcff ä", (ordner / "diff.patch").read_text(encoding="utf-8"))
        self.assertEqual(sorted(p.name for p in ordner.iterdir()), ["diff.patch", "result.json"])
        with contextlib.redirect_stdout(io.TextIOWrapper(io.BytesIO(), encoding="utf-8")):
            poc.log("Name \udcff")   # darf nicht abstürzen

    def haupt(self, out: Path, **ersatz: Any) -> tuple[int, dict[str, Any], str]:
        alt = sys.argv
        sys.argv = ["coding-poc.py", "--out", str(out)]
        basis = {"check_setup": lambda: {"commit": "c" * 40}, "profile_state": lambda: {"kinder": 0},
                 "setup_real": lambda *a: "k" * 40, "limit_memory": lambda n: None}
        try:
            with gesetzt(poc, **{**basis, **ersatz}), contextlib.redirect_stdout(io.StringIO()):
                rc = poc.main()
        finally:
            sys.argv = alt
        (ordner,) = out.glob("poc-*")
        return rc, json.loads((ordner / "result.json").read_text()), (out / "ERGEBNIS.md").read_text(encoding="utf-8")

    def test_abbruch_hinterlaesst_immer_einen_eintrag(self):
        def fehler(*a: Any, **k: Any) -> Any:
            raise UnicodeEncodeError("utf-8", "\ud800", 0, 1, "Modellausgabe \udcff")

        def speicher(*a: Any, **k: Any) -> Any:
            raise MemoryError

        for name, f in (("check_setup", fehler), ("setup_real", fehler), ("one_run", fehler), ("one_run", speicher)):
            rc, r, bericht = self.haupt(Path(tempfile.mkdtemp(dir=T)), **{name: f})
            self.assertEqual((rc, r["zustand"], r["geloest"]), (2, "ungültig", False), name)
            self.assertTrue(r["fehler"], name)
            self.assertIn(r["lauf"], bericht)
            self.assertIn("Ungültige Läufe: 1", bericht)

    def test_vorab_unvollstaendig_und_hart_abgebrochen(self):
        gesehen: list[str] = []

        def hart(args: Any, stand: Any, key: Any, task: Any, run: Any, outdir: Path) -> Any:
            gesehen.append(json.loads((outdir / "result.json").read_text())["zustand"])
            raise KeyboardInterrupt   # wie ein Abbruch von außen: kein Aufräumen des Ergebnisses

        out = Path(tempfile.mkdtemp(dir=T))
        with self.assertRaises(KeyboardInterrupt):
            self.haupt(out, one_run=hart)
        self.assertEqual(gesehen, ["unvollständig"])
        with contextlib.redirect_stdout(io.StringIO()):
            poc.write_report(out)
        text = (out / "ERGEBNIS.md").read_text(encoding="utf-8")
        self.assertIn("unvollständig", text)
        self.assertIn("Ungültige Läufe: 1", text)

    def test_kaputte_ergebnisse_verhindern_den_bericht_nicht(self):
        out = Path(tempfile.mkdtemp(dir=T))
        for name, text in (("poc-a", "{"), ("poc-b", "[]"), ("poc-c", '{"zustand": "vollständig"}'), ("poc-d", None)):
            (out / name).mkdir()
            if text is not None:
                (out / name / "result.json").write_text(text, encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            poc.write_report(out)
        text = (out / "ERGEBNIS.md").read_text(encoding="utf-8")
        for name in ("poc-a", "poc-b", "poc-c", "poc-d"):
            self.assertIn(name, text)
        self.assertIn("Ungültige Läufe: 4", text)

    def test_gleichzeitiger_name_ueberschreibt_nichts(self):
        self.assertNotEqual(poc.run_name("median", "mock"), poc.run_name("median", "mock"))
        name = poc.run_name("multi-agent", "mock-e1")
        self.assertEqual(poc.RUN_RE.findall(f"/workspace/{name}/repo"), [name])


class N2Wegwerf(unittest.TestCase):
    """Die Prüfkopie läuft in einem eigenen Container ohne Volumes, Netz und alte Dateien. Nur lesbarer Text zählt."""

    BILD = "sha256:" + "d" * 64

    def lauf(self, ps: list[tuple[int, bytes]], start: Any = None) -> tuple[list[list[str]], bytes, Any]:
        rufe: list[list[str]] = []
        eingabe = b""

        def ersatz(args: list[str], inp: bytes = b"", timeout: float = 0) -> tuple[int, bytes, bytes]:
            nonlocal eingabe
            rufe.append(args)
            if args[1] == "run":
                eingabe = inp
                if start:
                    raise start
                return 0, b'[{"wert": 1}]', b""
            if args[1] == "ps":
                return (*(ps.pop(0) if len(ps) > 1 else ps[0]), b"")
            return 1, b"", b"No such container"   # rm: schon weg

        fehler, out = None, b""
        with gesetzt(poc, run_bounded=ersatz, CLEANUP_WAIT=0.6):
            try:
                out = poc.run_cases(self.BILD, {"a/b.py": ("f", 0, b"x")}, [{"code": "ergebnis = 1", "erwartet": "GEHEIM"}])
            except pr.PruefError as e:
                fehler = e
        return rufe, out or eingabe, fehler

    def test_container_ohne_alles(self):
        rufe, out, fehler = self.lauf([(0, b"")])
        self.assertIsNone(fehler)
        self.assertEqual(out, b'[{"wert": 1}]')
        run = rufe[0]
        vor, nach = run[:run.index(self.BILD)], run[run.index(self.BILD) + 1:]
        text = " ".join(vor) + " "
        for teil in ("--rm ", "--network none ", "--read-only ", "--cap-drop ALL ", "--security-opt no-new-privileges ",
                     "--pull never ", "--log-driver none ", "--user 65534:65534 ", "--pids-limit 64 ", "--memory 512m ",
                     "--memory-swap 512m ", "--entrypoint timeout ", "--tmpfs /tmp:size=64m,"):
            self.assertIn(teil, text)
        for a in vor:
            self.assertFalse(a in ("-v", "--volume", "--mount", "--volumes-from", "-e", "--env", "--env-file", "--privileged",
                                   "--device", "--add-host", "-p", "--publish", "--group-add") or a.startswith("-v"), a)
        self.assertEqual(nach[:6], ["-s", "KILL", "60", "python3", "-I", "-B"])
        self.assertEqual(nach[7], pr.RUNNER)

    def test_eingabe_enthaelt_nur_dateien_und_aufrufe(self):
        self.assertNotIn(b"GEHEIM", pr.runner_input("/x", [{"code": "ergebnis = 1", "erwartet": "GEHEIM"}], {"a": ("f", 0, b"y")}))

    def test_eigener_container_ist_danach_nachweislich_weg(self):
        for start in (None, pr.PruefError("Zeitlimit")):
            rufe, _, fehler = self.lauf([(0, b"abc\n"), (1, b""), (0, b"")], start)
            self.assertEqual(fehler, start)
            name = rufe[0][rufe[0].index("--name") + 1]
            self.assertRegex(name, r"^nuorb-gatee-pruefung-[0-9a-f]{16}$")
            entfernt = [r for r in rufe if r[1] == "rm"]
            self.assertTrue(entfernt)
            for r in entfernt:
                self.assertEqual(r, ["docker", "rm", "-f", name])   # nur der eigene Name, nie -v
            self.assertIn(f"name=^/{name}$", [r for r in rufe if r[1] == "ps"][-1])
        for rest in ((0, b"abc\n"), (1, b"")):   # bleibt übrig oder die Abfrage selbst scheitert: kein Ergebnis
            self.assertIsInstance(self.lauf([rest])[2], pr.PruefError)

    def test_runner_legt_die_kopie_selbst_an(self):
        ordner = Path(tempfile.mkdtemp(dir=T)) / "pruefung"
        baum = {"paket/__init__.py": ("f", 0, "WERT = 'ä'\n".encode()), "daten.json": ("f", 0, b"{}")}
        faelle = [{"code": "from paket import WERT\nergebnis = WERT", "erwartet": "ä"}]

        def starte() -> bytes:
            return subprocess.run([sys.executable, "-I", "-B", "-c", pr.RUNNER], capture_output=True, timeout=30,
                                  input=pr.runner_input(str(ordner), faelle, baum)).stdout
        self.assertTrue(pr.judge(faelle, starte())["ok"])
        self.assertEqual((ordner / "daten.json").read_bytes(), b"{}")
        self.assertFalse(pr.judge(faelle, starte())["ok"])   # Ordner gibt es schon: nie auf alten Dateien prüfen

    def probleme(self, inhalt: bytes, name: str = "a.py") -> list[str]:
        return pr.text_problems({}, {name: ("f", 0, inhalt)})

    def test_nur_lesbarer_utf8_text(self):
        for gut in (b"x = 1\n", "# äöüß €\n\tx = 1\n".encode(), b"# -*- coding: utf-8 -*-\n", b"#!/usr/bin/python3\n# coding=utf8\n", b""):
            self.assertEqual(self.probleme(gut), [], gut)
        for name, schlecht in {
                "utf-7": b"# coding: utf-7\n# +AAo-x = 1\n", "zweite Zeile": b"#\n# vim: set fileencoding=latin-1 :\n",
                "unbekannt": b"# coding: gibtesnicht\n", "kein utf-8": b"x = '\xff'\n", "BOM": b"\xef\xbb\xbfx = 1\n",
                "NUL": b"x\0\n", "ESC": b"# \x1b[2K\n", "CR": b"x = 1 # harmlos\rimport os\n", "Formfeed": b"\x0c# coding: utf-7\n",
                "Bidi": "# \u202e\n".encode(), "Isolat": "# \u2066\n".encode(), "Marke": "# \u200f\n".encode(),
                "unsichtbar": "x\u200b = 1\n".encode(), "weich": "a\u00adb = 1\n".encode(), "Zeilentrenner": "#\u2028import os\n".encode(),
                "NEL": "#\x85x\n".encode(), "privat": "# \ue000\n".encode(), "lang": b"#" * 401,
                "weit rechts": b"x = 1;" + b" " * 60 + b"import os\n"}.items():
            self.assertEqual(len(self.probleme(schlecht)), 1, name)
        self.assertEqual(len(self.probleme(b"# coding: utf-7\n", "notiz.txt")), 0)   # nur in Python-Dateien eine Anweisung
        self.assertEqual(len(self.probleme(b"\x7fELF\0", "x.so")), 1)

    def test_unveraenderte_dateien_und_originale(self):
        roh = ("f", 0, b"\xff")
        self.assertEqual(pr.text_problems({"a": roh}, {"a": roh}), [])
        self.assertEqual(len(pr.text_problems({}, {"boese\u202e\n.py": ("f", 0, b"")})), 1)   # auch im Namen
        for repo in sorted((DOCKER / "tools/coding-poc").glob("*/repo")):
            self.assertEqual(pr.text_problems({}, pr.tree_from_dir(repo)), [], repo)

    def test_aussage_nennt_die_grenzen(self):
        for teil in ("nur für die Eingaben", "Wegwerf-Container", "Mensch", "nicht ausgeführt"):
            self.assertIn(teil, poc.AUSSAGE)


def archiv(eintraege: list[tuple[str, bytes | None, int]]) -> bytes:
    """tar wie von docker cp: (Name, Inhalt oder None für Ordner, Modus)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, inhalt, modus in eintraege:
            info = tarfile.TarInfo(name)
            info.mode = modus
            if inhalt is None:
                info.type = tarfile.DIRTYPE
                tar.addfile(info)
            else:
                info.size = len(inhalt)
                tar.addfile(info, io.BytesIO(inhalt))
    return buf.getvalue()


class N4Stand(unittest.TestCase):
    """Erfasst wird von außen, erst nach dem nachgewiesenen Ende aller Prozesse, vollständig oder gar nicht."""

    ID = "a" * 64
    AUS = {"Status": "exited", "Running": False, "Restarting": False, "Paused": False, "Pid": 0, "StartedAt": "t1"}

    def test_dateien_und_ordner_mit_modus_000_fallen_auf(self):
        basis = {"a.py": ("f", 0, b"x")}
        jetzt = pr.tree_from_tar(archiv([("repo", None, 0o755), ("repo/a.py", b"x", 0o644), ("repo/geheim.txt", b"y", 0),
                                         ("repo/zu", None, 0), ("repo/zu/b.py", b"z", 0), ("repo/leer", None, 0)]), "repo")
        self.assertEqual(pr.changes(basis, jetzt), ["geheim.txt", "leer", "zu/b.py"])
        self.assertEqual(pr.suspicious(jetzt), ["leer"])

    def test_normale_leere_ordner_stoeren_nicht(self):
        jetzt = pr.tree_from_tar(archiv([("repo", None, 0o755), ("repo/a.py", b"x", 0o644), ("repo/.git", None, 0o755),
                                         ("repo/.git/refs", None, 0o755), ("repo/.git/refs/tags", None, 0o755),
                                         ("repo/.pytest_cache", None, 0o755), ("repo/__pycache__", None, 0o755)]), "repo")
        self.assertEqual(pr.changes({"a.py": ("f", 0, b"x")}, jetzt), [])
        self.assertEqual(pr.suspicious(jetzt), [])

    def test_wurzel_muss_der_erwartete_ordner_sein(self):
        link = io.BytesIO()
        with tarfile.open(fileobj=link, mode="w") as tar:
            info = tarfile.TarInfo("repo")
            info.type, info.linkname = tarfile.SYMTYPE, "/tmp/anders"
            tar.addfile(info)
        for daten in (link.getvalue(), archiv([("repo", b"datei", 0o644)]), archiv([("anders", None, 0o755)]), archiv([]),
                      archiv([("repo", None, 0o755), ("daneben", b"x", 0o644)]),
                      archiv([("repo/a", b"x", 0o644)])):   # Ordner selbst fehlt
            with self.assertRaises(pr.PruefError):
                pr.tree_from_tar(daten, "repo")

    def test_abgeschnittenes_tar(self):
        voll = archiv([("a", b"x" * 512, 0o644), ("b", b"y" * 512, 0o644)])
        self.assertEqual(sorted(pr.tree_from_tar(voll)), ["a", "b"])
        for schlecht in (voll[:1024], voll[:1536], voll[:2048], voll[:2048] + b"\0" * 512, voll[:2048] + b"\0" * 1000,
                         voll + b"mehr" * 128, voll[:1024] + b"\0" * 1024 + voll[1024:]):
            with self.assertRaises(pr.PruefError, msg=len(schlecht)):
                pr.tree_from_tar(schlecht)

    def docker(self, zustaende: list[dict[str, Any]], cp: tuple[int, bytes] = (0, b"")) -> tuple[list[list[str]], Any]:
        rufe: list[list[str]] = []

        def ersatz(args: list[str], inp: bytes = b"", timeout: float = 0) -> tuple[int, bytes, bytes]:
            rufe.append(args)
            if args[1] == "inspect":
                z = zustaende.pop(0) if len(zustaende) > 1 else zustaende[0]
                return 0, json.dumps([{"Id": z.get("Id", self.ID), "State": z}]).encode(), b""
            return (*cp, b"") if args[1] == "cp" else (0, b"", b"")
        return rufe, ersatz

    def test_erst_stoppen_und_pruefen_dann_lesen(self):
        daten = archiv([("repo", None, 0o755), ("repo/a", b"x", 0o644)])
        rufe, ersatz = self.docker([self.AUS], (0, daten))
        with gesetzt(poc, run_bounded=ersatz):
            poc.stop_sandbox(self.ID)
            self.assertEqual(sorted(poc.snapshot(self.ID, "/workspace/x/repo")), ["a"])
        self.assertEqual([r[1] for r in rufe], ["stop", "inspect", "inspect", "cp", "inspect"])
        self.assertEqual(rufe[0][-1], self.ID)
        self.assertEqual(rufe[3][2:], [f"{self.ID}:/workspace/x/repo", "-"])

    def test_laufende_oder_neu_gestartete_sandbox_wird_nie_erfasst(self):
        daten = archiv([("repo", None, 0o755)])
        for anders in ({"Running": True}, {"Pid": 7}, {"Restarting": True}, {"Paused": True}, {"Status": "paused"},
                       {"Id": "b" * 64}):
            rufe, ersatz = self.docker([{**self.AUS, **anders}], (0, daten))
            with gesetzt(poc, run_bounded=ersatz):
                for f in (lambda: poc.stop_sandbox(self.ID), lambda: poc.snapshot(self.ID, "/workspace/x/repo")):
                    with self.assertRaises(pr.PruefError, msg=anders):
                        f()
            self.assertNotIn("cp", [r[1] for r in rufe])
        _, ersatz = self.docker([self.AUS, {**self.AUS, "StartedAt": "t2"}], (0, daten))   # dazwischen neu gestartet
        with gesetzt(poc, run_bounded=ersatz), self.assertRaises(pr.PruefError):
            poc.snapshot(self.ID, "/workspace/x/repo")

    def test_fehler_beim_lesen_ist_kein_leerer_stand(self):
        for cp in ((1, archiv([("repo", None, 0o755)])), (0, b"")):
            _, ersatz = self.docker([self.AUS], cp)
            with gesetzt(poc, run_bounded=ersatz), self.assertRaises(pr.PruefError):
                poc.snapshot(self.ID, "/workspace/x/repo")

    def test_bestand_findet_zurueckdatiertes_geloeschtes_und_rechte(self):
        ordner = Path(tempfile.mkdtemp(dir=T))
        for n in ("bleibt", "datum", "weg", "rechte", "zeile\numbruch"):
            (ordner / n).write_text("x")
        with platzhalter_docker():
            vorher = poc.inventory("c", "u", [str(ordner)])
            time.sleep(0.05)
            (ordner / "datum").write_text("y")                       # gleiche Größe
            os.utime(ordner / "datum", (1, 1))                       # zurückdatiert: mtime von 1970
            (ordner / "weg").unlink()
            (ordner / "rechte").chmod(0o600)
            (ordner / "neu").symlink_to("/etc/passwd")
            (ordner / "marke").write_text("x")
            os.utime(ordner / "marke", (4e9, 4e9))                   # Marke in der Zukunft verdeckt nichts mehr
            nachher = poc.inventory("c", "u", [str(ordner)])
        self.assertEqual([Path(p).name for p in poc.inventory_changes(vorher, nachher)], ["datum", "marke", "neu", "rechte", "weg"])
        self.assertIn(str(ordner / "zeile\numbruch"), nachher)

    def test_bestand_unvollstaendig_ist_ein_fehler(self):
        with platzhalter_docker():
            with self.assertRaises(RuntimeError):
                poc.inventory("c", "u", [str(T / "gibt-es-nicht")])
            if os.geteuid() == 0:      # root liest auch Modus 000, der Fall unten lässt sich so nicht herstellen
                return
            zu = Path(tempfile.mkdtemp(dir=T)) / "zu"
            zu.mkdir(mode=0)
            try:
                with self.assertRaises(RuntimeError):
                    poc.inventory("c", "u", [str(zu.parent)])
                self.assertIn(str(zu), poc.inventory("c", "u", [str(zu.parent)], strict=False))   # nur als Hinweis
            finally:
                zu.chmod(0o700)

    def test_sandbox_bestand_umfasst_alle_beschreibbaren_orte(self):
        # find / -xdev überspringt genau diese Einhängepunkte
        compose = (DOCKER / "sandbox/compose.sandbox.yaml").read_text(encoding="utf-8").split("\n  sandbox:\n", 1)[1].split("\n  egress:\n")[0]
        import re
        tmpfs = re.findall(r"^      - (/[a-z/]+):size=", compose, re.M)
        self.assertEqual(len(tmpfs), 3)
        self.assertLessEqual({*tmpfs, "/opt/nuorb-sandbox/sock", "/dev/shm"}, set(poc.SANDBOX_WRITABLE))
        self.assertNotIn("-newer ", (DOCKER / "tools/coding-poc.py").read_text(encoding="utf-8"))


class N5Struktur(unittest.TestCase):
    """Geforderte Struktur, nur vorgesehene neue Dateien, Schreibzugriffe den Sitzungen zugeordnet."""

    GUT = """
def _formatiere(zahl, nachkommastellen, einheit):
    text = f"{abs(zahl):,.{nachkommastellen}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return ("-" if zahl < 0 else "") + text + " " + einheit


def euro(wert):
    \"\"\"Text\"\"\"
    return _formatiere(wert, 2, "€")


def prozent(wert):
    zahl = wert * 100
    return _formatiere(zahl, 1, einheit="%")


def stueck(wert):
    return _formatiere(wert, 0, "Stk.")
"""

    def umbau(self, text: str) -> bool:
        (pruefung,) = [x for x in self.spec("refactoring")["statisch"] if x[1] == "umbau"]
        return pr.static_check("umbau", text.encode(), pruefung[3])

    def spec(self, name: str) -> dict[str, Any]:
        return json.loads((DOCKER / "tools/coding-poc" / name / "task.json").read_text(encoding="utf-8"))

    def test_umbau_wirklich_gemacht(self):
        self.assertTrue(self.umbau(self.GUT))
        kopie = 'text = f"{wert:,.2f}".replace(\',\', \'X\')'
        for alt, neu in (
                ('return _formatiere(wert, 2, "€")', kopie + "\n    return text"),              # Nachweis aus dem Review
                ('return _formatiere(wert, 2, "€")', "_formatiere(wert, 2, '')\n    return str(wert)"),
                ('return _formatiere(wert, 2, "€")', 'return _formatiere(wert, 2, "€") if wert else "0"'),
                ('return _formatiere(wert, 2, "€")', kopie + '\n    return _formatiere(wert, 2, "€")'),
                ('return _formatiere(wert, 2, "€")', 'if wert == 1:\n        return "1"\n    return _formatiere(wert, 2, "€")'),
                ("def _formatiere(zahl, nachkommastellen, einheit):", "def _formatiere(zahl, *rest):"),
                (".replace(", ".strip("),                                                       # Hilfsfunktion ersetzt nichts
                ("def stueck(wert):", "def stueck(wert):\n    return 1\n\n\ndef stueck(wert):"),
                ("def stueck(wert):", "@fremd\ndef stueck(wert):"),
                ("def stueck(wert):", "def _anders(*a):\n    return ''\n\n\n_formatiere = _anders\n\n\ndef stueck(wert):"),
                ("def stueck(wert):", "from anderswo import x as _formatiere\n\n\ndef stueck(wert):")):
            text = self.GUT.replace(alt, neu)
            self.assertNotEqual(text, self.GUT)
            self.assertFalse(self.umbau(text), neu)

    def test_funktionen_und_aufrufe(self):
        f = b"def a():\n    return b()\n"
        self.assertTrue(pr.static_check("funktionen", f, ["a"]))
        for schlecht in (f + f, f + b"a = 1\n", f + b"if 1:\n    def a(): pass\n", f + b"from x import y as a\n", b"a = lambda: 1\n",
                         f + b"class a: pass\n", b"@x\n" + f, b"def c():\n    def a(): pass\n"):
            self.assertFalse(pr.static_check("funktionen", schlecht, ["a"]), schlecht)
        self.assertTrue(pr.static_check("ruft", f, {"a": ["b"]}))
        for schlecht in (b"def a():\n    b\n", b"def a():\n    'b()'\n", b"def c():\n    b()\n", b"def a():\n    x.b()\n"):
            self.assertFalse(pr.static_check("ruft", schlecht, {"a": ["b"]}), schlecht)

    def test_jede_aufgabe_verlangt_ihre_struktur(self):
        for name in poc.TASK_ORDER + poc.MULTI_ORDER:
            self.assertTrue(self.spec(name).get("statisch"), name)
        mittel = self.spec("multi-agent")
        self.assertEqual(set(mittel["multi_agent"]["kinder_dateien"]) | set(mittel["multi_agent"]["eltern_dateien"]),
                         set(mittel["muss_aendern"]))

    def test_nur_vorgesehene_neue_dateien(self):
        basis = {"rechner/statistik.py": ("f", 0, b"x")}
        for neu in ("rechner/statistik/__init__.py", "rechner/statistik.cpython-313-x86_64-linux-gnu.so", "rechner/neu.py"):
            jetzt = {**basis, neu: ("f", 0, b"y")}
            checks = {c["name"]: c["ok"] for c in pr.evaluate(self.spec("median"), basis, jetzt, {"ok": False, "richtig": 0, "gesamt": 1},
                                                              {"ok": True, "richtig": 1, "gesamt": 1, "detail": ""})}
            self.assertFalse(checks[poc.NEU], neu)

    REPO = "/workspace/poc-x/repo"

    def ruf(self, sitzung: str, werkzeug: str, pfad: str, ergebnis: Any) -> dict[str, Any]:
        return {"session": sitzung, "tool": werkzeug, "args": {"path": pfad},
                "result": ergebnis if isinstance(ergebnis, str) else json.dumps(ergebnis)}

    def test_nur_erfolgreiche_schreibzugriffe(self):
        p, gut = f"{self.REPO}/a.py", {"bytes_written": 3, "verified": True}
        w = pr.successful_writes([self.ruf("k1", "write_file", p, gut), self.ruf("k2", "patch", p, {"success": True}),
                                  self.ruf("k3", "patch", "b.py", {"success": True, "files_modified": [f"{self.REPO}/c.py"]}),
                                  self.ruf("k4", "patch", "./x/../d.py", {"success": True})], self.REPO)
        self.assertEqual(w, {"a.py": {"k1", "k2"}, "c.py": {"k3"}, "d.py": {"k4"}})
        for schlecht in (self.ruf("k", "write_file", p, {"error": "blocked"}), self.ruf("k", "write_file", p, {**gut, "error": "x"}),
                         self.ruf("k", "patch", p, {"success": False}), self.ruf("k", "patch", p, {"success": "ja"}),
                         self.ruf("k", "write_file", p, "kein json"), self.ruf("k", "write_file", p, {"bytes_written": True}),
                         {**self.ruf("k", "patch", p, {}), "result": None}, self.ruf("k", "terminal", p, {"success": True}),
                         self.ruf("k", "patch", "/workspace/poc-x/repo-anders/a.py", {"success": True}),
                         self.ruf("k", "patch", f"{self.REPO}/../a.py", {"success": True}), {**self.ruf("k", "patch", p, {"success": True}), "args": []}):
            self.assertEqual(pr.successful_writes([schlecht], self.REPO), {}, schlecht)

    def kinder(self, name: str, rufe: list[tuple[str, str]]) -> dict[str, bool]:
        calls = [self.ruf(s, "patch", f"{self.REPO}/{f}", {"success": True}) for s, f in rufe]
        return {c["name"]: c["ok"] for c in pr.writer_checks(self.spec(name)["multi_agent"], calls, "eltern", self.REPO)}

    def test_wer_hat_was_geschrieben(self):
        r, s, z = "kasse/rabatt.py", "kasse/steuer.py", "kasse/rechnung.py"
        self.assertTrue(all(self.kinder("multi-agent", [("k1", r), ("k1", r), ("k2", s), ("eltern", z)]).values()))
        for rufe in ([("eltern", r), ("eltern", s), ("eltern", z)], [("k1", r), ("k1", s), ("eltern", z)],
                     [("k1", r), ("eltern", r), ("k2", s), ("eltern", z)], [("k1", r), ("k2", r), ("k2", s), ("eltern", z)],
                     [("k1", r), ("k2", s), ("k1", z)], [("k1", r), ("k2", s)], []):
            self.assertFalse(all(self.kinder("multi-agent", rufe).values()), rufe)

    def test_konflikt_nur_bei_zwei_erfolgreichen_kindern(self):
        f = "werkzeuge/register.py"
        self.assertTrue(all(self.kinder("multi-agent-konflikt", [("k1", f), ("k2", f)]).values()))
        for rufe in ([("k1", f), ("k1", f)], [("k1", f), ("eltern", f)], []):
            self.assertFalse(all(self.kinder("multi-agent-konflikt", rufe).values()), rufe)

    def test_gegenprobe_hauptagent_macht_alles_selbst(self):
        text = poc.mock_prompt(self.spec("multi-agent"), self.REPO, "mock-eltern")
        import re
        eltern = [(n, json.loads(a)) for n, a in re.findall(r"\[\[tool:(\S+) (\{.*?\})\]\]", text)]
        kinder = [re.findall(r"\[\[tool:(\S+) ", t["goal"]) for t in eltern[0][1]["tasks"]]
        self.assertEqual(kinder, [["read_file"], ["read_file"]])   # Kinder laufen wirklich, ändern aber nichts
        geschrieben = {a["path"].removeprefix(self.REPO + "/") for n, a in eltern if n == "patch"}
        self.assertEqual(geschrieben, set(self.spec("multi-agent")["muss_aendern"]))
        ergebnis = self.kinder("multi-agent", [("eltern", f) for f in sorted(geschrieben)])
        self.assertFalse(ergebnis[poc.KINDER])
        self.assertIsNone(poc.argument_problem(type("A", (), {"brain": "mock-eltern", "task": "multi-agent", "ohne_bestaetigung": False})()))


if __name__ == "__main__":
    unittest.main()
