#!/usr/bin/env python3
"""NuOrb-Server (Docker): Ereignisstrom der Aufgaben je Nutzer oder Gerät mit stabilem Zeiger (M10-11, M19-06, M22-12).
Ohne Cloud, ohne Push-Dienst: der Client fragt ab (kurz oder wartend, tasks_api) und schickt seinen letzten Zeiger mit.

Keine zweite Wahrheit: Der Strom wird bei jedem Abruf aus den Protokollen der Aufgaben nachgezogen (je Aufgabe ab der
letzten übernommenen seq, auch über rotierte Segmente, jeder Schritt gegen die Hash-Kette geprüft). Gespeichert ist nur
die Reihenfolge, je Empfänger eine Datei `<root>/feeds/admin.json` bzw. `d_<id>.json` (0600, atomar geschrieben):

  epoch    zufällig, neu bei jedem Neuaufbau
  entries  die letzten MAX_ENTRIES Einträge {n, h, task, seq, ts, state, reason, kinds}, h = Kette über die Einträge
  base     Nummer vor dem ältesten Eintrag, base_h deren Kettenwert
  last     je Aufgabe die übernommene seq mit Kopf-Hash des Protokolls

Ein Absturz zwischen Aufgabenprotokoll und Strom kann darum nichts verlieren und nichts verdoppeln: was noch nicht
übernommen ist, kommt beim nächsten Abruf. Jede Protokollzeile gibt höchstens einen Eintrag, Kennung `<task>:<seq>`.

Zeiger `<epoch>.<n>.<h>`: gilt nur, wenn genau dieser Eintrag noch Teil der Kette ist. Sonst (älter als der älteste
Eintrag, neu aufgebauter Strom, zurückgespielte Sicherung, unlesbar) lautet die Antwort `reset: true` mit Grund, einem
neuen Zeiger und dem Stand aller Aufgaben aus demselben Augenblick: der Client ersetzt seinen Stand und macht mit dem
neuen Zeiger weiter. Eine stille Lücke gibt es nicht.

Ein Gerät bekommt einen eigenen Strom nur aus eigenen Aufgaben. Auch Nummern und Wartezeiten verraten darum nichts über
fremde. Einträge enthalten nie Inhalte, nur Zustand, Grundkürzel und Art. Der Titel wird nicht gespeichert, sondern beim
Abruf ergänzt: er ist Freitext des Nutzers und kann sensibel sein (Sperrbildschirm). Abschaltbar für alle (tasks.json
"notify_titles": false) und je Abruf (titles=0).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import unicodedata
from typing import Any, Callable

import nuorb_fsops as fs
import nuorb_task_redact as rd
import nuorb_tasks as nt

MAX_ENTRIES = 1000        # je Empfänger; wer länger weg war, bekommt reset statt einer Lücke
MAX_FILE = 4 << 20
MAX_SEGMENTS = 8          # so weit zurück wird nachgezogen (je Aufgabe), darüber hinaus Neuaufbau
LAG = 500                 # ab so vielen Zeilen ohne Eintrag wird die Stelle trotzdem gespeichert
PAGE, PAGE_MAX = 100, 200
SNAPSHOT_MAX = 200
TITLE_MAX = 80
CURSOR = re.compile(r"([0-9a-f]{16})\.(\d{1,12})\.([0-9a-f]{16})")
SOURCE = re.compile(r"admin|device:(d_[0-9a-f]{6,32})")
_REASON = re.compile(r"[a-z0-9_]{1,60}")

LABELS_EN = {nt.QUEUED: "Waiting to start", nt.PLANNING: "Planning", nt.RUNNING: "Running",
             nt.WAITING: "Waiting for approval", nt.PAUSED: "Paused", nt.COMPLETED: "Completed", nt.FAILED: "Failed",
             nt.CANCELLED: "Cancelled", nt.INTERRUPTED: "Interrupted", nt.TIMED_OUT: "Timed out"}
# Art → (meldenswert, deutsch, englisch), die wichtigste zuerst. None: Text aus dem Zustand
KINDS: dict[str, tuple[bool, str | None, str | None]] = {
    "approval_needed": (True, "Freigabe nötig", "Approval needed"),
    "input_needed": (True, "Rückfrage wartet", "Question waiting"),
    "loop_paused": (True, "Angehalten: vermutlich eine Schleife", "Paused: probably stuck in a loop"),
    "budget": (True, "Angehalten: Budget ausgeschöpft", "Paused: budget used up"),
    "state": (False, None, None),
    "loop_suspected": (True, "Läuft weiter, vermutlich in einer Schleife", "Still running, probably in a loop"),
    "created": (False, "Angelegt", "Created"),
    "approval_settled": (False, "Freigabe beantwortet", "Approval answered"),
    "input_settled": (False, "Rückfrage beantwortet", "Question answered"),
    "loop_cleared": (False, "Keine Schleife mehr erkannt", "No loop detected any more"),
    "blocked": (True, "Kann noch nicht starten", "Cannot start yet"),
    "unblocked": (False, "Kann starten", "Can start"),
    "archived": (False, "Archiviert", "Archived"),
    "unarchived": (False, "Aus dem Archiv geholt", "Restored from the archive"),
    "unavailable": (True, "Nicht verfügbar (gesperrt)", "Not available (locked)"),
    "available": (False, "Wieder verfügbar", "Available again"),
    "removed": (False, "Nicht mehr vorhanden", "No longer present"),
}
ORDER = list(KINDS)
NOTIFY_STATES = frozenset({nt.COMPLETED, nt.FAILED, nt.TIMED_OUT, nt.INTERRUPTED})


class Rebuild(Exception):
    """Der gespeicherte Strom passt nicht (mehr) zu den Protokollen: neu aufbauen, alle Zeiger werden ungültig."""


def clean_title(v: Any, flt: rd.Filter | None = None) -> str:
    """Titel für Anzeigen: erst geschwärzt, dann gekürzt, ohne Steuer- und Formatzeichen (auch Schreibrichtung), eine Zeile, höchstens TITLE_MAX."""
    t = "".join(c if unicodedata.category(c)[0] != "C" else " " for c in v) if isinstance(v, str) else ""
    t = (flt or rd.Filter()).text(" ".join(t.split()))
    return t if len(t) <= TITLE_MAX else t[:TITLE_MAX - 1] + "…"


def _chain(prev: str, entry: dict) -> str:
    body = json.dumps({k: entry[k] for k in sorted(entry) if k != "h"}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(f"{prev}\n{body}".encode()).hexdigest()[:16]


def _kinds(rec: dict, last: dict) -> tuple[list[str], str | None]:
    """Arten und Grundkürzel einer Protokollzeile. Schreibt Zustand und Schleifenmarke in last fort."""
    kinds: list[str] = []
    reason: str | None = None
    for ev in rec["events"]:
        t, d = ev["type"], ev["data"]
        if t == "task.created":
            last["st"] = nt.QUEUED
            kinds.append("created")
        elif t == "checkpoint":
            last["st"] = d["state"]["state"]
        elif t == "transition":
            last["st"] = d["to"]
            r = d.get("reason")
            reason = r if isinstance(r, str) and _REASON.fullmatch(r) else "other"
            kinds.append("loop_paused" if reason == nt.LOOP_REASON else
                         "budget" if d["to"] == nt.PAUSED and reason.startswith("budget_") else "state")
        elif t == "loop.mark":
            on = d.get("kind") is not None
            if on and not last["lm"] and d.get("level") != 2:
                kinds.append("loop_suspected")
            elif not on and last["lm"]:
                kinds.append("loop_cleared")
            last["lm"] = on
        elif t == "loop.reset":
            last["lm"] = False
        elif t == "archived":
            kinds.append("archived" if d.get("on") else "unarchived")
        elif t == "blocked":
            kinds.append("blocked" if d.get("reason") else "unblocked")
        elif t in ("approval.pending", "approval.settled", "input.pending", "input.settled"):
            what, how = t.split(".")
            kinds.append(f"{what}_{'needed' if how == 'pending' else how}")
    return sorted(set(kinds), key=ORDER.index), reason


class TaskFeed:
    def __init__(self, store: nt.TaskStore, *, titles: bool = True, filters: Callable[[], rd.Filter] = rd.Filter):
        self.store, self.titles, self.filters = store, titles, filters

    # ---------------- Datei
    @staticmethod
    def _name(source: str) -> str:
        m = SOURCE.fullmatch(source)
        if not m:
            raise nt.TaskError("ungültige Quelle")
        return f"{m.group(1) or 'admin'}.json"

    def _read(self, ffd: int, name: str) -> dict:
        try:
            raw = fs.read_at(ffd, name, MAX_FILE)
            if raw is None:
                raise Rebuild
            self.store._check_file(os.stat(name, dir_fd=ffd, follow_symlinks=False), name)
            d = json.loads(raw)
            if d["v"] != 1 or not isinstance(d["last"], dict) or not re.fullmatch(r"[0-9a-f]{16}", d["epoch"]):
                raise Rebuild
            n, h = int(d["base"]), d["base_h"]
            for e in d["entries"]:
                n += 1
                if e["n"] != n or e["h"] != _chain(h, e):
                    raise Rebuild
                h = e["h"]
            for v in d["last"].values():
                if not isinstance(v["s"], int) or not isinstance(v["h"], str) or {"st", "lm", "x"} - set(v):
                    raise Rebuild
            return d
        except (ValueError, KeyError, TypeError, RecursionError):
            raise Rebuild from None

    @staticmethod
    def _head(d: dict) -> tuple[int, str]:
        return (d["entries"][-1]["n"], d["entries"][-1]["h"]) if d["entries"] else (d["base"], d["base_h"])

    # ---------------- Nachziehen
    def _load(self, rfd: int, source: str, tid: str) -> nt._Loaded | None:
        """Geprüfte Aufgabe oder None (gibt es nicht oder nicht für diese Quelle). TaskLocked: gesperrt."""
        try:
            loaded = self.store._load_or_lock(rfd, tid)
        except nt.TaskNotFound:
            return None
        return loaded if source == "admin" or loaded.task.get("created_by") == source else None

    def _sync(self, rfd: int, source: str, d: dict, own: set[str]) -> tuple[list[dict], dict[str, dict], bool]:
        """(neue Einträge ohne n/h, Aufgaben, speichern?). Schreibt d["last"] fort."""
        last: dict[str, dict] = d["last"]
        fresh: list[tuple[float, str, int, dict]] = []
        tasks: dict[str, dict] = {}
        save = False
        now = self.store.clock()

        def add(tid: str, seq: int, ts: float, mono: float, kinds: list[str], reason: str | None = None) -> None:
            fresh.append((mono, tid, len(fresh), {"task": tid, "seq": seq, "ts": ts, "state": last[tid]["st"],
                                                  "reason": reason, "kinds": kinds}))
        for tid in sorted(own | set(last)):
            known = tid in last
            v = last.get(tid) or {"s": 0, "h": "", "st": None, "lm": False, "x": False}
            try:
                loaded = self._load(rfd, source, tid)
                if loaded is None:
                    if known:
                        v["st"] = None
                        add(tid, v["s"], now, now, ["removed"])
                        del last[tid]
                    continue
                tfd = self.store._task_fd(rfd, tid)
                try:
                    recs, head = self.store._records_after(tfd, tid, loaded, v["s"], MAX_SEGMENTS)
                finally:
                    os.close(tfd)
            except LookupError:
                raise Rebuild from None
            except (nt.TaskLocked, nt.Corrupt):
                if not v["x"] and (known or source == "admin"):   # bei Geräten ist der Besitzer sonst nicht prüfbar
                    v["x"] = True
                    last[tid] = v
                    add(tid, v["s"], now, now, ["unavailable"])
                continue
            if head != v["h"]:
                raise Rebuild      # anderes Protokoll als beim letzten Mal (zurückgespielte Sicherung)
            last[tid], tasks[tid] = v, loaded.task
            mono = float(recs[0]["ts"]) if recs else now
            if v["x"]:
                v["x"] = False
                add(tid, v["s"], now, mono, ["available"])   # vor dem, was seither dazukam
            save = save or len(recs) >= LAG
            for rec in recs:
                kinds, reason = _kinds(rec, v)
                mono = max(mono, float(rec["ts"]))     # zurückgestellte Uhr ändert die Reihenfolge nicht
                if kinds:
                    add(tid, rec["seq"], rec["ts"], mono, kinds, reason)
            v["s"], v["h"] = loaded.seq, loaded.head
        fresh.sort(key=lambda x: x[:3])
        return [x[3] for x in fresh], tasks, save or bool(fresh)

    def _new(self, rfd: int, source: str, own: set[str]) -> tuple[dict, dict[str, dict]]:
        """Leerer Strom am heutigen Stand: keine alten Ereignisse, alle früheren Zeiger ungültig."""
        last: dict[str, dict] = {}
        tasks: dict[str, dict] = {}
        for tid in sorted(own):
            try:
                loaded = self._load(rfd, source, tid)
            except nt.TaskLocked:
                if source == "admin":
                    last[tid] = {"s": 0, "h": "", "st": None, "lm": False, "x": True}
                continue
            if loaded is not None:
                tasks[tid] = loaded.task
                last[tid] = {"s": loaded.seq, "h": loaded.head, "st": loaded.task["state"], "x": False,
                             "lm": nt.loop_info(loaded.task) is not None}
        return {"v": 1, "epoch": secrets.token_hex(8), "base": 0, "base_h": secrets.token_hex(8), "entries": [],
                "last": last}, tasks

    def _current(self, rfd: int, source: str) -> tuple[dict, dict[str, dict]]:
        name = self._name(source)
        own = {t["id"] for t in self.store.list()
               if source == "admin" or (not t.get("locked") and t.get("created_by") == source)}
        ffd = fs.mkdir_at(rfd, "feeds", 0o700)
        try:
            self.store._check_dir(ffd, "feeds")
            try:
                d = self._read(ffd, name)
                fresh, tasks, save = self._sync(rfd, source, d, own)
                n, h = self._head(d)
                for e in fresh:
                    n += 1
                    e["n"] = n
                    h = e["h"] = _chain(h, e)
                    d["entries"].append(e)
                drop = len(d["entries"]) - MAX_ENTRIES
                if drop > 0:
                    d["base"], d["base_h"] = d["entries"][drop - 1]["n"], d["entries"][drop - 1]["h"]
                    d["entries"] = d["entries"][drop:]
            except Rebuild:
                (d, tasks), save = self._new(rfd, source, own), True
            if save:
                data = json.dumps(d, separators=(",", ":")).encode()
                if len(data) > MAX_FILE:
                    raise nt.LogFull("Ereignisstrom zu groß (zu viele Aufgaben)")
                fs.write_at(ffd, name, data, 0o600)
            return d, tasks
        finally:
            os.close(ffd)

    # ---------------- Abruf
    def read(self, source: str, cursor: str | None = None, limit: int = PAGE, titles: bool = True) -> dict:
        """Neue Einträge nach dem Zeiger oder reset mit dem Stand aller Aufgaben (beides unter derselben Sperre)."""
        show = titles and self.titles
        limit = max(1, min(PAGE_MAX, int(limit)))
        flt = self.filters()
        with self.store._mutex() as rfd:
            d, tasks = self._current(rfd, source)
            now = self.store.clock()
            n, h = self._head(d)
            out: dict[str, Any] = {"reset": False, "events": [], "more": False, "titles": show,
                                   "progress": [_progress(t, now) for t in tasks.values() if t["state"] in nt.ACTIVE]}
            why = self._invalid(d, cursor)
            if why:
                live = sorted((t for t in tasks.values() if not t.get("archived")), key=lambda t: -t["updated_at"])
                out.update(reset=True, reason=why, cursor=f"{d['epoch']}.{n}.{h}",
                           tasks=[self._snapshot(t, d["last"][t["id"]]["s"], show, flt) for t in live[:SNAPSHOT_MAX]],
                           tasks_truncated=len(live) > SNAPSHOT_MAX)
                return out
            assert cursor is not None
            start = int(cursor.split(".")[1])
            rest = d["entries"][start - d["base"]:]
            page = rest[:limit]
            if page:
                n, h = page[-1]["n"], page[-1]["h"]
            out.update(cursor=f"{d['epoch']}.{n}.{h}", more=len(rest) > len(page),
                       events=[self._event(e, tasks.get(e["task"]), show, flt) for e in page])
            return out

    @staticmethod
    def _invalid(d: dict, cursor: str | None) -> str | None:
        """Warum der Zeiger nicht gilt, oder None."""
        if not cursor:
            return "no_cursor"
        m = CURSOR.fullmatch(cursor)
        if not m:
            return "cursor_invalid"
        n = int(m.group(2))
        if m.group(1) != d["epoch"]:
            return "feed_rebuilt"
        if n < d["base"]:
            return "cursor_expired"
        i = n - d["base"]
        if i > len(d["entries"]):
            return "feed_rebuilt"
        return None if (d["entries"][i - 1]["h"] if i else d["base_h"]) == m.group(3) else "feed_rebuilt"

    @staticmethod
    def _event(e: dict, task: dict | None, show: bool, flt: rd.Filter) -> dict:
        kind, st = e["kinds"][0], e["state"]
        notify, de, en = KINDS[kind]
        if kind == "state":
            stopping = st == nt.PAUSED and e["reason"] == nt.CANCEL_REASON   # selbst abgebrochen, noch nicht zu Ende
            de, en = nt.CANCEL_LABEL if stopping else (nt.LABELS_DE.get(st, "?"), LABELS_EN.get(st, "?"))
            notify = st in NOTIFY_STATES or (st == nt.PAUSED and e["reason"] != "user" and not stopping)
        title = clean_title(task.get("title"), flt) if show and task else ""
        out = {"id": f"{e['task']}:{e['seq']}", "task": e["task"], "seq": e["seq"], "at": e["ts"], "kind": kind,
               "kinds": e["kinds"], "state": st, "label": nt.LABELS_DE.get(st, ""), "reason": e["reason"],
               "notify": notify, "text": {"de": f"{title or 'Aufgabe'}: {de}", "en": f"{title or 'Task'}: {en}"}}
        if title:
            out["title"] = title
        if kind in ("unavailable", "available", "removed"):   # keine Protokollzeile: eigene, stabile Kennung
            out["id"] += f":{kind}:{e['n']}"
        return out

    @staticmethod
    def _snapshot(t: dict, seq: int, show: bool, flt: rd.Filter) -> dict:
        out = {"task": t["id"], "seq": seq, "state": t["state"], "label": nt.label_de(t), "cancelling": nt.cancelling(t),
               "reason": t["reason"] if _REASON.fullmatch(t["reason"]) else "other", "updated_at": t["updated_at"],
               "waiting": bool(t.get("pending_approval")), "input": bool(t.get("pending_input")),
               "blocked": bool(t.get("blocked")), "loop": nt.loop_info(t), "project": t.get("project")}
        if show:
            out["title"] = clean_title(t.get("title"), flt)
        return out


def _progress(t: dict, now: float) -> dict:
    """Laufende Zähler einer aktiven Aufgabe (Momentaufnahme, kein Ereignis, kein Prozentwert: den kennt niemand)."""
    u = t["usage"]
    run = u["runtime_s"] + (max(0.0, now - t["clock_since"]) if t.get("clock_since") is not None else 0.0)
    return {"task": t["id"], "state": t["state"], "tool_calls": u["tool_calls"], "runtime_s": round(run, 1),
            "updated_at": t["updated_at"], "loop": nt.loop_info(t)}
