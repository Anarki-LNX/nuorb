#!/usr/bin/env python3
"""NuOrb: Shell-Hook für Werkzeugaufrufe von Hermes (S5/S6), ab v0.7.8 nur noch ein schlanker Client.

Hermes ruft dieses Skript als Shell-Hook auf (config.yaml, hooks.pre_tool_call und hooks.post_tool_call, eingetragen
von nuorb_common.apply_tools_policy). Eingabe auf stdin: das JSON von Hermes (tool_name, tool_input, session_id,
extra ...). Der Client reicht es unverändert an den Policy-Dienst (nuorb_policyd.py, eigener Benutzer, Unix-Socket)
weiter und gibt dessen Anweisung aus. Entscheidungen, Marken und Protokoll liegen nur im Dienst (H3): dieses Skript
läuft als hermes und hat nichts, was das Modell fälschen könnte.

Ausfallsicher:
  pre:  Dienst nicht erreichbar, Zeitüberschreitung, kaputte oder unerwartete Antwort -> Block-JSON auf stdout und
        Exit-Code 2. Hermes blockiert bei Exit 2 auf pre_tool_call immer (H:agent/shell_hooks.py:598-604) und mit
        fail_closed zusätzlich bei jedem anderen Fehler, Timeout oder unlesbarer Ausgabe (H:agent/shell_hooks.py:
        588-620). Das Plugin nuorb_guard blockiert, wenn dieser Hook gar nicht registriert ist.
  post: Fehler -> Meldung auf stderr, Exit 1 (Hermes protokolliert und macht weiter, H:agent/shell_hooks.py:43-44).
        Die Sitzung ist trotzdem markiert: der Dienst setzt die Marke für Quellen fremder Inhalte schon im pre-Aufruf.

Zusätzlich schickt der Client die in der Konfiguration eingetragenen Ziele (Gehirn, MCP, Smart Home) mit, denn
config.yaml und smarthome.env kann nur hermes lesen. Diese Liste ist so vertrauenswürdig wie config.yaml (also nicht
gegenüber einem Terminal im erweiterten Modus); interne Dienste auf Loopback gibt sie nie frei (siehe Dienst).

Für das Admin-Panel bleiben parse_rules und load_rules hier importierbar (Prüfung und Anzeige von rules.json).

Aufruf:  nuorb_policy.py pre|post
"""
from __future__ import annotations

import json
import os
import socket
import sys
from pathlib import Path
from typing import Any

# python -I nimmt den Ordner des Skripts nicht in sys.path auf; der Dienst liegt daneben (im Image, nur root schreibt)
sys.path.insert(0, str(Path(__file__).resolve().parent))
from nuorb_policyd import (LEVELS, RULES_FILE, URL_RE, DEFAULT_PORT, is_effect, is_source,  # noqa: E402,F401
                           load_rules, parse_rules, args_hash, GRANT_SOCKET_PATH)

DATA = Path(os.environ.get("HERMES_HOME", "/opt/data"))
SOCKET_PATH = os.environ.get("NUORB_POLICY_SOCKET", "/run/nuorb-policy/policy.sock")
TIMEOUT = float(os.environ.get("NUORB_POLICY_TIMEOUT", "6"))   # Hook-Timeout in config.yaml: 10 s
MAX_INPUT = 1024 * 1024
MAX_ANSWER = 256 * 1024
ACTIONS = ("block", "approve", "modify")
BLOCK_EXIT = 2   # H:agent/shell_hooks.py:41 BLOCK_EXIT_CODE


def configured_targets() -> list[list]:
    """(host, port) aus der Hermes-Konfiguration und dem Smart-Home-Zugang, Port aus dem Schema, wenn keiner dasteht."""
    out = set()
    for f in (DATA / "config.yaml", DATA / "smarthome.env"):
        try:
            text = f.read_text(encoding="utf-8")[:512 * 1024]
        except (OSError, UnicodeError):
            continue
        for scheme, host, port in URL_RE.findall(text):
            p = int(port) if port else DEFAULT_PORT.get(scheme.lower(), 0)
            if p <= 65535:
                out.add((host.strip("[]"), p))
    return [list(t) for t in sorted(out)][:200]


def ask(request: dict, path: str = SOCKET_PATH, timeout: float = TIMEOUT) -> dict:
    """Eine Anfrage an den Dienst. Wirft OSError/ValueError bei jedem Problem."""
    data = (json.dumps(request, ensure_ascii=False, default=str) + "\n").encode()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(path)
        s.sendall(data)
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
            if len(buf) > MAX_ANSWER:
                raise ValueError("answer too large")
    answer = json.loads(buf.decode("utf-8"))
    if not isinstance(answer, dict):
        raise ValueError("answer is not an object")
    return answer


def grant(*, session: str, task: str, tool: str, args: dict, by_kind: str, by_id: str, ttl: int | None = None,
          rule_key: str | None = None, path: str | None = None, timeout: float = 5.0) -> dict:
    """Freigabe für genau einen Werkzeugaufruf erteilen (PK7). Nur als nuorb (Panel, Aufgabenverwaltung) aufrufen;
    der Dienst prüft den Aufrufer per SO_PEERCRED. args: tool_input genau wie Hermes ihn übergibt (Hash im Dienst).
    by_kind: "device" | "admin". Rückgabe: {"id", "session", "task", "tool", "args_sha256", "by", "created",
    "expires"}. Fehler: OSError (Dienst nicht erreichbar) oder ValueError (abgelehnt, Grund im Text).
    rule_key: Karten-Freigabe für genau den ausstehenden Aufruf dieser NuOrb-Karte (siehe pending): pre verbraucht sie
    nie, der post-Aufruf nach Hermes' „once“ entwertet sie."""
    req: dict[str, Any] = {"op": "grant", "session": session, "task": task, "tool": tool, "args": args,
           "by": {"kind": by_kind, "id": by_id}}
    if ttl is not None:
        req["ttl"] = ttl
    if rule_key is not None:
        req["rule_key"] = rule_key
    answer = ask(req, path or str(GRANT_SOCKET_PATH), timeout)
    if not answer.get("ok") or not isinstance(answer.get("grant"), dict):
        raise ValueError(str(answer.get("error") or "grant refused"))
    return answer["grant"]


def pending(*, session: str | None = None, rule_key: str | None = None, path: str | None = None,
            timeout: float = 5.0) -> list[dict]:
    """Ausstehende Aufrufe zu NuOrb-Karten (nur nuorb): [{"session", "tool", "args", "args_too_large", "args_sha256",
    "rule_key", "t"}]. args können Geheimnisse enthalten: nicht protokollieren."""
    req: dict = {"op": "pending"}
    if session is not None:
        req["session"] = session
    if rule_key is not None:
        req["rule_key"] = rule_key
    answer = ask(req, path or str(GRANT_SOCKET_PATH), timeout)
    if not answer.get("ok") or not isinstance(answer.get("pending"), list):
        raise ValueError(str(answer.get("error") or "pending refused"))
    return answer["pending"]


def revoke_grant(grant_id: str, *, path: str | None = None, timeout: float = 5.0) -> bool:
    """Offene Freigabe zurückziehen (Ablehnen, Abbruch der Aufgabe). True, wenn sie noch offen war."""
    answer = ask({"op": "revoke", "id": grant_id}, path or str(GRANT_SOCKET_PATH), timeout)
    if not answer.get("ok"):
        raise ValueError(str(answer.get("error") or "revoke refused"))
    return bool(answer.get("revoked"))


def valid_directive(d) -> bool:
    """Nur Anweisungen in genau der Form, die Hermes versteht (H:agent/shell_hooks.py:653-673)."""
    if d is None:
        return True
    if not isinstance(d, dict) or d.get("action") not in ACTIONS:
        return False
    if d["action"] == "block":
        return isinstance(d.get("message"), str) and bool(d["message"].strip())
    if d["action"] == "approve":
        return isinstance(d.get("message"), str) and isinstance(d.get("rule_key"), str)
    return isinstance(d.get("args"), dict)


def fail(event: str, why: str) -> int:
    if event == "pre":
        print(json.dumps({"action": "block", "message": f"NuOrb: the safety service is not available ({why}), so the "
                          "tool call was blocked. Nothing was run. Restart NuOrb if this persists."}))
        print(f"[nuorb-policy] pre blocked: {why}", file=sys.stderr)
        return BLOCK_EXIT
    print(f"[nuorb-policy] post not recorded: {why}. The session was already marked before the call when it "
          "could read outside content.", file=sys.stderr)
    return 1


def run(event: str, raw: str, path: str = SOCKET_PATH, timeout: float = TIMEOUT) -> tuple[str, int]:
    """Kern des Clients (testbar): Rückgabe (stdout, Exit-Code)."""
    import io
    from contextlib import redirect_stdout
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = _run(event, raw, path, timeout)
    return buf.getvalue(), code


def _run(event: str, raw: str, path: str, timeout: float) -> int:
    if len(raw) > MAX_INPUT:
        return fail(event, "hook input too large")
    try:
        payload = json.loads(raw or "{}")
    except ValueError:
        return fail(event, "hook input is not JSON")
    if not isinstance(payload, dict):
        return fail(event, "hook input is not an object")
    try:
        answer = ask({"op": event, "payload": payload, "targets": configured_targets()}, path, timeout)
    except socket.timeout:
        return fail(event, "timeout")
    except (OSError, ValueError, UnicodeError) as exc:
        return fail(event, exc.__class__.__name__)
    if answer.get("ok") is not True:
        return fail(event, str(answer.get("error") or "service error")[:200])
    directive = answer.get("directive")
    if not valid_directive(directive):
        return fail(event, "unexpected answer")
    if event == "pre" and directive:
        print(json.dumps(directive))
    return 0


def main() -> int:
    event = sys.argv[1] if len(sys.argv) > 1 else ""
    if event not in ("pre", "post"):
        print("usage: nuorb_policy.py pre|post", file=sys.stderr)
        return 2
    try:
        raw = sys.stdin.read(MAX_INPUT + 1)
    except (OSError, UnicodeError):
        return fail(event, "cannot read hook input")
    return _run(event, raw, SOCKET_PATH, TIMEOUT)


if __name__ == "__main__":
    sys.exit(main())
