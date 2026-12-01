"""NuOrb-Server: Ende eines gestoppten Laufs (Befund B2). Liegt im Image als /opt/hermes/tools/nuorb_run_stop.py, die
Aufrufe setzt der Patch hermes_run_stop.py ein. Läuft im Hermes-Prozess, auf dem Thread des Laufs.

Ein gestoppter Lauf endet erst, wenn nichts mehr läuft, was zu ihm gehört: Werkzeug-Threads (Hermes wartet auf ein
laufendes Werkzeug sonst nur etwa 3 Sekunden), Unteragenten und Prozesse. Ein Zeitlimit gibt es absichtlich nicht, und
ein Fehler gilt nie als „beendet“: Solange etwas läuft oder der Stand unklar ist, meldet Hermes den Lauf nicht als
abgebrochen. Was ohne Stopp endet, ändert sich nicht.

Hermes' Prozessverwaltung allein reicht nicht: In der Coding-Sandbox (ssh) endet beim Stopp nur der ssh-Client, bei
Hintergrundprozessen nur die äußere Shell. Im Container kennt sie keinen Prozess, den ein Befehl mit setsid abkoppelt.
Darum trägt jeder Befehl des Werkzeugs terminal eine zufällige Kennung seines Laufs in der Umgebung (NUORB_RUN), die alle
Kinder erben. Beendet wird genau, was die Kennung dieses Laufs trägt, also nie ein anderer Lauf.

Eine leere Prozessabfrage allein beweist nichts: Ein Prozess kann währenddessen ein Kind abspalten und selbst enden.
sweep() meldet „nichts mehr da“ deshalb nur nach einem Durchgang, in dem nachweislich kein Prozess entstanden ist und
jeder Prozess der Liste geprüft wurde. Gelingt das nicht, ist der Stand unklar und der Lauf nicht beendet. In der
Sandbox kann ein schon abgeschickter Befehl verspätet starten. Dort liegt vor der Suche eine Stopp-Marke. Jeder Befehl
sucht sie erst, wenn er die Kennung schon trägt: Er wird also gefunden oder startet gar nicht erst.
Grenzen: Ein Prozess, der seine Umgebung leert oder überschreibt (env -i, Dienste, die ihren Titel dort ablegen), vom
Kernel vor Einblick geschützte Prozesse (z. B. ssh-agent) und Prozesse aus execute_code sind nicht erkennbar. Starten im
selben Container ohne Pause fremde Prozesse oder Threads, bleibt der Stand unklar, bis es ruhiger wird. Braucht Linux 5.1."""
import contextvars
import inspect
import logging
import os
import re
import secrets
import shlex
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager, suppress

logger = logging.getLogger("gateway.run")
MARK = "NUORB_RUN"
_TOKEN: contextvars.ContextVar = contextvars.ContextVar("nuorb_run_token", default=None)
_lock = threading.Lock()
_remotes: dict[str, list] = {}       # Kennung eines laufenden Laufs → ssh-Umgebungen, in denen er Befehle startete
STONE = "/tmp/.nuorb-stop-"          # in der Sandbox: Stopp-Marke eines Laufs (leere Datei, dahinter seine Kennung)  # noqa: S108
# Steht vor jedem Befehl über ssh, der die Kennung schon in der Umgebung hat. exec: keine zusätzliche Shell bleibt.
_GATE = f'[ -e "{STONE}${MARK}" ] && exit 130; exec "$@"'


def mark(env) -> list[str]:
    """Vorsatz für einen Befehl über ssh (NUORB_RUN=…), außerhalb eines Laufs leer. Merkt sich die Umgebung."""
    token = _TOKEN.get()
    if token is None:
        return []
    with _lock:
        envs = _remotes.get(token)
        if envs is not None and not any(env is e for e in envs):
            envs.append(env)
    return [f"{MARK}={token}", "sh", "-c", shlex.quote(_GATE), "sh"]


def local_mark() -> dict[str, str]:
    """Die Kennung als Umgebung für einen Befehl im Container, außerhalb eines Laufs leer."""
    token = _TOKEN.get()
    return {} if token is None else {MARK: token}


def sweep(want: str, limit: float = 2.0) -> tuple[int, bool]:
    """Beendet alle Prozesse mit genau diesem Eintrag in der Umgebung. Ergebnis: (Zahl der Funde, bewiesen nichts mehr da).
    Der Quelltext läuft auch als eigener Prozess und in der Sandbox: nur os, signal, threading und time, sonst nichts von außerhalb.

    Beweis für „nichts mehr da“, alles im selben Durchgang:
    1. Vor und nach der Suche startet ein eigener Thread. Linux vergibt die Nummern für Prozesse und Threads fortlaufend.
       Folgt die zweite direkt auf die erste, ist dazwischen nichts entstanden. Lebt noch ein Träger, gab es ihn oder den
       Prozess, der ihn gerade abspaltet, also schon in der Liste.
    2. Jeder Prozess der Liste wurde geprüft. Ist einer inzwischen verschwunden oder gerade beendet, zählt der Durchgang
       nicht, denn er kann sein Kind noch übergeben haben. Schon im Durchgang davor beendete (Zombies) zählen nicht.
    3. Keiner trägt den Eintrag, und keiner wechselt gerade sein Programm (dann ist die Umgebung kurz leer).
    Geprüft und beendet wird über den offenen Ordner /proc/<pid>, nie über die Nummer. Wird sie neu vergeben, kann es
    darum keinen fremden Prozess treffen."""
    mark, me = want.encode(), str(os.getpid())
    if os.readlink("/proc/self") != me:
        raise RuntimeError("/proc belongs to another PID namespace")

    def next_id() -> int:
        out: list[int] = []
        try:
            t = threading.Thread(target=lambda: out.append(threading.get_native_id()))
            t.start()
            t.join()
        except RuntimeError:   # kein Thread mehr möglich: suchen und beenden geht, beweisen nicht
            return 0
        return out[0]

    def read(fd: int, name: str) -> bytes:
        with open(name, "rb", buffering=0, opener=lambda p, flags: os.open(p, flags, dir_fd=fd)) as f:
            return f.read()

    def look(fd: int, path: str = "") -> str:
        """hit, clear (trägt den Eintrag nicht), unsure, oder die Startzeit eines schon beendeten Prozesses."""
        env, denied = b"", False
        try:
            env = read(fd, path + "environ")
            if mark in env.split(b"\0"):
                return "hit"
        except PermissionError:   # anderer Benutzer, geschützt oder schon beendet
            denied = True
        except ProcessLookupError:   # auch beim Zombie. Ist der Prozess ganz weg, scheitert gleich stat
            pass
        # Erst danach: Felder ab Nummer 3. 20 Threads, 22 Startzeit, 23 Speicher (0: beendet), 50 und 51 Umgebung
        stat = read(fd, path + "stat").rsplit(b")", 1)[1].split()
        if int(stat[20]):
            size = int(stat[48]) - int(stat[47])
            return "clear" if denied or (int(stat[48]) and len(env) == size) else "unsure"
        if not path and int(stat[17]) > 1:   # nur der erste Thread ist beendet, die anderen laufen weiter
            tids = os.open("task", os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
            try:
                names = os.listdir(tids)
            finally:
                os.close(tids)
            found = {look(fd, f"task/{tid}/") for tid in names}
            return next((x for x in ("hit", "unsure", "clear") if x in found), "unsure")
        return stat[19].decode()

    total, gone, pause, end = 0, set(), 0.002, time.monotonic() + limit
    while True:
        hits, sure, dead = 0, True, set()
        first = next_id()
        names = [x for x in os.listdir("/proc") if x.isdigit() and x != me]
        # Neueste zuerst: trifft auch Prozesse, die nur kurz leben. Die Nummern fangen irgendwann wieder vorn an, darum
        # rückwärts ab der eben vergebenen (plus etwas für inzwischen entstandene), nicht ab der höchsten
        names.sort(key=lambda x: (first + 1000 - int(x)) % 2**22)
        for name in names:
            try:
                fd = os.open("/proc/" + name, os.O_RDONLY | os.O_DIRECTORY)
            except OSError:
                sure = False
                continue
            try:
                state = look(fd)
                if state == "hit":
                    hits += 1
                    try:
                        signal.pidfd_send_signal(fd, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        pass   # zählt trotzdem als Fund: erst ein Durchgang ohne ihn ist ein Beweis
                elif state == "unsure":
                    sure = False
                elif state != "clear":
                    dead.add((name, state))
                    sure = sure and (name, state) in gone
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                sure = False
            finally:
                os.close(fd)
        last = next_id()
        total += hits
        if sure and not hits and first and last == first + 1:
            return total, True
        if time.monotonic() >= end:
            return total, False
        gone = dead
        time.sleep(pause)
        pause = min(pause * 1.5, 0.05)


_IMPORTS = "import os, signal, sys, threading, time\n"


def _own_process(want: str) -> tuple[int, bool]:
    """sweep() in einem eigenen Prozess mit denselben Rechten. Im Gateway selbst bremsen andere Threads die Suche so, dass
    sie Prozesse, die nur kurz leben, nie trifft. Startet er nicht (z. B. Prozessgrenze), läuft sie hier."""
    code = _IMPORTS + inspect.getsource(sweep) + "\nn, sure = sweep(sys.argv[1])\nprint(n, int(sure))\n"
    env = {k: v for k, v in os.environ.items() if k != MARK}
    try:
        r = subprocess.run([sys.executable, "-I", "-S", "-c", code, want], env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=20)
    except OSError:
        return sweep(want)
    m = re.fullmatch(r"(\d+) ([01])\n", r.stdout)
    if r.returncode != 0 or m is None:
        raise RuntimeError("process check failed: " + (r.stderr.strip().splitlines() or ["no answer"])[-1][:200])
    return int(m[1]), m[2] == "1"


def kill_local(token: str) -> int:
    """Wie viele Prozesse mit dieser Kennung im Container noch lebten (und jetzt SIGKILL bekamen). 0 heißt bewiesen
    keiner mehr. Wirft, wenn unklar."""
    n, sure = _own_process(f"{MARK}={token}")
    if not n and not sure:
        raise RuntimeError("processes in the container keep changing")
    return n


# Läuft in der Sandbox hinter dem Quelltext von sweep(): erst die Stopp-Marke, dann die Suche. Ohne Marke gilt der Stand
# als unklar, beendet wird trotzdem. Eigene Marken, die älter als ein Tag sind, werden entfernt.
_REMOTE = f"""
token, marked = sys.argv[1], False
try:
    os.close(os.open("{STONE}" + token, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600))
    marked = True
    for e in os.scandir(os.path.dirname("{STONE}")):
        if e.path.startswith("{STONE}") and e.name[-32:] != token:
            st = e.stat(follow_symlinks=False)
            if st.st_uid == os.getuid() and time.time() - st.st_mtime > 86400:
                os.unlink(e.path)
except OSError:
    pass
n, sure = sweep("{MARK}=" + token)
print(f"nuorb-run-stop:{{n}}:{{int(sure and marked)}}")
"""


def kill_remote(token: str) -> int:
    """Wie viele Prozesse des Laufs in den ssh-Umgebungen noch lebten (und jetzt SIGKILL bekamen). 0 heißt bewiesen
    keiner mehr. Wirft, wenn unklar, aber erst nachdem jede Umgebung an der Reihe war."""
    with _lock:
        envs = list(_remotes.get(token, ()))
    total, problem = 0, None
    cmd = shlex.join(["python3", "-I", "-S", "-c", _IMPORTS + inspect.getsource(sweep) + _REMOTE, token]) if envs else ""
    for env in envs:
        try:
            r = env._run_ssh(cmd, timeout=20)
            m = re.search(r"^nuorb-run-stop:(\d+):([01])$", r.stdout or "", re.M)
            if r.returncode != 0 or m is None:
                raise RuntimeError("sandbox did not answer")
            total += int(m[1])
            if m[2] == "0" and m[1] == "0":
                raise RuntimeError("processes in the sandbox keep changing, or its stop marker cannot be written")
        except Exception as exc:   # auch eine Zeitüberschreitung: die anderen Umgebungen trotzdem prüfen
            problem = exc
    if problem is not None:
        raise problem
    return total


@contextmanager
def run(ctx, owner):
    """Umschließt einen Lauf (TurnRunner.run_sync): Kennung vergeben, am Ende einen Stopp zu Ende bringen."""
    token = secrets.token_hex(16)
    with _lock:
        _remotes[token] = []
    reset = _TOKEN.set(token)
    try:
        try:
            yield
        finally:
            settle(ctx, owner, token)
    finally:
        with suppress(ValueError):
            _TOKEN.reset(reset)
        with _lock:
            _remotes.pop(token, None)


def settle(ctx, owner, token: str = "", pause: float = 0.2) -> None:
    """Kehrt bei einem Stopp dieses Laufs erst zurück, wenn nichts mehr läuft. Sonst sofort."""
    from agent.interrupt_compat import request_hard_interrupt
    from tools.process_registry import process_registry
    if owner is None:
        return
    authority, session_id, generation = owner
    if authority.delivered_stops.get(session_id) != generation:
        return   # nicht gestoppt, oder der Stopp galt einem anderen Lauf
    task_id, baseline = ctx.process_task_id, ctx.process_baseline
    agents = [a for a in (ctx.agent_holder or [None])[:1] if a is not None]
    start = noted = time.monotonic()
    clean = 0
    problems: list[str] = []

    def attempt(action, *args, **kw) -> int:   # ein Fehler hält die anderen Schritte nicht auf, gilt aber nie als beendet
        try:
            return action(*args, **kw) or 0
        except Exception as exc:
            problems.append(f"{type(exc).__name__}: {exc}")
            return 0

    while True:
        problems.clear()
        try:
            threads = children = remote = local = 0
            left: list = []
            for agent in agents:   # wächst beim Durchgehen: auch Unteragenten von Unteragenten
                with agent._active_children_lock:
                    active = list(agent._active_children)
                children += len(active)
                for child in active:
                    if not any(child is a for a in agents):
                        agents.append(child)
                        request_hard_interrupt(child, "Run stopped")
                with agent._tool_worker_threads_lock:
                    threads += len(agent._tool_worker_threads)
            remote = attempt(kill_remote, token)   # auch schon vorher: ein Werkzeug-Thread kann auf so einen Prozess warten
            if not threads and not children:
                if task_id:
                    attempt(process_registry.kill_started_since, task_id, baseline, source="nuorb_run_stop")
                    left = [s.id for s in process_registry.running_owned_by(task_id) if s.id not in baseline]
                remote = remote or attempt(kill_remote, token)
            if token and (not (threads or children) or time.monotonic() - start > 5):   # Hermes beendet zuerst selbst
                local = attempt(kill_local, token)
            # In der Sandbox zusätzlich zweimal nacheinander. Der Beweis ist schon der einzelne Durchgang von sweep()
            clean = clean + 1 if not (threads or children or left or remote or local or problems) else 0
            with _lock:
                need = 2 if _remotes.get(token) else 1
            if clean >= need:
                return
            what = f"{threads} tool thread(s), {children} subagent(s), processes {left}, {local} marked, {remote} in the sandbox"
            if problems:
                what += f", state unknown ({'; '.join(dict.fromkeys(problems))})"
        except Exception as exc:   # unklar heißt: noch nicht beendet
            clean, what = 0, f"state unknown ({type(exc).__name__}: {exc})"
        now = time.monotonic()
        if now - noted >= 10:
            noted = now
            logger.warning("NuOrb: run of session %s was stopped %.0f s ago, still waiting for: %s",
                           session_id, now - start, what)
            for agent in agents[:1]:   # sonst gäbe die Inaktivitätsgrenze den Lauf auf, obwohl noch etwas läuft
                with suppress(Exception):
                    agent._touch_activity("waiting for stopped work to end")
        time.sleep(pause)
