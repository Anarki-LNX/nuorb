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
    Jeder gesendete Versuch zählt, auch bei Abbruch oder Ausnahme. Protokoll append-only als JSON-Zeilen (usage.jsonl, 0600), nie mit Inhalten.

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
                                      "confirmed": 1764500000}}}
  * Nichts wird automatisch aus config.yaml übernommen. Fehlt die Bestätigung oder weicht die Adresse ab, antwortet
    der Proxy mit 503 und sendet nichts, auch keinen Schlüssel (ein bestätigtes Fallback-Ziel darf antworten).
  * Vor jedem Versuch wird der Name einmal aufgelöst. Alle IPs müssen zur bestätigten Einstufung passen
    (providers.ip_kind), verbunden wird genau zu einer geprüften IP. Host-Kopfzeile, SNI und Zertifikatsprüfung
    bleiben beim Namen.
  * Zeigt die Adresse auf diesen Server (Loopback oder eigene IP): Ports von NuOrb sind gesperrt, und der Lauscher
    muss denselben Benutzern gehören wie bei der Bestätigung (owner, uids), nie hermes oder einem anderen Benutzer
    von NuOrb. Geprüft wird vor dem Verbinden und danach noch einmal, bevor etwas gesendet wird.
  * Nicht prüfbar ist ein Dienst auf einem anderen Rechner oder in einem anderen Container. Ohne https kann ihn dort
    jeder nachahmen, der dessen Adresse im Netz übernimmt.

Umgebungsvariablen wie HTTP_PROXY und SSL_CERT_FILE gelten für kein Ziel (trust_env=False).

Clients bekommen ein eigenes Token (clients.json speichert nur SHA-256). Erlaubt sind nur die Felder von Chat
Completions, die Hermes und übliche Agenten brauchen (CHAT_FIELDS); Unbekanntes wird abgelehnt (fail closed).
Weiterleitungen werden nicht verfolgt, Antworten von Fehlern gekürzt und ohne Schlüssel zurückgegeben.

Phase 1 unterstützt Ziele mit OpenAI-kompatiblem Chat-Completions-Weg: OpenAI, OpenRouter, DeepSeek, Mistral,
Gemini (deren OpenAI-kompatibler Weg /v1beta/openai), eigene Endpunkte, lokales Gehirn. Anthropic nicht (nur nativ
über Hermes); Responses API nicht (Hermes nutzt sie für OpenAI selbst).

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
import time
import urllib.parse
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
    dfd = _open_state(state_dir)
    try:
        fcntl.flock(dfd, fcntl.LOCK_EX)
        fs.write_at(dfd, CLIENTS_FILE, (json.dumps({"schema": SCHEMA, "clients": clients}, indent=1,
                                                   sort_keys=True) + "\n").encode(), 0o600)
    finally:
        os.close(dfd)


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
    clients = load_clients(state_dir)
    cid, token = "c_" + secrets.token_hex(6), "nuorbp_" + secrets.token_urlsafe(32)
    clients[cid] = {"name": name, "token_sha256": hashlib.sha256(token.encode()).hexdigest(), "roles": sorted(roles),
                    "allow_cloud": allow_cloud, "budget": {"tokens_day": tokens_day, "requests_day": requests_day},
                    "created": int(time.time())}
    if sensitive:
        clients[cid]["sensitive"] = True
    if cost_day:
        clients[cid]["budget"]["cost_day"] = cost_day
    if parallel:
        clients[cid]["budget"]["parallel"] = parallel
    if handoff:
        clients[cid]["handoff"] = handoff_token(handoff, token)   # erst ablegen, dann gültig machen
    _save_clients(state_dir, clients)
    return cid, token


def revoke_client(state_dir: str, cid: str) -> bool:
    clients = load_clients(state_dir)
    if cid not in clients:
        return False
    del clients[cid]
    _save_clients(state_dir, clients)
    return True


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


def _write_state(state_dir: str, name: str, data: dict) -> None:
    dfd = _open_state(state_dir)
    try:
        fcntl.flock(dfd, fcntl.LOCK_EX)
        fs.write_at(dfd, name, (json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False) + "\n").encode(), 0o600)
    finally:
        os.close(dfd)


def load_routes(state_dir: str) -> dict:
    """routes.json fail closed: fehlt = leer (keine Rolle hat Cloud), ungültig = ProxyError 503 (siehe _read_state)."""
    raw = _read_state(state_dir, ROUTES_FILE)
    if raw is None:
        return empty_routes()
    try:
        return check_routes(json.loads(raw))
    except (ValueError, TypeError, RecursionError) as exc:
        raise ProxyError(503, f"routes.json ungültig ({str(exc)[:120]}), nichts weitergeleitet", "server_error") from None


def save_routes(state_dir: str, routes: dict, tg: dict | None = None) -> dict:
    rt = check_routes(routes, tg)
    _write_state(state_dir, ROUTES_FILE, rt)
    return rt


# ------------------------------------------------------------------ Bestätigte Zieladressen (targets.json, Review W1)
def check_targets(d) -> dict:
    """targets.json prüfen: {id: {url, cloud, owner, confirmed}}. Nur „local“ und ep:…, Katalogziele sind fest."""
    pv = providers_module()
    if not isinstance(d, dict) or set(d) != {"schema", "targets"} or d["schema"] != SCHEMA or \
            not isinstance(d["targets"], dict) or len(d["targets"]) > 100:
        raise ValueError("Aufbau unbekannt")
    out = {}
    for tid, e in d["targets"].items():
        if not (tid == "local" or (tid.startswith("ep:") and _TARGET_RE.fullmatch(tid))) or not isinstance(e, dict) or \
                set(e) != {"url", "cloud", "owner", "confirmed"}:
            raise ValueError("Eintrag unbekannt")
        owner = e["owner"]
        if type(e["cloud"]) is not bool or type(e["confirmed"]) is not int or pv.check_url(e["url"]) != e["url"] or \
                not (owner is None or (isinstance(owner, list) and owner
                                       and all(type(u) is int and u >= 0 for u in owner))):
            raise ValueError(f"{tid}: ungültig")
        out[tid] = dict(e)
    return out


def load_targets(state_dir: str) -> dict:
    """Bestätigte Zieladressen fail closed: fehlt = keine, ungültig = ProxyError 503 (siehe _read_state)."""
    raw = _read_state(state_dir, TARGETS_FILE)
    if raw is None:
        return {}
    try:
        return check_targets(json.loads(raw))
    except (ValueError, TypeError, RecursionError):
        raise ProxyError(503, "targets.json ungültig, nichts weitergeleitet", "server_error") from None


def save_targets(state_dir: str, targets: dict) -> None:
    d = {"schema": SCHEMA, "targets": targets}
    check_targets(d)
    _write_state(state_dir, TARGETS_FILE, d)


def resolve_ips(host: str, port: int) -> list[str]:
    """Alle IP-Adressen eines Namens (genau eine Auflösung je Versuch). OSError, wenn es keine gibt."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(i[4][0]) for i in infos))


def own_ip(ip: str) -> bool:
    """Gehört die Adresse zu diesem Server (eigener Netz-Namespace)? Loopback oder auf eigener Schnittstelle: Nur
    dort lässt sich ein Socket binden. Unklare Fehler zählen als eigene Adresse (dann wird der Lauscher geprüft)."""
    if ipaddress.ip_address(ip).is_loopback:
        return True
    with socket.socket(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_DGRAM) as sk:
        try:
            sk.bind((ip, 0))
        except OSError as exc:
            return exc.errno != errno.EADDRNOTAVAIL
    return True


def listener_uids(port: int) -> set[int]:
    """uids aller Lauscher auf diesem Port (eigener Netz-Namespace, jede Adresse)."""
    import nuorb_common
    return nuorb_common.listener_uids(port)


def service_uids() -> set[int]:
    import pwd
    out = set()
    for name in SERVICE_USERS:
        with contextlib.suppress(KeyError):
            out.add(pwd.getpwnam(name).pw_uid)
    return out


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
        ips = await asyncio.wait_for(asyncio.to_thread(resolve_ips, host, port), RESOLVE_TIMEOUT)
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
                        if e.get("final") is False:            # gescheiterter Versuch vor einem Fallback
                            r["attempts_failed"] += 1
                            if e.get("sent") is False:         # nichts gesendet: zählt nicht als Anfrage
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
    Schreiben: O_APPEND, eine Zeile je Versuch. Jeder gesendete Versuch zählt als Anfrage (Review W5/W7), nur nicht
    gesendete Versuche vor einem Fallback (final=false, sent=false) zählen nicht. Kosten je Währung, nur aus
    Anbieterangabe (usage.cost) oder konfigurierten Preisen. pending: Reservierungen laufender Versuche."""

    def __init__(self, state_dir: str):
        self.state_dir = state_dir
        self.sums: dict[tuple[str, str], dict] = {}
        self.role_sums: dict[tuple[str, str, str], dict] = {}
        self.costs: dict[tuple[str, str], dict[str, float]] = {}
        self.pending: dict[str, list[Reservation]] = {}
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
        if e.get("final") is False and e.get("sent") is False:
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
@dataclass
class Resolver:
    """Datenquellen. config_yaml/env_file/routing_json: Pfade (lesen ohne Symlink-Folgen)."""
    config_yaml: str
    env_file: str
    routing_json: str
    _cache: dict = field(default_factory=dict)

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
        import yaml  # type: ignore[import-untyped]  # types-PyYAML nicht in der CI
        raw = self._read(self.config_yaml)
        try:
            d = yaml.safe_load(raw) if raw else {}
        except yaml.YAMLError:
            raise ProxyError(500, "config.yaml nicht lesbar", "server_error") from None
        return d if isinstance(d, dict) else {}

    def env(self, name: str) -> str:
        raw = self._read(self.env_file) or ""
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
            r = self.client.call("read", path=path, max=4 << 20, timeout=10)
        except FileNotFoundError:
            return None
        except OSError as exc:
            if exc.errno == errno.ENOENT:
                return None
            raise ProxyError(503, "Hermes-Dateidienst nicht erreichbar", "server_error") from None
        return base64.b64decode(r["data"]).decode("utf-8", "replace")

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
    entry: dict | None = None       # bestätigte Zieladresse (targets.json), None: Katalog mit fester https-Adresse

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
        raise ProxyError(503, f"Die Adresse von Ziel „{t['id']}“ in config.yaml weicht von der bestätigten ab, nichts "
                              f"gesendet. {PANEL_HINT}, aber nur, wenn du sie selbst geändert hast", "server_error",
                         code="address_changed")
    return entry


def _build(res: Resolver, cfg: dict, tg: dict, role: str, hop: str, rule: dict, client: dict, role_cloud: bool,
           sensitive: bool, routes: dict, confirmed: dict) -> Route:
    """Ein Ziel der Kette prüfen (Adresse bestätigt, dann die Cloud-Regeln) und Adresse samt Schlüssel auflösen."""
    pv = providers_module()
    t = tg.get(rule["target"])
    if t is None:
        raise ProxyError(503, "Ziel nicht (mehr) eingerichtet", "server_error", code="unknown_target")
    if t["id"] in UNSUPPORTED:
        raise ProxyError(400, UNSUPPORTED[t["id"]], code="unsupported")
    entry = None if t["id"] in pv.CATALOG else _confirmed(t, confirmed)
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
    if t["id"] in pv.CATALOG:
        c = pv.CATALOG[t["id"]]
        base = c["base_url"] + ("/openai" if t["id"] == "gemini" else "")
        key = res.env(c["key_env"])
        if not key:
            raise ProxyError(502, f"Schlüssel für {c['label']} fehlt", "server_error", code="no_key")
    else:
        assert entry is not None
        base = entry["url"]              # die bestätigte Adresse, nicht die aus config.yaml
        if t["id"] == "local":
            e = _providers_cfg(cfg).get(LOCAL_PROVIDER) or {}
            key = str(e.get("api_key") or "")
        else:
            ke = t.get("key_env")   # P1: aus dem Eintragsnamen abgeleitet (providers.targets), nie aus dem Eintrag
            key = res.env(ke) if ke else ""
    return Route(role, t["id"], t["label"], cloud, base + "/chat/completions", rule["model"], key, hop, entry=entry)


def plan(res: Resolver, client: dict, alias: Any, sensitive: bool, routes: dict | None = None,
         confirmed: dict | None = None) -> Plan:
    """Route für eine Anfrage: Rolle aus dem Alias, Kette aus routes.json bzw. routing.json, jedes Ziel einzeln
    gegen die Regeln geprüft. Ein Cloud-Ziel, das die Regeln verbieten, wird nie benutzt, auch nicht als Fallback.
    confirmed: bestätigte Zieladressen (load_targets). Ohne sie ist kein Ziel aus config.yaml nutzbar."""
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
                                 confirmed))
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
        hit = find_client(load_clients(state_dir), request.headers.get("authorization", ""))
        if not hit or (expect is not None and hit[0] != expect):
            raise ProxyError(401, "Token fehlt oder ungültig", "authentication_error")
        return hit

    async def models(request: Request):
        try:
            cid, client = auth(request)
            pv = providers_module()
            routes = load_routes(state_dir)
            confirmed = load_targets(state_dir)
            tg = pv.targets(_providers_cfg(resolver.config()), LOCAL_PROVIDER, confirmed)
            rt = pv.load_routing(resolver.routing_raw(), tg)

            def ready(t: dict) -> bool:
                try:
                    return t["id"] in pv.CATALOG or bool(_confirmed(t, confirmed))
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
            return JSONResponse({"object": "list", "data": data})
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
            pl = plan(resolver, client, body.get("model"), is_sensitive(request.headers.getlist("x-nuorb-sensitive")),
                      routes, load_targets(state_dir))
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
        if entry is None:                         # Katalog: feste https-Adresse, das Zertifikat belegt den Anbieter
            a.sent = True
            try:
                return await c.send(c.build_request("POST", route.url, json=send, headers=headers), stream=True)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                a.sent = False
                raise
        url = httpx.URL(route.url)
        host, port = url_host_port(route.url)
        ips = await checked_ips(route.target, route.url, entry)
        ext: dict = {}
        if url.scheme == "https":
            ext["sni_hostname"] = host            # SNI und Zertifikat prüfen den Namen, nicht die IP
        if entry["owner"] is not None:
            async def trace(event: str, info: dict) -> None:
                if event == "connection.connect_tcp.complete":   # verbunden, noch nichts gesendet: noch einmal prüfen
                    try:
                        confirmed_listener(route.target, port, entry)
                    except ProxyError:
                        await info["return_value"].aclose()
                        raise
            ext["trace"] = trace
        last: Exception | None = None
        for ip in ips[:4]:
            req = c.build_request("POST", url.copy_with(host=ip), json=send,
                                  headers={**headers, "Host": url.netloc.decode("ascii")}, extensions=ext)
            a.sent = True
            try:
                return await c.send(req, stream=True)
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                a.sent, last = False, exc
            except ProxyError:
                a.sent = False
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
class PanelError(ValueError):
    pass


def panel_api(op: str, body: dict | None = None, ref: str | None = None, state_dir: str | None = None,
              targets: dict | None = None) -> dict:
    """overview, create, revoke, routing, routing_set, targets, target_confirm, target_remove. Das Token steht nur in der Antwort von create (einmal) bzw.
    in der Übergabedatei. allow_cloud (Client wie Rolle) verlangt confirm_cloud: true, revoke verlangt confirm: true.
    targets: providers.targets(…) des Panels; routing_set prüft damit, dass jedes Ziel existiert, und meldet
    Cloud-Ziele (ohne targets: nur Aufbau, Ziele prüft der Proxy bei jeder Anfrage).
    target_confirm {target, url, confirm: true, confirm_cloud?} (Review W1): url muss genau die Adresse sein, die
    gerade eingestellt ist. So kann hermes sie zwischen Anzeige und Bestätigung nicht austauschen. Dabei werden alle
    aufgelösten IPs und auf diesem Server der Lauscher geprüft. target_remove (ref: Ziel, confirm: true)."""
    state_dir = state_dir or STATE
    body = body if isinstance(body, dict) else {}
    pv = providers_module()
    if op == "overview":
        return {"clients": public_clients(state_dir), "usage": usage_summary(state_dir),
                "roles": pv.ROLE_LABELS, "port": PORT, "handoff_available": os.path.isdir(HANDOFF_DIR),
                "handoff_dir": HANDOFF_DIR, "single_process": True}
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
            rt, problem = load_routes(state_dir), None
        except ProxyError as exc:
            rt, problem = empty_routes(), exc.msg
        return {"routes": rt, "problem": problem, "roles": pv.ROLE_LABELS, "defaults": DEFAULT_LIMITS,
                "max_fallback": MAX_ROUTE_FALLBACK, "file": f"{state_dir.rstrip('/')}/{ROUTES_FILE}"}
    if op == "routing_set":
        if set(body) - {"routes", "confirm_cloud"}:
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
        save_routes(state_dir, rt, targets)
        return {"saved": True, "routes": rt, "cloud_roles": cloud, "cloud_targets": cloud_targets}
    if op == "targets":
        return _panel_targets(state_dir, targets or {})
    if op == "target_confirm":
        return _panel_confirm(state_dir, body, targets or {})
    if op == "target_remove":
        conf = load_targets(state_dir)
        if ref not in conf:
            raise PanelError("Für dieses Ziel ist keine Adresse bestätigt")
        if body.get("confirm") is not True:
            raise PanelError("Bitte bestätigen (confirm: true)")
        del conf[ref]
        save_targets(state_dir, conf)
        return {"removed": ref}
    raise PanelError("Unbekannte Operation")


def _panel_targets(state_dir: str, targets: dict) -> dict:
    """Zieladressen für das Panel. state: ok, missing (nicht bestätigt), changed (andere Adresse als bestätigt),
    invalid (keine gültige Adresse eingestellt), gone (bestätigt, aber nicht mehr eingerichtet)."""
    pv = providers_module()
    try:
        conf, problem = load_targets(state_dir), None
    except ProxyError as exc:
        conf, problem = {}, exc.msg
    rows = []
    for t in targets.values():
        if t["id"] in pv.CATALOG:
            continue
        c = conf.get(t["id"])
        try:
            url = pv.check_url(t.get("url"))
            state = "missing" if c is None else "ok" if c["url"] == url else "changed"
        except pv.ProviderError:
            url, state = "", "invalid"
        rows.append({"id": t["id"], "label": t["label"], "url": url, "cloud": t["cloud"], "state": state, "confirmed": c})
    rows += [{"id": tid, "label": tid, "url": "", "cloud": c["cloud"], "state": "gone", "confirmed": c}
             for tid, c in conf.items() if tid not in targets]
    return {"targets": rows, "problem": problem, "file": f"{state_dir.rstrip('/')}/{TARGETS_FILE}"}


def _panel_confirm(state_dir: str, body: dict, targets: dict) -> dict:
    pv = providers_module()
    if set(body) - {"target", "url", "confirm", "confirm_cloud"}:
        raise PanelError("Unbekannte Felder")
    tid = body.get("target")
    t = targets.get(tid) if isinstance(tid, str) else None
    if t is None or tid in pv.CATALOG:
        raise PanelError("Ziel unbekannt (nur das lokale Gehirn und eigene Endpunkte)")
    if body.get("confirm") is not True:
        raise PanelError("Bitte bestätigen (confirm: true)")
    try:
        url = pv.check_url(t.get("url"))
    except pv.ProviderError as exc:
        raise PanelError(f"Für dieses Ziel ist keine gültige Adresse eingestellt: {exc}") from None
    if body.get("url") != url:
        raise PanelError("Die Adresse hat sich inzwischen geändert. Seite neu laden und die Adresse prüfen")
    host, port = url_host_port(url)
    try:
        ips = resolve_ips(host, port)
    except (OSError, UnicodeError):
        raise PanelError("Adresse nicht auflösbar") from None
    try:
        cloud, own = check_ips(port, ips)
        owner = check_listener(port) if own else None
    except ValueError as exc:
        raise PanelError(f"Adresse nicht bestätigt: {exc}") from None
    if cloud and body.get("confirm_cloud") is not True:
        raise PanelError("Diese Adresse liegt nicht im Heimnetz. Bitte ausdrücklich als Cloud-Ziel bestätigen")
    conf = load_targets(state_dir)
    conf[tid] = {"url": url, "cloud": cloud, "owner": owner, "confirmed": int(time.time())}
    save_targets(state_dir, conf)
    return {"target": tid, **conf[tid]}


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
    a = ap.parse_args(argv)
    if a.cmd == "issue":
        cid, token = issue_client(STATE, a.name, a.roles.split(","), allow_cloud=a.allow_cloud,
                                  tokens_day=a.tokens_day, requests_day=a.requests_day, cost_day=a.cost_day,
                                  parallel=a.parallel, sensitive=a.sensitive,
                                  handoff=a.name if a.handoff else None)
        print(f"{cid} {HANDOFF_DIR}/{a.name}.token" if a.handoff else f"{cid} {token}")
        return 0
    if a.cmd == "revoke":
        return 0 if revoke_client(STATE, a.id) else 1
    import uvicorn
    res = default_resolver()
    print(f"[nuorb-llmproxy] 127.0.0.1:{a.port}, {len(load_clients(STATE))} Client(s)", flush=True)
    uvicorn.run(make_app(res), host="127.0.0.1", port=a.port, log_level="warning", server_header=False)   # nur Loopback
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
