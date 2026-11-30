#!/usr/bin/env python3
"""NuOrb-Server (Docker): Zugangsdaten aus Aufgaben zurückhalten, beim Ausliefern an Panel und Geräte.

Die Erkennung selbst steht nur in nuorb_code_view (Coding-Ansicht): Dateinamen (sensitive, _file_marks), private
Schlüssel (_KEYBLOCK), Zerlegung von Diffs (parse_diff) und Schwärzung (Redactor, auch mit den geheimen Werten aus
Hermes' .env). Dieses Modul legt nur fest, welches Feld einer Aufgabe wie behandelt wird.

Gespeichert wird unverändert (nur nuorb liest, 0600). Gründe: Der Admin prüft das Original in der Coding-Ansicht (je
Klick, vorher im Audit-Protokoll), das Protokoll ist eine Hash-Kette und darf nachträglich nicht geändert werden, und
beim Ausliefern gilt jede Verbesserung der Erkennung sofort auch für alte Aufgaben.

Zuerst wird geschwärzt, dann gekürzt. Gespeicherte Texte sind schon gekürzt: Ein Wort an der Schnittstelle kann Teil
eines Geheimnisses sein, das keine Regel mehr erkennt, und fällt weg, ebenso das letzte Wort einer laufenden Ausgabe.
Einzelne Ausgabestücke sind zurückgehalten (ein Geheimnis kann auf zwei verteilt sein), der Text steht in output_tail.
Was sich nicht schwärzen lässt (zu lang, Zeit um, .env nicht lesbar), ist ganz zurückgehalten.

Alles Entfernte ist sichtbar (REDACTED, withheld(…), CUT) und in `filtered` zusammengefasst. Anzahl, Reihenfolge, seq
und type der Ereignisse bleiben: Die Seite ordnet die Vorschauen der Coding-Ansicht danach zu.

Grenzen wie in nuorb_code_view: Geheimnisse ohne Namen, unter harmlosem Dateinamen, kodiert oder absichtlich zerlegt
erkennt das nicht, Harmloses wird manchmal geschwärzt. Auf Karten kann nach einem Shell-Zeichen ein Rest stehen bleiben,
aber nicht von einem bekannten Wert (card).
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable

import nuorb_code_view as cv

REDACTED = "[geschwärzt/redacted]"
CUT = "[gekürzt · cut]"
WITHHELD = "[zurückgehalten · withheld: "
CACHE_MAX = 1000


def withheld(what: str) -> str:
    return f"{WITHHELD}{what}]"


# Mitte eines gekürzten Schlüssels ohne Kopf und Ende (das erkennt _KEYBLOCK nicht)
_BLOCK = re.compile(r"(?m)(?:^[ +\-]{0,2}[A-Za-z0-9+/]{60,}={0,2}\r?(?:\n|\Z)){3,}")
# Zeichen, mit denen ein weiterer Befehl beginnen kann: eine Schwärzung auf Karten geht nie darüber hinweg
_SHELL_SPLIT = re.compile(r"([;&|<>()$`\\\n\r])")
# Kennungen (der Client schickt sie zurück) und feste Wörter von NuOrb, beides kein freier Text
_FIXED = frozenset({
    "id", "task", "request_id", "session_id", "session", "run_id", "key", "create_key", "pattern_key", "fp", "project",
    "segment", "idempotency_key", "grant_id", "rule_key", "args_sha256", "sha256", "state", "from", "to", "label", "kind",
    "type", "status", "created_by", "source", "cmd", "run_route", "route", "outcome", "how", "code", "de", "en",
    "relation", "continued_from", "c", "r", "i"})
_CARD_FIELDS = ("args", "command", "description", "tool")
_SECRET_MARKS = {"key", "secret"}
# Enthalten den Argument-Hash (ganz oder den Anfang): Damit ließen sich kurze Geheimnisse durch Ausprobieren erraten.
# Nur der Server liest sie (tasks_api._card_call und _bind_card, aus der ungefilterten Aufgabe).
_HASHED = ("pattern_key", "rule_key", "args_sha256")


def _last_word(text: str) -> str:
    i = len(text)
    while i > 0 and not text[i - 1].isspace():
        i -= 1
    return text[i:]


def filtered(v: Any) -> dict:
    """Was in einer Antwort fehlt (nach den sichtbaren Marken)."""
    text = json.dumps(v, ensure_ascii=False, default=str)
    return {"redacted": REDACTED in text, "withheld": WITHHELD in text, "cut": CUT in text}


class Filter:
    """Filterung für eine Antwort. red: Redactor der Coding-Ansicht (je Anfrage, mit Zeitgrenze)."""

    def __init__(self, red: cv.Redactor | None = None):
        self.red = red or cv.Redactor()

    # ---------------- Text
    def _mask(self, text: str) -> str:
        """Ganzer Text über die Schwärzung der Coding-Ansicht. Unverändert, mit sichtbaren Marken oder zurückgehalten."""
        if not text:
            return text
        shown = cv._text(text)
        out = shown.masked(self.red)
        if out is None:
            return withheld("cannot be redacted")
        return text if out == shown.text else out.replace("***", REDACTED)

    @staticmethod
    def _has_key(text: str) -> bool:
        return bool(cv._KEYBLOCK.search(text) or cv._KEYBLOCK.search(cv._squash(text)))

    def text(self, text: str) -> str:
        """Freier Text. Enthält er einen privaten Schlüssel, ist er ganz zurückgehalten (wie in der Coding-Ansicht).
        Von einem schon beim Speichern gekürzten Text fällt das letzte Wort weg."""
        if self._has_key(text):
            return withheld("private key")
        if len(text) >= 490 and text.endswith(("…", "...")):
            body = text.rstrip(".…")
            text = body[:len(body) - len(_last_word(body))] + CUT
        return self._mask(_BLOCK.sub(lambda m: withheld("encoded block") + "\n", text))

    def card(self, text: str) -> str:
        """Freigabekarte und Vorschau: dieselbe Schwärzung, aber je Stück zwischen Shell-Zeichen. So verdeckt ein
        geschwärzter Wert nie einen weiteren Befehl. Mit privatem Schlüssel oder einem bekannten Wert, der selbst ein
        Shell-Zeichen enthält (je Stück nicht erkennbar), ist das Feld ganz zurückgehalten."""
        if self._has_key(text):
            return withheld("private key")
        if self._split_value(text):
            return withheld("credentials")
        return "".join(p if i % 2 else self._mask(p) for i, p in enumerate(_SHELL_SPLIT.split(text)))

    def _split_value(self, text: str) -> bool:
        """Steht ein bekannter Wert mit Shell-Zeichen im Text, auch mit JSON-Maskierung, unsichtbaren Zeichen oder am
        Ende abgeschnitten?"""
        for t in {text, cv._squash(text)}:
            tail = t.rstrip("….")
            for v in self.red.known:
                for w in {v, json.dumps(v)[1:-1], json.dumps(v, ensure_ascii=False)[1:-1]}:
                    m = _SHELL_SPLIT.search(w)
                    if m and (w in t or any(tail.endswith(w[:n]) for n in range(max(4, m.end()), len(w)))):
                        return True
        return False

    def names_secret(self, name: str) -> bool:
        """Heißt ein Argument password, token …?"""
        return self._mask(f"{name}=xxxxxxxxxxxx") != f"{name}=xxxxxxxxxxxx"

    def walk(self, v: Any) -> Any:
        """Jeden freien Text in einem Objekt filtern; Kennungen, feste Wörter und Zahlen bleiben."""
        if isinstance(v, str):
            return self.text(v)
        if isinstance(v, dict):
            return {k: x if k in _FIXED and isinstance(x, str) else self.walk(x) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [self.walk(x) for x in v]
        return v

    def output(self, text: str, *, limit: int, running: bool) -> str:
        """Ausgabe am Stück. Vorn gekürzt oder länger als die Schwärzung erlaubt: ab der nächsten ganzen Zeile."""
        if self._has_key(text):
            return withheld("private key")
        front = ""
        if len(text) >= limit or len(text) > cv.REDACT_MAX:
            text = text[-cv.REDACT_MAX:]
            nl = text.find("\n")
            front, text = CUT + "\n", text[nl + 1:] if nl >= 0 else ""
        word = _last_word(text) if running else ""
        end = CUT if word else ""
        return front + self.text(text[:len(text) - len(word)]) + end

    # ---------------- Diffs und Ergebnisse
    def diff(self, text: str) -> tuple[str, list[dict]]:
        """(gefilterter Diff, zurückgehaltene Dateien [{path, reason, lines}]). Zerlegt wird wie in der Coding-Ansicht,
        auch mit deren Schutz vor vorgetäuschten Köpfen. Ohne Treffer bleibt der Text, wie er ist."""
        if not text:
            return text, []
        parsed = cv.parse_diff(text, full=True)      # erst schwärzen, dann lange Zeilen kürzen

        def cut(lines: list[str]) -> list[str]:
            return [x[:cv.MAX_LINE + 1] for x in lines]
        held: list[dict] = []
        out: list[str] = []
        changed = parsed["truncated"] or parsed["long_lines"]
        for f in parsed["files"]:
            path, old = self.text(f["path"]), self.text(f["old_path"] or f["path"])
            changed = changed or path != f["path"] or (f["old_path"] is not None and old != f["old_path"])
            rows = [(k if k in " +-" else "") + s for k, _, _, s in f["lines"]]
            meta = next((i for i, x in enumerate(f["lines"]) if x[0] != "~"), len(rows))
            head = [] if f["status"] in ("unknown", "meta") else [
                "--- " + ("/dev/null" if f["status"] == "added" else f"a/{old}"),
                "+++ " + ("/dev/null" if f["status"] == "deleted" else f"b/{path}")]
            body = "\n".join(rows)
            reason = {"secret": "credentials", "key": "private key", "unknown": "unknown origin"}.get(f["secret"])
            if reason is None and self._has_key(body):
                reason = "private key"
            shown = "" if reason else self.text(body)
            if reason is None and body and shown.startswith(WITHHELD):
                reason = "cannot be redacted"
            if reason:
                n = sum(1 for x in f["lines"] if x[0] in " +-" or f["secret"] == "unknown")
                held.append({"path": path, "reason": reason, "lines": n})
                out += [*head, withheld(f"{path or '?'}, {reason}, {n} lines")]
            elif shown != body:
                changed = True
                out += [*head, *cut(shown.split("\n"))]
            else:
                out += [*cut(rows[:meta]), *head, *cut(rows[meta:])]
        if not held and not changed:
            return text, []
        if parsed["truncated"] or parsed["long_lines"]:
            out.append(CUT)
        return "\n".join(out) + "\n", held

    def result(self, args: Any, result: Any) -> Any:
        """Ergebnisvorschau eines Aufrufs. Ganz zurückgehalten, wenn der Aufruf eine Datei mit Zugangsdaten nennt,
        sein Diff eine nennt oder der Aufruf unbekannt ist."""
        if not isinstance(result, str) or not result:
            return self.walk(result)
        if not isinstance(args, str):
            return withheld("unknown call")
        if _SECRET_MARKS & cv._file_marks(args) or (
                '"diff' in result.replace("\\", "")
                and _SECRET_MARKS & cv._file_marks(result.replace("\\n", "\n"))):
            return withheld("credentials")
        if self._has_key(result):
            return withheld("private key")
        try:
            d = json.loads(result)
        except (ValueError, RecursionError):
            return self.text(result)
        if isinstance(d, dict) and isinstance(d.get("diff"), str):
            d["diff"], held = self.diff(d["diff"])
            result = json.dumps(d, ensure_ascii=False) if held else result
        return self.text(result)

    def diff_fields(self, d: dict) -> dict:
        out = self.walk({k: v for k, v in d.items() if k not in ("text", "append")})
        held: list[dict] = []
        changed = False
        for k in ("text", "append"):
            if isinstance(d.get(k), str):
                out[k], more = self.diff(d[k])
                held += more
                changed = changed or out[k] != d[k]
        if changed:      # nie als vollständig anzeigen
            out.update(filtered=True, withheld=held, incomplete=True)
            out["notes"] = [*(out.get("notes") or []), "Diff gefiltert: Teile sind zurückgehalten oder geschwärzt"]
        return out

    # ---------------- Aufgabe und Ereignisse
    def command(self, cmd: Any) -> Any:
        """Befehl ohne Argument-Hash: Die Bindung einer Freigabe (PK7) zeigt nur noch, wer wann was freigab."""
        b = cmd.get("binding") if isinstance(cmd, dict) else None
        return {**cmd, "binding": {k: v for k, v in b.items() if k not in _HASHED}} if isinstance(b, dict) else cmd

    def approval(self, pa: Any) -> Any:
        if not isinstance(pa, dict):
            return pa
        pa = {k: None if k in _HASHED else v for k, v in pa.items()}   # das Feld bleibt, die App kennt es leer
        return {k: self.card(v) if k in _CARD_FIELDS and isinstance(v, str) else self.walk({k: v})[k]
                for k, v in pa.items()}

    def task(self, task: dict, *, output_limit: int, running: bool) -> dict:
        """Aufgabe für Panel und Geräte, `filtered` sagt, was fehlt. Das Original bleibt unverändert. Reicht die Zeit
        der Schwärzung nicht, trifft es zuletzt die älteren Aktionen, nicht die Freigabekarte."""
        card = self.approval(task.get("pending_approval"))
        out = self.walk({k: v for k, v in task.items() if k not in ("actions", "diff", "output_tail", "pending_approval")})
        if isinstance(out.get("commands"), dict):
            out["commands"] = {k: self.command(v) for k, v in out["commands"].items()}
        out["pending_approval"] = card
        out["diff"] = self.diff_fields(task["diff"]) if isinstance(task.get("diff"), dict) else None
        out["output_tail"] = self.output(task.get("output_tail") or "", limit=output_limit, running=running)
        done = {aid: {**self.walk({k: v for k, v in a.items() if k != "result"}),
                      **({"result": self.result(a.get("preview"), a["result"])} if "result" in a else {})}
                for aid, a in reversed(list((task.get("actions") or {}).items()))}
        out["actions"] = dict(reversed(list(done.items())))
        out["filtered"] = filtered(out)
        return out

    def events(self, events: list[dict], actions: dict) -> list[dict]:
        """Ereignisse für Panel und Geräte, eins zu eins: seq, ts, type und Reihenfolge bleiben, gefiltert wird nur
        data. Der Zustand eines Checkpoints (die ganze Aufgabe) und einzelne Ausgabestücke sind zurückgehalten, beides
        steht gefiltert in der Aufgabe."""
        calls = {e["data"].get("id"): e["data"].get("preview") or "" for e in events if e["type"] == "action.started"}
        out = []
        for e in reversed(events):       # die neuesten zuerst, falls die Zeit nicht reicht
            t, d = e["type"], e["data"]
            if t == "diff":
                d = self.diff_fields(d)
            elif t == "output":
                d = {"text": withheld(f"{len(str(d.get('text') or ''))} characters, see output")}
            elif t == "checkpoint":
                d = {**self.walk({k: v for k, v in d.items() if k != "state"}), "state": withheld("task state")}
            elif t == "action.finished" and d.get("preview"):
                args = calls.get(d.get("id"), (actions.get(d.get("id")) or {}).get("preview"))
                d = {**self.walk({k: v for k, v in d.items() if k != "preview"}), "preview": self.result(args, d["preview"])}
            elif t == "approval.pending":
                d = self.approval(d)
            else:
                d = self.command(self.walk(d))
            out.append({**e, "data": d})
        out.reverse()
        return out


class Factory:
    """Je Anfrage ein Filter mit frischer Zeitgrenze und frisch gelesenen geheimen Werten. Schon geschwärzte Texte
    werden weiterverwendet, solange Werte und Muster gleich sind (die Seite fragt alle paar Sekunden)."""

    def __init__(self, known: Callable[[], list[str]] = list, patterns: Callable[[], list[re.Pattern[str]]] = list):
        self.known, self.patterns = known, patterns
        self.last: cv.Redactor | None = None

    def __call__(self) -> Filter:
        red, old = cv.Redactor(self.known, self.patterns), self.last
        if old is not None and red.ready and old.ready and (red.known, red.patterns) == (old.known, old.patterns) \
                and len(old.cache) <= CACHE_MAX:
            red.cache = old.cache
        self.last = red
        return Filter(red)
