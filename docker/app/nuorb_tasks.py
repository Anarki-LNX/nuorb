#!/usr/bin/env python3
"""NuOrb-Server (Docker): persistente Aufgaben und Sitzungen (PK5, Masterauftrag Abschnitte 19 und 32).

Reines Backend, noch nicht im Panel eingebunden. Keine zweite Agenten-Laufzeit: ausgeführt wird über Hermes
`/v1/runs` (Adapter unten, Transport austauschbar). Dieses Modul hält nur fest, was NuOrb über eine Aufgabe weiß.

Zustände (genau die 10 aus Abschnitt 19): queued, planning, running, waiting_for_approval, paused, completed, failed,
cancelled, interrupted, timed_out. Erlaubte Übergänge stehen in TRANSITIONS, alles andere wird abgelehnt.

Speicher (je Aufgabe ein Ordner `<root>/t_<16 hex>/`, root standardmäßig nuorb_common.J / "tasks", Ordner 0700,
Dateien 0600, alles nur über Deskriptoren ohne Symlink-Folgen wie in nuorb_fsops):

  * `events.jsonl` ist die Wahrheit: append-only, eine Zeile je Befehl (mehrere Ereignisse in einer Zeile, damit ein
    Befehl ganz oder gar nicht drinsteht), jede Zeile mit `seq` und `prev` (SHA-256 der Vorzeile). Größenlimit
    MAX_LOG; ab SOFT_LOG nimmt das Protokoll nur noch Sicherheitsereignisse an (Pause, Abbruch …), die Aufgabe pausiert.
  * `state.json` ist nur ein Abbild (schnelles Auflisten), atomar per nuorb_fsops.write_at geschrieben. Beim Laden
    wird der Zustand aus dem Protokoll neu berechnet (gleiche Übergangsprüfung wie im Betrieb) und mit dem Abbild
    verglichen. Passt etwas nicht (Kette gebrochen, unbekannter Typ, verbotener Übergang, Abbild weiter als das
    Protokoll, Abbild anders als berechnet, Symlink, fremder Besitzer, beschreibbar für andere), ist die Aufgabe
    **gesperrt**: sie wird angezeigt, aber kein Befehl wird ausgeführt und nichts wird überschrieben (fail closed).
    Einzige Reparatur ohne Rückfrage: eine abgerissene letzte Zeile ohne Zeilenende (Absturz beim Schreiben) wird
    abgeschnitten, sie war nie bestätigt.

Absturz: `recover()` beim Start setzt jede aktive Aufgabe (planning, running, waiting_for_approval) auf
`interrupted`, nie auf `completed`. Begonnene externe Aktionen ohne Ergebnis (Werkzeugaufruf, Run-Übermittlung)
werden `unknown`. Fortsetzen einer unterbrochenen Aufgabe mit unbekannten Aktionen verlangt eine ausdrückliche
Bestätigung (acknowledge_unknown=True). Ein Neustart wiederholt also nichts von selbst.

Idempotenz: jeder ändernde Befehl kann einen Idempotenzschlüssel tragen. Gleicher Schlüssel mit gleichem Inhalt:
die frühere Antwort kommt zurück (replayed=True), nichts passiert noch einmal. Gleicher Schlüssel, anderer Inhalt:
IdempotencyConflict. Für das Anlegen gibt es einen Index `<root>/keys/`, der vor der Aufgabe geschrieben wird.
Der Run bei Hermes bekommt einen festen Schlüssel `nuorb-<task>-<attempt>` (Hermes hält ihn 24 h dauerhaft).

Budget: Token, Laufzeit (Sekunden in planning/running), Schritte (Modellrunden), Werkzeugaufrufe, Wiederholungen,
Kosten (lokal 0; Schätzungen werden als solche markiert). Überschreitung → paused mit Grund `budget_<feld>`, der
Adapter stoppt dann den Hermes-Run. Weiter geht es erst, wenn das Budget erhöht wurde. Harte Grenzen (Freigabe
wartet zu lange, deadline_at) → timed_out.
"""
from __future__ import annotations

import contextlib
import copy
import errno
import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Protocol

import nuorb_fsops as fs

# ------------------------------------------------------------------ Zustände und Übergänge
QUEUED, PLANNING, RUNNING, WAITING = "queued", "planning", "running", "waiting_for_approval"
PAUSED, COMPLETED, FAILED, CANCELLED = "paused", "completed", "failed", "cancelled"
INTERRUPTED, TIMED_OUT = "interrupted", "timed_out"

STATES = (QUEUED, PLANNING, RUNNING, WAITING, PAUSED, COMPLETED, FAILED, CANCELLED, INTERRUPTED, TIMED_OUT)
LABELS_DE = {
    QUEUED: "Wartet auf Start", PLANNING: "Plant", RUNNING: "Läuft", WAITING: "Wartet auf Freigabe",
    PAUSED: "Pausiert", COMPLETED: "Abgeschlossen", FAILED: "Fehlgeschlagen", CANCELLED: "Abgebrochen",
    INTERRUPTED: "Unterbrochen", TIMED_OUT: "Zeit überschritten",
}
ACTIVE = frozenset({PLANNING, RUNNING, WAITING})          # ein Run bei Hermes kann laufen
CLOCKED = frozenset({PLANNING, RUNNING})                  # zählt zur Laufzeit (Warten auf den Menschen nicht)
TERMINAL = frozenset({COMPLETED, FAILED, CANCELLED, TIMED_OUT})

# Von → erlaubte Ziele. interrupted ist absichtlich nicht endgültig: der Mensch entscheidet (fortsetzen oder abbrechen).
# paused/interrupted → queued ist „fortsetzen“; ein neuer Run in derselben Hermes-Session setzt den Verlauf fort.
TRANSITIONS: dict[str, frozenset[str]] = {
    QUEUED: frozenset({PLANNING, RUNNING, PAUSED, CANCELLED, FAILED}),
    PLANNING: frozenset({RUNNING, WAITING, PAUSED, CANCELLED, FAILED, INTERRUPTED, TIMED_OUT}),
    RUNNING: frozenset({WAITING, PAUSED, COMPLETED, FAILED, CANCELLED, INTERRUPTED, TIMED_OUT}),
    WAITING: frozenset({RUNNING, PAUSED, CANCELLED, FAILED, INTERRUPTED, TIMED_OUT}),
    PAUSED: frozenset({QUEUED, CANCELLED}),
    INTERRUPTED: frozenset({QUEUED, CANCELLED, FAILED}),
    COMPLETED: frozenset(), FAILED: frozenset(), CANCELLED: frozenset(), TIMED_OUT: frozenset(),
}
assert set(TRANSITIONS) == set(STATES)
# Ziele, die ein volles Protokoll noch annimmt (machen die Lage sicherer, nie unsicherer).
SAFE_TARGETS = frozenset({PAUSED, CANCELLED, INTERRUPTED, FAILED, TIMED_OUT})

BUDGET_FIELDS = ("max_tokens", "max_runtime_s", "max_steps", "max_tool_calls", "max_retries", "max_cost",
                 "approval_timeout_s", "deadline_at")
DEFAULT_BUDGET = {"max_tokens": 200_000, "max_runtime_s": 3600, "max_steps": 200, "max_tool_calls": 400,
                  "max_retries": 3, "max_cost": 0.0, "approval_timeout_s": 86_400, "deadline_at": None}
APPROVAL_CHOICES = ("once", "deny")       # session/always nicht: Freigaben laufen über NuOrbs eigenes Rechtemodell

MAX_LOG = 4 << 20             # Protokoll je Aufgabe
SOFT_LOG = MAX_LOG - (64 << 10)
MAX_LINE = 64 << 10
MAX_STATE = 2 << 20
MAX_TEXT = 4000               # einzelne Textfelder (Titel, Vorschau, Fehler)
MAX_PROMPT = 32 << 10
MAX_OUTPUT_TAIL = 32 << 10
MAX_ACTIONS = 2000
TASK_ID = re.compile(r"t_[0-9a-f]{16}")
KEY_RE = re.compile(r"[\x21-\x7e]{1,200}")
LAYOUT_VERSION = 1


# ------------------------------------------------------------------ Fehler
class TaskError(Exception):
    code = "task_error"


class InvalidTransition(TaskError):
    code = "invalid_transition"


class TaskLocked(TaskError):
    code = "task_locked"


class TaskNotFound(TaskError):
    code = "task_not_found"


class IdempotencyConflict(TaskError):
    code = "idempotency_conflict"


class NeedsDecision(TaskError):
    code = "needs_decision"


class BudgetExceeded(TaskError):
    code = "budget_exceeded"


class LogFull(TaskError):
    code = "event_log_full"


class Corrupt(TaskError):
    """Protokoll oder Abbild passt nicht (Manipulation, Beschädigung). Führt zum Sperren der Aufgabe."""
    code = "corrupt"


@dataclass
class Result:
    task: dict
    replayed: bool = False


# ------------------------------------------------------------------ Hilfen
def _text(v: Any, limit: int = MAX_TEXT) -> str:
    s = v if isinstance(v, str) else ("" if v is None else str(v))
    return s if len(s) <= limit else s[:limit] + "…"


def _num(v: Any, what: str, *, allow_none: bool = False, integer: bool = False) -> Any:
    if v is None and allow_none:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v < 0 or v in (float("inf"),):
        raise TaskError(f"{what}: keine gültige Zahl")
    return int(v) if integer else float(v) if isinstance(v, float) else v


def _canon(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _fingerprint(cmd: str, args: dict) -> str:
    return _sha(_canon({"cmd": cmd, "args": args}))


def _check_key(key: str | None) -> str | None:
    if key is None:
        return None
    if not isinstance(key, str) or not KEY_RE.fullmatch(key):
        raise TaskError("Idempotenzschlüssel: 1 bis 200 sichtbare ASCII-Zeichen")
    return key


def normalize_budget(raw: dict | None, base: dict | None = None) -> dict:
    out = dict(base or DEFAULT_BUDGET)
    for k, v in (raw or {}).items():
        if k not in BUDGET_FIELDS:
            raise TaskError(f"unbekanntes Budgetfeld {k!r}")
        integer = k in ("max_tokens", "max_steps", "max_tool_calls", "max_retries")
        out[k] = _num(v, k, allow_none=True, integer=integer)
    return out


def _new_usage() -> dict:
    return {"tokens_in": 0, "tokens_out": 0, "runtime_s": 0.0, "steps": 0, "tool_calls": 0, "cost": 0.0,
            "cost_estimated": False}


def budget_problem(task: dict, now: float | None = None) -> str | None:
    """Erstes überschrittenes Budget als Grund `budget_<feld>` (für Pause), sonst None. Laufzeit mit now inklusive
    des laufenden Abschnitts."""
    b, u = task["budget"], task["usage"]
    runtime = u["runtime_s"]
    if now is not None and task.get("clock_since") is not None:
        runtime += max(0.0, now - task["clock_since"])
    checks = (("tokens", b.get("max_tokens"), u["tokens_in"] + u["tokens_out"]),
              ("runtime", b.get("max_runtime_s"), runtime),
              ("steps", b.get("max_steps"), u["steps"]),
              ("tool_calls", b.get("max_tool_calls"), u["tool_calls"]),
              ("cost", b.get("max_cost") if b.get("max_cost") else None, u["cost"]),   # 0 = kein Kostenbudget (lokal)
              ("retries", b.get("max_retries"), max(0, task["attempt"] - 1)))
    for name, limit, value in checks:
        if limit is not None and value > limit:
            return f"budget_{name}"
    return None


def _budget_reached(task: dict, now: float | None = None) -> str | None:
    """Wie budget_problem, aber schon das Erreichen zählt (Fortsetzen ohne Luft wäre sofort wieder pausiert)."""
    b, u = task["budget"], task["usage"]
    for name, limit, value in (("tokens", b.get("max_tokens"), u["tokens_in"] + u["tokens_out"]),
                               ("runtime", b.get("max_runtime_s"), u["runtime_s"]),
                               ("steps", b.get("max_steps"), u["steps"]),
                               ("tool_calls", b.get("max_tool_calls"), u["tool_calls"]),
                               ("cost", b.get("max_cost") if b.get("max_cost") else None, u["cost"]),
                               ):
        if limit is not None and value >= limit:
            return f"budget_{name}"
    # Wiederholungen: der nächste Run wäre Wiederholung Nr. attempt, erlaubt sind max_retries
    if b.get("max_retries") is not None and task["attempt"] > b["max_retries"]:
        return "budget_retries"
    return None


# ------------------------------------------------------------------ Faltung: Ereignisse → Zustand (rein, deterministisch)
EVENT_TYPES = ("task.created", "transition", "command", "budget.set", "usage", "run.submitting", "run.linked",
               "run.ended", "action.started", "action.finished", "action.unknown", "actions.acknowledged",
               "approval.pending", "approval.settled", "output", "note")


def _apply(task: dict | None, ev: dict, ts: float) -> dict:
    """Ein Ereignis anwenden. Wirft Corrupt bei allem, was nicht passt (auch im Betrieb: dann wird nichts geschrieben)."""
    if not isinstance(ev, dict) or not isinstance(ev.get("data"), dict) or ev.get("type") not in EVENT_TYPES:
        raise Corrupt(f"unbekanntes Ereignis {str(ev)[:80]}")
    t, d = ev["type"], ev["data"]
    if t == "task.created":
        if task is not None:
            raise Corrupt("task.created doppelt")
        if not isinstance(d.get("id"), str) or not TASK_ID.fullmatch(d["id"]):
            raise Corrupt("ungültige Aufgaben-ID")
        return {
            "v": LAYOUT_VERSION, "id": d["id"], "title": _text(d.get("title")), "prompt": _text(d.get("prompt"), MAX_PROMPT),
            "kind": _text(d.get("kind") or "coding", 40), "session_id": _text(d.get("session_id"), 200),
            "state": QUEUED, "reason": "created", "created_at": ts, "updated_at": ts,
            "budget": normalize_budget(d.get("budget") or {}, DEFAULT_BUDGET), "usage": _new_usage(),
            "attempt": 0, "run_id": None, "run_active": False, "clock_since": None, "waiting_since": None,
            "actions": {}, "pending_approval": None, "commands": {}, "output_tail": "", "error": None,
            "create_key": d.get("create_key"),
        }
    if task is None:
        raise Corrupt("Ereignis vor task.created")
    task["updated_at"] = ts
    if t == "transition":
        src, dst = d.get("from"), d.get("to")
        if src != task["state"]:
            raise Corrupt(f"Übergang von {src!r}, Zustand ist {task['state']!r}")
        if dst not in TRANSITIONS.get(src, ()):
            raise InvalidTransition(f"{src} → {dst} nicht erlaubt")
        if src in CLOCKED and task["clock_since"] is not None:
            task["usage"]["runtime_s"] = round(task["usage"]["runtime_s"] + max(0.0, ts - task["clock_since"]), 3)
            task["clock_since"] = None
        if dst in CLOCKED:
            task["clock_since"] = ts
        task["waiting_since"] = ts if dst == WAITING else None
        if dst != WAITING:
            task["pending_approval"] = None
        task["state"], task["reason"] = dst, _text(d.get("reason") or "", 200)
        if dst in (FAILED, TIMED_OUT) and d.get("error"):
            task["error"] = _text(d.get("error"))
    elif t == "command":
        key = d.get("key")
        if not isinstance(key, str) or key in task["commands"]:
            raise Corrupt("Befehlsschlüssel ungültig oder doppelt")
        task["commands"][key] = {"cmd": _text(d.get("cmd"), 40), "fp": _text(d.get("fp"), 64), "at": ts}
    elif t == "budget.set":
        task["budget"] = normalize_budget(d.get("budget") or {}, task["budget"])
    elif t == "usage":
        u = task["usage"]
        for k in ("tokens_in", "tokens_out", "steps", "tool_calls"):
            u[k] += _num(d.get(k, 0), k, integer=True)
        u["cost"] = round(u["cost"] + _num(d.get("cost", 0), "cost"), 6)
        u["cost_estimated"] = bool(u["cost_estimated"] or d.get("cost_estimated"))
    elif t == "run.submitting":
        attempt = _num(d.get("attempt"), "attempt", integer=True)
        if attempt != task["attempt"] + 1:
            raise Corrupt("Versuchsnummer springt")
        task["attempt"], task["run_id"], task["run_active"] = attempt, None, True
        _action(task, f"run:{attempt}", "run_submit", "started", _text(d.get("idempotency_key"), 300))
    elif t == "run.linked":
        task["run_id"] = _text(d.get("run_id"), 200)
        _action(task, f"run:{task['attempt']}", "run_submit", "done", None)
    elif t == "run.ended":
        task["run_active"] = False
        task["last_run_status"] = _text(d.get("status"), 40)
        if d.get("error"):
            task["error"] = _text(d.get("error"))
    elif t == "action.started":
        _action(task, _text(d.get("id"), 200), _text(d.get("tool"), 100), "started", _text(d.get("preview")))
    elif t == "action.finished":
        _action(task, _text(d.get("id"), 200), _text(d.get("tool"), 100), "failed" if d.get("error") else "done",
                _text(d.get("preview")) if d.get("preview") else None)
    elif t == "action.unknown":
        a = task["actions"].get(d.get("id"))
        if a is None or a["status"] != "started":
            raise Corrupt("action.unknown ohne begonnene Aktion")
        a["status"] = "unknown"
    elif t == "actions.acknowledged":
        for a in task["actions"].values():
            if a["status"] == "unknown":
                a["status"] = "unknown_acknowledged"
    elif t == "approval.pending":
        task["pending_approval"] = {k: _text(d.get(k), 2000) for k in
                                    ("request_id", "execution_generation", "command", "description", "kind")}
    elif t == "approval.settled":
        task["pending_approval"] = None
    elif t == "output":
        task["output_tail"] = (task["output_tail"] + _text(d.get("text"), MAX_LINE))[-MAX_OUTPUT_TAIL:]
    return task


def _action(task: dict, aid: str, tool: str, status: str, preview: str | None) -> None:
    acts = task["actions"]
    a = acts.get(aid)
    if a is None:
        if len(acts) >= MAX_ACTIONS:   # älteste abgeschlossene vergessen, offene nie
            for k in [k for k, v in acts.items() if v["status"] in ("done", "failed")][: len(acts) - MAX_ACTIONS + 1]:
                del acts[k]
        a = acts[aid] = {"tool": tool, "status": status, "preview": preview or ""}
    else:
        if a["status"] != "started" and status in ("done", "failed"):
            return   # Ergebnis zu einer schon unbekannt gemeldeten Aktion: als Notiz behandeln, Status bleibt sichtbar
        a["status"] = status
        if preview:
            a["result"] = preview
    if status == "started":
        a["preview"] = preview or a.get("preview", "")


def open_actions(task: dict) -> list[str]:
    return [k for k, v in task["actions"].items() if v["status"] == "started"]


def unknown_actions(task: dict) -> list[str]:
    return [k for k, v in task["actions"].items() if v["status"] == "unknown"]


# ------------------------------------------------------------------ Speicher
def default_root() -> Path:
    import nuorb_common
    return nuorb_common.J / "tasks"


@dataclass
class _Loaded:
    task: dict | None
    seq: int
    head: str
    size: int
    locked: str | None = None


class TaskStore:
    """Aufgaben im NuOrb-Zustandsbereich. Thread- und prozesssicher (RLock + flock auf <root>/.lock)."""

    def __init__(self, root: Path | str | None = None, *, clock: Callable[[], float] = time.time,
                 uid: int | None = None):
        self.root = Path(root) if root is not None else default_root()
        self.clock = clock
        self.uid = os.geteuid() if uid is None else uid
        self._lock = threading.RLock()
        self._cache: dict[str, tuple[tuple, _Loaded]] = {}
        self._locked: dict[str, str] = {}
        parent = self.root.parent
        pfd = fs.open_dir(str(parent), trusted=None)
        try:
            os.close(fs.mkdir_at(pfd, self.root.name, 0o700))
        finally:
            os.close(pfd)
        rfd = self._root_fd()
        try:
            os.close(fs.mkdir_at(rfd, "keys", 0o700))
        finally:
            os.close(rfd)

    # ---------------- Deskriptoren und Prüfung
    def _check_dir(self, fd: int, what: str) -> None:
        fs.check_dir_stat(os.fstat(fd), {self.uid}, what)
        if stat.S_IMODE(os.fstat(fd).st_mode) & 0o077:
            raise fs.UnsafePath(errno.EPERM, "Ordner für andere zugänglich", what)

    def _root_fd(self) -> int:
        fd = fs.open_dir(str(self.root))   # jede Komponente O_NOFOLLOW
        try:
            self._check_dir(fd, str(self.root))
            return fd
        except BaseException:
            os.close(fd)
            raise

    def _task_fd(self, rfd: int, tid: str, create: bool = False) -> int:
        if not TASK_ID.fullmatch(tid):
            raise TaskNotFound(tid)
        if create:
            fd = fs.mkdir_at(rfd, tid, 0o700)
        else:
            try:
                fd = os.open(tid, fs.O_DIR, dir_fd=rfd)
            except FileNotFoundError:
                raise TaskNotFound(tid) from None
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise fs.UnsafePath(exc.errno, "kein Ordner (Symlink oder Datei)", tid) from None
                raise
        try:
            self._check_dir(fd, tid)
            return fd
        except BaseException:
            os.close(fd)
            raise

    def _check_file(self, st: os.stat_result, name: str) -> None:
        if not stat.S_ISREG(st.st_mode):
            raise fs.UnsafePath(errno.EINVAL, "keine reguläre Datei", name)
        if st.st_uid != self.uid or stat.S_IMODE(st.st_mode) & 0o077 or st.st_nlink != 1:
            raise fs.UnsafePath(errno.EPERM, "Besitzer, Modus oder Links falsch", name)

    @contextlib.contextmanager
    def _mutex(self):
        with self._lock:
            rfd = self._root_fd()
            try:
                lfd = os.open(".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=rfd)
            except BaseException:
                os.close(rfd)
                raise
            try:
                self._check_file(os.fstat(lfd), ".lock")
                fcntl.flock(lfd, fcntl.LOCK_EX)
                yield rfd
            finally:
                os.close(lfd)
                os.close(rfd)

    # ---------------- Laden (fail closed)
    def _read_log(self, tfd: int, tid: str) -> tuple[list[dict], int, str, int]:
        """(Datensätze, letzte seq, Kopf-Hash, Größe). Schneidet nur eine abgerissene letzte Zeile ab."""
        try:
            fd, st = fs.open_file(tfd, "events.jsonl", flags=os.O_RDWR)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise fs.UnsafePath(errno.ELOOP, "Symlink", "events.jsonl") from None
            raise
        try:
            self._check_file(st, "events.jsonl")
            if st.st_size > MAX_LOG:
                raise Corrupt("Protokoll größer als erlaubt")
            data = b""
            while len(data) < st.st_size:
                b = os.pread(fd, st.st_size - len(data), len(data))
                if not b:
                    break
                data += b
            if data and not data.endswith(b"\n"):
                cut = data.rfind(b"\n") + 1
                os.ftruncate(fd, cut)
                os.fsync(fd)
                data = data[:cut]
            records, prev, seq = [], "", 0
            for line in data.split(b"\n")[:-1] if data else []:
                try:
                    rec = json.loads(line)
                except ValueError:
                    raise Corrupt(f"Zeile {seq + 1} kein JSON") from None
                if not isinstance(rec, dict) or rec.get("seq") != seq + 1 or rec.get("prev") != prev \
                        or not isinstance(rec.get("ts"), (int, float)) or not isinstance(rec.get("events"), list):
                    raise Corrupt(f"Kette bricht bei Zeile {seq + 1}")
                if rec.get("task") != tid:
                    raise Corrupt("Zeile gehört zu anderer Aufgabe")
                records.append(rec)
                prev, seq = _sha(line), seq + 1
            return records, seq, prev, len(data)
        finally:
            os.close(fd)

    def _load(self, rfd: int, tid: str) -> _Loaded:
        tfd = self._task_fd(rfd, tid)
        try:
            if not os.listdir(tfd):
                raise TaskNotFound(tid)   # Absturz zwischen Ordner und erstem Protokolleintrag
            sig = self._sig(tfd)
            cached = self._cache.get(tid)
            if cached and cached[0] == sig:
                return cached[1]
            records, seq, head, size = self._read_log(tfd, tid)
            if not records:
                raise Corrupt("leeres Protokoll")
            task = None
            for rec in records:
                for ev in rec["events"]:
                    task = _apply(task, ev, float(rec["ts"]))
            if task is None or task["id"] != tid:
                raise Corrupt("Aufgaben-ID passt nicht")
            snap = fs.read_at(tfd, "state.json", MAX_STATE)
            if snap is None and seq == 1:   # Absturz nach dem ersten Eintrag, vor dem ersten Abbild
                self._write_snapshot(tfd, task, seq, head)
                snap = fs.read_at(tfd, "state.json", MAX_STATE)
            if snap is None:
                raise Corrupt("state.json fehlt")
            try:
                sst = os.stat("state.json", dir_fd=tfd, follow_symlinks=False)
                self._check_file(sst, "state.json")
                s = json.loads(snap)
            except ValueError:
                raise Corrupt("state.json kein JSON") from None
            if not isinstance(s, dict) or not isinstance(s.get("seq"), int):
                raise Corrupt("state.json ohne seq")
            if s["seq"] > seq:
                raise Corrupt("Zustand weiter als Protokoll (Protokoll gekürzt?)")
            if s["seq"] == seq:
                if s.get("head") != head or s.get("task") != json.loads(_canon(task)):
                    raise Corrupt("state.json weicht vom Protokoll ab")
            else:
                # Absturz zwischen Anhängen und Abbild: das Abbild muss zum damaligen Stand passen, dann neu schreiben
                prefix, part = None, None
                for rec in records[: s["seq"]]:
                    for ev in rec["events"]:
                        part = _apply(part, ev, float(rec["ts"]))
                prefix = _sha(_line_bytes(records[s["seq"] - 1])) if s["seq"] else ""
                if s.get("head") != prefix or s.get("task") != json.loads(_canon(part)):
                    raise Corrupt("state.json passt zu keinem Stand des Protokolls")
                self._write_snapshot(tfd, task, seq, head)
            loaded = _Loaded(task, seq, head, size)
            self._cache[tid] = (self._sig(tfd), loaded)
            self._locked.pop(tid, None)
            return loaded
        finally:
            os.close(tfd)

    @staticmethod
    def _sig(tfd: int) -> tuple:
        out = []
        for n in ("events.jsonl", "state.json"):
            try:
                st = os.stat(n, dir_fd=tfd, follow_symlinks=False)
                out.append((st.st_ino, st.st_size, st.st_mtime_ns, st.st_mode, st.st_uid))
            except FileNotFoundError:
                out.append(None)
        return tuple(out)

    def _load_or_lock(self, rfd: int, tid: str) -> _Loaded:
        try:
            return self._load(rfd, tid)
        except TaskNotFound:
            raise
        except (Corrupt, InvalidTransition, fs.UnsafePath, TaskError, OSError, ValueError, KeyError, TypeError) as exc:
            reason = f"{type(exc).__name__}: {exc}"[:300]
            self._locked[tid] = reason
            self._cache.pop(tid, None)
            raise TaskLocked(f"Aufgabe {tid} gesperrt: {reason}") from None

    def _write_snapshot(self, tfd: int, task: dict, seq: int, head: str) -> None:
        fs.write_at(tfd, "state.json", _canon({"v": LAYOUT_VERSION, "seq": seq, "head": head, "task": task}), 0o600)

    # ---------------- Schreiben
    def _commit(self, rfd: int, tid: str, loaded: _Loaded | None, events: list[dict], *, create: bool = False) -> dict:
        """Ereignisse prüfen (auf einer Kopie falten), als eine Zeile anhängen (fsync), dann Abbild schreiben."""
        ts = self.clock()
        task = copy.deepcopy(loaded.task) if loaded else None
        for ev in events:
            task = _apply(task, ev, ts)
        seq, head, size = (loaded.seq, loaded.head, loaded.size) if loaded else (0, "", 0)
        rec = {"seq": seq + 1, "ts": ts, "prev": head, "task": tid, "events": events}
        line = _line_bytes(rec)
        if len(line) + 1 > MAX_LINE:
            raise LogFull("Ereignis zu groß")
        safe = all(ev["type"] != "transition" or ev["data"].get("to") in SAFE_TARGETS for ev in events) and \
            all(ev["type"] in ("transition", "command", "run.ended", "note", "action.unknown", "approval.settled")
                for ev in events)
        if size + len(line) + 1 > MAX_LOG or (size + len(line) + 1 > SOFT_LOG and not safe):
            raise LogFull("Ereignisprotokoll voll")
        tfd = self._task_fd(rfd, tid, create=create)
        try:
            fd = os.open("events.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600,
                         dir_fd=tfd)
            try:
                st = os.fstat(fd)
                self._check_file(st, "events.jsonl")
                if st.st_size != size:
                    raise Corrupt("Protokoll wurde nebenher verändert")
                os.write(fd, line + b"\n")
                os.fsync(fd)
            finally:
                os.close(fd)
            new_head = _sha(line)
            self._write_snapshot(tfd, task, seq + 1, new_head)
            self._cache[tid] = (self._sig(tfd), _Loaded(task, seq + 1, new_head, size + len(line) + 1))
        finally:
            os.close(tfd)
        return task

    def _commit_guarded(self, rfd: int, tid: str, loaded: _Loaded, events: list[dict]) -> dict:
        """Wie _commit; ist das Protokoll fast voll, wird die Aufgabe stattdessen pausiert (wenn möglich)."""
        try:
            return self._commit(rfd, tid, loaded, events)
        except LogFull:
            st = loaded.task["state"]
            if PAUSED in TRANSITIONS[st] and loaded.task.get("reason") != "event_log_full":
                with contextlib.suppress(LogFull):
                    self._commit(rfd, tid, loaded, [_tr(st, PAUSED, "event_log_full")])
            raise

    # ---------------- Idempotenz
    def _replay(self, task: dict, key: str | None, cmd: str, fp: str) -> bool:
        if key is None:
            return False
        rec = task["commands"].get(key)
        if rec is None:
            return False
        if rec["cmd"] != cmd or rec["fp"] != fp:
            raise IdempotencyConflict(f"Schlüssel {key!r} wurde für einen anderen Befehl benutzt")
        return True

    def _run_command(self, tid: str, cmd: str, args: dict, key: str | None,
                     build: Callable[[dict], list[dict]]) -> Result:
        key = _check_key(key)
        fp = _fingerprint(cmd, {"task": tid, **args})
        with self._mutex() as rfd:
            loaded = self._load_or_lock(rfd, tid)
            if self._replay(loaded.task, key, cmd, fp):
                return Result(copy.deepcopy(loaded.task), replayed=True)
            events = build(copy.deepcopy(loaded.task))
            if key is not None:
                events.append({"type": "command", "data": {"key": key, "cmd": cmd, "fp": fp}})
            return Result(copy.deepcopy(self._commit_guarded(rfd, tid, loaded, events)))

    # ---------------- öffentliche Befehle
    def create(self, title: str, prompt: str, *, budget: dict | None = None, kind: str = "coding",
               session_id: str | None = None, key: str | None = None) -> Result:
        key = _check_key(key)
        budget = normalize_budget(budget)
        args = {"title": _text(title), "prompt": _text(prompt, MAX_PROMPT), "budget": budget, "kind": kind,
                "session_id": session_id}
        fp = _fingerprint("create", args)
        with self._mutex() as rfd:
            tid = None
            if key is not None:
                kfd = fs.open_dir("keys", dir_fd=rfd)
                try:
                    self._check_dir(kfd, "keys")
                    kname = _sha(key.encode())[:40] + ".json"
                    raw = fs.read_at(kfd, kname, 4096)
                    if raw is not None:
                        rec = json.loads(raw)
                        if rec.get("fp") != fp:
                            raise IdempotencyConflict(f"Schlüssel {key!r} wurde für eine andere Aufgabe benutzt")
                        tid = rec["task"]
                        try:
                            return Result(copy.deepcopy(self._load_or_lock(rfd, tid).task), replayed=True)
                        except TaskNotFound:
                            pass   # Absturz nach dem Index, vor der Aufgabe: mit derselben ID anlegen
                    else:
                        tid = "t_" + secrets.token_hex(8)
                        fs.write_at(kfd, kname, _canon({"task": tid, "fp": fp}), 0o600)
                finally:
                    os.close(kfd)
            tid = tid or "t_" + secrets.token_hex(8)
            with contextlib.suppress(FileNotFoundError):
                os.stat(tid, dir_fd=rfd, follow_symlinks=False)
                with contextlib.suppress(TaskNotFound):   # halb angelegt (Ordner ohne Protokoll): nur weiter, wenn leer
                    tfd = self._task_fd(rfd, tid)
                    try:
                        if os.listdir(tfd):
                            raise Corrupt(f"Ordner {tid} existiert schon")
                    finally:
                        os.close(tfd)
            sid = session_id or f"nuorb-task-{tid[2:]}"
            ev = {"type": "task.created", "data": {"id": tid, "title": args["title"], "prompt": args["prompt"],
                                                   "budget": budget, "kind": kind, "session_id": sid,
                                                   "create_key": key}}
            task = self._commit(rfd, tid, None, [ev], create=True)
            return Result(copy.deepcopy(task))

    def get(self, tid: str) -> dict:
        with self._mutex() as rfd:
            return copy.deepcopy(self._load_or_lock(rfd, tid).task)

    def list(self) -> list[dict]:
        """Alle Aufgaben, gesperrte als {"id", "locked": Grund}. Fremde Einträge im Ordner werden übergangen."""
        out = []
        with self._mutex() as rfd:
            for name in sorted(os.listdir(rfd)):
                if not TASK_ID.fullmatch(name):
                    continue
                try:
                    t = self._load_or_lock(rfd, name).task
                    out.append({k: copy.deepcopy(t[k]) for k in
                                ("id", "title", "state", "reason", "created_at", "updated_at", "usage", "budget",
                                 "attempt", "run_active")} | {"label": LABELS_DE[t["state"]], "locked": None})
                except TaskLocked:
                    out.append({"id": name, "locked": self._locked.get(name, "gesperrt"), "state": None})
                except TaskNotFound:
                    continue
        return out

    def locked(self) -> dict[str, str]:
        return dict(self._locked)

    def transition(self, tid: str, to: str, reason: str, *, key: str | None = None, error: str | None = None) -> Result:
        """Niedrige Ebene (für Orchestrator und Tests): genau ein geprüfter Übergang."""
        def build(t):
            _ensure(t, to)
            return [_tr(t["state"], to, reason, error)]
        return self._run_command(tid, "transition", {"to": to, "reason": reason}, key, build)

    def plan(self, tid: str, *, key: str | None = None) -> Result:
        return self.transition(tid, PLANNING, "planning", key=key)

    def pause(self, tid: str, reason: str = "user", *, key: str | None = None) -> Result:
        def build(t):
            _ensure(t, PAUSED)
            return [_tr(t["state"], PAUSED, reason)]
        return self._run_command(tid, "pause", {"reason": reason}, key, build)

    def cancel(self, tid: str, reason: str = "user", *, key: str | None = None) -> Result:
        def build(t):
            _ensure(t, CANCELLED)
            return [_tr(t["state"], CANCELLED, reason)]
        return self._run_command(tid, "cancel", {"reason": reason}, key, build)

    def resume(self, tid: str, *, acknowledge_unknown: bool = False, key: str | None = None) -> Result:
        """paused/interrupted → queued. Unbekannte Aktionen brauchen acknowledge_unknown, ein ausgeschöpftes Budget
        muss vorher erhöht werden, ein volles Protokoll lässt sich nicht fortsetzen."""
        def build(t):
            _ensure(t, QUEUED)
            if t["reason"] == "event_log_full":
                raise LogFull("Ereignisprotokoll voll, Aufgabe kann nicht fortgesetzt werden")
            reached = _budget_reached(t)
            if reached:
                raise BudgetExceeded(f"Budget ausgeschöpft ({reached}), erst erhöhen")
            evs = []
            if t["run_active"]:
                if not acknowledge_unknown:
                    raise NeedsDecision("früherer Run bei Hermes nicht sicher beendet (reconcile oder bestätigen)")
                evs.append({"type": "run.ended", "data": {"status": "abandoned"}})
            offen = open_actions(t)          # begonnen, nie beendet: ohne Run-Ende ebenso unbekannt
            if unknown_actions(t) or offen:
                if not acknowledge_unknown:
                    raise NeedsDecision("Ergebnis früherer Aktionen unbekannt: "
                                        + ", ".join((unknown_actions(t) + offen)[:10]))
                evs += [{"type": "action.unknown", "data": {"id": a}} for a in offen]
                evs.append({"type": "actions.acknowledged", "data": {}})
            return evs + [_tr(t["state"], QUEUED, "resumed")]
        return self._run_command(tid, "resume", {"ack": bool(acknowledge_unknown)}, key, build)

    def set_budget(self, tid: str, budget: dict, *, key: str | None = None) -> Result:
        norm = {k: v for k, v in normalize_budget(budget, {}).items() if k in budget}

        def build(t):
            if t["state"] in TERMINAL:
                raise InvalidTransition("Aufgabe ist beendet")
            return [{"type": "budget.set", "data": {"budget": norm}}]
        return self._run_command(tid, "set_budget", {"budget": norm}, key, build)

    # ---------------- vom Adapter genutzt
    def begin_run(self, tid: str, *, key: str | None = None) -> tuple[Result, str]:
        """queued → running, Run-Übermittlung als begonnene externe Aktion. (Ergebnis, Hermes-Idempotenzschlüssel)."""
        def build(t):
            if t["state"] != QUEUED:
                raise InvalidTransition(f"Start nur aus queued, Zustand ist {t['state']}")
            reached = _budget_reached(t) if t["attempt"] else None
            if reached:
                raise BudgetExceeded(f"Budget ausgeschöpft ({reached})")
            attempt = t["attempt"] + 1
            return [_tr(QUEUED, RUNNING, "run_start"),
                    {"type": "run.submitting", "data": {"attempt": attempt,
                                                        "idempotency_key": run_key(tid, attempt)}}]
        res = self._run_command(tid, "start", {}, key, build)
        return res, run_key(tid, res.task["attempt"])

    def record(self, tid: str, events: list[dict], *, check_budget: bool = True) -> tuple[dict, str | None]:
        """Ereignisse aus dem Run anhängen. Danach Budget prüfen: Überschreitung → paused (Grund) bzw. timed_out.
        Gibt (Aufgabe, Grund oder None) zurück; ein Grund heißt: der Run muss gestoppt werden."""
        with self._mutex() as rfd:
            loaded = self._load_or_lock(rfd, tid)
            task = self._commit_guarded(rfd, tid, loaded, events) if events else loaded.task
            stop = None
            if check_budget:
                stop = self._budget_events(task)
                if stop:
                    loaded = self._load_or_lock(rfd, tid)
                    task = self._commit_guarded(rfd, tid, loaded, [stop[1]])
                    stop = stop[0]
            return copy.deepcopy(task), stop

    def tick(self, tid: str) -> tuple[dict, str | None]:
        """Zeitbudgets prüfen (Laufzeit, Wartezeit auf Freigabe, deadline_at). Für einen Zeitgeber im Panel."""
        return self.record(tid, [])

    def _budget_events(self, task: dict) -> tuple[str, dict] | None:
        st, now, b = task["state"], self.clock(), task["budget"]
        if st not in ACTIVE:
            return None
        if b.get("deadline_at") is not None and now > b["deadline_at"]:
            return "deadline", _tr(st, TIMED_OUT, "deadline", "Frist überschritten")
        if st == WAITING and b.get("approval_timeout_s") is not None and task.get("waiting_since") is not None \
                and now - task["waiting_since"] > b["approval_timeout_s"]:
            return "approval_timeout", _tr(st, TIMED_OUT, "approval_timeout", "Freigabe kam nicht rechtzeitig")
        problem = budget_problem(task, now)
        if problem:
            return problem, _tr(st, PAUSED, problem)
        return None

    # ---------------- Absturz
    def recover(self) -> dict[str, str]:
        """Beim Start: aktive Aufgaben → interrupted, offene Aktionen → unknown. {Aufgabe: Ergebnis}."""
        report = {}
        with self._mutex() as rfd:
            for name in sorted(os.listdir(rfd)):
                if not TASK_ID.fullmatch(name):
                    continue
                try:
                    loaded = self._load_or_lock(rfd, name)
                except TaskLocked:
                    report[name] = "locked"
                    continue
                except TaskNotFound:
                    continue
                t = loaded.task
                evs = [{"type": "action.unknown", "data": {"id": a}} for a in open_actions(t)]
                if t["state"] in ACTIVE:
                    if t["pending_approval"]:
                        evs.append({"type": "approval.settled", "data": {"by": "restart"}})
                    evs.append(_tr(t["state"], INTERRUPTED, "process_restart"))
                # run_active bleibt: ob der Run bei Hermes weiterläuft, klärt reconcile() oder der Mensch
                if evs:
                    try:
                        self._commit(rfd, name, loaded, evs)
                        report[name] = "interrupted" if t["state"] in ACTIVE else "actions_unknown"
                    except LogFull:
                        report[name] = "log_full"
        return report


def _line_bytes(rec: dict) -> bytes:
    return json.dumps(rec, ensure_ascii=False, separators=(",", ":")).encode()


def _tr(src: str, dst: str, reason: str, error: str | None = None) -> dict:
    d = {"from": src, "to": dst, "reason": reason}
    if error:
        d["error"] = _text(error)
    return {"type": "transition", "data": d}


def _ensure(task: dict, to: str) -> None:
    if to not in STATES:
        raise InvalidTransition(f"unbekannter Zustand {to!r}")
    if to not in TRANSITIONS[task["state"]]:
        raise InvalidTransition(f"{task['state']} → {to} nicht erlaubt")


def run_key(tid: str, attempt: int) -> str:
    return f"nuorb-{tid}-{attempt}"


# ------------------------------------------------------------------ Adapter zu Hermes /v1/runs
class TransportError(Exception):
    """definite=True: Hermes hat sicher abgelehnt (4xx). False: unklar, ob die Anfrage ankam (Netz, Zeitüberschreitung)."""

    def __init__(self, msg: str, *, definite: bool = False, status: int | None = None):
        super().__init__(msg)
        self.definite, self.status = definite, status


class RunsTransport(Protocol):
    def start_run(self, body: dict, idempotency_key: str) -> dict: ...
    def events(self, run_id: str) -> Iterable[dict]: ...
    def stop(self, run_id: str) -> dict: ...
    def approval(self, run_id: str, body: dict) -> dict: ...
    def get_run(self, run_id: str) -> dict: ...


def parse_sse(lines: Iterable[bytes]) -> Iterator[dict]:
    """SSE-Rahmen von Hermes (`id:`, `event:`, `data: <json>`, Kommentare `: keepalive`) → Ereignis-Dicts."""
    data: list[str] = []
    for raw in lines:
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        if not line:
            if data:
                try:
                    ev = json.loads("\n".join(data))
                except ValueError:
                    ev = None
                if isinstance(ev, dict):
                    yield ev
            data = []
        elif line.startswith("data:"):
            data.append(line[5:].lstrip(" "))
    if data:
        with contextlib.suppress(ValueError):
            ev = json.loads("\n".join(data))
            if isinstance(ev, dict):
                yield ev


class HttpTransport:
    """Echter Transport (urllib, Bearer API_SERVER_KEY, nur 127.0.0.1). In Unit-Tests nie benutzt."""

    def __init__(self, base: str = "http://127.0.0.1:8642", key: str = "", timeout: float = 30.0):
        if not re.fullmatch(r"http://(127\.0\.0\.1|localhost|\[::1\]):\d{1,5}", base):
            raise ValueError("Hermes-API nur über die lokale Schnittstelle")
        self.base, self.key, self.timeout = base, key, timeout

    def _req(self, method: str, path: str, body: dict | None = None, headers: dict | None = None,
             stream: bool = False):
        import urllib.error
        import urllib.request
        h = {"Authorization": f"Bearer {self.key}", "Content-Type": "application/json", **(headers or {})}
        req = urllib.request.Request(self.base + path, method=method, headers=h,
                                     data=None if body is None else json.dumps(body).encode())
        try:
            resp = urllib.request.urlopen(req, timeout=None if stream else self.timeout)  # noqa: S310 (lokal geprüft)
        except urllib.error.HTTPError as exc:
            raise TransportError(f"HTTP {exc.code}", definite=400 <= exc.code < 500, status=exc.code) from None
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise TransportError(f"Netzfehler: {exc}") from None
        if stream:
            return resp
        with resp:
            return json.loads(resp.read(1 << 20) or b"{}")

    def start_run(self, body: dict, idempotency_key: str) -> dict:
        return self._req("POST", "/v1/runs", body, {"Idempotency-Key": idempotency_key})

    def events(self, run_id: str) -> Iterable[dict]:
        resp = self._req("GET", f"/v1/runs/{run_id}/events", headers={"Accept": "text/event-stream"}, stream=True)
        with resp:
            yield from parse_sse(resp)

    def stop(self, run_id: str) -> dict:
        return self._req("POST", f"/v1/runs/{run_id}/stop", {})

    def approval(self, run_id: str, body: dict) -> dict:
        return self._req("POST", f"/v1/runs/{run_id}/approval", body)

    def get_run(self, run_id: str) -> dict:
        return self._req("GET", f"/v1/runs/{run_id}")


class HermesRunsAdapter:
    """Bildet eine Aufgabe auf Hermes-Runs ab. Hermes kennt keine Pause: Pausieren stoppt den Run, Fortsetzen startet
    einen neuen Run in derselben session_id (Hermes setzt den Verlauf fort)."""

    TERMINAL_EVENTS = {"run.completed": COMPLETED, "run.failed": FAILED, "run.cancelled": CANCELLED,
                       "run.interrupted": INTERRUPTED}

    def __init__(self, store: TaskStore, transport: RunsTransport, *, local_provider: bool = True,
                 cost_per_1k_tokens: float = 0.0):
        self.store, self.transport = store, transport
        self.local_provider, self.cost_per_1k = local_provider, cost_per_1k_tokens

    # ---------------- Start, Stop, Freigabe
    def start(self, tid: str, *, key: str | None = None) -> Result:
        res, ikey = self.store.begin_run(tid, key=key)
        if res.replayed or res.task.get("run_id") or not res.task["run_active"]:
            return res
        t = res.task
        body = {"input": t["prompt"] if t["attempt"] == 1 else "Setze die unterbrochene Aufgabe fort.",
                "session_id": t["session_id"]}
        try:
            r = self.transport.start_run(body, ikey)
        except TransportError as exc:
            if exc.definite:
                task, _ = self.store.record(tid, [
                    {"type": "action.finished", "data": {"id": f"run:{t['attempt']}", "tool": "run_submit",
                                                         "error": True, "preview": str(exc)}},
                    {"type": "run.ended", "data": {"status": "rejected", "error": str(exc)}},
                    _tr(RUNNING, FAILED, "run_rejected", str(exc))], check_budget=False)
            else:   # unklar, ob Hermes den Run angenommen hat: nichts behaupten
                task, _ = self.store.record(tid, [
                    {"type": "action.unknown", "data": {"id": f"run:{t['attempt']}"}},
                    {"type": "run.ended", "data": {"status": "unknown", "error": str(exc)}},
                    _tr(RUNNING, INTERRUPTED, "submit_unknown", str(exc))], check_budget=False)
            return Result(task)
        run_id = r.get("run_id") if isinstance(r, dict) else None
        if not isinstance(run_id, str) or not run_id:
            task, _ = self.store.record(tid, [
                {"type": "action.unknown", "data": {"id": f"run:{t['attempt']}"}},
                {"type": "run.ended", "data": {"status": "unknown", "error": "Antwort ohne run_id"}},
                _tr(RUNNING, INTERRUPTED, "submit_unknown", "Antwort ohne run_id")], check_budget=False)
            return Result(task)
        task, _ = self.store.record(tid, [{"type": "run.linked", "data": {"run_id": run_id}}], check_budget=False)
        return Result(task)

    def _stop_run(self, task: dict) -> None:
        if task.get("run_active") and task.get("run_id"):
            try:
                self.transport.stop(task["run_id"])
            except TransportError as exc:
                self.store.record(task["id"], [{"type": "note", "data": {"text": f"stop fehlgeschlagen: {exc}"}}],
                                  check_budget=False)

    def pause(self, tid: str, *, key: str | None = None) -> Result:
        res = self.store.pause(tid, key=key)
        if not res.replayed:
            self._stop_run(res.task)
        return res

    def cancel(self, tid: str, *, key: str | None = None) -> Result:
        res = self.store.cancel(tid, key=key)
        if not res.replayed:
            self._stop_run(res.task)
        return res

    def respond_approval(self, tid: str, choice: str, *, key: str | None = None) -> Result:
        if choice not in APPROVAL_CHOICES:
            raise TaskError(f"Antwort nur {APPROVAL_CHOICES}")
        t = self.store.get(tid)
        if t["state"] != WAITING or not t["pending_approval"]:
            raise InvalidTransition("keine offene Freigabe")
        pa = t["pending_approval"]

        def build(task):
            if task["state"] != WAITING or task["pending_approval"] != pa:
                raise InvalidTransition("Freigabe hat sich geändert")
            return [{"type": "note", "data": {"text": f"Freigabe {choice}"}}]
        res = self.store._run_command(tid, "approval", {"choice": choice, "request_id": pa["request_id"]}, key, build)
        if res.replayed:
            return res
        body = {"choice": choice, "request_id": pa["request_id"]}
        if pa.get("execution_generation") not in (None, ""):
            gen = pa["execution_generation"]
            body["execution_generation"] = int(gen) if str(gen).isdigit() else gen
        try:
            self.transport.approval(t["run_id"], body)
        except TransportError as exc:
            self.store.record(tid, [{"type": "note", "data": {"text": f"Freigabe nicht zugestellt: {exc}"}}],
                              check_budget=False)
        return Result(self.store.get(tid))

    # ---------------- Ereignisse
    def map_event(self, task: dict, ev: dict) -> list[dict]:
        """Ein Hermes-Ereignis → Aufgaben-Ereignisse. Unbekanntes wird als Notiz festgehalten, nie ausgeführt."""
        name, st = ev.get("event"), task["state"]
        out: list[dict] = []
        if name == "message.started":
            out.append({"type": "usage", "data": {"steps": 1}})
        elif name == "message.delta":
            if ev.get("delta"):
                out.append({"type": "output", "data": {"text": _text(ev.get("delta"), MAX_LINE // 2)}})
        elif name == "tool.started":
            aid = _text(ev.get("tool_call_id") or f"tool:{task['attempt']}:{len(task['actions'])}", 200)
            out += [{"type": "action.started", "data": {"id": aid, "tool": ev.get("tool"), "preview": ev.get("preview")}},
                    {"type": "usage", "data": {"tool_calls": 1}}]
        elif name in ("tool.completed", "tool.failed"):
            aid = ev.get("tool_call_id")
            if not aid:   # ohne ID: die älteste offene Aktion desselben Werkzeugs
                aid = next((k for k in open_actions(task) if task["actions"][k]["tool"] == ev.get("tool")), None)
            if aid and aid in task["actions"]:
                out.append({"type": "action.finished", "data": {"id": aid, "tool": ev.get("tool"),
                                                                "error": name == "tool.failed" or bool(ev.get("error")),
                                                                "preview": ev.get("preview")}})
            else:
                out.append({"type": "note", "data": {"text": f"{name} ohne bekannten Start: {ev.get('tool')}"}})
        elif name == "approval.request":
            out.append({"type": "approval.pending", "data": {
                "request_id": ev.get("prompt_id") or ev.get("request_id"),
                "execution_generation": ev.get("execution_generation"),
                "command": ev.get("command"), "description": ev.get("description"), "kind": "approval"}})
            if WAITING in TRANSITIONS[st]:
                out.append(_tr(st, WAITING, "approval_request"))
        elif name in ("approval.responded", "approval.settled"):
            out.append({"type": "approval.settled", "data": {"choice": _text(ev.get("choice"), 20)}})
            if st == WAITING:
                out.append(_tr(WAITING, RUNNING, "approval_settled"))
        elif name in self.TERMINAL_EVENTS:
            out += self._usage(ev.get("usage"))
            target = self.TERMINAL_EVENTS[name]
            out += [{"type": "action.unknown", "data": {"id": a}} for a in open_actions(task)]
            out.append({"type": "run.ended", "data": {"status": name.split(".", 1)[1], "error": ev.get("error")}})
            if st in ACTIVE:
                if target == COMPLETED and open_actions(task):
                    target = INTERRUPTED   # Hermes meldet fertig, aber Aktionen ohne Ergebnis: nicht als erledigt werten
                if target == FAILED and ev.get("turn_exit_reason") in ("iteration_budget", "max_iterations"):
                    out.append(_tr(st, PAUSED, "budget_steps"))
                else:
                    out.append(_tr(st, target, f"hermes_{name.split('.', 1)[1]}",
                                   ev.get("error") if target in (FAILED,) else None))
            # sonst (paused, cancelled …): Zustand bleibt, run.ended hält fest, wie Hermes den Run beendet hat
        elif name in ("run.started", "run.queued", "run.stopping", "run.steered", "tool.progress",
                      "reasoning.available", "message.interim", "subagent.start", "subagent.complete"):
            if name.startswith("subagent."):
                out.append({"type": "note", "data": {"text": f"{name} {_text(ev.get('preview'), 200)}"}})
        else:
            out.append({"type": "note", "data": {"text": f"unbekanntes Ereignis {_text(name, 80)}"}})
        return out

    def _usage(self, usage: Any) -> list[dict]:
        if not isinstance(usage, dict):
            return []
        ti, to = _int0(usage.get("input_tokens")), _int0(usage.get("output_tokens"))
        if self.local_provider:
            cost, est = 0.0, False
        elif isinstance(usage.get("cost_usd"), (int, float)) and not isinstance(usage.get("cost_usd"), bool):
            cost, est = max(0.0, float(usage["cost_usd"])), False
        else:
            cost, est = round((ti + to) / 1000 * self.cost_per_1k, 6), True
        return [{"type": "usage", "data": {"tokens_in": ti, "tokens_out": to, "cost": cost, "cost_estimated": est}}]

    def handle_event(self, tid: str, ev: dict) -> tuple[dict, str | None]:
        task = self.store.get(tid)
        task, stop = self.store.record(tid, self.map_event(task, ev))
        if stop:
            self._stop_run(task)
        return task, stop

    def pump(self, tid: str) -> dict:
        """Ereignisse des aktuellen Runs lesen, bis Hermes ihn beendet oder der Strom abreißt."""
        task = self.store.get(tid)
        if not task.get("run_id") or not task.get("run_active"):
            return task
        try:
            for ev in self.transport.events(task["run_id"]):
                if not isinstance(ev, dict) or ev.get("run_id") not in (None, task["run_id"]):
                    continue
                task, _ = self.handle_event(tid, ev)
                if not task["run_active"]:
                    break
        except TransportError as exc:
            task, _ = self.store.record(tid, [{"type": "note", "data": {"text": f"Ereignisstrom abgerissen: {exc}"}}],
                                        check_budget=False)
        except LogFull:   # Protokoll voll: Aufgabe ist pausiert (falls möglich), Run anhalten
            task = self.store.get(tid)
            self._stop_run(task)
        return task

    def reconcile(self, tid: str) -> dict:
        """Nach einem Neustart: Hermes nach dem letzten Run fragen und das Ergebnis nur festhalten (Notiz). Der Zustand
        bleibt interrupted, bis der Mensch entscheidet."""
        task = self.store.get(tid)
        if not task.get("run_id"):
            return task
        evs: list[dict] = []
        try:
            r = self.transport.get_run(task["run_id"])
            status = _text(r.get("status") if isinstance(r, dict) else r, 40)
            evs.append({"type": "note", "data": {"text": f"Hermes meldet für {task['run_id']}: {status}"}})
            if task["run_active"] and status in HERMES_TERMINAL:
                evs += [{"type": "action.unknown", "data": {"id": a}} for a in open_actions(task)]
                evs.append({"type": "run.ended", "data": {"status": status}})
            elif task["run_active"] and task["state"] not in ACTIVE:
                self._stop_run(task)   # verwaister Run (Aufgabe unterbrochen/pausiert): anhalten, nicht weiterlaufen lassen
        except TransportError as exc:
            evs.append({"type": "note", "data": {"text": f"Hermes nicht erreichbar: {exc}"}})
        task, _ = self.store.record(tid, evs, check_budget=False)
        return task


HERMES_TERMINAL = frozenset({"completed", "failed", "cancelled", "interrupted"})


def _int0(v: Any) -> int:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else 0


class FakeTransport:
    """Transport für Tests: vorgegebene Ereignisse je Run, protokolliert alle Aufrufe, kein Netz."""

    def __init__(self, scripts: list[list[dict]] | None = None):
        self.scripts = list(scripts or [])
        self.calls: list[tuple] = []
        self.runs: dict[str, dict] = {}
        self.by_key: dict[str, str] = {}
        self.fail_start: TransportError | None = None
        self.fail_stop: TransportError | None = None

    def start_run(self, body: dict, idempotency_key: str) -> dict:
        self.calls.append(("start", body, idempotency_key))
        if self.fail_start:
            raise self.fail_start
        if idempotency_key in self.by_key:   # wie Hermes: gleicher Schlüssel → derselbe Run
            return {"run_id": self.by_key[idempotency_key], "status": "running", "replayed": True}
        rid = f"run_{len(self.runs) + 1}"
        self.by_key[idempotency_key] = rid
        self.runs[rid] = {"status": "running", "events": self.scripts.pop(0) if self.scripts else []}
        return {"run_id": rid, "status": "running"}

    def events(self, run_id: str) -> Iterable[dict]:
        self.calls.append(("events", run_id))
        for ev in self.runs[run_id]["events"]:
            if isinstance(ev, Exception):
                raise ev
            yield {"run_id": run_id, **ev}

    def stop(self, run_id: str) -> dict:
        self.calls.append(("stop", run_id))
        if self.fail_stop:
            raise self.fail_stop
        self.runs[run_id]["status"] = "stopping"
        return {"run_id": run_id, "status": "stopping"}

    def approval(self, run_id: str, body: dict) -> dict:
        self.calls.append(("approval", run_id, body))
        return {"run_id": run_id, "choice": body.get("choice"), "resolved": 1}

    def get_run(self, run_id: str) -> dict:
        self.calls.append(("get", run_id))
        return {"run_id": run_id, "status": self.runs.get(run_id, {}).get("status", "unknown")}
