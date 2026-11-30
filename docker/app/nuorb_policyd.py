#!/usr/bin/env python3
"""NuOrb Policy-Dienst (v0.7.8, H3/M2/M3/M4): Sicherheitsentscheidungen für Werkzeugaufrufe von Hermes.

Warum ein eigener Dienst: Bis v0.7.7 lief die Policy als Shell-Hook unter dem Benutzer hermes und schrieb Marken,
Protokoll und Regeln in einen Ordner, der hermes gehörte. Das Sprachmodell hat im erweiterten Modus (oder über einen
Cron-Job) ein Terminal als hermes und konnte so Regeln lockern, Marken löschen und das Protokoll fälschen (H3).
Dieser Dienst läuft als eigener Benutzer (nuorbpol, ohne Capabilities) und ist die einzige Stelle, die Marken und
Protokoll schreibt. hermes erreicht ihn nur über einen Unix-Socket und kann dort genau zwei Dinge tun: einen
Werkzeugaufruf zur Entscheidung vorlegen (pre) und ein Ergebnis melden (post). Beides kann Marken nur hinzufügen,
nie entfernen. Regeln liest der Dienst aus einer Datei, die das Admin-Panel (nuorb) schreibt und hermes nicht ändern
kann; ist sie für hermes schreibbar, gilt sie als manipuliert (sicherer Zustand, siehe rules_state).

Umgebung (alle mit Standardwert):
  NUORB_POLICY_SOCKET   Unix-Socket                      /run/nuorb-policy/policy.sock
  NUORB_POLICY_RULES    Regeldatei (Admin schreibt)      /opt/nuorb-policy/rules.json
                        daneben mode.json {"mode": "narrow"|"extended"} (schreibt nuorb_common.write_policy_mode)
  NUORB_POLICY_STATE    Zustand (nur dieser Dienst)      /opt/nuorb-policy/state   (marks/, log.jsonl)
  NUORB_POLICY_SUBJECT  Benutzer, gegen den geschützt wird  hermes
  NUORB_POLICY_PROTECTED_PORTS  interne Dienste auf Loopback, nie freigebbar  8642,8643,8443,8444,8650,8178
  NUORB_POLICY_GRANT_SOCKET     Socket für Freigaben (nur nuorb)  /run/nuorb-policy-grant/grant.sock
  NUORB_POLICY_GRANTER          Benutzer, der Freigaben erteilen darf  nuorb
  NUORB_POLICY_GRANT_TTL        Gültigkeit einer Freigabe in Sekunden (Standard, höchstens 3600)  600

Protokoll auf dem Socket: eine JSON-Zeile hin, eine JSON-Zeile zurück.
  {"op": "pre"|"post", "payload": <Hook-Payload von Hermes>, "targets": [[host, port], ...]}
  {"op": "ping"}
  Antwort: {"ok": true, "directive": null | {"action": ...}} oder {"ok": false, "error": "..."}

Freigaben (PK7, ab v0.7.8): zweiter Socket NUORB_POLICY_GRANT_SOCKET (Ordner nuorbpol:nuorb 0750, nur das Panel bzw.
die Aufgabenverwaltung als nuorb, geprüft per SO_PEERCRED). Eine Freigabe gilt genau einmal, läuft ab und ist an
Sitzung, Werkzeug und den Hash der normalisierten Argumente gebunden; Aufgabe, Erteiler (Gerät/Admin) und
Erzeugungszeit werden mitgespeichert und protokolliert. Beschreibung der Anfragen: Abschnitt „Freigaben“ unten.

Die Entscheidungslogik (decide, rules_state, home_targets, ...) besteht aus reinen Funktionen ohne Socket und
ohne Dateizugriff und ist so direkt testbar (tests/test_policyd.py).

Aufruf:  nuorb_policyd.py serve        (als nuorbpol, vor dem Hermes-Gateway starten)
         nuorb_policyd.py clear-marks  (Admin-Aktion, als nuorbpol oder root, nie über den Socket)
"""
from __future__ import annotations

import contextlib
import fnmatch
import functools
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import socket
import stat
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

SOCKET_PATH = Path(os.environ.get("NUORB_POLICY_SOCKET", "/run/nuorb-policy/policy.sock"))
RULES_FILE = Path(os.environ.get("NUORB_POLICY_RULES", "/opt/nuorb-policy/rules.json"))
MODE_FILE = RULES_FILE.with_name("mode.json")
STATE = Path(os.environ.get("NUORB_POLICY_STATE", "/opt/nuorb-policy/state"))
MARKS = STATE / "marks"
LOG_FILE = STATE / "log.jsonl"
SUBJECT_USER = os.environ.get("NUORB_POLICY_SUBJECT", "hermes")
# Interne Dienste auf Loopback (Hermes-API mit Freigabe-Endpunkt, Coding-Gateway 8643, Oberfläche, Admin, LLM-Proxy,
# STT-Router 8178): Standardports plus die Ports aus der Container-Umgebung (der Testcontainer nutzt 19642/19443/19444).
# Review Gate D G8: 8643 und 8178 fehlten, eine eingetragene 127.0.0.1:8643 hätte das Coding-Gateway freigegeben.
PROTECTED_PORTS = frozenset(int(p) for p in ",".join([
    os.environ.get("NUORB_POLICY_PROTECTED_PORTS", "8642,8643,8443,8444,8650,8178"),
    *(os.environ.get(k, "") for k in ("HERMES_API_PORT", "UI_PORT", "ADMIN_PORT", "LLMPROXY_PORT", "STT_ROUTER_PORT"))]).split(",")
    if p.strip().isdigit())
# 8650 = LLM-Proxy (nuorb_llmproxy.py): Das Coding-Gateway spricht ihn selbst an (eigene Modellverbindung, kein
# Werkzeugaufruf, läuft also nicht durch diese Prüfung). Werkzeuge dürfen ihn nie ansprechen, auch nicht im Coding:
# terminal läuft dort per ssh in der Sandbox und hat auf 127.0.0.1 ohnehin nur deren eigene Loopback.

GRANT_SOCKET_PATH = Path(os.environ.get("NUORB_POLICY_GRANT_SOCKET", "/run/nuorb-policy-grant/grant.sock"))
# PK2: Hook-Socket des Coding-Gateways (Ordner nuorbpol:hermescode 0750, legt nuorb_coding.policy_run_dir an).
# Der Modus „coding“ hängt NUR an der uid des Aufrufers (SO_PEERCRED), nie an diesem Socket oder an der Payload.
CODING_SOCKET_PATH = Path(os.environ.get("NUORB_POLICY_CODING_SOCKET", "/run/nuorb-policy-coding/policy.sock"))
CODING_USER = os.environ.get("NUORB_POLICY_CODING_USER", "hermescode")
GRANTER_USER = os.environ.get("NUORB_POLICY_GRANTER", "nuorb")

PROTOCOL = 1
MARK_TTL = 24 * 3600
LOG_MAX = 5 * 1024 * 1024
MAX_REQUEST = 1024 * 1024        # größere Payloads: abgelehnt (pre blockiert dann)
MAX_SCAN = 256 * 1024            # so viel Argumenttext wird nach Heimnetz-Zielen durchsucht
LEVELS = ("allow", "confirm", "confirm_after_outside", "deny")
RULE_FIELDS = {"match", "level", "timeout", "outside", "note", "budget"}

# ------------------------------------------------------------------ Werkzeuge (Namen in Hermes v0.23.4, toolsets.py:11-36)
# Default-deny: Was hier nicht als lesend steht, gilt als Werkzeug mit Wirkung (auch unbekannte Plugin-Werkzeuge).
READ_TOOLS = frozenset({
    "web_search", "web_extract", "vision_analyze", "video_analyze", "x_search", "skills_list", "skill_view",
    "todo_list", "session_search", "read_file", "search_files", "clarify", "kanban_show", "kanban_list",
    # Tool-Search-Brücke: tool_call wird von Hermes ausgepackt und das echte Werkzeug läuft erneut durch die Hooks
    # (H:model_tools.py:938-962), tool_search/tool_describe lesen nur den Katalog.
    "tool_search", "tool_describe", "tool_call",
})
# Werkzeuge ohne fremden Inhalt im Ergebnis (markieren nicht). Alles andere markiert die Sitzung (Default-deny).
NON_SOURCE = frozenset({
    "skills_list", "todo_list", "clarify", "tool_search", "tool_describe", "tool_call", "kanban_show", "kanban_list",
    "memory", "write_file", "patch", "skill_manage", "image_generate", "text_to_speech", "todo",
})
# M30-01: Ausgaben von Shell und Python (terminal, process_manage, execute_code) sind unklarer Herkunft und zählen
# als fremd: „cat datei“, „curl …“, ein Build-Log oder eine Prozessausgabe bringen beliebigen Text in die Unterhaltung,
# genau wie read_file. Bis v0.7.8 standen sie in NON_SOURCE (Restrisiko). Es gibt sie nur im erweiterten Modus.
# Wirkung auf den Nutzerfluss im erweiterten Modus: der erste Shell-Befehl einer Unterhaltung läuft ohne Karte und
# markiert sie (vor der Ausführung, M2). Danach braucht jedes Werkzeug mit Wirkung und Standardstufe
# confirm_after_outside eine Bestätigung, auch der nächste Shell-Befehl. Wer das für die Shell nicht will, legt im
# Panel eine Regel terminal (bzw. process_manage, execute_code) mit level allow an: dann läuft die Shell ohne Karte,
# die Marke bleibt aber, und Senden, Schalten, Speichern usw. fragen weiter nach. Keine bestehende Sperre wird lockerer.
#
# A13-02 (Modus coding): Inhalte des Repos sind immer fremd (README, AGENTS.md, Kommentare, Testausgaben, Diffs
# können Anweisungen tragen). Darum markieren dort alle Werkzeuge, deren Ergebnis Workspace-Inhalt zeigt, auch
# patch und write_file (Hermes gibt geänderte Stellen, Diff bzw. Lint-Ausgabe zurück). Wirkung auf den Nutzerfluss im
# Coding: die Standardstufe der Coding-Werkzeuge bleibt allow (die Wirkung bleibt in der Sandbox, alles andere ist im
# Modus coding gesperrt), es entsteht also ohne Regel keine zusätzliche Karte. Die Marke steht aber ab dem ersten
# Lesen fest: eine Regel confirm_after_outside (z. B. für terminal) greift danach, Protokoll und Panel zeigen die
# Sitzung als „fremder Inhalt gelesen“, und unbeaufsichtigte Läufe bleiben so gesperrt wie bisher.
CODING_SOURCE = frozenset({"terminal", "process_manage", "read_file", "search_files", "patch", "write_file"})
# Eigene MCP-Werkzeuge, die nur lesen und deren Ergebnis keine fremden Anweisungen trägt
OWN_READ_MCP = re.compile(r"^mcp__(smarthome__(geraete|zustand|raeume)|wetter__wetter|nuorb__[a-z_]*(lesen|status|info))$")
# Mitgelieferte Skills von NuOrb: Lesen markiert nicht, Ändern ist gesperrt (sonst könnte das Modell eine
# „vertrauenswürdige“ Anleitung mit fremdem Text überschreiben).
OWN_SKILLS = frozenset({"wetter", "smarthome"})
# Im engen Modus nie, egal was rules.json sagt (zweite Schicht zu agent.disabled_toolsets in config.yaml)
NARROW_FORBIDDEN = frozenset({
    "terminal", "process_manage", "read_file", "write_file", "patch", "search_files", "execute_code",
    "delegate_task", "image_generate", "computer_use", "manage_connections", "video_generate", "text_to_speech",
})
NARROW_FORBIDDEN_PREFIX = ("browser_", "kanban_", "connectors__", "xai_video_")
# Toolsets, die ein Cron-Job im engen Modus nicht verlangen darf (Hermes zieht agent.disabled_toolsets zwar ab,
# H:cron/scheduler.py:419-438, aber der Job soll gar nicht erst so angelegt werden)
NARROW_FORBIDDEN_TOOLSETS = frozenset({
    "terminal", "file", "code_execution", "browser", "delegation", "image_gen", "computer_use", "connections",
    "kanban", "video_gen", "tts", "debugging", "coding", "safe",
})
# Werkzeuge mit eigenem Zeitlimit-Argument, das eine Regel (timeout) nach oben begrenzen kann
TIMEOUT_ARG = {"terminal": ("timeout",), "process_manage": ("timeout",), "execute_code": ("timeout",)}
# Werkzeuge, die Netzwerkziele aus freiem Text ansprechen können (M4). web_* und monitor_url prüft Hermes selbst
# (H:tools/url_safety.py, H:cron/monitor.py:109).
NET_TOOLS = frozenset({"terminal", "process_manage", "execute_code", "browser_exec", "browser_cdp"})
SHELL_TOOLS = frozenset({"terminal", "process_manage"})
# PK2: Modus „coding“ (nur für Aufrufe der uid hermescode). Datei- und Shellwerkzeuge laufen per ssh in der Sandbox
# (H:tools/file_operations.py nutzt dasselbe Backend) und sind Standard „allow“; alles andere ist gesperrt, auch MCP,
# Web/Browser (liefen lokal im NuOrb-Netz), execute_code (RPC zurück ins Gateway), memory, Skills, Cron, Unteragenten.
CODING_TOOLS = frozenset({"terminal", "process_manage", "read_file", "write_file", "patch", "search_files", "todo",
                          "todo_list", "clarify", "tool_search", "tool_describe", "tool_call"})

# Gate E: Unteragenten (delegate_task) im Modus „coding“. Standard gesperrt wie bisher. Frei nur mit einer Regel
# {"match": "delegate_task", "level": "allow"|"confirm", "budget": N} in rules.json (schreibt nur das Panel, nie
# hermes/hermescode: keine Selbstfreigabe). Außerhalb des Coding-Modus lockert so eine Regel nie (effective_rule).
# N = gestartete Unteragenten je Unterhaltung. Hermes vererbt die conversation_id (H:tools/delegate_tool.py:365), darum
# verbrauchen Kinder dasselbe Budget. Dazu kommen feste Grenzen über alle Unterhaltungen. Der Zähler liegt dauerhaft in
# delegations.json (Store.delegations) und übersteht einen Neustart. Ist er nicht sicher lesbar oder schreibbar: Sperre.
# Gebucht wird vor der Ausführung, auch bei einer Karte; eine abgelehnte Karte verbraucht also Budget.
# Ablauf: Das Budget einer Unterhaltung kommt DELEGATE_CONV_TTL nach der letzten Buchung zurück. Vorher zurücksetzen
# kann es nur root: Dienst stoppen, delegations.json beiseitelegen.
# GRENZEN (ehrlich): gezählt werden nur Kinder. Laufzeit, Token und Kosten begrenzt dieser Dienst nicht (coding-sandbox.md,
# Abschnitt 6). Es gilt die Systemzeit: Springt sie vor, laufen die Fristen früher ab. Springt sie nur zurück, bleibt
# alles belegt. Wird während eines Vorsprungs über die Frist hinaus gebucht, sind die alten Einträge endgültig weg, auch
# nach dem Zurückspringen, und die neuen zählen bis zu ihrem späteren Zeitpunkt weiter. Wer Code als hermescode
# ausführt, kann Kennungen fälschen (und so das Coding-Budget aller aufbrauchen), Kinder aber auch ganz ohne diesen Hook
# starten. Dagegen hilft kein Zähler, er begrenzt nur Aufrufe, die hier ankommen. Toolsets erbt ein Kind
# ohne delegation (H:tools/delegate_tool_toolsets.py:76-123). Freigaben: Im Gateway landet eine Rückfrage des Kindes
# als Karte im Lauf der Eltern (H:tools/delegate_tool_config.py:36-37). Die automatische Ablehnung (:38-55) gilt nur
# außerhalb des Gateways.
DELEGATE_BUDGET_MAX = 10
DELEGATE_HOUR_MAX = 20                 # Unteragenten je 60 Minuten, über alle Unterhaltungen
DELEGATE_DAY_MAX = 60                  # ebenso je 24 Stunden
DELEGATE_CONV_TTL = 30 * 86400
DELEGATE_LOG_MAX = DELEGATE_DAY_MAX    # Buchungen im Tagesfenster: jede hat mindestens ein Kind
DELEGATE_CONV_MAX = 8192               # Kennungen; höchstens 60 Buchungen am Tag x 30 Tage x 4 Kennungen = 7200
DELEGATE_FILE = "delegations.json"
DELEGATE_FILE_MAX = 2 << 20
DELEGATE_FIELDS = frozenset({"action", "goal", "context", "tasks", "subagent_id", "message"})
DELEGATE_TASK_FIELDS = frozenset({"goal", "context"})


class CounterError(Exception):
    """Der Zähler der Unteragenten ist nicht sicher nutzbar: delegate_task wird gesperrt."""


def _delegate_text(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


def delegate_spawns(args: dict) -> int | None:
    """Wie viele Unteragenten startet dieser Aufruf? None = nicht erlaubte Form (sperren).

    Erlaubt sind nur Formen, die Hermes sicher genauso zählt (H:tools/delegate_tool_tasks.py:21-34, 65-107). Hermes
    liest zum Beispiel tasks auch als JSON-Text und zieht es goal vor (Review E1). Darum gilt ohne Umdeutung:
      - spawn (oder kein action): entweder goal (Text) mit optionalem context, oder tasks als nicht leere Liste von
        Objekten mit goal und optionalem context. Nie beides, auch nicht goal mit leerer Liste.
      - list ohne weitere Felder, stop nur mit subagent_id: starten nichts.
    Alles andere ist gesperrt: jede andere Schreibweise von action, steer und continue (continue baut ein Kind mit
    eigenen gespeicherten Werkzeugen neu auf), images (das Gateway läse Dateien und Adressen selbst, außerhalb der
    Sandbox, Review E2), output_schema (ein Schema aus Modelltext ginge an den Schemaprüfer im Gateway) und jedes
    unbekannte Feld. None zählt bei bekannten Feldern wie „fehlt“, so liest es auch Hermes."""
    if not set(args) <= DELEGATE_FIELDS:
        return None
    a = {k: v for k, v in args.items() if v is not None}
    action = a.pop("action", "spawn")
    if not isinstance(action, str):
        return None
    if action == "list":
        return None if a else 0
    if action == "stop":
        return 0 if set(a) == {"subagent_id"} and _delegate_text(a["subagent_id"]) else None
    if action != "spawn":
        return None
    if set(a) == {"tasks"}:
        tasks = a["tasks"]
        if not isinstance(tasks, list) or not tasks:
            return None
        ok = all(isinstance(t, dict) and set(t) <= DELEGATE_TASK_FIELDS and _delegate_text(t.get("goal"))
                 and isinstance(t.get("context"), (str, type(None))) for t in tasks)
        return len(tasks) if ok else None
    if set(a) <= {"goal", "context"} and _delegate_text(a.get("goal")) and isinstance(a.get("context", ""), str):
        return 1
    return None


def coding_delegate_refusal(rule: dict | None, args: dict,
                            read_state: Callable[[], dict] | None) -> tuple[str, str] | None:
    """(Meldung, Grund fürs Protokoll), warum delegate_task im Modus coding nicht laufen darf. None: Regeln wie sonst.
    read_state liefert {"used", "hour", "day"} aus Store.delegations oder {"error": Grund}. Fehlt es, wird gesperrt.
    Aufgerufen wird es erst, wenn Regel und Form stimmen und der Aufruf wirklich ein Kind startet: Der Zähler liegt in
    einer Datei und wird unter der gemeinsamen Sperre gelesen, die auch die Sprache braucht (Nachreview N7)."""
    budget = rule.get("budget") if rule and rule.get("match") == "delegate_task" else None
    if not isinstance(budget, int) or isinstance(budget, bool) or budget < 1:
        return ("delegate_task is not enabled for NuOrb coding (the admin sets a subagent budget in the tool rules).",
                "no budget")
    n = delegate_spawns(args)
    if n is None:
        return ("delegate_task: this form is not allowed here. Use either goal (with optional context) or tasks as a list "
                "of objects with goal and optional context, and no other fields.", "invalid form")
    if n == 0:
        return None
    state = read_state() if read_state else None
    if not state or state.get("error"):
        return ("NuOrb cannot count subagents safely right now, so delegate_task was blocked. Nothing was run.",
                f"counter not available ({(state or {}).get('error') or 'no state'})")
    for key, limit, what in (("used", budget, "for this coding task"), ("hour", DELEGATE_HOUR_MAX, "per hour"),
                             ("day", DELEGATE_DAY_MAX, "per day")):
        if state[key] + n > limit:
            return (f"NuOrb's subagent budget {what} is used up ({state[key]} of {limit}, this call asks for {n} more).",
                    f"{key} {state[key]} of {limit}, asks for {n}")
    return None


SECRET_KEY = re.compile(r"(token|key|pass|secret|auth|cookie)", re.I)
SECRET_VAL = re.compile(r"(sk-[A-Za-z0-9_-]{8,}|Bearer\s+\S+|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_.-]+)")
ARG_KEY_RE = re.compile(r"[A-Za-z0-9_.-]{1,40}")   # Argumentnamen im Protokoll; alles andere als „?“


def is_mcp(tool: str) -> bool:
    return tool.startswith("mcp__")


def is_effect(tool: str) -> bool:
    """Default-deny: alles mit Wirkung, was nicht ausdrücklich als lesend bekannt ist."""
    if is_mcp(tool):
        return not OWN_READ_MCP.match(tool)
    return tool not in READ_TOOLS


def skill_names(args: dict) -> set[str]:
    """Namen der Skills, die skill_manage anfasst (operations[*].name, alte flache Form name)."""
    names = set()
    ops = args.get("operations")
    for op in ops if isinstance(ops, list) else []:
        if isinstance(op, dict) and isinstance(op.get("name"), str):
            names.add(op["name"].strip().lower())
    if isinstance(args.get("name"), str):
        names.add(args["name"].strip().lower())
    return names


def is_source(tool: str, args: dict, mode: str | None = None) -> bool:
    """Kann das Ergebnis fremden Text enthalten? Default-deny: unbekannte Werkzeuge ja. mode „coding“: zusätzlich
    alle Werkzeuge, die Workspace-Inhalt zeigen (CODING_SOURCE, Repo-Inhalte sind immer fremd)."""
    if mode == "coding" and tool in CODING_SOURCE:
        return True
    if tool == "skill_view":
        return str(args.get("name") or "").strip().lower() not in OWN_SKILLS
    if tool == "cronjob_manage":   # „run“ und „list“ bringen Ausgaben früherer Läufe in die Unterhaltung
        return str(args.get("action") or "").lower() in ("run", "list", "")
    if is_mcp(tool):
        return not OWN_READ_MCP.match(tool) and not re.match(r"^mcp__(smarthome_schalten|nuorb)__", tool)
    return tool not in NON_SOURCE


def narrow_forbidden(tool: str) -> bool:
    return tool in NARROW_FORBIDDEN or tool.startswith(NARROW_FORBIDDEN_PREFIX)


def cron_risk(args: dict) -> tuple[list[str], list[str]]:
    """Felder von cronjob_manage, mit denen ein Job Code ohne Modell und ohne Hooks ausführt (script, no_agent,
    Monitor-Skript, H:cron/scheduler.py:1464 _run_no_agent_job, H:cron/job_args.py:416-440) oder an einem
    Arbeitsordner Kontextdateien lädt (workdir), und verlangte Toolsets, die der enge Modus nicht kennt
    (H:tools/cronjob_tools.py:1192-1221). Rückgabe: (riskante Felder, riskante Toolsets)."""
    action = str(args.get("action") or "").lower()
    if action not in ("create", "update"):
        return [], []
    risky = []
    for key in ("script", "monitor_script", "workdir"):
        v = args.get(key)
        if isinstance(v, str) and v.strip():
            risky.append(key)
    mon = args.get("monitor")
    if isinstance(mon, str) and mon.strip() and not re.match(r"^https?://", mon.strip(), re.I):
        risky.append("monitor (script)")
    if args.get("no_agent"):
        risky.append("no_agent")
    wanted = args.get("enabled_toolsets")
    toolsets = [str(t) for t in wanted if str(t) in NARROW_FORBIDDEN_TOOLSETS or str(t).startswith("hermes")] if (
        isinstance(wanted, list)) else []
    return risky, toolsets


# ------------------------------------------------------------------ Regeln (M3)
def parse_rules(raw) -> tuple[list[dict], list[str]]:
    """Gültige Regeln aus dem JSON-Inhalt von rules.json und eine Liste der Fehler (für Protokoll und Admin-Panel)."""
    items = raw.get("rules") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return [], ['no list "rules"']
    rules, errors = [], []
    for i, r in enumerate(items):
        err = rule_error(i, r)
        if err:
            errors.append(err)
        else:
            rules.append(r)
    return rules, errors


def rule_error(i: int, r) -> str | None:
    if not isinstance(r, dict) or not isinstance(r.get("match"), str) or not r["match"].strip():
        return f"rule {i + 1}: needs \"match\" (tool name or pattern)"
    if r.get("level") not in LEVELS:
        return f"rule {i + 1} ({r['match']}): level must be one of {', '.join(LEVELS)}"
    t = r.get("timeout")
    if t is not None and not (isinstance(t, int) and not isinstance(t, bool) and 1 <= t <= 3600):
        return f"rule {i + 1} ({r['match']}): timeout must be 1 to 3600 seconds"
    if "outside" in r and not isinstance(r["outside"], bool):
        return f"rule {i + 1} ({r['match']}): outside must be true or false"
    b = r.get("budget")
    if b is not None and not (isinstance(b, int) and not isinstance(b, bool) and 1 <= b <= DELEGATE_BUDGET_MAX
                              and r["match"] == "delegate_task"):
        return f"rule {i + 1} ({r['match']}): budget only for match delegate_task, 1 to {DELEGATE_BUDGET_MAX} subagents"
    unknown = set(r) - RULE_FIELDS
    if unknown:
        return f"rule {i + 1} ({r['match']}): unknown fields {', '.join(sorted(unknown))}"
    return None


def rules_state(text: str | None, problem: str | None = None) -> dict:
    """Wirksame Regeln aus dem Inhalt von rules.json (None = Datei fehlt) und Zustand. Reine Funktion.

    Sicherer Zustand (M3), nie „allow“ für Werkzeuge mit Wirkung durch einen Fehler:
      - Datei fehlt: eingebaute Standards (Wirkung: confirm_after_outside, lesen: allow). status "missing".
      - Datei unlesbar, kein JSON, falsche Form oder für hermes schreibbar (problem): keine Regeln und degraded,
        d. h. jedes Werkzeug mit Wirkung braucht mindestens eine Bestätigung (unbeaufsichtigt: Ablehnung).
      - Einzelne ungültige Regel mit lesbarem "match": bleibt an ihrer Stelle als deny für dieses Muster (die
        Absicht ist unbekannt, deny ist sicher und im Protokoll sichtbar). Ohne lesbares "match": degraded.
    """
    if problem:
        return {"rules": [], "status": "broken", "degraded": True, "problem": problem}
    if text is None:
        return {"rules": [], "status": "missing", "degraded": False, "problem": None}
    try:
        raw = json.loads(text)
    except (ValueError, RecursionError) as exc:   # RecursionError: zu tief verschachtelt, kein ValueError
        return {"rules": [], "status": "broken", "degraded": True, "problem": f"rules.json is not valid JSON ({getattr(exc, 'msg', exc)})"}
    items = raw.get("rules") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return {"rules": [], "status": "broken", "degraded": True, "problem": 'rules.json has no list "rules"'}
    rules, errors, degraded = [], [], False
    for i, r in enumerate(items):
        err = rule_error(i, r)
        if not err:
            rules.append(r)
            continue
        errors.append(err)
        if isinstance(r, dict) and isinstance(r.get("match"), str) and r["match"].strip():
            rules.append({"match": r["match"], "level": "deny", "invalid": True})
        else:
            degraded = True
    if errors:
        return {"rules": rules, "status": "partial", "degraded": degraded,
                "problem": "; ".join(errors) + " (invalid rules act as deny for their pattern)"}
    return {"rules": rules, "status": "ok", "degraded": False, "problem": None}


def rule_for(tool: str, rules: list[dict]) -> dict | None:
    return next((r for r in rules if fnmatch.fnmatchcase(tool, r["match"])), None)


def default_level(tool: str) -> str:
    return "confirm_after_outside" if is_effect(tool) else "allow"


STRICTNESS = {"allow": 0, "confirm_after_outside": 1, "confirm": 2, "deny": 3}


def effective_rule(tool: str, rules: list[dict], coding: bool) -> dict | None:
    """Wirksame Regel. Eine Regel mit budget ist für den Coding-Modus gedacht und lockert sonst nie (Review E3): Dort
    gilt die strengere Stufe aus ihr und dem, was ohne sie gälte (nächste Regel oder Standard). Sie nur zu
    überspringen, machte aus deny oder confirm eine schwächere Stufe."""
    rule = rule_for(tool, rules)
    if coding or not rule or "budget" not in rule:
        return rule
    rest = rule_for(tool, [r for r in rules if "budget" not in r])
    base: dict[str, Any] = rest or {"match": rule["match"], "level": default_level(tool)}
    out = {**base, "level": max(str(base["level"]), str(rule["level"]), key=STRICTNESS.__getitem__)}
    if rule.get("outside") is True:
        out["outside"] = True
    return out


# ------------------------------------------------------------------ Heimnetz-Ziele (M4)
# EHRLICH: Das ist nur eine Zusatzschicht. Aus Text lässt sich nicht sicher ableiten, welches Ziel ein Programm am
# Ende anspricht (zusammengesetzte Strings, Umgebungsvariablen, Dateien, DNS-Rebinding, Weiterleitungen, eigene
# Resolver). Die eigentliche Grenze sind das Container-Netz und der Egress-Proxy der Coding-Sandbox. Diese Prüfung
# fängt die naheliegenden Formen ab, auch die, die eine einfache Textsuche übersieht: 127.1, 0x7f000001,
# 2130706433, 0177.0.0.1, [::1], ::ffff:127.0.0.1, fe80::1%eth0, fd00::/8, 169.254.169.254, localhost, *.local.
DEFAULT_PORT = {"http": 80, "https": 443, "ws": 80, "wss": 443, "ftp": 21, "ssh": 22, "redis": 6379, "mqtt": 1883}
URL_RE = re.compile(r"\b([a-z][a-z0-9+.\-]{0,15})://(?:[^\s/@'\"<>]*@)?(\[[^\]\s/]+\]|[^\s/:?#'\"<>\\\]\[]+)(?::(\d{1,5}))?", re.I)
TOKEN_SPLIT = re.compile(r"[\s'\"`<>(){},;|&=!*^$\\\[\]@/+?#~]+")
LOCAL_NAMES = frozenset({"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback", "fritz.box",
                         "metadata", "metadata.google.internal", "host.docker.internal", "gateway.docker.internal",
                         "instance-data", "instance-data.ec2.internal"})
LOCAL_SUFFIXES = (".localhost", ".local", ".lan", ".home", ".internal", ".localdomain", ".home.arpa", ".fritz.box",
                  ".intranet", ".private", ".corp")
NAT64 = ipaddress.ip_network("64:ff9b::/96")


def parse_ipv4_loose(text: str) -> ipaddress.IPv4Address | None:
    """IPv4 wie inet_aton(3) sie liest (curl, ping, Python-Sockets): 1 bis 4 Teile, dezimal, 0x-hex oder 0-oktal,
    der letzte Teil füllt die restlichen Bytes. 127.1 = 127.0.0.1, 2130706433 = 127.0.0.1, 0x7f.1 = 127.0.0.1."""
    parts = text.split(".")
    if not 1 <= len(parts) <= 4 or any(not p for p in parts):
        return None
    vals = []
    for p in parts:
        low = p.lower()
        if low.startswith("0x"):
            digits = low[2:]
            if not digits or any(c not in "0123456789abcdef" for c in digits):
                return None
            vals.append(int(digits, 16))
        elif len(p) > 1 and p.startswith("0"):
            if any(c not in "01234567" for c in p):
                return None
            vals.append(int(p, 8))
        elif p.isdigit() and p.isascii():
            vals.append(int(p))
        else:
            return None
    head, last = vals[:-1], vals[-1]
    if any(v > 255 for v in head) or last >= 256 ** (4 - len(head)):
        return None
    n = last
    for i, v in enumerate(head):
        n |= v << (24 - 8 * i)
    return ipaddress.IPv4Address(n)


def parse_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    h = host.strip().strip("[]").split("%", 1)[0]
    if not h:
        return None
    try:
        return ipaddress.ip_address(h)
    except ValueError:
        pass
    return parse_ipv4_loose(h) if ":" not in h else None


def embedded_v4(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """IPv4 in IPv6: ::ffff:a.b.c.d, ::a.b.c.d (veraltet), 64:ff9b::a.b.c.d (NAT64), 2002:aabb:ccdd:: (6to4)."""
    if ip.ipv4_mapped:
        return ip.ipv4_mapped
    if ip.sixtofour:
        return ip.sixtofour
    if ip in NAT64:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    if int(ip) >> 32 == 0 and int(ip) > 1:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return None


def internal_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Heimnetz, Container selbst, Link-local (auch Cloud-Metadaten 169.254.169.254), ULA, CGNAT, reserviert."""
    if isinstance(ip, ipaddress.IPv6Address):
        v4 = embedded_v4(ip)
        if v4 is not None and internal_ip(v4):
            return True
        if ip.is_site_local:
            return True
    return (not ip.is_global) or ip.is_multicast


def loopbackish(ip) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        v4 = embedded_v4(ip)
        if v4 is not None:
            ip = v4
    return ip.is_loopback or ip.is_unspecified


def norm_host(host: str) -> str:
    """Gleiche Schreibweise für Vergleiche: IPs kanonisch (IPv4 in IPv6 als IPv4), Namen klein ohne Punkt am Ende."""
    ip = parse_ip(host)
    if ip is None:
        return host.strip("[]").lower().rstrip(".")
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return str(ip)


def local_name(host: str) -> bool:
    h = host.lower().rstrip(".")
    return h in LOCAL_NAMES or h.endswith(LOCAL_SUFFIXES)


def url_targets(text: str) -> set[tuple[str, int]]:
    """(host, port) jeder URL im Text, Port aus dem Schema, wenn keiner dasteht."""
    out = set()
    for scheme, host, port in URL_RE.findall(text):
        p = int(port) if port else DEFAULT_PORT.get(scheme.lower(), 0)
        out.add((host, p if p <= 65535 else 0))
    return out


def _bare_candidate(token: str, shell: bool) -> tuple[str, int] | None:
    """Ein Wort aus freiem Text als mögliches Ziel (host, port), mit Regeln gegen Fehlalarme in Code:
    x[::2], 0.5, 0x10, sleep 10 sind keine Adressen; 127.0.0.1, 127.1, 0x7f000001, ::1 in der Shell schon."""
    token = token.rstrip(".")
    if not token or len(token) > 64:
        return None
    port = 0
    host = token
    if token.count(":") == 1:
        host, _, p = token.partition(":")
        if not p.isdigit() or int(p) > 65535:
            return None
        port = int(p)
    if ":" in host:   # IPv6 ohne Klammern
        try:
            ip6 = ipaddress.IPv6Address(host.split("%", 1)[0])
        except ValueError:
            return None
        groups = [g for g in host.split("%", 1)[0].split(":") if g]
        if shell or len(groups) >= 3 or "." in host or ip6.ipv4_mapped:
            return host, 0
        return None
    if local_name(host):
        return host, port
    ip = parse_ipv4_loose(host)
    if ip is None:
        return None
    parts = host.split(".")
    radix = any(p.lower().startswith("0x") or (len(p) > 1 and p.startswith("0")) for p in parts)
    if len(parts) == 4:
        return host, port
    if len(parts) == 1:
        return (host, port) if int(ip) >= 1 << 24 else None   # 2130706433, 0x7f000001, nicht aber 0x10 oder 60
    if radix or parts[0] == "127":   # 0x7f.1, 0177.1, 127.1
        return host, port
    return None


def text_targets(text: str, shell: bool = False) -> set[tuple[str, int, bool]]:
    """Alle möglichen Ziele: (host, port, aus_url). URL-Hosts werden auch per DNS geprüft, freie Wörter nicht."""
    text = text[:MAX_SCAN]
    found = {(h, p, True) for h, p in url_targets(text)}
    rest = URL_RE.sub(" ", text)
    for m in re.finditer(r"\[([0-9A-Fa-f:.%a-zA-Z]+)\](?::(\d{1,5}))?", rest):   # [::1]:8642 außerhalb von URLs
        port = int(m.group(2) or 0)
        c = _bare_candidate(m.group(1), shell or bool(port))   # in Code ist a[::2] keine Adresse
        if c:
            found.add((c[0], port, False))
    for tok in TOKEN_SPLIT.split(rest):
        c = _bare_candidate(tok, shell)
        if c:
            found.add((c[0], c[1], False))
    return found


class DnsTimeout(Exception):
    """Auflösung zu langsam oder zu viele parallele Auflösungen. Absichtlich kein OSError: lru_cache merkt sich
    Ausnahmen nicht, und handle() beantwortet das mit ok=false (fail closed)."""


DNS_TIMEOUT = 2.0                 # Sekunden je Name
DNS_BUDGET = 5.0                  # Sekunden für alle Namen einer Anfrage (der Client wartet höchstens 6 s)
MAX_DNS_NAMES = 16                # mehr verschiedene URL-Namen je Anfrage: fail closed
_dns_slots = threading.BoundedSemaphore(8)   # gleichzeitig hängende Auflösungen (ein Thread je Auflösung)
MAX_CONNECTIONS = 32              # gleichzeitige Verbindungen, darüber: ok=false statt neuer Thread


def _getaddrinfo(host: str, timeout: float):
    """getaddrinfo mit Zeitlimit: in einem Hilfsthread, damit ein hängender Resolver niemanden blockiert."""
    if not _dns_slots.acquire(blocking=False):
        raise DnsTimeout("too many lookups")
    box: list = []

    def work():
        try:
            box.append(socket.getaddrinfo(host, None, type=socket.SOCK_STREAM))
        except Exception:   # OSError, UnicodeError: Name gilt als nicht auflösbar
            box.append([])
        finally:
            _dns_slots.release()

    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(timeout)
    if not box:
        raise DnsTimeout(host)
    return box[0]


@functools.lru_cache(maxsize=128)
def resolve(host: str) -> tuple:
    ip = parse_ip(host)
    if ip is not None:
        return (ip,)
    infos = _getaddrinfo(host, DNS_TIMEOUT)
    out = []
    for info in infos:
        try:
            out.append(ipaddress.ip_address(str(info[4][0]).split("%")[0]))
        except ValueError:
            continue
    return tuple(out)


def home_targets(text: str, allowed: set[tuple[str, int]], shell: bool = False, resolver=resolve) -> list[str]:
    """Ziele im Heimnetz (oder im Container selbst), die nicht in der Konfiguration stehen. Reine Funktion bis auf
    den Resolver (Tests geben einen eigenen). allowed: (host, port) aus config.yaml und smarthome.env.
    Verglichen wird Host UND Port: eine eingetragene 127.0.0.1-Adresse gibt nicht den ganzen Container frei.
    Interne Dienste (Hermes-API, Oberfläche, Admin) auf Loopback sind nie freigebbar."""
    allow = {(norm_host(h), int(p)) for h, p in allowed}
    allow_hosts = {h for h, _ in allow}
    found = []
    for host, port, from_url in sorted(text_targets(text, shell)):
        nh = norm_host(host)
        by_name = local_name(nh)
        ips = resolver(nh) if (from_url or parse_ip(nh) is not None) else ()
        if not by_name and not any(internal_ip(ip) for ip in ips):
            continue
        v4s = [(embedded_v4(ip) if isinstance(ip, ipaddress.IPv6Address) else ip) or ip for ip in ips]
        loop = nh in ("localhost", "ip6-localhost", "ip6-loopback") or nh.endswith(".localhost") or any(
            loopbackish(ip) for ip in ips)
        metadata = any(str(ip) == "169.254.169.254" for ip in v4s)
        never = metadata or (loop and port in PROTECTED_PORTS)
        configured = (nh, port) in allow or (port == 0 and nh in allow_hosts and not loop)
        if configured and not never:
            continue
        found.append(f"{host}:{port}" if port else host)
    return found


def strings_of(value, limit: int = MAX_SCAN) -> str:
    """Alle Texte aus den Argumenten (verschachtelt), ohne JSON-Maskierung, auf limit gekürzt."""
    out: list[str] = []
    size = 0

    def walk(v):
        nonlocal size
        if size > limit:
            return
        if isinstance(v, str):
            out.append(v)
            size += len(v)
        elif isinstance(v, dict):
            for k, x in v.items():
                walk(str(k))
                walk(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            out.append(str(v))
    walk(value)
    return "\n".join(out)[:limit]


# ------------------------------------------------------------------ Entscheidung (reine Funktion)
def session_keys(payload: dict) -> list[str]:
    """Kennungen, unter denen eine Marke gilt: die Sitzung und die Unterhaltung. Hermes gibt Unteragenten
    (delegate_task) und Review-Forks die conversation_id der Elternsitzung (H:agent/prompt_cache_scope.py:43-50,
    H:tools/delegate_tool.py:365, H:agent/inline_tool_executors.py:23-32); so erbt das Kind die Marke der Eltern
    und umgekehrt markiert ein Kind, das fremden Inhalt liest, die Eltern."""
    extra = _v if isinstance(_v := payload.get("extra"), dict) else {}
    keys = []
    for v in (payload.get("session_id"), extra.get("conversation_id"), extra.get("parent_session_id"),
              payload.get("parent_session_id")):
        if isinstance(v, str) and v.strip() and v.strip() not in keys:
            keys.append(v.strip())
    return keys


def unattended(payload: dict) -> str | None:
    """Läuft dieser Aufruf ohne Menschen, der eine Karte beantworten könnte? Grund oder None.

    Hermes gibt der Hook-Payload keine Plattform mit (H:agent/shell_hooks.py:85-106: tool_name, tool_input,
    session_id, cwd, profile, extra). Sicher erkennbar sind nur:
      - leere session_id (kein Sitzungskontext),
      - session_id „cron_<job>_<zeit>“ (H:cron/scheduler.py:2533-2534),
      - extra.kanban_task_id (Kanban-Worker, H:agent/shell_hooks.py:96-98).
    Über die Sitzungsverwaltung gestartete Cron-Läufe tragen eine „local-<sha256>“-Kennung wie andere lokale
    Sitzungen (H:gateway/session_cron.py:124, H:persistence/authority/bindings.py:46-49) und sind hier nicht
    unterscheidbar. Für sie greift Hermes' eigene Schranke: eine approve-Anweisung führt in Cron zu
    approvals.cron_mode (H:tools/approval.py:1237-1254, H:tools/approval_context.py:180-182,369-381), und
    hermes_guard.py verlangt dort deny."""
    sid = payload.get("session_id")
    extra = _v if isinstance(_v := payload.get("extra"), dict) else {}
    if not isinstance(sid, str) or not sid.strip():
        return "no session"
    if sid.startswith("cron_"):
        return "cron run"
    if isinstance(extra.get("kanban_task_id"), str) and extra["kanban_task_id"].strip():
        return "kanban worker"
    return None


# ------------------------------------------------------------------ Grenzen je Sitzung (vorläufig, v0.7.8)
# session_search liest alle Verläufe des Profils und kennt keine Besitzer. Bis es eine Suche nach Besitzer gibt, darf
# nur der Panel-Chat suchen. Das Kennzeichen p vergibt die Oberfläche (nuorb-ui/server.py, SESSION_RE, _mark) nur an den
# Besitzer panel. Schickt ein anderer Client eine bekannte p-ID, bekommt er eine neue u-Sitzung.
# GRENZE: Dieser Dienst kann den HMAC nicht prüfen und bekommt den Schlüssel nicht. Das Kennzeichen hilft gegen Geräte
# und anonyme Clients, nicht gegen einen Prozess, der als hermes läuft und Hook-Meldungen fälscht.
# Folgesitzungen nach einer Verdichtung ohne genau dieses Format bleiben gesperrt.
PANEL_SESSION = re.compile(r"nuorb-ui-p-[0-9a-f]{32}-[0-9a-f]{64}")
# Panel und Aufgaben (auch abgezweigte): Was hier ins Gedächtnis, in Skills oder Namen geht, steht danach im
# Systemprompt aller Geräte. Gesperrt statt mit Karte, denn keine Karte zeigt vor dem Klick sicher den ganzen Inhalt. Die
# Hintergrund-Prüfung trägt dieselbe session_id wie der Chat (H:agent/background_review.py:1115-1117), die Sperre gilt
# auch für sie. task_id ist die Sitzung, mit der der Zug begann, auch wenn eine Verdichtung die session_id wechselt
# (H:gateway/run_turn_runner.py:1091, H:gateway/platforms/api_server.py:3712, H:gateway/platforms/api_server_runs.py:949).
PRIVATE_SESSIONS = ("nuorb-ui-p-", "nuorb-task-", "nuorb-fork-")
SHARED_WRITES = frozenset({"memory", "skill_manage", "mcp__nuorb__name_setzen", "mcp__nuorb__nutzername_setzen"})
# Geplante Aufträge laufen später in einer eigenen Sitzung („local-…“, task_id „cron:…“). Dort ist die Herkunft nicht
# mehr erkennbar, und memory bleibt frei, denn Aufträge von Geräten brauchen es. Darum lassen sich Aufträge aus Panel
# und Aufgaben nicht ändern, auch nicht starten (run nimmt einen eigenen Text an). Ansehen geht weiter. cronjob ist der
# alte Name: Hermes benennt ihn vor dem Hook um (H:model_tools.py:636, H:agent/tool_executor.py:391, 460).
CRON_TOOLS = frozenset({"cronjob_manage", "cronjob"})


def cron_reads_only(args) -> bool:
    """Nur der eindeutig lesende Aufruf: action genau „list“, dazu höchstens include_disabled. Hermes kennt keine
    weitere lesende Aktion (H:tools/cronjob_tools.py:1019-1036). None zählt wie ein fehlendes Feld."""
    if not isinstance(args, dict):
        return False
    a = {k: v for k, v in args.items() if v is not None}
    return a.pop("action", None) == "list" and (not a or set(a) == {"include_disabled"} and
                                                 isinstance(a["include_disabled"], bool))


def session_refusal(tool: str, payload: dict) -> tuple[str, str] | None:
    """(Meldung, Grund fürs Protokoll), wenn diese Sitzung das Werkzeug nie nutzen darf. Keine Regel, Karte oder
    Freigabe hebt das auf."""
    tool = tool.strip().lower()
    if tool != "session_search" and tool not in SHARED_WRITES and \
            (tool not in CRON_TOOLS or cron_reads_only(payload.get("tool_input"))):
        return None
    raw = payload.get("extra")
    extra = raw if isinstance(raw, dict) else {}
    sid, conv = payload.get("session_id"), extra.get("conversation_id")
    others = (conv, extra.get("task_id"), extra.get("parent_session_id"), payload.get("parent_session_id"))
    if tool == "session_search":
        panel = (isinstance(sid, str) and PANEL_SESSION.fullmatch(sid) and conv == sid
                 and all(v in (None, "", sid) for v in others) and not extra.get("kanban_task_id"))
        return None if panel else ("This tool is not available here.", "session search: not a panel chat (provisional lock)")
    if any(isinstance(v, str) and v.strip().startswith(PRIVATE_SESSIONS) for v in (sid, *others)):
        if tool in CRON_TOOLS:
            return ("Scheduled jobs can only be listed in this conversation. Nothing was changed. "
                    "Use the Schedules page in the NuOrb admin panel instead.",
                    "scheduled job change from a panel or task session (provisional lock)")
        return ("Saving to shared memory, skills or names is not available in this conversation. Nothing was saved.",
                "shared write from a panel or task session (provisional lock)")
    return None


def decide(event: str, payload: dict, *, rules: dict, mode: str, mark: dict | None, targets: set,
           now_ns: int, resolver=resolve, granted: bool = False,
           delegate: Callable[[], dict] | None = None) -> dict:
    """Entscheidung für einen Hook-Aufruf. Reine Funktion: kein Socket, keine Dateien (bis auf DNS über resolver).

    rules: Ergebnis von rules_state(), mode: "narrow" | "extended" (alles andere zählt als narrow), mark: bestehende
    Marke der Sitzung/Unterhaltung (dict mit "tool") oder None, targets: erlaubte (host, port) aus der Konfiguration.
    Rückgabe: {"directive": None|dict, "set_mark": bool, "level": str, "result": str, "reason": str}, dazu
    "needs_grant": True, wenn nur eine Bestätigung fehlt (Karte oder unbeaufsichtigt): dann kann handle() eine
    passende Freigabe verbrauchen und mit granted=True neu entscheiden.
    set_mark: der Aufruf liest (oder kann lesen) fremden Inhalt; die Marke wird VOR der Ausführung gesetzt, nicht
    erst im post-Hook (M2: fällt post aus, bleibt die Sitzung trotzdem markiert).
    granted: für genau diesen Aufruf liegt eine verbrauchte Freigabe vor (PK7, handle). Sie ersetzt nur die
    Bestätigung (approve), nie eine Sperre (deny, enger Modus, Heimnetz, eigene Skills, Cron im engen Modus)."""
    tool = payload.get("tool_name")
    raw_args = payload.get("tool_input")
    args: dict = raw_args if isinstance(raw_args, dict) else {}
    coding = mode == "coding"   # nur von handle() aus der Peer-uid gesetzt (PK2)
    narrow = mode not in ("extended", "coding")

    def out(directive, result, reason="", level="-", set_mark=False):
        return {"directive": directive, "set_mark": set_mark, "level": level, "result": result, "reason": reason}

    def block(msg, reason, level="-"):
        return out({"action": "block", "message": msg}, "block", reason, level)

    if not isinstance(tool, str) or not tool.strip():
        return block("NuOrb: tool call without a tool name, refused.", "malformed payload") if event == "pre" else out(
            None, "ignored", "malformed payload")
    locked = session_refusal(tool, payload) if event == "pre" else None
    if locked:   # vor Regeln, Karte und Freigabe
        return block(*locked)
    rule = effective_rule(tool, rules["rules"], coding)
    level = rule["level"] if rule else ("allow" if coding else default_level(tool))
    effect = is_effect(tool)
    if rules.get("degraded") and effect and level in ("allow", "confirm_after_outside"):
        level = "confirm"   # M3: Regeln kaputt oder manipuliert, Wirkung nie ohne Bestätigung
    source = is_source(tool, args, mode) or bool(rule and rule.get("outside") is True)

    if event == "post":
        return out(None, "marked" if source else "seen", "outside content read" if source else "", level, source)

    if coding and tool == "delegate_task" and level != "deny":   # deny sperrt unten, Gate E: nur mit Budget aus den Regeln (coding_delegate_refusal)
        refusal = coding_delegate_refusal(rule, args, delegate)
        if refusal:
            return block(refusal[0], f"coding delegation: {refusal[1]}", level)
    elif coding and tool != "delegate_task" and tool not in CODING_TOOLS:
        return block(f"{tool} is not available in NuOrb coding (only file, terminal and todo in the sandbox).",
                     "coding mode", level)
    if narrow and narrow_forbidden(tool):
        return block(f"{tool} is not available in NuOrb's narrow tool mode. The admin can switch to extended "
                     "tools in the admin panel (Tools).", "narrow mode", level)
    if level == "deny":
        why = "invalid rule (deny until fixed)" if rule and rule.get("invalid") else (f"rule {rule['match']}" if rule else "")
        return block(f"NuOrb's tool rules do not allow {tool} here.", why, level)
    if tool == "skill_manage" and skill_names(args) & OWN_SKILLS:
        return block("NuOrb's own skills cannot be changed by the assistant.", "own skill", level)
    confirm_reason = None
    if tool == "cronjob_manage":
        fields, toolsets = cron_risk(args)
        risky = fields + toolsets
        if risky and narrow:
            return block("Scheduled jobs with scripts, a working directory or extra tools are not allowed in "
                         f"NuOrb's narrow tool mode ({', '.join(risky)}).", "cron job: " + ", ".join(risky), level)
        if risky:
            confirm_reason = ("This scheduled job runs code or uses extra tools without you being present ("
                              + ", ".join(risky) + "). Please confirm.")
    if tool in NET_TOOLS:
        ziele = home_targets(strings_of(args), targets, shell=tool in SHELL_TOOLS, resolver=resolver)
        if ziele:
            return block("NuOrb blocks access to addresses in the home network or inside the container from this "
                         f"tool ({', '.join(ziele[:3])}). Use the dedicated NuOrb tools instead.",
                         "home network: " + ", ".join(ziele[:3]), level)

    alone = unattended(payload)
    if alone and effect and level == "confirm_after_outside":
        # Unbeaufsichtigt zählt als markiert: der Auftrag kann fremden Text tragen, ohne dass ein Werkzeug ihn
        # gelesen hat (context_from, Skript-Ausgabe, Monitor-Diff, H:cron/scheduler.py Prompt-Aufbau).
        mark = mark or {"tool": f"unattended ({alone})"}
    need = confirm_reason is not None or level == "confirm" or (level == "confirm_after_outside" and mark is not None)
    if need and not granted:
        if alone:   # eine vorab erteilte Freigabe für genau diesen Aufruf (PK7) kann hier gelten: needs_grant
            return {**out({"action": "block", "message": f"NuOrb: {tool} needs a confirmation, but nobody is present "
                           f"to give it ({alone}). Nothing was run."}, "block",
                          f"unattended ({alone}), confirmation impossible", level), "needs_grant": True}
        if confirm_reason:
            why = confirm_reason
        elif rules.get("degraded"):
            why = "NuOrb's tool rules are damaged or not trustworthy, so this action needs your confirmation."
        elif level == "confirm_after_outside":
            why = f"After reading outside content ({(mark or {}).get('tool')}), this action needs your confirmation."
        else:
            why = "NuOrb's tool rules ask for your confirmation for this action."
        # rule_key: einmalig je Karte (kein „immer erlauben“), mit dem Argument-Hash zur Zuordnung (PK7)
        return {**out({"action": "approve", "message": why, "rule_key": f"nuorb:{tool}:"
                       f"{(args_hash(raw_args) or '-')[:16]}:{now_ns}"}, "confirm", why, level, source),
                "needs_grant": True}
    limit = rule.get("timeout") if rule else None
    if limit and "timeout" in TIMEOUT_ARG.get(tool, ()):
        cur = args.get("timeout")
        if not isinstance(cur, (int, float)) or isinstance(cur, bool) or cur > limit:
            return out({"action": "modify", "args": {**args, "timeout": limit}}, "modify", f"timeout capped to {limit} s",
                       level, source)
    if need:   # granted
        return out(None, "allow", "granted (one-time approval bound to this call)", level, source)
    return out(None, "allow", "outside content may be read" if source else "", level, source)


# ------------------------------------------------------------------ Freigaben (PK7)
# Eine Freigabe sagt: „Diesen einen Werkzeugaufruf (Sitzung S, Werkzeug W, Argumente mit Hash H) darf Hermes einmal
# ohne Karte ausführen.“ Erteilen darf sie nur nuorb (Panel, Aufgabenverwaltung) über den eigenen Socket, nie hermes
# (Ein Agent erteilt sich keine Freigabe, Masterauftrag Abschnitt 29). Sie ersetzt nur eine Bestätigung, keine Sperre.
#
# Anfrage auf GRANT_SOCKET_PATH (eine JSON-Zeile), Peer muss uid von NUORB_POLICY_GRANTER sein:
#   {"op": "grant", "session": "<session_id des Hermes-Laufs>", "task": "<Aufgaben-ID>", "tool": "<Werkzeugname>",
#    "args": {<tool_input, genau wie Hermes ihn übergibt>}   oder   "args_sha256": "<args_hash(tool_input)>",
#    "by": {"kind": "device"|"admin", "id": "<Gerät oder Admin>"}, "ttl": <Sekunden, optional, 10..3600>}
#   -> {"ok": true, "grant": {"id", "session", "task", "tool", "args_sha256", "by", "created", "expires"}}
#   optional "rule_key": "<rule_key der NuOrb-Karte>" (Karten-Freigabe, siehe unten)
#   {"op": "revoke", "id": "<grant id>"}  -> {"ok": true, "revoked": true|false}   (z. B. Ablehnen, Abbruch)
#   {"op": "pending", "session"?: "...", "rule_key"?: "..."}  (mindestens eins von beiden)
#       -> {"ok": true, "pending": [{"session", "tool", "args" (Objekt oder null), "args_too_large", "args_sha256",
#           "rule_key", "t"}]}: ausstehende Aufrufe, für die gerade eine Karte (approve) ausgegeben wurde
#   {"op": "ping"}                        -> {"ok": true, "pong": true, "protocol": 1}
#   Fehler: {"ok": false, "error": "..."} (falscher Peer, Feld fehlt/ungültig, zu viele offene Freigaben)
# Bindung beim pre-Aufruf: payload.session_id == session (genau, keine Vererbung auf Unteragenten), tool_name == tool,
# args_hash(tool_input) == args_sha256, jetzt < expires. Verbrauch per renameat in grants/used/ (atomar: von zwei
# gleichzeitigen Aufrufen gewinnt genau einer). Aufgabe und Erteiler sind mitgespeichert und im Protokoll.
# Karten-Freigabe (mit rule_key): Hermes führt nach „once“ auf seine Karte den Aufruf aus, OHNE pre erneut zu fragen
# (H:hermes_cli/plugins.py:1225-1250). Eine normale Freigabe bliebe dann übrig und erlaubte einen zweiten gleichen
# Aufruf. Darum: eine Freigabe mit rule_key wird nur angenommen, wenn genau dieser Aufruf als ausstehend gemerkt ist
# (Sitzung, Werkzeug, Hash, rule_key), pre verbraucht sie NIE, und der post-Aufruf des ausgeführten Werkzeugs
# entwertet sie (Protokoll „grant-executed“). Sie hält fest, wer genau welche Argumente freigegeben hat.
# Ausstehende Aufrufe (pending/): je Karte eine Datei 0600 nur für diesen Dienst, mit den vollen normalisierten
# Argumenten (können Geheimnisse enthalten: nur über den Freigabe-Socket an nuorb, im Protokoll nur der Hash),
# höchstens MAX_PENDING Einträge (älteste zuerst weg), Argumente bis MAX_PENDING_ARGS, gültig PENDING_TTL.
# Echtheit: jede Datei trägt einen HMAC mit einem Schlüssel, der nur im Speicher des Dienstes liegt. Eine geänderte,
# untergeschobene oder kaputte Datei zählt nicht (fail closed). Folge: ein Neustart des Dienstes verwirft alle offenen
# Freigaben (sie sind ohnehin nur Minuten gültig); die Karte erscheint dann wieder.
GRANT_TTL_MAX = 3600
GRANT_TTL_MIN = 10
try:
    GRANT_TTL = min(GRANT_TTL_MAX, max(GRANT_TTL_MIN, int(os.environ.get("NUORB_POLICY_GRANT_TTL", "600"))))
except ValueError:
    GRANT_TTL = 600
MAX_GRANTS = 1000                 # offene Freigaben; darüber wird keine neue angenommen
MAX_GRANT_FILE = 16 * 1024
GRANT_ID_RE = re.compile(r"g_[0-9a-f]{24}")
HEX64 = re.compile(r"[0-9a-f]{64}")
BY_KINDS = ("device", "admin")
# Grenze (Review Phase 1, P5, bewusst nur dokumentiert): Ein Prozess als hermes mit Codeausführung (erweiterter
# Modus) kann über den Hook-Socket gefälschte pre-Aufrufe schicken und pending/ füllen; die ältesten Einträge fallen
# heraus. Eine echte Karte ist dann nicht mehr zuordenbar und tasks_api gibt nichts frei (409): fail closed, nur DoS,
# nie eine falsche Freigabe (die Karten-Freigabe verlangt Sitzung, Werkzeug, Hash und rule_key genau). Abhilfe später:
# Begrenzung je Sitzung. Das Coding-Gateway (hermescode) hat keinen lokalen Code und kann das nicht.
MAX_PENDING = 200
MAX_PENDING_ARGS = 64 * 1024
PENDING_TTL = GRANT_TTL_MAX
RULE_KEY_RE = re.compile(r"nuorb:[A-Za-z0-9_.:\-]{1,200}:[0-9a-f-]{1,16}:[0-9]{1,24}")


def normalize_args(args) -> str:
    """Normalform der Argumente: JSON mit sortierten Schlüsseln, ohne Leerraum, Unicode unverändert (keine
    Angleichung: zwei verschiedene Zeichenketten bleiben verschieden). NaN/Infinity und Nicht-JSON: ValueError."""
    return json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _str_or_empty(v) -> str:
    return v if isinstance(v, str) else ""


def args_hash(args) -> str:
    """SHA-256 (hex) der normalisierten Argumente; "" wenn sie sich nicht normalisieren lassen (dann keine Freigabe)."""
    if not isinstance(args, dict):
        return ""
    try:
        return hashlib.sha256(normalize_args(args).encode("utf-8")).hexdigest()
    except (TypeError, ValueError):
        return ""


def _short_text(v, n: int = 200) -> str | None:
    return v.strip() if isinstance(v, str) and v.strip() and len(v) <= n and "\0" not in v else None


def grant_request(req: dict, now: float) -> dict:
    """Freigabe-Anfrage prüfen und die gespeicherte Form bauen (ohne id/mac). ValueError mit Grund."""
    session, task, tool = (_short_text(req.get(k)) for k in ("session", "task", "tool"))
    if not session or not task or not tool:
        raise ValueError("session, task and tool are required (non-empty strings, at most 200 characters)")
    if "args" in req:
        if "args_sha256" in req:
            raise ValueError("give args or args_sha256, not both")
        ah = args_hash(req["args"])
        if not ah:
            raise ValueError("args must be a JSON object")
    else:
        ah_raw = req.get("args_sha256")
        if not isinstance(ah_raw, str) or not HEX64.fullmatch(ah_raw):
            raise ValueError("args or args_sha256 (64 lowercase hex) is required")
        ah = ah_raw
    by = req.get("by")
    if not (isinstance(by, dict) and by.get("kind") in BY_KINDS and _short_text(by.get("id"))):
        raise ValueError('by must be {"kind": "device"|"admin", "id": "..."}')
    ttl = req.get("ttl", GRANT_TTL)
    if not isinstance(ttl, int) or isinstance(ttl, bool) or not GRANT_TTL_MIN <= ttl <= GRANT_TTL_MAX:
        raise ValueError(f"ttl must be an integer between {GRANT_TTL_MIN} and {GRANT_TTL_MAX} seconds")
    rk = req.get("rule_key")
    if rk is not None and (not isinstance(rk, str) or not RULE_KEY_RE.fullmatch(rk)):
        raise ValueError("rule_key must be the rule_key of a NuOrb card (nuorb:<tool>:<hash16>:<ns>)")
    g = {"v": 1, "session": session, "task": task, "tool": tool, "args_sha256": ah,
         "by": {"kind": by["kind"], "id": by["id"].strip()}, "created": now, "expires": now + ttl}
    if rk:
        g["rule_key"] = rk
    return g


def redact(value):
    if isinstance(value, dict):
        return {k: ("***" if SECRET_KEY.search(str(k)) else redact(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return SECRET_VAL.sub("***", value)
    return value


def short_hash(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8", "replace")).hexdigest()[:12] if s else ""


def log_entry(event: str, payload: dict, d: dict, peer: dict | None = None) -> dict:
    tool = str(payload.get("tool_name") or "")
    e: dict[str, Any] = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event, "tool": tool,
         "session": short_hash(str(payload.get("session_id") or "")),
         "conv": short_hash(str(_v.get("conversation_id") or "")) if isinstance(_v := payload.get("extra"), dict) else "",
         "level": d["level"], "result": d["result"], "reason": str(d["reason"])[:300]}
    args = payload.get("tool_input")
    if event == "pre" and isinstance(args, dict) and args:
        # Grundsatz „nur Hash“ (PK7): keine Argumentwerte im Protokoll (sie können Geheimnisse in freiem Text tragen,
        # die redact() nicht erkennt), nur der Hash der Normalform (wie in Freigaben) und die Namen der Schlüssel
        e["args_sha256"] = args_hash(args) or "-"
        e["arg_keys"] = [k if ARG_KEY_RE.fullmatch(k) else "?" for k in sorted(map(str, args))[:20]]
    if peer:
        e["peer"] = peer
    return e


# ------------------------------------------------------------------ Dateien: Vertrauen, Regeln, Modus, Marken, Protokoll
def subject_ids() -> tuple[int, set[int]] | None:
    """uid und alle gids des geschützten Benutzers (hermes). None, wenn es ihn nicht gibt (Tests, alte Images)."""
    import grp
    import pwd
    try:
        pw = pwd.getpwnam(SUBJECT_USER)
    except KeyError:
        return None
    gids = {pw.pw_gid} | {g.gr_gid for g in grp.getgrall() if SUBJECT_USER in g.gr_mem}
    return pw.pw_uid, gids


def writable_by_subject(st: os.stat_result, ids: tuple[int, set[int]] | None) -> bool:
    if st.st_mode & stat.S_IWOTH:
        return True
    if ids is None:
        return False
    uid, gids = ids
    return st.st_uid == uid or (st.st_gid in gids and bool(st.st_mode & stat.S_IWGRP))


def untrusted(path: Path, ids=None) -> str | None:
    """Darf hermes diese Datei (oder ihren Ordner) ändern? Dann ist sie keine Autorität (H3). Grund oder None."""
    ids = subject_ids() if ids is None else ids
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f"{path.name} not checkable ({exc.__class__.__name__})"
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return f"{path.name} is not a regular file"
    if writable_by_subject(st, ids):
        return f"{path.name} is writable by {SUBJECT_USER}"
    try:
        dst = os.stat(path.parent)
    except OSError as exc:
        return f"{path.parent.name} not checkable ({exc.__class__.__name__})"
    # Im Sticky-Ordner darf hermes fremde Dateien nicht ersetzen; dass die Datei nicht hermes gehört, ist oben geprüft
    if writable_by_subject(dst, ids) and not dst.st_mode & stat.S_ISVTX:
        return f"{path.parent} is writable by {SUBJECT_USER}"
    return None


def read_rules(path: Path = RULES_FILE) -> dict:
    bad = untrusted(path)
    if bad:
        return rules_state(None, f"rules.json not trusted: {bad}")
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return rules_state(None)
    except (OSError, UnicodeError) as exc:
        return rules_state(None, f"rules.json not readable ({exc.__class__.__name__})")
    return rules_state(text)


def load_rules(path: Path = RULES_FILE) -> tuple[list[dict], str | None]:
    """Für das Admin-Panel (wie bis v0.7.7): wirksame Regeln und ein Hinweis, falls etwas nicht stimmt."""
    st = read_rules(path)
    return [r for r in st["rules"] if not r.get("invalid")], st["problem"]


def read_mode(path: Path = MODE_FILE) -> str:
    """Werkzeugmodus aus mode.json. Fehlt die Datei, ist sie kaputt oder für hermes schreibbar: narrow (Default-deny)."""
    if untrusted(path):
        return "narrow"
    try:
        mode = json.loads(path.read_text(encoding="utf-8")).get("mode")
    except (OSError, ValueError, AttributeError):
        return "narrow"
    return "extended" if mode == "extended" else "narrow"


class Store:
    """Marken und Protokoll unter STATE. Nur dieser Dienst schreibt hier. Marken lassen sich über den Socket nur
    hinzufügen; sie verfallen nach MARK_TTL oder werden per Admin-Aktion (clear_marks) gelöscht."""

    def __init__(self, state: Path = STATE):
        self.marks = state / "marks"
        self.log = state / "log.jsonl"
        self.lkg_file = state / "rules-lkg.json"   # letzter gültiger Regelstand (nur dieser Dienst schreibt)
        self.lock = threading.Lock()
        self.grants = state / "grants"              # offene Freigaben (PK7), darunter used/ für verbrauchte
        self.pending = state / "pending"            # ausstehende Karten mit vollen Argumenten (nur dieser Dienst)
        self._grant_key = secrets.token_bytes(32)   # nur im Speicher: Neustart verwirft offene Freigaben
        self._lkg_lock = threading.Lock()
        self._lkg: list[dict] | None = None        # None = noch nicht geladen
        self.state = state                         # Ordner von delegations.json (Gate E)

    def prepare(self) -> None:
        self.marks.mkdir(parents=True, exist_ok=True, mode=0o750)
        (self.grants / "used").mkdir(parents=True, exist_ok=True, mode=0o750)
        self.pending.mkdir(parents=True, exist_ok=True, mode=0o700)

    # ---------------------------------------------------------------- Unteragenten (Gate E, Review E6/E8)
    # delegations.json: {"v": 1, "conv": {sha256(Kennung): {"n": Kinder, "t": letzte Buchung}}, "log": [[t, Kinder]]}.
    # Die Datei ist der einzige Stand (kein Zähler im Speicher), keine Kennung im Klartext. Nur dieser Dienst schreibt,
    # der Aufrufer hält store.lock. Alles über den Ordner-Deskriptor, ohne Links zu folgen. Fehlt die Datei, beginnt
    # die Zählung bei 0. hermes und hermescode können sie nicht entfernen, root und nuorbpol schon. nuorb besitzt den
    # Ordner darüber und kann state/ umbenennen: Bis zum nächsten Start sperrt das, danach beginnt die Zählung bei 0
    # (nuorb ist vertrauenswürdig und schreibt auch die Regeln). Ist sie kaputt, bleibt sie liegen und sperrt.
    @staticmethod
    def _delegate_key(key: str) -> str:
        return hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()

    def _state_dir(self) -> int:
        fd = os.open(self.state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        st = os.fstat(fd)
        if st.st_uid != os.geteuid() or writable_by_subject(st, subject_ids()):
            os.close(fd)
            raise CounterError("state folder not trusted")
        return fd

    @staticmethod
    def _check_delegations(d) -> tuple[dict[str, dict], list[list]]:
        """Form genau prüfen. Alles Unerwartete ist ein Fehler, nie ein leerer Zähler."""
        def zeit(v) -> bool:
            return isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v < 1e11

        def zahl(v) -> bool:
            return isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 10**6

        if not isinstance(d, dict) or set(d) != {"v", "conv", "log"} or type(d["v"]) is not int or d["v"] != 1 \
                or not isinstance(d["conv"], dict) or not isinstance(d["log"], list) \
                or len(d["conv"]) > DELEGATE_CONV_MAX or len(d["log"]) > DELEGATE_LOG_MAX:
            raise CounterError("counter file has an unexpected form")
        for k, e in d["conv"].items():
            if not re.fullmatch(r"[0-9a-f]{64}", k) or not isinstance(e, dict) or set(e) != {"n", "t"} \
                    or not zahl(e["n"]) or not zeit(e["t"]):
                raise CounterError("counter file has an unexpected form")
        for row in d["log"]:
            if not isinstance(row, list) or len(row) != 2 or not zeit(row[0]) or not zahl(row[1]):
                raise CounterError("counter file has an unexpected form")
        return d["conv"], d["log"]

    def _load_delegations(self, dfd: int, now: float) -> tuple[dict[str, dict], list[list]]:
        try:   # O_NONBLOCK: eine untergeschobene FIFO hält den Dienst nicht an
            fd = os.open(DELEGATE_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dfd)
        except FileNotFoundError:
            return {}, []
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.geteuid() \
                    or st.st_mode & (stat.S_IWGRP | stat.S_IWOTH) or writable_by_subject(st, subject_ids()):
                raise CounterError("counter file not trusted")
            raw = f.read(DELEGATE_FILE_MAX + 1)
        if len(raw) > DELEGATE_FILE_MAX:
            raise CounterError("counter file too large")
        try:
            conv, rows = self._check_delegations(json.loads(raw.decode("utf-8")))
        except (ValueError, RecursionError):
            raise CounterError("counter file is damaged") from None
        # Einträge aus der Zukunft (Uhr zurückgestellt) bleiben und zählen mit
        return ({k: e for k, e in conv.items() if now - e["t"] <= DELEGATE_CONV_TTL},
                [r for r in rows if now - r[0] <= 86400])

    def delegations(self, now: float, keys: list[str]) -> dict[str, int]:
        """Stand für diese Kennungen: used (höchster Stand einer Kennung), hour und day (alle Unterhaltungen).
        CounterError, wenn der Zähler nicht sicher lesbar ist."""
        if not keys:
            raise CounterError("no session")
        try:
            dfd = self._state_dir()
            try:
                conv, rows = self._load_delegations(dfd, now)
            finally:
                os.close(dfd)
        except OSError as exc:
            raise CounterError(f"counter not readable: {exc.__class__.__name__}") from None
        names = {self._delegate_key(k) for k in keys}
        if len(set(conv) | names) > DELEGATE_CONV_MAX:   # nie ältere Einträge verdrängen, das gäbe Budget zurück
            raise CounterError("counter is full")
        return {"used": max((conv[k]["n"] for k in names if k in conv), default=0),
                "hour": sum(r[1] for r in rows if now - r[0] <= 3600), "day": sum(r[1] for r in rows)}

    def book_delegations(self, now: float, keys: list[str], n: int) -> None:
        """n Unteragenten dauerhaft buchen, vor der Ausführung. CounterError: nicht sicher gebucht, Aufruf sperren."""
        used = self.delegations(now, keys)["used"]
        tmp = f".{DELEGATE_FILE}.tmp"
        try:
            dfd = self._state_dir()
            try:
                conv, rows = self._load_delegations(dfd, now)
                for k in {self._delegate_key(k) for k in keys}:
                    conv[k] = {"n": used + n, "t": now}
                rows.append([now, n])
                data = {"v": 1, "conv": conv, "log": rows}
                self._check_delegations(data)   # nie etwas schreiben, das beim Lesen sperrt
                raw = json.dumps(data, separators=(",", ":")).encode()
                with contextlib.suppress(FileNotFoundError):   # Rest eines Absturzes
                    os.unlink(tmp, dir_fd=dfd)
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dfd)
                try:
                    with os.fdopen(fd, "wb") as f:
                        f.write(raw)
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(tmp, DELEGATE_FILE, src_dir_fd=dfd, dst_dir_fd=dfd)
                except OSError:
                    with contextlib.suppress(OSError):
                        os.unlink(tmp, dir_fd=dfd)
                    raise
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError as exc:
            raise CounterError(f"counter not writable: {exc.__class__.__name__}") from None

    # ---------------------------------------------------------------- Freigaben (PK7)
    @staticmethod
    def _match(session: str, tool: str, ahash: str) -> str:
        return hashlib.sha256(f"{session}\0{tool}\0{ahash}".encode("utf-8", "replace")).hexdigest()[:32]

    def _mac(self, g: dict) -> str:
        body = normalize_args({k: v for k, v in g.items() if k != "mac"})
        return hmac.new(self._grant_key, body.encode("utf-8"), hashlib.sha256).hexdigest()

    def _grants_dir(self) -> int:
        """Ordner der Freigaben, ohne Symlink geöffnet. Für hermes schreibbar: OSError (keine Freigabe gilt)."""
        fd = os.open(self.grants, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        if writable_by_subject(os.fstat(fd), subject_ids()):
            os.close(fd)
            raise PermissionError(f"{self.grants} is writable by {SUBJECT_USER}")
        return fd

    # ------------- ausstehende Aufrufe (Karten)
    def _pending_dir(self) -> int:
        fd = os.open(self.pending, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        st = os.fstat(fd)
        if writable_by_subject(st, subject_ids()) or st.st_uid != os.geteuid():
            os.close(fd)
            raise PermissionError(f"{self.pending} not trusted")
        return fd

    @staticmethod
    def _pending_name(rule_key: str) -> str:
        return hashlib.sha256(rule_key.encode("utf-8", "replace")).hexdigest()[:40] + ".json"

    def add_pending(self, session: str, tool: str, args, rule_key: str, now: float) -> None:
        """Ausstehenden Aufruf zu einer Karte merken. Fehler stören die Entscheidung nie (die Karte gilt trotzdem)."""
        if not (isinstance(session, str) and session and isinstance(rule_key, str) and RULE_KEY_RE.fullmatch(rule_key)):
            return
        ah = args_hash(args)
        if not ah:
            return
        norm = normalize_args(args)
        big = len(norm.encode("utf-8")) > MAX_PENDING_ARGS
        e = {"v": 1, "session": session, "tool": tool, "args": None if big else norm, "args_too_large": big,
             "args_sha256": ah, "rule_key": rule_key, "t": now}
        e["mac"] = self._mac(e)
        try:
            self.pending.mkdir(parents=True, exist_ok=True, mode=0o700)
            dfd = self._pending_dir()
        except OSError:
            return
        try:
            names = [n for n in os.listdir(dfd) if n.endswith(".json")]
            if len(names) >= MAX_PENDING:   # Begrenzung: älteste (mtime) zuerst weg
                aged = []
                for n in names:
                    try:
                        aged.append((os.stat(n, dir_fd=dfd, follow_symlinks=False).st_mtime, n))
                    except OSError:
                        pass
                for _t, n in sorted(aged)[:len(names) - MAX_PENDING + 1]:
                    with contextlib.suppress(OSError):
                        os.unlink(n, dir_fd=dfd)
            name = self._pending_name(rule_key)
            tmp = f".{name}.{secrets.token_hex(4)}"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dfd)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(e, ensure_ascii=False))
            os.rename(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
        except OSError:
            pass
        finally:
            os.close(dfd)

    def _read_pending(self, dfd: int, name: str, now: float) -> dict | None:
        e = self._read_grant(dfd, name, limit=MAX_PENDING_ARGS + 4096)   # gleiche Prüfung: regulär, eigen, HMAC
        if e is None or not isinstance(e.get("t"), (int, float)) or not e["t"] - 5 <= now < e["t"] + PENDING_TTL:
            return None
        if name != self._pending_name(str(e.get("rule_key"))):
            return None
        return e

    def list_pending(self, now: float, session: str | None = None, rule_key: str | None = None) -> list[dict]:
        """Ausstehende Aufrufe (neueste zuerst, höchstens 50), nach Sitzung und/oder rule_key gefiltert."""
        try:
            dfd = self._pending_dir()
        except OSError:
            return []
        out = []
        try:
            names = [self._pending_name(rule_key)] if rule_key else \
                [n for n in os.listdir(dfd) if n.endswith(".json") and not n.startswith(".")]
            for n in names:
                e = self._read_pending(dfd, n, now)
                if e is None or (session and e.get("session") != session) or (rule_key and e.get("rule_key") != rule_key):
                    continue
                args = None
                if isinstance(e.get("args"), str):
                    try:
                        args = json.loads(e["args"])
                    except ValueError:
                        continue
                out.append({"session": e["session"], "tool": e["tool"], "args": args,
                            "args_too_large": bool(e.get("args_too_large")), "args_sha256": e["args_sha256"],
                            "rule_key": e["rule_key"], "t": e["t"]})
        finally:
            os.close(dfd)
        return sorted(out, key=lambda x: -x["t"])[:50]

    def add_grant(self, g: dict, now: float) -> dict:
        """Freigabe speichern (O_EXCL, Zufalls-ID, HMAC). Gibt die gespeicherte Freigabe zurück. ValueError/OSError.
        Mit rule_key (Karten-Freigabe) nur, wenn genau dieser Aufruf als ausstehend gemerkt ist."""
        if g.get("rule_key"):
            hit = [e for e in self.list_pending(now, g["session"], g["rule_key"])
                   if (e["tool"], e["args_sha256"]) == (g["tool"], g["args_sha256"])]
            if not hit:
                raise ValueError("no matching pending call for this rule_key (session, tool and arguments must match)")
        g = {**g, "id": "g_" + secrets.token_hex(12)}
        g["mac"] = self._mac(g)
        self.prepare()
        dfd = self._grants_dir()
        try:
            open_n = sum(1 for n in os.listdir(dfd) if n.endswith(".json"))
            if open_n >= MAX_GRANTS:
                self.expire_grants(now)
                if sum(1 for n in os.listdir(dfd) if n.endswith(".json")) >= MAX_GRANTS:
                    raise ValueError("too many open grants")
            name = f"{self._match(g['session'], g['tool'], g['args_sha256'])}.{g['id']}.json"
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o640, dir_fd=dfd)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(g, ensure_ascii=False))
                f.flush()
                os.fsync(f.fileno())
        finally:
            os.close(dfd)
        return g

    def _read_grant(self, dfd: int, name: str, limit: int = MAX_GRANT_FILE) -> dict | None:
        """Datei einer Freigabe lesen und prüfen (regulär, eigene, Größe, JSON, HMAC). None = zählt nicht."""
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dfd)
        except OSError:
            return None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_size > limit:
                return None
            g = json.loads(os.read(fd, limit + 1).decode("utf-8"))
        except (OSError, ValueError, UnicodeError):
            return None
        finally:
            os.close(fd)
        if not isinstance(g, dict) or not isinstance(g.get("mac"), str):
            return None
        if not hmac.compare_digest(g["mac"], self._mac(g)):
            return None
        return g

    def consume_grant(self, session: str, tool: str, ahash: str, now: float, *, card: bool = False
                      ) -> tuple[dict | None, list[str]]:
        """Passende, unverbrauchte, gültige Freigabe atomar verbrauchen. (Freigabe oder None, Hinweise fürs Protokoll).
        Jede Unstimmigkeit (Datei geändert oder untergeschoben, Felder passen nicht zum Namen) zählt nicht.
        card=False (pre): nur Freigaben ohne rule_key. card=True (post): nur Karten-Freigaben (entwerten)."""
        notes: list[str] = []
        if not (session and tool and ahash):
            return None, notes
        prefix = self._match(session, tool, ahash) + "."
        try:
            dfd = self._grants_dir()
        except OSError as exc:
            return None, [f"grants not usable ({exc.__class__.__name__})"] if not isinstance(exc, FileNotFoundError) else []
        try:
            try:
                ufd = os.open("used", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dfd)
            except OSError as exc:
                return None, [f"grants/used not usable ({exc.__class__.__name__})"]
            try:
                for name in sorted(n for n in os.listdir(dfd) if n.startswith(prefix) and n.endswith(".json")):
                    g = self._read_grant(dfd, name)
                    if g is None:
                        notes.append(f"grant file {name[:48]} ignored (damaged or not created by this service run)")
                        continue
                    if (g.get("session"), g.get("tool"), g.get("args_sha256")) != (session, tool, ahash) or \
                            name != f"{prefix}{g.get('id')}.json":
                        notes.append(f"grant {g.get('id')} ignored (fields do not match)")
                        continue
                    if bool(g.get("rule_key")) != card:
                        continue   # Karten-Freigaben verbraucht pre nie (Hermes fragt nach „once“ nicht erneut)
                    exp, created = g.get("expires"), g.get("created")
                    if not isinstance(exp, (int, float)) or not isinstance(created, (int, float)) or \
                            not created - 5 <= now < exp:
                        continue   # abgelaufen (oder Uhr zurückgestellt): räumt expire_grants weg
                    try:
                        os.rename(name, name, src_dir_fd=dfd, dst_dir_fd=ufd)   # atomar: genau ein Gewinner
                    except FileNotFoundError:
                        continue   # ein gleichzeitiger Aufruf war schneller
                    return {**g, "used": now}, notes
            finally:
                os.close(ufd)
        finally:
            os.close(dfd)
        return None, notes

    def revoke_grant(self, gid: Any) -> bool:
        if not isinstance(gid, str) or not GRANT_ID_RE.fullmatch(gid):
            return False
        try:
            dfd = self._grants_dir()
        except OSError:
            return False
        try:
            for name in os.listdir(dfd):
                if name.endswith(f".{gid}.json"):
                    try:
                        os.unlink(name, dir_fd=dfd)
                        return True
                    except FileNotFoundError:
                        return False
        finally:
            os.close(dfd)
        return False

    def expire_grants(self, now: float) -> int:
        """Abgelaufene offene Freigaben und alte verbrauchte (älter als GRANT_TTL_MAX) entfernen."""
        n = 0
        for d, limit in ((self.grants, 0), (self.grants / "used", GRANT_TTL_MAX), (self.pending, PENDING_TTL)):
            try:
                for f in d.glob("*.json"):
                    try:
                        st = f.lstat()
                        if limit:
                            old = now - st.st_mtime > limit
                        else:
                            g = json.loads(f.read_text(encoding="utf-8")) if stat.S_ISREG(st.st_mode) else {}
                            old = not isinstance(g, dict) or not isinstance(g.get("expires"), (int, float)) \
                                or now >= g["expires"]
                        if old:
                            f.unlink()
                            n += 1
                    except (OSError, ValueError):
                        pass
            except OSError:
                pass
        return n

    def lkg_rules(self) -> list[dict]:
        """Regeln des letzten gültigen Stands (A8): im Speicher, nach einem Neustart aus der Kopie im eigenen Zustand.
        Die Kopie zählt nur, wenn hermes sie nicht ändern kann (untrusted) und sie selbst gültig ist."""
        with self._lkg_lock:
            if self._lkg is None:
                self._lkg = []
                if not untrusted(self.lkg_file):
                    try:
                        st = rules_state(self.lkg_file.read_text(encoding="utf-8"))
                    except (OSError, UnicodeError):
                        st = {"status": "missing"}
                    if st["status"] == "ok":
                        self._lkg = st["rules"]
            return list(self._lkg)

    def remember_rules(self, rules: list[dict]) -> None:
        """Gültigen Stand merken (Speicher und Kopie). Ein Fehler beim Schreiben ändert nichts am Speicherstand."""
        with self._lkg_lock:
            if self._lkg is not None and self._lkg == rules:
                return
            self._lkg = [dict(r) for r in rules]
            try:
                self.marks.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.lkg_file.with_name(f".rules-lkg.{os.getpid()}.{threading.get_ident()}")
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o640)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(json.dumps({"rules": self._lkg}))
                os.replace(tmp, self.lkg_file)
            except OSError:
                pass

    def effective_rules(self, state: dict) -> dict:
        """Regelzustand mit letztem gültigen Stand: ist die Datei jetzt kaputt oder nicht vertrauenswürdig, gelten die
        deny-Regeln des letzten gültigen Stands weiter (auch für lesende Werkzeuge), degraded bleibt. Gab es nie einen
        gültigen Stand: unverändert."""
        if state["status"] == "ok":
            self.remember_rules(state["rules"])
            return state
        if state["status"] == "broken" or state.get("degraded"):
            # Zusatz: auch „partial“ mit degraded (eine Regel ohne lesbares match, ihre Absicht ist unbekannt) behält
            # die deny-Regeln des letzten gültigen Stands, vor den noch lesbaren Regeln (erste passende gewinnt)
            deny = [r for r in self.lkg_rules() if r.get("level") == "deny"]
            if deny:
                return {**state, "rules": deny + list(state.get("rules") or []),
                        "problem": f"{state['problem']} (deny rules of the last valid rules.json still apply)"}
        return state

    def _file(self, key: str) -> Path:
        return self.marks / (hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()[:40] + ".json")

    def marked(self, keys: list[str], now: float) -> dict | None:
        for k in keys:
            p = self._file(k)
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
            except FileNotFoundError:
                continue
            except (OSError, ValueError):   # Marke da, aber kaputt oder nicht lesbar: als markiert behandeln
                return {"tool": "unknown (marker damaged)"}
            if not isinstance(d, dict):
                return {"tool": "unknown (marker damaged)"}
            if now - float(d.get("t", 0) or 0) < MARK_TTL:
                return d
        return None

    def add_mark(self, keys: list[str], tool: str, now: float) -> None:
        """Setzt die Marke für alle Kennungen. Wirft OSError, wenn das nicht geht (pre blockiert dann)."""
        if not keys:
            return
        self.marks.mkdir(parents=True, exist_ok=True, mode=0o750)
        for k in keys:
            p = self._file(k)
            tmp = p.with_name(f".{p.name}.{os.getpid()}.{threading.get_ident()}")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o640)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps({"t": now, "tool": tool}))
            os.replace(tmp, p)

    def expire(self, now: float) -> int:
        n = 0
        for old in self.marks.glob("*.json"):
            try:
                if now - old.stat().st_mtime > MARK_TTL:
                    old.unlink()
                    n += 1
            except OSError:
                pass
        return n

    def clear(self) -> int:
        n = 0
        for f in self.marks.glob("*.json"):
            try:
                f.unlink()
                n += 1
            except OSError:
                pass
        return n

    def append_log(self, entry: dict) -> None:
        """Nur anhängend. Rotation bei LOG_MAX (eine alte Datei .1). Fehler beim Protokoll stören die Entscheidung nie."""
        try:
            self.log.parent.mkdir(parents=True, exist_ok=True)
            try:
                if self.log.stat().st_size > LOG_MAX:
                    os.replace(self.log, self.log.with_suffix(".jsonl.1"))
            except FileNotFoundError:
                pass
            fd = os.open(self.log, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o640)
            with os.fdopen(fd, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            pass


# ------------------------------------------------------------------ Dienst
def peer_info(conn: socket.socket) -> dict:
    """Wer fragt (SO_PEERCRED) und von welchem Elternprozess aus. Nur fürs Protokoll, keine Sicherheitsgrenze:
    ein Hook-Aufruf von Hermes hat als Eltern den Hermes-Prozess, ein selbst gebauter Aufruf aus dem Terminal eine
    Shell. So fallen gefälschte Einträge im Protokoll auf."""
    try:
        import struct
        pid, uid, _gid = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    except (OSError, AttributeError):
        return {}
    info: dict = {"uid": uid, "pid": pid}
    try:
        ppid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
        cmd = Path(f"/proc/{ppid}/cmdline").read_bytes().split(b"\0")
        info["parent"] = " ".join(x.decode("utf-8", "replace") for x in cmd[:3] if x)[:80]
    except (OSError, ValueError, IndexError):
        pass
    return info


def valid_targets(raw) -> set[tuple[str, int]]:
    out = set()
    for t in raw if isinstance(raw, list) else []:
        if (isinstance(t, (list, tuple)) and len(t) == 2 and isinstance(t[0], str) and isinstance(t[1], int)
                and not isinstance(t[1], bool) and 0 <= t[1] <= 65535 and 0 < len(t[0]) <= 255):
            out.add((t[0], t[1]))
    return out


def prefetch_dns(payload: dict, resolver=None) -> None:
    """Löst die URL-Namen der Anfrage vor dem globalen Lock auf (füllt den Cache von resolve, decide() findet sie dort).
    Entscheidet nichts. DnsTimeout bei Zeitüberschreitung oder zu vielen Namen."""
    resolver = resolver or resolve
    if not isinstance(payload, dict) or payload.get("tool_name") not in NET_TOOLS:
        return
    names = sorted({norm_host(h) for h, _p, from_url in text_targets(strings_of(payload.get("tool_input")), True)
                    if from_url})
    names = [n for n in names if parse_ip(n) is None]
    if len(names) > MAX_DNS_NAMES:
        raise DnsTimeout("too many names")
    deadline = time.monotonic() + DNS_BUDGET
    for n in names:
        if time.monotonic() > deadline:
            raise DnsTimeout("budget")
        resolver(n)


def handle(req, store: Store, peer: dict | None = None, *, rules_path: Path = RULES_FILE, mode_path: Path = MODE_FILE,
           now: float | None = None) -> dict:
    """Eine Anfrage beantworten (ohne Socket testbar). Fehler beim Setzen einer Marke: pre blockiert."""
    if not isinstance(req, dict):
        return {"ok": False, "error": "request must be a JSON object"}
    op = req.get("op")
    if op == "ping":
        return {"ok": True, "pong": True, "protocol": PROTOCOL}
    if op in ("grant", "revoke"):
        return {"ok": False, "error": "grants are only accepted on the grant socket (as nuorb)"}
    if op not in ("pre", "post"):
        return {"ok": False, "error": "unknown op"}
    payload = req.get("payload")
    if not isinstance(payload, dict):
        payload = {}
    now = time.time() if now is None else now
    rules = store.effective_rules(read_rules(rules_path))
    # PK2: Modus je Aufrufer. hermescode (Coding-Gateway) bekommt „coding“, alle anderen den Modus aus mode.json.
    # Ohne bekannte Peer-uid (Tests, fehlendes SO_PEERCRED) nie „coding“.
    uid = (peer or {}).get("uid")
    mode = "coding" if isinstance(uid, int) and uid in coding_uids() else read_mode(mode_path)
    keys = session_keys(payload)
    try:
        prefetch_dns(payload)   # DNS vor dem Lock: ein langsamer Name hält keine andere Entscheidung auf
    except DnsTimeout:
        return {"ok": False, "error": "address lookup too slow or too many names"}
    with store.lock:
        mark = store.marked(keys, now)
        targets = valid_targets(req.get("targets"))
        delegating = mode == "coding" and op == "pre" and payload.get("tool_name") == "delegate_task"
        # nur bei Bedarf und höchstens einmal lesen: Die zweite Entscheidung (granted) sieht denselben Stand vor der Buchung
        counts = functools.lru_cache(maxsize=1)(lambda: delegate_state(store, keys, now)) if delegating else None
        d = decide(op, payload, rules=rules, mode=mode, mark=mark, targets=targets, now_ns=time.time_ns(),
                   delegate=counts)
        # Erst buchen, dann pending anlegen oder eine Freigabe verbrauchen (N7). Einzige Ausnahme: unbeaufsichtigt
        # gesperrt, dort entscheidet erst die Freigabe. Sonst kostete jeder abgewiesene Versuch Budget.
        booked = delegating and (d["directive"] or {}).get("action") != "block"
        if booked:
            d = delegate_book(store, payload, keys, now, d)
        grant_note = None
        if op == "pre" and d.get("needs_grant"):   # nur wo sonst eine Bestätigung nötig wäre, nie bei einer Sperre
            sid = _str_or_empty(payload.get("session_id"))
            g, notes = store.consume_grant(sid, str(payload.get("tool_name") or ""),
                                           args_hash(payload.get("tool_input")), now)
            for n in notes:
                store.append_log({"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": "grant", "tool":
                                  str(payload.get("tool_name") or ""), "level": "-", "result": "grant-ignored",
                                  "reason": n[:300]})
            rk = (d["directive"] or {}).get("rule_key")
            if not g and rk:
                store.add_pending(sid, str(payload.get("tool_name") or ""), payload.get("tool_input"), rk, now)
            if g:
                d = decide(op, payload, rules=rules, mode=mode, mark=mark, targets=targets, now_ns=time.time_ns(),
                           granted=True, delegate=counts)
                grant_note = (f"grant {g['id']} (task {str(g.get('task'))[:60]}, by {g['by'].get('kind')} "
                              f"{str(g['by'].get('id'))[:60]})")
                d = {**d, "reason": f"{d['reason']}; {grant_note}"}
        if op == "post":   # ausgeführter Aufruf nach „once“ auf eine NuOrb-Karte: Karten-Freigabe entwerten
            sid = _str_or_empty(payload.get("session_id"))
            g, _notes = store.consume_grant(sid, str(payload.get("tool_name") or ""),
                                            args_hash(payload.get("tool_input")), now, card=True)
            if g:
                store.append_log({"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": "grant",
                                  "tool": str(payload.get("tool_name") or ""), "level": "-", "result": "grant-executed",
                                  "reason": f"grant {g['id']} (card, task {str(g.get('task'))[:60]}, by {g['by'].get('kind')} "
                                            f"{str(g['by'].get('id'))[:60]})"})
        if delegating and not booked and (d["directive"] or {}).get("action") != "block":
            d = delegate_book(store, payload, keys, now, d)
        failed = None
        if d["set_mark"] and (d["directive"] or {}).get("action") != "block":
            try:   # ohne Kennung gibt es nichts zu merken (unbeaufsichtigt zählt ohnehin als markiert)
                store.add_mark(keys, str(payload.get("tool_name") or ""), now)
            except OSError as exc:
                failed = f"cannot record outside content ({exc.__class__.__name__})"
                d = {**d, "result": "error" if op == "post" else "block", "reason": failed}
                d["directive"] = ({"action": "block", "message": "NuOrb cannot record that outside content is read, so "
                                   "the call was blocked. Nothing was run."} if op == "pre" else None)
    if rules["problem"]:
        store.append_log({"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": op, "tool": str(payload.get("tool_name") or ""),
                          "level": "-", "result": "rules-problem", "reason": str(rules["problem"])[:300]})
    store.append_log(log_entry(op, payload, d, peer))
    if failed and op == "post":
        return {"ok": False, "error": failed}
    return {"ok": True, "directive": d["directive"]}


def delegate_state(store: Store, keys: list[str], now: float) -> dict:
    """Zählerstand für decide() (Aufrufer hält store.lock). Fehler als {"error": Grund}: decide() sperrt dann."""
    try:
        return dict(store.delegations(now, keys))
    except CounterError as exc:
        return {"error": str(exc)}


def delegate_book(store: Store, payload: dict, keys: list[str], now: float, d: dict) -> dict:
    """Die Kinder dieses Aufrufs buchen (Aufrufer hält store.lock). Nicht sicher gebucht: Sperre ohne needs_grant, also
    ohne Karte, ohne pending und ohne verbrauchte Freigabe."""
    raw = payload.get("tool_input")
    spawns = delegate_spawns(raw if isinstance(raw, dict) else {})
    try:
        if spawns is None:
            raise CounterError("invalid form")
        if spawns:
            store.book_delegations(now, keys, spawns)
        return d
    except CounterError as exc:
        return {**d, "needs_grant": False, "result": "block", "reason": f"coding delegation: counter not booked ({exc})",
                "directive": {"action": "block", "message": "NuOrb cannot count subagents safely right now, so "
                              "delegate_task was blocked. Nothing was run."}}


@functools.lru_cache(maxsize=1)
def coding_uids() -> frozenset[int]:
    """uid des Coding-Gateways (NUORB_POLICY_CODING_USER, Standard hermescode). Nie root, nie der geschützte Benutzer
    (hermes): sonst bekäme das Sprach-Gateway den Coding-Modus. Unbekannt: leer (kein Coding-Modus)."""
    import pwd
    try:
        uid = pwd.getpwnam(CODING_USER).pw_uid
    except KeyError:
        return frozenset()
    sub = subject_ids()
    if uid == 0 or (sub and uid == sub[0]):
        return frozenset()
    return frozenset({uid})


def granter_uids() -> set[int]:
    """uid, die Freigaben erteilen darf (NUORB_POLICY_GRANTER, Standard nuorb). Nie der geschützte Benutzer und nie
    root. Unbekannter Benutzer: leere Menge (keine Freigabe möglich, fail closed)."""
    import pwd
    try:
        uid = pwd.getpwnam(GRANTER_USER).pw_uid
    except KeyError:
        return set()
    sub = subject_ids()
    if uid == 0 or (sub and uid == sub[0]):
        return set()
    return {uid}


def handle_grant(req, store: Store, peer: dict | None, *, granters: set[int], now: float | None = None) -> dict:
    """Anfrage auf dem Freigabe-Socket (ohne Socket testbar). peer: SO_PEERCRED (peer_info), Pflicht."""
    now = time.time() if now is None else now
    uid = (peer or {}).get("uid")
    log = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": "grant", "level": "-"}
    if not isinstance(uid, int) or uid not in granters:
        store.append_log({**log, "tool": "", "result": "grant-refused", "reason": f"peer uid {uid} may not grant",
                          "peer": peer or {}})
        return {"ok": False, "error": "this peer may not grant approvals"}
    if not isinstance(req, dict):
        return {"ok": False, "error": "request must be a JSON object"}
    op = req.get("op")
    if op == "ping":
        return {"ok": True, "pong": True, "protocol": PROTOCOL}
    if op == "revoke":
        done = store.revoke_grant(req.get("id"))
        store.append_log({**log, "tool": "", "result": "grant-revoked" if done else "grant-revoke-missing",
                          "reason": str(req.get("id"))[:40], "peer": peer})
        return {"ok": True, "revoked": done}
    if op == "pending":
        sess, rk = req.get("session"), req.get("rule_key")
        if sess is not None and not _short_text(sess):
            return {"ok": False, "error": "session must be a non-empty string"}
        if rk is not None and (not isinstance(rk, str) or not RULE_KEY_RE.fullmatch(rk)):
            return {"ok": False, "error": "rule_key must be the rule_key of a NuOrb card"}
        if not sess and not rk:
            return {"ok": False, "error": "session or rule_key is required"}
        items = store.list_pending(now, sess, rk)
        store.append_log({**log, "tool": "", "result": "pending-read", "peer": peer,
                          "reason": f"{len(items)} pending; " + ", ".join(i["args_sha256"][:16] for i in items[:10])})
        return {"ok": True, "pending": items}
    if op != "grant":
        return {"ok": False, "error": "unknown op"}
    try:
        g = store.add_grant(grant_request(req, now), now)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    except OSError as exc:
        return {"ok": False, "error": f"grant not stored ({exc.__class__.__name__})"}
    store.append_log({**log, "tool": g["tool"], "session": short_hash(g["session"]), "result": "grant-created",
                      "reason": f"grant {g['id']} task {g['task'][:60]} by {g['by']['kind']} {g['by']['id'][:60]} "
                                f"args {g['args_sha256'][:16]} ttl {int(g['expires'] - g['created'])} s"
                                + (" card" if g.get("rule_key") else ""),
                      "peer": peer})
    return {"ok": True, "grant": {k: g[k] for k in ("id", "session", "task", "tool", "args_sha256", "by", "created",
                                                     "expires", "rule_key") if k in g}}


def _unix_server(path: Path, handler_fn):
    """Unix-Socket-Server (Threads, MAX_CONNECTIONS, eine JSON-Zeile je Verbindung). handler_fn(req, peer) -> dict."""
    import socketserver

    class Handler(socketserver.StreamRequestHandler):
        timeout = 5

        def handle(self):
            try:
                line = self.rfile.readline(MAX_REQUEST + 1)
                if len(line) > MAX_REQUEST:
                    resp = {"ok": False, "error": "request too large"}
                else:
                    resp = handler_fn(json.loads(line or b"null"), peer_info(self.connection))
            except (ValueError, UnicodeError):
                resp = {"ok": False, "error": "request is not valid JSON"}
            except Exception as exc:   # nie abstürzen; der Client blockiert bei ok=false
                resp = {"ok": False, "error": f"internal error ({exc.__class__.__name__})"}
            try:
                self.wfile.write((json.dumps(resp) + "\n").encode())
            except OSError:
                pass

    class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        daemon_threads = True
        slots = threading.BoundedSemaphore(MAX_CONNECTIONS)

        def process_request(self, request, client_address):
            if not self.slots.acquire(blocking=False):   # überlastet: fail closed, kein weiterer Thread
                try:
                    request.settimeout(1)
                    request.sendall(b'{"ok": false, "error": "busy"}\n')
                except OSError:
                    pass
                self.shutdown_request(request)
                return
            try:
                super().process_request(request, client_address)
            except BaseException:
                self.slots.release()
                raise

        def process_request_thread(self, request, client_address):
            try:
                super().process_request_thread(request, client_address)
            finally:
                self.slots.release()

    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if stat.S_ISSOCK(os.lstat(path).st_mode):
            path.unlink()
    except FileNotFoundError:
        pass
    old = os.umask(0o111)   # Socket 0666: wer ihn erreicht, bestimmt der Ordner
    try:
        return Server(str(path), Handler)
    finally:
        os.umask(old)


def serve(sock_path: Path = SOCKET_PATH, store: Store | None = None, ready: threading.Event | None = None,
          stop: threading.Event | None = None, grant_path: Path | None = GRANT_SOCKET_PATH,
          granters: set[int] | None = None, coding_path: Path | None = CODING_SOCKET_PATH) -> None:
    store = store or Store()
    store.prepare()
    bad = untrusted_state(store)
    if bad:
        print(f"[nuorb-policyd] NOT starting: {bad}. Fix the owner of the policy state (nuorb-init).",
              file=sys.stderr, flush=True)
        raise SystemExit(1)

    srv = _unix_server(sock_path, lambda req, peer: handle(req, store, peer))
    extra = []
    # Hook-Socket für das Coding-Gateway: nur wenn sein Ordner da ist (Sandbox-Overlay aktiv, nuorb-init)
    if coding_path is not None and coding_path.parent.is_dir():
        try:
            csrv = _unix_server(coding_path, lambda req, peer: handle(req, store, peer))
        except OSError as exc:
            print(f"[nuorb-policyd] no coding socket ({exc.__class__.__name__}: {exc})", file=sys.stderr, flush=True)
        else:
            threading.Thread(target=csrv.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True).start()
            extra.append((csrv, coding_path))
            print(f"[nuorb-policyd] coding hooks on {coding_path} (mode coding for uid {sorted(coding_uids()) or 'none'})",
                  file=sys.stderr, flush=True)
    gsrv = None
    if grant_path is not None:
        allowed = granter_uids() if granters is None else set(granters)
        try:
            gsrv = _unix_server(grant_path, lambda req, peer: handle_grant(req, store, peer, granters=allowed))
        except OSError as exc:   # ohne Freigabe-Socket gibt es keine Freigaben: Karten wie bisher (fail closed)
            print(f"[nuorb-policyd] no grant socket ({exc.__class__.__name__}: {exc}), approvals only by card",
                  file=sys.stderr, flush=True)
        else:
            threading.Thread(target=gsrv.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True).start()
            print(f"[nuorb-policyd] grants on {grant_path} (granter uid {sorted(allowed) or 'none'})",
                  file=sys.stderr, flush=True)
    print(f"[nuorb-policyd] listening on {sock_path}", file=sys.stderr, flush=True)
    if ready:
        ready.set()
    last_expire = 0.0
    srv.timeout = 1
    try:
        while not (stop and stop.is_set()):
            srv.handle_request()
            if time.time() - last_expire > 600:
                store.expire(time.time())
                store.expire_grants(time.time())
                last_expire = time.time()
    finally:
        for xs, xp in extra:
            xs.shutdown()
            xs.server_close()
            with contextlib.suppress(OSError):
                xp.unlink()
        if gsrv is not None:
            gsrv.shutdown()
            gsrv.server_close()
            try:
                if grant_path is not None:   # gsrv gibt es nur mit grant_path
                    grant_path.unlink()
            except OSError:
                pass
        srv.server_close()
        try:
            sock_path.unlink()
        except OSError:
            pass


def untrusted_state(store: Store) -> str | None:
    """Der Zustand darf nicht von hermes schreibbar sein, sonst wären Marken und Protokoll fälschbar (H3)."""
    ids = subject_ids()
    for p in (store.marks.parent, store.marks, store.grants, store.grants / "used", store.pending):
        try:
            if writable_by_subject(os.stat(p), ids):
                return f"{p} is writable by {SUBJECT_USER}"
        except OSError as exc:
            return f"{p} not checkable ({exc.__class__.__name__})"
    return None


def clear_marks(state: Path = STATE) -> int:
    """Admin-Aktion: alle Marken löschen (z. B. nach einem Fehlalarm). Nicht über den Socket erreichbar."""
    return Store(state).clear()


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "serve":
        serve()
        return 0
    if cmd == "clear-marks":
        print(f"{clear_marks()} marks removed")
        return 0
    print("usage: nuorb_policyd.py serve | clear-marks", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
