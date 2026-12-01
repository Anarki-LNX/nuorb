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

Budget: Token, Laufzeit (Sekunden in planning/running), Schritte (ohne Wirkung, siehe NOT_ENFORCED), Werkzeugaufrufe, Wiederholungen,
Kosten (lokal 0; Schätzungen werden als solche markiert). Überschreitung → paused mit Grund `budget_<feld>`, der
Adapter stoppt dann den Hermes-Run. Weiter geht es erst, wenn das Budget erhöht wurde. Harte Grenzen (Freigabe
wartet zu lange, deadline_at) → timed_out.

Entscheidungen des Leads (PK5-Folge, 2026-11-29):
  1. Ordner `nuorb/tasks` steht in nuorb_fsops.layout_dirs (nuorb, 0700); TaskStore legt ihn nur an, falls er fehlt.
  2. Genau EIN Runner (tasks_api.TaskRunner) im Panel-Prozess nuorb-admin, Hintergrund-Thread, gesichert durch einen
     exklusiven, nicht blockierenden flock auf `tasks/runner.lock`. Ein zweiter Prozess bekommt ihn nicht und liest nur.
     recover() und reconcile() laufen beim Start des Runners. Die Oberfläche (UI, App) gibt Befehle nur über die interne
     Panel-API weiter (/internal/tasks, internes Token), sie arbeitet nie selbst Runs ab.
  3. Entsperren = Admin-Aktion „in Quarantäne verschieben“ (quarantine(), Umbenennen nach tasks/quarantine/<id>-<zeit>,
     nur mit confirm), nie löschen.
  4. Grenze: Manipulation erkennt die Hash-Kette, kein HMAC. Wer als nuorb schreiben kann, kann Protokoll und Abbild
     stimmig neu schreiben. Das ist gewollt: nuorb ist vertrauenswürdig, hermes kann in tasks/ nicht schreiben.
  5. Anlegen, Abbrechen, Freigeben: Admin und gekoppelte Geräte. Jeder Befehl hält seine Quelle fest (`admin` oder
     `device:<id>`, acting_as()). Ohne Idempotenzschlüssel des Clients erzeugt der Server einen. Die Bindung einer
     Freigabe an Aktion und Gerät macht PK7 (tasks_api._approval): `binding` hält Freigabe-ID, rule_key, Hash der
     Argumente und Erteiler (nie die Argumente selbst); bei deny ist es None.
  6. Offen: Archivieren (ausblenden, Frist) und Rotation des Protokolls.
  7. Offen: Steer, Clarify (heute nur Notiz), /api/sessions, Fork.
  8. DEFAULT_BUDGET ist ein Vorschlag, der Betreiber legt fest; überschreibbar (TaskStore(default_budget=…), tasks.json).
"""
from __future__ import annotations

import contextlib
import builtins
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
import nuorb_task_loops as loops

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
    PAUSED: frozenset({QUEUED, CANCELLED, FAILED}),       # failed nur nach einem Abbruch mit unklarem Ausgang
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
# max_steps wirkt bei echten Läufen nicht: Hermes meldet unter /v1/runs keine Modellrunden (message.started gibt es nur
# im Sitzungs-Chat). Runden begrenzt allein agent.max_turns, je Lauf und nicht je Aufgabe. Das Feld bleibt lesbar, einen
# kleineren Wert als MIN_STEPS nimmt die API für neue Aufgaben nicht an (tasks_api.request_budget).
NOT_ENFORCED = ("max_steps",)
MIN_STEPS = 200
# Abbruch mit aktivem Run (B2): Die Aufgabe steht sofort auf paused (Grund CANCEL_REASON, nichts geht weiter, keine
# Freigabe gilt), cancelled wird sie erst mit dem Ende des Runs. Bleibt der Ausgang unklar, wird sie failed.
CANCEL_REASON, CANCEL_UNKNOWN = "cancel_requested", "cancel_unknown"
CANCEL_LABEL = ("Wird abgebrochen", "Cancelling")
APPROVAL_CHOICES = ("once", "deny")     # session/always nicht: Freigaben laufen über NuOrbs eigenes Rechtemodell

MAX_LOG = 4 << 20             # Protokoll je Aufgabe
SOFT_LOG = MAX_LOG - (64 << 10)
MAX_LINE = 64 << 10
MAX_STATE = 2 << 20
MAX_TEXT = 4000               # einzelne Textfelder (Titel, Vorschau, Fehler)
MAX_PROMPT = 32 << 10
MAX_OUTPUT_TAIL = 32 << 10
MAX_ACTIONS = 2000
TASK_ID = re.compile(r"t_[0-9a-f]{16}")
PROJECT_ID = re.compile(r"p_[0-9a-f]{16}")   # wie nuorb_projects (_ID_P)
MAX_DIFF = 48 << 10                           # Diff der Aufgabe (eine Zeile im Protokoll, darum unter MAX_LINE)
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


class SessionNotUsable(InvalidTransition):
    """Ein Gerät darf diese Hermes-Sitzung nicht (mehr) benutzen. Der Text ist immer gleich und nennt keinen Grund."""
    code = "session_not_usable"

    def __init__(self) -> None:
        super().__init__("Diese Sitzung lässt sich hier nicht weiterführen, bitte eine neue Aufgabe anlegen")


class IdempotencyConflict(TaskError):
    code = "idempotency_conflict"


class NeedsDecision(TaskError):
    code = "needs_decision"


class BudgetExceeded(TaskError):
    code = "budget_exceeded"


class LogFull(TaskError):
    code = "event_log_full"


class ApprovalMismatch(TaskError):
    """Antwort passt nicht zur offenen Freigabe (request_id oder execution_generation fehlt oder weicht ab)."""
    code = "approval_mismatch"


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


def _is_device(source: str | None) -> bool:
    return bool(source and source.startswith("device:"))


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
EVENT_TYPES: tuple[str, ...] = ("task.created", "transition", "command", "budget.set", "usage", "run.submitting", "run.linked",
               "run.ended", "cancel.requested", "action.started", "action.finished", "action.unknown", "actions.acknowledged",
               "approval.pending", "approval.settled", "output", "note", "run.cursor", "diff", "blocked")
ROUTES = ("voice", "coding")
EVENT_TYPES = EVENT_TYPES + ("checkpoint", "archived", "input.pending", "input.settled", "steer", "fork.from", "fork.to")
# Schleifen (M32-06). Neue Felder im Zustand entstehen nur durch neue Ereignisarten, nie in task.created oder bei alten
# Ereignissen: sonst wiche die Faltung alter Protokolle von ihrem Abbild ab und alte Aufgaben wären gesperrt.
EVENT_TYPES = EVENT_TYPES + ("loop.call", "loop.mark", "loop.reset", "run.usage", "continue.from", "continue.to",
                             "command.result")
LINK_TO = frozenset({"fork.to", "continue.to"})    # Verweise auf neue Aufgaben, other: true heißt anderer Besitzer
LINKS = LINK_TO | {"fork.from", "continue.from"}
FORK_NOTE = "Sitzung abgezweigt; Hermes beendet die Quelle als branched"
OUTCOMES = ("accepted", "rejected", "unknown")   # Antwort von Hermes auf steer/answer, unknown = Ausgang unklar
LOOP_REASON = "loop_detected"
# Rotation: ab ROTATE_AT Bytes (ohne Checkpoint-Zeile) wandert das Protokoll komprimiert in events.<n>.jsonl.gz, das
# neue Protokoll beginnt mit einem Checkpoint (Zustand + SHA-256 des Segments), die Hash-Kette läuft über die Dateien
# weiter (prev der ersten Zeile = Hash der letzten Segmentzeile). Segmente werden nie gelöscht.
ROTATE_AT = 1 << 20
MAX_SEGMENTS = 256
SEGMENT_RE = re.compile(r"events\.(\d{6})\.jsonl\.gz")
ARCHIVABLE = frozenset({COMPLETED, FAILED, CANCELLED, TIMED_OUT, PAUSED, INTERRUPTED})   # Sprach-Gateway (allgemeine Aufgaben) oder Coding-Gateway (Sandbox-Projekte)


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
            "project": d["project"] if isinstance(d.get("project"), str) and PROJECT_ID.fullmatch(d["project"]) else None,
            "diff": None, "blocked": None, "run_route": None, "archived": False, "archived_at": None,
            "pending_input": None, "forked_from": None, "forks": [], "segments": [], "steers": 0,
            "state": QUEUED, "reason": "created", "created_at": ts, "updated_at": ts,
            "budget": normalize_budget(d.get("budget") or {}, DEFAULT_BUDGET), "usage": _new_usage(),
            "attempt": 0, "run_id": None, "run_active": False, "clock_since": None, "waiting_since": None,
            "actions": {}, "pending_approval": None, "commands": {}, "output_tail": "", "error": None,
            "create_key": d.get("create_key"),
            "created_by": _text(d.get("created_by"), 60) if d.get("created_by") else None,
        }
    if task is None and t == "checkpoint":
        st = d.get("state")
        if not isinstance(st, dict) or st.get("state") not in STATES or not isinstance(st.get("id"), str) \
                or not TASK_ID.fullmatch(st["id"]) or not isinstance(d.get("segment"), str) \
                or not SEGMENT_RE.fullmatch(d["segment"]):
            raise Corrupt("Checkpoint ungültig")
        task = copy.deepcopy(st)
        task["segments"] = list(task.get("segments") or []) + [d["segment"]]
        task["updated_at"] = ts
        return task
    if task is None:
        raise Corrupt("Ereignis vor task.created")
    if d.get("other") is not True or t not in LINK_TO:     # Verweis auf fremde Aufgabe: keine Spur in der Zeit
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
            task["pending_input"] = None
        task["state"], task["reason"] = dst, _text(d.get("reason") or "", 200)
        if dst in (FAILED, TIMED_OUT) and d.get("error"):
            task["error"] = _text(d.get("error"))
    elif t == "command":
        key = d.get("key")
        if not isinstance(key, str) or key in task["commands"]:
            raise Corrupt("Befehlsschlüssel ungültig oder doppelt")
        task["commands"][key] = {"cmd": _text(d.get("cmd"), 40), "fp": _text(d.get("fp"), 64), "at": ts,
                                 "source": _text(d.get("source"), 60) if d.get("source") else None}
        if "binding" in d:
            task["commands"][key]["binding"] = d["binding"]   # PK7: Bindung der Freigabe an Aktion und Gerät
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
        task["attempt"], task["run_id"], task["run_active"], task["run_seq"] = attempt, None, True, -1
        route = d.get("route") or "voice"
        if route not in ROUTES:
            raise Corrupt("unbekannter Weg des Runs")
        task["run_route"], task["blocked"] = route, None
        if d.get("workdir"):
            task["workdir"] = _text(d.get("workdir"), 1100)
        _action(task, f"run:{attempt}", "run_submit", "started", _text(d.get("idempotency_key"), 300))
    elif t == "run.linked":
        task["run_id"] = _text(d.get("run_id"), 200)
        _action(task, f"run:{task['attempt']}", "run_submit", "done", None)
    elif t == "cancel.requested":
        if not task["run_active"] or task["state"] in TERMINAL:
            raise Corrupt("cancel.requested ohne aktiven Run")
        task["cancel_requested"] = _text(d.get("reason") or "user", 200)
        task["pending_approval"] = task["pending_input"] = None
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
                                    ("request_id", "execution_generation", "command", "description", "kind", "tool",
                                     "pattern_key")}
        # Nur eine Vorschau für die Anzeige (von Hermes geschwärzt), hier zusätzlich gekürzt und nach Schlüssel-
        # mustern geschwärzt. Die vollen Argumente kennt nur der Policy-Dienst (pending), nie der Aufgabenspeicher.
        task["pending_approval"]["args"] = _preview(d.get("args"))
    elif t == "approval.settled":
        task["pending_approval"] = None
    elif t == "run.cursor":   # letzte verarbeitete SSE-seq von Hermes (Neuverbinden mit Last-Event-ID, keine Doppelten)
        task["run_seq"] = _num(d.get("seq"), "seq", integer=True)
    elif t == "diff":   # Änderungen der Aufgabe (Code-Bereich, nur lesend)
        _apply_diff(task, d, ts)
    elif t == "checkpoint":
        raise Corrupt("Checkpoint nur am Anfang eines Protokolls")
    elif t == "archived":
        on = d.get("on")
        if not isinstance(on, bool):
            raise Corrupt("archived ohne on")
        if on and task["state"] not in ARCHIVABLE:
            raise InvalidTransition(f"Archivieren nur beendeter, pausierter oder unterbrochener Aufgaben ({task['state']})")
        task["archived"], task["archived_at"] = on, (ts if on else None)
    elif t == "input.pending":   # Rückfrage des Agenten (Hermes clarify), Antwort per /clarify
        ch = d.get("choices") if isinstance(d.get("choices"), list) else []
        task["pending_input"] = {"request_id": _text(d.get("request_id"), 200),
                                 "execution_generation": d.get("execution_generation")
                                 if isinstance(d.get("execution_generation"), int) else None,
                                 "question": _text(d.get("question"), 4000), "choices": [_text(c, 300) for c in ch[:20]],
                                 "multi_select": bool(d.get("multi_select"))}
    elif t == "input.settled":
        task["pending_input"] = None
    elif t == "steer":
        task["steers"] = int(task.get("steers") or 0) + 1
    elif t == "fork.from":
        task["forked_from"] = {"task": _text(d.get("task"), 40), "seq": d.get("seq") if isinstance(d.get("seq"), int) else None,
                               "session": _text(d.get("session"), 200)}
    elif t == "fork.to":
        forks = list(task.get("forks") or [])
        if isinstance(d.get("task"), str) and d["task"] not in forks and len(forks) < 50:
            forks.append(d["task"])
        task["forks"] = forks
    elif t == "loop.call":   # beendeter Werkzeugaufruf, nur Hashes und Merkmale (nuorb_task_loops)
        if not loops.valid_call(d):
            raise Corrupt("loop.call ungültig")
        lp = task.setdefault("loop", {"n": 0, "next": 0, "pauses": 0, "calls": [], "mark": None})
        lp["n"] += 1
        lp["calls"] = (lp["calls"] + [[d["c"], d["r"], d["f"], d["i"]]])[-loops.WINDOW:]
    elif t == "loop.mark":   # Markierung setzen (level 1 Verdacht, 2 angehalten) oder zurücknehmen (kind None)
        lp = task.get("loop")
        if not isinstance(lp, dict) or d.get("kind") not in (None, *loops.KINDS):
            raise Corrupt("loop.mark ungültig")
        lp["next"] = _num(d.get("next"), "next", integer=True)
        if d.get("kind") is None:
            lp["mark"] = None
        else:
            level = 2 if d.get("level") == 2 else 1
            lp["mark"] = {"kind": d["kind"], "level": level, "confirmed": d.get("confirmed") is True, "at": ts,
                          "count": _num(d.get("count"), "count", integer=True),
                          "limit": _num(d.get("limit"), "limit", integer=True)}
            lp["pauses"] += level == 2
    elif t == "loop.reset":   # der Mensch setzt fort: neu zählen
        lp = task.get("loop")
        if not isinstance(lp, dict):
            raise Corrupt("loop.reset ohne Aufrufe")
        lp["calls"], lp["mark"], lp["next"] = [], None, lp["n"]
    elif t == "command.result":   # Ergebnis eines schon festgehaltenen Befehls, für Wiederholungen mit seinem Schlüssel
        c = task["commands"].get(d.get("key"))
        if c is None or "result" in c or d.get("outcome") not in OUTCOMES:
            raise Corrupt("command.result ungültig oder doppelt")
        c["result"] = {"outcome": d["outcome"], "msg": _text(d.get("msg"), 200)}
    elif t == "run.usage":   # Hermes hat für einen beendeten Run Token gemeldet (Abschlussbericht: vollständig?)
        task["usage_reported"] = int(task.get("usage_reported") or 0) + 1
    elif t == "continue.from":   # Folgeaufgabe in derselben Hermes-Sitzung
        task["continued_from"] = {"task": _text(d.get("task"), 40), "route": d["route"] if d.get("route") in ROUTES else None}
    elif t == "continue.to":
        nxt = list(task.get("continued_by") or [])
        if isinstance(d.get("task"), str) and d["task"] not in nxt and len(nxt) < 50:
            nxt.append(d["task"])
        task["continued_by"] = nxt
    elif t == "blocked":   # Start nicht möglich (z. B. Coding-Gateway fehlt): Aufgabe bleibt queued, Grund sichtbar
        task["blocked"] = _text(d.get("reason"), 200) if d.get("reason") else None
    elif t == "output":
        task["output_tail"] = (task["output_tail"] + _text(d.get("text"), MAX_LINE))[-MAX_OUTPUT_TAIL:]
    return task


# Vorschau der Argumente einer Freigabekarte (PK7): nur Anzeige, höchstens PREVIEW_MAX Zeichen, Schlüssel- und
# Tokenmuster geschwärzt. Volle Argumente stehen nie im Aufgabenspeicher (die hält nur der Policy-Dienst).
PREVIEW_MAX = 300
_PREVIEW_SECRET = re.compile(r"sk-[A-Za-z0-9_-]{8,}|Bearer\s+\S+|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_.-]+|"
                             r"(?P<k>(?i:token|key|pass(?:word)?|secret|auth\w*|cookie)[\"']?\s*[:=]\s*)"
                             r"[\"']?(?:(?i:bearer|basic|token)\s+)?[^\s\"',}]+[\"']?")


def _preview(v) -> str | None:
    if v is None or v == "":
        return None
    t = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)
    t = _PREVIEW_SECRET.sub(lambda m: (m.group("k") or "") + "***", t)   # Schlüsselname bleibt sichtbar
    return t if len(t) <= PREVIEW_MAX else t[:PREVIEW_MAX - 1] + "…"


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


def _lst(v: Any, n: int, limit: int) -> list[str]:
    return [_text(x, limit) for x in v[:n] if isinstance(x, str)] if isinstance(v, list) else []


def _apply_diff(task: dict, d: dict, ts: float) -> None:
    """Zwei Formen. text: ganzes Abbild ersetzen (record_diff, z. B. git diff des Arbeitsordners). append: Stück eines
    Werkzeugergebnisses anhängen (Adapter), das Abbild behält die neuesten MAX_DIFF Zeichen. Im Protokoll steht nur
    das Stück, nicht das ganze Abbild (sonst wüchse das Protokoll quadratisch)."""
    old = task.get("diff") or {"text": "", "source": "", "truncated": False, "incomplete": False, "notes": [],
                                "pending": [], "files": [], "at": ts}
    new = dict(old, notes=list(old.get("notes") or []), pending=list(old.get("pending") or []),
               files=list(old.get("files") or []), at=ts)
    if isinstance(d.get("text"), str):
        new.update(text=_text(d["text"], MAX_DIFF), notes=[], pending=[], files=[], incomplete=False,
                   truncated=bool(d.get("truncated")) or len(d["text"]) > MAX_DIFF)
    if isinstance(d.get("append"), str) and d["append"]:
        text = old.get("text") or ""
        text = text + ("" if not text or text.endswith("\n") else "\n") + d["append"]
        if len(text) > MAX_DIFF:
            text = text[-MAX_DIFF:]
            text = text[text.index("\n") + 1:] if "\n" in text else text
            new["truncated"] = True
        new["text"] = text
    if d.get("source"):
        new["source"] = _text(d["source"], 60)
    new["truncated"] = bool(new.get("truncated") or d.get("truncated"))
    new["incomplete"] = bool(new.get("incomplete") or d.get("incomplete"))
    for x in _lst(d.get("notes"), 20, 200):
        if x not in new["notes"] and len(new["notes"]) < 20:
            new["notes"].append(x)
    for x in _lst(d.get("files"), 200, 500):
        if x not in new["files"] and len(new["files"]) < 200:
            new["files"].append(x)
    if d.get("pending_clear"):
        new["pending"] = []
    for x in _lst(d.get("pending_add"), 50, 200):
        if x not in new["pending"] and len(new["pending"]) < 50:
            new["pending"].append(x)
    task["diff"] = new


def open_actions(task: dict) -> list[str]:
    return [k for k, v in task["actions"].items() if v["status"] == "started"]


def loop_info(task: dict) -> dict | None:
    """Markierung einer vermuteten Schleife für Listen und Details (mit lesbarem Grund), sonst None."""
    mark = (task.get("loop") or {}).get("mark")
    return {**mark, "text": loops.describe(mark)} if mark else None


def unknown_actions(task: dict) -> list[str]:
    return [k for k, v in task["actions"].items() if v["status"] == "unknown"]


# ------------------------------------------------------------------ Speicher
def default_root() -> Path:
    import nuorb_common
    return nuorb_common.J / "tasks"


@dataclass
class _Loaded:
    task: dict
    seq: int
    head: str
    size: int
    locked: str | None = None
    base: int = 0      # Größe der Checkpoint-Zeile (zählt nicht für die Rotation)
    first: int = 1     # seq der ersten Zeile im aktuellen Protokoll


class TaskStore:
    """Aufgaben im NuOrb-Zustandsbereich. Thread- und prozesssicher (RLock + flock auf <root>/.lock)."""

    def __init__(self, root: Path | str | None = None, *, clock: Callable[[], float] = time.time,
                 uid: int | None = None, default_budget: dict | None = None):
        self.root = Path(root) if root is not None else default_root()
        self.clock = clock
        self.default_budget = normalize_budget(default_budget or {}, DEFAULT_BUDGET)
        self._tl = threading.local()
        self.uid = os.geteuid() if uid is None else uid
        self._lock = threading.RLock()
        self._cache: dict[str, tuple[tuple, _Loaded]] = {}
        self._locked: dict[str, str] = {}
        self.revision = 0      # steigt mit jeder Änderung durch diesen Prozess (nur ein Hinweis für wartende Abrufe)
        parent =self.root.parent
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
    def acting_as(self, source: str, binding: Any = None):
        """Quelle (`admin`, `device:<id>`) für alle Befehle in diesem Block (Thread). Befehle ohne Schlüssel bekommen
        dann einen erzeugten, damit jeder Befehl mit Quelle im Protokoll steht."""
        if not isinstance(source, str) or not re.fullmatch(r"(admin|device:d_[0-9a-f]{6,32}|runner|test)", source):
            raise TaskError("ungültige Quelle")
        old = getattr(self._tl, "source", None)
        self._tl.source = source
        try:
            yield self
        finally:
            self._tl.source = old

    def _source(self) -> str | None:
        return getattr(self._tl, "source", None)

    @contextlib.contextmanager
    def _mutex(self):
        if getattr(self._tl, "rfd", None) is not None:   # verschachtelt im selben Thread: flock schon gehalten
            yield self._tl.rfd
            return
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
                self._tl.rfd = rfd
                yield rfd
            finally:
                self._tl.rfd = None
                os.close(lfd)
                os.close(rfd)

    # ---------------- Laden (fail closed)
    def _read_log(self, tfd: int, tid: str) -> tuple[builtins.list[dict], int, str, int]:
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
            records, seq, prev, _ = parse_chain(data, tid)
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
            first = records[0]["seq"]
            task = fold(records)
            if task is None or task["id"] != tid:
                raise Corrupt("Aufgaben-ID passt nicht")
            for seg in task.get("segments") or []:   # Segmente der Kette müssen da sein (nie gelöscht)
                try:
                    self._check_file(os.stat(seg, dir_fd=tfd, follow_symlinks=False), seg)
                except FileNotFoundError:
                    raise Corrupt(f"Segment {seg} fehlt") from None
                if not stat.S_ISREG(os.stat(seg, dir_fd=tfd, follow_symlinks=False).st_mode):
                    raise Corrupt(f"Segment {seg} keine Datei")
            base = len(_line_bytes(records[0])) + 1 if first > 1 else 0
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
            elif s["seq"] == first - 1 and first > 1:
                # Absturz direkt nach der Rotation: Abbild = Zustand im Checkpoint, Kopf = prev der ersten Zeile
                cp = records[0]["events"][0]["data"]["state"]
                if s.get("head") != records[0]["prev"] or s.get("task") != json.loads(_canon(cp)):
                    raise Corrupt("state.json passt nicht zum Checkpoint")
                self._write_snapshot(tfd, task, seq, head)
            elif s["seq"] < first:
                raise Corrupt("state.json älter als das Protokoll")
            else:
                # Absturz zwischen Anhängen und Abbild: das Abbild muss zum damaligen Stand passen, dann neu schreiben
                k = s["seq"] - first + 1
                part = fold(records[:k])
                prefix = _sha(_line_bytes(records[k - 1]))
                if s.get("head") != prefix or s.get("task") != json.loads(_canon(part)):
                    raise Corrupt("state.json passt zu keinem Stand des Protokolls")
                self._write_snapshot(tfd, task, seq, head)
            loaded = _Loaded(task, seq, head, size, base=base, first=first)
            self._cache[tid] = (self._sig(tfd), loaded)
            self._locked.pop(tid, None)
            return loaded
        finally:
            os.close(tfd)

    @staticmethod
    def _sig(tfd: int) -> tuple:
        out: builtins.list[tuple | None] = []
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
    def _commit(self, rfd: int, tid: str, loaded: _Loaded | None, events: builtins.list[dict], *, create: bool = False) -> dict:
        """Ereignisse prüfen (auf einer Kopie falten), als eine Zeile anhängen (fsync), dann Abbild schreiben."""
        ts = self.clock()
        task = copy.deepcopy(loaded.task) if loaded else None
        for ev in events:
            task = _apply(task, ev, ts)
        if task is None:
            raise Corrupt("nichts zu schreiben")
        end = _cancel_end(task, events)
        for ev in end:
            task = _apply(task, ev, ts)
        events = [*events, *end]
        seq, head, size = (loaded.seq, loaded.head, loaded.size) if loaded else (0, "", 0)
        rec = {"seq": seq + 1, "ts": ts, "prev": head, "task": tid, "events": events}
        line = _line_bytes(rec)
        if len(line) + 1 > MAX_LINE:
            raise LogFull("Ereignis zu groß")
        safe = all(ev["type"] != "transition" or ev["data"].get("to") in SAFE_TARGETS for ev in events) and \
            all(ev["type"] in ("transition", "command", "run.ended", "note", "action.unknown", "approval.settled",
                               "cancel.requested", "archived", "input.settled", "command.result") for ev in events)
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
            base, first = (loaded.base, loaded.first) if loaded else (0, 1)
            new = _Loaded(task, seq + 1, new_head, size + len(line) + 1, base=base, first=first)
            self._cache[tid] = (self._sig(tfd), new)
            if new.size - new.base > ROTATE_AT and len(task.get("segments") or []) < MAX_SEGMENTS:
                task = self._rotate(tfd, tid, new)
        finally:
            self.revision += 1
            os.close(tfd)
        return task

    def _rotate(self, tfd: int, tid: str, loaded: _Loaded) -> dict:
        """Aktuelles Protokoll komprimiert als Segment ablegen, neues Protokoll mit Checkpoint beginnen. Reihenfolge:
        Segment (atomar), dann neues Protokoll (atomar ersetzt), dann Abbild. Ein Absturz dazwischen lässt entweder das
        alte Protokoll stehen (das Segment ist dann verwaist und wird beim nächsten Mal überschrieben) oder die neue
        Kette, deren Anfang auf das Segment zeigt."""
        import gzip
        data = fs.read_at(tfd, "events.jsonl", MAX_LOG) or b""
        records, seq, head, _ = parse_chain(data, tid)
        if seq != loaded.seq or head != loaded.head:
            raise Corrupt("Protokoll hat sich vor der Rotation geändert")
        segs = list(loaded.task.get("segments") or [])
        name = f"events.{len(segs) + 1:06d}.jsonl.gz"
        fs.write_at(tfd, name, gzip.compress(data, mtime=0), 0o600)
        rec = {"seq": seq + 1, "ts": self.clock(), "prev": head, "task": tid, "events": [
            {"type": "checkpoint", "data": {"segment": name, "first_seq": records[0]["seq"], "last_seq": seq,
                                            "sha256": _sha(data), "state": loaded.task}}]}
        line = _line_bytes(rec)
        task = fold([rec])
        if task is None:
            raise Corrupt("Checkpoint ergibt keinen Zustand")
        fs.write_at(tfd, "events.jsonl", line + b"\n", 0o600)
        self._write_snapshot(tfd, task, seq + 1, _sha(line))
        self._cache[tid] = (self._sig(tfd), _Loaded(task, seq + 1, _sha(line), len(line) + 1, base=len(line) + 1,
                                                    first=seq + 1))
        return task

    @staticmethod
    def _read_segment(tfd: int, tid: str, first: dict) -> builtins.list[dict]:
        """Datensätze des Segments vor der Checkpoint-Zeile first: Prüfsumme, Kette in sich und über die Dateigrenze."""
        import gzip
        cp = first["events"][0]["data"]
        raw = fs.read_at(tfd, cp["segment"], 64 << 20)
        if raw is None:
            raise Corrupt(f"Segment {cp['segment']} fehlt")
        try:
            seg = gzip.decompress(raw)
        except (OSError, EOFError) as exc:
            raise Corrupt(f"Segment {cp['segment']} nicht lesbar: {exc}") from None
        if len(seg) > MAX_LOG or _sha(seg) != cp.get("sha256"):
            raise Corrupt(f"Segment {cp['segment']}: Prüfsumme falsch")
        srec, sseq, shead, _ = parse_chain(seg, tid)
        if not srec or sseq != cp.get("last_seq") or srec[0]["seq"] != cp.get("first_seq") \
                or shead != first["prev"] or sseq + 1 != first["seq"]:
            raise Corrupt(f"Segment {cp['segment']}: Kette passt nicht")
        return srec

    def _records_after(self, tfd: int, tid: str, loaded: _Loaded, since: int,
                       max_segments: int = MAX_SEGMENTS) -> tuple[builtins.list[dict], str]:
        """(Datensätze mit seq > since, Kopf-Hash bei since), auch über rotierte Segmente hinweg. Geht rückwärts vom
        geprüften Kopf und liest nur so weit wie nötig. LookupError, wenn since nicht erreichbar ist."""
        if since == loaded.seq:
            return [], loaded.head
        if not 0 <= since < loaded.seq:
            raise LookupError("seq außerhalb des Protokolls")
        out: builtins.list[dict] = []
        head = loaded.head
        data = fs.read_at(tfd, "events.jsonl", MAX_LOG) or b""
        for line in reversed(data.split(b"\n")[:-1]):
            if _sha(line) != head:
                raise Corrupt("Kette passt nicht zum Kopf")
            rec = json.loads(line)
            out.append(rec)
            head = rec["prev"]
            if rec["seq"] == since + 1:
                break
        out.reverse()
        while out and out[0]["seq"] > since + 1:
            if max_segments <= 0:
                raise LookupError("zu weit zurück")
            max_segments -= 1
            seg = [r for r in self._read_segment(tfd, tid, out[0]) if r["seq"] > since]
            head = seg[0]["prev"]
            out = seg + out
        if not out:
            raise Corrupt("Protokoll leer")
        return out, head

    def verify_chain(self, tid: str) -> dict:
        """Ganze Kette prüfen: jedes Segment entpacken, SHA-256 gegen den Checkpoint, Kette in sich und über die
        Dateigrenze, Faltung des Segments = Zustand im Checkpoint. Wirft Corrupt bei einem Bruch."""
        with self._mutex() as rfd:
            loaded = self._load_or_lock(rfd, tid)
            tfd = self._task_fd(rfd, tid)
            try:
                data = fs.read_at(tfd, "events.jsonl", MAX_LOG) or b""
                records, _, _, _ = parse_chain(data, tid)
                checked, total = 0, len(records)
                while records and records[0]["seq"] > 1:
                    cp = records[0]["events"][0]["data"]
                    srec = self._read_segment(tfd, tid, records[0])
                    if json.loads(_canon(fold(srec))) != json.loads(_canon(cp["state"])):
                        raise Corrupt(f"Segment {cp['segment']}: Zustand passt nicht zum Checkpoint")
                    checked += 1
                    total += len(srec)
                    records = srec
            finally:
                os.close(tfd)
        return {"ok": True, "segments": checked, "records": total, "seq": loaded.seq, "head": loaded.head}

    def _commit_guarded(self, rfd: int, tid: str, loaded: _Loaded, events: builtins.list[dict]) -> dict:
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
                     build: Callable[[dict], builtins.list[dict]], extra: dict | None = None) -> Result:
        key = _check_key(key)
        fp = _fingerprint(cmd, {"task": tid, **args})
        if key is None and self._source():
            key = "srv-" + secrets.token_hex(12)
        with self._mutex() as rfd:
            loaded = self._load_or_lock(rfd, tid)
            if self._replay(loaded.task, key, cmd, fp):
                return Result(copy.deepcopy(loaded.task), replayed=True)
            events = build(copy.deepcopy(loaded.task))
            if not events and key is None:
                return Result(copy.deepcopy(loaded.task))
            if key is not None:
                events.append({"type": "command", "data": {"key": key, "cmd": cmd, "fp": fp, "source": self._source(),
                                                           **(extra or {})}})
            return Result(copy.deepcopy(self._commit_guarded(rfd, tid, loaded, events)))

    def replay(self, tid: str, cmd: str, args: dict, key: str | None) -> dict | None:
        """Aufgabe, wenn dieser Befehl mit diesem Schlüssel schon festgehalten ist, sonst None. Anderer Inhalt:
        IdempotencyConflict. Vor jeder Zustandsprüfung, sonst scheitert eine Wiederholung am späteren Zustand."""
        with self._mutex() as rfd:
            t = self._load_or_lock(rfd, tid).task
            return copy.deepcopy(t) if self._replay(t, _check_key(key), cmd, _fingerprint(cmd, {"task": tid, **args})) \
                else None

    # ---------------- öffentliche Befehle
    def create(self, title: str, prompt: str, *, budget: dict | None = None, kind: str | None = None,
               session_id: str | None = None, key: str | None = None, project: str | None = None,
               also: builtins.list[dict] | None = None, guard: Iterable[str] = ()) -> Result:
        """Aufgabe anlegen. also: weitere Ereignisse in derselben ersten Zeile (Verweis auf die Quelle). Mit eigener
        session_id muss ein Gerät diese Sitzung und alle in guard benutzen dürfen (_guard_sessions, unter der Sperre).
        Eine Wiederholung mit gleichem Schlüssel gibt einem Gerät nur die eigene Aufgabe zurück."""
        key = _check_key(key)
        if project is not None and (not isinstance(project, str) or not PROJECT_ID.fullmatch(project)):
            raise TaskError("ungültige Projekt-ID")
        kind = kind or ("coding" if project is not None else "general")   # die API gibt die Art immer selbst an
        budget = normalize_budget(budget, self.default_budget)
        args = {"title": _text(title), "prompt": _text(prompt, MAX_PROMPT), "budget": budget, "kind": kind,
                "session_id": session_id, "project": project}
        fp = _fingerprint("create", args)
        me = self._source()
        with self._mutex() as rfd:
            tid: str | None = None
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
                            if not _is_device(me) or self._owned(rfd, tid, me):
                                return Result(copy.deepcopy(self._load_or_lock(rfd, tid).task), replayed=True)
                            # fremd oder gesperrt: für ein Gerät dieselbe Meldung wie bei anderem Inhalt
                            raise IdempotencyConflict(f"Schlüssel {key!r} wurde für eine andere Aufgabe benutzt")
                        except TaskNotFound:
                            pass   # Absturz nach dem Index, vor der Aufgabe: mit derselben ID anlegen
                    else:
                        if session_id is not None:   # vor dem Index: eine Ablehnung hinterlässt nichts
                            self._guard_sessions(rfd, [session_id, *guard], me)
                        tid = "t_" + secrets.token_hex(8)
                        fs.write_at(kfd, kname, _canon({"task": tid, "fp": fp}), 0o600)
                finally:
                    os.close(kfd)
            if session_id is not None:
                self._guard_sessions(rfd, [session_id, *guard], me)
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
                                                   "project": project,
                                                   "create_key": key, "created_by": self._source()}}
            task = self._commit(rfd, tid, None, [ev, *(also or [])], create=True)
            return Result(copy.deepcopy(task))

    def _same_session(self, rfd: int, session_id: str) -> builtins.list[dict]:
        """Alle lesbaren Aufgaben dieser Hermes-Sitzung (Aufrufer hält die Sperre)."""
        out = []
        for name in sorted(os.listdir(rfd)):
            if TASK_ID.fullmatch(name):
                with contextlib.suppress(TaskLocked, TaskNotFound):
                    t = self._load_or_lock(rfd, name).task
                    if t["session_id"] == session_id:
                        out.append(t)
        return out

    def _owned(self, rfd: int, tid: str, owner: str | None) -> bool:
        """Lesbar und von owner angelegt? TaskNotFound, wenn es die Aufgabe nicht gibt (Aufrufer hält die Sperre)."""
        try:
            return self._load_or_lock(rfd, tid).task.get("created_by") == owner
        except TaskLocked:
            return False

    def _stored_session(self, pfd: int, name: str) -> str | None:
        """Sitzung einer gesperrten oder beiseitegelegten Aufgabe, nur um sie auszuschließen. Gilt nur, wenn Ordner und
        beide Dateien ordentlich sind und Protokollanfang und Abbild dieselbe Aufgabe und Sitzung nennen. Sonst None."""
        try:
            tfd = os.open(name, fs.O_DIR, dir_fd=pfd)
            try:
                self._check_dir(tfd, name)
                for n in ("events.jsonl", "state.json"):
                    self._check_file(os.stat(n, dir_fd=tfd, follow_symlinks=False), n)
                raw, snap = fs.read_at(tfd, "events.jsonl", MAX_LOG), fs.read_at(tfd, "state.json", MAX_STATE)
            finally:
                os.close(tfd)
            first = json.loads((raw or b"").split(b"\n", 1)[0])["events"][0]
            one = first["data"] if first["type"] == "task.created" else first["data"]["state"]
            two = json.loads(snap or b"")["task"]
            sid = one["session_id"]
            same = one["id"] == two["id"] == name[:18] and sid == two["session_id"]
            return sid if same and isinstance(sid, str) and sid else None
        except (OSError, ValueError, KeyError, TypeError, IndexError, RecursionError):
            return None

    def _guard_sessions(self, rfd: int, sessions: Iterable[str], owner: str | None, *, strict: bool = True) -> None:
        """Ein Gerät benutzt eine Hermes-Sitzung nur, wenn ALLE ihre Aufgaben ihm gehören, auch beendete und
        archivierte, ebenso die der Sitzungen, von denen sie abgezweigt wurde. Hermes lädt den ganzen Verlauf. Gesperrte
        und beiseitegelegte (Quarantäne) zählen mit: passt ihre Sitzung oder ist sie nicht feststellbar, wird abgelehnt.
        strict=False: nicht feststellbare stören nicht (nur check_session). Der Aufrufer hält die Sperre.
        Verglichen wird die Sitzung, die NuOrb an Hermes schickt. Von ihr folgt Hermes nur Verdichtungen, nie
        Abzweigungen (resolve_resume_session_id), der Vergleich deckt also auch rotierte Sitzungen ab."""
        if not _is_device(owner):
            return
        tasks: builtins.list[dict] = []
        stored: builtins.list[str | None] = []
        for name in os.listdir(rfd):
            if TASK_ID.fullmatch(name):
                try:
                    tasks.append(self._load_or_lock(rfd, name).task)
                except TaskLocked:
                    stored.append(self._stored_session(rfd, name))
                except TaskNotFound:
                    continue
        with contextlib.suppress(FileNotFoundError):
            qfd = os.open("quarantine", fs.O_DIR, dir_fd=rfd)
            try:
                self._check_dir(qfd, "quarantine")
                # daneben liegen dort nur Einträge der Schlüssel (<name>.<hash>.json)
                stored += [self._stored_session(qfd, n) for n in os.listdir(qfd) if not n.endswith(".json")]
            finally:
                os.close(qfd)
        todo, seen = [s for s in sessions if s], set()
        while todo:
            sid = todo.pop()
            if sid in seen:
                continue
            seen.add(sid)
            for t in tasks:
                if t["session_id"] == sid:
                    if t.get("created_by") != owner:
                        raise SessionNotUsable
                    parent = (t.get("forked_from") or {}).get("session")
                    if parent:
                        todo.append(parent)
        if any(s in seen or (s is None and strict) for s in stored):
            raise SessionNotUsable

    def check_session(self, task: dict) -> None:
        """SessionNotUsable, wenn die Aufgabe einem Gerät gehört und in ihrer Sitzung fremder Verlauf stehen kann. Gilt
        für jeden Befehlsgeber, denn das Ergebnis sieht das Gerät. Weiterführen geht nur aus Endzuständen: In der
        Sitzung einer offenen Aufgabe ohne Vorgänger kann keine fremde liegen, nicht feststellbare stören dort nicht."""
        with self._mutex() as rfd:
            self._guard_sessions(rfd, [task["session_id"]], task.get("created_by"),
                                 strict=bool(task.get("continued_from")))

    def own_links(self, task: dict, owner: str | None) -> dict:
        """Aufgabe, wie owner sie sehen darf: Für ein Gerät fehlen Verweise auf Aufgaben, die ihm nicht gehören oder
        nicht lesbar sind, so als gäbe es sie nicht. Das Original bleibt unverändert."""
        if not _is_device(owner):
            return task
        with self._mutex() as rfd:
            def own(tid: Any) -> bool:
                with contextlib.suppress(TaskNotFound):
                    return isinstance(tid, str) and self._owned(rfd, tid, owner)
                return False
            out = {**task, "forks": [x for x in task.get("forks") or [] if own(x)]}
            if "continued_by" in out:
                out["continued_by"] = [x for x in out["continued_by"] if own(x)]
                if not out["continued_by"]:
                    del out["continued_by"]
            if not own((task.get("forked_from") or {}).get("task")):
                out["forked_from"] = None
            if "continued_from" in out and not own(out["continued_from"].get("task")):
                del out["continued_from"]
            return out

    def session_private(self, session_id: str, owner: str | None) -> bool:
        """Stammt alles, was Hermes zu dieser Sitzung meldet, sicher von owner? Nein, wenn ein anderer sie benutzt
        oder von ihr abgezweigt hat (Ende, Grund und letzte Nutzung verraten auch das). Für den Admin immer ja."""
        if not _is_device(owner):
            return True
        with self._mutex() as rfd:
            try:
                self._guard_sessions(rfd, [session_id], owner)
            except SessionNotUsable:
                return False
            for name in os.listdir(rfd):
                if TASK_ID.fullmatch(name):
                    with contextlib.suppress(TaskLocked, TaskNotFound):
                        t = self._load_or_lock(rfd, name).task
                        if t["session_id"] == session_id and \
                                len(self.own_links(t, owner)["forks"]) != len(t.get("forks") or []):
                            return False
                        if (t.get("forked_from") or {}).get("session") == session_id and t.get("created_by") != owner:
                            return False
        return True

    def own_by_key(self, key: str) -> dict | None:
        """Schon angelegte, lesbare Aufgabe zu diesem Schlüssel (für ein Gerät nur die eigene). Den Inhalt prüft create."""
        with self._mutex() as rfd:
            kfd = fs.open_dir("keys", dir_fd=rfd)
            try:
                raw = fs.read_at(kfd, _sha(key.encode())[:40] + ".json", 4096)
            finally:
                os.close(kfd)
            with contextlib.suppress(TaskNotFound, TaskLocked):
                t = self._load_or_lock(rfd, json.loads(raw)["task"]).task if raw else None
                if t and (not _is_device(self._source()) or t.get("created_by") == self._source()):
                    return copy.deepcopy(t)
        return None

    def session_busy(self, tid: str) -> str | None:
        """Andere offene Aufgabe in derselben Hermes-Sitzung (ID) oder None."""
        with self._mutex() as rfd:
            t = self._load_or_lock(rfd, tid).task
            return next((o["id"] for o in self._same_session(rfd, t["session_id"])
                         if o["id"] != tid and (o["state"] not in TERMINAL or o["run_active"])), None)

    def continue_task(self, tid: str, *, title: str, prompt: str, key: str, budget: dict | None = None,
                      acknowledge_unknown: bool = False) -> Result:
        """Beendete Aufgabe in DERSELBEN Hermes-Sitzung weiterführen (M10-13). Endzustände bleiben endgültig: es
        entsteht eine Folgeaufgabe mit derselben session_id, Hermes lädt deren Verlauf beim Start. Anders als beim
        Abzweigen endet die Quelle bei Hermes nicht. Nur wenn die Sitzung einen Lauf hatte, keine andere offene Aufgabe
        sie benutzt und sie nicht abgezweigt wurde (Hermes hat sie dann als „branched“ beendet). Unklares Ergebnis
        früherer Aktionen braucht acknowledge_unknown, wie beim Fortsetzen."""
        if _check_key(key) is None:
            raise TaskError("Weiterführen braucht einen Schlüssel")
        with self._mutex() as rfd:
            src = self._load_or_lock(rfd, tid).task
            same = self._same_session(rfd, src["session_id"])
            me = self._source()
            mine = [t for t in same if not _is_device(me) or t.get("created_by") == me]
            if not any(t["create_key"] == key for t in mine):      # sonst Wiederholung: create() prüft den Inhalt
                # zuerst, die Meldungen darunter verrieten sonst fremde Aufgaben
                self._guard_sessions(rfd, [src["session_id"]], me)
                if _is_device(me):
                    for f in {f for t in same for f in t.get("forks") or []}:
                        with contextlib.suppress(TaskNotFound):
                            if not self._owned(rfd, f, me):
                                raise SessionNotUsable
                if src["state"] not in TERMINAL:
                    raise InvalidTransition("nur beendete Aufgaben weiterführen, sonst fortsetzen oder anweisen")
                if not src["attempt"]:
                    raise InvalidTransition("die Aufgabe lief nie, es gibt keine Sitzung zum Weiterführen")
                if any(t["id"] != tid and (t["state"] not in TERMINAL or t["run_active"]) for t in same) \
                        or any(x in self._locked for x in src.get("continued_by") or []):
                    raise InvalidTransition("in dieser Sitzung gibt es schon eine offene oder gesperrte Aufgabe")
                if any(t.get("forks") for t in same):
                    raise InvalidTransition("die Sitzung wurde abgezweigt, bitte in der Abzweigung weiterarbeiten")
                unklar = unknown_actions(src) + open_actions(src)
                if (src["run_active"] or unklar) and not acknowledge_unknown:
                    raise NeedsDecision("Ergebnis früherer Aktionen unbekannt: " + (", ".join(unklar[:10]) or "Run"))
            res = self.create(title, prompt, budget=budget if budget is not None else src["budget"],
                              kind=src["kind"], session_id=src["session_id"], key=key, project=src["project"],
                              also=[{"type": "continue.from", "data": {"task": tid, "route": src["run_route"]}}])
            if res.task["id"] not in (src.get("continued_by") or []):
                with contextlib.suppress(LogFull):     # nur der Rückverweis; die Folgeaufgabe nennt ihre Quelle selbst
                    self.record(tid, [_link("continue.to", src, res.task)], check_budget=False)
            return res

    def ended_at(self, tid: str) -> float | None:
        """Zeit des letzten Zustandswechsels einer beendeten Aufgabe (updated_at zählt auch Archivieren), None wenn sie
        noch offen ist oder der Wechsel mehr als zwei Segmente zurückliegt."""
        with self._mutex() as rfd:
            loaded = self._load_or_lock(rfd, tid)
            if loaded.task["state"] not in TERMINAL:
                return None
            tfd = self._task_fd(rfd, tid)
            try:
                records = self._records_after(tfd, tid, loaded, loaded.first - 1)[0]
                for _ in range(3):
                    for rec in reversed(records):
                        if any(ev["type"] == "transition" for ev in rec["events"]):
                            return float(rec["ts"])
                    if records[0]["seq"] == 1:
                        break
                    records = self._read_segment(tfd, tid, records[0])
            finally:
                os.close(tfd)
        return None

    def get(self, tid: str) -> dict:
        with self._mutex() as rfd:
            return copy.deepcopy(self._load_or_lock(rfd, tid).task)

    @staticmethod
    def summary(t: dict, verified: bool) -> dict:
        """Kurzform für Listen (Panel, App)."""
        return {k: copy.deepcopy(t.get(k)) for k in
                ("id", "title", "state", "reason", "created_at", "updated_at", "usage", "budget", "attempt",
                 "run_active", "project", "blocked", "run_route", "archived_at", "created_by")} | {
            "label": label_de(t), "cancelling": cancelling(t), "locked": None, "waiting": bool(t.get("pending_approval")),
            "archived": bool(t.get("archived")), "input": bool(t.get("pending_input")), "loop": loop_info(t),
            "forked_from": (t.get("forked_from") or {}).get("task"), "verified": verified}

    def list(self) -> builtins.list[dict]:
        """Index aller Aufgaben aus den Abbildern (state.json), ohne die Kette je Aufruf zu prüfen und ohne den
        Prozess-Lock (Review P3: Abfragen im Sekundentakt). Schon geprüfte, unveränderte Aufgaben kommen aus dem Cache
        (verified: true), alle anderen aus dem Abbild (verified: false). Die volle Prüfung (Kette, Übergänge, Abbild
        gegen Protokoll) läuft beim Laden einer Aufgabe (get, jeder Befehl, Runner) und sperrt sie bei einem Fehler;
        gesperrte stehen hier als {"id", "locked": Grund}. Fremde Einträge im Ordner werden übergangen."""
        out = []
        with self._lock:
            rfd = self._root_fd()
            try:
                for name in sorted(os.listdir(rfd)):
                    if not TASK_ID.fullmatch(name):
                        continue
                    if name in self._locked:
                        out.append({"id": name, "locked": self._locked[name], "state": None})
                        continue
                    try:
                        tfd = self._task_fd(rfd, name)
                    except TaskNotFound:
                        continue
                    except OSError as exc:
                        out.append({"id": name, "locked": f"{type(exc).__name__}: {exc}"[:300], "state": None})
                        continue
                    try:
                        entry = self._index_entry(tfd, name)
                    except (OSError, ValueError, KeyError, TypeError, TaskError) as exc:
                        entry = {"id": name, "locked": f"Abbild nicht lesbar ({type(exc).__name__})", "state": None}
                    finally:
                        os.close(tfd)
                    if entry is not None:
                        out.append(entry)
            finally:
                os.close(rfd)
        return out

    def _index_entry(self, tfd: int, name: str) -> dict | None:
        sig = self._sig(tfd)
        cached = self._cache.get(name)
        if cached and cached[0] == sig:
            return self.summary(cached[1].task, True)
        if sig[0] is None and sig[1] is None:
            return None if not os.listdir(tfd) else {"id": name, "locked": "Protokoll fehlt", "state": None}
        raw = fs.read_at(tfd, "state.json", MAX_STATE)
        if raw is None:
            raise TaskError("state.json fehlt")
        self._check_file(os.stat("state.json", dir_fd=tfd, follow_symlinks=False), "state.json")
        t = json.loads(raw).get("task")
        if not isinstance(t, dict) or t.get("id") != name or t.get("state") not in STATES:
            raise TaskError("Abbild passt nicht")
        return self.summary(t, False)

    def key_known(self, key: str | None) -> bool:
        """Gibt es schon eine Aufgabe zu diesem Idempotenzschlüssel (Index keys/)? Für Grenzen: Wiederholung zählt nicht."""
        if key is None:
            return False
        _check_key(key)
        with self._mutex() as rfd:
            kfd = fs.open_dir("keys", dir_fd=rfd)
            try:
                return fs.read_at(kfd, _sha(key.encode())[:40] + ".json", 4096) is not None
            finally:
                os.close(kfd)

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
        """Abbrechen. Mit aktivem Run ist das nur die unwiderrufliche Anforderung: cancelled schreibt _cancel_end erst,
        wenn der Run beendet ist. Noch einmal abbrechen ändert nichts."""
        def build(t):
            if cancelling(t):
                return []
            _ensure(t, CANCELLED)
            if not t["run_active"]:
                return [_tr(t["state"], CANCELLED, reason)]
            return [{"type": "cancel.requested", "data": {"reason": reason}},
                    *([_tr(t["state"], PAUSED, CANCEL_REASON)] if t["state"] in ACTIVE else [])]
        return self._run_command(tid, "cancel", {"reason": reason}, key, build)

    def resume(self, tid: str, *, acknowledge_unknown: bool = False, key: str | None = None) -> Result:
        """paused/interrupted → queued. Unbekannte Aktionen brauchen acknowledge_unknown, ein ausgeschöpftes Budget
        muss vorher erhöht werden, ein volles Protokoll lässt sich nicht fortsetzen."""
        def build(t):
            _ensure(t, QUEUED)
            if cancelling(t):
                raise InvalidTransition("Aufgabe wird abgebrochen und lässt sich nicht fortsetzen")
            if t.get("archived"):
                raise InvalidTransition("Aufgabe ist archiviert, erst zurückholen")
            if t["reason"] == "event_log_full":
                raise LogFull("Ereignisprotokoll voll, Aufgabe kann nicht fortgesetzt werden")
            self.check_session(t)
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
            if (t.get("loop") or {}).get("mark"):   # sonst hielte schon der nächste gleiche Aufruf wieder an
                evs.append({"type": "loop.reset", "data": {}})
            return evs + [_tr(t["state"], QUEUED, "resumed")]
        return self._run_command(tid, "resume", {"ack": bool(acknowledge_unknown)}, key, build)

    def archive(self, tid: str, on: bool = True, *, key: str | None = None) -> Result:
        """Ausblenden (on) oder zurückholen. Nur beendete, pausierte oder unterbrochene Aufgaben. Löscht nie etwas."""
        if not isinstance(on, bool):
            raise TaskError("archived muss true/false sein")

        def build(t):
            if bool(t.get("archived")) == on:
                return []
            return [{"type": "archived", "data": {"on": on}}]
        return self._run_command(tid, "archive", {"on": on}, key, build)

    def link_fork(self, source: str, new: str, seq: int | None, session: str) -> None:
        """Abzweigung in beiden Aufgaben festhalten (neue: forked_from, Quelle: forks)."""
        self.record(new, [{"type": "fork.from", "data": {"task": source, "seq": seq, "session": session}}], check_budget=False)
        self.record(source, [_link("fork.to", self.get(source), self.get(new))], check_budget=False)

    def set_budget(self, tid: str, budget: dict, *, key: str | None = None) -> Result:
        norm = {k: v for k, v in normalize_budget(budget, {}).items() if k in budget}

        def build(t):
            if t["state"] in TERMINAL:
                raise InvalidTransition("Aufgabe ist beendet")
            return [{"type": "budget.set", "data": {"budget": norm}}]
        return self._run_command(tid, "set_budget", {"budget": norm}, key, build)

    # ---------------- vom Adapter genutzt
    def begin_run(self, tid: str, *, key: str | None = None, route: str = "voice",
                  workdir: str | None = None) -> tuple[Result, str]:
        """queued → running, Run-Übermittlung als begonnene externe Aktion. (Ergebnis, Hermes-Idempotenzschlüssel)."""
        if route not in ROUTES:
            raise TaskError("unbekannter Weg des Runs")
        def build(t):
            if t["state"] != QUEUED:
                raise InvalidTransition(f"Start nur aus queued, Zustand ist {t['state']}")
            if needs_coding(t) != (route == "coding"):   # T10: nie ein anderer Weg, egal wer startet
                raise TaskError("Weg passt nicht zur Art der Aufgabe, kein Start")
            self.check_session(t)      # letzte Prüfung vor jedem Lauf, unter der Sperre
            reached = _budget_reached(t) if t["attempt"] else None
            if reached:
                raise BudgetExceeded(f"Budget ausgeschöpft ({reached})")
            attempt = t["attempt"] + 1
            return [_tr(QUEUED, RUNNING, "run_start"),
                    {"type": "run.submitting", "data": {"attempt": attempt, "route": route, "workdir": workdir,
                                                        "idempotency_key": run_key(tid, attempt)}}]
        res = self._run_command(tid, "start", {}, key, build)
        return res, run_key(tid, res.task["attempt"])

    def record(self, tid: str, events: builtins.list[dict], *, check_budget: bool = True) -> tuple[dict, str | None]:
        """Ereignisse aus dem Run anhängen. Danach Budget prüfen: Überschreitung → paused (Grund) bzw. timed_out.
        Gibt (Aufgabe, Grund oder None) zurück; ein Grund heißt: der Run muss gestoppt werden."""
        with self._mutex() as rfd:
            loaded = self._load_or_lock(rfd, tid)
            task = self._commit_guarded(rfd, tid, loaded, events) if events else loaded.task
            reason: str | None = None
            if check_budget:
                hit = self._budget_events(task)
                if hit:
                    loaded = self._load_or_lock(rfd, tid)
                    task = self._commit_guarded(rfd, tid, loaded, [hit[1]])
                    reason = hit[0]
            return copy.deepcopy(task), reason

    def record_loop(self, tid: str, n: int, hit: dict | None, *, confirmed: bool) -> tuple[dict, str | None]:
        """Ergebnis der Schleifenprüfung nach dem Aufruf Nummer n festhalten. hit None: kein Verdacht (mehr). Angehalten
        wird nur bestätigt, mit level 2 und nur aus planning/running. (Aufgabe, Grund oder None wie record). Hat sich
        seit der Prüfung etwas geändert (neuer Aufruf, anderer Zustand), passiert nichts."""
        with self._mutex() as rfd:
            loaded = self._load_or_lock(rfd, tid)
            t = loaded.task
            lp = t.get("loop")
            if not lp or lp["n"] != n or t["state"] not in ACTIVE:
                return copy.deepcopy(t), None
            stop = bool(hit and hit["level"] == 2 and confirmed and t["state"] in CLOCKED)
            data: dict[str, Any] = {"kind": None, "next": n + loops.RECHECK}
            if hit:
                data.update(kind=hit["kind"], count=hit["count"], limit=hit["limit"], confirmed=confirmed,
                            level=2 if stop else 1)
            evs = [{"type": "loop.mark", "data": data}]
            if stop:
                evs.append(_tr(t["state"], PAUSED, LOOP_REASON))
            return copy.deepcopy(self._commit_guarded(rfd, tid, loaded, evs)), LOOP_REASON if stop else None

    def record_diff(self, tid: str, text: str, source: str = "workspace") -> dict:
        """Diff der Aufgabe festhalten (für den Code-Bereich, nur lesend angezeigt). Gekürzt auf MAX_DIFF."""
        if not isinstance(text, str):
            raise TaskError("diff muss Text sein")
        cut = fit_diff(text)
        return self.record(tid, [{"type": "diff", "data": {"text": cut, "source": _text(source, 60),
                                                          "truncated": len(cut) < len(text)}}], check_budget=False)[0]

    def set_blocked(self, tid: str, reason: str | None) -> dict:
        """Grund, warum eine wartende Aufgabe nicht startet (oder None). Schreibt nur bei Änderung."""
        t = self.get(tid)
        if t.get("blocked") == reason or t["state"] != QUEUED:
            return t
        return self.record(tid, [{"type": "blocked", "data": {"reason": reason}}], check_budget=False)[0]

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

    # ---------------- Lesen der Ereignisse, Quarantäne
    def events(self, tid: str, limit: int = 200) -> builtins.list[dict]:
        """Die letzten limit Ereignisse (flach: seq, ts, type, data), nur für eine geprüfte, nicht gesperrte Aufgabe."""
        with self._mutex() as rfd:
            self._load_or_lock(rfd, tid)
            tfd = self._task_fd(rfd, tid)
            try:
                records = self._read_log(tfd, tid)[0]
            finally:
                os.close(tfd)
        out = [{"seq": r["seq"], "ts": r["ts"], "type": e["type"], "data": e["data"]}
               for r in records for e in r["events"]]
        return out[-max(1, min(int(limit), 2000)):]

    def quarantine(self, tid: str, *, confirm: bool = False) -> str:
        """Gesperrte Aufgabe beiseitelegen: Ordner nach quarantine/<id>-<zeit> umbenennen (nie löschen), ihre
        Idempotenz-Einträge ebenso. Nur gesperrte Aufgaben, nur mit confirm. Gibt den neuen Namen zurück."""
        if confirm is not True:
            raise NeedsDecision("Quarantäne nur mit confirm: true")
        if not TASK_ID.fullmatch(tid if isinstance(tid, str) else ""):
            raise TaskNotFound(str(tid)[:40])
        with self._mutex() as rfd:
            try:
                self._load_or_lock(rfd, tid)
                raise InvalidTransition("Aufgabe ist nicht gesperrt, Quarantäne nur für gesperrte Aufgaben")
            except TaskLocked:
                pass
            qfd = fs.mkdir_at(rfd, "quarantine", 0o700)
            try:
                self._check_dir(qfd, "quarantine")
                stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime(self.clock()))
                name = f"{tid}-{stamp}"
                for i in range(100):
                    cand = name if i == 0 else f"{name}-{i}"
                    try:
                        os.stat(cand, dir_fd=qfd, follow_symlinks=False)
                    except FileNotFoundError:
                        name = cand
                        break
                else:
                    raise OSError(errno.EEXIST, "kein freier Name in quarantine", tid)
                os.rename(tid, name, src_dir_fd=rfd, dst_dir_fd=qfd)   # ein Symlink wird selbst verschoben, nie verfolgt
                kfd = fs.open_dir("keys", dir_fd=rfd)
                try:
                    for kn in os.listdir(kfd):
                        with contextlib.suppress(OSError, ValueError):
                            raw = fs.read_at(kfd, kn, 4096)
                            if raw and json.loads(raw).get("task") == tid:
                                os.rename(kn, f"{name}.{kn}", src_dir_fd=kfd, dst_dir_fd=qfd)
                finally:
                    os.close(kfd)
            finally:
                os.close(qfd)
            self._locked.pop(tid, None)
            self._cache.pop(tid, None)
            self.revision += 1
            return name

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


def fit_diff(text: str, *, keep: str = "head") -> str:
    """Diff so kürzen, dass er mit JSON-Maskierung in eine Protokollzeile passt. keep="tail": das Ende behalten."""
    cut = text[:MAX_DIFF] if keep == "head" else text[-MAX_DIFF:]
    while len(json.dumps(cut, ensure_ascii=False)) > MAX_LINE - 8192:
        n = int(len(cut) * 0.8)
        cut = cut[:n] if keep == "head" else cut[-n:]
    if keep == "tail" and len(cut) < len(text) and "\n" in cut:
        cut = cut[cut.index("\n") + 1:]   # an einer Zeilengrenze beginnen
    return cut


def parse_chain(data: bytes, tid: str) -> tuple[list[dict], int, str, int]:
    """Zeilen prüfen: seq lückenlos, prev = SHA-256 der Vorzeile. Beginnt die Datei nicht bei seq 1, muss die erste
    Zeile genau einen Checkpoint tragen (Fortsetzung nach Rotation). (Datensätze, letzte seq, Kopf, Länge Zeile 1)."""
    records: list[dict] = []
    prev, seq, first_len = "", 0, 0
    for i, line in enumerate(data.split(b"\n")[:-1] if data else []):
        try:
            rec = json.loads(line)
        except ValueError:
            raise Corrupt(f"Zeile {seq + 1} kein JSON") from None
        if not isinstance(rec, dict) or not isinstance(rec.get("ts"), (int, float)) \
                or not isinstance(rec.get("events"), list) or not isinstance(rec.get("seq"), int):
            raise Corrupt(f"Kette bricht bei Zeile {i + 1}")
        if i == 0:
            if rec["seq"] != 1:
                evs = rec["events"]
                if len(evs) != 1 or not isinstance(evs[0], dict) or evs[0].get("type") != "checkpoint" \
                        or not isinstance(rec.get("prev"), str) or len(rec["prev"]) != 64:
                    raise Corrupt("Protokoll beginnt ohne Checkpoint")
                prev, seq = rec["prev"], rec["seq"] - 1
            first_len = len(line) + 1
        if rec["seq"] != seq + 1 or rec.get("prev") != prev:
            raise Corrupt(f"Kette bricht bei Zeile {i + 1}")
        if rec.get("task") != tid:
            raise Corrupt("Zeile gehört zu anderer Aufgabe")
        records.append(rec)
        prev, seq = _sha(line), seq + 1
    return records, seq, prev, first_len


def fold(records: list[dict]) -> dict | None:
    task = None
    for rec in records:
        for ev in rec["events"]:
            task = _apply(task, ev, float(rec["ts"]))
    return task


def _line_bytes(rec: dict) -> bytes:
    return json.dumps(rec, ensure_ascii=False, separators=(",", ":")).encode()


def _foreign(src: dict, new: dict) -> bool:
    """Gehört die Quelle einem Gerät und die neue Aufgabe jemand anderem?"""
    return _is_device(src.get("created_by")) and src.get("created_by") != new.get("created_by")


def _link(kind: str, src: dict, new: dict) -> dict:
    return {"type": kind, "data": {"task": new["id"], **({"other": True} if _foreign(src, new) else {})}}


def _tr(src: str, dst: str, reason: str, error: str | None = None) -> dict:
    d = {"from": src, "to": dst, "reason": reason}
    if error:
        d["error"] = _text(error)
    return {"type": "transition", "data": d}


def cancelling(task: dict) -> bool:
    """Abbruch verlangt, der Run ist aber noch nicht nachweislich beendet."""
    return bool(task.get("cancel_requested")) and task["state"] not in TERMINAL


def label_de(task: dict) -> str:
    return CANCEL_LABEL[0] if cancelling(task) else LABELS_DE.get(str(task.get("state")), "")


def _cancel_end(task: dict, events: list[dict]) -> list[dict]:
    """Schluss eines verlangten Abbruchs, in derselben Protokollzeile wie das Ende des Runs (B2)."""
    if not cancelling(task) or not any(ev["type"] == "run.ended" for ev in events):
        return []
    status = task["last_run_status"]
    if status not in HERMES_TERMINAL and status != "rejected":
        return [_tr(task["state"], FAILED, CANCEL_UNKNOWN, "Abbruch verlangt, aber das Ende des Laufs ist nicht bestätigt. "
                    "Ob noch etwas lief oder wirkte, ist unklar.")]
    note = [] if status != "completed" else [{"type": "note", "data": {
        "text": "Beim Abbruch war der Lauf schon fertig. Seine Wirkung und seine Hintergrundprozesse bleiben."}}]
    return [*note, _tr(task["state"], CANCELLED, task["cancel_requested"])]


def _ensure(task: dict, to: str) -> None:
    if to not in STATES:
        raise InvalidTransition(f"unbekannter Zustand {to!r}")
    if to not in TRANSITIONS[task["state"]]:
        raise InvalidTransition(f"{task['state']} → {to} nicht erlaubt")


def run_key(tid: str, attempt: int) -> str:
    return f"nuorb-{tid}-{attempt}"


# ------------------------------------------------------------------ Adapter zu Hermes /v1/runs
def needs_coding(task: dict) -> bool:
    """Darf diese Aufgabe nur über das Coding-Gateway laufen? Alles außer einer ausdrücklich allgemeinen Aufgabe ohne
    Projekt (T10, fail closed). Bis 8134692 stand bei jeder Aufgabe „coding“, auch bei allgemeinen. Alte ohne
    Projekt starten deshalb nicht mehr, denn ihre Art lässt sich nicht mehr feststellen."""
    return task.get("kind") != "general" or task.get("project") is not None


class TransportError(Exception):
    """definite=True: Hermes hat sicher abgelehnt (4xx). False: unklar, ob die Anfrage ankam (Netz, Zeitüberschreitung)."""

    def __init__(self, msg: str, *, definite: bool = False, status: int | None = None):
        super().__init__(msg)
        self.definite, self.status = definite, status


class RunsTransport(Protocol):
    def start_run(self, body: dict, idempotency_key: str) -> dict: ...
    def events(self, run_id: str, last_seq: int = -1) -> Iterable[dict]: ...
    def stop(self, run_id: str) -> dict: ...
    def approval(self, run_id: str, body: dict) -> dict: ...
    def get_run(self, run_id: str) -> dict: ...
    # optional (Steer, Rückfrage, Abzweigen, Sitzungen, Schleifenprüfung): steer, clarify, fork_session, get_session,
    # session_messages, recent_messages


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
    """Echter Transport (http.client, Bearer API_SERVER_KEY, nur die lokale Schnittstelle).

    Bewusst http.client und nicht urllib.request (Review Welle 3 W4): http.client liest keine Proxy-Variablen aus der
    Umgebung und folgt keiner Weiterleitung. Der Bearer geht so nur an die Adresse aus base, über genau eine
    Verbindung je Anfrage (kein automatischer Neuaufbau). 3xx ist ein Fehler wie jeder andere Status außer 2xx.

    listener_check (Review Gate D G2): vor JEDER Anfrage mit dem Port aufgerufen, noch vor dem Verbinden.
    peer_check (Review Welle 3 W9): nach dem Verbinden mit dem verbundenen Socket aufgerufen, bevor der Schlüssel
    gelesen und auf GENAU diesem Socket gesendet wird. Nur sie schließt das Fenster zwischen Prüfung und Verbindung.
    Gibt eine der beiden einen Grund zurück (fremde uid, nichts lauscht, nicht prüfbar) oder scheitert sie, geht der
    Schlüssel nicht raus (TransportError, definite=False wie bei einem Netzfehler: nichts wurde gesendet, die Aufgabe
    bleibt fortsetzbar).

    Review 3b X8: Auch Fehler nach dem Antwortkopf (Abbruch, Frist, kein JSON-Objekt) sind TransportError mit
    definite=False. Ein Schlüssel mit Zeilenumbruch oder anderen unerlaubten Zeichen wird nie gesendet und steht nie
    in einer Meldung (http.client nennt ihn sonst im ValueError)."""

    def __init__(self, base: str = "http://127.0.0.1:8642", key: str | Callable[[], str] = "", timeout: float = 30.0,
                 listener_check: Callable[[int], str | None] | None = None,
                 peer_check: Callable[[Any], str | None] | None = None):
        m = re.fullmatch(r"http://(127\.0\.0\.1|localhost|\[::1\]):(\d{1,5})", base)
        if not m:
            raise ValueError("Hermes-API nur über die lokale Schnittstelle")
        self.base, self.key, self.timeout = base, key, timeout
        # localhost ohne Namensauflösung: immer 127.0.0.1 (darauf bezieht sich auch listener_check)
        self.host = "::1" if m.group(1) == "[::1]" else "127.0.0.1"
        self.port, self.listener_check, self.peer_check = int(m.group(2)), listener_check, peer_check

    @staticmethod
    def _refuse(check: Callable[[Any], str | None] | None, arg: Any) -> None:
        """Prüfung ausführen; Grund oder Fehler der Prüfung selbst: TransportError (fail closed)."""
        if check is None:
            return
        try:
            why = check(arg)
        except Exception as exc:   # noqa: BLE001
            why = f"check failed ({exc.__class__.__name__})"
        if why:
            raise TransportError(f"Schlüssel nicht gesendet: {why}")

    def _req(self, method: str, path: str, body: dict | None = None, headers: dict | None = None,
             stream: bool = False, max_bytes: int = 1 << 20):
        import http.client
        self._refuse(self.listener_check, self.port)
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            conn.connect()
            conn.auto_open = 0   # nie still neu verbinden: das wäre eine ungeprüfte Verbindung
            self._refuse(self.peer_check, conn.sock)
            conn.sock.settimeout(None if stream else self.timeout)
            key = self.key() if callable(self.key) else self.key
            if not re.fullmatch(r"[\x21-\x7e]*", key):
                raise TransportError("Schlüssel nicht gesendet: er enthält unerlaubte Zeichen (Zeilenumbruch, Leerzeichen?)")
            h = {"Authorization": f"Bearer {key}", "Content-Type": "application/json", "Connection": "close",
                 **(headers or {})}
            conn.request(method, path, body=None if body is None else json.dumps(body).encode(), headers=h)
            resp = conn.getresponse()
            if not 200 <= resp.status < 300:
                resp.close()
                raise TransportError(f"HTTP {resp.status}", definite=400 <= resp.status < 500, status=resp.status)
        except (OSError, http.client.HTTPException) as exc:
            conn.close()
            raise TransportError(f"Netzfehler: {exc}") from None
        except ValueError:   # Kopfzeile oder Body ungültig: der Text der Ausnahme nennt den Wert
            conn.close()
            raise TransportError("Anfrage ungültig, nicht vollständig gesendet") from None
        except BaseException:
            conn.close()
            raise
        if conn.sock is not None:
            # Server ohne „Connection: close“: nur den Socket freigeben, nicht conn.close() (schlösse auch resp).
            # Die Antwort liest über ihren eigenen Deskriptor weiter, bis resp geschlossen wird (wie in urllib).
            conn.sock.close()
            conn.sock = None
        if stream:
            return resp
        try:
            with resp:
                data = json.loads(resp.read(max_bytes) or b"{}")   # abgeschnitten = kein JSON = nicht lesbar
        except (OSError, http.client.HTTPException, ValueError, RecursionError) as exc:
            raise TransportError(f"Antwort nicht lesbar ({exc.__class__.__name__})") from None
        if not isinstance(data, dict):
            raise TransportError("Antwort nicht lesbar (kein Objekt)")
        return data

    def start_run(self, body: dict, idempotency_key: str) -> dict:
        return self._req("POST", "/v1/runs", body, {"Idempotency-Key": idempotency_key})

    def events(self, run_id: str, last_seq: int = -1) -> Iterable[dict]:
        h = {"Accept": "text/event-stream"}
        if last_seq >= 0:
            h["Last-Event-ID"] = str(int(last_seq))
        resp = self._req("GET", f"/v1/runs/{run_id}/events", headers=h, stream=True)
        with resp:
            yield from parse_sse(self._lines(resp))

    @staticmethod
    def _lines(resp) -> Iterator[bytes]:
        """Zeilen des Ereignisstroms. Nur Fehler beim Lesen werden umgewandelt, nicht die des Verbrauchers."""
        import http.client
        try:
            yield from resp
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise TransportError(f"Ereignisstrom abgebrochen ({exc.__class__.__name__})") from None

    def stop(self, run_id: str) -> dict:
        return self._req("POST", f"/v1/runs/{run_id}/stop", {})

    def approval(self, run_id: str, body: dict) -> dict:
        return self._req("POST", f"/v1/runs/{run_id}/approval", body)

    def get_run(self, run_id: str) -> dict:
        return self._req("GET", f"/v1/runs/{run_id}")

    def steer(self, run_id: str, text: str) -> dict:
        return self._req("POST", f"/v1/runs/{run_id}/steer", {"input": text})

    def clarify(self, run_id: str, body: dict) -> dict:
        return self._req("POST", f"/v1/runs/{run_id}/clarify", body)

    def fork_session(self, session_id: str, new_id: str, title: str) -> dict:
        import urllib.parse
        return self._req("POST", f"/api/sessions/{urllib.parse.quote(session_id, safe='')}/fork",
                         {"id": new_id, "title": title})

    def get_session(self, session_id: str) -> dict:
        import urllib.parse
        return self._req("GET", f"/api/sessions/{urllib.parse.quote(session_id, safe='')}")

    def session_messages(self, session_id: str) -> list[dict]:
        """Letzte Nachrichten der Sitzung (Werkzeugergebnisse mit tool_call_id), für volle Diffs."""
        import urllib.parse
        d = self._req("GET", f"/api/sessions/{urllib.parse.quote(session_id, safe='')}/messages?order=latest&limit=500")
        return d.get("data") if isinstance(d.get("data"), list) else []

    def recent_messages(self, session_id: str, limit: int) -> list[dict]:
        """Wie session_messages, aber nur die letzten limit (höchstens 500) und bis 8 MiB (Schleifenprüfung)."""
        import urllib.parse
        d = self._req("GET", f"/api/sessions/{urllib.parse.quote(session_id, safe='')}/messages"
                             f"?order=latest&limit={max(1, min(500, int(limit)))}", max_bytes=8 << 20)
        return d.get("data") if isinstance(d.get("data"), list) else []


class HermesRunsAdapter:
    """Bildet eine Aufgabe auf Hermes-Runs ab. Hermes kennt keine Pause: Pausieren stoppt den Run, Fortsetzen startet
    einen neuen Run in derselben session_id (Hermes setzt den Verlauf fort)."""

    TERMINAL_EVENTS = {"run.completed": COMPLETED, "run.failed": FAILED, "run.cancelled": CANCELLED,
                       "run.interrupted": INTERRUPTED}

    # Werkzeuge mit Wirkung auf Dateien. write_file/patch liefern in Hermes v0.23.4 einen unified diff im Ergebnis
    # (H:tools/file_operations.py _unified_diff, H:tools/patch_parser.py), terminal nicht.
    DIFF_TOOLS = frozenset({"patch", "write_file"})
    SHELL_TOOLS = frozenset({"terminal"})
    SHELL_NOTE = "terminal: Änderungen durch Shell-Befehle sind nicht enthalten"

    def __init__(self, store: TaskStore, transport: RunsTransport, *, local_provider: bool = True,
                 cost_per_1k_tokens: float = 0.0, transports: dict[str, RunsTransport] | None = None,
                 loop_limits: dict | None = None):
        self.store, self.transport = store, transport
        self.loop_limits = loops.normalize_limits(loop_limits)
        # Weg je Aufgabe (run_route): voice = Sprach-Gateway (transport), coding = Coding-Gateway (Sandbox)
        self.transports: dict[str, RunsTransport] = {"voice": transport, **(transports or {})}
        self.local_provider, self.cost_per_1k = local_provider, cost_per_1k_tokens

    def _t(self, task: dict) -> RunsTransport:
        route = task.get("run_route") or "voice"
        t = self.transports.get(route)
        if t is None:
            raise TransportError(f"kein Transport für {route}", definite=True)
        return t

    # ---------------- Start, Stop, Freigabe
    def start(self, tid: str, *, key: str | None = None, route: str = "voice", workdir: str | None = None) -> Result:
        """Run starten. route=coding: über das Coding-Gateway, workdir ist der Arbeitsordner in der Sandbox. Hermes
        kennt kein cwd je Run; der Ordner geht als Anweisung (instructions) mit, die harte Grenze ist die Sandbox."""
        if route not in self.transports:
            raise TaskError(f"Weg {route} nicht eingerichtet")
        res, ikey = self.store.begin_run(tid, key=key, route=route, workdir=workdir)
        if res.replayed or res.task.get("run_id") or not res.task["run_active"]:
            return res
        t = res.task
        body = {"input": t["prompt"] if t["attempt"] == 1 else "Setze die unterbrochene Aufgabe fort.",
                "session_id": t["session_id"]}
        if workdir:
            body["instructions"] = (f"Working directory for this task: {workdir} (inside the coding sandbox). "
                                    f"Read and write files only below {workdir} and run commands there (cd {workdir}).")
        try:
            r = self._t(t).start_run(body, ikey)
        except TransportError as exc:
            if exc.definite:
                return Result(self._not_started(tid, [
                    {"type": "action.finished", "data": {"id": f"run:{t['attempt']}", "tool": "run_submit",
                                                         "error": True, "preview": str(exc)}},
                    {"type": "run.ended", "data": {"status": "rejected", "error": str(exc)}}],
                    _tr(RUNNING, FAILED, "run_rejected", str(exc))))
            # unklar, ob Hermes den Run angenommen hat: nichts behaupten
            return Result(self._not_started(tid, [
                {"type": "action.unknown", "data": {"id": f"run:{t['attempt']}"}},
                {"type": "run.ended", "data": {"status": "unknown", "error": str(exc)}}],
                _tr(RUNNING, INTERRUPTED, "submit_unknown", str(exc))))
        run_id = r.get("run_id") if isinstance(r, dict) else None
        if not isinstance(run_id, str) or not run_id:
            return Result(self._not_started(tid, [
                {"type": "action.unknown", "data": {"id": f"run:{t['attempt']}"}},
                {"type": "run.ended", "data": {"status": "unknown", "error": "Antwort ohne run_id"}}],
                _tr(RUNNING, INTERRUPTED, "submit_unknown", "Antwort ohne run_id")))
        task, _ = self.store.record(tid, [{"type": "run.linked", "data": {"run_id": run_id}}], check_budget=False)
        if task["state"] not in ACTIVE:    # während der Anfrage pausiert oder abgebrochen: gleich stoppen
            self._stop_run(task)
        return Result(task)

    def _not_started(self, tid: str, events: list[dict], tr: dict) -> dict:
        """Ende eines Runs ohne Kennung. Wurde die Aufgabe während der Anfrage pausiert oder abgebrochen, entfällt der
        Übergang aus running (sonst bliebe der Run für immer als aktiv stehen)."""
        try:
            return self.store.record(tid, [*events, tr], check_budget=False)[0]
        except (Corrupt, InvalidTransition):
            if self.store.get(tid)["state"] in ACTIVE:
                raise
            return self.store.record(tid, events, check_budget=False)[0]

    def _stop_run(self, task: dict, *, note: bool = True) -> None:
        if task.get("run_active") and task.get("run_id"):
            try:
                self._t(task).stop(task["run_id"])
            except TransportError as exc:
                if note:
                    self.store.record(task["id"], [{"type": "note", "data": {"text": f"stop fehlgeschlagen: {exc}"}}],
                                      check_budget=False)

    def check_stopped(self, tid: str) -> dict:
        """Der Stopp ist schon eine Weile her, der Run gilt aber noch als aktiv (Stopp gescheitert, Ereignisstrom
        abgerissen): Hermes nach dem Stand fragen und, wenn der Run noch läuft, noch einmal stoppen. Schreibt nur das Ende
        des Runs, damit Wiederholungen das Protokoll nicht füllen."""
        task = self.store.get(tid)
        if not task["run_active"] or not task.get("run_id") or task["state"] in ACTIVE:
            return task
        try:
            r = self._t(task).get_run(task["run_id"])
            status = _text(r.get("status") if isinstance(r, dict) else r, 40)
        except TransportError as exc:
            if exc.status != 404:
                return task                       # nicht erreichbar: später noch einmal
            status = "unknown"
        if status not in HERMES_TERMINAL and not (status == "unknown" and cancelling(task)):
            self._stop_run(task, note=False)
            return task
        return self.store.record(tid, _run_end(task, status), check_budget=False)[0]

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

    def approval_check(self, tid: str, choice: str, *, key: str | None = None, request_id: Any = None,
                       execution_generation: Any = None) -> tuple[dict, bool]:
        """Abgleich vor jeder Wirkung (Policy, Hermes): request_id Pflicht und gleich pending_approval.request_id,
        execution_generation (wenn mitgeschickt) gleich. Wiederholung mit gleichem Schlüssel nur mit gleicher request_id
        und gleicher Antwort. (Aufgabe, ist_Wiederholung) oder ApprovalMismatch / InvalidTransition."""
        if choice not in APPROVAL_CHOICES:
            raise TaskError(f"Antwort nur {APPROVAL_CHOICES}")
        if not isinstance(request_id, str) or not request_id:
            raise ApprovalMismatch("request_id fehlt")
        if execution_generation is not None and (isinstance(execution_generation, bool)
                                                 or not isinstance(execution_generation, (int, str))):
            raise ApprovalMismatch("execution_generation ungültig")
        t = self.store.get(tid)
        if key is not None:
            rec = t["commands"].get(_check_key(key))
            if rec is not None:
                fp = _fingerprint("approval", {"task": tid, "choice": choice, "request_id": request_id})
                if rec["cmd"] == "approval" and rec["fp"] == fp:
                    return t, True
                raise ApprovalMismatch("Schlüssel gehört zu einer anderen Antwort oder Freigabe")
        if t["state"] != WAITING or not t["pending_approval"]:
            raise InvalidTransition("keine offene Freigabe")
        pa = t["pending_approval"]
        if request_id != pa.get("request_id"):
            raise ApprovalMismatch("request_id passt nicht zur offenen Freigabe")
        if execution_generation is not None and pa.get("execution_generation") not in (None, "") \
                and str(execution_generation) != str(pa["execution_generation"]):
            raise ApprovalMismatch("execution_generation passt nicht zur offenen Freigabe")
        return t, False

    def respond_approval(self, tid: str, choice: str, *, key: str | None = None, request_id: Any = None,
                         execution_generation: Any = None, binding: dict | None = None,
                         expect: dict | None = None) -> Result:
        """Antwort an Hermes, nur nach approval_check (request_id, execution_generation, Wiederholung). binding (PK7,
        tasks_api): Freigabe-ID, rule_key, Hash, Erteiler, nie Argumente. expect: die offene Freigabe, zu der die
        Bindung bestimmt wurde (sonst InvalidTransition)."""
        t, replay = self.approval_check(tid, choice, key=key, request_id=request_id,
                                        execution_generation=execution_generation)
        if replay:
            return Result(t, replayed=True)
        pa = t["pending_approval"]
        if expect is not None and expect != pa:
            raise InvalidTransition("Freigabe hat sich geändert")

        def build(task):
            if task["state"] != WAITING or task["pending_approval"] != pa:
                raise ApprovalMismatch("Freigabe hat sich geändert")
            return [{"type": "note", "data": {"text": f"Freigabe {choice}"}}]
        res = self.store._run_command(tid, "approval", {"choice": choice, "request_id": request_id}, key, build,
                                      extra={"binding": binding})   # PK7: Bindung an Aktion und Erteiler
        if res.replayed:
            return res
        body = {"choice": choice, "request_id": pa["request_id"]}
        if pa.get("execution_generation") not in (None, ""):
            gen = pa["execution_generation"]
            body["execution_generation"] = int(gen) if str(gen).isdigit() else gen
        try:
            self._t(t).approval(t["run_id"], body)
        except TransportError as exc:
            self.store.record(tid, [{"type": "note", "data": {"text": f"Freigabe nicht zugestellt: {exc}"}}],
                              check_budget=False)
        return Result(self.store.get(tid))

    # ---------------- Ereignisse
    def map_event(self, task: dict, ev: dict) -> list[dict]:
        """Ein Hermes-Ereignis → Aufgaben-Ereignisse. Unbekanntes wird als Notiz festgehalten, nie ausgeführt."""
        name, st = ev.get("event"), task["state"]
        out: list[dict] = []
        aid: str | None = None
        seq = ev.get("seq")
        if isinstance(seq, int) and not isinstance(seq, bool) and seq >= 0:
            if seq <= task.get("run_seq", -1):
                return []   # schon verarbeitet (Wiederholung nach Neuverbinden)
            out.append({"type": "run.cursor", "data": {"seq": seq}})
        if name == "replay.truncated":
            out.append({"type": "note", "data": {"text": "Hermes hat ältere Ereignisse verworfen (replay.truncated)"}})
        elif name == "message.started":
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
                failed = name == "tool.failed" or bool(ev.get("error"))
                out.append({"type": "action.finished", "data": {"id": aid, "tool": ev.get("tool"),
                                                                "error": failed, "preview": ev.get("preview")}})
                a = task["actions"][aid]
                out.append({"type": "loop.call", "data": loops.event_call(
                    task["id"], ev.get("tool_call_id"), ev.get("tool") or a["tool"], a.get("preview"),
                    ev.get("preview"), failed, unique=aid)})
                if not failed:
                    out += self._diff_events(task, aid, ev.get("tool") or a["tool"], ev.get("preview"))
            else:
                out.append({"type": "note", "data": {"text": f"{name} ohne bekannten Start: {ev.get('tool')}"}})
        elif name == "approval.request":
            if cancelling(task):    # kam noch nach dem Abbruch: keine offene Freigabe mehr anlegen
                return [*out, {"type": "note", "data": {"text": "Freigabe nach dem Abbruch nicht mehr angenommen"}}]
            # Werkzeug und Argumente für die Freigabekarte: Hermes nennt den Befehl; das Werkzeug ist die zuletzt
            # begonnene, noch offene Aktion (deren Vorschau sind die Argumente, von Hermes schon geschwärzt)
            last = next((task["actions"][k] for k in reversed(open_actions(task))), None)
            out.append({"type": "approval.pending", "data": {
                "request_id": ev.get("prompt_id") or ev.get("request_id"),
                "execution_generation": ev.get("execution_generation"),
                "command": ev.get("command"), "description": ev.get("description"), "kind": "approval",
                "tool": ev.get("tool") or (last or {}).get("tool"), "args": _preview((last or {}).get("preview")),
                # PK7: Hermes gibt den Schlüssel der Karte mit (plugin_rule:<rule_key> bei NuOrb-Karten)
                "pattern_key": ev.get("pattern_key")}})
            if WAITING in TRANSITIONS[st]:
                out.append(_tr(st, WAITING, "approval_request"))
        elif name in ("approval.responded", "approval.settled"):
            out.append({"type": "approval.settled", "data": {"choice": _text(ev.get("choice"), 20)}})
            if st == WAITING:
                out.append(_tr(WAITING, RUNNING, "approval_settled"))
        elif name in self.TERMINAL_EVENTS:
            usage = self._usage(ev.get("usage"))
            out += usage
            if usage and usage[0]["data"]["tokens_in"] + usage[0]["data"]["tokens_out"]:
                out.append({"type": "run.usage", "data": {}})   # bei run.cancelled meldet Hermes keinen Verbrauch
            target =self.TERMINAL_EVENTS[name]
            out += [{"type": "action.unknown", "data": {"id": a}} for a in open_actions(task)]
            out.append({"type": "run.ended", "data": {"status": name.split(".", 1)[1], "error": ev.get("error")}})
            if ev.get("pending_steer"):   # Hermes: Zusatzanweisung kam nicht mehr an
                out.append({"type": "note", "data": {"text": "Zusatzanweisung nicht zugestellt: "
                                                             + _text(ev.get("pending_steer"), 500)}})
            if st in ACTIVE:
                if target == COMPLETED and open_actions(task):
                    target = INTERRUPTED   # Hermes meldet fertig, aber Aktionen ohne Ergebnis: nicht als erledigt werten
                if target == FAILED and ev.get("turn_exit_reason") in ("iteration_budget", "max_iterations"):
                    out.append(_tr(st, PAUSED, "budget_steps"))
                else:
                    out.append(_tr(st, target, f"hermes_{name.split('.', 1)[1]}",
                                   ev.get("error") if target in (FAILED,) else None))
            # sonst (paused, cancelled …): Zustand bleibt, run.ended hält fest, wie Hermes den Run beendet hat
        elif name == "clarify.request":
            if cancelling(task):
                return [*out, {"type": "note", "data": {"text": "Rückfrage nach dem Abbruch nicht mehr angenommen"}}]
            # Rückfrage des Agenten (Hermes clarify, nur mit Session-Authority): Wartezustand mit Art „Eingabe“
            out.append({"type": "input.pending", "data": {
                "request_id": ev.get("prompt_id") or ev.get("request_id"),
                "execution_generation": ev.get("execution_generation"),
                "question": ev.get("question"), "choices": ev.get("choices") or [], "multi_select": ev.get("multi_select")}})
            if WAITING in TRANSITIONS[st]:
                out.append(_tr(st, WAITING, "clarify_request"))
        elif name in ("clarify.responded", "clarify.settled", "clarify.resolved"):
            if task.get("pending_input"):
                out.append({"type": "input.settled", "data": {}})
                if st == WAITING and not task.get("pending_approval"):
                    out.append(_tr(WAITING, RUNNING, "clarify_settled"))
        elif name in ("run.started", "run.queued", "run.stopping", "run.steered", "tool.progress",
                      "reasoning.available", "message.interim", "subagent.start", "subagent.complete"):
            if name.startswith("subagent."):
                out.append({"type": "note", "data": {"text": f"{name} {_text(ev.get('preview'), 200)}"}})
        else:
            out.append({"type": "note", "data": {"text": f"unbekanntes Ereignis {_text(name, 80)}"}})
        return out

    # ---------------- Diff aus den Werkzeugergebnissen
    DIFF_CHUNK = 16 << 10   # ein Werkzeugergebnis im Protokoll höchstens so groß (größere: gekürzt, markiert)

    @staticmethod
    def _parse_result(text: Any) -> dict | None:
        if isinstance(text, dict):
            return text
        if not isinstance(text, str):
            return None
        try:
            v = json.loads(text)
        except ValueError:
            return None
        return v if isinstance(v, dict) else None

    def _chunk(self, tool: str, res: dict) -> dict:
        """Diff-Ereignis (Stück) aus einem Werkzeugergebnis."""
        files = [f for k in ("files_modified", "files_created", "files_deleted") for f in (res.get(k) or [])
                 if isinstance(f, str)]
        out: dict[str, Any] = {"source": "hermes", "files": files[:200]}
        diff = res.get("diff")
        if isinstance(diff, str) and diff.strip():
            cut = fit_diff(diff[: self.DIFF_CHUNK])
            out["append"] = cut
            if len(cut) < len(diff):
                out["truncated"] = True
        elif not res.get("no_change") and res.get("success", True):
            out["incomplete"] = True
            out["notes"] = [f"{tool}: ohne Diff im Ergebnis"]
        return out

    def _diff_events(self, task: dict, aid: str, tool: str, preview: Any) -> list[dict]:
        """Nach einem erfolgreichen Werkzeugaufruf mit Wirkung den Diff der Aufgabe fortschreiben. Hermes kürzt die
        Vorschau im Ereignis auf 500 Zeichen: ist sie kein vollständiges JSON, wird der volle Diff nach dem Ende des
        Runs aus der Sitzung geholt (pending). terminal liefert keinen Diff: der Diff gilt dann als unvollständig."""
        if tool not in self.DIFF_TOOLS and tool not in self.SHELL_TOOLS:
            return []
        if tool in self.SHELL_TOOLS:
            if self.SHELL_NOTE in ((task.get("diff") or {}).get("notes") or []):
                return []
            return [{"type": "diff", "data": {"incomplete": True, "notes": [self.SHELL_NOTE]}}]
        res = self._parse_result(preview)
        if res is None:
            return [{"type": "diff", "data": {"pending_add": [aid]}}]
        return [{"type": "diff", "data": self._chunk(tool, res)}]

    def fill_pending_diffs(self, tid: str) -> dict:
        """Volle Werkzeugergebnisse für gekürzte Vorschauen aus GET /api/sessions/{id}/messages holen (dokumentierter
        Endpunkt). Klappt das nicht, bleibt der Diff als unvollständig markiert ("nicht verfügbar")."""
        task = self.store.get(tid)
        pending = list((task.get("diff") or {}).get("pending") or [])
        if not pending:
            return task
        results: dict[str, Any] = {}
        try:
            fetch = getattr(self._t(task), "session_messages", None)
            msgs = fetch(task["session_id"]) if fetch else None
            # nach dem Lesen: Kennungen der Aufrufe sind nicht sitzungsweit eindeutig, ein fremdes Ergebnis passte sonst
            self.store.check_session(task)
        except (TransportError, SessionNotUsable):
            msgs = None
        for m in msgs or []:
            if isinstance(m, dict) and m.get("role") == "tool" and isinstance(m.get("tool_call_id"), str):
                results[m["tool_call_id"]] = m.get("content")
        still = []
        for aid in pending:   # je Stück ein Eintrag (jede Protokollzeile bleibt klein)
            res = self._parse_result(results.get(aid))
            if res is None:
                still.append(aid)
            else:
                task = self.store.record(tid, [{"type": "diff", "data": self._chunk(
                    task["actions"].get(aid, {}).get("tool", ""), res)}], check_budget=False)[0]
        end: dict[str, Any] = {"pending_clear": True}
        if still:
            end.update(incomplete=True, notes=[f"Diff nicht verfügbar für {len(still)} Werkzeugaufruf(e)"])
        return self.store.record(tid, [{"type": "diff", "data": end}], check_budget=False)[0]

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
        if not stop and ev.get("event") in ("tool.completed", "tool.failed"):
            task, stop = self.check_loop(task)
        if stop:
            self._stop_run(task)
        if ev.get("event") in self.TERMINAL_EVENTS and (task.get("diff") or {}).get("pending"):
            task = self.fill_pending_diffs(tid)
        return task, stop

    def check_loop(self, task: dict) -> tuple[dict, str | None]:
        """Schleifen erkennen (M32-06, nuorb_task_loops). Verdacht aus den Ereignissen, dann Abgleich mit den vollen
        Argumenten und Ergebnissen der Sitzung. Markiert zuerst, hält nur bestätigt und erst ab der höheren Grenze an
        (paused, Grund loop_detected, fortsetzbar). Höchstens eine Abfrage je RECHECK Aufrufe."""
        lp = task.get("loop")
        if not lp or task["state"] not in ACTIVE:
            return task, None
        hit, mark, sure = loops.find(lp["calls"], self.loop_limits), lp["mark"], False
        if hit is None:
            return self.store.record_loop(task["id"], lp["n"], None, confirmed=False) if mark else (task, None)
        if lp["n"] < lp["next"] or (mark and mark["confirmed"] and hit["level"] == 1):
            return task, None
        real = self._loop_evidence(task, lp["calls"])
        if real is not None:
            hit, sure = loops.find(real, self.loop_limits), True
        return self.store.record_loop(task["id"], lp["n"], hit, confirmed=sure)

    def _loop_evidence(self, task: dict, calls: list[list]) -> list[list] | None:
        """Bestätigte Aufrufe oder None. Je Aufruf entstehen höchstens zwei Nachrichten, dazu etwas Luft für Text."""
        try:
            fetch = getattr(self._t(task), "recent_messages", None)
            msgs = fetch(task["session_id"], 2 * len(calls) + 100) if fetch else None
        except TransportError:
            return None
        return loops.confirmed(task["id"], calls, msgs)

    def pump(self, tid: str) -> dict:
        """Ereignisse des aktuellen Runs lesen, bis Hermes ihn beendet oder der Strom abreißt."""
        task = self.store.get(tid)
        if not task.get("run_id") or not task.get("run_active"):
            return task
        try:
            for ev in self._t(task).events(task["run_id"], task.get("run_seq", -1)):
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

    # ---------------- Steer, Rückfrage, Abzweigen, Sitzungen
    def _need(self, task: dict, method: str):
        fn = getattr(self._t(task), method, None)
        if fn is None:
            raise TaskError(f"Gateway kann {method} nicht")
        return fn

    @staticmethod
    def _stored(task: dict, key: str | None) -> tuple[Result, str, str]:
        """Antwort auf eine Wiederholung: das gespeicherte Ergebnis. Fehlt es (Absturz oder noch unterwegs), ist der
        Ausgang unklar; erneut gesendet wird nie."""
        r = (task["commands"].get(key) or {}).get("result") or {"outcome": "unknown", "msg": "kein Ergebnis gespeichert"}
        return Result(task, replayed=True), r["outcome"], r["msg"]

    def _send(self, tid: str, key: str | None, what: str, call: Callable[[], Any]) -> tuple[str, str]:
        """Genau einmal an Hermes senden, Ergebnis zum Schlüssel festhalten. rejected nur bei sicherer Ablehnung (4xx
        oder accepted: false), jeder andere Fehler ist unknown."""
        try:
            r = call()
            ok = not isinstance(r, dict) or bool(r.get("accepted", True))
            outcome, msg = ("accepted", "") if ok else ("rejected", "nicht angenommen")
        except TransportError as exc:
            outcome, msg = "rejected" if exc.definite else "unknown", _text(str(exc), 200)
        evs: list[dict] = []
        if key is not None:
            evs.append({"type": "command.result", "data": {"key": key, "outcome": outcome, "msg": msg}})
        if outcome != "accepted":
            wie = "abgelehnt" if outcome == "rejected" else "mit unklarem Ausgang gesendet"
            evs.append({"type": "note", "data": {"text": f"{what} {wie}: {msg}"}})
        with contextlib.suppress(LogFull):    # fehlt das Ergebnis, meldet eine Wiederholung „unklar“
            self.store.record(tid, evs, check_budget=False)
        return outcome, msg

    def steer(self, tid: str, text: str, *, key: str | None = None) -> tuple[Result, str, str]:
        """Zusatzanweisung an den laufenden Run (POST /v1/runs/{id}/steer). Hermes nimmt sie nur im Status running an.
        (Ergebnis, Ausgang aus OUTCOMES, Meldung). Wiederholung mit gleichem Schlüssel: gespeichertes Ergebnis, auch wenn
        die Aufgabe inzwischen beendet ist oder einen neuen Run hat."""
        if not isinstance(text, str) or not text.strip() or len(text) > 8000:
            raise TaskError("Zusatzanweisung: 1 bis 8000 Zeichen")
        done = self.store.replay(tid, "steer", {"text": text}, key)
        if done is not None:
            return self._stored(done, key)
        t0 = self.store.get(tid)
        if t0["state"] != RUNNING or not t0.get("run_active") or not t0.get("run_id"):
            raise InvalidTransition("Zusatzanweisung nur, solange die Aufgabe läuft")
        fn = self._need(t0, "steer")

        def build(task):
            if task["state"] != RUNNING or task.get("run_id") != t0["run_id"]:
                raise InvalidTransition("Aufgabe läuft nicht mehr")
            self.store.check_session(task)
            return [{"type": "steer", "data": {"text": _text(text, 2000)}}]
        res = self.store._run_command(tid, "steer", {"text": text}, key, build)
        if res.replayed:
            return self._stored(res.task, key)
        outcome, msg = self._send(tid, key, "Zusatzanweisung", lambda: fn(t0["run_id"], text))
        return Result(self.store.get(tid)), outcome, msg

    def answer(self, tid: str, answer: str, *, request_id: Any, execution_generation: Any = None,
               key: str | None = None) -> tuple[Result, str, str]:
        """Antwort auf GENAU die gezeigte Rückfrage (POST /v1/runs/{id}/clarify). request_id ist Pflicht und muss unter
        der Sperre die offene Rückfrage treffen, execution_generation ebenso, wenn mitgeschickt: sonst ApprovalMismatch
        und nichts wird gesendet. Ein Client ohne request_id könnte eine ältere Frage meinen, darum gibt es keinen
        Ersatzwert. Angenommen: Rückfrage erledigt, Lauf geht weiter. Sonst wartet die Aufgabe weiter. Wiederholung mit
        gleichem Schlüssel: gespeichertes Ergebnis, vor jeder Zustandsprüfung."""
        if not isinstance(answer, str) or not answer.strip() or len(answer) > 4000:
            raise TaskError("Antwort: 1 bis 4000 Zeichen")
        if not isinstance(request_id, str) or not request_id:
            raise ApprovalMismatch("request_id der gezeigten Rückfrage fehlt")
        if execution_generation is not None and (isinstance(execution_generation, bool)
                                                 or not isinstance(execution_generation, (int, str))):
            raise ApprovalMismatch("execution_generation ungültig")
        args = {"answer": answer, "request_id": request_id}
        done = self.store.replay(tid, "answer", args, key)
        if done is not None:
            return self._stored(done, key)

        def check(task) -> dict:
            pi = task.get("pending_input")
            if task["state"] != WAITING or not pi:
                raise InvalidTransition("keine offene Rückfrage")
            if pi["request_id"] != request_id or (execution_generation is not None
                                                  and str(execution_generation) != str(pi["execution_generation"])):
                raise ApprovalMismatch("die Antwort gehört zu einer anderen Rückfrage")
            return pi
        t0 = self.store.get(tid)
        pi = check(t0)
        fn = self._need(t0, "clarify")

        def build(task):
            if check(task) != pi or task.get("run_id") != t0["run_id"]:
                raise ApprovalMismatch("die Rückfrage hat sich geändert")
            self.store.check_session(task)
            return [{"type": "note", "data": {"text": "Antwort auf Rückfrage gesendet"}}]
        res = self.store._run_command(tid, "answer", args, key, build)
        if res.replayed:
            return self._stored(res.task, key)
        body = {"request_id": pi["request_id"], "execution_generation": pi["execution_generation"], "answer": answer}

        def send() -> dict:      # Hermes: 200 mit status already_resolved heißt, die Antwort wurde nicht verwendet
            r = fn(t0["run_id"], body)
            return {"accepted": not (isinstance(r, dict) and r.get("status") == "already_resolved")}
        outcome, msg = self._send(tid, key, "Antwort", send)
        if outcome != "accepted":
            return Result(self.store.get(tid)), outcome, msg
        evs = [{"type": "input.settled", "data": {}}]
        cur = self.store.get(tid)
        if cur["state"] == WAITING and cur.get("pending_input") == pi and not cur.get("pending_approval"):
            evs.append(_tr(WAITING, RUNNING, "clarify_answered"))
        if cur.get("pending_input") == pi:
            self.store.record(tid, evs, check_budget=False)
        return Result(self.store.get(tid)), "accepted", ""

    def fork(self, tid: str, *, title: str, prompt: str, from_seq: int | None = None, key: str) -> Result:
        """Neue Aufgabe in neuer Hermes-Sitzung, abgezweigt von dieser. Hermes (POST /api/sessions/{id}/fork) kopiert
        immer die GANZE bisherige Sitzung und beendet die Quelle als „branched“; ein Schnitt bei einem Ereignis ist dort
        nicht möglich. from_seq wird darum nur als Bezug festgehalten. Nur aus nicht aktiven Aufgaben."""
        _check_key(key)
        if key is None:
            raise TaskError("Abzweigen braucht einen Schlüssel")
        src, me = self.store.get(tid), self.store._source()
        old = self.store.own_by_key(key)
        if old is not None and (old.get("forked_from") or {}).get("task") not in (None, tid):
            raise IdempotencyConflict(f"Schlüssel {key!r} wurde für eine andere Aufgabe benutzt")
        if old is None:      # zuerst, die Meldungen darunter verrieten sonst fremde Aufgaben
            with self.store._mutex() as rfd:
                self.store._guard_sessions(rfd, [src["session_id"]], me)
        if src["state"] in ACTIVE or cancelling(src):
            raise InvalidTransition("Abzweigen erst, wenn die Aufgabe nicht läuft (pausieren oder warten)")
        if old is None and self.store.session_busy(tid):   # Hermes beendete deren Sitzung mit
            raise InvalidTransition("in dieser Sitzung ist noch eine andere Aufgabe offen")
        if from_seq is not None and (not isinstance(from_seq, int) or isinstance(from_seq, bool) or from_seq < 1):
            raise TaskError("from_seq muss eine positive Zahl sein")
        # fest je Schlüssel und Gerät: Wiederholung = gleiche Sitzung, aber nie die eines anderen Besitzers
        new_sid = "nuorb-fork-" + _sha(_canon([tid, key, me]) if _is_device(me) else f"{tid}:{key}".encode())[:16]
        if old is not None:      # schon angelegt, also schon kopiert: die Quelle kann inzwischen mehr enthalten
            new_sid = old["session_id"]
        elif src.get("attempt"):   # es gibt eine Sitzung bei Hermes
            fn = self._need(src, "fork_session")
            try:
                # Hermes erlaubt jeden Sitzungstitel nur einmal und höchstens 100 Zeichen, setzt ihn aber erst nach dem
                # Kopieren: Sonst käme danach 400. Darum kurz und mit fester Kennung. Der Aufgabentitel bleibt.
                fn(src["session_id"], new_sid, f"{_text(title, 80)} · {new_sid[-8:]}")
            except TransportError as exc:
                if exc.status != 409:   # 409 session_exists: schon abgezweigt (Wiederholung)
                    raise TaskError(f"Hermes konnte die Sitzung nicht abzweigen: {exc}") from None
        # create prüft die Quelle unter der Sperre noch einmal: Seit dem Kopieren kann der Admin sie weitergeführt haben.
        # Ist sie jetzt sauber, war sie es auch beim Kopieren. Der Verweis auf sie steht schon in der ersten Zeile.
        session = src["session_id"] if src.get("attempt") else ""
        res = self.store.create(title, prompt, budget=src["budget"], kind=src.get("kind") or "coding",
                                session_id=new_sid, key=key, project=src.get("project"), guard=[src["session_id"]],
                                also=[{"type": "fork.from", "data": {"task": tid, "seq": from_seq, "session": session}}])
        forks = src.get("forks") or []
        if not res.task.get("forked_from"):      # von einer älteren Version angelegt, Absturz vor den Verweisen
            self.store.link_fork(tid, res.task["id"], from_seq, session)
        elif res.task["id"] not in forks and len(forks) < 50:      # auch nachgeholt nach einem Absturz dazwischen
            self.store.record(tid, [_link("fork.to", src, res.task)], check_budget=False)
        if not res.replayed and src.get("attempt") and not _foreign(src, res.task):
            self.store.record(tid, [{"type": "note", "data": {"text": FORK_NOTE}}], check_budget=False)
        return Result(self.store.get(res.task["id"]), replayed=res.replayed)

    def sessions(self, tid: str, owner: str = "admin") -> list[dict]:
        """Hermes-Sitzungen dieser Aufgabe (eigene, Quelle einer Abzweigung, Abzweigungen) über GET /api/sessions/{id}.
        Nur die sicheren Felder, die Hermes selbst ausgibt. Ein Gerät bekommt nur eigene Aufgaben (own_links) und Werte
        nur, wenn kein anderer die Sitzung benutzt hat (session_private), sonst den Stand „unknown“."""
        task = self.store.own_links(self.store.get(tid), owner)
        ids: list[tuple[str, str, str | None]] = [(task["session_id"], "own", tid)]
        ff = task.get("forked_from") or {}
        if ff.get("session"):
            ids.append((ff["session"], "parent", ff.get("task")))
        for child in task.get("forks") or []:
            with contextlib.suppress(TaskError, OSError):
                ids.append((self.store.get(child)["session_id"], "fork", child))
        fn = getattr(self._t(task), "get_session", None)
        out = []
        for sid, rel, of in ids:
            row: dict[str, Any] = {"id": sid, "relation": rel, "task": of}
            if not task.get("attempt") and rel == "own":
                row["status"] = "not_started"
            elif fn is None:
                row["status"] = "unsupported"
            else:
                try:
                    r = fn(sid)
                    sess = r.get("session") if isinstance(r, dict) else None
                    if not self.store.session_private(sid, owner):     # nach dem Lesen, der Admin kann dazwischenkommen
                        sess = None
                    row["status"] = "ok" if isinstance(sess, dict) else "unknown"
                    if isinstance(sess, dict):
                        row["session"] = {k: sess.get(k) for k in (
                            "title", "started_at", "ended_at", "end_reason", "message_count", "tool_call_count",
                            "input_tokens", "output_tokens", "parent_session_id", "last_active", "model")}
                except TransportError as exc:
                    row["status"] = "not_found" if exc.status == 404 else "unreachable"
            out.append(row)
        return out

    def reconcile(self, tid: str) -> dict:
        """Nach einem Neustart: Hermes nach dem letzten Run fragen und das Ergebnis nur festhalten (Notiz). Der Zustand
        bleibt interrupted, bis der Mensch entscheidet."""
        task = self.store.get(tid)
        if not task.get("run_id"):
            if not cancelling(task):
                return task
            # Absturz zwischen Absenden und Antwort, dann abgebrochen: Ob Hermes den Run annahm, weiß niemand
            return self.store.record(tid, _run_end(task, "unknown"), check_budget=False)[0]
        evs: list[dict] = []
        try:
            r = self._t(task).get_run(task["run_id"])
            status = _text(r.get("status") if isinstance(r, dict) else r, 40)
            evs.append({"type": "note", "data": {"text": f"Hermes meldet für {task['run_id']}: {status}"}})
            if task["run_active"] and status in HERMES_TERMINAL:
                evs += _run_end(task, status)
            elif task["run_active"] and task["state"] not in ACTIVE:
                self._stop_run(task)   # verwaister Run (Aufgabe unterbrochen/pausiert): anhalten, nicht weiterlaufen lassen
        except TransportError as exc:
            evs.append({"type": "note", "data": {"text": f"Hermes nicht erreichbar: {exc}"}})
        task, _ = self.store.record(tid, evs, check_budget=False)
        return task


HERMES_TERMINAL = frozenset({"completed", "failed", "cancelled", "interrupted"})


def _run_end(task: dict, status: str) -> list[dict]:
    """Ende eines Runs ohne Ereignisstrom: offene Aktionen sind unbekannt."""
    return [*({"type": "action.unknown", "data": {"id": a}} for a in open_actions(task)),
            {"type": "run.ended", "data": {"status": status}}]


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
        self.fail_messages: TransportError | None = None
        self.fail_steer: TransportError | None = None
        self.fail_clarify: TransportError | None = None
        self.hermes_sessions: dict[str, dict] = {}   # Sitzungen „bei Hermes“ (für get_session/fork_session)
        self.sessions_auto = True                     # Quelle einer Abzweigung muss nicht vorher angelegt sein
        self.sessions: dict[str, list[dict]] = {}

    def start_run(self, body: dict, idempotency_key: str) -> dict:
        self.calls.append(("start", body, idempotency_key))
        if self.fail_start:
            raise self.fail_start
        if idempotency_key in self.by_key:   # wie Hermes: gleicher Schlüssel → derselbe Run
            return {"run_id": self.by_key[idempotency_key], "status": "running", "replayed": True}
        rid = f"run_{len(self.runs) + 1}"
        self.by_key[idempotency_key] = rid
        sid = body.get("session_id")
        if isinstance(sid, str):
            self.hermes_sessions.setdefault(sid, {"id": sid, "title": None})
        self.runs[rid] = {"status": "running", "events": self.scripts.pop(0) if self.scripts else []}
        return {"run_id": rid, "status": "running"}

    def events(self, run_id: str, last_seq: int = -1) -> Iterable[dict]:
        self.calls.append(("events", run_id, last_seq))
        for i, ev in enumerate(self.runs[run_id]["events"]):   # seq wie Hermes: Stelle im Strom des Runs
            if isinstance(ev, Exception):
                raise ev
            if i > last_seq:
                yield {"run_id": run_id, "seq": i, **ev}

    def stop(self, run_id: str) -> dict:
        self.calls.append(("stop", run_id))
        if self.fail_stop:
            raise self.fail_stop
        self.runs[run_id]["status"] = "stopping"
        return {"run_id": run_id, "status": "stopping"}

    def approval(self, run_id: str, body: dict) -> dict:
        self.calls.append(("approval", run_id, body))
        return {"run_id": run_id, "choice": body.get("choice"), "resolved": 1}

    def steer(self, run_id: str, text: str) -> dict:
        self.calls.append(("steer", run_id, text))
        if self.fail_steer:
            raise self.fail_steer
        return {"run_id": run_id, "accepted": True}

    def clarify(self, run_id: str, body: dict) -> dict:
        self.calls.append(("clarify", run_id, body))
        if self.fail_clarify:
            raise self.fail_clarify
        return {"run_id": run_id, "ok": True}

    def fork_session(self, session_id: str, new_id: str, title: str) -> dict:
        self.calls.append(("fork", session_id, new_id, title))
        if new_id in self.hermes_sessions:
            raise TransportError("HTTP 409", definite=True, status=409)
        if session_id not in self.hermes_sessions and not self.sessions_auto:
            raise TransportError("HTTP 404", definite=True, status=404)
        self.hermes_sessions[new_id] = {"id": new_id, "title": title, "parent_session_id": session_id}
        if session_id in self.hermes_sessions:
            self.hermes_sessions[session_id]["end_reason"] = "branched"
        return {"session": self.hermes_sessions[new_id]}

    def get_session(self, session_id: str) -> dict:
        self.calls.append(("session", session_id))
        if session_id not in self.hermes_sessions:
            raise TransportError("HTTP 404", definite=True, status=404)
        return {"session": dict(self.hermes_sessions[session_id])}

    def session_messages(self, session_id: str) -> list[dict]:
        self.calls.append(("messages", session_id))
        if self.fail_messages:
            raise self.fail_messages
        return list(self.sessions.get(session_id, []))

    def recent_messages(self, session_id: str, limit: int) -> list[dict]:
        self.calls.append(("recent", session_id, limit))
        if self.fail_messages:
            raise self.fail_messages
        return list(self.sessions.get(session_id, []))[-limit:]

    def get_run(self, run_id: str) -> dict:
        self.calls.append(("get", run_id))
        return {"run_id": run_id, "status": self.runs.get(run_id, {}).get("status", "unknown")}
