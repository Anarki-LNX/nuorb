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
  NUORB_POLICY_PROTECTED_PORTS  interne Dienste auf Loopback, nie freigebbar  8642,8443,8444

Protokoll auf dem Socket: eine JSON-Zeile hin, eine JSON-Zeile zurück.
  {"op": "pre"|"post", "payload": <Hook-Payload von Hermes>, "targets": [[host, port], ...]}
  {"op": "ping"}
  Antwort: {"ok": true, "directive": null | {"action": ...}} oder {"ok": false, "error": "..."}

Die Entscheidungslogik (decide, rules_state, home_targets, ...) besteht aus reinen Funktionen ohne Socket und
ohne Dateizugriff und ist so direkt testbar (tests/test_policyd.py).

Aufruf:  nuorb_policyd.py serve        (als nuorbpol, vor dem Hermes-Gateway starten)
         nuorb_policyd.py clear-marks  (Admin-Aktion, als nuorbpol oder root, nie über den Socket)
"""
from __future__ import annotations

import fnmatch
import functools
import hashlib
import ipaddress
import json
import os
import re
import socket
import stat
import sys
import threading
import time
from pathlib import Path

SOCKET_PATH = Path(os.environ.get("NUORB_POLICY_SOCKET", "/run/nuorb-policy/policy.sock"))
RULES_FILE = Path(os.environ.get("NUORB_POLICY_RULES", "/opt/nuorb-policy/rules.json"))
MODE_FILE = RULES_FILE.with_name("mode.json")
STATE = Path(os.environ.get("NUORB_POLICY_STATE", "/opt/nuorb-policy/state"))
MARKS = STATE / "marks"
LOG_FILE = STATE / "log.jsonl"
SUBJECT_USER = os.environ.get("NUORB_POLICY_SUBJECT", "hermes")
# Interne Dienste auf Loopback (Hermes-API mit Freigabe-Endpunkt, Oberfläche, Admin): Standardports plus die Ports
# aus der Container-Umgebung (der Testcontainer nutzt 19642/19443/19444)
PROTECTED_PORTS = frozenset(int(p) for p in ",".join([
    os.environ.get("NUORB_POLICY_PROTECTED_PORTS", "8642,8443,8444"),
    *(os.environ.get(k, "") for k in ("HERMES_API_PORT", "UI_PORT", "ADMIN_PORT"))]).split(",") if p.strip().isdigit())

PROTOCOL = 1
MARK_TTL = 24 * 3600
LOG_MAX = 5 * 1024 * 1024
MAX_REQUEST = 1024 * 1024        # größere Payloads: abgelehnt (pre blockiert dann)
MAX_SCAN = 256 * 1024            # so viel Argumenttext wird nach Heimnetz-Zielen durchsucht
LEVELS = ("allow", "confirm", "confirm_after_outside", "deny")
RULE_FIELDS = {"match", "level", "timeout", "outside", "note"}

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
    # Bewusst nicht markierend (Restrisiko, siehe Bericht): Ausgaben von Shell und Python. Sonst bräuchte im
    # erweiterten Modus jeder zweite Befehl eine Karte. Diese Werkzeuge gibt es nur im erweiterten Modus.
    "terminal", "process_manage", "execute_code",
})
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

SECRET_KEY = re.compile(r"(token|key|pass|secret|auth|cookie)", re.I)
SECRET_VAL = re.compile(r"(sk-[A-Za-z0-9_-]{8,}|Bearer\s+\S+|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_.-]+)")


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


def is_source(tool: str, args: dict) -> bool:
    """Kann das Ergebnis fremden Text enthalten? Default-deny: unbekannte Werkzeuge ja."""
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
    except ValueError as exc:
        return {"rules": [], "status": "broken", "degraded": True, "problem": f"rules.json is not valid JSON ({exc.msg})"}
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
    extra = payload.get("extra") if isinstance(payload.get("extra"), dict) else {}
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
    extra = payload.get("extra") if isinstance(payload.get("extra"), dict) else {}
    if not isinstance(sid, str) or not sid.strip():
        return "no session"
    if sid.startswith("cron_"):
        return "cron run"
    if isinstance(extra.get("kanban_task_id"), str) and extra["kanban_task_id"].strip():
        return "kanban worker"
    return None


def decide(event: str, payload: dict, *, rules: dict, mode: str, mark: dict | None, targets: set,
           now_ns: int, resolver=resolve) -> dict:
    """Entscheidung für einen Hook-Aufruf. Reine Funktion: kein Socket, keine Dateien (bis auf DNS über resolver).

    rules: Ergebnis von rules_state(), mode: "narrow" | "extended" (alles andere zählt als narrow), mark: bestehende
    Marke der Sitzung/Unterhaltung (dict mit "tool") oder None, targets: erlaubte (host, port) aus der Konfiguration.
    Rückgabe: {"directive": None|dict, "set_mark": bool, "level": str, "result": str, "reason": str}.
    set_mark: der Aufruf liest (oder kann lesen) fremden Inhalt; die Marke wird VOR der Ausführung gesetzt, nicht
    erst im post-Hook (M2: fällt post aus, bleibt die Sitzung trotzdem markiert)."""
    tool = payload.get("tool_name")
    raw_args = payload.get("tool_input")
    args: dict = raw_args if isinstance(raw_args, dict) else {}
    narrow = mode != "extended"

    def out(directive, result, reason="", level="-", set_mark=False):
        return {"directive": directive, "set_mark": set_mark, "level": level, "result": result, "reason": reason}

    def block(msg, reason, level="-"):
        return out({"action": "block", "message": msg}, "block", reason, level)

    if not isinstance(tool, str) or not tool.strip():
        return block("NuOrb: tool call without a tool name, refused.", "malformed payload") if event == "pre" else out(
            None, "ignored", "malformed payload")
    rule = rule_for(tool, rules["rules"])
    level = rule["level"] if rule else default_level(tool)
    effect = is_effect(tool)
    if rules.get("degraded") and effect and level in ("allow", "confirm_after_outside"):
        level = "confirm"   # M3: Regeln kaputt oder manipuliert, Wirkung nie ohne Bestätigung
    source = is_source(tool, args) or bool(rule and rule.get("outside") is True)

    if event == "post":
        return out(None, "marked" if source else "seen", "outside content read" if source else "", level, source)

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
    if need:
        if alone:
            return out({"action": "block", "message": f"NuOrb: {tool} needs a confirmation, but nobody is present to "
                        f"give it ({alone}). Nothing was run."}, "block", f"unattended ({alone}), confirmation impossible",
                       level)
        if confirm_reason:
            why = confirm_reason
        elif rules.get("degraded"):
            why = "NuOrb's tool rules are damaged or not trustworthy, so this action needs your confirmation."
        elif level == "confirm_after_outside":
            why = f"After reading outside content ({(mark or {}).get('tool')}), this action needs your confirmation."
        else:
            why = "NuOrb's tool rules ask for your confirmation for this action."
        return out({"action": "approve", "message": why, "rule_key": f"nuorb:{tool}:{now_ns}"}, "confirm", why, level,
                   source)
    limit = rule.get("timeout") if rule else None
    if limit and "timeout" in TIMEOUT_ARG.get(tool, ()):
        cur = args.get("timeout")
        if not isinstance(cur, (int, float)) or isinstance(cur, bool) or cur > limit:
            return out({"action": "modify", "args": {**args, "timeout": limit}}, "modify", f"timeout capped to {limit} s",
                       level, source)
    return out(None, "allow", "outside content may be read" if source else "", level, source)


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
    e = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event, "tool": tool,
         "session": short_hash(str(payload.get("session_id") or "")),
         "level": d["level"], "result": d["result"], "reason": str(d["reason"])[:300]}
    args = payload.get("tool_input")
    if event == "pre" and isinstance(args, dict) and args:
        e["args"] = json.dumps(redact(args), ensure_ascii=False)[:300]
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
        self._lkg_lock = threading.Lock()
        self._lkg: list[dict] | None = None        # None = noch nicht geladen

    def prepare(self) -> None:
        self.marks.mkdir(parents=True, exist_ok=True, mode=0o750)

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
    if op not in ("pre", "post"):
        return {"ok": False, "error": "unknown op"}
    payload = req.get("payload")
    if not isinstance(payload, dict):
        payload = {}
    now = time.time() if now is None else now
    rules = store.effective_rules(read_rules(rules_path))
    mode = read_mode(mode_path)
    keys = session_keys(payload)
    try:
        prefetch_dns(payload)   # DNS vor dem Lock: ein langsamer Name hält keine andere Entscheidung auf
    except DnsTimeout:
        return {"ok": False, "error": "address lookup too slow or too many names"}
    with store.lock:
        mark = store.marked(keys, now)
        d = decide(op, payload, rules=rules, mode=mode, mark=mark, targets=valid_targets(req.get("targets")),
                   now_ns=time.time_ns())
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


def serve(sock_path: Path = SOCKET_PATH, store: Store | None = None, ready: threading.Event | None = None,
          stop: threading.Event | None = None) -> None:
    import socketserver

    store = store or Store()
    store.prepare()
    bad = untrusted_state(store)
    if bad:
        print(f"[nuorb-policyd] NOT starting: {bad}. Fix the owner of the policy state (nuorb-init).",
              file=sys.stderr, flush=True)
        raise SystemExit(1)

    class Handler(socketserver.StreamRequestHandler):
        timeout = 5

        def handle(self):
            try:
                line = self.rfile.readline(MAX_REQUEST + 1)
                if len(line) > MAX_REQUEST:
                    resp = {"ok": False, "error": "request too large"}
                else:
                    resp = handle(json.loads(line or b"null"), store, peer_info(self.connection))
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

    sock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if stat.S_ISSOCK(os.lstat(sock_path).st_mode):
            sock_path.unlink()
    except FileNotFoundError:
        pass
    old = os.umask(0o111)   # Socket 0666: wer ihn erreicht, bestimmt der Ordner (nuorbpol:hermes 0750)
    try:
        srv = Server(str(sock_path), Handler)
    finally:
        os.umask(old)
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
                last_expire = time.time()
    finally:
        srv.server_close()
        try:
            sock_path.unlink()
        except OSError:
            pass


def untrusted_state(store: Store) -> str | None:
    """Der Zustand darf nicht von hermes schreibbar sein, sonst wären Marken und Protokoll fälschbar (H3)."""
    ids = subject_ids()
    for p in (store.marks.parent, store.marks):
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
