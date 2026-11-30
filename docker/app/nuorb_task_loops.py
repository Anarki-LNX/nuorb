#!/usr/bin/env python3
"""NuOrb-Server (Docker): unproduktive Schleifen in Aufgaben erkennen (M32-06). Deterministisch, ohne Modell, ohne Netz.

Reine Funktionen, der Zustand liegt als Ereignisse im Aufgabenprotokoll (nuorb_tasks: loop.call, loop.mark, loop.reset).
Gespeichert werden nur Hashes, Merkmale und Zähler, nie Argumente oder Ergebnisse.

Was Hermes v0.23.4 auf `/v1/runs/{id}/events` wirklich liefert (H:gateway/platforms/api_server_runs.py):
  * tool.started: tool, preview, tool_call_id. `preview` ist NICHT das volle Argument-Objekt, nur die Anzeige des
    wichtigsten Arguments (H:agent/display.py build_tool_preview): bei patch/write_file nur der Pfad, bei terminal ein
    gekürzter Befehl („make (+2)“). Gleiche Vorschau heißt also nicht gleiche Argumente.
  * tool.completed: tool, error, tool_call_id. Mit Session-Authority (normaler Gateway-Betrieb) ist `preview` immer
    leer und `duration` immer 0, das Ergebnis kommt nicht mit. Ohne Authority fehlt dafür tool_call_id, und `preview`
    ist das geschwärzte, auf 500 Zeichen gekürzte Ergebnis.
Ein Argument- oder Ergebnis-Hash steht in keinem Ereignis. Darum zwei Stufen:
  1. Verdacht aus den Ereignissen (Werkzeug, Vorschau, Fehler). Gleiche Aufrufe haben immer die gleiche Vorschau, der
     Verdacht übersieht also nichts, kann aber verschiedene Aufrufe verwechseln.
  2. Bestätigung mit den vollen Argumenten und Ergebnissen der Sitzung (GET /api/sessions/{id}/messages, der Endpunkt,
     aus dem auch die Diffs kommen), Zuordnung über tool_call_id. Nur Hashes verlassen confirmed().
Ohne Bestätigung wird eine Aufgabe höchstens markiert, nie angehalten (dann begrenzen weiter die Budgets).

Merkmale (analyze), gezählt seit dem letzten möglichen Fortschritt:
  repeat  derselbe Aufruf mit demselben Ergebnis
  error   derselbe Aufruf schlägt fehl (das Ergebnis darf sich unterscheiden, etwa durch Zeitangaben)
  stale   Aufrufe in Folge, von denen keiner ein neues Paar aus Aufruf und Ergebnis brachte (auch lange Zyklen)
Möglicher Fortschritt ist jeder Aufruf, der im Fenster noch nicht vorkam und etwas ändern kann (Schreiben, Befehle,
unbekannte Werkzeuge). Tests nach jeder Änderung neu laufen zu lassen zählt darum nie hoch. Reines Abfragen
(process_manage, *_poll, *_get_result) zählt gar nicht.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

WINDOW = 120            # so viele letzte Aufrufe bleiben im Zustand (begrenzt, etwa 6 KiB)
RECHECK = 10            # nach einer Prüfung frühestens nach so vielen weiteren Aufrufen wieder prüfen
KINDS = ("error", "repeat", "stale")
# Vorsichtige Vorgabe, einstellbar in tasks.json "loop" (0 = aus). *_pause wirkt nur mit Bestätigung. Hermes ermahnt das
# Modell selbst schon ab dem 2. oder 3. gleichen Aufruf (H:agent/tool_guardrails.py), bei /v1/runs aber ohne Halt: wer
# danach noch so oft wiederholt, hört nicht darauf. 25/20 lassen Warten auf einen Dienst und flackernde Tests zu.
DEFAULT_LIMITS = {"repeat_warn": 8, "repeat_pause": 25, "error_warn": 6, "error_pause": 20,
                  "stale_warn": 25, "stale_pause": 60}

ERR, CHANGE, POLL = 1, 2, 4     # Merkmale eines Aufrufs
HEX16 = re.compile(r"[0-9a-f]{16}")
READ_ONLY = frozenset({"read_file", "search_files", "web_search", "web_extract", "session_search", "skill_view",
                       "skills_list", "browser_snapshot", "browser_console", "browser_get_images", "vision_analyze",
                       "tool_search", "tool_describe", "todo_list", "todo"})
SHELL = frozenset({"terminal", "execute_code"})   # ein Fehler schließt eine Änderung nicht aus
_POLL = re.compile(r"process|process_manage|.*(_get_result|_poll)")
# Hinweise, die Hermes an Ergebnisse anhängt (mit laufender Nummer): vor dem Hash abschneiden
_NOTE = re.compile(r"\n\n\[(?:Tool loop (?:warning|hard stop): |hermes note: this is the |hermes note: the last )"
                   r"[^\[\]]{0,2000}\]\s*\Z")
_STUB = "[hermes note: this result is byte-identical to the "


def normalize_limits(raw: Any) -> dict[str, int]:
    """Grenzen aus der Konfiguration. Unbekanntes oder Unpassendes wird je Paar durch die Vorgabe ersetzt, damit ein
    Tippfehler nie zu strengeren Grenzen führt. Erlaubt: 0 (aus) oder 3 bis WINDOW // 2, pause größer als warn."""
    out = dict(DEFAULT_LIMITS)
    if not isinstance(raw, dict):
        return out

    def ok(v: Any) -> bool:
        return isinstance(v, int) and not isinstance(v, bool) and (v == 0 or 3 <= v <= WINDOW // 2)
    for k in KINDS:
        w, p = raw.get(f"{k}_warn", out[f"{k}_warn"]), raw.get(f"{k}_pause", out[f"{k}_pause"])
        if ok(w) and ok(p) and (p == 0 or (w and p > w)):
            out[f"{k}_warn"], out[f"{k}_pause"] = w, p
    return out


def _h(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8", "surrogatepass")).hexdigest()[:16]


def flags(tool: str, error: bool) -> int:
    f = ERR if error else 0
    if _POLL.fullmatch(tool):
        return f | POLL
    if tool in SHELL or (tool not in READ_ONLY and not error):
        f |= CHANGE
    return f


def event_call(tid: str, call_id: Any, tool: Any, preview: Any, result: Any, error: bool, *, unique: str = "") -> dict:
    """Ein beendeter Aufruf aus den Ereignissen: {c: Aufruf, r: Ergebnis oder "", f: Merkmale, i: Aufruf-ID}. Die Hashes
    sind an die Aufgabe gebunden. Ohne Vorschau und ohne ID ist nichts vergleichbar: dann zählt der Aufruf als neu."""
    name = tool if isinstance(tool, str) else ""
    shown = preview if isinstance(preview, str) else ""
    known_id = call_id if isinstance(call_id, str) and call_id else ""
    c = _h(tid, "call", name, shown) if shown or known_id else _h(tid, "unique", name, unique)
    r = _h(tid, "result", clean_result(name, result)) if isinstance(result, str) and result else ""
    return {"c": c, "r": r, "f": flags(name, error), "i": _h(tid, "id", known_id) if known_id else ""}


def valid_call(d: Any) -> bool:
    return isinstance(d, dict) and isinstance(d.get("c"), str) and bool(HEX16.fullmatch(d["c"])) \
        and all(isinstance(d.get(k), str) and (d[k] == "" or HEX16.fullmatch(d[k])) for k in ("r", "i")) \
        and isinstance(d.get("f"), int) and not isinstance(d["f"], bool) and 0 <= d["f"] <= 7


def analyze(calls: list[list]) -> dict[str, int]:
    """Höchstwerte je Merkmal am Ende der Liste ([c, r, f, i] je Aufruf)."""
    seen: set[str] = set()
    pairs: set[tuple] = set()
    repeat: dict[tuple, int] = {}
    error: dict[str, int] = {}
    stale = 0
    for c, r, f, _ in calls:
        if f & POLL:
            continue
        bad = bool(f & ERR)
        if c not in seen and f & CHANGE:
            repeat.clear()
            error.clear()
        pair = (c, r, bad)
        stale = stale + 1 if pair in pairs else 0
        seen.add(c)
        pairs.add(pair)
        if bad:
            error[c] = error.get(c, 0) + 1
        else:
            error.pop(c, None)
            repeat[(c, r)] = repeat.get((c, r), 0) + 1
    return {"repeat": max(repeat.values(), default=0), "error": max(error.values(), default=0), "stale": stale}


def find(calls: list[list], limits: dict[str, int]) -> dict | None:
    """Stärkster Treffer {level: 1 Verdacht | 2 anhalten, kind, count, limit} oder None."""
    m = analyze(calls)
    for level, name in ((2, "pause"), (1, "warn")):
        for kind in KINDS:
            limit = limits[f"{kind}_{name}"]
            if limit and m[kind] >= limit:
                return {"level": level, "kind": kind, "count": m[kind], "limit": limit}
    return None


def clean_result(tool: str, text: str) -> str:
    """Ergebnis ohne Hermes' eigene Schleifenhinweise und (execute_code) ohne Laufzeit und Zähler."""
    for _ in range(4):
        cut = _NOTE.sub("", text)
        if cut == text:
            break
        text = cut
    if tool == "execute_code":
        try:
            d = json.loads(text)
        except (ValueError, RecursionError):
            return text
        if isinstance(d, dict):
            d.pop("duration_seconds", None)
            if isinstance(d.get("kernel"), dict):
                d["kernel"].pop("execution_count", None)
            return _canon(d)
    return text


def _canon(v: Any) -> str:
    return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def confirmed(tid: str, calls: list[list], messages: Any) -> list[list] | None:
    """Dieselben Aufrufe mit den Hashes der vollen Argumente und Ergebnisse aus den Sitzungsnachrichten, oder None,
    wenn das nicht sicher geht (keine Nachrichten, keine oder doppelte Aufruf-IDs). Fehlende Aufrufe am Ende (noch nicht
    gespeichert) fallen weg; fehlende mittendrin (verdichtet) gelten als möglicher Fortschritt."""
    ids = [i for _, _, _, i in calls]
    if not isinstance(messages, list) or not ids or "" in ids or len(set(ids)) != len(ids):
        return None
    wanted = set(ids)
    args: dict[str, tuple[str, str]] = {}
    results: dict[str, str] = {}
    for m in messages:
        if not isinstance(m, dict):
            continue
        if m.get("role") == "assistant" and isinstance(m.get("tool_calls"), (list, tuple)):
            for tc in m["tool_calls"]:
                fn = tc.get("function") if isinstance(tc, dict) else None
                if not isinstance(fn, dict) or not isinstance(tc.get("id"), str) or not isinstance(fn.get("name"), str):
                    continue
                i = _h(tid, "id", tc["id"])
                if i not in wanted:
                    continue
                if i in args:
                    return None
                args[i] = (fn["name"], _args(fn.get("arguments")))
        elif m.get("role") == "tool" and isinstance(m.get("tool_call_id"), str):
            i = _h(tid, "id", m["tool_call_id"])
            if i not in wanted:
                continue
            if i in results:
                return None
            content = m.get("content")
            results[i] = content if isinstance(content, str) else _canon(content)
    out: list[list] = []
    last: dict[str, str] = {}      # letzter Ergebnis-Hash je Aufruf (für Hermes' Platzhalter „byte-identical“)
    for c, _, f, i in calls:
        if i not in args or i not in results:
            out.append([_h(tid, "missing", i), "", (f & POLL) | CHANGE, ""])
            continue
        name, full = args[i]
        c = _h(tid, "args", name, full)
        text = results[i]
        r = last[c] if text.startswith(_STUB) and c in last else _h(tid, "full", clean_result(name, text))
        last[c] = r
        out.append([c, r, f, i])
    while out and out[-1][3] == "":
        out.pop()
    return out or None


def _args(raw: Any) -> str:
    if isinstance(raw, str):
        try:
            return _canon(json.loads(raw))
        except (ValueError, RecursionError):
            return raw
    return _canon(raw)


TEXTS = {
    "repeat": ("Derselbe Aufruf brachte {n}-mal dasselbe Ergebnis", "The same call returned the same result {n} times"),
    "error": ("Derselbe Aufruf schlug {n}-mal fehl", "The same call failed {n} times"),
    "stale": ("{n} Aufrufe in Folge ohne neues Ergebnis", "{n} calls in a row without any new result"),
}


def describe(mark: Any) -> dict[str, str] | None:
    """Lesbarer Grund zur Markierung (deutsch, englisch), ohne Inhalte der Aufgabe."""
    if not isinstance(mark, dict) or mark.get("kind") not in TEXTS:
        return None
    de, en = (t.format(n=mark.get("count")) for t in TEXTS[mark["kind"]])
    if not mark.get("confirmed"):
        de, en = de + " (nicht bestätigt)", en + " (not confirmed)"
    return {"de": de, "en": en}
