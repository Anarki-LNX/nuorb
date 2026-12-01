#!/usr/bin/env python3
"""NuOrb-Server (Docker): Abschlussbericht einer Aufgabe (M10-13). Deterministisch aus dem Aufgabenspeicher, ohne
Modell, ohne Netz, nichts wird gespeichert: gleiche Aufgabe, gleicher Bericht.

Grundsatz: ohne Nachweis „nicht geprüft“, niemals „erfolgreich“. `completed` heißt nur, dass Hermes den Lauf ohne
Fehler beendet hat. Ein Testergebnis hat NuOrb heute nicht: Hermes liefert im Ereignisstrom keinen Exit-Code, nur das
Merkmal error, und die Vorschau eines Befehls ist gekürzt („make (+1)“). Auch Exit-Code 0 eines vom Agenten gewählten
Befehls wäre kein unabhängiger Nachweis (`pytest | tail`). Testähnliche Befehle stehen darum nur als Beobachtung da.

Verbrauch, immer mit Herkunft:
  Laufzeit und Werkzeugaufrufe  von NuOrb gemessen
  Schritte      Hermes meldet auf /v1/runs keine Modellrunden (message.started gibt es nur im Sitzungs-Chat): „nicht
                gemeldet“, solange der Zähler 0 ist. Das Budget max_steps greift darum bei echten Runs nicht
                (budget_not_enforced). Runden begrenzt nur agent.max_turns, je Lauf.
  Token         von Hermes am Ende eines Runs gemeldet; bei abgebrochenen und unterbrochenen Runs gar nicht. Vollständig
                nur, wenn für jeden Run eine Meldung kam.
  Kosten        „geschätzt“, „gemeldet“ oder „nicht ermittelt“ (0 heißt nicht kostenlos)
"""
from __future__ import annotations

import re
from typing import Any

import nuorb_task_redact as rd
import nuorb_tasks as nt

NOT_VERIFIED = {"de": "nicht geprüft", "en": "not verified"}
MAX_OBSERVED = 5
MAX_COMMAND = 300
FULL_TOOLS = nt.loops.READ_ONLY | nt.HermesRunsAdapter.DIFF_TOOLS | {"run_submit", "clarify"}
_TESTS = re.compile(r"(?:^|[\s;&|/(])(?:pytest|unittest|tox|nox|ctest|phpunit|rspec|jest|vitest|"
                    r"(?:npm|yarn|pnpm|bun)(?: run)? test|(?:cargo|go|dotnet|swift) test|make (?:test|check)|"
                    r"(?:mvn|gradle|gradlew)\b.*\b(?:test|check|verify))(?:$|[\s;&|)])")
_HUNK = re.compile(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
_SOURCES = {
    "measured": ("gemessen", "measured"), "reported": ("von Hermes gemeldet", "reported by Hermes"),
    "estimated": ("geschätzt", "estimated"), "not_reported": ("nicht gemeldet", "not reported"),
    "not_determined": ("nicht ermittelt", "not determined"),
}
_OPEN = {
    "not_finished": ("Die Aufgabe ist noch nicht beendet", "The task has not ended yet"),
    "run_active": ("Ob der letzte Lauf bei Hermes beendet ist, ist nicht sicher",
                   "It is not certain that the last run has ended in Hermes"),
    "unknown_actions": ("Aktionen mit unbekanntem Ergebnis: {n}", "Actions with unknown result: {n}"),
    "failed_actions": ("Fehlgeschlagene Werkzeugaufrufe: {n}", "Failed tool calls: {n}"),
    "approval": ("Eine Freigabe ist offen", "An approval is pending"),
    "input": ("Eine Rückfrage ist offen", "A question is pending"),
    "blocked": ("Die Aufgabe kann noch nicht starten", "The task cannot start yet"),
    "loop": ("Vermutlich eine unproduktive Schleife", "Probably an unproductive loop"),
    "loop_pauses": ("Wegen einer Schleife angehalten: {n}-mal", "Paused because of a loop: {n} times"),
    "diff_incomplete": ("Die Änderungen sind nicht vollständig erfasst", "The changes are not fully captured"),
    "usage_incomplete": ("Der Token-Verbrauch ist nicht vollständig", "The token usage is incomplete"),
    "not_verified": ("Das Ergebnis ist nicht geprüft", "The result is not verified"),
}
_NEXT = {
    "wait": ("Startet von selbst, sobald möglich", "Starts by itself as soon as possible"),
    "cancelling": ("Wird abgebrochen: NuOrb wartet, bis nichts mehr läuft",
                   "Cancelling: NuOrb waits until nothing is running anymore"),
    "steer": ("Läuft: Zusatzanweisung in derselben Sitzung möglich", "Running: more instructions possible in this session"),
    "approval": ("Freigabe beantworten, dann läuft dieselbe Sitzung weiter", "Answer the approval to go on in this session"),
    "answer": ("Rückfrage beantworten, dann läuft dieselbe Sitzung weiter", "Answer the question to go on in this session"),
    "resume": ("Fortsetzen: neuer Lauf in derselben Sitzung", "Resume: a new run in the same session"),
    "continue": ("Weiterführen: Folgeaufgabe in derselben Sitzung", "Continue: a follow-up task in the same session"),
    "new": ("Lief nie: neue Aufgabe anlegen", "Never ran: create a new task"),
}


def _t(pair: tuple[str, str], **kw: Any) -> dict[str, str]:
    return {"de": pair[0].format(**kw), "en": pair[1].format(**kw)}


def _value(value: Any, source: str) -> dict:
    return {"value": value, "source": source, "label": _t(_SOURCES[source])}


def diff_lines(text: str) -> tuple[int, int, list[str]]:
    """(hinzugefügt, entfernt, Dateien). Gezählt wird nur innerhalb der angekündigten Abschnitte, damit eine Zeile wie
    „--- Text“ im Inhalt weder als Kopf noch doppelt zählt."""
    added = removed = old = new = 0
    files: list[str] = []
    for line in text.split("\n"):
        if old > 0 or new > 0:
            if line[:1] == "+":
                added, new = added + 1, new - 1
            elif line[:1] == "-":
                removed, old = removed + 1, old - 1
            elif line[:1] != "\\":
                old, new = old - 1, new - 1
            continue
        m = _HUNK.match(line)
        if m:
            old, new = (int(g) if g is not None else 1 for g in m.groups())
        elif line.startswith(("--- ", "+++ ")):
            name = line[4:].split("\t")[0].strip()
            name = name[2:] if name[:2] in ("a/", "b/") else name
            if name and name != "/dev/null" and name not in files:
                files.append(name)
    return added, removed, files


def _changes(task: dict) -> dict:
    """captured: none = nichts erfasst (heißt nicht: nichts geändert), partial = mindestens das, full = vollständig
    erfasst, soweit die Werkzeuge einen Diff liefern."""
    d = task.get("diff")
    if not d:
        return {"captured": "none", "files": [], "added": None, "removed": None, "at_least": True, "notes": []}
    added, removed, files = diff_lines(d.get("text") or "")
    files = list(dict.fromkeys([*(d.get("files") or []), *files]))[:200]
    # vollständig nur, wenn kein anderes Werkzeug etwas geändert haben kann und der Diff zählbar ist
    other = any(a["tool"] not in FULL_TOOLS for a in task["actions"].values())
    uncounted = bool((d.get("text") or "").strip()) and not added and not removed
    partial = bool(d.get("truncated") or d.get("incomplete") or d.get("pending") or other or uncounted)
    return {"captured": "partial" if partial else "full", "files": files, "added": added, "removed": removed,
            "at_least": partial, "notes": list(d.get("notes") or [])}


def _usage(task: dict) -> tuple[dict, bool]:
    u, runs, reported = task["usage"], task["attempt"], int(task.get("usage_reported") or 0)
    complete = reported >= runs
    if u["cost_estimated"]:
        cost = _value(u["cost"], "estimated")
    elif u["cost"] > 0:
        cost = _value(u["cost"], "reported")
    else:
        cost = _value(None, "not_determined")
    tokens = u["tokens_in"] + u["tokens_out"]
    src = "reported" if tokens else "not_reported"
    return {"runtime_s": _value(round(u["runtime_s"], 1), "measured"),
            "tool_calls": _value(u["tool_calls"], "measured"),
            "steps": _value(u["steps"], "reported") if u["steps"] else _value(None, "not_reported"),
            "tokens_in": _value(u["tokens_in"] if tokens else None, src),
            "tokens_out": _value(u["tokens_out"] if tokens else None, src),
            "tokens_complete": complete, "runs": runs, "runs_reported": reported, "cost": cost}, complete


def _tests(task: dict, flt: rd.Filter) -> dict:
    seen = [{"command": flt.text(str(a.get("preview") or ""))[:MAX_COMMAND],
             "observed": {"done": "no_error_reported", "failed": "error_reported"}.get(a["status"], "unknown")}
            for a in task["actions"].values()
            if a.get("tool") == "terminal" and _TESTS.search(str(a.get("preview") or ""))]
    return {"status": "not_verified", "label": NOT_VERIFIED, "seen": seen[-MAX_OBSERVED:], "seen_count": len(seen)}


def next_step(task: dict) -> dict:
    """Wie es in derselben Hermes-Sitzung weitergeht (Panel und App benutzen dieselbe Aufgabe und Sitzung)."""
    st = task["state"]
    if nt.cancelling(task):
        how = "cancelling"
    elif st == nt.QUEUED:
        how = "wait"
    elif st == nt.WAITING:
        how = "answer" if task.get("pending_input") and not task.get("pending_approval") else "approval"
    elif st in nt.ACTIVE:
        how = "steer" if st == nt.RUNNING else "wait"
    elif st not in nt.TERMINAL:
        how = "resume"
    else:
        how = "continue" if task["attempt"] else "new"
    unclear = bool(nt.unknown_actions(task) or nt.open_actions(task) or task["run_active"])
    return {"how": how, "text": _t(_NEXT[how]), "session_id": task["session_id"],
            "needs_budget": how == "resume" and nt._budget_reached(task) is not None,
            "needs_acknowledge": how in ("resume", "continue") and unclear,
            "continued_by": list(task.get("continued_by") or []),
            "continued_from": (task.get("continued_from") or {}).get("task")}


def build(task: dict, ended_at: float | None, flt: rd.Filter | None = None) -> dict:
    final = task["state"] in nt.TERMINAL
    usage, complete = _usage(task)
    changes = _changes(task)
    unknown = len(nt.unknown_actions(task)) + (len(nt.open_actions(task)) if final else 0)
    failed = sum(1 for a in task["actions"].values() if a["status"] == "failed")
    lp = task.get("loop") or {}
    points: list[tuple[str, int]] = [
        ("not_finished", int(not final)), ("run_active", int(final and bool(task["run_active"]))),
        ("unknown_actions", unknown), ("failed_actions", failed), ("approval", int(bool(task.get("pending_approval")))),
        ("input", int(bool(task.get("pending_input")))), ("blocked", int(bool(task.get("blocked")))),
        ("loop", int(bool(lp.get("mark")))), ("loop_pauses", int(lp.get("pauses") or 0)),
        ("diff_incomplete", int(changes["captured"] != "full" and task["attempt"] > 0)),
        ("usage_incomplete", int(not complete)), ("not_verified", 1)]
    return {
        "task": task["id"], "title": task["title"], "project": task.get("project"), "state": task["state"],
        "label": nt.label_de(task), "reason": task["reason"], "final": final,
        "verification": {"status": "not_verified", "label": NOT_VERIFIED,
                         "agent_finished": task["state"] == nt.COMPLETED},
        "time": {"created_at": task["created_at"], "ended_at": ended_at if final else None,
                 "elapsed_s": round(max(0.0, ended_at - task["created_at"]), 1) if final and ended_at else None},
        "usage": usage, "budget_not_enforced": list(nt.NOT_ENFORCED), "changes": changes, "tests": _tests(task, flt or rd.Filter()), "error": bool(task.get("error")),
        "open": [{"code": c, "count": n, "text": _t(_OPEN[c], n=n)} for c, n in points if n],
        "next": next_step(task),
    }
