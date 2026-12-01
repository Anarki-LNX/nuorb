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
Grenze: Ein Prozess, der seine Umgebung ganz leert (env -i), und Prozesse aus execute_code tragen sie nicht."""
import contextvars
import logging
import os
import re
import secrets
import signal
import threading
import time
from contextlib import contextmanager, suppress

logger = logging.getLogger("gateway.run")
MARK = "NUORB_RUN"
_TOKEN: contextvars.ContextVar = contextvars.ContextVar("nuorb_run_token", default=None)
_lock = threading.Lock()
_remotes: dict[str, list] = {}       # Kennung eines laufenden Laufs → ssh-Umgebungen, in denen er Befehle startete


def mark(env) -> list[str]:
    """Vorsatz für einen Befehl über ssh (NUORB_RUN=…), außerhalb eines Laufs leer. Merkt sich die Umgebung."""
    token = _TOKEN.get()
    if token is None:
        return []
    with _lock:
        envs = _remotes.get(token)
        if envs is not None and not any(env is e for e in envs):
            envs.append(env)
    return [f"{MARK}={token}"]


def local_mark() -> dict[str, str]:
    """Die Kennung als Umgebung für einen Befehl im Container, außerhalb eines Laufs leer."""
    token = _TOKEN.get()
    return {} if token is None else {MARK: token}


def kill_local(token: str) -> int:
    """Wie viele Prozesse mit dieser Kennung im Container noch lebten (und jetzt SIGKILL bekamen)."""
    n, want = 0, f"{MARK}={token}".encode()
    for name in os.listdir("/proc"):
        if not name.isdigit() or int(name) == os.getpid():
            continue
        try:
            with open(f"/proc/{name}/environ", "rb") as f:
                if want not in f.read().split(b"\0"):
                    continue
            os.kill(int(name), signal.SIGKILL)
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue     # schon beendet oder Prozess eines anderen Benutzers
        n += 1
    return n


# Beendet alle Prozesse mit genau dieser Kennung und nennt ihre Zahl. Der Befehl selbst trägt sie nicht. Zombies haben
# keine Umgebung mehr und zählen nicht.
_KILL = ("n=0; for d in /proc/[0-9]*; do if tr '\\0' '\\n' < \"$d/environ\" 2>/dev/null | grep -qx '" + MARK + "=%s'; "
         "then kill -9 \"${d#/proc/}\" 2>/dev/null; n=$((n+1)); fi; done; echo \"nuorb-run-stop:$n\"")


def kill_remote(token: str) -> int:
    """Wie viele Prozesse des Laufs in den ssh-Umgebungen noch lebten (und jetzt SIGKILL bekamen). Wirft, wenn unklar."""
    with _lock:
        envs = list(_remotes.get(token, ()))
    total = 0
    for env in envs:
        r = env._run_ssh(_KILL % token, timeout=20)
        m = re.search(r"^nuorb-run-stop:(\d+)$", r.stdout or "", re.M)
        if r.returncode != 0 or m is None:
            raise RuntimeError("sandbox did not answer")
        total += int(m[1])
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
    while True:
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
            remote = kill_remote(token)   # auch schon vorher: ein Werkzeug-Thread kann auf so einen Prozess warten
            if not threads and not children:
                if task_id:
                    process_registry.kill_started_since(task_id, baseline, source="nuorb_run_stop")
                    left = [s.id for s in process_registry.running_owned_by(task_id) if s.id not in baseline]
                remote = remote or kill_remote(token)
            if token and (not (threads or children) or time.monotonic() - start > 5):   # Hermes beendet zuerst selbst
                local = kill_local(token)
            # In der Sandbox zweimal nacheinander nichts: Ein gerade abgeschickter Befehl kann dort verzögert starten
            clean = clean + 1 if not (threads or children or left or remote or local) else 0
            with _lock:
                need = 2 if _remotes.get(token) else 1
            if clean >= need:
                return
            what = f"{threads} tool thread(s), {children} subagent(s), processes {left}, {local} marked, {remote} in the sandbox"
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
