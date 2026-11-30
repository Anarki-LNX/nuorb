#!/usr/bin/env python3
"""NuOrb-Server (Docker): LLM-Proxy für Coding-Runtime und Hintergrunddienste (A10-06, M12-12; Entwurf, noch nicht
als s6-Dienst eingebunden).

Wozu: Die Coding-Runtime (zweites Hermes-Gateway, später Agenten im Task-Modul) soll die zentral im Panel
eingerichteten Anbieter nutzen, ohne selbst Schlüssel zu kennen und ohne eine zweite Modellverwaltung. Der Proxy
spricht nach innen OpenAI Chat Completions (/v1/models, /v1/chat/completions, mit Stream) und
  * löst Modell-Aliase nuorb/<rolle> über die Routing-Regeln des Panels auf (providers.ROLES, routing.json):
    Modellrouting auch für Rollen, die Hermes selbst nicht kennt (coding, architecture, security_review, tests,
    docs, background …),
  * hängt den Schlüssel des Anbieters erst hier an (aus .env bzw. dem Eintrag des lokalen Gehirns); was der Client
    an Kopfzeilen schickt, geht nie weiter,
  * lässt Cloud-Ziele nur für Clients zu, denen das bei der Ausgabe ausdrücklich erlaubt wurde, und nie für
    sensible Anfragen (vertrauliche lokale Daten bleiben lokal, Masterauftrag §13). Nicht sensibel ist eine Anfrage
    nur, wenn „X-NuOrb-Sensitive“ fehlt oder genau einmal mit dem Wert 0 vorkommt und weder der Client noch die Rolle
    auf „immer sensibel“ steht (sensitive: true, vom Client nicht abschaltbar),
  * zählt Token je Client, Rolle und Ziel (usage aus der Antwort, im Stream per stream_options.include_usage;
    fehlt sie oder ist sie unplausibel: Schätzung Bytes/4, als geschätzt markiert) und setzt Tagesbudgets durch. Vor
    jedem Versuch reserviert er eine Anfrage und die geschätzten Token und Kosten der Eingabe, danach rechnet er ab.
    Jeder gesendete Versuch zählt, auch bei Abbruch oder Ausnahme. Nicht gesendete zählen nie (Review 3b X6). Wer oft
    vergeblich anfragt, wird kurz gebremst (MAX_UNSENT). Protokoll append-only als JSON-Zeilen (usage.jsonl, 0600), nie mit Inhalten.

Modellrouting je Rolle (M13-01, M13-03, M32-02, M32-05): routes.json im Proxy-Zustand (0600, fd-basiert wie
clients.json, Panel: /api/llm-clients/routing). Je Rolle optional primary {target, model}, fallback (bis 3 Ziele)
, allow_cloud und sensitive; dazu optional prices (je Ziel und Modell, Preis je 1 Mio. Token, nur was der Betreiber einträgt),
currency und limits (parallel_global, parallel_client, parallel_cloud). Ohne routes.json bzw. ohne Eintrag für
eine Rolle gilt die Panel-Regel aus routing.json (ohne Fallback und ohne Cloud-Freigabe der Rolle). Regeln:
  * ein Cloud-Ziel nur, wenn der Client (allow_cloud bei der Ausgabe) UND die Rolle (allow_cloud in routes.json) es
    erlauben und die Anfrage nicht sensibel ist. Das gilt für jedes Ziel der Kette, also auch für Fallbacks. Modelle
    mit Cloud-Kennung von Ollama („-cloud“, „:cloud“) zählen wie ein Cloud-Ziel,
  * Fallback nur vor dem ersten Byte an den Client (Verbindungsfehler, HTTP 5xx, 408/409/425/429),
  * jede Antwort nennt Rolle, Route und Grund (X-NuOrb-Role, X-NuOrb-Route, X-NuOrb-Route-Reason; Fehler auch im
    Feld „nuorb“), jede Zeile in usage.jsonl ebenso (route, reason, reason_text),
  * Kostenbudget (cost_day je Client) nur mit Preisen: Cloud-Ziele ohne Preis werden dann nicht benutzt. Ein
    eingetragener Preis ist die Untergrenze, Beträge verschiedener Währungen werden nie addiert. Keine
    Kostengarantie: Die Länge der Antwort ist vorher unbekannt.

Zieladressen (Review Welle 3, W1): config.yaml gehört hermes, ihre Adressen sind darum nicht vertrauenswürdig. Für
„local“ und alle eigenen Endpunkte (ep:…) gilt nur die Adresse, die der Admin im Panel bestätigt hat („KI-Zugänge“,
„Zieladressen“), gespeichert in targets.json im Proxy-Zustand (Regeln wie routes.json):
  {"schema": 1, "targets": {"local": {"url": "http://192.168.1.50:11434/v1", "cloud": false, "owner": null,
                                      "peer": null, "key": "<Fingerabdruck>", "confirmed": 1764500000}}}
  * Nichts wird automatisch aus config.yaml übernommen. Fehlt die Bestätigung oder weicht die Adresse ab, antwortet
    der Proxy mit 503 und sendet nichts, auch keinen Schlüssel (ein bestätigtes Fallback-Ziel darf antworten).
  * Vor jedem Versuch wird der Name einmal aufgelöst. Alle IPs müssen zur bestätigten Einstufung passen
    (providers.ip_kind), verbunden wird genau zu einer geprüften IP. Host-Kopfzeile, SNI und Zertifikatsprüfung
    bleiben beim Namen.
  * Zeigt die Adresse auf diesen Server (Loopback oder eigene IP): Ports von NuOrb sind gesperrt, und der Lauscher
    muss denselben Benutzern gehören wie bei der Bestätigung (owner, uids), nie hermes oder einem anderen Benutzer
    von NuOrb. Geprüft wird vor dem Verbinden und danach noch einmal. Danach muss die Gegenstelle genau dieser
    Verbindung von einem bestätigten Benutzer angenommen worden sein (peer, Review 3b X3), erst dann wird gesendet.
    owner und peer dürfen sich unterscheiden: Bei nginx oder Socket-Aktivierung gehört der Lauscher root.
  * Auch der Schlüssel ist gebunden (key, Review 3b X7), denn er liegt in Dateien von hermes. Gespeichert ist nur ein
    HMAC mit einem geheimen Wert von nuorb (fingerprint.key). Ein getauschter Schlüssel liefe über ein fremdes Konto,
    darum brauchen auch die festen Cloud-Anbieter eine Bestätigung. Ist der Schlüssel anders: 503.
  * Cloud-Modelle hinter einem lokalen Ollama erkennt der Proxy nur am Namen.
  * Nicht prüfbar ist ein Dienst auf einem anderen Rechner oder in einem anderen Container. Ohne https kann ihn dort
    jeder nachahmen, der dessen Adresse im Netz übernimmt.

Umgebungsvariablen wie HTTP_PROXY und SSL_CERT_FILE gelten für kein Ziel (trust_env=False).

Clients bekommen ein eigenes Token (clients.json speichert nur SHA-256). Erlaubt sind nur die Felder von Chat
Completions, die Hermes und übliche Agenten brauchen (CHAT_FIELDS); Unbekanntes wird abgelehnt (fail closed).
Weiterleitungen werden nicht verfolgt, Antworten von Fehlern gekürzt und ohne Schlüssel zurückgegeben.

Phase 1 unterstützt Ziele mit OpenAI-kompatiblem Chat-Completions-Weg: OpenAI, OpenRouter, DeepSeek, Mistral,
Gemini (deren OpenAI-kompatibler Weg /v1beta/openai), eigene Endpunkte, lokales Gehirn. Anthropic nicht (nur nativ
über Hermes); Responses API nicht (Hermes nutzt sie für OpenAI selbst).

hermes kann den Dateidienst anhalten und config.yaml beliebig füllen (Review 3b X5). Gelesen wird darum in eigenen
Threads mit Frist, und aus config.yaml nur der Knotenbaum von providers: Aliase und Merge-Schlüssel werden nie
ausgeklappt.

Datenquellen über einen Resolver: im Image HfsResolver (config.yaml und .env gehören hermes, gelesen NUR über den
Hermes-Dateidienst nuorb-hfs, lesend wie das Panel), routing.json aus dem Admin-Bereich von nuorb; in Tests Dateien.

Betrieb (Entscheidung des Leads): s6-Dienst nuorb-llmproxy, als nuorb ohne Fähigkeiten, umask 027, nur 127.0.0.1,
Port LLMPROXY_PORT (nuorb-env, Standard 8650, im Test 19650). Ohne Clients startet er und lehnt alles mit 401 ab.
Grenze: GENAU EIN Prozess. Die Tageszähler leben im Prozess (beim Start aus usage.jsonl aufgebaut); zwei Prozesse
würden das Budget nicht teilen. clients.json liest er bei jeder Anfrage neu: Widerruf wirkt sofort.

Übergabe an das Coding-Gateway (hermescode), Schnittstelle für dessen Agenten:
  1. Token ausgeben mit Übergabe, ohne Anzeige:
       python3 -I /opt/nuorb/app/nuorb_llmproxy.py issue coding --roles coding,architecture,tests,docs \
         --handoff [--allow-cloud] [--tokens-day N] [--requests-day N]
     (oder im Panel „KI-Zugänge“ mit „An das Coding-Gateway übergeben“). Ausgabe: Client-ID und Pfad, nie das Token.
  2. Datei: /opt/nuorb-state/llmproxy-out/<name>.token, eine Zeile, 0640 nuorb:hermescode. Der Ordner legt
     nuorb-init an (nuorb:hermescode 2750), nur wenn es die Gruppe hermescode gibt. hermes liest dort nichts.
  3. Das Coding-Gateway liest die Datei beim Start (z. B. im run-Skript: NUORB_PROXY_API_KEY=$(cat …)) und nutzt in
     seiner config.yaml einen Eintrag providers.nuorb-proxy {name: NuOrb, api: http://127.0.0.1:8650/v1,
     key_env: NUORB_PROXY_API_KEY} mit model.provider custom:nuorb-proxy und Modellnamen nuorb/<rolle>.
  4. Vor der ersten Anfrage bestätigt der Admin im Panel die Adresse des Ziels („KI-Zugänge“, „Zieladressen“).
  5. Widerruf: revoke <id> (oder Panel). Die Übergabedatei bleibt liegen, das Token gilt aber nicht mehr; eine neue
     Ausgabe mit demselben Namen ersetzt sie atomar.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import errno
import fcntl
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import secrets
import socket
import stat
import sys
import threading
import time
import urllib.parse
from collections import deque
from collections.abc import Callable
from typing import Any
from dataclasses import dataclass, field

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # mit python -I fehlt der Skriptordner
import nuorb_fsops as fs  # noqa: E402

SCHEMA = 1
STATE = os.environ.get("NUORB_LLMPROXY_DIR") or (os.environ.get("NUORB_STATE_ROOT", "/opt/nuorb-state")
                                                 + "/nuorb/llmproxy")
ADMIN_DIR = os.environ.get("NUORB_ADMIN_DIR", "/opt/nuorb/admin")   # dort liegt providers.py
LOCAL_PROVIDER = os.environ.get("NUORB_LOCAL_PROVIDER", "pc-ollama")
HANDOFF_DIR = os.environ.get("NUORB_LLMPROXY_OUT") or (os.environ.get("NUORB_STATE_ROOT", "/opt/nuorb-state")
                                                       + "/llmproxy-out")
PORT = int(os.environ.get("LLMPROXY_PORT") or 8650)
MAX_BODY = 4 << 20
MAX_RESP = 32 << 20
CONNECT_TIMEOUT = 10.0
READ_TIMEOUT = 300.0                # je Lesevorgang
TOTAL_TIMEOUT = 900.0               # Gesamtfrist einer Anfrage nach dem Body, über alle Versuche samt Antwort (W6)
BODY_TIMEOUT = 30.0                 # so lange darf der Client für den ganzen Body brauchen (W8)
RESOLVE_TIMEOUT = 5.0
PLAN_TIMEOUT = 10.0                 # Lesen von config.yaml und .env über den Dateidienst samt Routenwahl (X5)
CHECK_TTL = 600                     # so lange gilt die Kennung einer angezeigten Zieladresse (Sekunden, Y3)
CHECK_SECRET = secrets.token_bytes(32)   # nur im Speicher des Panels: nach einem Neustart die Seite neu laden
PEER_WAIT = 5.0                     # so lange darf der Dienst brauchen, um die Verbindung anzunehmen (X3)
LOCK_FILE = ".lock"
LOCK_TIMEOUT = 5.0                  # so lange wartet eine Änderung am Zustand auf eine andere, danach Conflict (Y1)
# Grenze für config.yaml und .env (Review 3c Y2). Vorgeschlagen waren etwa 128 kB, aber schon die Vorlage von Hermes
# v0.23.4 (cli-config.yaml.example) hat 133735 Bytes, fast nur Kommentare. Darum 256 KiB, wie im Panel (CONFIG_MAX).
MAX_CONFIG = 256 << 10
MAX_UNSENT = 30                     # nicht gesendete Anfragen je Client in UNSENT_WINDOW Sekunden, danach 429 (X6)
UNSENT_WINDOW = 60.0
MAX_ERR = 64 << 10                  # so viel wird von einer Fehlerantwort gelesen (ausgegeben werden höchstens 2000 Zeichen)
MAX_LINE = 1 << 20                  # längste Zeile im Stream, in der nach usage gesucht wird
MAX_COUNT = 10**9                   # größere Tokenzahlen gelten als unplausibel
CLIENTS_FILE = "clients.json"
USAGE_FILE = "usage.jsonl"
ALIAS_PREFIX = "nuorb/"
UNSUPPORTED = {"anthropic": "Anthropic nur nativ über Hermes, nicht im Proxy"}
# Chat-Completions-Felder, die weitergehen. model setzt der Proxy, stream_options auch.
CHAT_FIELDS = {"messages", "tools", "tool_choice", "parallel_tool_calls", "temperature", "top_p", "max_tokens",
               "max_completion_tokens", "stream", "stream_options", "stop", "seed", "n", "response_format",
               "presence_penalty", "frequency_penalty", "reasoning_effort", "model", "user", "logit_bias"}
_CLIENT_ID = re.compile(r"c_[0-9a-f]{12}")
# Modellrouting je Rolle (M13-01) und Grenzen (M32-02, M32-05), Datei routes.json im Proxy-Zustand
ROUTES_FILE = "routes.json"
TARGETS_FILE = "targets.json"       # vom Admin bestätigte Zieladressen (Review W1)
FINGERPRINT_FILE = "fingerprint.key"   # geheimer Wert für die Fingerabdrücke der Schlüssel (Review 3b X7)
MAX_ROUTE_FALLBACK = 3
MAX_PARALLEL = 256
# Standard ohne routes.json: großzügig, verhindert aber unkontrollierte Parallelität (vor allem in der Cloud)
DEFAULT_LIMITS = {"parallel_global": 16, "parallel_client": 4, "parallel_cloud": 4}
# Antworten der Gegenstelle, bei denen das nächste Ziel der Kette versucht wird (sonst: Fehler an den Client)
RETRY_STATUS = {408, 409, 425, 429}
_TARGET_RE = re.compile(r"[a-z][a-z0-9\-]{1,30}|ep:[a-z][a-z0-9\-]{1,30}")
_CURRENCY_RE = re.compile(r"[A-Z]{3}")
# Währung von usage.cost, soweit bekannt. Sonst ist die Angabe mit keinem Preis vergleichbar (Review W5).
COST_CURRENCY = {"openrouter": "USD"}
# Ports von NuOrb selbst, nie ein Ziel auf diesem Server. Dieselbe Liste wie nuorb_policyd.PROTECTED_PORTS
PROTECTED_DEFAULT = "8642,8643,8443,8444,8650,8178"
PROTECTED_PORTS = frozenset(int(x) for x in ",".join([
    PROTECTED_DEFAULT, os.environ.get("NUORB_POLICY_PROTECTED_PORTS", ""), str(PORT),
    *(os.environ.get(k, "") for k in ("HERMES_API_PORT", "UI_PORT", "ADMIN_PORT", "LLMPROXY_PORT",
                                      "STT_ROUTER_PORT"))]).split(",") if x.strip().isdigit())
# Benutzer im Container: Lauscht einer davon auf einer Zieladresse, wird nie gesendet
SERVICE_USERS = ("hermes", "hermescode", "nuorb", "nuorbpol")
PANEL_HINT = "Im Panel unter „KI-Zugänge“ bei „Zieladressen“ die Adresse prüfen und bestätigen"
PROVIDER_FIELDS = ("name", "api", "base_url", "api_key", "key_env")
# Eigene kleine Pools (Review 3b X5): Hängt der Dateidienst oder eine Namensauflösung, sind höchstens diese Threads
# belegt, nie die Ereignisschleife oder der gemeinsame Pool. Wer keinen Platz bekommt, läuft in die Frist (503).
PLAN_POOL = concurrent.futures.ThreadPoolExecutor(4, "llmproxy-plan")
DNS_POOL = concurrent.futures.ThreadPoolExecutor(4, "llmproxy-dns")
PEER_POOL = concurrent.futures.ThreadPoolExecutor(16, "llmproxy-peer")


async def in_pool(pool: concurrent.futures.Executor, timeout: float, fn, *args):
    return await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(pool, fn, *args), timeout)


def providers_module():
    if ADMIN_DIR not in sys.path:
        sys.path.insert(0, ADMIN_DIR)
    import providers   # noqa: E402  (nuorb-admin/providers.py)
    return providers


class ProxyError(Exception):
    """code: kurzer Grund (ASCII) für Routing-Entscheidungen; info: Routing-Angaben für die Fehlerantwort."""

    def __init__(self, status: int, msg: str, kind: str = "invalid_request_error", code: str | None = None):
        super().__init__(msg)
        self.status, self.msg, self.kind, self.code = status, msg, kind, code
        self.info: dict | None = None


class PanelError(ValueError):
    pass


class Conflict(PanelError):
    """Der Zustand wurde inzwischen geändert oder ist gerade gesperrt: nichts geschrieben (Panel: 409)."""


class Busy(Conflict):
    """state_lock nicht rechtzeitig bekommen."""


# ------------------------------------------------------------------ Clients (Tokens nur als Hash)
def _open_state(state_dir: str, create: bool = True) -> int:
    parent, name = os.path.split(state_dir.rstrip("/"))
    pfd = fs.open_dir(parent)
    try:
        if create:
            with contextlib.suppress(FileExistsError):
                os.mkdir(name, 0o700, dir_fd=pfd)
        fd = os.open(name, fs.O_DIR, dir_fd=pfd)
    finally:
        os.close(pfd)
    st = os.fstat(fd)
    if st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) & 0o077:
        os.close(fd)
        raise ProxyError(500, "Proxy-Zustand: falscher Besitzer oder für andere zugänglich", "server_error")
    return fd


LOCK_ROOT_HINT = ("Das kann nur root beheben, im Container: .lock im Ordner llmproxy in einen freien Namen umbenennen "
                  "(nichts löschen) und den Container sofort neu starten, damit niemand die alte Datei weiter nutzt")


def _open_lock(state_dir: str, *, check: bool = True) -> tuple[int, os.stat_result]:
    """Sperrdatei öffnen (bei Bedarf anlegen), ohne zu sperren. Symlink, Gerät, FIFO, Ordner, falscher Besitzer oder
    Modus: ProxyError 503. check=False nimmt nur einen falschen Modus hin (lock_repair)."""
    dfd = _open_state(state_dir)
    try:
        try:
            fd = os.open(LOCK_FILE, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, 0o600,
                         dir_fd=dfd)
        except OSError:
            raise ProxyError(503, "Sperrdatei nicht benutzbar", "server_error", code="lock") from None
    finally:
        os.close(dfd)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid():
        os.close(fd)
        raise ProxyError(503, "Sperrdatei: keine reguläre Datei oder falscher Besitzer", "server_error", code="lock")
    if check and stat.S_IMODE(st.st_mode) & 0o077:
        os.close(fd)
        raise ProxyError(503, "Sperrdatei: für andere zugänglich", "server_error", code="lock")
    return fd, st


def check_lock(state_dir: str) -> None:
    """Der Proxy sendet nur, wenn die Sperrdatei benutzbar ist (Review 3d Z8). Sonst könnte ein Widerruf an ihr
    scheitern, während er weiter sendet. Geprüft wird dasselbe wie in state_lock."""
    os.close(_open_lock(state_dir)[0])


def lock_status(state_dir: str) -> dict:
    """Für das Panel: {problem, fixable}. fixable: Nur der Modus ist falsch, das kann lock_repair beheben."""
    try:
        check_lock(state_dir)
        return {"problem": None, "fixable": False}
    except ProxyError as exc:
        problem = exc.msg
    try:
        os.close(_open_lock(state_dir, check=False)[0])
        return {"problem": problem, "fixable": True}
    except ProxyError:
        return {"problem": f"{problem}. {LOCK_ROOT_HINT}", "fixable": False}


def _panel_lock_repair(state_dir: str, body: dict) -> dict:
    """Nur die Rechte DERSELBEN Datei auf 0600 setzen, am offenen Deskriptor. Keine neue Sperrdatei: Sonst könnten zwei
    Prozesse zugleich sperren, einer mit der alten und einer mit der neuen Datei. Alles andere ist Sache von root."""
    s = lock_status(state_dir)
    if s["problem"] is None:
        raise PanelError("Die Sperrdatei ist in Ordnung, nichts geändert")
    if not s["fixable"]:
        raise PanelError(s["problem"])
    if body.get("confirm") is not True:
        raise PanelError("Bitte bestätigen (confirm: true)")
    fd, st = _open_lock(state_dir, check=False)
    try:
        os.fchmod(fd, 0o600)
    finally:
        os.close(fd)
    check_lock(state_dir)
    return {"repaired": True, "mode": f"{stat.S_IMODE(st.st_mode):04o}"}


@contextlib.contextmanager
def state_lock(state_dir: str):
    """Sperre für alle Prozesse (Panel, Proxy, Kommandozeile) um Lesen, Ändern und Schreiben (Review 3c Y1). Darunter
    läuft nur Schnelles: nie Dateidienst, Namensauflösung oder Netz. Wer sie in LOCK_TIMEOUT Sekunden nicht bekommt,
    bricht mit Conflict ab. Endet der Prozess, gibt der Kern sie frei. Nicht verschachteln.
    Die Datei liegt im Zustandsordner (0700, nuorb) und bleibt liegen: Gelöscht könnten zwei zugleich sperren."""
    fd, _st = _open_lock(state_dir)
    try:
        end = time.monotonic() + LOCK_TIMEOUT
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    raise Busy("Eine andere Änderung läuft gerade, nichts geändert. Bitte noch einmal versuchen") \
                        from None
                time.sleep(0.02)
        yield
    finally:
        os.close(fd)


# ------------------------------------------------------------------ Sendesperre (Review Bündel B3)
# send.gate ist leer und bleibt dauerhaft liegen. Gesendet wird nur bei genau Modus 0600, eigenem Besitzer und einem
# einzigen Link. Alles andere sperrt, auch eine fehlende Datei. Scheitert ein Widerruf, setzt close_gate am Deskriptor
# 0400. Das braucht weder state_lock noch Platz für neue Daten und gilt auch nach einem Neustart.
#   * Angelegt wird sie einmal von nuorb-init (gate-init, als nuorb), danach setzt root die Marke GATE_MARK außerhalb
#     dieses Ordners. Marke da und Datei weg heißt „verloren“: Sie bleibt gesperrt und wird nie neu angelegt.
#     Eine vorhandene Datei ändert gate-init nie, auch keine gesperrte.
#   * Geöffnet wird nur in open_gate, unter state_lock und nach dem Widerruf aller Zugänge. Welcher Widerruf
#     gescheitert ist, lässt sich bei voller Platte nicht festhalten. Darum genügt ein einzelner nicht.
GATE_FILE = "send.gate"
GATE_OPEN, GATE_CLOSED = 0o600, 0o400
GATE_MARK = os.environ.get("NUORB_STATE_ROOT", "/opt/nuorb-state") + "/.send-gate"
REVOKE_TIMEOUT = 10.0               # so lange darf ein Widerruf insgesamt dauern, danach wird gesperrt
GATE_TIMEOUT = 5.0                  # so lange darf das Sperren dauern
STOP_COMMAND = "docker exec nuorb /command/s6-svc -d /run/service/nuorb-llmproxy"


def _why(exc: BaseException) -> str:
    """Kurzer technischer Grund ohne Pfade, in beiden Sprachen gleich."""
    if isinstance(exc, ProxyError):
        return f"ProxyError {exc.code or exc.status}"
    name = errno.errorcode.get(exc.errno or 0, "") if isinstance(exc, OSError) else ""
    return f"{exc.__class__.__name__} {name}".strip()


class Unsafe(PanelError):
    """Eine Änderung, die Rechte wegnimmt, ist nicht sicher gespeichert (Panel: 503). de und en sagen, was jetzt gilt."""

    def __init__(self, de: str, en: str):
        super().__init__(de)
        self.de, self.en = de, en


class RevokeFailed(Unsafe):
    """Nicht sicher widerrufen. closed: Die Sendesperre ist gesetzt und geprüft."""

    def __init__(self, closed: bool, why: str):
        self.closed = closed
        if closed:
            super().__init__(
                f"Nicht sicher widerrufen ({why}). Die Sendesperre ist gesetzt: Der Proxy sendet nichts mehr, auch "
                "nicht nach einem Neustart. Ursache beheben, dann auf dieser Seite alle Zugänge widerrufen und das "
                "Senden wieder erlauben.",
                f"Not safely revoked ({why}). The send lock is set: the proxy sends nothing, not even after a "
                "restart. Fix the cause, then revoke all access on this page and allow sending again.")
        else:
            super().__init__(
                f"NICHT WIDERRUFEN ({why}), auch die Sendesperre ließ sich nicht sicher setzen. Der Zugang kann "
                f"weiter senden. Den Proxy sofort auf dem Server stoppen (Containername bei Bedarf anpassen): "
                f"{STOP_COMMAND} Den Container erst neu starten, wenn der Widerruf gelungen ist, sonst läuft auch "
                "der Proxy wieder.",
                f"NOT REVOKED ({why}), and the send lock could not be set safely. This access can still send. Stop "
                f"the proxy on the server immediately (adjust the container name if needed): {STOP_COMMAND} Do not "
                "restart the container until the access is revoked, otherwise the proxy runs again.")


class NotSaved(Unsafe):
    def __init__(self, why: str):
        super().__init__(
            f"Nicht sicher gespeichert ({why}). Geh davon aus, dass die bisherige Erlaubnis weiter gilt und der "
            f"Proxy weiter sendet. Seite neu laden und den Stand prüfen. Muss das Senden sofort aufhören: "
            f"{STOP_COMMAND} (Containername bei Bedarf anpassen, nach einem Neustart läuft der Proxy wieder).",
            f"Not safely saved ({why}). Assume that the previous permission still applies and the proxy keeps "
            f"sending. Reload the page and check. If sending must stop immediately: {STOP_COMMAND} (adjust the "
            "container name if needed, the proxy runs again after a restart).")


def bounded(timeout: float, fn: Callable[..., Any], *args: Any) -> Any:
    """fn in einem eigenen Thread, höchstens timeout Sekunden warten (sonst TimeoutError). Ein hängender Dateizugriff
    belegt so keinen Platz in einem gemeinsamen Pool."""
    f: concurrent.futures.Future = concurrent.futures.Future()

    def run() -> None:
        try:
            f.set_result(fn(*args))
        except BaseException as exc:   # noqa: BLE001  geht an den Aufrufer
            f.set_exception(exc)
    threading.Thread(target=run, name="llmproxy-bounded", daemon=True).start()
    return f.result(timeout)


def check_gate(state_dir: str) -> None:
    """ProxyError 503, wenn nicht gesendet werden darf. Liest jedes Mal neu, ohne Zwischenspeicher."""
    try:
        dfd = _open_state(state_dir, create=False)
        try:
            fd, st = fs.open_file(dfd, GATE_FILE)
            os.close(fd)
        finally:
            os.close(dfd)
    except OSError:
        raise ProxyError(503, "Sendesperre: Datei fehlt oder ist nicht lesbar, nichts gesendet", "server_error",
                         code="gate") from None
    if st.st_uid != os.geteuid() or st.st_nlink != 1 or stat.S_IMODE(st.st_mode) != GATE_OPEN:
        raise ProxyError(503, "Sendesperre ist gesetzt, nichts gesendet", "server_error", code="gate")


def gate_status(state_dir: str) -> dict:
    """Für das Panel: {open, problem, command}."""
    try:
        check_gate(state_dir)
        return {"open": True, "problem": None, "command": STOP_COMMAND}
    except ProxyError as exc:
        return {"open": False, "problem": exc.msg, "command": STOP_COMMAND}


def _sync(fd: int) -> None:
    """fsync. Nur „kennt dieses Dateisystem nicht“ (bei Ordnern) ist kein Fehler."""
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno not in (errno.EINVAL, errno.ENOTSUP):
            raise


def _close_gate(state_dir: str) -> None:
    dfd = _open_state(state_dir, create=False)
    try:
        try:
            fd = os.open(GATE_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dfd)
        except FileNotFoundError:
            # fehlt sie, legte gate-init sie ohne Marke beim nächsten Start offen an: darum jetzt gesperrt anlegen
            fd = os.open(GATE_FILE, os.O_RDONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, GATE_CLOSED,
                         dir_fd=dfd)
            _sync(dfd)
        except PermissionError:
            return                                # eigener Modus ohne Leserecht: gesperrt, gate-init ändert ihn nie
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                return                            # Symlink: gesperrt, gate-init ändert ihn nie
            raise
        try:
            st = os.fstat(fd)
            if stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid():
                os.fchmod(fd, GATE_CLOSED)
                _sync(fd)
        finally:
            os.close(fd)
    finally:
        os.close(dfd)


def close_gate(state_dir: str) -> bool:
    """Senden sperren, ohne state_lock. True nur, wenn die Sperre gesetzt, gesichert und über den Namen geprüft ist."""
    try:
        bounded(GATE_TIMEOUT, _close_gate, state_dir)
        check_gate(state_dir)
    except ProxyError as exc:
        return exc.code == "gate"
    except Exception as exc:   # noqa: BLE001  jeder Fehler heißt: nicht sicher gesperrt
        print(f"[nuorb-llmproxy] Sendesperre nicht gesetzt: {exc.__class__.__name__}", flush=True)
    return False


def init_gate(state_dir: str) -> bool:
    """Nur für nuorb-init: send.gate einmalig offen anlegen. Eine vorhandene Datei bleibt, wie sie ist. Mit Marke wird
    nie angelegt. False: nichts angelegt und keine Datei da, der Proxy sendet nichts."""
    with state_lock(state_dir):
        dfd = _open_state(state_dir)
        try:
            with contextlib.suppress(FileNotFoundError):
                os.stat(GATE_FILE, dir_fd=dfd, follow_symlinks=False)
                return True
            if os.path.lexists(GATE_MARK):
                return False
            fd = os.open(GATE_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, GATE_OPEN,
                         dir_fd=dfd)
            try:
                _sync(fd)
            finally:
                os.close(fd)
            _sync(dfd)
            return True
        finally:
            os.close(dfd)


def open_gate(state_dir: str) -> list[str]:
    """Alle Zugänge widerrufen und danach das Senden erlauben, beides unter derselben Sperre. Gibt die widerrufenen
    IDs zurück. Jeder Fehler davor lässt die Sendesperre gesetzt."""
    with state_lock(state_dir):
        gone = sorted(load_clients(state_dir))
        _save_clients(state_dir, {})
        dfd = _open_state(state_dir)
        try:
            _sync(dfd)
            if load_clients(state_dir):
                raise PanelError("Nicht alle Zugänge sind widerrufen, die Sendesperre bleibt gesetzt")
            try:
                fd, st = fs.open_file(dfd, GATE_FILE)
            except FileNotFoundError:
                fd = os.open(GATE_FILE, os.O_RDONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                             GATE_CLOSED, dir_fd=dfd)
                st = os.fstat(fd)
            except OSError:
                raise PanelError(GATE_ROOT_HINT) from None
            try:
                if st.st_uid != os.geteuid() or st.st_nlink != 1:
                    raise PanelError(GATE_ROOT_HINT)
                try:
                    _sync(dfd)
                    os.fchmod(fd, GATE_OPEN)
                    _sync(fd)
                    check_gate(state_dir)
                except BaseException:
                    with contextlib.suppress(OSError):
                        os.fchmod(fd, GATE_CLOSED)
                    raise
            finally:
                os.close(fd)
        finally:
            os.close(dfd)
    return gone


GATE_ROOT_HINT = ("Alle Zugänge sind widerrufen, aber send.gate im Ordner llmproxy ist nicht sicher, die Sendesperre "
                  "bleibt. Nur root kann das beheben: send.gate in einen freien Namen umbenennen (nichts löschen), "
                  "danach hier erneut freigeben")


def load_clients(state_dir: str) -> dict:
    """clients.json fail closed: fehlt = leer; unlesbar, falscher Besitzer/Modus oder ungültig = Fehler."""
    try:
        dfd = _open_state(state_dir, create=False)
    except FileNotFoundError:
        return {}
    try:
        try:
            fd, st = fs.open_file(dfd, CLIENTS_FILE)
        except FileNotFoundError:
            return {}
        try:
            if st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) & 0o077 or st.st_size > 1 << 20:
                raise ProxyError(500, "clients.json: falscher Besitzer, Modus oder zu groß", "server_error")
            raw = os.read(fd, (1 << 20) + 1)
        finally:
            os.close(fd)
    finally:
        os.close(dfd)
    try:
        d = json.loads(raw)
        if not isinstance(d, dict) or d.get("schema") != SCHEMA or not isinstance(d.get("clients"), dict):
            raise ValueError("Aufbau")
        out = {}
        for cid, c in d["clients"].items():
            if not _CLIENT_ID.fullmatch(cid) or not isinstance(c, dict):
                raise ValueError(cid)
            if not re.fullmatch(r"[0-9a-f]{64}", str(c.get("token_sha256", ""))):
                raise ValueError(cid)
            roles = c.get("roles")
            b = c.get("budget") or {}
            if not isinstance(roles, list) or not all(isinstance(r, str) for r in roles) or \
                    type(c.get("allow_cloud")) is not bool or type(c.get("sensitive", False)) is not bool or \
                    not isinstance(b, dict) or \
                    not all(type(b.get(k, 0)) is int and b.get(k, 0) >= 0
                            for k in ("tokens_day", "requests_day", "parallel")) or \
                    not _is_amount(b.get("cost_day", 0)) or \
                    not (c.get("handoff") is None or isinstance(c.get("handoff"), str)):
                raise ValueError(cid)
            out[cid] = c
        return out
    except (ValueError, TypeError, AttributeError) as exc:
        raise ProxyError(500, f"clients.json ungültig ({exc})", "server_error") from None


def _is_amount(v) -> bool:
    """Geldbetrag oder Preis: Zahl (kein bool), endlich, 0 bis 10^6."""
    return type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 1e6


def _save_clients(state_dir: str, clients: dict) -> None:
    """Nur unter state_lock und mit dem dort gelesenen Stand."""
    _write_state(state_dir, CLIENTS_FILE, {"schema": SCHEMA, "clients": clients})


def issue_client(state_dir: str, name: Any, roles: list[str], *, allow_cloud: bool = False, tokens_day: int = 0,
                 requests_day: int = 0, handoff: str | None = None, cost_day: float = 0,
                 parallel: int = 0, sensitive: bool = False) -> tuple[str, str]:
    """Neuen Client anlegen. Gibt (id, token) zurück; das Token steht danach nirgends mehr im Klartext.
    tokens_day/requests_day = 0: ohne Grenze. cost_day (M32-02): Kostenbudget je Tag in der Währung der Preise
    aus routes.json, 0 = keins; wirkt nur mit konfigurierten Preisen (Cloud-Ziele ohne Preis werden dann nicht
    benutzt). parallel (M32-05): gleichzeitige Anfragen dieses Clients, 0 = Standard aus routes.json. sensitive:
    jede Anfrage dieses Clients gilt als sensibel, egal was er schickt (Review W2)."""
    pv = providers_module()
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9 ._\-]{1,60}", name):
        raise ValueError("Name ungültig")
    if not roles or any(r not in pv.ROLES for r in roles):
        raise ValueError("Rollen unbekannt")
    if type(allow_cloud) is not bool or type(sensitive) is not bool or any(type(x) is not int or x < 0 for x in (tokens_day, requests_day)) or \
            not _is_amount(cost_day) or type(parallel) is not int or not 0 <= parallel <= MAX_PARALLEL:
        raise ValueError("Grenzen ungültig")
    cid, token = "c_" + secrets.token_hex(6), "nuorbp_" + secrets.token_urlsafe(32)
    new: dict = {"name": name, "token_sha256": hashlib.sha256(token.encode()).hexdigest(), "roles": sorted(roles),
                 "allow_cloud": allow_cloud, "budget": {"tokens_day": tokens_day, "requests_day": requests_day},
                 "created": int(time.time())}
    if sensitive:
        new["sensitive"] = True
    if cost_day:
        new["budget"]["cost_day"] = cost_day
    if parallel:
        new["budget"]["parallel"] = parallel
    with state_lock(state_dir):
        if not gate_status(state_dir)["open"]:    # B3: Beim Freigeben würde auch dieser Zugang widerrufen
            raise PanelError("Die Sendesperre ist gesetzt, kein neuer Zugang angelegt")
        clients = load_clients(state_dir)
        if handoff:
            new["handoff"] = handoff_token(handoff, token)   # erst ablegen, dann gültig machen
        clients[cid] = new
        _save_clients(state_dir, clients)
    return cid, token


def _revoke(state_dir: str, cid: str) -> bool:
    with state_lock(state_dir):
        clients = load_clients(state_dir)
        if cid not in clients:
            return False
        del clients[cid]
        _save_clients(state_dir, clients)
        dfd = _open_state(state_dir)
        try:
            _sync(dfd)                            # write_at übergeht diesen Fehler, hier zählt er
        finally:
            os.close(dfd)
        if cid in load_clients(state_dir):
            raise OSError(errno.EIO, "Eintrag noch vorhanden")
        return True


def revoke_client(state_dir: str, cid: str) -> bool:
    """Zugang widerrufen. False: Es gibt ihn nicht. Gelingt es nicht sicher (Platte voll, Sperre belegt oder defekt,
    Zugriff hängt, Abbruch), wird das Senden gesperrt und RevokeFailed ausgelöst. Nichts davon wird hier geöffnet."""
    try:
        return bounded(REVOKE_TIMEOUT, _revoke, state_dir, cid)
    except BaseException as exc:   # noqa: BLE001  auch Strg+C: Danach darf der Zugang nicht weiter senden
        raise RevokeFailed(close_gate(state_dir), _why(exc)) from None


def handoff_token(name: str, token: str, out_dir: str | None = None) -> str:
    """Token für das Coding-Gateway in <out_dir>/<name>.token ablegen (0640, Gruppe vom setgid-Ordner).
    Ordner muss existieren, ein echter Ordner sein, setgid und nicht für andere beschreibbar."""
    if not re.fullmatch(r"[a-z][a-z0-9\-]{0,30}", name or ""):
        raise ValueError("Name für die Übergabe: Kleinbuchstaben, Ziffern, -")
    out_dir = out_dir or HANDOFF_DIR
    try:
        dfd = fs.open_dir(out_dir)
    except FileNotFoundError:
        raise ValueError("Übergabeordner fehlt (gibt es die Gruppe hermescode?)") from None
    try:
        st = os.fstat(dfd)
        if st.st_uid != os.geteuid() or not st.st_mode & stat.S_ISGID or stat.S_IMODE(st.st_mode) & 0o027:
            raise ValueError("Übergabeordner: falscher Besitzer oder Modus")
        fs.write_at(dfd, f"{name}.token", (token + "\n").encode(), 0o640)
    finally:
        os.close(dfd)
    return f"{out_dir.rstrip('/')}/{name}.token"


def public_clients(state_dir: str) -> list[dict]:
    """Für das Panel: ohne Hash."""
    return [{"id": cid, "name": c["name"], "roles": c["roles"], "allow_cloud": c["allow_cloud"],
             "sensitive": c.get("sensitive", False), "budget": c.get("budget") or {}, "created": c.get("created"), "handoff": c.get("handoff")}
            for cid, c in sorted(load_clients(state_dir).items(), key=lambda kv: kv[1].get("created") or 0)]


# ------------------------------------------------------------------ Routing je Rolle (routes.json, M13-01)
def empty_routes() -> dict:
    return {"schema": SCHEMA, "roles": {}, "prices": {}, "currency": None, "limits": {}}


def _check_hop(r, tg: dict | None, what: str) -> dict:
    pv = providers_module()
    if not isinstance(r, dict) or set(r) != {"target", "model"}:
        raise ValueError(f"{what}: target und model angeben")
    t = r["target"]
    if not isinstance(t, str) or not _TARGET_RE.fullmatch(t) or (tg is not None and t not in tg):
        raise ValueError(f"{what}: Ziel unbekannt")
    try:
        return {"target": t, "model": pv.check_model(r["model"])}
    except pv.ProviderError:
        raise ValueError(f"{what}: Modellname ungültig") from None


def check_routes(d, tg: dict | None = None) -> dict:
    """routes.json prüfen und normalisieren (fail closed, nie halb übernommen). tg: providers.targets(…), dann
    müssen alle Ziele existieren; ohne tg nur der Aufbau (der Proxy prüft die Ziele bei jeder Anfrage)."""
    pv = providers_module()
    if not isinstance(d, dict) or set(d) - {"schema", "roles", "prices", "currency", "limits"}:
        raise ValueError("Aufbau unbekannt")
    if d.get("schema", SCHEMA) != SCHEMA:
        raise ValueError("Schema unbekannt")
    out = empty_routes()
    roles = d.get("roles") or {}
    if not isinstance(roles, dict) or set(roles) - set(pv.ROLES):
        raise ValueError("unbekannte Rolle")
    for role in pv.ROLES:
        e = roles.get(role)
        if e is None:
            continue
        if not isinstance(e, dict) or set(e) - {"primary", "fallback", "allow_cloud", "sensitive"}:
            raise ValueError(f"{role}: Aufbau unbekannt")
        ac = e.get("allow_cloud", False)
        fb = e.get("fallback") or []
        if type(ac) is not bool or type(e.get("sensitive", False)) is not bool:
            raise ValueError(f"{role}: allow_cloud und sensitive true oder false")
        if not isinstance(fb, list) or len(fb) > MAX_ROUTE_FALLBACK:
            raise ValueError(f"{role}: höchstens {MAX_ROUTE_FALLBACK} Fallback-Ziele")
        r = {"allow_cloud": ac, "fallback": [_check_hop(h, tg, f"{role} Fallback") for h in fb]}
        if e.get("sensitive"):
            r["sensitive"] = True
        if e.get("primary") is not None:
            r["primary"] = _check_hop(e["primary"], tg, f"{role} primär")
        out["roles"][role] = r
    prices = d.get("prices") or {}
    if not isinstance(prices, dict) or len(prices) > 50:
        raise ValueError("prices: Aufbau unbekannt")
    for t, models in prices.items():
        if not isinstance(t, str) or not _TARGET_RE.fullmatch(t) or not isinstance(models, dict) or len(models) > 200:
            raise ValueError("prices: Ziel ungültig")
        for m, pr in models.items():
            if not isinstance(m, str) or not pv._MODEL_RE.fullmatch(m) or not isinstance(pr, dict) or \
                    set(pr) != {"input_per_mtok", "output_per_mtok"} or not all(_is_amount(v) for v in pr.values()):
                raise ValueError(f"prices: {t} {str(m)[:40]}: input_per_mtok und output_per_mtok als Zahl")
            out["prices"].setdefault(t, {})[m] = dict(pr)
    cur = d.get("currency")
    if out["prices"] and (not isinstance(cur, str) or not _CURRENCY_RE.fullmatch(cur)):
        raise ValueError("currency: Währung angeben (drei Großbuchstaben, z. B. EUR)")
    out["currency"] = cur if out["prices"] else None
    lim = d.get("limits") or {}
    if not isinstance(lim, dict) or set(lim) - set(DEFAULT_LIMITS):
        raise ValueError("limits: unbekannte Grenze")
    for k, v in lim.items():
        if type(v) is not int or not 1 <= v <= MAX_PARALLEL:
            raise ValueError(f"limits.{k}: ganze Zahl 1 bis {MAX_PARALLEL}")
        out["limits"][k] = v
    return out


def _read_state(state_dir: str, name: str) -> bytes | None:
    """Datei aus dem Proxy-Zustand (routes.json, targets.json) fail closed lesen: fehlt = None. Unlesbar, keine
    reguläre Datei, falscher Besitzer oder Modus oder zu groß = ProxyError 503 (nichts wird weitergeleitet)."""
    try:
        dfd = _open_state(state_dir, create=False)
    except FileNotFoundError:
        return None
    try:
        try:
            fd, st = fs.open_file(dfd, name)
        except FileNotFoundError:
            return None
        except OSError:   # Symlink, FIFO, Gerät
            raise ProxyError(503, f"{name}: keine reguläre Datei", "server_error") from None
        try:
            if st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) & 0o077 or st.st_size > 1 << 20:
                raise ProxyError(503, f"{name}: falscher Besitzer, Modus oder zu groß", "server_error")
            return os.read(fd, (1 << 20) + 1)
        finally:
            os.close(fd)
    finally:
        os.close(dfd)


def _write_state(state_dir: str, name: str, data: dict | bytes) -> None:
    """Atomar ersetzen. Änderungen an Bestehendem nur unter state_lock."""
    raw = data if isinstance(data, bytes) else \
        (json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False) + "\n").encode()
    dfd = _open_state(state_dir)
    try:
        fs.write_at(dfd, name, raw, 0o600)
    finally:
        os.close(dfd)


def load_routes(state_dir: str) -> dict:
    """routes.json fail closed: fehlt = leer (keine Rolle hat Cloud), ungültig = ProxyError 503 (siehe _read_state)."""
    return load_routes_rev(state_dir)[0]


def load_routes_rev(state_dir: str) -> tuple[dict, str]:
    """(routes.json, Stand). Der Stand ist die Prüfsumme der Datei: gleicher Inhalt, gleicher Stand."""
    raw = _read_state(state_dir, ROUTES_FILE)
    if raw is None:
        return empty_routes(), "leer"
    try:
        return check_routes(json.loads(raw)), hashlib.sha256(raw).hexdigest()
    except (ValueError, TypeError, RecursionError) as exc:
        raise ProxyError(503, f"routes.json ungültig ({str(exc)[:120]}), nichts weitergeleitet", "server_error") from None


def save_routes(state_dir: str, routes: dict, tg: dict | None = None) -> dict:
    rt = check_routes(routes, tg)
    with state_lock(state_dir):
        _write_state(state_dir, ROUTES_FILE, rt)
    return rt


# ------------------------------------------------------------------ Bestätigte Zieladressen (targets.json, Review W1)
def _is_uids(v) -> bool:
    return v is None or (isinstance(v, list) and bool(v) and all(type(u) is int and u >= 0 for u in v))


def check_targets(d) -> dict:
    """targets.json prüfen: {id: {url, cloud, owner, peer, key, confirmed}} für „local“, ep:… und die festen Anbieter.
    Ändert ein Update die Adresse eines Anbieters, gilt nur dieses Ziel nicht mehr (_confirmed, Review 3c Y7). Ohne key oder, auf diesem Server, ohne peer gilt ein Eintrag als nicht bestätigt
    (_confirmed). rev: Zufallswert, bei jedem Schreiben neu (Review 3c Y1)."""
    pv = providers_module()
    if not isinstance(d, dict) or set(d) - {"rev"} != {"schema", "targets"} or d["schema"] != SCHEMA or \
            not isinstance(d.get("rev", ""), str) or not isinstance(d["targets"], dict) or len(d["targets"]) > 100:
        raise ValueError("Aufbau unbekannt")
    need = {"url", "cloud", "owner", "confirmed"}
    out = {}
    for tid, e in d["targets"].items():
        fixed = pv.CATALOG.get(tid)
        if not (fixed or tid == "local" or (tid.startswith("ep:") and _TARGET_RE.fullmatch(tid))) or \
                not isinstance(e, dict) or not need <= set(e) <= need | {"peer", "key"}:
            raise ValueError("Eintrag unbekannt")
        if type(e["cloud"]) is not bool or type(e["confirmed"]) is not int or pv.check_url(e["url"]) != e["url"] or \
                not _is_uids(e["owner"]) or not _is_uids(e.get("peer")) or \
                not re.fullmatch(r"[0-9a-f]{64}", str(e.get("key", "0" * 64))) or \
                (fixed and (not e["cloud"] or e["owner"] is not None)):
            raise ValueError(f"{tid}: ungültig")
        out[tid] = dict(e)
    return out


def load_targets(state_dir: str) -> dict:
    """Bestätigte Zieladressen fail closed: fehlt = keine, ungültig = ProxyError 503 (siehe _read_state)."""
    return load_targets_rev(state_dir)[0]


def load_targets_rev(state_dir: str) -> tuple[dict, str]:
    """(Bestätigte Zieladressen, Stand). Der Stand ist die Prüfsumme der Datei samt ihrem Zufallswert rev. Er ändert
    sich bei jedem Schreiben, auch wenn danach wieder derselbe Inhalt gilt. Darum kein Zähler: Der könnte nach dem
    Zurücksetzen denselben Wert noch einmal erreichen."""
    raw = _read_state(state_dir, TARGETS_FILE)
    if raw is None:
        return {}, ""
    try:
        return check_targets(json.loads(raw)), hashlib.sha256(raw).hexdigest()
    except (ValueError, TypeError, RecursionError):
        raise ProxyError(503, "targets.json ungültig, nichts weitergeleitet", "server_error") from None


def _write_targets(state_dir: str, targets: dict) -> None:
    """Nur unter state_lock und mit dem dort gelesenen Stand."""
    d = {"schema": SCHEMA, "rev": secrets.token_hex(16), "targets": targets}
    check_targets(d)
    _write_state(state_dir, TARGETS_FILE, d)


def save_targets(state_dir: str, targets: dict) -> None:
    """Den ganzen Stand ersetzen (Tests und Testwerkzeuge). Das Panel ändert immer nur einen Eintrag."""
    with state_lock(state_dir):
        _write_targets(state_dir, targets)


def fingerprint_secret(state_dir: str, create: bool = False) -> bytes | None:
    """Geheimer Wert von nuorb für key_fingerprint. Nur das Panel legt ihn an (create), bei der ersten Bestätigung.
    Fehlt er, passt kein Fingerabdruck. Unsicher oder beschädigt: ProxyError 503 (siehe _read_state)."""
    raw = _read_state(state_dir, FINGERPRINT_FILE)
    if raw is None and create:
        # fertige Zwischendatei nur dann an ihren Platz verlinken, wenn dort noch nichts liegt (Review 3c Y1)
        tmp = f"{FINGERPRINT_FILE}.{secrets.token_hex(8)}"
        _write_state(state_dir, tmp, secrets.token_bytes(32))
        dfd = _open_state(state_dir)
        try:
            try:
                os.link(tmp, FINGERPRINT_FILE, src_dir_fd=dfd, dst_dir_fd=dfd, follow_symlinks=False)
            except FileExistsError:
                pass
            except OSError:
                # Dateisystem ohne harte Links (Review 3d Z8): exklusiv anlegen, auch das überschreibt nie etwas. Ein
                # Abbruch mitten im Schreiben hinterlässt eine ungültige Datei, dann hilft targets_reset.
                with contextlib.suppress(FileExistsError):
                    fd = os.open(FINGERPRINT_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                                 0o600, dir_fd=dfd)
                    try:
                        os.write(fd, secrets.token_bytes(32))
                        os.fsync(fd)
                    finally:
                        os.close(fd)
            finally:
                os.unlink(tmp, dir_fd=dfd)
        finally:
            os.close(dfd)
        raw = _read_state(state_dir, FINGERPRINT_FILE)
    if raw is not None and len(raw) != 32:
        raise ProxyError(503, f"{FINGERPRINT_FILE} ungültig, nichts weitergeleitet", "server_error")
    return raw


def key_fingerprint(secret: bytes, tid: str, url: str, key: str) -> str:
    """Fingerabdruck eines Schlüssels, gebunden an Ziel und Adresse. Als HMAC lässt er sich ohne den geheimen Wert
    nicht durch Ausprobieren prüfen, auch nicht bei kurzen Schlüsseln."""
    return hmac.new(secret, "\0".join((tid, url, key)).encode(), hashlib.sha256).hexdigest()


def target_key(res: "Resolver", cfg: dict, t: dict) -> str:
    """Schlüssel eines Ziels, leer wenn keiner eingetragen ist. Mit Zeilenumbruch oder anderen unerlaubten Zeichen:
    ProxyError, dessen Meldung ihn nie nennt (Review 3b X8)."""
    if t["id"] == "local":
        v = (_providers_cfg(cfg).get(LOCAL_PROVIDER) or {}).get("api_key")
        key = v if isinstance(v, str) else ""
    else:
        ke = t.get("key_env")   # P1: aus dem Eintragsnamen abgeleitet (providers.targets), nie aus dem Eintrag
        key = res.env(ke) if ke else ""
    if not re.fullmatch(r"[\x21-\x7e]{0,4096}", key):
        raise ProxyError(503, f"Der Schlüssel von Ziel „{t['id']}“ enthält unerlaubte Zeichen oder ist zu lang, nichts "
                              "gesendet. Bitte neu eintragen", "server_error", code="bad_key")
    return key


def resolve_ips(host: str, port: int) -> list[str]:
    """Alle IP-Adressen eines Namens (genau eine Auflösung je Versuch). OSError, wenn es keine gibt."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(i[4][0]) for i in infos))


def own_ip(ip: str) -> bool:
    """Gehört die Adresse zu diesem Server (eigener Netz-Namespace)? Loopback oder auf eigener Schnittstelle: Nur
    dort lässt sich ein Socket binden. Unklare Fehler zählen als eigene Adresse (dann wird der Lauscher geprüft)."""
    if ipaddress.ip_address(ip).is_loopback:
        return True
    try:
        with socket.socket(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_DGRAM) as sk:
            sk.bind((ip, 0))
    except OSError as exc:
        # EAFNOSUPPORT: Der Kern kann diese Familie nicht (kein IPv6), dann ist es auch keine eigene Adresse (X8)
        return exc.errno not in (errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT)
    return True


def listener_uids(port: int) -> set[int]:
    """uids aller Lauscher auf diesem Port (eigener Netz-Namespace, jede Adresse)."""
    import nuorb_common
    return nuorb_common.listener_uids(port)


def accept_uids(ips: list[str], port: int) -> list[int]:
    """Wer nimmt auf diesem Server Verbindungen zu diesen Adressen an? Nur verbinden, nichts senden (für die
    Bestätigung im Panel, Review 3b X3). ValueError, wenn keiner annimmt oder der Besitzer unklar bleibt."""
    import nuorb_common
    out: set[int] = set()
    for ip in ips[:4]:
        try:
            sock = socket.create_connection((ip, port), timeout=3)
        except OSError:
            continue                              # auf dieser Adresse lauscht keiner, z. B. nur IPv4
        with sock:
            try:
                out |= nuorb_common.peer_uids(sock, wait=PEER_WAIT)
            except OSError:
                raise ValueError("der Dienst nimmt die Verbindung nicht rechtzeitig an, sein Benutzer ist unklar") from None
    if not out:
        raise ValueError("dort läuft kein Dienst")
    return sorted(out)


def peer_problem(sock, uids: list[int]) -> str | None:
    """Grund, warum die Gegenstelle dieser Verbindung nicht passt, sonst None. Blockiert bis PEER_WAIT Sekunden."""
    import nuorb_common
    return nuorb_common.peer_problem(sock, uids, "target", wait=PEER_WAIT)


def service_uids() -> set[int]:
    import pwd
    out = set()
    for name in SERVICE_USERS:
        with contextlib.suppress(KeyError):
            out.add(pwd.getpwnam(name).pw_uid)
    return out


def is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def url_host_port(url: str) -> tuple[str, int]:
    u = urllib.parse.urlsplit(url)
    return u.hostname or "", u.port or (443 if u.scheme == "https" else 80)


def check_ips(port: int, ips: list[str]) -> tuple[bool, bool]:
    """(Cloud?, eigener Server?) für alle aufgelösten Adressen. ValueError bei leer, gesperrt oder gemischt und bei
    einem Port von NuOrb auf diesem Server."""
    pv = providers_module()
    kinds = {pv.ip_kind(ip) for ip in ips}
    if kinds not in ({"local"}, {"cloud"}):
        raise ValueError("führt zu keiner, einer gesperrten oder gemischt zu lokalen und öffentlichen IP-Adressen "
                         "(Tipp: die IP-Adresse statt des Namens eintragen)")
    own = {own_ip(ip) for ip in ips}
    if True in own and port in PROTECTED_PORTS:
        raise ValueError(f"Port {port} gehört NuOrb selbst")
    if len(own) != 1:
        raise ValueError("zeigt zugleich auf diesen Server und auf andere Rechner")
    return kinds == {"cloud"}, own == {True}


def check_listener(port: int, owner: list[int] | None = None) -> list[int]:
    """Besitzer des Lauschers auf diesem Server (sortierte uids). ValueError, wenn keiner lauscht, ein Benutzer von
    NuOrb oder Hermes dabei ist oder (mit owner) andere Benutzer als bei der Bestätigung lauschen."""
    try:
        uids = listener_uids(port)
    except OSError:
        raise ValueError("Lauscher nicht prüfbar") from None
    if not uids:
        raise ValueError("dort läuft kein Dienst")
    if uids & service_uids():
        raise ValueError("dort lauscht ein Benutzer von NuOrb oder Hermes")
    if owner is not None and uids != set(owner):
        raise ValueError("dort lauscht ein anderer Benutzer als bei der Bestätigung")
    return sorted(uids)


async def checked_ips(tid: str, url: str, entry: dict) -> list[str]:
    """Bestätigte Adresse unmittelbar vor dem Verbinden prüfen. Gibt die geprüften IPs zurück. ProxyError 503 heißt:
    nichts senden."""
    host, port = url_host_port(url)
    try:
        ips = [host] if is_ip(host) else await in_pool(DNS_POOL, RESOLVE_TIMEOUT, resolve_ips, host, port)
    except (OSError, UnicodeError, asyncio.TimeoutError):
        raise ProxyError(503, f"Adresse von Ziel „{tid}“ nicht auflösbar, nichts gesendet", "server_error",
                         code="address") from None
    try:
        cloud, own = check_ips(port, ips)
        if cloud != entry["cloud"]:
            raise ValueError("passt nicht mehr zur bestätigten Einstufung lokal oder Cloud")
    except ValueError as exc:
        raise ProxyError(503, f"Ziel „{tid}“: Die Adresse {exc}. Nichts gesendet. {PANEL_HINT}", "server_error",
                         code="address") from None
    if own != (entry["owner"] is not None):
        raise ProxyError(503, f"Ziel „{tid}“ zeigt anders als bei der Bestätigung auf diesen Server oder einen anderen "
                              f"Rechner. Nichts gesendet. {PANEL_HINT}", "server_error", code="listener")
    if own:
        confirmed_listener(tid, port, entry)
    return ips


def confirmed_listener(tid: str, port: int, entry: dict) -> None:
    try:
        check_listener(port, entry["owner"])
        if set(entry["peer"]) & service_uids():
            raise ValueError("dort nimmt ein Benutzer von NuOrb oder Hermes Verbindungen an")
    except ValueError as exc:
        raise ProxyError(503, f"Ziel „{tid}“ auf diesem Server: {exc}. Nichts gesendet. Läuft der Dienst? Hat sich sein "
                              f"Benutzer geändert: {PANEL_HINT}", "server_error", code="listener") from None


def limits_of(routes: dict) -> dict:
    return {**DEFAULT_LIMITS, **(routes.get("limits") or {})}


def price_of(routes: dict, target: str, model: str) -> dict | None:
    return ((routes.get("prices") or {}).get(target) or {}).get(model)


def usage_summary(state_dir: str, days: int = 7, max_bytes: int = 16 << 20) -> dict:
    """Verbrauch je Tag, Client und Rolle aus usage.jsonl (nur das Ende der Datei, höchstens max_bytes)."""
    since = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 86400 * max(0, days - 1)))
    rows: dict[tuple, dict] = {}
    try:
        dfd = _open_state(state_dir, create=False)
    except FileNotFoundError:
        return {"rows": [], "since": since}
    try:
        try:
            fd, st = fs.open_file(dfd, USAGE_FILE)
        except FileNotFoundError:
            return {"rows": [], "since": since}
        try:
            if st.st_size > max_bytes:
                os.lseek(fd, st.st_size - max_bytes, os.SEEK_SET)
            with os.fdopen(os.dup(fd), "rb") as f:
                for line in f:
                    with contextlib.suppress(ValueError, KeyError, TypeError, AttributeError):
                        e = json.loads(line)
                        if e["day"] < since:
                            continue
                        k = (e["day"], e["client"], e["role"])
                        r = rows.setdefault(k, {"day": k[0], "client": k[1], "role": k[2], "requests": 0,
                                                "tokens": 0, "estimated": 0, "errors": 0, "targets": [],
                                                "attempts_failed": 0, "fallbacks": 0, "cost": 0.0, "costs": {},
                                                "cost_estimated": False, "currencies": []})
                        if e.get("final") is False or e.get("sent") is False:
                            r["attempts_failed"] += 1          # vor einem Fallback gescheitert oder nie gesendet
                        if e.get("sent") is False:             # nichts gesendet: zählt nicht als Anfrage (X6)
                            r["errors"] += 1 if e.get("final") is not False else 0
                            continue
                        r["requests"] += 1
                        r["tokens"] += int(e.get("total") or 0)
                        r["estimated"] += 1 if e.get("estimated") else 0
                        r["errors"] += 1 if int(e.get("status") or 0) >= 300 else 0
                        r["fallbacks"] += 1 if str(e.get("route") or "").startswith("fallback") else 0
                        if _is_amount(e.get("cost")) and e.get("cost_source") != "local":
                            r["cost_estimated"] = r["cost_estimated"] or bool(e.get("cost_estimated"))
                            cur = str(e.get("currency") or "Anbieterangabe")[:16]
                            r["costs"][cur] = round(r["costs"].get(cur, 0.0) + float(e["cost"]), 6)
                            r["currencies"] = list(r["costs"])
                            # cost nur bei genau einer Währung, Beträge verschiedener Währungen nie addieren (W5)
                            r["cost"] = r["costs"][cur] if len(r["costs"]) == 1 else None
                        if e.get("target") and e["target"] not in r["targets"]:
                            r["targets"].append(str(e["target"])[:40])
        finally:
            os.close(fd)
    finally:
        os.close(dfd)
    return {"rows": sorted(rows.values(), key=lambda r: (r["day"], r["client"], r["role"]), reverse=True),
            "since": since}


def find_client(clients: dict, auth_header: str) -> tuple[str, dict] | None:
    m = re.fullmatch(r"Bearer ([A-Za-z0-9_\-]{10,200})", auth_header or "")
    if not m:
        return None
    h = hashlib.sha256(m.group(1).encode()).hexdigest()
    hit = None
    for cid, c in clients.items():   # alle vergleichen, gleiche Laufzeit
        if hmac.compare_digest(h, c["token_sha256"]):
            hit = (cid, c)
    return hit


# ------------------------------------------------------------------ Verbrauch (append-only)
def today() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


class Usage:
    """Zähler je Client und Tag sowie je Client, Rolle und Tag (M32-02), aus usage.jsonl beim Start aufgebaut.
    Schreiben: O_APPEND, eine Zeile je Versuch. Jeder gesendete Versuch zählt als Anfrage (Review W5/W7), nicht
    gesendete (sent=false) zählen nie (Review 3b X6). Kosten je Währung, nur aus Anbieterangabe (usage.cost) oder
    konfigurierten Preisen. pending: Reservierungen laufender Versuche. unsent: Zeiten der Anfragen, bei denen nichts
    gesendet wurde. Sie bremsen Wiederholungsschleifen, die sonst usage.jsonl füllen (nur im Speicher)."""

    def __init__(self, state_dir: str):
        self.state_dir = state_dir
        self.sums: dict[tuple[str, str], dict] = {}
        self.role_sums: dict[tuple[str, str, str], dict] = {}
        self.costs: dict[tuple[str, str], dict[str, float]] = {}
        self.pending: dict[str, list[Reservation]] = {}
        self.unsent: dict[str, deque[float]] = {}
        dfd = _open_state(state_dir)
        try:
            try:
                fd, st = fs.open_file(dfd, USAGE_FILE)
            except FileNotFoundError:
                return
            try:
                if st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) & 0o077:
                    raise ProxyError(500, "usage.jsonl: falscher Besitzer oder Modus", "server_error")
                with os.fdopen(os.dup(fd), "rb") as f:
                    for line in f:
                        with contextlib.suppress(ValueError, KeyError, TypeError, AttributeError):
                            e = json.loads(line)
                            self._add(e)
            finally:
                os.close(fd)
        finally:
            os.close(dfd)

    def _add(self, e: dict) -> None:
        if e.get("sent") is False:
            return
        cid, day, total = e["client"], e["day"], max(0, int(e.get("total") or 0))
        s = self.sums.setdefault((cid, day), {"tokens": 0, "requests": 0})
        s["tokens"] += total
        s["requests"] += 1
        if _is_amount(e.get("cost")):
            c = self.costs.setdefault((cid, day), {})
            cur = str(e.get("currency") or "")
            c[cur] = c.get(cur, 0.0) + float(e["cost"])
        r = self.role_sums.setdefault((cid, str(e.get("role")), day), {"tokens": 0, "requests": 0, "estimated": 0})
        r["tokens"] += total
        r["requests"] += 1
        r["estimated"] += 1 if e.get("estimated") else 0

    def of(self, cid: str, day: str | None = None) -> dict:
        return dict(self.sums.get((cid, day or today()), {"tokens": 0, "requests": 0}))

    def of_role(self, cid: str, role: str, day: str | None = None) -> dict:
        return dict(self.role_sums.get((cid, role, day or today()), {"tokens": 0, "requests": 0, "estimated": 0}))

    def cost_of(self, cid: str, day: str | None = None, currency: str | None = None) -> float:
        """Kosten in einer Währung. Ohne Währung der größte Einzelbetrag, nie eine Summe über Währungen."""
        c = self.costs.get((cid, day or today()), {})
        return c.get(currency, 0.0) if currency is not None else max(c.values(), default=0.0)

    def reserve(self, cid: str, client: dict, tokens: int, cost: float = 0.0, currency: str | None = None) -> "Reservation":
        """Vor jedem Versuch: Budget prüfen und belegen, ohne await dazwischen (Review W7). Belegt werden eine
        Anfrage und die geschätzten Token und Kosten der Eingabe. Die Antwort ist noch unbekannt, darum können Token
        und Kosten die Grenze weiter überschreiten, die Zahl der Anfragen nicht. ProxyError 429 bei vollem Budget."""
        failed = self.unsent.get(cid)
        while failed and time.monotonic() - failed[0] >= UNSENT_WINDOW:
            failed.popleft()
        if failed and len(failed) >= MAX_UNSENT:
            raise ProxyError(429, "Zu viele Anfragen, bei denen das Ziel nicht erreichbar war. Bitte etwas warten",
                             "rate_limit_exceeded")
        b = client.get("budget") or {}
        used, open_ = self.of(cid), self.pending.get(cid, [])
        if b.get("requests_day") and used["requests"] + len(open_) >= b["requests_day"]:
            raise ProxyError(429, "Tagesbudget erreicht (Anfragen)", "budget_exceeded")
        t = used["tokens"] + sum(r.tokens for r in open_)
        if b.get("tokens_day") and (t >= b["tokens_day"] or t + tokens > b["tokens_day"]):
            raise ProxyError(429, "Tagesbudget erreicht (Token)", "budget_exceeded")
        r = Reservation(cid, tokens, cost, currency or "")
        if b.get("cost_day"):
            sums = dict(self.costs.get((cid, today()), {}))       # jede Währung einzeln gegen das Budget
            for o in open_:
                sums[o.currency] = sums.get(o.currency, 0.0) + o.cost
            if max(sums.values(), default=0.0) >= b["cost_day"] or sums.get(r.currency, 0.0) + cost > b["cost_day"]:
                raise ProxyError(429, "Tagesbudget erreicht (Kosten)", "budget_exceeded")
        self.pending.setdefault(cid, []).append(r)
        return r

    def release(self, r: "Reservation") -> None:
        rest = [o for o in self.pending.get(r.cid, []) if o is not r]
        if rest:
            self.pending[r.cid] = rest
        else:
            self.pending.pop(r.cid, None)

    def record(self, entry: dict) -> None:
        entry = {"t": int(time.time()), "day": today(), **entry}
        self._add(entry)
        if entry.get("sent") is False and entry.get("final") is not False:
            self.unsent.setdefault(entry["client"], deque()).append(time.monotonic())
        dfd = _open_state(self.state_dir)
        try:
            fd = os.open(USAGE_FILE, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600,
                         dir_fd=dfd)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise OSError(errno.EINVAL, "usage.jsonl keine Datei")
                os.write(fd, (json.dumps(entry, sort_keys=True, ensure_ascii=False) + "\n").encode())
            finally:
                os.close(fd)
        finally:
            os.close(dfd)


@dataclass(eq=False)
class Reservation:
    cid: str
    tokens: int
    cost: float
    currency: str


def cost_for(routes: dict, target: str, model: str, u: dict, cloud: bool) -> dict:
    """Kosten einer Antwort. Mit Preis je 1 Mio. Token gilt der Preis. Eine Anbieterangabe (usage.cost, z. B.
    OpenRouter) darf ihn in derselben Währung erhöhen, aber nie senken (Review W5). Ohne Preis gilt die Angabe des
    Anbieters. Lokal ohne Preis: 0. Cloud ohne Preis und Angabe: unbekannt (None), nie erfunden."""
    told = float(u["cost"]) if _is_amount(u.get("cost")) else None
    told_cur = COST_CURRENCY.get(target)
    pr = price_of(routes, target, model)
    if pr:
        c = (u["prompt"] * pr["input_per_mtok"] + u["completion"] * pr["output_per_mtok"]) / 1e6
        out = {"cost": round(c, 8), "cost_source": "price", "cost_estimated": bool(u.get("estimated")),
               "currency": routes.get("currency")}
        if told is not None and told_cur and told_cur == out["currency"] and told > c:
            out.update(cost=round(told, 8), cost_source="provider", cost_estimated=False)
        return out
    if told is not None:
        return {"cost": round(told, 8), "cost_source": "provider", "cost_estimated": False, "currency": told_cur}
    if not cloud:
        return {"cost": 0.0, "cost_source": "local", "cost_estimated": False, "currency": None}
    return {"cost": None, "cost_source": None, "cost_estimated": False, "currency": None}


class Attempt:
    """Ein Versuch gegen ein Ziel (Review W5, W7): reserviert beim Anlegen und rechnet genau einmal ab, spätestens beim
    Verlassen des with-Blocks, also auch bei Ausnahme, Abbruch durch den Client oder Ablauf der Frist. sent: könnte
    schon etwas beim Anbieter sein? Im Zweifel ja, dann wird gezählt und ohne Angabe des Anbieters geschätzt."""

    def __init__(self, usage: Usage, cid: str, client: dict, route: "Route", routes: dict, raw_len: int, out):
        self.usage, self.route, self.routes, self.out = usage, route, routes, out
        self.cid, self.client = cid, client
        self.on_wire = False                      # hat das Senden der Kopfzeilen (mit dem Schlüssel) begonnen?
        self.prompt_est = raw_len // 4
        self.base = {"client": cid, "role": route.role, "target": route.target, "model": route.model,
                     "route": route.hop, "reason": route.reason, "reason_text": route.reason_text, "cloud": route.cloud}
        self.sent, self.done, self.seen, self.bad = False, False, 0, False
        self.told: dict | None = None
        pr = price_of(routes, route.target, route.model)
        cost = self.prompt_est * pr["input_per_mtok"] / 1e6 if pr else 0.0
        self.reserved = usage.reserve(cid, client, self.prompt_est, cost, routes.get("currency") if pr else None)

    def note(self, data: bytes) -> None:
        """usage aus einem JSON-Objekt der Antwort übernehmen: je Feld das Maximum, eine unplausible Angabe merken."""
        try:
            obj = json.loads(data)
        except (ValueError, RecursionError):
            return
        if not isinstance(obj, dict) or obj.get("usage") is None:
            return
        u = _usage_of(obj)
        if u is None:
            self.bad = True
        else:
            old = self.told or {}
            self.told = {k: max(u.get(k, 0), old.get(k, 0)) for k in {**u, **old}}

    def settle(self, status: int, *, more: bool = False, answered: bool = False) -> None:
        """Abrechnen. more: danach kommt ein Fallback. answered: status ist eine vollständige Ablehnung der
        Gegenstelle. Bei 3xx und 4xx zählt dann nur die Anfrage, ohne geschätzte Token."""
        if self.done:
            return
        self.done = True
        self.usage.release(self.reserved)
        row = {**self.base, "status": status, "sent": self.sent, **({"final": False} if more else {})}
        if not self.sent or (answered and 300 <= status < 500):
            self.usage.record({**row, "total": 0, "estimated": False})
            return
        u = dict(self.told or {})
        est = self.told is None or self.bad or not 200 <= status < 300
        if est:
            g = {"prompt": self.prompt_est, "completion": self.seen // 4}
            g["total"] = g["prompt"] + g["completion"]
            u.update({k: max(v, u.get(k, 0)) for k, v in g.items()})
        u["estimated"] = est
        cost = cost_for(self.routes, self.route.target, self.route.model, u, self.route.cloud)
        u.pop("cost", None)
        self.usage.record({**row, **u, **cost})

    def __enter__(self) -> "Attempt":
        return self

    def __exit__(self, typ, exc, tb) -> None:
        aborted = typ is not None and issubclass(typ, asyncio.CancelledError)
        self.settle(self.out.abort_status if aborted else 500)


class Inflight:
    """Gleichzeitige Anfragen (M32-05): global, je Client und für Cloud-Ziele. Ein Prozess, eine Ereignisschleife:
    einfache Zähler genügen; wer die Grenze trifft, bekommt sofort 429 (nichts wartet in einer Schlange)."""

    def __init__(self):
        self.total, self.cloud = 0, 0
        self.per: dict[str, int] = {}

    def enter(self, cid: str, client: dict, limits: dict) -> "Slot":
        own = (client.get("budget") or {}).get("parallel") or limits["parallel_client"]
        if self.total >= limits["parallel_global"]:
            raise ProxyError(429, f"Zu viele parallele Anfragen (alle Clients, höchstens {limits['parallel_global']})",
                             "rate_limit_exceeded")
        if self.per.get(cid, 0) >= own:
            raise ProxyError(429, f"Zu viele parallele Anfragen dieses Clients (höchstens {own})", "rate_limit_exceeded")
        self.total += 1
        self.per[cid] = self.per.get(cid, 0) + 1
        return Slot(self, cid)


class Slot:
    """Platz in Inflight; release() und cloud_leave() sind mehrfach aufrufbar."""

    def __init__(self, inf: Inflight, cid: str):
        self.inf, self.cid, self.held, self.in_cloud = inf, cid, True, False

    def cloud_enter(self, limits: dict) -> bool:
        if self.in_cloud:
            return True
        if self.inf.cloud >= limits["parallel_cloud"]:
            return False
        self.inf.cloud += 1
        self.in_cloud = True
        return True

    def cloud_leave(self) -> None:
        if self.in_cloud:
            self.in_cloud = False
            self.inf.cloud -= 1

    def release(self) -> None:
        self.cloud_leave()
        if self.held:
            self.held = False
            self.inf.total -= 1
            self.inf.per[self.cid] -= 1
            if not self.inf.per[self.cid]:
                del self.inf.per[self.cid]


# ------------------------------------------------------------------ Auflösen: Alias -> Ziel, URL, Schlüssel
def read_providers(raw: str) -> dict:
    """providers aus dem Text von config.yaml: {name: {Feld: Text}} nur für PROVIDER_FIELDS. Gelesen wird der
    Knotenbaum (yaml.compose), nie die fertigen Objekte: Verschachtelte Aliase und Merge-Schlüssel („<<“) wachsen beim
    Ausklappen je Ebene um ein Vielfaches (Review 3b X5). Merge-Schlüssel wirken hier also nicht. Was kein Text ist,
    bleibt als [None] stehen und zählt damit als ungültig statt als fehlend.

    Streng (Review 3c Y6), weil das Panel mit ruamel manches anders liest: Doppelte Schlüssel und fremde Typangaben
    („!x“, „!!binary“) bei providers sind ein Fehler. Ein Eintrag mit „<<“ ist ungültig. Was dann noch verschieden ist,
    erkennt der Vergleich beim Anzeigen und Bestätigen (_same_view)."""
    import yaml  # type: ignore[import-untyped]  # types-PyYAML nicht in der CI

    def pairs(n, limit: int, strict: bool = False) -> dict:
        if not isinstance(n, yaml.MappingNode) or len(n.value) > limit:
            return {}
        if strict and n.tag != "tag:yaml.org,2002:map":
            raise ValueError("Typangabe")
        out: dict = {}
        for k, v in n.value:
            if isinstance(k, yaml.ScalarNode):
                if k.value in out and (strict or k.value == "providers"):
                    raise ValueError("doppelter Schlüssel")
                out[k.value] = v
        return out

    def text(v):
        if not isinstance(v, yaml.ScalarNode):
            return [None]
        if v.tag not in plain:
            raise ValueError("Typangabe")
        return None if v.tag == "tag:yaml.org,2002:null" else v.value

    def entry(n) -> dict:
        p = pairs(n, 100, True)
        found = {f: text(v) for f, v in p.items() if f in PROVIDER_FIELDS}
        return {**found, "api": [None]} if "<<" in p else found
    plain = {f"tag:yaml.org,2002:{t}" for t in ("str", "int", "float", "bool", "null", "timestamp")}
    if len(raw) > MAX_CONFIG:
        raise ProxyError(503, "config.yaml zu groß", "server_error")
    try:
        top = pairs(yaml.compose(raw, Loader=yaml.SafeLoader), 1000)
        return {name: entry(n) for name, n in pairs(top.get("providers"), 200, True).items()
                if isinstance(n, yaml.MappingNode)}
    except (yaml.YAMLError, RecursionError, ValueError):
        raise ProxyError(503, "config.yaml nicht lesbar", "server_error") from None


@dataclass
class Resolver:
    """Datenquellen. config_yaml/env_file/routing_json: Pfade (lesen ohne Symlink-Folgen)."""
    config_yaml: str
    env_file: str
    routing_json: str
    _cache: dict = field(default_factory=dict)
    _yaml_lock: threading.Lock = field(default_factory=threading.Lock)
    _plan: threading.local = field(default_factory=threading.local)

    @contextlib.contextmanager
    def bounded(self, end: float):
        """Ein Plan in diesem Thread: alle Lesevorgänge zusammen enden spätestens bei end (time.monotonic()), und .env
        wird höchstens einmal gelesen (Review 3c Y2)."""
        self._plan.end, self._plan.env = end, None
        try:
            yield
        finally:
            self._plan.end = self._plan.env = None

    def left(self) -> float:
        """Restzeit des Plans in Sekunden, ohne Plan PLAN_TIMEOUT. Abgelaufen: ProxyError 503."""
        end = getattr(self._plan, "end", None)
        left = PLAN_TIMEOUT if end is None else end - time.monotonic()
        if left <= 0:
            raise ProxyError(503, "Konfiguration nicht rechtzeitig lesbar, nichts gesendet", "server_error")
        return left

    @staticmethod
    def _read(path: str) -> str | None:
        parent, name = os.path.split(path)
        try:
            dfd = fs.open_dir(parent or "/")
        except FileNotFoundError:
            return None
        try:
            raw = fs.read_at(dfd, name, 4 << 20)
        finally:
            os.close(dfd)
        return raw.decode("utf-8", "replace") if raw is not None else None

    def config(self) -> dict:
        """Nur {"providers": …} aus config.yaml, siehe read_providers. Gleicher Text: gleiches Ergebnis (Cache, auch
        für Fehler). Gelesen wird YAML nur in einem Thread zugleich, denn es braucht viel Zeit und Speicher."""
        raw = self._read(self.config_yaml) or ""
        if len(raw) > MAX_CONFIG:
            raise ProxyError(503, "config.yaml zu groß", "server_error")
        if not self._yaml_lock.acquire(timeout=self.left()):
            raise ProxyError(503, "Konfiguration nicht rechtzeitig lesbar, nichts gesendet", "server_error")
        try:
            hit = self._cache.get("config")
            if hit is None or hit[0] != raw:
                try:
                    found: dict | None = {"providers": read_providers(raw)}
                except ProxyError:
                    found = None
                hit = self._cache["config"] = (raw, found)
        finally:
            self._yaml_lock.release()
        if hit[1] is None:
            raise ProxyError(503, "config.yaml nicht lesbar", "server_error")
        return hit[1]

    def env(self, name: str) -> str:
        raw = getattr(self._plan, "env", None)
        if raw is None:
            raw = self._read(self.env_file) or ""
            if len(raw) > MAX_CONFIG:
                raise ProxyError(503, ".env zu groß", "server_error")
            if getattr(self._plan, "end", None) is not None:
                self._plan.env = raw
        for line in raw.splitlines():
            m = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$", line)
            if m and m.group(1) == name and not line.lstrip().startswith("#"):
                v = m.group(2).strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                    v = v[1:-1]
                return v
        return ""

    def routing_raw(self) -> str | None:
        return self._read(self.routing_json)


class HfsResolver(Resolver):
    """config.yaml und .env über den Hermes-Dateidienst (nuorb-hfs, als hermes, nur lesend), routing.json direkt
    (Admin-Bereich von nuorb). client: nuorb_hfs.Client oder ein Ersatz mit call(op, **kw) für Tests."""

    def __init__(self, config_yaml: str, env_file: str, routing_json: str, client=None):
        super().__init__(config_yaml, env_file, routing_json)
        if client is None:
            import nuorb_hfs
            client = nuorb_hfs.Client(os.environ.get("NUORB_HFS_SOCKET", nuorb_hfs.SOCKET))
        self.client = client

    def _read_hermes(self, path: str) -> str | None:
        import base64
        try:
            r = self.client.call("read", path=path, max=MAX_CONFIG, timeout=self.left(), max_answer=MAX_CONFIG * 2)
            return base64.b64decode(r["data"], validate=True).decode("utf-8", "replace")
        except FileNotFoundError:
            return None
        except OSError as exc:
            if exc.errno == errno.ENOENT:
                return None
            if exc.errno == errno.EFBIG:
                raise ProxyError(503, f"{os.path.basename(path)} zu groß", "server_error") from None
            raise ProxyError(503, "Hermes-Dateidienst nicht erreichbar", "server_error") from None
        except (KeyError, TypeError, ValueError):   # die Gegenseite läuft als hermes: der Antwort nicht trauen
            raise ProxyError(503, "Hermes-Dateidienst: Antwort ungültig", "server_error") from None

    def _read(self, path: str) -> str | None:   # type: ignore[override]
        if path in (self.config_yaml, self.env_file):
            return self._read_hermes(path)
        return Resolver._read(path)


@dataclass
class Route:
    role: str
    target: str
    label: str
    cloud: bool
    url: str
    model: str
    key: str
    hop: str = "primary"            # primary, fallback:1 …
    reason: str = "primary"         # Code (ASCII, auch in Kopfzeilen)
    reason_text: str = "primär"
    entry: dict | None = None       # bestätigte Zieladresse (targets.json), None: fester Anbieter (Zertifikat genügt)
    # Stand, auf dem die Erlaubnis beruht (still_allowed): Bestätigung, geheimer Wert, Eintrag der Rolle
    proof: tuple = field(default=(), repr=False)

    def info(self) -> dict:
        return {"role": self.role, "route": self.hop, "target": self.target, "model": self.model,
                "cloud": self.cloud, "reason": self.reason, "reason_text": self.reason_text}


@dataclass
class Plan:
    role: str
    routes: list[Route]             # nutzbare Ziele in Reihenfolge (das erste wird zuerst versucht)
    skipped: list[dict]             # übersprungene Ziele mit Grund (nie mit Schlüssel)


# Grund, warum statt des primären Ziels ein Fallback dran ist (Primärziel nach den Regeln übersprungen)
_FORCED = {"sensitive": "lokal erzwungen: sensibel",
           "cloud_client": "lokal erzwungen: Cloud für diesen Client nicht freigegeben",
           "cloud_role": "lokal erzwungen: Cloud für diese Rolle nicht freigegeben"}


def _providers_cfg(cfg: dict) -> dict:
    """providers aus config.yaml. Die Datei gehört hermes: Was kein dict ist, zählt als leer."""
    p = cfg.get("providers")
    return {k: v for k, v in p.items() if isinstance(v, dict)} if isinstance(p, dict) else {}


def role_hops(routes: dict, legacy: dict, role: str) -> tuple[list[tuple[str, dict]], bool, str]:
    """Kette für eine Rolle: [(hop, {target, model})], Cloud-Erlaubnis der Rolle, Quelle.
    Ohne Eintrag in routes.json gilt die Panel-Regel aus routing.json, ohne Fallback. Die Rolle ist dann nicht für
    Cloud freigegeben (Review W3). Wer das will, trägt allow_cloud mit confirm_cloud ein.
    Mit Eintrag: primary (sonst die Panel-Regel), eigene Fallback-Kette, allow_cloud nur wenn dort true."""
    e = (routes.get("roles") or {}).get(role)
    lg = (legacy.get("roles") or {}).get(role)
    if e is None:
        return ([("primary", lg)] if lg else []), False, "routing.json"
    prim = e.get("primary") or lg
    hops = [("primary", prim)] if prim else []
    hops += [(f"fallback:{i + 1}", h) for i, h in enumerate(e.get("fallback") or [])]
    return hops, e.get("allow_cloud") is True, "routes.json"


def _hop_name(hop: str) -> str:
    return "primär" if hop == "primary" else "Fallback " + hop.split(":", 1)[1]


def _confirmed(t: dict, confirmed: dict) -> dict:
    """Bestätigte Zieladresse für ein Ziel aus config.yaml (Review W1). Ohne Bestätigung oder bei abweichender Adresse
    503, bevor ein Schlüssel gelesen wird. Die Meldung nennt die Adresse aus config.yaml nicht (gehört hermes)."""
    entry = confirmed.get(t["id"])
    if entry is None:
        raise ProxyError(503, f"Die Adresse von Ziel „{t['id']}“ ist nicht bestätigt, nichts gesendet. {PANEL_HINT}",
                         "server_error", code="unconfirmed")
    try:
        same = providers_module().check_url(t.get("url")) == entry["url"]
    except ValueError:
        same = False
    if not same:
        raise ProxyError(503, f"Die eingestellte Adresse von Ziel „{t['id']}“ weicht von der bestätigten ab, nichts "
                              f"gesendet. {PANEL_HINT}, aber nur, wenn du sie selbst geändert hast", "server_error",
                         code="address_changed")
    if "key" not in entry or (entry["owner"] is not None and not entry.get("peer")):
        raise ProxyError(503, f"Die Bestätigung von Ziel „{t['id']}“ ist unvollständig, nichts gesendet. {PANEL_HINT}",
                         "server_error", code="unconfirmed")
    return entry


def key_matches(t: dict, entry: dict, key: str, secret: bytes | None) -> bool:
    return secret is not None and hmac.compare_digest(key_fingerprint(secret, t["id"], entry["url"], key), entry["key"])


def _build(res: Resolver, cfg: dict, tg: dict, role: str, hop: str, rule: dict, client: dict, role_cloud: bool,
           sensitive: bool, routes: dict, confirmed: dict, secret: bytes | None) -> Route:
    """Ein Ziel der Kette prüfen (Adresse bestätigt, dann die Cloud-Regeln) und Adresse samt Schlüssel auflösen."""
    pv = providers_module()
    t = tg.get(rule["target"])
    if t is None:
        raise ProxyError(503, "Ziel nicht (mehr) eingerichtet", "server_error", code="unknown_target")
    if t["id"] in UNSUPPORTED:
        raise ProxyError(400, UNSUPPORTED[t["id"]], code="unsupported")
    fixed = pv.CATALOG.get(t["id"])          # feste https-Adresse, hier ist nur der Schlüssel zu bestätigen
    entry = None if fixed else _confirmed(t, confirmed)
    cloud = entry is None or entry["cloud"] or pv.is_cloud_model(rule["model"])
    if cloud:
        # M13-03: Cloud nur, wenn nicht sensibel UND der Client UND die Rolle es ausdrücklich erlauben
        if sensitive:
            raise ProxyError(403, "Vertrauliche Anfrage: Cloud-Ziel nicht erlaubt", "permission_denied", code="sensitive")
        if client.get("allow_cloud") is not True:
            raise ProxyError(403, "Cloud-Ziele für diesen Client nicht freigegeben", "permission_denied",
                             code="cloud_client")
        if role_cloud is not True:
            raise ProxyError(403, "Cloud-Ziele für diese Rolle nicht freigegeben", "permission_denied",
                             code="cloud_role")
        if (client.get("budget") or {}).get("cost_day") and not price_of(routes, t["id"], rule["model"]):
            raise ProxyError(403, "Kostenbudget gesetzt, für dieses Cloud-Modell ist aber kein Preis konfiguriert",
                             "permission_denied", code="no_price")
    key = target_key(res, cfg, t)
    if fixed and not key:
        raise ProxyError(502, f"Schlüssel für {fixed['label']} fehlt", "server_error", code="no_key")
    ok = entry or _confirmed(t, confirmed)
    if not key_matches(t, ok, key, secret):
        raise ProxyError(503, f"Der Schlüssel von Ziel „{t['id']}“ ist nicht der bestätigte, nichts gesendet. "
                              f"{PANEL_HINT}, aber nur, wenn du den Schlüssel selbst geändert hast", "server_error",
                         code="key_changed")
    # die bestätigte Adresse, nicht die aus config.yaml
    base = ok["url"] + ("/openai" if t["id"] == "gemini" else "")
    return Route(role, t["id"], t["label"], cloud, base + "/chat/completions", rule["model"], key, hop, entry=entry,
                 proof=(ok, secret, (routes.get("roles") or {}).get(role)))


def plan(res: Resolver, client: dict, alias: Any, sensitive: bool, routes: dict | None = None,
         confirmed: dict | None = None, secret: bytes | None = None) -> Plan:
    """Route für eine Anfrage: Rolle aus dem Alias, Kette aus routes.json bzw. routing.json, jedes Ziel einzeln
    gegen die Regeln geprüft. Ein Cloud-Ziel, das die Regeln verbieten, wird nie benutzt, auch nicht als Fallback.
    confirmed und secret: bestätigte Ziele (load_targets) und der Wert für die Fingerabdrücke der Schlüssel
    (fingerprint_secret). Ohne sie ist kein Ziel nutzbar. Liest über den Resolver und kann blockieren: nie direkt in
    der Ereignisschleife aufrufen."""
    pv = providers_module()
    if not isinstance(alias, str) or not alias.startswith(ALIAS_PREFIX):
        raise ProxyError(404, "Modell: nur nuorb/<rolle> (siehe /v1/models)", "model_not_found")
    role = alias[len(ALIAS_PREFIX):]
    if role not in pv.ROLES:
        raise ProxyError(404, "Rolle unbekannt", "model_not_found")
    if role not in client["roles"]:
        raise ProxyError(403, "Rolle für diesen Client nicht freigegeben", "permission_denied")
    routes = routes if routes is not None else empty_routes()
    confirmed = confirmed or {}
    # W2: „immer sensibel“ je Client oder Rolle kann der Client nicht abschalten
    sensitive = sensitive or client.get("sensitive") is True or \
        (routes["roles"].get(role) or {}).get("sensitive") is True
    cfg = res.config()
    tg = pv.targets(_providers_cfg(cfg), LOCAL_PROVIDER, confirmed)
    rt = pv.load_routing(res.routing_raw(), tg)
    if rt.get("problem"):
        raise ProxyError(503, "Routing-Regeln ungültig, nichts weitergeleitet", "server_error")
    hops, role_cloud, _src = role_hops(routes, rt, role)
    if not hops:
        raise ProxyError(404, "Für diese Rolle ist im Panel kein Modell zugewiesen", "model_not_found")
    usable: list[Route] = []
    skipped: list[dict] = []
    first_err: ProxyError | None = None
    for hop, rule in hops:
        try:
            usable.append(_build(res, cfg, tg, role, hop, rule, client, role_cloud, sensitive, routes,
                                 confirmed, secret))
        except ProxyError as e:
            skipped.append({"route": hop, "target": rule["target"], "reason": e.code, "reason_text": e.msg})
            first_err = first_err or e
    if not usable:
        assert first_err is not None
        if len(hops) > 1:
            first_err.msg += " (kein Fallback-Ziel nutzbar)"
        first_err.info = {"role": role, "route": None, "skipped": skipped}
        raise first_err
    first = usable[0]
    if first.hop != "primary":
        p = skipped[0] if skipped and skipped[0]["route"] == "primary" else None
        if p is None:
            first.reason, first.reason_text = "fallback:no_primary", "fallback: keine primäre Regel"
        elif p["reason"] in _FORCED and not first.cloud:
            first.reason, first.reason_text = "local_forced:" + p["reason"], _FORCED[p["reason"]]
        else:
            first.reason = f"fallback:{p['reason']}"
            first.reason_text = f"fallback: primär nicht nutzbar ({p['reason_text']})"
    return Plan(role, usable, skipped)


def still_allowed(state_dir: str, route: Route, cid: str, client: dict) -> None:
    """Direkt vor dem Senden (Review 3c Y4, 3d Z7): Zugang, Bestätigung, geheimer Wert und der Eintrag der Rolle in
    routes.json müssen noch genau die sein, mit denen geplant wurde. Sonst ProxyError (401 oder 503), nichts senden."""
    check_lock(state_dir)
    check_gate(state_dir)
    if load_clients(state_dir).get(cid) != client:
        raise ProxyError(401, "Token fehlt oder ungültig", "authentication_error", code="client_revoked")
    now = (load_targets(state_dir).get(route.target), fingerprint_secret(state_dir),
           load_routes(state_dir)["roles"].get(route.role))
    if now != route.proof:
        raise ProxyError(503, f"Die Freigabe für Ziel „{route.target}“ wurde während der Anfrage geändert, nichts "
                              "gesendet", "server_error", code="revoked")


def is_sensitive(values: list[str]) -> bool:
    """X-NuOrb-Sensitive (Review W2): Nur eine fehlende Kopfzeile oder genau ein Wert „0“ heißt nicht sensibel."""
    return values not in ([], ["0"])


def sanitize(body) -> dict:
    if not isinstance(body, dict):
        raise ProxyError(400, "JSON-Objekt erwartet")
    extra = sorted(set(body) - CHAT_FIELDS)
    if extra:
        raise ProxyError(400, "Nicht unterstützte Felder: " + ", ".join(extra)[:200])
    if not isinstance(body.get("messages"), list) or not body["messages"]:
        raise ProxyError(400, "messages fehlt")
    if body.get("n") not in (None, 1):
        raise ProxyError(400, "n muss 1 sein")
    if "stream" in body and type(body["stream"]) is not bool:
        raise ProxyError(400, "stream: true oder false")
    out = dict(body)
    if out.get("stream"):
        out["stream_options"] = {"include_usage": True}
    else:
        out.pop("stream_options", None)
    return out


def _redact(text: str, key: str) -> str:
    """Schlüssel ersetzen, erst danach kürzen (Review W13: sonst bleibt an der Grenze sein Anfang stehen)."""
    t = text
    if key and len(key) >= 6:
        t = t.replace(key, "‹verborgen›")
    return re.sub(r"(?i)bearer\s+[A-Za-z0-9._\-]{8,}", "Bearer ‹verborgen›", t)[:2000]


def _usage_of(obj) -> dict | None:
    """usage aus der Antwort, streng geprüft (Review W5). Alle drei Zahlen müssen da sein: ganze Zahlen (kein bool),
    nicht negativ, höchstens MAX_COUNT, mindestens ein Eingabetoken. Sonst None, dann wird geschätzt. Die Gesamtzahl
    ist nie kleiner als die Summe. cost (tatsächliche Kosten) nur, wenn der Anbieter einen gültigen Betrag nennt."""
    u = obj.get("usage") if isinstance(obj, dict) else None
    if not isinstance(u, dict):
        return None
    zahlen: list[Any] = [u.get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens")]
    p, c, t = zahlen
    if not all(type(x) is int and 0 <= x <= MAX_COUNT for x in (p, c, t)) or p < 1:
        return None
    out = {"prompt": p, "completion": c, "total": max(t, p + c)}
    if _is_amount(u.get("cost")):
        out["cost"] = u["cost"]
    return out


def route_headers(info: dict | None) -> dict:
    """Kopfzeilen jeder Antwort nach der Routenwahl (nur ASCII: Codes, keine Texte)."""
    if not info or not info.get("route"):
        return {"X-NuOrb-Role": info["role"]} if info and info.get("role") else {}
    return {"X-NuOrb-Role": info["role"], "X-NuOrb-Route": info["route"], "X-NuOrb-Route-Reason": info["reason"],
            "X-NuOrb-Target": info["target"], "X-NuOrb-Model": info["model"][:160]}


# ------------------------------------------------------------------ ASGI-App
class ClientGone(Exception):
    """Der Client hat getrennt."""


class Out:
    """send() einer Anfrage mit Zustand: Antwort begonnen, vollständig, Stream? abort_status: Status für usage.jsonl,
    wenn der laufende Versuch abgebrochen wird (499 Client getrennt, 504 Gesamtfrist)."""

    def __init__(self, send):
        self._send = send
        self.started, self.finished, self.stream, self.abort_status = False, False, False, 499

    async def __call__(self, msg) -> None:
        self.started = True                     # schon vor dem Senden: danach nie eine zweite Antwort beginnen
        try:
            await self._send(msg)
        except OSError:
            raise ClientGone from None
        if msg["type"] == "http.response.body" and not msg.get("more_body", False):
            self.finished = True

    async def end_with_error(self, e: ProxyError) -> None:
        """Begonnenen Stream als SSE-Fehler beenden, ohne [DONE]. Der Client darf ihn nicht für vollständig halten."""
        if self.stream and not self.finished:
            data = json.dumps({"error": {"message": e.msg, "type": e.kind}}, ensure_ascii=False)
            await self({"type": "http.response.body", "body": f"\n\ndata: {data}\n\n".encode(), "more_body": False})


def make_app(resolver: Resolver, state_dir: str = STATE, transport=None):
    """Starlette-App. transport: httpx-Transport für Tests."""
    import httpx
    from starlette.applications import Starlette
    from starlette.requests import ClientDisconnect, Request
    from starlette.responses import JSONResponse, Response
    from starlette.routing import Route as SRoute

    usage = Usage(state_dir)
    inflight = Inflight()

    def err(e: ProxyError, info: dict | None = None) -> JSONResponse:
        info = info or e.info
        body: dict = {"error": {"message": e.msg, "type": e.kind}}
        if info:
            body["nuorb"] = info
        return JSONResponse(body, status_code=e.status, headers=route_headers(info))

    def auth(request: Request, expect: str | None = None) -> tuple[str, dict]:
        """Client aus der aktuellen clients.json. expect: Es muss noch derselbe Client sein (Widerruf, Review W8)."""
        check_lock(state_dir)                     # Z8: ohne benutzbare Sperrdatei wird nichts gesendet
        check_gate(state_dir)                     # B3: Sendesperre nach einem gescheiterten Widerruf
        hit = find_client(load_clients(state_dir), request.headers.get("authorization", ""))
        if not hit or (expect is not None and hit[0] != expect):
            raise ProxyError(401, "Token fehlt oder ungültig", "authentication_error")
        return hit

    async def reading(fn, *args):
        """Aufrufe, die über den Resolver lesen, in eigenen Threads und mit Frist (Review 3b X5). Dieselbe Frist endet
        auch im Thread (Review 3c Y2), sonst bliebe er danach belegt. Das Warten auf einen Platz zählt mit."""
        end = time.monotonic() + PLAN_TIMEOUT

        def run():
            with resolver.bounded(end):
                resolver.left()
                return fn(*args)
        try:
            return await in_pool(PLAN_POOL, PLAN_TIMEOUT, run)
        except asyncio.TimeoutError:
            raise ProxyError(503, "Konfiguration nicht rechtzeitig lesbar (Hermes-Dateidienst), nichts gesendet",
                             "server_error") from None

    def model_list(client: dict) -> list[dict]:
        pv = providers_module()
        routes = load_routes(state_dir)
        confirmed = load_targets(state_dir)
        tg = pv.targets(_providers_cfg(resolver.config()), LOCAL_PROVIDER, confirmed)
        rt = pv.load_routing(resolver.routing_raw(), tg)

        def ready(t: dict) -> bool:
            try:
                return bool(_confirmed(t, confirmed))
            except ProxyError:
                return False
        data = []
        for r in client["roles"]:
            hops, role_cloud, src = role_hops(routes, rt, r)
            hops = [(h, x) for h, x in hops if x["target"] in tg]
            if not hops:
                continue
            first = hops[0][1]
            data.append({"id": ALIAS_PREFIX + r, "object": "model", "owned_by": "nuorb",
                         "nuorb": {"target": tg[first["target"]]["label"], "cloud": pv.rule_cloud(first, tg),
                                   "confirmed": ready(tg[first["target"]]), "source": src,
                                   "allow_cloud": bool(role_cloud and client.get("allow_cloud")),
                                   "fallback": [{"target": tg[x["target"]]["label"], "cloud": pv.rule_cloud(x, tg),
                                                 "confirmed": ready(tg[x["target"]])} for h, x in hops[1:]]}})
        return data

    async def models(request: Request):
        try:
            return JSONResponse({"object": "list", "data": await reading(model_list, auth(request)[1])})
        except ProxyError as e:
            return err(e)

    async def read_body(request: Request) -> bytes:
        raw = bytearray()
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > MAX_BODY:
                raise ProxyError(413, "Anfrage zu groß")
        return bytes(raw)

    async def gone(receive) -> None:
        while (await receive())["type"] != "http.disconnect":
            pass

    class Chat:
        """POST /v1/chat/completions als ASGI-App: Platz, Fristen und Abrechnung hängen an diesem einen Aufruf, nicht
        an einem Generator, der vielleicht nie startet (Review W6)."""

        async def __call__(self, scope, receive, send) -> None:
            out = Out(send)
            request = Request(scope, receive)
            slot: Slot | None = None
            try:
                cid, client = auth(request)
                slot = inflight.enter(cid, client, limits_of(load_routes(state_dir)))   # Platz schon vor dem Body
                await self.handle(request, receive, out, cid, slot)
            except ProxyError as e:
                if not out.started:
                    with contextlib.suppress(ClientGone):
                        await err(e)(scope, receive, out)
            except (ClientDisconnect, ClientGone):
                pass
            finally:
                if slot is not None:
                    slot.release()

        async def handle(self, request: Request, receive, out: Out, cid: str, slot: Slot) -> None:
            try:
                raw = await asyncio.wait_for(read_body(request), BODY_TIMEOUT)
            except asyncio.TimeoutError:
                raise ProxyError(408, f"Anfrage nicht innerhalb von {BODY_TIMEOUT:g} s vollständig", "timeout") from None
            _, client = auth(request, cid)       # W8: Widerruf während des Bodys wirkt noch vor dem Senden
            try:
                body = sanitize(json.loads(raw or b"null"))
            except (ValueError, RecursionError):
                raise ProxyError(400, "kein gültiges JSON") from None
            routes = load_routes(state_dir)
            pl = await reading(plan, resolver, client, body.get("model"),
                               is_sensitive(request.headers.getlist("x-nuorb-sensitive")), routes,
                               load_targets(state_dir), fingerprint_secret(state_dir))
            work = asyncio.ensure_future(forward(request, out, cid, body, len(raw), pl, routes, slot))
            watch = asyncio.ensure_future(gone(receive))
            expired = False
            try:
                await asyncio.wait({work, watch}, timeout=TOTAL_TIMEOUT, return_when=asyncio.FIRST_COMPLETED)
                expired = not work.done() and not watch.done()
                if expired:
                    out.abort_status = 504
            finally:                              # auch beim Beenden des Dienstes: nichts läuft im Hintergrund weiter
                watch.cancel()
                work.cancel()
                await asyncio.gather(work, watch, return_exceptions=True)
            if expired:
                e = ProxyError(504, f"Gesamtfrist von {TOTAL_TIMEOUT:g} s überschritten", "timeout")
                if not out.started:
                    raise e
                with contextlib.suppress(ClientGone, asyncio.TimeoutError):
                    await asyncio.wait_for(out.end_with_error(e), 5)
            elif not work.cancelled():
                work.result()                     # Ausnahme weitergeben

    async def forward(request: Request, out: Out, cid: str, body: dict, raw_len: int, pl: Plan, routes: dict,
                      slot: Slot) -> None:
        """Kette der Reihe nach versuchen. Fallback nur vor dem ersten Byte an den Client: Verbindungsfehler,
        nicht bestätigte Lage des Ziels, HTTP 5xx und RETRY_STATUS. Andere Antworten gehen an den Client."""
        limits = limits_of(routes)
        runtime: tuple[str, str] | None = None
        for i, route in enumerate(pl.routes):
            more = i + 1 < len(pl.routes)
            _, client = auth(request, cid)       # Widerruf wirkt auch vor einem Fallback
            if runtime:
                route.reason, route.reason_text = runtime
            info = route.info()
            if route.cloud and not slot.cloud_enter(limits):
                if more:
                    runtime = ("fallback:cloud_parallel",
                               f"fallback: {_hop_name(route.hop)} übersprungen, Cloud-Parallelgrenze erreicht")
                    continue
                e = ProxyError(429, "Zu viele parallele Cloud-Anfragen (höchstens "
                                    f"{limits['parallel_cloud']})", "rate_limit_exceeded")
                e.info = info
                raise e
            try:
                with Attempt(usage, cid, client, route, routes, raw_len, out) as a:
                    runtime = await attempt(request, out, a, body, info, more)
            except (ProxyError, ClientGone):
                raise
            except Exception as exc:              # unerwartet, aber schon abgerechnet (Attempt): ohne Einzelheiten melden
                print(f"[nuorb-llmproxy] Anfrage abgebrochen: {exc.__class__.__name__}", flush=True)
                e = ProxyError(500, "Interner Fehler im Proxy", "server_error")
                e.info = info
                if out.started:
                    await out.end_with_error(e)
                    return
                raise e from None
            finally:
                slot.cloud_leave()
            if runtime is None:
                return

    async def connect(c: httpx.AsyncClient, a: Attempt, send: dict, headers: dict) -> httpx.Response:
        """Anfrage senden. Ziele aus config.yaml: nur zu geprüften IPs, kein zweites DNS. Die nächste IP kommt nur
        dran, wenn die Verbindung nicht zustande kam, dann ist noch nichts gesendet."""
        route = a.route
        entry = route.entry

        def allowed() -> None:
            still_allowed(state_dir, route, a.cid, a.client)

        async def trace(event: str, info: dict) -> None:
            """Haken von httpcore. Ein Fehler hier verwirft die Verbindung. „started“ der Kopfzeilen kommt nach TCP und
            TLS und vor dem ersten Byte der Anfrage (Review 3d Z7). Zwischen dieser Prüfung und dem Schreiben liegt
            kein await. Der Body folgt getrennt und wird ebenso geprüft."""
            if event == "connection.connect_tcp.complete" and entry is not None and entry["owner"] is not None:
                await check_peer(info["return_value"], entry)
            elif event.endswith(".send_request_headers.started"):
                allowed()
                a.on_wire = True
            elif event.endswith(".send_request_body.started"):
                allowed()

        async def check_peer(conn, entry: dict) -> None:
            try:                                  # verbunden, auch bei https noch nichts gesendet
                confirmed_listener(route.target, port, entry)
                # X3: Wer hat genau diese Verbindung angenommen? Das Warten darauf in einem eigenen Thread.
                why = await asyncio.get_running_loop().run_in_executor(
                    PEER_POOL, peer_problem, conn.get_extra_info("socket"), entry["peer"])
                if why:
                    raise ProxyError(503, f"Ziel „{route.target}“ auf diesem Server: Die Verbindung wurde nicht "
                                          f"(rechtzeitig) vom bestätigten Benutzer angenommen. Nichts gesendet. Hat sich "
                                          f"der Dienst geändert: {PANEL_HINT}", "server_error", code="listener")
            except BaseException:                 # auch beim Abbruch der Anfrage: diese Verbindung nie benutzen
                await conn.aclose()
                raise
        if entry is None:                         # Katalog: feste https-Adresse, das Zertifikat belegt den Anbieter
            allowed()
            a.sent = True
            try:
                return await c.send(c.build_request("POST", route.url, json=send, headers=headers,
                                                    extensions={"trace": trace}), stream=True)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                a.sent = False
                raise
            except ProxyError:                    # aus trace: abgelehnt, meist noch vor den Kopfzeilen
                a.sent = a.on_wire
                raise
        url = httpx.URL(route.url)
        host, port = url_host_port(route.url)
        ips = await checked_ips(route.target, route.url, entry)
        ext: dict = {"trace": trace}
        if url.scheme == "https":
            ext["sni_hostname"] = host            # SNI und Zertifikat prüfen den Namen, nicht die IP
        last: Exception | None = None
        for ip in ips[:4]:
            req = c.build_request("POST", url.copy_with(host=ip), json=send,
                                  headers={**headers, "Host": url.netloc.decode("ascii")}, extensions=ext)
            allowed()                             # nach der Namensauflösung, vor jeder Verbindung
            a.sent = True
            try:
                return await c.send(req, stream=True)
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                a.sent, last = False, exc
            except ProxyError:
                a.sent = a.on_wire
                raise
        assert last is not None
        raise last

    async def read_some(up: httpx.Response, limit: int) -> bytes:
        """Höchstens limit Bytes einer Fehlerantwort, auch wenn die Gegenstelle dabei abbricht."""
        data = bytearray()
        with contextlib.suppress(httpx.HTTPError):
            async for chunk in up.aiter_bytes():
                data += chunk
                if len(data) >= limit:
                    break
        return bytes(data[:limit])

    async def attempt(request: Request, out: Out, a: Attempt, body: dict, info: dict,
                      more: bool) -> tuple[str, str] | None:
        """Ein Versuch. None: beantwortet. Sonst (Code, Text) als Grund für das nächste Ziel."""
        route, stream = a.route, bool(body.get("stream"))
        name = _hop_name(route.hop)

        def unreachable(exc: Exception) -> tuple[str, str]:
            a.settle(502, more=more)
            if more:
                return "fallback:unreachable", f"fallback: {name} nicht erreichbar ({exc.__class__.__name__})"
            e = ProxyError(502, f"Anbieter nicht erreichbar ({exc.__class__.__name__})", "server_error")
            e.info = info
            raise e from None

        headers = {"Content-Type": "application/json", "Accept": "text/event-stream" if stream else "application/json",
                   "Accept-Encoding": "identity"}
        if route.key:
            headers["Authorization"] = f"Bearer {route.key}"
        # W4: trust_env=False für alle Ziele. Ein Proxy aus der Umgebung bekäme bei http-Zielen Inhalt und Schlüssel und
        # würde die geprüfte Verbindung umgehen. SSL_CERT_FILE aus der Umgebung könnte auch bei Cloud-Zielen eine
        # fremde CA einschleusen.
        async with httpx.AsyncClient(timeout=httpx.Timeout(READ_TIMEOUT, connect=CONNECT_TIMEOUT), follow_redirects=False,
                                     transport=transport, trust_env=False) as c:
            try:
                up = await connect(c, a, {**body, "model": route.model}, headers)
            except ProxyError as e:               # Adresse oder Lauscher passt nicht: nichts gesendet
                a.settle(e.status, more=more)
                if more:
                    return f"fallback:{e.code}", f"fallback: {name} nicht nutzbar ({e.msg})"
                e.info = {**info, "reason": e.code, "reason_text": e.msg}
                raise
            except httpx.HTTPError as exc:
                return unreachable(exc)
            try:
                if up.status_code >= 300:
                    text = (await read_some(up, min(MAX_ERR, MAX_RESP))).decode("utf-8", "replace")
                    again = more and (up.status_code >= 500 or up.status_code in RETRY_STATUS)
                    a.settle(up.status_code, more=again, answered=True)
                    if again:
                        return "fallback:upstream_status", f"fallback: {name} antwortet HTTP {up.status_code}"
                    await JSONResponse({"error": {"message": _redact(f"Anbieter: HTTP {up.status_code}: {text}", route.key),
                                                  "type": "upstream_error"}, "nuorb": info},
                                       status_code=502 if up.status_code < 400 else up.status_code,
                                       headers=route_headers(info))(request.scope, request.receive, out)
                    return None
                if stream:
                    await relay(out, a, up, info)
                    return None
                data = bytearray()
                try:
                    async for chunk in up.aiter_bytes():
                        data += chunk
                        a.seen += len(chunk)
                        if a.seen > MAX_RESP:
                            a.settle(502)
                            big = ProxyError(502, "Antwort des Anbieters zu groß", "server_error")
                            big.info = info
                            raise big
                except httpx.HTTPError as exc:
                    return unreachable(exc)
                a.note(bytes(data))
                a.settle(200)
                await Response(bytes(data), media_type="application/json", headers=route_headers(info))(
                    request.scope, request.receive, out)
                return None
            finally:
                await up.aclose()

    async def relay(out: Out, a: Attempt, up: httpx.Response, info: dict) -> None:
        """Stream weitergeben. Abgerechnet und geschlossen wird vor dem letzten Teil: Danach kann der Client sofort
        trennen."""
        out.stream = True
        head = {"content-type": "text/event-stream; charset=utf-8", **route_headers(info)}
        await out({"type": "http.response.start", "status": 200,
                   "headers": [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in head.items()]})

        def line_usage(line: bytes) -> None:
            if line.startswith(b"data:") and b'"usage"' in line:
                a.note(line[5:])
        buf = b""
        problem: ProxyError | None = None
        try:
            async for chunk in up.aiter_bytes():   # entpackt (gzip), Kopf content-encoding geht nicht weiter
                a.seen += len(chunk)
                if a.seen > MAX_RESP:
                    problem = ProxyError(502, "Antwort des Anbieters zu groß, abgebrochen", "server_error")
                    break
                *lines, buf = (buf + chunk).split(b"\n")
                for line in lines:
                    line_usage(line)
                if len(buf) > MAX_LINE:           # überlange Zeile: nicht sammeln, dann wird geschätzt
                    buf, a.bad = b"", True
                await out({"type": "http.response.body", "body": chunk, "more_body": True})
        except httpx.HTTPError as exc:
            problem = ProxyError(502, f"Anbieter hat die Antwort abgebrochen ({exc.__class__.__name__})", "server_error")
        line_usage(buf)
        a.settle(502 if problem else 200)
        await up.aclose()
        if problem:
            await out.end_with_error(problem)
        else:
            await out({"type": "http.response.body", "body": b"", "more_body": False})

    app = Starlette(routes=[SRoute("/v1/models", models, methods=["GET"]),
                            SRoute("/v1/chat/completions", Chat(), methods=["POST"])])
    app.state.usage = usage
    app.state.inflight = inflight
    return app


# ------------------------------------------------------------------ Panel „KI-Zugänge“ (admin_main.py ruft nur das auf)
class NeedsCloud(PanelError):
    """Die Adresse gehört zur Cloud: erst nach ausdrücklicher Rückfrage mit confirm_cloud: true (Review 3b X2)."""


class NeedsLoosen(PanelError):
    """Änderungen, die Rechte lockern: erst nach ausdrücklicher Bestätigung genau dieser Liste (Review 3c Y5)."""

    def __init__(self, loosens: list[str]):
        super().__init__("Diese Änderungen lockern den Schutz und müssen einzeln bestätigt werden: " + ", ".join(loosens))
        self.loosens = loosens


def panel_api(op: str, body: dict | None = None, ref: str | None = None, state_dir: str | None = None,
              targets: dict | None = None, resolver: Resolver | None = None) -> dict:
    """Wie _panel_op. Änderungen, die Rechte wegnehmen können, haben eine Frist. Gehen sie wegen Platte, Sperre oder
    Frist schief, sagt NotSaved, was gilt (B3)."""
    args = (op, body, ref, state_dir, targets, resolver)
    if op not in ("role_flags", "routing_set", "target_remove", "gate_open"):
        return _panel_op(*args)
    try:
        return bounded(REVOKE_TIMEOUT, _panel_op, *args)
    except ProxyError as exc:
        if exc.code != "lock":
            raise
        raise NotSaved(_why(exc)) from None
    except (Busy, OSError, TimeoutError) as exc:
        raise NotSaved(_why(exc)) from None


def _panel_op(op: str, body: dict | None = None, ref: str | None = None, state_dir: str | None = None,
              targets: dict | None = None, resolver: Resolver | None = None) -> dict:
    """gate_open {confirm: true}: alle Zugänge widerrufen und das Senden wieder erlauben (B3). Weitere: overview, create, revoke, routing, routing_set, targets, target_confirm, target_remove, targets_reset,
    role_flags, lock_repair. routing_set {routes, rev, confirm_cloud?, confirm_loosen?} (Review 3d Z8). Das Token
    steht nur in der Antwort von create (einmal) bzw. in der Übergabedatei. allow_cloud (Client wie Rolle) verlangt confirm_cloud: true, revoke verlangt confirm: true.
    targets: providers.targets(…) des Panels; routing_set prüft damit, dass jedes Ziel existiert, und meldet
    Cloud-Ziele (ohne targets: nur Aufbau, Ziele prüft der Proxy bei jeder Anfrage).
    target_confirm {target, url, confirm: true, confirm_cloud?} (Review W1): url muss genau die Adresse sein, die
    gerade eingestellt ist. So kann hermes sie zwischen Anzeige und Bestätigung nicht austauschen. Dabei werden alle
    aufgelösten IPs und auf diesem Server Lauscher und Gegenstelle geprüft, und der Schlüssel wird gebunden. Ist es ein
    Cloud-Ziel und confirm_cloud fehlt: NeedsCloud. target_remove (ref: Ziel, confirm: true). targets_reset
    {confirm: true}: nur bei beschädigter targets.json oder fingerprint.key, legt die Datei beiseite und löscht
    nichts. resolver: liest die Schlüssel, Standard default_resolver()."""
    state_dir = state_dir or STATE
    body = body if isinstance(body, dict) else {}
    pv = providers_module()
    if op == "overview":
        return {"clients": public_clients(state_dir), "usage": usage_summary(state_dir),
                "roles": pv.ROLE_LABELS, "port": PORT, "handoff_available": os.path.isdir(HANDOFF_DIR),
                "handoff_dir": HANDOFF_DIR, "single_process": True, "lock": lock_status(state_dir),
                "gate": gate_status(state_dir)}
    if op == "gate_open":
        if gate_status(state_dir)["open"]:
            raise PanelError("Die Sendesperre ist nicht gesetzt, nichts geändert")
        if body.get("confirm") is not True:
            raise PanelError("Bitte bestätigen (confirm: true)")
        return {"opened": True, "revoked": open_gate(state_dir)}
    if op == "lock_repair":
        return _panel_lock_repair(state_dir, body)
    if op == "create":
        extra = set(body) - {"name", "roles", "allow_cloud", "confirm_cloud", "tokens_day", "requests_day", "handoff",
                             "cost_day", "parallel", "sensitive"}
        if extra:
            raise PanelError("Unbekannte Felder: " + ", ".join(sorted(map(str, extra)))[:200])
        allow = body.get("allow_cloud", False)
        sens = body.get("sensitive", False)
        if type(allow) is not bool or type(sens) is not bool or type(body.get("handoff", False)) is not bool:
            raise PanelError("allow_cloud, sensitive und handoff: true oder false")
        if allow and body.get("confirm_cloud") is not True:
            raise PanelError("Cloud-Ziele für diesen Zugang bitte ausdrücklich bestätigen")
        limits = {}
        for k in ("tokens_day", "requests_day"):
            v = body.get(k, 0)
            if type(v) is not int or not 0 <= v <= 10**10:
                raise PanelError(f"{k}: ganze Zahl ab 0 (0 = ohne Grenze)")
            limits[k] = v
        if not _is_amount(body.get("cost_day", 0)):
            raise PanelError("cost_day: Zahl ab 0 (0 = kein Kostenbudget)")
        if type(body.get("parallel", 0)) is not int or not 0 <= body.get("parallel", 0) <= MAX_PARALLEL:
            raise PanelError(f"parallel: ganze Zahl 0 bis {MAX_PARALLEL} (0 = Standard)")
        limits["cost_day"], limits["parallel"] = body.get("cost_day", 0), body.get("parallel", 0)
        roles = body.get("roles")
        if not isinstance(roles, list) or not roles or not all(isinstance(r, str) for r in roles):
            raise PanelError("Mindestens eine Rolle wählen")
        name = body.get("name")
        handoff = name if body.get("handoff") else None
        try:
            cid, token = issue_client(state_dir, name, roles, allow_cloud=allow, sensitive=sens,
                                      handoff=handoff, **limits)
        except PanelError:                       # Conflict bleibt Conflict
            raise
        except ValueError as exc:
            raise PanelError(str(exc)) from None
        if handoff:
            return {"id": cid, "token": None, "handoff": f"{HANDOFF_DIR.rstrip('/')}/{handoff}.token"}
        return {"id": cid, "token": token, "handoff": None}
    if op == "revoke":
        if not isinstance(ref, str) or not _CLIENT_ID.fullmatch(ref):
            raise PanelError("Zugang unbekannt")
        if body.get("confirm") is not True:
            raise PanelError("Bitte bestätigen (confirm: true)")
        if not revoke_client(state_dir, ref):
            raise PanelError("Zugang unbekannt")
        return {"revoked": ref}
    if op == "routing":
        try:
            rt, rev = load_routes_rev(state_dir)
            problem = None
        except ProxyError as exc:
            rt, rev, problem = empty_routes(), "", exc.msg
        return {"routes": rt, "rev": rev, "problem": problem, "roles": pv.ROLE_LABELS, "defaults": DEFAULT_LIMITS,
                "max_fallback": MAX_ROUTE_FALLBACK, "file": f"{state_dir.rstrip('/')}/{ROUTES_FILE}"}
    if op == "routing_set":
        if set(body) - {"routes", "confirm_cloud", "rev", "confirm_loosen"}:
            raise PanelError("Unbekannte Felder")
        try:
            rt = check_routes(body.get("routes"), targets)
        except ValueError as exc:
            raise PanelError(f"Routing: {exc}") from None
        # W3: Jedes Speichern mit allow_cloud braucht die Bestätigung. Ohne Eintrag gilt gesperrt, darum deckt das
        # jeden Weg von gesperrt nach freigegeben ab (neues Ziel, „immer sensibel“ aufheben, Preis ergänzen).
        # Änderungen an routing.json verlangen sie im Panel ebenfalls (providers.routing_changes).
        cloud = sorted(r for r, e in rt["roles"].items() if e["allow_cloud"])
        cloud_targets = sorted({h["target"] for e in rt["roles"].values()
                                for h in [*([e["primary"]] if e.get("primary") else []), *e["fallback"]]
                                if targets and pv.rule_cloud(h, targets)})
        if cloud and body.get("confirm_cloud") is not True:
            raise PanelError("Cloud für diese Rollen bitte ausdrücklich bestätigen: " + ", ".join(cloud))
        # Review 3d Z8: Hier wird die ganze Datei ersetzt, darum immer mit dem aktuellen Stand, und jede Lockerung muss
        # genau bestätigt sein. Eine beschädigte Datei wird nie überschrieben (targets_reset legt sie beiseite).
        with state_lock(state_dir):
            old, rev = load_routes_rev(state_dir)
            if body.get("rev") != rev:
                raise Conflict("Das Routing wurde inzwischen geändert, nichts gespeichert. Bitte neu laden und prüfen")
            loosens = loosened(old, rt)
            if loosens and body.get("confirm_loosen") != loosens:
                raise NeedsLoosen(loosens)
            _write_state(state_dir, ROUTES_FILE, rt)
        return {"saved": True, "routes": rt, "cloud_roles": cloud, "cloud_targets": cloud_targets, "loosened": loosens}
    if op == "role_flags":
        return _panel_role_flags(state_dir, body)
    if op == "targets":
        return _panel_targets(state_dir, targets or {}, resolver or default_resolver())
    if op == "target_confirm":
        return _panel_confirm(state_dir, body, targets or {}, resolver or default_resolver())
    if op == "targets_reset":
        return _panel_reset(state_dir, body)
    if op == "target_remove":
        if body.get("confirm") is not True:
            raise PanelError("Bitte bestätigen (confirm: true)")
        with state_lock(state_dir):
            conf = load_targets(state_dir)
            if ref not in conf:
                raise PanelError("Für dieses Ziel ist keine Adresse bestätigt")
            del conf[ref]
            _write_targets(state_dir, conf)
        return {"removed": ref}
    raise PanelError("Unbekannte Operation")


def loosened(old: dict, new: dict) -> list[str]:
    """Was lockert new gegenüber old? Sortierte Liste für die Rückfrage (Review 3d Z8). Im Zweifel gilt eine Änderung
    als Lockerung:
      rolle:allow_cloud, rolle:sensitive   Cloud wird erlaubt, „immer vertraulich“ fällt weg
      rolle:primary, rolle:fallback        anderes Hauptziel (auch entfernt, dann gilt routing.json) oder ein neues
                                           Fallback-Ziel in einer Rolle, die danach Cloud nutzen darf
      limits:…                             höhere Parallelgrenze
      prices                               jede Änderung an Preisen oder Währung (Kostenbudgets hängen daran)"""
    out = []
    for role in set(old["roles"]) | set(new["roles"]):
        o, n = old["roles"].get(role) or {}, new["roles"].get(role) or {}
        if o.get("sensitive") and not n.get("sensitive"):
            out.append(f"{role}:sensitive")
        if n.get("allow_cloud"):
            if not o.get("allow_cloud"):
                out.append(f"{role}:allow_cloud")
            if n.get("primary") != o.get("primary"):
                out.append(f"{role}:primary")
            if any(h not in (o.get("fallback") or []) for h in n.get("fallback") or []):
                out.append(f"{role}:fallback")
    ol, nl = limits_of(old), limits_of(new)
    out += [f"limits:{k}" for k in nl if nl[k] > ol[k]]
    if (old["prices"], old["currency"]) != (new["prices"], new["currency"]):
        out.append("prices")
    return sorted(out)


def _panel_role_flags(state_dir: str, body: dict) -> dict:
    """Schalter je Rolle ändern (Review 3c Y5): {changes: {rolle: {allow_cloud?, sensitive?}}, rev?, confirm_loosen?}.
    Nur genannte Schalter, alles andere in routes.json bleibt, wie es gerade gespeichert ist. Einschränken geht immer:
    ohne Stand, ohne Bestätigung und auch, wenn eingetragene Ziele fehlen. Eine Lockerung (Cloud erlauben, „immer
    vertraulich“ aufheben) braucht den aktuellen Stand und die Bestätigung genau der Liste, die der Server nennt."""
    pv = providers_module()
    changes = body.get("changes")
    if set(body) - {"changes", "rev", "confirm_loosen"} or not isinstance(changes, dict) or not changes or \
            set(changes) - set(pv.ROLES) or \
            not all(isinstance(c, dict) and c and not set(c) - {"allow_cloud", "sensitive"}
                    and all(type(v) is bool for v in c.values()) for c in changes.values()):
        raise PanelError("Rollen: je Rolle allow_cloud und sensitive als true oder false angeben")
    with state_lock(state_dir):
        rt, rev = load_routes_rev(state_dir)
        loosens = []
        for role, c in changes.items():
            e = dict(rt["roles"].get(role) or {"allow_cloud": False, "fallback": []})
            if c.get("allow_cloud") is True and e["allow_cloud"] is not True:
                loosens.append(f"{role}:allow_cloud")
            if c.get("sensitive") is False and e.get("sensitive"):
                loosens.append(f"{role}:sensitive")
            e.update(c)
            rt["roles"][role] = e
            if not e["allow_cloud"] and not e.get("sensitive") and not e.get("primary") and not e.get("fallback"):
                del rt["roles"][role]             # ohne Eintrag gilt dasselbe: keine Cloud
        loosens.sort()
        if loosens:
            if body.get("confirm_loosen") != loosens:
                raise NeedsLoosen(loosens)
            if body.get("rev") != rev:
                raise Conflict("Die Rollen wurden inzwischen geändert, nichts gespeichert. Bitte neu laden und prüfen")
        _write_state(state_dir, ROUTES_FILE, check_routes(rt))
    return {"saved": True, "loosened": loosens, "changes": changes}


def _public_entry(e: dict | None) -> dict | None:
    """Bestätigung ohne Fingerabdruck, der bleibt auf dem Server."""
    return None if e is None else {k: v for k, v in e.items() if k != "key"}


def _same_view(t: dict, cfg: dict) -> bool:
    """Liest der Proxy dieses Ziel genauso wie das Panel (Review 3c Y6)? Das Panel nutzt ruamel, der Proxy nur den
    Knotenbaum ohne „<<“. Bestätigt wird nur, was beide gleich sehen."""
    own = providers_module().targets(_providers_cfg(cfg), LOCAL_PROVIDER).get(t["id"])
    return own is not None and all(own.get(k) == t.get(k) for k in ("url", "key_env"))


def view_check(tid: str, url: str, key: str, until: int) -> str:
    """Kurzlebige Kennung einer angezeigten Zeile, gebunden an Ziel, Adresse und Schlüssel (Review 3c Y3)."""
    mac = hmac.new(CHECK_SECRET, "\0".join((tid, url, key, str(until))).encode(), hashlib.sha256)
    return f"{until}.{mac.hexdigest()}"


def check_view(check: Any, tid: str, url: str, key: str) -> bool:
    if not isinstance(check, str) or not re.fullmatch(r"[0-9]{1,12}\.[0-9a-f]{64}", check):
        return False
    until = int(check.split(".")[0])
    return time.time() < until and hmac.compare_digest(check, view_check(tid, url, key, until))


def _target_state(t: dict, entry: dict | None, secret: bytes | None, res: Resolver, cfg: dict) -> str:
    try:
        key = target_key(res, cfg, t)
        if entry is None:
            return "missing" if key or t["id"] not in providers_module().CATALOG else "unused"
        return "ok" if key_matches(t, _confirmed(t, {t["id"]: entry}), key, secret) else "key_changed"
    except ProxyError as exc:
        return {"address_changed": "changed", "unconfirmed": "missing"}.get(exc.code or "", "unreadable")


def _panel_targets(state_dir: str, targets: dict, res: Resolver) -> dict:
    """Zieladressen für das Panel. state: ok, missing (nicht bestätigt), changed (andere Adresse als bestätigt),
    key_changed (anderer Schlüssel), unreadable (Schlüssel unerlaubt oder Konfiguration für den Proxy nicht lesbar),
    ambiguous (Panel und Proxy lesen den Eintrag verschieden, meist wegen „<<“), invalid (keine gültige Adresse
    eingestellt), gone (bestätigt, aber nicht mehr eingerichtet). Feste Anbieter nur mit Schlüssel oder Bestätigung."""
    pv = providers_module()
    conf: dict = {}
    cfg: dict | None = None
    secret: bytes | None = None
    problem: str | None = None
    try:
        conf, secret = load_targets(state_dir), fingerprint_secret(state_dir)
    except ProxyError as exc:
        conf, problem = {}, exc.msg
    with contextlib.suppress(ProxyError):        # nicht lesbar: ohne Schlüssel passt kein Fingerabdruck
        cfg = res.config()
    rows: list[dict] = []
    for t in targets.values():
        if t["id"] in UNSUPPORTED:
            continue
        c = conf.get(t["id"])
        key: str | None = None
        try:
            url = pv.check_url(t.get("url"))
            if cfg is None:
                state = "unreadable" if c or t["id"] not in pv.CATALOG else "unused"
            elif not _same_view(t, cfg):
                state = "ambiguous"
            else:
                state = _target_state(t, c, secret, res, cfg)
                with contextlib.suppress(ProxyError):
                    key = target_key(res, cfg, t)
        except pv.ProviderError:
            url, state = "", "invalid"
        if state != "unused":
            # Vier Zeichen zum Vergleichen, aber nur bei langen Schlüsseln. Kurze stehen nie in der Antwort.
            rows.append({"id": t["id"], "label": t["label"], "url": url, "cloud": t["cloud"], "state": state,
                         "confirmed": _public_entry(c), "key_set": bool(key),
                         "key_hint": key[-4:] if key and len(key) >= 20 else "",
                         "check": "" if key is None else view_check(t["id"], url, key, int(time.time()) + CHECK_TTL)})
    rows += [{"id": tid, "label": tid, "url": "", "cloud": c["cloud"], "state": "gone", "confirmed": _public_entry(c)}
             for tid, c in conf.items() if tid not in targets]
    return {"targets": rows, "problem": problem, "file": f"{state_dir.rstrip('/')}/{TARGETS_FILE}"}


def _panel_reset(state_dir: str, body: dict) -> dict:
    """Beschädigte targets.json, fingerprint.key oder routes.json beiseitelegen (Review 3b X8, 3d Z8). Heile Dateien
    bleiben bis auf den Stand von targets.json unverändert. Danach gilt kein betroffenes Ziel mehr als bestätigt, der
    Proxy antwortet bis zur neuen Bestätigung mit 503. Ohne routes.json hat keine Rolle Cloud."""
    checks: tuple[tuple[str, Callable[[str], object]], ...] = (
        (TARGETS_FILE, load_targets), (FINGERPRINT_FILE, fingerprint_secret), (ROUTES_FILE, load_routes))
    moved = []
    with state_lock(state_dir):                  # prüfen und beiseitelegen gehören zusammen
        broken = []
        for name, load in checks:
            try:
                load(state_dir)
            except ProxyError:
                broken.append(name)
        if not broken:
            raise PanelError("Die Dateien der Bestätigungen sind in Ordnung, nichts geändert")
        if body.get("confirm") is not True:
            raise PanelError("Bitte bestätigen (confirm: true)")
        keep = {} if TARGETS_FILE in broken else load_targets(state_dir)
        dfd = _open_state(state_dir)
        try:
            for name in broken:
                new = f"{name}.defekt-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(4)}"   # überschreibt nie etwas
                os.rename(name, new, src_dir_fd=dfd, dst_dir_fd=dfd)
                moved.append(new)
        finally:
            os.close(dfd)
        _write_targets(state_dir, keep)          # neuer Stand: Eine laufende Bestätigung kann nichts zurückbringen
    return {"moved": moved}


def _panel_confirm(state_dir: str, body: dict, targets: dict, res: Resolver) -> dict:
    pv = providers_module()
    if set(body) - {"target", "url", "confirm", "confirm_cloud", "check"}:
        raise PanelError("Unbekannte Felder")
    tid = body.get("target")
    t = targets.get(tid) if isinstance(tid, str) else None
    if t is None or tid in UNSUPPORTED:
        raise PanelError("Ziel unbekannt oder vom Proxy nicht unterstützt")
    if body.get("confirm") is not True:
        raise PanelError("Bitte bestätigen (confirm: true)")
    try:
        url = pv.check_url(t.get("url"))
    except pv.ProviderError as exc:
        raise PanelError(f"Für dieses Ziel ist keine gültige Adresse eingestellt: {exc}") from None
    if body.get("url") != url:
        raise PanelError("Die Adresse hat sich inzwischen geändert. Seite neu laden und die Adresse prüfen")
    # Review 3c Y1: den Stand merken und erst alles Langsame erledigen. Dann unter der Sperre neu lesen und nur den
    # eigenen Eintrag schreiben. Hat sich der Stand geändert, z. B. durch Entfernen, gewinnt die andere Änderung.
    # Beschädigte Datei: schon hier abbrechen, nie überschreiben (targets_reset).
    rev = load_targets_rev(state_dir)[1]
    try:
        cfg = res.config()
        key = target_key(res, cfg, t)
    except ProxyError as exc:
        raise PanelError(f"Nicht bestätigt: {exc.msg}") from None
    if not _same_view(t, cfg):
        raise PanelError("Nicht bestätigt: Der Proxy liest diesen Eintrag in config.yaml anders als das Panel. Einträge "
                         "unter providers dürfen „<<“ nicht benutzen, bitte Adresse und Schlüssel direkt eintragen")
    # Y3: Auch der Schlüssel muss noch der angezeigte sein. Die Panel-Route verlangt check immer (admin_main), direkte
    # Aufrufe als nuorb (Testwerkzeuge) zeigen nichts an und dürfen es weglassen.
    if "check" in body and not check_view(body["check"], t["id"], url, key):
        raise Conflict("Adresse oder Schlüssel haben sich seit der Anzeige geändert, oder die Seite ist zu alt. Nichts "
                       "bestätigt. Bitte neu laden und prüfen")
    cloud = True
    owner: list[int] | None = None
    peer: list[int] | None = None
    if tid in pv.CATALOG:                        # feste https-Adresse: nur der Schlüssel wird gebunden
        if not key:
            raise PanelError("Für diesen Anbieter ist noch kein Schlüssel eingetragen")
    else:
        host, port = url_host_port(url)
        try:
            ips = [host] if is_ip(host) else DNS_POOL.submit(resolve_ips, host, port).result(RESOLVE_TIMEOUT)
        except (OSError, UnicodeError, concurrent.futures.TimeoutError):
            raise PanelError("Adresse nicht auflösbar") from None
        try:
            cloud, own = check_ips(port, ips)
            if own:
                owner, peer = check_listener(port), accept_uids(ips, port)
                if set(peer) & service_uids():
                    raise ValueError("dort nimmt ein Benutzer von NuOrb oder Hermes Verbindungen an")
        except ValueError as exc:
            raise PanelError(f"Adresse nicht bestätigt: {exc}") from None
    if cloud and body.get("confirm_cloud") is not True:
        raise NeedsCloud("Dieses Ziel liegt nicht im Heimnetz. Bitte ausdrücklich als Cloud-Ziel bestätigen")
    with state_lock(state_dir):
        conf, now = load_targets_rev(state_dir)
        if now != rev:
            raise Conflict("Die Bestätigungen wurden inzwischen geändert, nichts bestätigt. Bitte noch einmal prüfen "
                           "und bestätigen")
        secret = fingerprint_secret(state_dir, create=True)
        assert secret is not None
        conf[tid] = {"url": url, "cloud": cloud, "owner": owner, "peer": peer, "confirmed": int(time.time()),
                     "key": key_fingerprint(secret, t["id"], url, key)}
        _write_targets(state_dir, conf)
    return {"target": tid, **(_public_entry(conf[tid]) or {})}


def default_resolver() -> Resolver:
    data = os.environ.get("HERMES_HOME", "/opt/data")
    routing = os.environ.get("ADMIN_DATA", STATE.rsplit("/", 1)[0] + "/admin") + "/routing.json"
    cls = HfsResolver if os.environ.get("NUORB_HFS_SOCKET") else Resolver
    return cls(f"{data}/config.yaml", f"{data}/.env", routing)


def main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="nuorb_llmproxy")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=PORT)
    i = sub.add_parser("issue")
    i.add_argument("name")
    i.add_argument("--roles", required=True)
    i.add_argument("--allow-cloud", action="store_true")
    i.add_argument("--tokens-day", type=int, default=0)
    i.add_argument("--requests-day", type=int, default=0)
    i.add_argument("--cost-day", type=float, default=0, help="Kostenbudget je Tag (nur mit Preisen in routes.json)")
    i.add_argument("--parallel", type=int, default=0, help="gleichzeitige Anfragen, 0 = Standard")
    i.add_argument("--sensitive", action="store_true", help="jede Anfrage dieses Clients gilt als sensibel (nie Cloud)")
    i.add_argument("--handoff", action="store_true", help="Token in llmproxy-out/<name>.token ablegen, nicht anzeigen")
    r = sub.add_parser("revoke")
    r.add_argument("id")
    sub.add_parser("gate-init", help="nur für nuorb-init: Sendesperre einmalig anlegen")
    a = ap.parse_args(argv)
    if a.cmd == "gate-init":
        return 0 if init_gate(STATE) else 1
    if a.cmd == "issue":
        cid, token = issue_client(STATE, a.name, a.roles.split(","), allow_cloud=a.allow_cloud,
                                  tokens_day=a.tokens_day, requests_day=a.requests_day, cost_day=a.cost_day,
                                  parallel=a.parallel, sensitive=a.sensitive,
                                  handoff=a.name if a.handoff else None)
        print(f"{cid} {HANDOFF_DIR}/{a.name}.token" if a.handoff else f"{cid} {token}")
        return 0
    if a.cmd == "revoke":
        try:
            return 0 if revoke_client(STATE, a.id) else 1
        except RevokeFailed as exc:
            print(f"{exc.en}\n{exc.de}", file=sys.stderr, flush=True)
            return 2
    import uvicorn
    res = default_resolver()
    print(f"[nuorb-llmproxy] 127.0.0.1:{a.port}, {len(load_clients(STATE))} Client(s)", flush=True)
    uvicorn.run(make_app(res), host="127.0.0.1", port=a.port, log_level="warning", server_header=False)   # nur Loopback
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
