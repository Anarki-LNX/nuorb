#!/usr/bin/env python3
"""NuOrb-Server (Docker): Runner und API der persistenten Aufgaben (PK5, Datenmodell in nuorb_tasks.py).

Genau EIN Runner, im Panel-Prozess (nuorb-admin): Hintergrund-Thread, gesichert durch einen exklusiven, nicht
blockierenden flock auf `tasks/runner.lock`. Wer den Lock nicht bekommt (zweiter Prozess, zweiter Runner), läuft nur
lesend: Befehle landen im Speicher, Runs startet und stoppt nur der Besitzer. Beim Start: recover() (aktive Aufgaben
→ interrupted) und reconcile() für jeden Run, der noch als aktiv gilt.

Der Runner startet wartende Aufgaben (queued, älteste zuerst, höchstens max_parallel gleichzeitig), liest je Run den
Ereignisstrom von Hermes in einem eigenen Thread (Neuverbinden ab der letzten seq), prüft Zeitbudgets (tick) und
stoppt jeden Run, dessen Aufgabe nicht mehr aktiv ist (pausiert, abgebrochen, unterbrochen, auch wenn ein anderer
Prozess den Befehl gab). Hermes-Zugang wie das übrige Panel: HERMES_URL und API_SERVER_KEY aus Hermes' .env
(adm.env_value, im Image über den Hermes-Dateidienst gelesen), Schlüssel bei jedem Aufruf frisch.

Routen (noch keine Panel-Seite, die kommt mit dem Coding-Bereich):
  Admin (Sitzung, CSRF über X-NuOrb wie alle Panel-Routen):
    GET  /api/tasks                       Liste (gesperrte mit Grund)
    POST /api/tasks                       anlegen {title, prompt, kind?, project?, budget?, key?}; kind: coding (mit
                                          Projekt) oder general (ohne), Vorgabe siehe TasksService._check_target
    GET  /api/tasks/{id}                  Details mit Ereignissen (?limit=)
    POST /api/tasks/{id}/cancel|pause     {key?}
        cancel mit aktivem Run: erst paused mit „cancelling“: true (nicht fortsetzbar, offene Freigaben ungültig),
        cancelled erst mit dem Ende des Runs. Ist das Ende nicht bestätigt, failed mit Grund cancel_unknown.
    POST /api/tasks/{id}/resume           {key?, acknowledge_unknown?}
    POST /api/tasks/{id}/approval         {choice: once|deny, key?}
    POST /api/tasks/{id}/answer           {answer, request_id, execution_generation?, key?}
    POST /api/tasks/{id}/continue         {prompt, title?, budget?, acknowledge_unknown?, key?}  dieselbe Sitzung
    GET  /api/tasks/feed                  Ereignisstrom (?cursor=&limit=&wait=&titles=), nuorb_task_feed
    GET  /api/tasks/{id}/report|preview   Abschlussbericht, Vorschau der offenen Freigabe
    POST /api/tasks/{id}/quarantine       {confirm: true}  nur Admin, nur gesperrte Aufgaben, nie löschen
  Oberfläche/App (nur über nuorb-ui weitergereicht, Loopback + volles internes Token, Kopf X-NuOrb-Device mit der
  Geräte-ID des gekoppelten Geräts): dieselben unter /internal/tasks…, ohne Quarantäne.
Jeder Befehl hält seine Quelle fest (`admin` bzw. `device:<id>`); ohne Schlüssel des Clients erzeugt der Server einen.
"""
from __future__ import annotations

import asyncio
import builtins
import contextlib
import errno
import fcntl
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

from fastapi import Request

import nuorb_devices
import nuorb_task_feed as nf
import nuorb_task_preview as np
import nuorb_task_redact as rd
import nuorb_task_report as nr
import nuorb_tasks as nt

DEVICE_RE = re.compile(r"d_[0-9a-f]{6,32}")
ACTIONS = ("cancel", "pause", "resume", "approval", "quarantine", "steer", "answer", "fork", "continue", "archive",
           "unarchive")
EXTRA_ACTIONS = ("steer", "answer", "fork", "continue", "archive", "unarchive")
DEFAULT_RETENTION_DAYS = 90   # nur Hinweis „Frist abgelaufen“, gelöscht wird nie automatisch


class ApprovalUnbound(nt.TaskError):
    """PK7: „once“ lässt sich keinem ausstehenden NuOrb-Aufruf eindeutig zuordnen: keine Freigabe (409)."""
    code = "approval_unbound"


class ArgsTooLarge(ApprovalUnbound):
    """Der Policy-Dienst hält die vollen Argumente nicht vor: keine Vorschau, keine Freigabe."""


class ProjectRequired(nt.TaskError):
    """Coding-Aufgabe ohne Projekt (400, T10). Sie wird nicht angelegt und läuft nie über das Sprach-Gateway."""
    code = "project_required"


class TooMany(nt.TaskError):
    """Obergrenze offener Aufgaben oder Rate-Limit beim Anlegen (429)."""
    code = "too_many_tasks"


class RateLimited(TooMany):
    code = "rate_limited"


# Review P3: Grenzen je Quelle (tasks.json "limits", Vorschlag, der Betreiber legt fest)
DEFAULT_LIMITS = {"open_admin": 50, "open_device": 5, "create_per_hour_device": 10, "create_per_hour_admin": 0}


class NotAccepted(nt.TaskError):
    """Hermes hat Zusatzanweisung oder Antwort nicht angenommen (409)."""
    code = "not_accepted"


class OutcomeUnknown(nt.TaskError):
    """An Hermes gesendet, Ausgang unklar (504). Nicht mit neuem Schlüssel wiederholen, erst den Stand ansehen."""
    code = "outcome_unknown"


HTTP_STATUS = (
    (OutcomeUnknown, 504),
    (ApprovalUnbound, 409), (nt.TaskNotFound, 404), (nt.TaskLocked, 423), (nt.IdempotencyConflict, 409), (nt.InvalidTransition, 409),
    (nt.ApprovalMismatch, 409),
    (nt.NeedsDecision, 409), (nt.BudgetExceeded, 409), (nt.LogFull, 507), (TooMany, 429), (NotAccepted, 409),
    (nt.Corrupt, 409), (nt.TaskError, 400),
)


class NotOwner(nt.TaskError):
    code = "runner_not_here"


def log(msg: str) -> None:
    print(f"[nuorb-tasks] {msg}", flush=True)


# ------------------------------------------------------------------ Runner
# Gilt ein gestoppter Run weiter als aktiv: nach so vielen Sekunden bei Hermes nachfragen und notfalls erneut stoppen
STOP_RETRY_S = 15.0
CODING_NOT_SET = "Coding-Gateway nicht eingerichtet"
KINDS = ("coding", "general")
NO_PROJECT = ("Coding-Aufgabe ohne Projekt: Sie startet nicht. Wähle zuerst ein Projekt und lege die Aufgabe "
              "dort an.")
NO_RIGHT = "Das Gerät, das diese Aufgabe angelegt hat, darf keine Coding-Aufgaben starten (Geräterecht „coding“)"
CODING_BLOCKED = "/run/nuorb/coding-blocked"   # Grund vom s6-Dienst nuorb-coding-gw (z. B. kein Proxy-Token)


def coding_block_reason(path: str = CODING_BLOCKED) -> str | None:
    """Warum das Coding-Gateway nicht startet (Marke, root schreibt), gekürzt. None ohne Marke."""
    try:
        with open(path, "rb") as f:
            raw = f.read(600)
    except OSError:
        return None
    text = " ".join(raw.decode("utf-8", "replace").split())
    return text[:300] or "Coding-Gateway startet nicht"
SANDBOX_ROOT = "/workspace"          # Arbeitsvolume in der Sandbox (docker/sandbox, coding-sandbox.md)
_REL = re.compile(r"[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*")


class TaskRunner:
    """Weg je Aufgabe (nuorb_tasks.needs_coding): nur ausdrücklich allgemeine Aufgaben ohne Projekt laufen über das
    Sprach-Gateway (transport). Alle anderen brauchen ein Projekt vom Typ sandbox und laufen nur über das Coding-Gateway (coding_transport) mit Arbeitsordner /workspace/<projekt-pfad>. Fehlt das Coding-Gateway (oder sein
    Schlüssel), bleibt die Aufgabe queued mit Grund „Coding-Gateway nicht eingerichtet“. local und remote werden noch
    nicht ausgeführt (ebenfalls queued mit Grund)."""

    def __init__(self, store: nt.TaskStore, transport: nt.RunsTransport, *, interval: float = 2.0,
                 max_parallel: int = 1, local_provider: bool = True,
                 coding_transport: nt.RunsTransport | None = None, coding_ready: Callable[[], bool] | None = None,
                 project_get: Callable[[str], dict] | None = None,
                 coding_blocked: Callable[[], str | None] | None = None, loop_limits: dict | None = None,
                 may_code: Callable[[str | None], bool] | None = None):
        self.store = store
        self.coding_ready = coding_ready or (lambda: coding_transport is not None)
        self.coding_blocked = coding_blocked or coding_block_reason
        self.may_code = may_code or (lambda source: True)   # ohne Prüfer (Tests): jede Quelle. Das Panel setzt ihn immer
        self.project_get = project_get
        self.adapter = nt.HermesRunsAdapter(store, transport, local_provider=local_provider, loop_limits=loop_limits,
                                            transports={"coding": coding_transport} if coding_transport else None)
        self.interval, self.max_parallel = interval, max(1, int(max_parallel))
        self.owner = False
        self._lock_fd: int | None = None
        self._wake = threading.Event()
        self._halt = threading.Event()
        self._thread: threading.Thread | None = None
        self._pumps: dict[str, threading.Thread] = {}
        self._stopped: dict[str, float] = {}  # Run, für den schon ein Stopp geschickt wurde → nächste Prüfung
        self._mu = threading.Lock()

    # ---------------- Lock
    def acquire(self) -> bool:
        """Exklusiver, nicht blockierender flock auf tasks/runner.lock (ohne Symlink-Folgen). True = dieser Runner."""
        if self.owner:
            return True
        rfd = self.store._root_fd()
        try:
            fd = os.open("runner.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=rfd)
        finally:
            os.close(rfd)
        try:
            self.store._check_file(os.fstat(fd), "runner.lock")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                return False
            raise
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode())
        self._lock_fd, self.owner = fd, True
        return True

    def release(self) -> None:
        if self._lock_fd is not None:
            with contextlib.suppress(OSError):
                fcntl.flock(self._lock_fd, fcntl.LOCK_UN)
            os.close(self._lock_fd)
        self._lock_fd, self.owner = None, False

    # ---------------- Start, Stop
    def start(self, *, thread: bool = True) -> bool:
        if not self.acquire():
            log("anderer Runner hält tasks/runner.lock: dieser Prozess liest nur")
            return False
        with self.store.acting_as("runner"):
            for tid, res in self.store.recover().items():
                log(f"Wiederanlauf {tid}: {res}")
            for t in self._tasks():
                if t.get("run_active"):
                    with contextlib.suppress(nt.TaskError, OSError):
                        self.adapter.reconcile(t["id"])
        if thread:
            self._thread = threading.Thread(target=self._loop, name="nuorb-tasks-runner", daemon=True)
            self._thread.start()
        return True

    def shutdown(self, timeout: float = 5.0) -> None:
        self._halt.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout)
        for th in list(self._pumps.values()):
            th.join(timeout)
        self.release()

    def wake(self) -> None:
        self._wake.set()

    def _loop(self) -> None:
        while not self._halt.is_set():
            try:
                self.step()
            except Exception as exc:   # der Runner darf nicht sterben; jede Aufgabe ist einzeln abgesichert
                log(f"Runner-Durchlauf fehlgeschlagen: {type(exc).__name__}: {exc}")
            self._wake.wait(self.interval)
            self._wake.clear()

    # ---------------- ein Durchlauf (auch direkt testbar)
    def _tasks(self) -> list[dict]:
        out = []
        for e in self.store.list():
            if e.get("locked"):
                continue
            with contextlib.suppress(nt.TaskError, OSError):
                out.append(self.store.get(e["id"]))
        return out

    def step(self) -> None:
        if not self.owner:
            return
        tasks = self._tasks()
        with self.store.acting_as("runner"):
            for t in tasks:
                tid, st = t["id"], t["state"]
                try:
                    if t["run_active"] and t.get("run_id") and st not in nt.ACTIVE:
                        due, now = self._stopped.get(t["run_id"]), time.monotonic()
                        if due is None or now >= due:   # pausiert/abgebrochen (auch aus anderem Prozess)
                            self._stopped[t["run_id"]] = now + STOP_RETRY_S
                            if due is None:
                                self.adapter._stop_run(t)
                            else:                       # immer noch aktiv: nachfragen, notfalls erneut stoppen
                                self.adapter.check_stopped(tid)
                        self._pump(tid)                        # Ende des Runs noch abholen
                    elif st in nt.ACTIVE:
                        task, stop = self.store.tick(tid)
                        if stop:
                            self.adapter._stop_run(task)
                        if task["run_active"] and task.get("run_id"):
                            self._pump(tid)
                except (nt.TaskError, OSError) as exc:
                    log(f"{tid}: {type(exc).__name__}: {exc}")
            # Grenze zählt Runs, die bei Hermes laufen (nicht nur offene Ströme)
            busy = sum(1 for t in tasks if t["run_active"] and t["state"] in nt.ACTIVE)
            for t in sorted((t for t in tasks if t["state"] == nt.QUEUED), key=lambda x: x["created_at"]):
                if busy >= self.max_parallel:
                    break
                route, workdir, blocked = self.plan(t)
                if blocked:
                    with contextlib.suppress(nt.TaskError, OSError):
                        self.store.set_blocked(t["id"], blocked)
                    continue
                busy += 1
                try:
                    res = self.adapter.start(t["id"], route=route, workdir=workdir)
                except nt.SessionNotUsable as exc:
                    busy -= 1
                    with contextlib.suppress(nt.TaskError, OSError):
                        self.store.set_blocked(t["id"], str(exc))
                    continue
                except (nt.TaskError, OSError) as exc:
                    log(f"{t['id']}: Start abgelehnt: {type(exc).__name__}: {exc}")
                    continue
                if res.task.get("run_active") and res.task.get("run_id"):
                    self._pump(t["id"])

    def plan(self, task: dict) -> tuple[str, str | None, str | None]:
        """(Weg, Arbeitsordner, Sperrgrund). Sperrgrund gesetzt: nicht starten, Aufgabe bleibt queued. Eine Folgeaufgabe
        läuft nur über den Weg ihrer Quelle: nur dort gibt es die Hermes-Sitzung, sonst begänne sie still von vorn."""
        route, workdir, blocked = self._plan(task)
        before = (task.get("continued_from") or {}).get("route")
        if not blocked and before and before != route:
            return route, None, "Die Sitzung gehört zu einem anderen Gateway, Weiterführen nicht möglich"
        return route, workdir, blocked

    def _plan(self, task: dict) -> tuple[str, str | None, str | None]:
        if not nt.needs_coding(task):
            return "voice", None, None
        # Ab hier nur noch das Coding-Gateway oder gar kein Start, nie das Sprach-Gateway (T10)
        pid = task.get("project")
        if not pid:
            return "coding", None, NO_PROJECT
        try:   # vor jedem Lauf: Das Recht kann seit dem Anlegen entzogen oder das Gerät entkoppelt worden sein
            if not self.may_code(task.get("created_by")):
                return "coding", None, NO_RIGHT
        except Exception:   # noqa: BLE001  Geräteliste nicht lesbar: nicht starten
            return "coding", None, "Coding-Recht des Geräts gerade nicht prüfbar"
        if self.project_get is None:
            return "coding", None, "Projektliste nicht verfügbar"
        try:
            p = self.project_get(pid)
        except Exception:   # unbekannt, Registry gesperrt: nicht starten (fail closed)
            return "coding", None, "Projekt unbekannt oder nicht lesbar"
        if not isinstance(p, dict) or p.get("archived"):
            return "coding", None, "Projekt archiviert oder unbekannt"
        kind = p.get("kind")
        if kind != "sandbox":
            return "coding", None, f"Projektart {kind} wird noch nicht ausgeführt"
        path = p.get("path")
        if not isinstance(path, str) or not _REL.fullmatch(path) or any(x in (".", "..") for x in path.split("/")):
            return "coding", None, "Projektordner ungültig"
        try:
            ready = bool(self.coding_ready())
        except Exception:
            ready = False
        if not ready or "coding" not in self.adapter.transports:
            return "coding", None, CODING_NOT_SET
        try:
            why = self.coding_blocked()
        except Exception:   # noqa: BLE001
            why = "Zustand des Coding-Gateways nicht lesbar"
        if why:
            return "coding", None, f"Coding-Gateway läuft nicht: {why}"
        return "coding", f"{SANDBOX_ROOT}/{path}", None

    def _pump(self, tid: str) -> None:
        with self._mu:
            th = self._pumps.get(tid)
            if th is not None and th.is_alive():
                return
            th = threading.Thread(target=self._pump_body, args=(tid,), name=f"nuorb-task-{tid}", daemon=True)
            self._pumps[tid] = th
        th.start()

    def _pump_body(self, tid: str) -> None:
        try:
            with self.store.acting_as("runner"):
                self.adapter.pump(tid)
        except Exception as exc:
            log(f"{tid}: Ereignisstrom: {type(exc).__name__}: {exc}")
        finally:
            self._wake.set()

    def join_pumps(self, timeout: float = 5.0) -> None:
        for th in list(self._pumps.values()):
            th.join(timeout)


# ------------------------------------------------------------------ Dienst (ohne Web-Bezug, testbar)
def _alias(body: dict, new: str, old: str) -> Any:
    """Feld unter neuem (App) oder altem Namen. Beide da und verschieden: 400."""
    a, b = body.get(new), body.get(old)
    if new in body and old in body and a != b:
        raise nt.TaskError(f"{new} und {old} widersprechen sich")
    return a if new in body else b


def _key(body: dict) -> str | None:
    """Idempotenzschlüssel: idempotency_key (App, ab M20) oder key (älter)."""
    k = _alias(body, "idempotency_key", "key")
    if k is None:
        return None
    if not isinstance(k, str):
        raise nt.TaskError("idempotency_key muss Text sein")
    return k


class PolicyGrants:
    """Freigaben im Policy-Dienst (PK7) über den Freigabe-Socket, nur als nuorb (nuorb_policy.pending/grant/
    revoke_grant). In Tests durch ein Objekt mit denselben drei Methoden ersetzbar."""

    def pending(self, rule_key: str) -> list[dict]:
        import nuorb_policy
        return nuorb_policy.pending(rule_key=rule_key)

    def grant(self, **kw) -> dict:
        import nuorb_policy
        return nuorb_policy.grant(**kw)

    def revoke(self, grant_id: str) -> bool:
        import nuorb_policy
        return nuorb_policy.revoke_grant(grant_id)


CARD_PREFIX = "plugin_rule:"  # Hermes: pattern_key = plugin_rule:<rule_key> (H:tools/approval.py request_tool_approval)


class TasksService:
    def __init__(self, store: nt.TaskStore, runner: TaskRunner | None, *,
                 audit: Callable[[str, str], None] | None = None,
                 device_known: Callable[[str], bool] | None = None,
                 project_known: Callable[[str], bool] | None = None, policy: Any = None,
                 device_info: Callable[[str], dict | None] | None = None,
                 project_list: Callable[[], builtins.list] | None = None, limits: dict | None = None,
                 clock: Callable[[], float] | None = None, retention_days: int = DEFAULT_RETENTION_DAYS,
                 notify_titles: bool = True, filters: Callable[[], rd.Filter] | None = None):
        self.store, self.runner = store, runner
        self.filters = filters or rd.Factory()     # im Panel mit den geheimen Werten aus Hermes' .env (service)
        self._feed = nf.TaskFeed(store, titles=notify_titles, filters=self.filters)
        # Geräte (Review P2): device_info(id) = Eintrag aus devices.json oder None. Recht „coding“ (Standard aus)
        # erlaubt Freigaben und Projekt-Aufgaben; ohne device_info gilt device_known ohne Rechte.
        self.device_info = device_info or (lambda did: {} if (device_known or (lambda d: False))(did) else None)
        self.project_list = project_list or (lambda: [])
        self.limits = {**DEFAULT_LIMITS, **(limits or {})}
        self.clock = clock or __import__("time").time
        self.retention_days = retention_days
        self.policy = policy or PolicyGrants()
        self.audit = audit or (lambda who, what: None)
        # Ohne Prüfer (Tests): nur die Form der Projekt-ID; im Panel die Projektliste (nuorb_projects, nicht archiviert)
        self.project_known = project_known or (lambda pid: True)

    def _public(self, task: dict, flt: rd.Filter | None = None, source: str = "admin") -> dict:
        """Aufgabe für jede Antwort an Panel und Geräte: gefiltert (nuorb_task_redact), von der Schleifenerkennung nur
        die Markierung mit Grund, nicht die Hash-Liste. Ein Gerät sieht nur Verweise auf eigene Aufgaben."""
        task = self.store.own_links(task, source)
        out = (flt or self.filters()).task({**task, "loop": nt.loop_info(task)}, output_limit=nt.MAX_OUTPUT_TAIL,
                                           running=task["state"] in nt.ACTIVE)
        return {**out, "cancelling": nt.cancelling(task), "budget_not_enforced": list(nt.NOT_ENFORCED)}

    def source_for_device(self, did: Any) -> str:
        if not isinstance(did, str) or not DEVICE_RE.fullmatch(did) or self.device_info(did) is None:
            raise PermissionError("Gerät nicht gekoppelt")
        return f"device:{did}"

    def can_code(self, source: str) -> bool:
        """Admin immer; ein Gerät nur mit Recht „coding“ in devices.json (Panel, Geräte-Seite)."""
        return may_code(source, self.device_info)

    def _check_target(self, source: str, kind: Any, project: Any) -> str:
        """Art einer neuen Aufgabe prüfen (Anlegen, Weiterführen, Abzweigen), bevor etwas gespeichert wird (T10).
        Ohne Angabe gilt „coding“, wenn es ein Projekt gibt oder die Quelle Coding-Aufgaben starten darf. Wer das darf,
        muss eine allgemeine Aufgabe also ausdrücklich mit kind: general anlegen. Ein Gerät ohne dieses Recht kann nur
        allgemeine Aufgaben anlegen."""
        if kind is None:
            kind = "coding" if project is not None or self.can_code(source) else "general"
        if kind not in KINDS:
            raise nt.TaskError("kind: coding oder general")
        if project is not None and (not isinstance(project, str) or not nt.PROJECT_ID.fullmatch(project)):
            raise nt.TaskError("ungültige Projekt-ID")
        if kind == "general":
            if project is not None:
                raise nt.TaskError("Eine allgemeine Aufgabe (kind: general) hat kein Projekt")
            return kind
        if project is None:
            raise ProjectRequired(NO_PROJECT)
        if not self.can_code(source):
            raise PermissionError("Projekt-Aufgaben nur im Admin-Panel oder mit dem Geräterecht „coding“")
        if not self.project_known(project):
            raise nt.TaskNotFound("Projekt unbekannt oder archiviert")
        return kind

    def _own(self, source: str, tid: str) -> dict:
        """Aufgabe für diese Quelle. Ein Gerät sieht nur eigene (created_by); fremde, gesperrte (Besitzer nicht
        prüfbar) und unbekannte sind für Geräte gleich „nicht gefunden“ (kein Existenz-Orakel)."""
        if source == "admin":
            return self.store.get(tid)
        try:
            t = self.store.get(tid)
        except (nt.TaskLocked, nt.TaskNotFound):
            raise nt.TaskNotFound(tid) from None
        if t.get("created_by") != source:
            raise nt.TaskNotFound(tid)
        return t

    def projects_for(self, source: str) -> dict:
        """Projekte für die Oberfläche/App: nur mit Recht „coding“, nur nicht archivierte, nur id, name, kind."""
        if not self.can_code(source):
            return {"projects": [], "coding": False}
        out = []
        for p in self.project_list() or []:
            if isinstance(p, dict) and not p.get("archived") and isinstance(p.get("id"), str):
                out.append({"id": p["id"], "name": p.get("name"), "kind": p.get("kind")})
        return {"projects": out, "coding": True}

    def _limit_check(self, source: str, key: str | None) -> None:
        if key is not None and self.store.key_known(key):
            return   # Wiederholung desselben Anlegens zählt nicht
        kind = "admin" if source == "admin" else "device"
        mine = [t for t in self.store.list() if not t.get("locked") and t.get("created_by") == source]
        open_n = sum(1 for t in mine if t.get("state") not in nt.TERMINAL and not t.get("archived"))
        lim = int(self.limits.get(f"open_{kind}") or 0)
        if lim and open_n >= lim:
            raise TooMany(f"Höchstens {lim} offene Aufgaben je {'Gerät' if kind == 'device' else 'Admin'}")
        rate = int(self.limits.get(f"create_per_hour_{kind}") or 0)
        now = self.clock()
        if rate and sum(1 for t in mine if (t.get("created_at") or 0) > now - 3600) >= rate:
            raise RateLimited(f"Höchstens {rate} neue Aufgaben pro Stunde")

    def list(self, project: str | None = None, source: str = "admin", archived: str = "0") -> dict:
        """Alle Aufgaben, mit project nur die dieses Projekts (gesperrte immer, sie haben kein lesbares Projekt).
        default_budget ist der Budget-Vorschlag für neue Aufgaben (Vorschlag, der Betreiber legt fest)."""
        if project is not None and not nt.PROJECT_ID.fullmatch(project):
            raise nt.TaskError("ungültige Projekt-ID")
        r = self.runner
        tasks = self.store.list()
        if source != "admin":   # Gerät: nur eigene, keine gesperrten (Besitzer nicht prüfbar)
            tasks = [t for t in tasks if not t.get("locked") and t.get("created_by") == source]
            own = {t["id"] for t in tasks}
            tasks = [t if t.get("forked_from") in own else {**t, "forked_from": None} for t in tasks]
        if project is not None:
            tasks = [t for t in tasks if t.get("locked") or t.get("project") == project]
        # Archiv: Standard ausgeblendet (archived=0), nur archivierte (1) oder alle (all). Nach der Aufbewahrungsfrist
        # nur der Hinweis retention_due, gelöscht wird nie automatisch.
        if archived not in ("0", "1", "all"):
            raise nt.TaskError("archived: 0, 1 oder all")
        if archived != "all":
            want = archived == "1"
            tasks = [t for t in tasks if t.get("locked") or bool(t.get("archived")) == want]
        due = self.clock() - self.retention_days * 86400
        for t in tasks:
            if t.get("archived"):
                t["retention_due"] = bool(t.get("archived_at") and t["archived_at"] < due)
        return {"tasks": self.filters().walk(tasks), "states": list(nt.STATES), "labels": nt.LABELS_DE,
                "default_budget": dict(self.store.default_budget), "budget_not_enforced": list(nt.NOT_ENFORCED), "runner": {"here": bool(r and r.owner)},
                "retention_days": self.retention_days}

    def detail(self, tid: str, limit: int = 200, source: str = "admin") -> dict:
        """Details mit Ereignissen für GET /api/tasks/{id} und /internal/tasks/{id}: immer gefiltert."""
        raw = self._own(source, tid)
        flt = self.filters()
        task = self._public(raw, flt, source)
        task["label"] = nt.label_de(raw)
        events = flt.events(self._own_events(raw, self.store.events(tid, limit), source), raw.get("actions") or {})
        return {"task": task, "events": events, "filtered": rd.filtered([task, events])}

    def _own_events(self, task: dict, events: builtins.list[dict], source: str) -> builtins.list[dict]:
        """Für ein Gerät ohne Ereignisse, die auf Aufgaben anderer zeigen (siehe own_links)."""
        if source == "admin":
            return events
        seen = self.store.own_links(task, source)
        own = {*seen["forks"], *(seen.get("continued_by") or []), (seen.get("forked_from") or {}).get("task"),
               (seen.get("continued_from") or {}).get("task")}
        hidden = len(seen["forks"]) != len(task.get("forks") or [])
        return [e for e in events if not (e["type"] in nt.LINKS and e["data"].get("task") not in own)
                and not (hidden and e["type"] == "note" and e["data"].get("text") == nt.FORK_NOTE)]

    def detail_raw(self, tid: str, limit: int = 200) -> dict:
        """INTERN UND UNGEFILTERT, mit allen gespeicherten Zugangsdaten. Nur für die Coding-Ansicht des Panels
        (POST /api/code/tasks/{tid}, nuorb_code_view): Sie schwärzt selbst und zeigt ein Original erst nach einem
        Klick, der vorher im Audit-Protokoll steht. Ohne Quelle, damit kein Aufruf eines Geräts hier landen kann. Keine
        Route dieses Moduls benutzt das, dafür gibt es detail."""
        return {"task": self.store.get(tid), "events": self.store.events(tid, limit)}

    def feed(self, source: str, cursor: str | None, limit: int, titles: bool) -> dict:
        """Neue Ereignisse nach dem Zeiger (nuorb_task_feed). Ein Gerät bekommt nur eigene Aufgaben; seine Kopplung wird
        bei jedem Aufruf neu geprüft, auch während eines wartenden Abrufs."""
        if source != "admin":
            self.source_for_device(source.split(":", 1)[-1])
        return self._feed.read(source, cursor, limit, titles)

    def feed_revision(self) -> int:
        return self.store.revision

    def _request_budget(self, budget: Any, key: str | None, base: dict | None = None) -> dict | None:
        """Budget aus einer Anfrage. Ein kleineres max_steps als MIN_STEPS wird abgelehnt, weil es nicht wirkt
        (nt.NOT_ENFORCED). Ausgenommen: der unveränderte Wert der weitergeführten Aufgabe und eine Wiederholung."""
        if budget is None:
            return None
        if not isinstance(budget, dict):
            raise nt.TaskError("budget muss ein Objekt sein")
        steps = budget.get("max_steps")
        if isinstance(steps, (int, float)) and steps < nt.MIN_STEPS and steps != (base or {}).get("max_steps") \
                and not self.store.key_known(key):
            raise nt.TaskError(f"max_steps unter {nt.MIN_STEPS} geht nicht: Modellrunden lassen sich nur je Lauf "
                               "begrenzen, nicht je Aufgabe. Bitte max_steps weglassen und max_tool_calls oder "
                               "max_runtime_s nutzen")
        return budget

    def create(self, source: str, body: dict) -> dict:
        title, prompt = body.get("title"), body.get("prompt")
        if not isinstance(title, str) or not title.strip() or len(title) > 200:
            raise nt.TaskError("title: 1 bis 200 Zeichen")
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > nt.MAX_PROMPT:
            raise nt.TaskError(f"prompt: 1 bis {nt.MAX_PROMPT} Zeichen")
        budget = self._request_budget(body.get("budget"), _key(body))
        project = body.get("project")
        kind = self._check_target(source, body.get("kind"), project)
        self._limit_check(source, _key(body))
        with self.store.acting_as(source):
            res = self.store.create(title.strip(), prompt, budget=budget, key=_key(body), project=project, kind=kind)
        if not res.replayed:
            self.audit(source, f"Aufgabe angelegt: {res.task['id']} {self.filters().text(title.strip())[:60]}")
        self._wake()
        return {"task": self._public(res.task, source=source), "replayed": res.replayed}

    def command(self, source: str, tid: str, action: str, body: dict) -> dict:
        if action not in ACTIONS:
            raise nt.TaskNotFound(action)
        if source != "admin":
            self._own(source, tid)   # fremde Aufgabe: 404
            if action == "approval" and not self.can_code(source):
                raise PermissionError("Freigaben nur im Admin-Panel oder mit dem Geräterecht „coding“")
        if action in EXTRA_ACTIONS:
            return self._extra(source, tid, action, body)
        if action == "quarantine":
            if source != "admin":
                raise PermissionError("Quarantäne nur im Admin-Panel")
            name = self.store.quarantine(tid, confirm=body.get("confirm") is True)
            self.audit(source, f"Aufgabe {tid} in Quarantäne: quarantine/{name}")
            return {"ok": True, "moved_to": f"quarantine/{name}"}
        key = _key(body)
        runner = self.runner
        owner = bool(runner and runner.owner)
        ad = runner.adapter if runner is not None and owner else None
        with self.store.acting_as(source):
            if action == "cancel":
                res = ad.cancel(tid, key=key) if ad else self.store.cancel(tid, key=key)
                if not res.replayed:
                    self._revoke_open(res.task)
            elif action == "pause":
                res = ad.pause(tid, key=key) if ad else self.store.pause(tid, key=key)
            elif action == "resume":
                ack = body.get("acknowledge_unknown", False)
                if not isinstance(ack, bool):
                    raise nt.TaskError("acknowledge_unknown muss true/false sein")
                res = self.store.resume(tid, acknowledge_unknown=ack, key=key)
            else:
                choice = _alias(body, "decision", "choice")
                if choice not in nt.APPROVAL_CHOICES:
                    raise nt.TaskError("decision: once oder deny")
                if ad is None:
                    raise NotOwner("Freigaben nur im Prozess des Runners")
                res = self._approval(ad, source, tid, choice, key, body.get("request_id"), body.get("execution_generation"))
        if not res.replayed:
            self.audit(source, f"Aufgabe {tid}: {action}" + (f" {choice}" if action == "approval" else ""))
        self._wake()
        return {"task": self._public(res.task, source=source), "replayed": res.replayed}

    # ---------------- Freigaben (PK7)
    def _approval(self, ad, source: str, tid: str, choice: str, key: str | None, request_id=None,
                  execution_generation=None):
        """Zuerst der Abgleich (request_id Pflicht und genau die offene Freigabe, execution_generation wenn
        mitgeschickt; sonst 409 approval_mismatch, weder Policy noch Hermes bekommen etwas).
        once: ausstehenden Aufruf zur Karte im Policy-Dienst lesen (rule_key-Brücke), Karten-Freigabe genau für
        diese Argumente erteilen, dann Hermes „once“. Nicht eindeutig: ApprovalUnbound (409), Hermes bekommt nichts.
        deny: Hermes „deny“, dann offene Freigaben dieser Aufgabe zurückziehen."""
        kw = {"key": key, "request_id": request_id, "execution_generation": execution_generation}
        t, replay = ad.approval_check(tid, choice, **kw)
        if replay:
            return ad.respond_approval(tid, choice, **kw)   # Wiederholung: frühere Antwort, keine neue Freigabe
        if choice == "deny":
            res = ad.respond_approval(tid, choice, **kw)
            if not res.replayed:
                self._revoke_open(res.task)
            return res
        pa = t.get("pending_approval")
        binding = self._bind_card(tid, source, pa)
        try:
            return ad.respond_approval(tid, choice, binding=binding, expect=pa, **kw)
        except Exception:
            self._revoke(binding["grant_id"])
            raise

    def _card_call(self, pa: dict) -> dict:
        """Der eine ausstehende Aufruf zur Karte (Policy-Dienst, mit vollen Argumenten), sonst ApprovalUnbound oder
        Unavailable. Dieselbe Zuordnung für Freigabe und Vorschau: gezeigt wird genau, was freigegeben würde."""
        pk =pa.get("pattern_key") or ""
        rk = pk[len(CARD_PREFIX):] if pk.startswith(CARD_PREFIX) else ""
        if not rk.startswith("nuorb:"):
            raise ApprovalUnbound("Diese Freigabe gehört zu keiner NuOrb-Karte (z. B. Hermes' eigene Befehlsprüfung) und "
                                  "lässt sich keinem Aufruf zuordnen. Nicht freigegeben.")
        try:
            hits = self.policy.pending(rk)
        except (OSError, ValueError) as exc:
            raise Unavailable(f"Policy-Dienst nicht erreichbar, nicht freigegeben ({type(exc).__name__})") from None
        tool = rk.split(":")[1] if rk.count(":") >= 3 else ""
        hits = [h for h in hits if isinstance(h, dict) and h.get("rule_key") == rk]
        if len(hits) != 1:
            raise ApprovalUnbound(f"Ausstehender Aufruf zur Karte nicht eindeutig ({len(hits)} Treffer). Nicht freigegeben.")
        h = hits[0]
        if h.get("args_too_large"):
            raise ArgsTooLarge("Ausstehender Aufruf: Argumente zu groß. Nicht freigegeben.")
        if h.get("tool") != tool or not isinstance(h.get("args"), dict) \
                or not str(h.get("args_sha256", "")).startswith(rk.split(":")[2]):
            raise ApprovalUnbound("Ausstehender Aufruf passt nicht zur Karte (Werkzeug, Argumente). Nicht freigegeben.")
        return h

    def approval_preview(self, tid: str, source: str = "admin") -> dict:
        """Vorschau der offenen Freigabe (M29-06, nuorb_task_preview). Nur lesend, entscheidet nichts. Alle Argumente,
        Zugangsdaten sichtbar geschwärzt (dann unvollständig und unklar), nur für den, der auch freigeben darf; nie
        gespeichert. Die Prüfsumme entsteht aus den echten Argumenten. Jeder Abruf steht im Protokoll des
        Policy-Dienstes (pending-read): einmal je request_id laden, nicht im Takt abfragen."""
        task = self._own(source, tid)
        if not self.can_code(source):
            raise PermissionError("Freigaben nur im Admin-Panel oder mit dem Geräterecht „coding“")
        pa = task.get("pending_approval")
        if task["state"] != nt.WAITING or not pa:
            raise nt.InvalidTransition("keine offene Freigabe")
        flt = self.filters()
        try:
            h = self._card_call(pa)
            view = np.build(h["tool"], h["args"], flt)
            if np.args_hash(h["args"]) != h.get("args_sha256"):
                raise ApprovalUnbound("Prüfsumme der Argumente passt nicht")
        except ArgsTooLarge:
            view = np.unavailable("too_large")
        except ApprovalUnbound:
            view = np.unavailable("not_bound")
        except Unavailable:
            view = np.unavailable("policy_unreachable")
        # Text der Karte, wie Hermes ihn geschwärzt liefert: Ergänzung, kein Ersatz für die Argumente
        card = {k: np.visible(flt.card(str(pa.get(k) or ""))) for k in ("tool", "command", "description")}
        return {"preview": {"request_id": pa.get("request_id"), "execution_generation": pa.get("execution_generation"),
                            "card": card, **view}}

    def _bind_card(self, tid: str, source: str, pa: dict) -> dict:
        h = self._card_call(pa)
        rk = h["rule_key"]
        by_kind, by_id = ("admin", "admin") if source == "admin" else ("device", source.split(":", 1)[1])
        try:
            g = self.policy.grant(session=h["session"], task=tid, tool=h["tool"], args=h["args"], by_kind=by_kind,
                                  by_id=by_id, rule_key=rk)
        except (OSError, ValueError) as exc:
            raise ApprovalUnbound(f"Policy-Dienst hat die Freigabe abgelehnt: {str(exc)[:200]}. Nicht freigegeben.") \
                from None
        # in den Befehl kommen nur Hash, IDs und Erteiler, nie die Argumente
        return {"grant_id": g.get("id"), "rule_key": rk, "tool": h["tool"], "args_sha256": h["args_sha256"],
                "session": h["session"], "by": {"kind": by_kind, "id": by_id}, "expires": g.get("expires")}

    def _revoke(self, gid) -> None:
        if not isinstance(gid, str):
            return
        try:
            self.policy.revoke(gid)
        except (OSError, ValueError) as exc:   # Karten-Freigaben verbraucht pre nie; sie laufen ohnehin ab
            log(f"Freigabe {gid} nicht zurückgezogen: {type(exc).__name__}")

    def _revoke_open(self, task: dict) -> None:
        for c in (task.get("commands") or {}).values():
            b = c.get("binding") if isinstance(c, dict) else None
            if isinstance(b, dict):
                self._revoke(b.get("grant_id"))

    # ---------------- Steer, Rückfrage, Abzweigen, Archiv, Sitzungen, Kette
    def _extra(self, source: str, tid: str, action: str, body: dict) -> dict:
        key = _key(body)
        task = self._own(source, tid)
        if action in ("archive", "unarchive"):
            with self.store.acting_as(source):
                res = self.store.archive(tid, action == "archive", key=key)
            if not res.replayed:
                self.audit(source, f"Aufgabe {tid}: {action}")
            return {"task": self._public(res.task, source=source), "replayed": res.replayed}
        # Projekt-Aufgaben (Coding): Steer, Antwort und Abzweigen nur Admin oder Gerät mit Recht „coding“
        if task.get("project") and not self.can_code(source):
            raise PermissionError("Bei Projekt-Aufgaben nur im Admin-Panel oder mit dem Geräterecht „coding“")
        if action == "continue":
            return self._continue(source, task, body, key)
        runner = self.runner
        if runner is None or not runner.owner:
            raise NotOwner("nur im Prozess des Runners")
        ad = runner.adapter
        if action == "fork":
            title, prompt = body.get("title"), body.get("prompt")
            if not isinstance(title, str) or not title.strip() or len(title) > 200:
                raise nt.TaskError("title: 1 bis 200 Zeichen")
            if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > nt.MAX_PROMPT:
                raise nt.TaskError(f"prompt: 1 bis {nt.MAX_PROMPT} Zeichen")
            self._check_target(source, task["kind"], task["project"])   # vor dem Kopieren der Sitzung bei Hermes
            seq = body.get("from_seq")
            key = key or "srv-fork-" + __import__("secrets").token_hex(10)
            self._limit_check(source, key)   # Abzweigen legt eine Aufgabe an: gleiche Grenzen
            with self.store.acting_as(source):
                res = ad.fork(tid, title=title.strip(), prompt=prompt, from_seq=seq, key=key)
            if not res.replayed:
                self.audit(source, f"Aufgabe {tid} abgezweigt: {res.task['id']}")
            self._wake()
            return {"task": self._public(res.task, source=source), "replayed": res.replayed, "forked_from": tid}
        with self.store.acting_as(source):
            if action == "steer":
                text = _alias(body, "text", "input")
                res, outcome, msg = ad.steer(tid, text, key=key)
            else:
                res, outcome, msg = ad.answer(tid, body.get("answer"), request_id=body.get("request_id"),
                                              execution_generation=body.get("execution_generation"), key=key)
        if outcome == "rejected":      # auch bei einer Wiederholung: das gespeicherte Ergebnis
            raise NotAccepted(f"Hermes hat nicht angenommen: {msg}"[:300])
        if outcome != "accepted":
            raise OutcomeUnknown(f"Ob Hermes es angenommen hat, ist unklar: {msg}"[:300])
        if not res.replayed:
            self.audit(source, f"Aufgabe {tid}: {action}")
        self._wake()
        return {"task": self._public(res.task, source=source), "replayed": res.replayed, "accepted": True}

    def _continue(self, source: str, task: dict, body: dict, key: str | None) -> dict:
        """Folgeaufgabe in derselben Hermes-Sitzung (nuorb_tasks.continue_task). Gleiche Regeln wie beim Anlegen."""
        title, prompt, budget = body.get("title", task["title"]), body.get("prompt"), body.get("budget")
        if not isinstance(title, str) or not title.strip() or len(title) > 200:
            raise nt.TaskError("title: 1 bis 200 Zeichen")
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > nt.MAX_PROMPT:
            raise nt.TaskError(f"prompt: 1 bis {nt.MAX_PROMPT} Zeichen")
        budget = self._request_budget(budget, key, task["budget"])
        if budget is not None:
            budget = nt.normalize_budget(budget, task["budget"])
        ack = body.get("acknowledge_unknown", False)
        if not isinstance(ack, bool):
            raise nt.TaskError("acknowledge_unknown muss true/false sein")
        self._check_target(source, task["kind"], task["project"])
        key = key or "srv-continue-" + __import__("secrets").token_hex(10)
        self._limit_check(source, key)
        with self.store.acting_as(source):
            res = self.store.continue_task(task["id"], title=title.strip(), prompt=prompt, key=key, budget=budget,
                                           acknowledge_unknown=ack)
        if not res.replayed:
            self.audit(source, f"Aufgabe {task['id']} weitergeführt: {res.task['id']}")
        self._wake()
        return {"task": self._public(res.task, source=source), "replayed": res.replayed, "continued_from": task["id"]}

    def report(self, tid: str, source: str = "admin") -> dict:
        """Abschlussbericht (nuorb_task_report), nur aus dem Speicher."""
        flt = self.filters()
        rep = flt.walk(nr.build(self.store.own_links(self._own(source, tid), source), self.store.ended_at(tid), flt))
        return {"report": {**rep, "filtered": rd.filtered(rep)}}

    def sessions(self, tid: str, source: str = "admin") -> dict:
        self._own(source, tid)
        if not (self.runner and self.runner.owner):
            raise NotOwner("nur im Prozess des Runners")
        return {"sessions": self.filters().walk(self.runner.adapter.sessions(tid, source))}

    def verify(self, tid: str) -> dict:
        """Ganze Kette (alle Segmente) prüfen, nur Admin. Ein Bruch kommt als ok: false mit Grund, nichts wird geändert."""
        try:
            return self.store.verify_chain(tid)
        except nt.Corrupt as exc:
            return {"ok": False, "error": str(exc)[:300]}

    def _wake(self) -> None:
        if self.runner:
            self.runner.wake()


# ------------------------------------------------------------------ Web
def _error(exc: Exception):
    from starlette.responses import JSONResponse
    if isinstance(exc, PermissionError):
        return JSONResponse({"detail": str(exc) or "Nicht erlaubt.", "code": "forbidden"}, status_code=403)
    if isinstance(exc, (NotOwner, Unavailable)):
        return JSONResponse({"detail": str(exc), "code": exc.code}, status_code=503)
    for cls, status in HTTP_STATUS:
        if isinstance(exc, cls):
            return JSONResponse({"detail": rd.Filter().text(str(exc)), "code": getattr(exc, "code", "storage")},
                                status_code=status)
    return JSONResponse({"detail": "Aufgabenspeicher nicht nutzbar.", "code": "storage"}, status_code=503)


async def _call(fn, *args):
    try:
        return await asyncio.to_thread(fn, *args)
    except (nt.TaskError, PermissionError, OSError, ValueError) as exc:
        if not isinstance(exc, (nt.TaskError, PermissionError)):
            log(f"Speicherfehler: {type(exc).__name__}: {exc}")
        return _error(exc)


async def _json(request) -> dict:
    try:
        d = await request.json()
    except ValueError:
        d = None
    if not isinstance(d, dict):
        raise nt.TaskError("Ungültige Anfrage.")
    return d


def _project(request) -> str | None:
    v = request.query_params.get("project")
    return v if v else None


def _archived(request) -> str:
    return request.query_params.get("archived") or "0"


def _limit(request) -> int:
    try:
        return max(1, min(2000, int(request.query_params.get("limit", "200"))))
    except ValueError:
        return 200


class Unavailable(nt.TaskError):
    code = "tasks_unavailable"


# Wartender Abruf des Ereignisstroms: wartet nur im asyncio-Ablauf, nie in einem Thread des Pools und nie mit der
# Sperre des Speichers. 20 s liegen unter der Frist der Weiterleitung (30 s, ui_tasks) und üblicher Proxys (60 s).
FEED_WAIT_MAX = 20
FEED_POLL = 1.0             # höchstens eine Prüfung je Sekunde und Abruf, auch wenn gerade Text strömt
FEED_FULL_CHECK = 5.0       # auch ohne Hinweis prüfen (anderer Prozess, gesperrte oder verschobene Aufgabe)
FEED_RETRY = 5


class FeedWaiters:
    """Plätze für wartende Abrufe. Je Quelle höchstens per_source: ein neuer Abruf löst den ältesten ab (nach einem
    Netzwechsel hängt die alte Verbindung oft noch). Insgesamt höchstens total, darüber gibt es sofort eine Antwort
    mit retry_after_s."""

    def __init__(self, per_source: int = 2, total: int = 32):
        self.per_source, self.total = per_source, total
        self.slots: dict[str, builtins.list[dict]] = {}

    def enter(self, source: str) -> dict | None:
        mine = self.slots.get(source, [])
        if len(mine) >= self.per_source:
            mine.pop(0)["gone"] = True
        if sum(map(len, self.slots.values())) >= self.total:
            return None
        slot = {"gone": False}
        self.slots.setdefault(source, mine).append(slot)
        return slot

    def leave(self, source: str, slot: dict) -> None:
        mine = [s for s in self.slots.pop(source, []) if s is not slot]
        if mine:
            self.slots[source] = mine


async def feed_wait(request, waiters: FeedWaiters, source: str, wait: float, read: Callable, revision: Callable):
    """read() ist eine Koroutine: Ergebnis (dict) oder Fehlerantwort. Wartet, bis etwas Neues da ist, der Platz
    abgelöst wurde, der Client weg ist oder die Zeit um ist. Fehler (etwa Gerät entkoppelt) gehen sofort raus."""
    res = await read()

    def done(r) -> bool:
        return not isinstance(r, dict) or bool(r["events"] or r["reset"])
    if wait <= 0 or done(res):
        return res
    slot = waiters.enter(source)
    if slot is None:
        return {**res, "retry_after_s": FEED_RETRY}
    loop = asyncio.get_running_loop()
    now = checked = loop.time()
    end = now + wait
    seen = revision()
    try:
        while not done(res) and not slot["gone"] and now < end:
            await asyncio.sleep(min(FEED_POLL, end - now))
            if await request.is_disconnected():
                break
            now = loop.time()
            rev = revision()
            if rev != seen or now - checked >= FEED_FULL_CHECK or now >= end:
                seen, checked = rev, now
                res = await read()
        return res
    finally:
        waiters.leave(source, slot)


def build_routes(svc_or_factory: TasksService | Callable[[], TasksService]) -> list:
    """Routen. Statt des Dienstes darf eine Fabrik kommen (Speicher erst beim ersten Aufruf, Fehler → 503)."""
    from fastapi.routing import APIRoute

    class _Svc:
        def __getattr__(self, name):
            def call(*a, **k):   # erst beim Aufruf auflösen, damit Fehler in _call bzw. den Routen landen
                if isinstance(svc_or_factory, TasksService):
                    real = svc_or_factory
                else:
                    try:
                        real = svc_or_factory()
                    except (OSError, nt.TaskError) as exc:
                        log(f"Aufgabenspeicher nicht verfügbar: {type(exc).__name__}: {exc}")
                        raise Unavailable("Aufgabenspeicher nicht verfügbar.") from None
                return getattr(real, name)(*a, **k)
            return call

    svc = _Svc()

    def device(request) -> str:
        return svc.source_for_device(request.headers.get("x-nuorb-device", ""))

    async def admin_list(request: Request):
        return await _call(svc.list, _project(request), "admin", _archived(request))

    async def admin_sessions(tid: str, request: Request):
        return await _call(svc.sessions, tid, "admin")

    async def admin_verify(tid: str, request: Request):
        return await _call(svc.verify, tid)

    async def admin_report(tid: str, request: Request):
        return await _call(svc.report, tid)

    async def dev_report(tid: str, request: Request):
        try:
            src = device(request)
        except (PermissionError, nt.TaskError) as exc:
            return _error(exc)
        return await _call(svc.report, tid, src)

    async def admin_preview(tid: str, request: Request):
        return await _call(svc.approval_preview, tid)

    async def dev_preview(tid: str, request: Request):
        try:
            src = device(request)
        except (PermissionError, nt.TaskError) as exc:
            return _error(exc)
        return await _call(svc.approval_preview, tid, src)

    async def dev_sessions(tid: str, request: Request):
        try:
            src = device(request)
        except (PermissionError, nt.TaskError) as exc:
            return _error(exc)
        return await _call(svc.sessions, tid, src)

    waiters = FeedWaiters()

    async def feed(request: Request, source: str):
        q = request.query_params
        cursor, titles = q.get("cursor") or None, q.get("titles") != "0"
        try:
            limit, wait = int(q.get("limit") or nf.PAGE), float(q.get("wait") or 0)
        except ValueError:
            return _error(nt.TaskError("limit und wait müssen Zahlen sein"))
        if not 1 <= limit <= nf.PAGE_MAX or not 0 <= wait <= FEED_WAIT_MAX:
            return _error(nt.TaskError(f"limit: 1 bis {nf.PAGE_MAX}, wait: 0 bis {FEED_WAIT_MAX} Sekunden"))
        return await feed_wait(request, waiters, source, wait, lambda: _call(svc.feed, source, cursor, limit, titles),
                               lambda: svc.feed_revision())

    async def admin_feed(request: Request):
        return await feed(request, "admin")

    async def dev_feed(request: Request):
        try:
            src = device(request)
        except (PermissionError, nt.TaskError) as exc:
            return _error(exc)
        return await feed(request, src)

    async def admin_create(request: Request):
        try:
            body = await _json(request)
        except nt.TaskError as exc:
            return _error(exc)
        return await _call(svc.create, "admin", body)

    async def admin_detail(tid: str, request: Request):
        return await _call(svc.detail, tid, _limit(request))

    async def admin_action(tid: str, action: str, request: Request):
        try:
            body = await _json(request)
        except nt.TaskError as exc:
            return _error(exc)
        return await _call(svc.command, "admin", tid, action, body)

    async def dev_list(request: Request):
        try:
            src = device(request)
        except (PermissionError, nt.TaskError) as exc:
            return _error(exc)
        return await _call(svc.list, _project(request), src, _archived(request))

    async def dev_projects(request: Request):
        try:
            src = device(request)
        except (PermissionError, nt.TaskError) as exc:
            return _error(exc)
        return await _call(svc.projects_for, src)

    async def dev_create(request: Request):
        try:
            src, body = device(request), await _json(request)
        except (PermissionError, nt.TaskError) as exc:
            return _error(exc)
        return await _call(svc.create, src, body)

    async def dev_detail(tid: str, request: Request):
        try:
            src = device(request)
        except (PermissionError, nt.TaskError) as exc:
            return _error(exc)
        return await _call(svc.detail, tid, _limit(request), src)

    async def dev_action(tid: str, action: str, request: Request):
        try:
            src, body = device(request), await _json(request)
        except (PermissionError, nt.TaskError) as exc:
            return _error(exc)
        return await _call(svc.command, src, tid, action, body)

    return [
        APIRoute("/api/tasks", admin_list, methods=["GET"]),
        APIRoute("/api/tasks", admin_create, methods=["POST"]),
        APIRoute("/api/tasks/feed", admin_feed, methods=["GET"]),        # vor {tid}
        APIRoute("/internal/tasks/feed", dev_feed, methods=["GET"]),
        APIRoute("/api/tasks/{tid}",admin_detail, methods=["GET"]),
        APIRoute("/api/tasks/{tid}/sessions", admin_sessions, methods=["GET"]),
        APIRoute("/api/tasks/{tid}/verify", admin_verify, methods=["GET"]),
        APIRoute("/api/tasks/{tid}/preview", admin_preview, methods=["GET"]),
        APIRoute("/internal/tasks/{tid}/preview", dev_preview, methods=["GET"]),
        APIRoute("/api/tasks/{tid}/report", admin_report, methods=["GET"]),
        APIRoute("/internal/tasks/{tid}/report", dev_report, methods=["GET"]),
        APIRoute("/internal/tasks/{tid}/sessions", dev_sessions, methods=["GET"]),
        APIRoute("/api/tasks/{tid}/{action}", admin_action, methods=["POST"]),
        APIRoute("/internal/tasks", dev_list, methods=["GET"]),
        APIRoute("/internal/projects", dev_projects, methods=["GET"]),
        APIRoute("/internal/tasks", dev_create, methods=["POST"]),
        APIRoute("/internal/tasks/{tid}", dev_detail, methods=["GET"]),
        APIRoute("/internal/tasks/{tid}/{action}", dev_action, methods=["POST"]),
    ]


# ------------------------------------------------------------------ Einbindung ins Panel (admin_main.py)
SERVICE: TasksService | None = None


def load_config(conf_dir: Path) -> dict:
    """<config>/tasks.json (nur nuorb, ohne Symlink gelesen):
      {"default_budget": {…},                       Vorschlag, der Betreiber legt fest
       "coding_gateway_url": "http://127.0.0.1:8643",  Coding-Gateway (nur Loopback, wie HttpTransport prüft)
       "coding_key_file": "/pfad/zur/datei",        API_SERVER_KEY des Coding-Profils (Zeile KEY oder API_SERVER_KEY=KEY)
       "notify_titles": false,                      Titel im Ereignisstrom weglassen (Vorgabe true)
       "loop": {"repeat_warn": 8, "repeat_pause": 25, …}}  Grenzen der Schleifenerkennung, 0 = aus (nuorb_task_loops)
    Steht keiner der beiden coding_-Einträge darin (auch ohne Datei) und ist das Sandbox-Overlay aktiv, gilt der Weg,
    den nuorb_coding.prepare anlegt. Eigene Einträge werden nie mit dieser Vorgabe gemischt (null schaltet Coding aus).
    Fehler: Vorgaben, ohne Coding-Gateway."""
    import nuorb_coding as nc
    import nuorb_fsops as fs
    out: dict[str, Any] = {"default_budget": dict(nt.DEFAULT_BUDGET), "coding_gateway_url": None, "coding_key_file": None,
           "limits": dict(DEFAULT_LIMITS), "retention_days": DEFAULT_RETENTION_DAYS,
           "loop": dict(nt.loops.DEFAULT_LIMITS), "notify_titles": True}
    try:
        dfd = fs.open_dir(str(conf_dir))
        try:
            raw = fs.read_at(dfd, "tasks.json", 1 << 16)
        finally:
            os.close(dfd)
        d = json.loads(raw) if raw else {}
        if not isinstance(d, dict):
            raise ValueError("kein Objekt")
        out["default_budget"] = nt.normalize_budget(d.get("default_budget") or {}, nt.DEFAULT_BUDGET)
        url, kf = d.get("coding_gateway_url"), d.get("coding_key_file")
        if isinstance(url, str) and url.strip():
            out["coding_gateway_url"] = url.strip().rstrip("/")
        if isinstance(kf, str) and kf.startswith("/"):
            out["coding_key_file"] = kf
        if "coding_gateway_url" not in d and "coding_key_file" not in d and nc.enabled():
            out["coding_gateway_url"], out["coding_key_file"] = f"http://127.0.0.1:{nc.PORT}", nc.KEY_FILE
        out["loop"] = nt.loops.normalize_limits(d.get("loop"))
        if "notify_titles" in d:   # alles außer true schaltet ab (der Titel kann sensibel sein)
            out["notify_titles"] = d["notify_titles"] is True
        rd = d.get("retention_days")
        if isinstance(rd, int) and not isinstance(rd, bool) and 1 <= rd <= 36500:
            out["retention_days"] = rd
        lim = d.get("limits")
        if isinstance(lim, dict):
            for k, v in lim.items():
                if k in DEFAULT_LIMITS and isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 10000:
                    out["limits"][k] = v
    except (OSError, ValueError, nt.TaskError, AttributeError) as exc:
        log(f"tasks.json nicht nutzbar, Vorgabe gilt: {exc}")
    return out


def _defaults(conf_dir: Path) -> dict:
    return load_config(conf_dir)["default_budget"]


def read_key_file(path: str | None) -> str:
    """Schlüssel aus einer Datei (ohne Symlink-Folgen, höchstens 4 KiB). Leer, wenn nicht lesbar."""
    import nuorb_fsops as fs
    if not path or not path.startswith("/"):
        return ""
    parent, name = os.path.split(path)
    try:
        dfd = fs.open_dir(parent or "/", search=True)   # /opt/coding ist 0711: durchgehen ja, auflisten nein
        try:
            raw = fs.read_at(dfd, name, 4096)
        finally:
            os.close(dfd)
    except (OSError, ValueError):
        return ""
    for line in (raw or b"").decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            if k.strip() != "API_SERVER_KEY":
                continue
            line = v.strip().strip("'\"")
        return line if len(line) >= 16 and re.fullmatch(r"[\x21-\x7e]+", line) else ""
    return ""


CODING_USER = os.environ.get("NUORB_CODING_USER", "hermescode")


def coding_listener_check(user: str = CODING_USER, files: tuple[str, ...] | None = None) -> Callable[[int], str | None]:
    """Review Gate D G2: Den Schlüssel des Coding-Gateways nur senden, wenn der lauschende Socket hermescode gehört
    (/proc/net/tcp und tcp6, Zustand LISTEN). Sonst könnte hermes in einem Neustart-Fenster 8643 belegen, den Schlüssel
    mitlesen und gefälschte Runs melden. Fail closed (unbekannter Benutzer, nicht lesbar: kein Senden)."""
    def check(port: int) -> str | None:
        import nuorb_common as jc
        ids = jc.user_ids(user)
        return jc.listener_problem(port, ids[0] if ids else None, "coding gateway", files or jc.PROC_NET_TCP)
    return check


def coding_peer_check(user: str = CODING_USER, files: tuple[str, ...] | None = None) -> Callable[[Any], str | None]:
    """Review Welle 3 W9: Die Gegenstelle genau dieser Verbindung muss ein von hermescode angenommener Socket sein,
    bevor der Schlüssel darüber geht (nuorb_common.peer_problem). Schließt das Fenster nach coding_listener_check."""
    def check(sock: Any) -> str | None:
        import nuorb_common as jc
        ids = jc.user_ids(user)
        return jc.peer_problem(sock, ids[0] if ids else None, "coding gateway", files or jc.PROC_NET_TCP)
    return check


def coding_transport(cfg: dict, listener_check: Callable[[int], str | None] | None = None,
                     peer_check: Callable[[Any], str | None] | None = None
                     ) -> tuple[nt.RunsTransport | None, Callable[[], bool]]:
    """Transport zum Coding-Gateway aus der Konfiguration, dazu „bereit?“ (Schlüssel lesbar). Ohne URL: (None, nein).
    Je Anfrage prüft der Transport zuerst den Lauscher (coding_listener_check), nach dem Verbinden den Besitzer der
    Gegenstelle (coding_peer_check). Beide Prüfungen sind immer gesetzt."""
    url, kf = cfg.get("coding_gateway_url"), cfg.get("coding_key_file")
    if not url or not kf:
        return None, lambda: False
    try:
        t = nt.HttpTransport(url, key=lambda: read_key_file(kf),
                             listener_check=listener_check or coding_listener_check(),
                             peer_check=peer_check or coding_peer_check())
    except ValueError as exc:
        log(f"coding_gateway_url abgelehnt: {exc}")
        return None, lambda: False
    return t, lambda: bool(read_key_file(kf))


def coding_wait_reason(t: nt.RunsTransport | None, path: str = CODING_BLOCKED) -> Callable[[], str | None]:
    """Sperrgrund vor dem Start (Auftrag 003): Marke des Dienstes, sonst die Lauscherprüfung des Transports. Solange das
    Gateway nach einem (Neu-)Start noch nicht lauscht, bleibt die Aufgabe queued statt mit submit_unknown zu enden. Vor
    dem Senden des Schlüssels prüft der Transport weiterhin selbst."""
    check, port = getattr(t, "listener_check", None), getattr(t, "port", None)

    def why() -> str | None:
        return coding_block_reason(path) or (check(port) if check else None)
    return why


def _device_info(adm) -> Callable[[str], dict | None]:
    """Eintrag des Geräts aus devices.json (nur name, platform, coding) oder None (nicht gekoppelt, keine Datei). Ist die
    Datei nicht lesbar oder beschädigt: Unavailable (503), das ist kein „nicht gekoppelt“. Erlaubt ist in beiden Fällen
    nichts."""
    def info(did: str) -> dict | None:
        f = getattr(adm, "DEVICES_FILE", None)
        try:   # dieselbe Prüfung wie überall, auch „verloren“ und „alle Geräte gesperrt“ (Bündel B4)
            data = nuorb_devices.devices(Path(f)) if f else {}
        except nuorb_devices.StoreError:
            exc = Unavailable("Geräteliste gerade nicht verwendbar.")
            exc.code = "device_store_unavailable"
            raise exc from None
        v = data.get(did)
        if not isinstance(v, dict):
            return None
        return {"name": v.get("name"), "platform": v.get("platform"), "coding": v.get("coding") is True}
    return info


def may_code(source: str | None, device_info: Callable[[str], dict | None]) -> bool:
    """Darf diese Quelle Coding-Aufgaben starten? Admin ja, ein Gerät nur mit Recht „coding“, alles andere nein."""
    if source == "admin":
        return True
    if not isinstance(source, str) or not source.startswith("device:"):
        return False
    info = device_info(source.split(":", 1)[1])
    return isinstance(info, dict) and info.get("coding") is True


def _device_known(adm) -> Callable[[str], bool]:
    i = _device_info(adm)
    return lambda did: i(did) is not None


_BUILD = threading.Lock()


def _project_checker(get: Callable[[str], dict] | None) -> Callable[[str], bool] | None:
    if get is None:
        return None

    def known(pid: str) -> bool:
        try:
            p = get(pid)
        except Exception:   # unbekannt, Registry gesperrt oder nicht lesbar: kein Projekt (fail closed)
            return False
        return isinstance(p, dict) and not p.get("archived")
    return known


def service(adm, start_runner: bool = False, project_get: Callable[[str], dict] | None = None,
            project_list: Callable[[], list] | None = None) -> TasksService:
    """Dienst einmal aufbauen (Speicher, Transport zu Hermes, Runner). Den Runner startet nur das laufende Panel."""
    global SERVICE
    with _BUILD:
        svc = SERVICE
        if svc is None:
            import nuorb_common as jc
            cfg = load_config(jc.CONF)
            store = nt.TaskStore(jc.J / "tasks", default_budget=cfg["default_budget"])
            transport = nt.HttpTransport(getattr(adm, "HERMES_URL", "http://127.0.0.1:8642"),
                                         key=lambda: adm.env_value("API_SERVER_KEY"))
            ctrans, cready = coding_transport(cfg)
            info = _device_info(adm)
            runner = TaskRunner(store, transport, coding_transport=ctrans, coding_ready=cready, project_get=project_get,
                                coding_blocked=coding_wait_reason(ctrans), loop_limits=cfg["loop"],
                                may_code=lambda source: may_code(source, info))
            if start_runner:
                runner.start()
            svc = TasksService(store, runner, audit=getattr(adm, "audit", None), device_info=info,
                               project_known=_project_checker(project_get), project_list=project_list,
                               limits=cfg["limits"], retention_days=cfg["retention_days"],
                               notify_titles=cfg["notify_titles"],
                               filters=rd.Factory(lambda: adm.env_secret_values(), lambda: adm.TOKEN_PATTERNS))
            SERVICE = svc
        return svc


def routes(adm, *, start_runner: bool = False, project_get: Callable[[str], dict] | None = None,
           project_list: Callable[[], list] | None = None) -> list:
    """Für admin_main.NEW (eine Zeile). Mit start_runner (nur `__main__` des Panels) sofort Speicher und Runner,
    sonst (Tests, Import) erst beim ersten Aufruf und ohne Runner-Thread."""
    if start_runner:
        try:
            service(adm, start_runner=True, project_get=project_get, project_list=project_list)
        except (OSError, nt.TaskError) as exc:
            log(f"Aufgaben-Runner nicht gestartet: {type(exc).__name__}: {exc}")
    return build_routes(lambda: service(adm, project_get=project_get, project_list=project_list))


