"""Build-Patch docker/patches/hermes_run_stop.py und sein Modul nuorb_run_stop.py (Befund B2). Geprüft wird am kurzen Ausschnitt (läuft immer) und, wenn
die Quelle von Hermes v0.23.4 lokal liegt, an den echten Dateien. Das Warten auf gestoppte Arbeit läuft hier mit echten
Threads und einem echten Kindprozess, nur Hermes' Verwaltung ist ersetzt. Den ganzen Weg prüft tools/cancel-e2e.py."""
from __future__ import annotations

import builtins
import contextlib
import importlib.util
import io
import logging
import os
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from _lade import DOCKER, temp_ordner

T = temp_ordner("run-stop")
PATCH = DOCKER / "patches/hermes_run_stop.py"
MODUL = DOCKER / "patches/nuorb_run_stop.py"
HERMES = Path(os.environ.get("NUORB_HERMES_SRC", DOCKER / ".work/hermes023-src/hermes"))
DATEIEN = ("tools/delegate_tool_dispatch.py", "gateway/run_turn_runner.py", "tools/environments/ssh.py",
           "tools/environments/local.py", "tools/process_registry.py")
_n = [0]

# Aus Hermes Agent v0.23.4 (Nous Research, MIT): die beiden Stellen mit ihrem Rahmen
DISPATCH = '''import json
def _refuse_detached_only(batch, why): return "refused: " + why
def _execute_and_aggregate(batch): return batch.run()
def _dispatch_background(batch): return "detached"
def begin_delegation_run(*a, **k): pass
def _run_batch(batch: _Batch, background: bool) -> str:
    """Tool result JSON: a dispatch handle (background) or the joined combined results."""
    from tools.delegate_tool import session_joins_delegation
    if batch.detached_only or (background and not session_joins_delegation(batch.parent_agent)):
        return _dispatch_background(batch)
    return json.dumps(_execute_and_aggregate(batch), ensure_ascii=False)
'''
TURN = '''import logging
from contextlib import suppress
logger = logging.getLogger("gateway.run")
class TurnRunner:
    _approval_owner = None
    def run_sync(self):
        if True:
            if True:
                try:
                    result = self._run_sync_scoped()
                finally:
                    persist_turn_cwd(self._runner, self._ctx.session_key, cwd_owner)
            return result
'''
SSH = '''class SSHEnvironment(BaseEnvironment):
    def _run_ssh(self, remote_cmd: str, timeout: float) -> subprocess.CompletedProcess:
        pass
    def _run_bash(self, cmd_string: str, *, login: bool = False, timeout: int = 120,
                  stdin_data: str | None = None) -> subprocess.Popen:
        values, unset_names = {}, ()
        cmd = self._build_ssh_command(send_env=values) + bash_argv(shlex.quote(prepend_unset(cmd_string, unset_names)), login)
        return cmd
'''


LOCAL = '''class LocalEnvironment(BaseEnvironment):
    def _snapshot_excluded_passthrough_names(self) -> tuple[str, ...]:
        declared = ()
        return tuple(sorted({*super()._snapshot_excluded_passthrough_names(), *session_env_names(), *declared}))
    def _run_bash(self, cmd_string):
        run_env = _make_run_env(self.env)
        return run_env
'''
REG = '''class ProcessRegistry:
    @staticmethod
    def _spawn_env(env_vars: dict) -> dict:
        env = dict(env_vars)
        env["PYTHONUNBUFFERED"] = "1"
        return env
'''


def lade_modul() -> types.ModuleType:
    spec = importlib.util.spec_from_file_location("nuorb_run_stop_test", MODUL)
    assert spec and spec.loader
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def baum(dispatch: str = DISPATCH, turn: str = TURN, ssh: str = SSH, local: str = LOCAL, reg: str = REG) -> Path:
    _n[0] += 1
    w = T / f"h{_n[0]}"
    for name, text in zip(DATEIEN, (dispatch, turn, ssh, local, reg), strict=True):
        (w / name).parent.mkdir(parents=True, exist_ok=True)
        (w / name).write_text(text, encoding="utf-8")
    return w


def patche(w: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(PATCH), str(w)], capture_output=True, text=True, timeout=60)


class Anwenden(unittest.TestCase):
    def test_passt_genau_einmal(self):
        w = baum()
        self.assertEqual(patche(w).returncode, 0)
        self.assertIn("with nuorb_run_stop.run(self._ctx, self._approval_owner):", (w / DATEIEN[1]).read_text())
        self.assertIn("+ mark(self)", (w / DATEIEN[2]).read_text())
        self.assertNotIn("return _dispatch_background(batch)", (w / DATEIEN[0]).read_text())
        self.assertNotEqual(patche(w).returncode, 0, "kein zweites Mal")

    def test_geaenderter_code_bricht_ab_und_aendert_nichts(self):
        faelle = [(DISPATCH.replace("batch.detached_only or", "batch.detached or"), TURN),
                  (DISPATCH, TURN.replace("self._run_sync_scoped()", "self._other()")),
                  (DISPATCH, TURN.replace("_approval_owner", "_owner")),
                  (DISPATCH, TURN.replace("def run_sync(self)", "def run_sync2(self)")),
                  (DISPATCH, TURN.replace("        if True:\n            if True:", "        pass\n    def other(self):\n        if True:\n            if True:")),
                  (DISPATCH + DISPATCH, TURN), (DISPATCH, TURN, SSH.replace("bash_argv(", "argv(")),
                  (DISPATCH, TURN, SSH.replace("def _run_ssh(", "def _ssh(")),
                  (DISPATCH, TURN, SSH + "    def _snapshot_excluded_passthrough_names(self): pass\n"),
                  (DISPATCH, TURN, SSH, LOCAL.replace("_make_run_env(", "_env(")),
                  (DISPATCH, TURN, SSH, LOCAL.replace("*session_env_names(), ", "")),
                  (DISPATCH, TURN, SSH, LOCAL, REG.replace("def _spawn_env(", "def _env("))]
        for fall in faelle:
            alles = [*fall, *(DISPATCH, TURN, SSH, LOCAL, REG)[len(fall):]]
            w = baum(*alles)
            r = patche(w)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("refusing to build", r.stderr)
            self.assertEqual([(w / n).read_text() for n in DATEIEN], alles, "nie nur ein Teil")

    @unittest.skipUnless(all((HERMES / n).is_file() for n in DATEIEN), "Hermes-Quelle liegt nicht lokal")
    def test_echter_hermes_code(self):
        w = T / "echt"
        for n in DATEIEN:
            (w / n).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(HERMES / n, w / n)
        r = patche(w)
        self.assertEqual(r.returncode, 0, r.stderr)
        for n in DATEIEN:
            compile((w / n).read_text(encoding="utf-8"), n, "exec")


class Delegation(unittest.TestCase):
    """Unteragenten laufen immer im Lauf des Elternagenten, in jeder Form der Sitzung."""

    def lauf(self, *, background: bool, joins: bool, detached_only: bool = False) -> tuple[str, list]:
        w = baum()
        self.assertEqual(patche(w).returncode, 0)
        gelaufen: list = []

        def run() -> dict:
            gelaufen.append(1)
            return {"results": ["fertig"]}
        batch = types.SimpleNamespace(detached_only=detached_only, parent_agent=object(), run=run)
        ns: dict = {"_Batch": object}
        modul = types.SimpleNamespace(session_joins_delegation=lambda agent: joins)
        with mock.patch.dict(sys.modules, {"tools": types.ModuleType("tools"), "tools.delegate_tool": modul}):
            exec(compile((w / DATEIEN[0]).read_text(), "dispatch", "exec"), ns)  # noqa: S102
            return ns["_run_batch"](batch, background), gelaufen

    def test_nie_abgekoppelt(self):
        for background in (True, False):
            for joins in (True, False):
                aus, gelaufen = self.lauf(background=background, joins=joins)
                self.assertIn('"results": ["fertig"]', aus)
                self.assertEqual(gelaufen, [1])
                self.assertEqual('"note"' in aus, background and not joins)

    def test_nur_abgekoppelt_moeglich_wird_abgelehnt(self):
        aus, gelaufen = self.lauf(background=True, joins=False, detached_only=True)
        self.assertEqual((aus[:8], gelaufen), ("refused:", []))


class Agent:
    def __init__(self):
        self._active_children, self._active_children_lock = [], threading.Lock()
        self._tool_worker_threads, self._tool_worker_threads_lock = set(), threading.Lock()
        self.gestoppt = threading.Event()
        self.beruehrt = 0

    def _touch_activity(self, text):
        self.beruehrt += 1


class Verwaltung:
    """Ersatz für Hermes' Prozessverwaltung mit echten Prozessen. stur: so oft bleibt ein Prozess beim Beenden übrig."""

    def __init__(self, stur: int = 0):
        self.prozesse: dict[str, tuple[str, subprocess.Popen]] = {}
        self.stur, self.aufrufe = stur, 0

    def start(self, pid: str, owner: str) -> subprocess.Popen:
        p = subprocess.Popen(["sleep", "60"])
        self.prozesse[pid] = (owner, p)
        return p

    def running_owned_by(self, owner):
        return [types.SimpleNamespace(id=k) for k, (o, p) in self.prozesse.items() if o == owner and p.poll() is None]

    def kill_started_since(self, owner, baseline, *, source):
        self.aufrufe += 1
        if self.aufrufe <= self.stur:
            return
        for s in self.running_owned_by(owner):
            if s.id not in baseline:
                self.prozesse[s.id][1].kill()
                self.prozesse[s.id][1].wait()

    def ende(self):
        for _, p in self.prozesse.values():
            with contextlib.suppress(OSError):
                p.kill()
            p.wait()


class Basis(unittest.TestCase):

    def setUp(self):
        self.m = lade_modul()
        self.reg = Verwaltung()
        self.addCleanup(self.reg.ende)
        self.agent = Agent()

    def settle(self, *, gestoppt: int | None = 3, agent: object = None, pause: float = 0.02, token: str = ""):
        ctx = types.SimpleNamespace(agent_holder=[agent or self.agent], process_task_id="s1", process_baseline=frozenset({"alt"}))
        owner = (types.SimpleNamespace(delivered_stops={} if gestoppt is None else {"sid": gestoppt}), "sid", 3)
        module = {"agent": types.ModuleType("agent"), "tools": types.ModuleType("tools"),
                  "agent.interrupt_compat": types.SimpleNamespace(request_hard_interrupt=lambda a, *m: a.gestoppt.set()),
                  "tools.process_registry": types.SimpleNamespace(process_registry=self.reg)}
        with mock.patch.dict(sys.modules, module):
            t0 = time.monotonic()
            self.m.settle(ctx, owner, token, pause)
            return time.monotonic() - t0


class Warten(Basis):
    """settle: Der Aufruf kehrt erst zurück, wenn nichts mehr läuft."""

    def test_nur_prozesse_dieses_laufs(self):
        alt, neu, fremd = self.reg.start("alt", "s1"), self.reg.start("neu", "s1"), self.reg.start("fremd", "s2")
        self.settle()
        self.assertEqual([p.poll() is None for p in (alt, neu, fremd)], [True, False, True])

    def test_ohne_stopp_bleibt_alles(self):
        neu = self.reg.start("neu", "s1")
        for gestoppt in (None, 2):          # kein Stopp, oder einer für einen anderen Lauf
            self.settle(gestoppt=gestoppt)
        self.assertEqual((self.reg.aufrufe, neu.poll()), (0, None))

    def test_wartet_auf_zurueckgelassenen_werkzeug_thread(self):
        """Der Thread startet nach dem Stopp noch einen Prozess. Auch der ist beim Ende weg."""
        ende = {}

        def werkzeug():
            time.sleep(0.4)
            ende["p"] = self.reg.start("spät", "s1")
            ende["t"] = time.monotonic()
            with self.agent._tool_worker_threads_lock:
                self.agent._tool_worker_threads.clear()
        self.agent._tool_worker_threads.add(1)
        threading.Thread(target=werkzeug).start()
        self.assertGreater(self.settle(), 0.3)
        self.assertLessEqual(ende["t"], time.monotonic())
        self.assertIsNotNone(ende["p"].poll())

    def test_wartet_auf_unteragenten_und_deren_unteragenten(self):
        kind, enkel = Agent(), Agent()
        self.agent._active_children.append(kind)
        kind._active_children.append(enkel)
        enkel._tool_worker_threads.add(1)
        reihe = []

        def arbeit():
            enkel.gestoppt.wait(5)
            reihe.append("gestoppt")
            self.agent._active_children.clear()        # der Elternagent kennt das Kind nicht mehr …
            time.sleep(0.4)
            kind._active_children.clear()
            enkel._tool_worker_threads.clear()         # … der Enkel lief aber noch
            reihe.append("fertig")
        f = threading.Thread(target=arbeit)
        f.start()
        self.assertGreater(self.settle(), 0.3)
        self.assertEqual(reihe, ["gestoppt", "fertig"])
        self.assertTrue(kind.gestoppt.is_set())
        f.join()

    def test_prozess_bleibt_zunaechst_uebrig(self):
        self.reg.stur = 3
        p = self.reg.start("neu", "s1")
        self.settle()
        self.assertEqual((self.reg.aufrufe, p.poll() is not None), (4, True))

    def test_fehler_gilt_nie_als_beendet(self):
        echt, n = self.reg.kill_started_since, [0]

        def kaputt(*a, **k):
            n[0] += 1
            if n[0] < 4:
                raise RuntimeError("Verwaltung nicht lesbar")
            return echt(*a, **k)
        p = self.reg.start("neu", "s1")
        with mock.patch.object(self.reg, "kill_started_since", kaputt):
            self.settle()
        self.assertEqual((n[0], p.poll() is not None), (4, True))

    def test_langes_warten_haelt_den_lauf_aktiv_und_steht_im_protokoll(self):
        self.agent._tool_worker_threads.add(1)
        zeit = [0.0]

        def schlaf(s):
            zeit[0] += 6
            if zeit[0] > 30:
                self.agent._tool_worker_threads.clear()
        with mock.patch.object(time, "sleep", schlaf), mock.patch.object(time, "monotonic", lambda: zeit[0]), \
                self.assertLogs(logging.getLogger("gateway.run"), "WARNING") as log:
            self.settle()
        self.assertGreaterEqual(self.agent.beruehrt, 2)
        self.assertIn("1 tool thread(s)", log.output[0])


class Entfernt:
    """Ersatz für SSHEnvironment: führt den Befehl als echte Shell auf diesem Rechner aus."""

    def __init__(self):
        self.antwort: subprocess.CompletedProcess | None = None
        self.aufrufe = 0

    def _run_ssh(self, cmd, timeout):
        self.aufrufe += 1
        return self.antwort or subprocess.run(["sh", "-c", cmd], capture_output=True, text=True, timeout=timeout)


@unittest.skipUnless(Path("/proc/self/environ").exists(), "braucht /proc")
class Sandbox(Basis):
    """Kennung je Lauf: echte Prozesse, auch mit eigener Sitzung (setsid) und ignorierten Signalen."""

    def im_prozess(self) -> None:
        """Für fest gesteuerte Abläufe: dieselbe Suche hier statt im eigenen Prozess."""
        p = mock.patch.object(self.m, "_own_process", self.m.sweep)
        p.start()
        self.addCleanup(p.stop)

    def neu(self) -> str:
        """Zufällige Kennung. Am Ende sind alle Prozesse damit und ihre Stopp-Marke weg."""
        kennung = secrets.token_hex(16)
        self.addCleanup(Path(self.m.STONE + kennung).unlink, missing_ok=True)
        self.addCleanup(self.aufraeumen, kennung)
        return kennung

    def start_mit(self, kennung: str | None, befehl: str) -> subprocess.Popen:
        umgebung = {k: v for k, v in os.environ.items() if k != "NUORB_RUN"}
        if kennung:
            umgebung["NUORB_RUN"] = kennung
        p = subprocess.Popen(["sh", "-c", befehl], env=umgebung, start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        return p

    @staticmethod
    def traeger(kennung: str) -> int:
        n = 0
        for d in Path("/proc").glob("[0-9]*"):
            with contextlib.suppress(OSError):
                n += f"NUORB_RUN={kennung}".encode() in (d / "environ").read_bytes().split(b"\0")
        return n

    @staticmethod
    def befehle(kennung: str) -> list[str]:
        """Befehlszeilen der lebenden Prozesse mit dieser Kennung, sortiert."""
        out = []
        for d in Path("/proc").glob("[0-9]*"):
            with contextlib.suppress(OSError):
                if f"NUORB_RUN={kennung}".encode() in (d / "environ").read_bytes().split(b"\0"):
                    out.append((d / "cmdline").read_bytes().rstrip(b"\0").replace(b"\0", b" ").decode())
        return sorted(out)

    def bis_da(self, kennung: str, *soll: str) -> None:
        """Wartet, bis genau diese Befehle die Kennung tragen. Auftrag 011: Beim Abspalten (setsid -f) trägt zuerst der
        Elternprozess die Kennung, dann ist sie für Bruchteile einer Millisekunde bei keinem lesbar, dann beim Kind.
        Wer den ersten Fund schon als Ausgangslage nimmt, prüft eine Zwischenstufe (CI-Fehler vom 2026-12-02)."""
        ende = time.monotonic() + 10
        while self.befehle(kennung) != sorted(soll) and time.monotonic() < ende:
            time.sleep(0.01)
        self.assertEqual(self.befehle(kennung), sorted(soll))

    def test_nur_prozesse_mit_dieser_kennung(self):
        mein, anderer = self.neu(), self.neu()
        env = Entfernt()
        self.m._remotes[mein] = [env]
        befehl = "trap '' TERM HUP; setsid -f sleep 61; sleep 62; sleep 63"
        self.start_mit(mein, befehl)
        fremd, ohne = self.start_mit(anderer, "sleep 64; true"), self.start_mit(None, "sleep 65; true")
        self.bis_da(mein, "sh -c " + befehl, "sleep 61", "sleep 62")     # Shell, sleep und das mit setsid abgekoppelte
        self.assertEqual(self.traeger(mein), 3)
        self.settle(token=mein)
        self.assertEqual(self.traeger(mein), 0)
        self.assertEqual((fremd.poll(), ohne.poll()), (None, None))
        self.assertGreater(self.traeger(anderer), 0)
        self.assertGreaterEqual(env.aufrufe, 2, "erst nach zwei Prüfungen ohne Fund")

    def test_abgekoppelter_prozess_im_container(self):
        mein, anderer = self.neu(), self.neu()
        self.start_mit(mein, "setsid -f sleep 66")
        fremd = self.start_mit(anderer, "sleep 67; true")
        self.bis_da(mein, "sleep 66")                                  # nur noch der abgekoppelte, die Übergabe ist vorbei
        self.assertEqual(self.traeger(mein), 1)
        self.settle(token=mein)
        self.assertEqual((self.traeger(mein), fremd.poll()), (0, None))

    # ---- Auftrag 011: Ausgangslage erst nach der Übergabe
    def test_zwischenstufe_beim_abspalten_ist_keine_ausgangslage(self):
        """Der Elternprozess trägt die Kennung eine Weile, dann übergibt er an ein abgekoppeltes Kind und endet. bis_da darf
        erst zurückkehren, wenn die Übergabe vorbei ist. Der alte Weg (erster Fund genügt) kehrte sofort mit dem Elternprozess zurück."""
        kennung = self.neu()
        p = self.start_mit(kennung, "sleep 0.4; setsid -f sleep 69")
        ende = time.monotonic() + 10
        while self.traeger(kennung) < 1 and time.monotonic() < ende:
            time.sleep(0.01)
        erst = self.befehle(kennung)
        self.assertIn("sh -c sleep 0.4; setsid -f sleep 69", erst, "der erste Fund ist die Zwischenstufe")
        self.assertNotIn("sleep 69", erst)
        self.assertIsNone(p.poll())
        self.bis_da(kennung, "sleep 69")
        self.assertIsNotNone(p.poll())
        for _ in range(20):                                               # danach stabil
            self.assertEqual(self.befehle(kennung), ["sleep 69"])

    def test_belastung_sweep_waehrend_der_uebergabe(self):
        """Das Produkt darf mitten in einer Übergabe nie „bewiesen nichts mehr da“ melden, solange danach noch ein Träger lebt."""
        self.im_prozess()
        for i in range(100):
            kennung = self.neu()
            p = self.start_mit(kennung, "setsid -f sleep 70")
            time.sleep((i % 15) * 0.0001)                                 # verschiedene Stellen der Übergabe treffen
            n, sicher = self.m.sweep(f"{self.m.MARK}={kennung}")
            p.wait(10)
            if sicher:
                time.sleep(0.02)
                self.assertEqual(self.befehle(kennung), [], f"Durchgang {i}: bewiesen, aber es lebt noch einer ({n} Funde)")
            self.aufraeumen(kennung)

    # ---- Auftrag 007A.1: Eine leere Prozessabfrage allein ist kein Beweis
    def uebergabe(self, kennung: str) -> subprocess.Popen:
        """Wartet auf eine Zeile, spaltet dann ein Kind mit eigener Sitzung ab und endet selbst."""
        p = subprocess.Popen(["sh", "-c", "read x; setsid -f sleep 68"], env={**os.environ, "NUORB_RUN": kennung},
                             stdin=subprocess.PIPE, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        ende = time.monotonic() + 10
        while self.traeger(kennung) < 1 and time.monotonic() < ende:
            time.sleep(0.01)
        self.assertEqual(self.traeger(kennung), 1)
        return p

    def aufraeumen(self, kennung: str) -> None:
        for d in Path("/proc").glob("[0-9]*"):
            with contextlib.suppress(OSError):
                if f"NUORB_RUN={kennung}".encode() in (d / "environ").read_bytes().split(b"\0"):
                    os.kill(int(d.name), 9)

    def ausloesen(self, p: subprocess.Popen, kennung: str) -> None:
        assert p.stdin
        p.stdin.write(b"los\n")
        p.stdin.close()
        p.wait(10)
        self.bis_da(kennung, "sleep 68")                               # das Kind lebt, der Elternprozess ist weg

    def test_kind_entsteht_zwischen_prozessliste_und_pruefung(self):
        """Der nachgewiesene Ablauf, fest gesteuert: Die Liste kennt nur den Elternprozess. Vor der Prüfung spaltet er
        ein Kind ab und endet. settle darf erst zurückkehren, wenn auch das Kind weg ist."""
        self.im_prozess()
        kennung, echt, einmal = self.neu(), os.listdir, []
        p = self.uebergabe(kennung)

        def liste(pfad="."):
            namen = echt(pfad)
            if pfad == "/proc" and not einmal:
                einmal.append(1)
                self.ausloesen(p, kennung)
            return namen
        with mock.patch.object(os, "listdir", liste):
            self.settle(token=kennung)
        self.assertEqual((einmal, self.traeger(kennung)), ([1], 0))

    def test_kind_entsteht_waehrend_der_suche_in_der_sandbox(self):
        """Derselbe Ablauf im Quelltext, der in der Sandbox läuft. Schon der eine Aufruf darf nicht 0 melden."""
        kennung = self.neu()
        p = self.uebergabe(kennung)
        weg, test = T / "ausgeloest", self

        class Gesteuert(Entfernt):
            def _run_ssh(self, cmd, timeout):
                argv = shlex.split(cmd)
                stelle = argv.index("-c") + 1
                argv[stelle] = ("import os as _o, time as _t\n_e = _o.listdir\ndef _l(p='.'):\n    n = _e(p)\n"
                                f"    if p == '/proc' and not _o.path.exists({str(weg)!r}):\n"
                                f"        open({str(weg)!r}, 'w').close()\n"
                                f"        while _o.path.exists({str(weg)!r}) and not _o.path.exists({str(weg) + '.ok'!r}):\n"
                                "            _t.sleep(0.01)\n    return n\n_o.listdir = _l\n" + argv[stelle])
                f = threading.Thread(target=self.warten)
                f.start()
                try:
                    return super()._run_ssh(shlex.join(argv), timeout)
                finally:
                    f.join()

            def warten(self):
                while not weg.exists():
                    time.sleep(0.01)
                if not Path(f"{weg}.ok").exists():
                    test.ausloesen(p, kennung)
                    Path(f"{weg}.ok").touch()
        self.m._remotes[kennung] = [Gesteuert()]
        self.assertGreaterEqual(self.m.kill_remote(kennung), 1)
        self.assertEqual((self.m.kill_remote(kennung), self.traeger(kennung)), (0, 0))

    def test_verspaeteter_befehl_startet_nach_dem_stopp_nicht(self):
        """Ein schon abgeschickter Befehl kommt erst nach der Suche an: Die Stopp-Marke hält ihn auf, aber nur ihn."""
        env, ziel = Entfernt(), T / "spaet"

        def befehl(kennung):
            with mock.patch.object(self.m, "_TOKEN", types.SimpleNamespace(get=lambda: kennung)):
                vorsatz = self.m.mark(env)
            umgebung = {k: v for k, v in os.environ.items() if k != "NUORB_RUN"}
            text = " ".join([*vorsatz, "bash", "-c", shlex.quote(f"cat >> {ziel}; echo \"$NUORB_RUN\"; exit 7")])
            return subprocess.run(["bash", "-c", text], input="x y", capture_output=True, text=True, timeout=20, env=umgebung)
        mein, anderer = self.neu(), self.neu()
        r = befehl(mein)
        self.assertEqual((r.returncode, r.stdout.strip(), ziel.read_text()), (7, mein, "x y"), "Eingabe, Ausgabe und Ende bleiben")
        ziel.unlink()
        self.m._remotes[mein] = [env]
        for _ in range(2):                # auch ein wiederholter Abbruch
            self.assertEqual(self.m.kill_remote(mein), 0)
            self.assertEqual((befehl(mein).returncode, ziel.exists()), (130, False))
        self.assertEqual((befehl(anderer).returncode, ziel.exists()), (7, True))

    def test_ohne_stopp_marke_kein_beweis_aber_beendet_wird(self):
        kennung = self.neu()
        Path(self.m.STONE + kennung).symlink_to(T / "fremdes-ziel")       # wird nie verfolgt
        self.start_mit(kennung, "sleep 69; true")
        self.m._remotes[kennung] = [Entfernt()]
        self.assertGreaterEqual(self.m.kill_remote(kennung), 1)
        with self.assertRaisesRegex(RuntimeError, "stop marker"):
            self.m.kill_remote(kennung)
        self.assertEqual((self.traeger(kennung), (T / "fremdes-ziel").exists()), (0, False))

    def test_sandbox_nicht_erreichbar_der_container_wird_trotzdem_beendet(self):
        """Auch bei mehreren Umgebungen kommt jede an die Reihe. Der Lauf gilt trotzdem nicht als beendet."""
        kennung, aus, an, fertig = self.neu(), Entfernt(), Entfernt(), threading.Event()
        aus.antwort = subprocess.CompletedProcess([], 255, "", "down")
        self.m._remotes[kennung] = [aus, an]
        self.start_mit(kennung, "trap '' TERM; setsid -f sleep 70; sleep 71; true")
        f = threading.Thread(target=lambda: (self.settle(token=kennung), fertig.set()))
        with mock.patch.object(self.m, "kill_local", wraps=self.m.kill_local) as lokal:
            f.start()
            ende = time.monotonic() + 20
            while not lokal.call_count and time.monotonic() < ende:
                time.sleep(0.02)
            self.assertFalse(fertig.wait(0.5))
            self.assertGreaterEqual(lokal.call_count, 1)
            self.assertGreaterEqual(an.aufrufe, 1)
            self.assertEqual(self.traeger(kennung), 0)
            aus.antwort = None
            f.join(20)
        self.assertTrue(fertig.is_set())

    def test_verschwundener_oder_gerade_beendeter_prozess_heisst_unklar(self):
        """Beides kann eine Übergabe sein, deren Kind noch nicht in der Liste stand (fork läuft schon länger). Hier ohne
        neue Nummer dazwischen, also unabhängig vom Nummernvergleich. Ein alter Zombie stört dagegen nicht."""
        echt = os.listdir
        for zombie in (False, True):
            opfer: list[subprocess.Popen] = []

            def liste(pfad=".", _opfer=opfer, _zombie=zombie):
                namen = echt(pfad)
                if pfad == "/proc":
                    p = _opfer.pop()
                    p.kill()
                    os.waitid(os.P_PID, p.pid, os.WEXITED | os.WNOWAIT)     # beendet, aber noch Zombie
                    if not _zombie:
                        p.wait()
                return namen
            opfer += [subprocess.Popen(["sleep", "79"]) for _ in range(60)]
            alle = list(opfer)
            try:
                with mock.patch.object(os, "listdir", liste):
                    self.assertEqual(self.m.sweep(f"NUORB_RUN={self.neu()}", 0.3), (0, False), zombie)
            finally:
                for p in alle:
                    p.kill()
                if zombie:
                    self.assertEqual(self.m.kill_local(self.neu()), 0, "alte Zombies stören nicht")
                for p in alle:
                    p.wait()

    def test_prozess_verschwindet_mitten_in_der_pruefung(self):
        """Sein Ordner ist schon offen, dann endet er und wird abgeräumt. In jedem Durchgang trifft es genau einen."""
        echt, liste, weg = builtins.open, os.listdir, []
        opfer = [subprocess.Popen(["sleep", "80"]) for _ in range(60)]
        pids = {str(p.pid): p for p in opfer}

        def lesen(name, *a, opener=None, **k):
            f = echt(name, *a, opener=opener, **k)
            if name != "environ" or not opener:
                return f
            pid = os.readlink(f"/proc/self/fd/{f.fileno()}").split("/")[2]
            if pid in pids and offen:
                offen.clear()
                weg.append(pid)
                p = pids.pop(pid)
                p.kill()
                p.wait()
            return f

        def durchgang(pfad="."):
            offen.append(1)
            return liste(pfad)
        offen: list[int] = []
        try:
            with mock.patch.object(builtins, "open", lesen), mock.patch.object(os, "listdir", durchgang):
                self.assertEqual(self.m.sweep(f"NUORB_RUN={self.neu()}", 0.3), (0, False))
            self.assertGreater(len(weg), 2)
            self.assertTrue(pids, "sonst war der letzte Durchgang ohne Opfer")
        finally:
            for p in opfer:
                p.kill()
                p.wait()

    def test_nicht_beendbarer_prozess_zaehlt_weiter(self):
        self.im_prozess()
        kennung = self.neu()
        p = self.start_mit(kennung, "sleep 72; true")
        ende = time.monotonic() + 10
        while not self.traeger(kennung) and time.monotonic() < ende:
            time.sleep(0.01)
        for fehler in (PermissionError, ProcessLookupError):
            with mock.patch.object(signal, "pidfd_send_signal", side_effect=fehler):
                n, sicher = self.m.sweep(f"NUORB_RUN={kennung}", 0.2)
                self.assertTrue(n and not sicher)
        with mock.patch.object(signal, "pidfd_send_signal", side_effect=OSError(38, "nicht vorhanden")), self.assertRaises(OSError):
            self.m.kill_local(kennung)     # zu alter Kernel: unklar, nie beendet
        self.assertIsNone(p.poll())
        self.settle(token=kennung)
        self.assertEqual(self.traeger(kennung), 0)

    def test_signal_geht_an_den_geprueften_prozess_nie_an_eine_nummer(self):
        self.im_prozess()
        kennung, andere, ziele, echt = self.neu(), self.neu(), [], signal.pidfd_send_signal
        p = self.start_mit(kennung, "exec sleep 73")
        fremd = self.start_mit(andere, "exec sleep 74")
        ende = time.monotonic() + 10
        while not (self.traeger(kennung) and self.traeger(andere)) and time.monotonic() < ende:
            time.sleep(0.01)

        def senden(fd, sig):
            ziele.append((os.readlink(f"/proc/self/fd/{fd}"), sig))
            echt(fd, sig)
        with mock.patch.object(signal, "pidfd_send_signal", senden), mock.patch.object(os, "kill") as nummer:
            self.assertEqual(self.m.kill_local(kennung), 1)
        self.assertEqual((ziele, nummer.call_count), ([(f"/proc/{p.pid}", signal.SIGKILL)], 0))
        fd = os.open(f"/proc/{p.pid}", os.O_RDONLY | os.O_DIRECTORY)      # Zombie: die Nummer ist noch vergeben
        self.addCleanup(os.close, fd)
        p.wait()
        with self.assertRaises(ProcessLookupError):                       # danach trifft derselbe Zugriff niemanden mehr
            echt(fd, signal.SIGKILL)
        self.assertIsNone(fremd.poll())

    def test_neue_prozesse_oder_kein_thread_heisst_unklar(self):
        self.im_prozess()
        kennung, echt = self.neu(), os.listdir

        def unruhe(pfad="."):
            subprocess.run(["true"], check=True)      # hat mit dem Lauf nichts zu tun
            return echt(pfad)
        with mock.patch.object(os, "listdir", unruhe):
            self.assertEqual(self.m.sweep(f"NUORB_RUN={kennung}", 0.3), (0, False))
            with self.assertRaisesRegex(RuntimeError, "keep changing"):
                self.m.kill_local(kennung)
        self.start_mit(kennung, "sleep 75; true")
        ende = time.monotonic() + 10
        while not self.traeger(kennung) and time.monotonic() < ende:
            time.sleep(0.01)
        with mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
            n, sicher = self.m.sweep(f"NUORB_RUN={kennung}", 0.3)
        self.assertTrue(n and not sicher)
        self.assertEqual((self.traeger(kennung), self.m.kill_local(kennung)), (0, 0))

    def test_leere_oder_unvollstaendige_umgebung_heisst_unklar(self):
        """So sieht ein Prozess aus, der gerade sein Programm wechselt (exec)."""
        kennung, echt = self.neu(), builtins.open
        p = self.start_mit(kennung, "exec sleep 76")
        for rest in (b"", b"PATH=/bin\0"):
            def lesen(name, *a, _rest=rest, opener=None, **k):
                f = echt(name, *a, opener=opener, **k)
                if name == "environ" and opener and os.path.samefile(f"/proc/self/fd/{f.fileno()}", f"/proc/{p.pid}/environ"):
                    f.close()
                    return io.BytesIO(_rest)
                return f
            with mock.patch.object(builtins, "open", lesen):
                self.assertEqual(self.m.sweep(f"NUORB_RUN={kennung}", 0.3), (0, False))
        self.assertEqual(self.m.kill_local(kennung), 1)

    @unittest.skipUnless(os.uname().machine in ("x86_64", "aarch64"), "Nummer des Systemaufrufs unbekannt")
    def test_erster_thread_beendet_die_anderen_laufen_weiter(self):
        """Der Prozess sieht wie ein Zombie aus, läuft aber. /proc/<pid>/environ ist dann nicht lesbar."""
        kennung, nr = self.neu(), {"x86_64": 60, "aarch64": 93}[os.uname().machine]
        code = (f"import ctypes, threading, time; threading.Thread(target=time.sleep, args=(77,)).start(); "
                f"ctypes.CDLL(None).syscall({nr}, 0)")
        p = self.start_mit(kennung, "exec " + shlex.join([sys.executable, "-I", "-c", code]))
        ende = time.monotonic() + 10
        while time.monotonic() < ende and Path(f"/proc/{p.pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z":
            time.sleep(0.01)
        self.assertEqual((self.traeger(kennung), p.poll()), (0, None))
        self.assertGreaterEqual(self.m.kill_local(kennung), 1)
        self.assertEqual(p.wait(10), -9)

    def test_belastung_abspaltung_waehrend_des_abbruchs(self):
        """Kurze Fassung: Der Abbruch kommt mitten in einer Kette aus Prozessen, die sich abspalten und enden."""
        for i in range(12):
            kennung = self.neu()
            p = self.start_mit(kennung, "setsid -f sh -c 'setsid -f sh -c \"setsid -f sleep 78\"'")
            time.sleep(i * 0.0007)
            if i % 2:
                self.m._remotes[kennung] = [Entfernt()]
            self.settle(token=kennung)
            p.wait(10)
            time.sleep(0.02)
            self.assertEqual(self.traeger(kennung), 0, f"Durchgang {i}")

    def test_eigener_prozess_und_wenn_er_nicht_startet_oder_scheitert(self):
        for fehler in (None, BlockingIOError(11, "Prozessgrenze")):
            kennung = self.neu()
            p, quelle = self.start_mit(kennung, "exec sleep 81"), self.m.inspect.getsource(self.m.sweep)
            with mock.patch.object(self.m, "sweep", wraps=self.m.sweep) as hier, \
                    mock.patch.object(subprocess, "run", side_effect=fehler, wraps=subprocess.run), \
                    mock.patch.object(self.m.inspect, "getsource", return_value=quelle):
                self.assertEqual((self.m.kill_local(kennung), self.m.kill_local(kennung)), (1, 0))
            self.assertEqual((hier.call_count, p.wait(10)), (2 if fehler else 0, -9))
        for antwort in (subprocess.CompletedProcess([], 1, "0 1\n", "Traceback\nOSError: x"), subprocess.CompletedProcess([], 0, "", "")):
            with mock.patch.object(subprocess, "run", return_value=antwort), self.assertRaisesRegex(RuntimeError, "process check failed"):
                self.m.kill_local(kennung)

    def test_neueste_zuerst_auch_wenn_die_nummern_neu_beginnen(self):
        """Linux vergibt nach der höchsten Nummer wieder kleine. Dann ist die höchste die älteste."""
        for letzte, reihe in ((500, ["501", "499", "300", "4194000", "9000"]), (9000, ["9001", "8999", "501", "4194000"])):
            geprueft: list[str] = []

            def oeffnen(pfad, *a, _g=geprueft, **k):
                _g.append(pfad.removeprefix("/proc/"))
                raise FileNotFoundError
            nummern = iter([letzte, letzte + 1])

            def faden(target):     # ersetzt den ganzen Thread: Python selbst ruft get_native_id beim Start auch auf
                return types.SimpleNamespace(start=target, join=lambda: None)
            with mock.patch.object(os, "listdir", return_value=sorted(reihe, key=int) + ["self", "stat"]), \
                    mock.patch.object(os, "open", oeffnen), \
                    mock.patch.object(threading, "Thread", faden), \
                    mock.patch.object(threading, "get_native_id", lambda n=nummern: next(n)):
                self.assertEqual(self.m.sweep("NUORB_RUN=" + self.neu(), 0), (0, False))
            self.assertEqual(geprueft, reihe)

    def test_endlose_uebergabe_wird_aktiv_beendet(self):
        """Jeder Prozess spaltet den nächsten ab und endet sofort. Abwarten genügt nicht, die Suche muss ihn treffen."""
        halt = threading.Event()

        def rechnen():                      # wie ein beschäftigter Thread im Gateway: bremst alles im selben Prozess
            while not halt.is_set():
                sum(range(2000))
        last = threading.Thread(target=rechnen)
        self.addCleanup(last.join)
        self.addCleanup(halt.set)
        last.start()
        for fern in (False, True):
            kennung, aus, fertig = self.neu(), T / f"aus-{fern}", threading.Event()
            self.addCleanup(aus.touch)
            if fern:
                self.m._remotes[kennung] = [Entfernt()]
            befehl = f"[ ! -e {shlex.quote(str(aus))} ] || exit 0; echo x >> {shlex.quote(str(aus))}.n; setsid -f sh -c \"$S\""
            with mock.patch.dict(os.environ, {"S": befehl}):
                self.start_mit(kennung, befehl)
            zaehler = Path(f"{aus}.n")
            ende = time.monotonic() + 10
            while (not zaehler.exists() or zaehler.stat().st_size < 40) and time.monotonic() < ende:
                time.sleep(0.01)
            f = threading.Thread(target=lambda k=kennung, e=fertig: (self.settle(token=k), e.set()))
            f.start()
            beendet = fertig.wait(30)
            vorher = zaehler.stat().st_size
            time.sleep(0.3)
            nachher = zaehler.stat().st_size
            aus.touch()                     # beendet die Kette auf jeden Fall, auch wenn der Test scheitert
            f.join(30)
            self.assertEqual((beendet, nachher - vorher), (True, 0), f"in der Sandbox: {fern}")
        halt.set()

    def test_stumme_sandbox_gilt_nie_als_beendet(self):
        env, kennung = Entfernt(), self.neu()
        self.m._remotes[kennung] = [env]
        fertig = threading.Event()

        def warten():
            self.settle(token=kennung)
            fertig.set()
        for antwort in (subprocess.CompletedProcess([], 255, "", "down"), subprocess.CompletedProcess([], 0, "", "")):
            env.antwort = antwort
            if antwort.returncode:
                f = threading.Thread(target=warten)
                f.start()
            self.assertFalse(fertig.wait(0.4))
        env.antwort = None
        f.join(10)
        self.assertTrue(fertig.is_set())

    def test_kennung_nur_im_lauf_und_je_lauf_neu(self):
        env, gesehen = Entfernt(), []
        ctx = types.SimpleNamespace(agent_holder=[None], process_task_id="", process_baseline=frozenset())
        self.assertEqual(self.m.mark(env), [])
        module = {"agent": types.ModuleType("agent"), "tools": types.ModuleType("tools"),
                  "agent.interrupt_compat": types.SimpleNamespace(request_hard_interrupt=None),
                  "tools.process_registry": types.SimpleNamespace(process_registry=self.reg)}
        with mock.patch.dict(sys.modules, module):
            for _ in range(2):
                with self.assertRaises(KeyError), self.m.run(ctx, None):
                    gesehen += self.m.mark(env)[:1] + self.m.mark(env)[:1]
                    self.assertEqual([f"{k}={v}" for k, v in self.m.local_mark().items()], gesehen[-1:])
                    self.assertEqual(list(self.m._remotes.values()), [[env]])
                    raise KeyError
                self.assertEqual((self.m.mark(env), self.m.local_mark(), self.m._remotes), ([], {}, {}))
        self.assertEqual((len(gesehen), len(set(gesehen))), (4, 2))
        self.assertTrue(all(len(x) == 42 and x.startswith("NUORB_RUN=") for x in gesehen), gesehen)


if __name__ == "__main__":
    unittest.main()
