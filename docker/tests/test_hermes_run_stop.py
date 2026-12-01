"""Build-Patch docker/patches/hermes_run_stop.py und sein Modul nuorb_run_stop.py (Befund B2). Geprüft wird am kurzen Ausschnitt (läuft immer) und, wenn
die Quelle von Hermes v0.23.4 lokal liegt, an den echten Dateien. Das Warten auf gestoppte Arbeit läuft hier mit echten
Threads und einem echten Kindprozess, nur Hermes' Verwaltung ist ersetzt. Den ganzen Weg prüft tools/cancel-e2e.py."""
from __future__ import annotations

import contextlib
import importlib.util
import logging
import os
import shutil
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

    def test_nur_prozesse_mit_dieser_kennung(self):
        mein, anderer = "a" * 32, "b" * 32
        env = Entfernt()
        self.m._remotes[mein] = [env]
        self.start_mit(mein, "trap '' TERM HUP; setsid -f sleep 61; sleep 62; sleep 63")
        fremd, ohne = self.start_mit(anderer, "sleep 64; true"), self.start_mit(None, "sleep 65; true")
        ende = time.monotonic() + 10
        while self.traeger(mein) < 3 and time.monotonic() < ende:     # Shell, sleep und das mit setsid abgekoppelte
            time.sleep(0.05)
        self.assertEqual(self.traeger(mein), 3)
        self.settle(token=mein)
        self.assertEqual(self.traeger(mein), 0)
        self.assertEqual((fremd.poll(), ohne.poll()), (None, None))
        self.assertGreater(self.traeger(anderer), 0)
        self.assertGreaterEqual(env.aufrufe, 2, "erst nach zwei Prüfungen ohne Fund")

    def test_abgekoppelter_prozess_im_container(self):
        mein, anderer = "d" * 32, "e" * 32
        self.start_mit(mein, "setsid -f sleep 66")
        fremd = self.start_mit(anderer, "sleep 67; true")
        ende = time.monotonic() + 10
        while self.traeger(mein) < 1 and time.monotonic() < ende:
            time.sleep(0.05)
        self.assertGreaterEqual(self.traeger(mein), 1)
        self.settle(token=mein)
        self.assertEqual((self.traeger(mein), fremd.poll()), (0, None))

    def test_stumme_sandbox_gilt_nie_als_beendet(self):
        env = Entfernt()
        self.m._remotes["c" * 32] = [env]
        fertig = threading.Event()

        def warten():
            self.settle(token="c" * 32)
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
                    gesehen += self.m.mark(env) + self.m.mark(env)
                    self.assertEqual([f"{k}={v}" for k, v in self.m.local_mark().items()], gesehen[-1:])
                    self.assertEqual(list(self.m._remotes.values()), [[env]])
                    raise KeyError
                self.assertEqual((self.m.mark(env), self.m.local_mark(), self.m._remotes), ([], {}, {}))
        self.assertEqual((len(gesehen), len(set(gesehen))), (4, 2))
        self.assertTrue(all(len(x) == 42 and x.startswith("NUORB_RUN=") for x in gesehen), gesehen)


if __name__ == "__main__":
    unittest.main()
