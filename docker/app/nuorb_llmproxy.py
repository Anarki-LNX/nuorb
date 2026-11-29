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
    Anfragen mit „X-NuOrb-Sensitive: 1“ (vertrauliche lokale Daten bleiben lokal, Masterauftrag §13),
  * zählt Token je Client, Rolle und Ziel (usage aus der Antwort, im Stream per stream_options.include_usage;
    fehlt sie, Schätzung Bytes/4, als geschätzt markiert) und setzt Tagesbudgets durch (Token, Anfragen), bevor
    etwas an den Anbieter geht. Protokoll append-only als JSON-Zeilen (usage.jsonl, 0600), nie mit Inhalten.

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
  4. Widerruf: revoke <id> (oder Panel). Die Übergabedatei bleibt liegen, das Token gilt aber nicht mehr; eine neue
     Ausgabe mit demselben Namen ersetzt sie atomar.
"""
from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import sys
import time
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
READ_TIMEOUT = 300.0
CLIENTS_FILE = "clients.json"
USAGE_FILE = "usage.jsonl"
ALIAS_PREFIX = "nuorb/"
UNSUPPORTED = {"anthropic": "Anthropic nur nativ über Hermes, nicht im Proxy"}
# Chat-Completions-Felder, die weitergehen. model setzt der Proxy, stream_options auch.
CHAT_FIELDS = {"messages", "tools", "tool_choice", "parallel_tool_calls", "temperature", "top_p", "max_tokens",
               "max_completion_tokens", "stream", "stream_options", "stop", "seed", "n", "response_format",
               "presence_penalty", "frequency_penalty", "reasoning_effort", "model", "user", "logit_bias"}
_CLIENT_ID = re.compile(r"c_[0-9a-f]{12}")


def providers_module():
    if ADMIN_DIR not in sys.path:
        sys.path.insert(0, ADMIN_DIR)
    import providers   # noqa: E402  (nuorb-admin/providers.py)
    return providers


class ProxyError(Exception):
    def __init__(self, status: int, msg: str, kind: str = "invalid_request_error"):
        super().__init__(msg)
        self.status, self.msg, self.kind = status, msg, kind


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
                    type(c.get("allow_cloud")) is not bool or not isinstance(b, dict) or \
                    not all(type(b.get(k, 0)) is int and b.get(k, 0) >= 0 for k in ("tokens_day", "requests_day")) or \
                    not (c.get("handoff") is None or isinstance(c.get("handoff"), str)):
                raise ValueError(cid)
            out[cid] = c
        return out
    except (ValueError, TypeError, AttributeError) as exc:
        raise ProxyError(500, f"clients.json ungültig ({exc})", "server_error") from None


def _save_clients(state_dir: str, clients: dict) -> None:
    dfd = _open_state(state_dir)
    try:
        fcntl.flock(dfd, fcntl.LOCK_EX)
        fs.write_at(dfd, CLIENTS_FILE, (json.dumps({"schema": SCHEMA, "clients": clients}, indent=1,
                                                   sort_keys=True) + "\n").encode(), 0o600)
    finally:
        os.close(dfd)


def issue_client(state_dir: str, name: Any, roles: list[str], *, allow_cloud: bool = False, tokens_day: int = 0,
                 requests_day: int = 0, handoff: str | None = None) -> tuple[str, str]:
    """Neuen Client anlegen. Gibt (id, token) zurück; das Token steht danach nirgends mehr im Klartext.
    tokens_day/requests_day = 0: ohne Grenze."""
    pv = providers_module()
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9 ._\-]{1,60}", name):
        raise ValueError("Name ungültig")
    if not roles or any(r not in pv.ROLES for r in roles):
        raise ValueError("Rollen unbekannt")
    if type(allow_cloud) is not bool or any(type(x) is not int or x < 0 for x in (tokens_day, requests_day)):
        raise ValueError("Grenzen ungültig")
    clients = load_clients(state_dir)
    cid, token = "c_" + secrets.token_hex(6), "nuorbp_" + secrets.token_urlsafe(32)
    clients[cid] = {"name": name, "token_sha256": hashlib.sha256(token.encode()).hexdigest(), "roles": sorted(roles),
                    "allow_cloud": allow_cloud, "budget": {"tokens_day": tokens_day, "requests_day": requests_day},
                    "created": int(time.time())}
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
             "budget": c.get("budget") or {}, "created": c.get("created"), "handoff": c.get("handoff")}
            for cid, c in sorted(load_clients(state_dir).items(), key=lambda kv: kv[1].get("created") or 0)]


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
                                                "tokens": 0, "estimated": 0, "errors": 0, "targets": []})
                        r["requests"] += 1
                        r["tokens"] += int(e.get("total") or 0)
                        r["estimated"] += 1 if e.get("estimated") else 0
                        r["errors"] += 1 if int(e.get("status") or 0) >= 300 else 0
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
    """Zähler je Client und Tag, aus usage.jsonl beim Start aufgebaut. Schreiben: O_APPEND, eine Zeile je Anfrage."""

    def __init__(self, state_dir: str):
        self.state_dir = state_dir
        self.sums: dict[tuple[str, str], dict] = {}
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
                        with contextlib.suppress(ValueError, KeyError, TypeError):
                            e = json.loads(line)
                            self._add(e["client"], e["day"], int(e["total"]))
            finally:
                os.close(fd)
        finally:
            os.close(dfd)

    def _add(self, cid: str, day: str, total: int) -> None:
        s = self.sums.setdefault((cid, day), {"tokens": 0, "requests": 0})
        s["tokens"] += max(0, total)
        s["requests"] += 1

    def of(self, cid: str, day: str | None = None) -> dict:
        return dict(self.sums.get((cid, day or today()), {"tokens": 0, "requests": 0}))

    def record(self, entry: dict) -> None:
        entry = {"t": int(time.time()), "day": today(), **entry}
        self._add(entry["client"], entry["day"], int(entry.get("total") or 0))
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


def check_budget(client: dict, used: dict) -> None:
    b = client.get("budget") or {}
    if b.get("requests_day") and used["requests"] >= b["requests_day"]:
        raise ProxyError(429, "Tagesbudget erreicht (Anfragen)", "budget_exceeded")
    if b.get("tokens_day") and used["tokens"] >= b["tokens_day"]:
        raise ProxyError(429, "Tagesbudget erreicht (Token)", "budget_exceeded")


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


def resolve(res: Resolver, client: dict, alias: Any, sensitive: bool) -> Route:
    pv = providers_module()
    if not isinstance(alias, str) or not alias.startswith(ALIAS_PREFIX):
        raise ProxyError(404, "Modell: nur nuorb/<rolle> (siehe /v1/models)", "model_not_found")
    role = alias[len(ALIAS_PREFIX):]
    if role not in pv.ROLES:
        raise ProxyError(404, "Rolle unbekannt", "model_not_found")
    if role not in client["roles"]:
        raise ProxyError(403, "Rolle für diesen Client nicht freigegeben", "permission_denied")
    cfg = res.config()
    tg = pv.targets(cfg.get("providers") or {}, LOCAL_PROVIDER)
    rt = pv.load_routing(res.routing_raw(), tg)
    if rt.get("problem"):
        raise ProxyError(503, "Routing-Regeln ungültig, nichts weitergeleitet", "server_error")
    rule = rt["roles"].get(role)
    if not rule:
        raise ProxyError(404, "Für diese Rolle ist im Panel kein Modell zugewiesen", "model_not_found")
    t = tg[rule["target"]]
    if t["id"] in UNSUPPORTED:
        raise ProxyError(400, UNSUPPORTED[t["id"]])
    if t["cloud"] and sensitive:
        raise ProxyError(403, "Vertrauliche Anfrage: Cloud-Ziel nicht erlaubt", "permission_denied")
    if t["cloud"] and not client.get("allow_cloud"):
        raise ProxyError(403, "Cloud-Ziele für diesen Client nicht freigegeben", "permission_denied")
    if t["id"] in pv.CATALOG:
        c = pv.CATALOG[t["id"]]
        base = c["base_url"] + ("/openai" if t["id"] == "gemini" else "")
        key = res.env(c["key_env"])
        if not key:
            raise ProxyError(502, f"Schlüssel für {c['label']} fehlt", "server_error")
    elif t["id"] == "local":
        e = (cfg.get("providers") or {}).get(LOCAL_PROVIDER) or {}
        base, key = str(e.get("api") or ""), str(e.get("api_key") or "")
    else:
        e = (cfg.get("providers") or {}).get(t["id"][3:]) or {}
        base = str(e.get("api") or e.get("base_url") or "")
        ke = t.get("key_env")   # P1: aus dem Eintragsnamen abgeleitet (providers.targets), nie aus dem Eintrag
        key = res.env(ke) if ke else ""
    try:
        base = pv.check_url(base)
    except pv.ProviderError:
        raise ProxyError(502, "Zieladresse ungültig", "server_error") from None
    return Route(role, t["id"], t["label"], t["cloud"], base + "/chat/completions", rule["model"], key)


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
    t = text[:2000]
    if key and len(key) >= 6:
        t = t.replace(key, "‹verborgen›")
    return re.sub(r"(?i)bearer\s+[A-Za-z0-9._\-]{8,}", "Bearer ‹verborgen›", t)


def _usage_of(obj) -> dict | None:
    u = obj.get("usage") if isinstance(obj, dict) else None
    if isinstance(u, dict) and isinstance(u.get("total_tokens"), int):
        return {"prompt": int(u.get("prompt_tokens") or 0), "completion": int(u.get("completion_tokens") or 0),
                "total": int(u["total_tokens"])}
    return None


# ------------------------------------------------------------------ ASGI-App
def make_app(resolver: Resolver, state_dir: str = STATE, transport=None):
    """Starlette-App. transport: httpx-Transport für Tests."""
    import httpx
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import JSONResponse, Response, StreamingResponse
    from starlette.routing import Route as SRoute

    usage = Usage(state_dir)

    def err(e: ProxyError) -> JSONResponse:
        return JSONResponse({"error": {"message": e.msg, "type": e.kind}}, status_code=e.status)

    def auth(request: Request) -> tuple[str, dict]:
        hit = find_client(load_clients(state_dir), request.headers.get("authorization", ""))
        if not hit:
            raise ProxyError(401, "Token fehlt oder ungültig", "authentication_error")
        return hit

    async def models(request: Request):
        try:
            cid, client = auth(request)
            pv = providers_module()
            cfg = resolver.config()
            tg = pv.targets(cfg.get("providers") or {}, LOCAL_PROVIDER)
            rt = pv.load_routing(resolver.routing_raw(), tg)
            data = [{"id": ALIAS_PREFIX + r, "object": "model", "owned_by": "nuorb",
                     "nuorb": {"target": tg[rt["roles"][r]["target"]]["label"], "cloud": tg[rt["roles"][r]["target"]]["cloud"]}}
                    for r in client["roles"] if r in rt["roles"]]
            return JSONResponse({"object": "list", "data": data})
        except ProxyError as e:
            return err(e)

    async def chat(request: Request):
        try:
            cid, client = auth(request)
            raw = b""
            async for chunk in request.stream():
                raw += chunk
                if len(raw) > MAX_BODY:
                    raise ProxyError(413, "Anfrage zu groß")
            try:
                body = sanitize(json.loads(raw or b"null"))
            except ValueError:
                raise ProxyError(400, "kein gültiges JSON") from None
            route = resolve(resolver, client, body.get("model"), request.headers.get("x-nuorb-sensitive") == "1")
            check_budget(client, usage.of(cid))
        except ProxyError as e:
            return err(e)
        body["model"] = route.model
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream" if body.get("stream")
                   else "application/json"}
        if route.key:
            headers["Authorization"] = f"Bearer {route.key}"
        base = {"client": cid, "role": route.role, "target": route.target, "model": route.model}
        timeout = httpx.Timeout(READ_TIMEOUT, connect=CONNECT_TIMEOUT)
        out_headers = {"X-NuOrb-Target": route.target, "X-NuOrb-Model": route.model[:160]}
        if not body.get("stream"):
            try:
                async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, transport=transport) as c:
                    r = await c.post(route.url, json=body, headers=headers)
            except httpx.HTTPError as exc:
                usage.record({**base, "status": 502, "total": 0, "estimated": False})
                return err(ProxyError(502, f"Anbieter nicht erreichbar ({exc.__class__.__name__})", "server_error"))
            content = r.content[:MAX_RESP]
            if r.status_code >= 300:
                usage.record({**base, "status": r.status_code, "total": 0, "estimated": False})
                return JSONResponse({"error": {"message": _redact(f"Anbieter: HTTP {r.status_code}: "
                                                                  + r.text, route.key), "type": "upstream_error"}},
                                    status_code=502 if r.status_code < 400 else r.status_code)
            try:
                u = _usage_of(json.loads(content))
            except ValueError:
                u = None
            est = u is None
            u = u or {"prompt": len(raw) // 4, "completion": len(content) // 4, "total": (len(raw) + len(content)) // 4}
            usage.record({**base, "status": 200, **u, "estimated": est})
            return Response(content, media_type="application/json", headers=out_headers)

        client_ctx = httpx.AsyncClient(timeout=timeout, follow_redirects=False, transport=transport)
        try:
            req = client_ctx.build_request("POST", route.url, json=body, headers=headers)
            up = await client_ctx.send(req, stream=True)
        except httpx.HTTPError as exc:
            await client_ctx.aclose()
            usage.record({**base, "status": 502, "total": 0, "estimated": False})
            return err(ProxyError(502, f"Anbieter nicht erreichbar ({exc.__class__.__name__})", "server_error"))
        if up.status_code >= 300:
            text = (await up.aread()).decode("utf-8", "replace")
            await up.aclose()
            await client_ctx.aclose()
            usage.record({**base, "status": up.status_code, "total": 0, "estimated": False})
            return JSONResponse({"error": {"message": _redact(f"Anbieter: HTTP {up.status_code}: " + text, route.key),
                                           "type": "upstream_error"}},
                                status_code=502 if up.status_code < 400 else up.status_code)

        async def gen():
            seen, buf, u = 0, b"", None
            try:
                async for chunk in up.aiter_bytes():   # entpackt (gzip), Kopf content-encoding geht nicht weiter
                    seen += len(chunk)
                    if seen > MAX_RESP:
                        break
                    buf += chunk
                    *lines, buf = buf.split(b"\n")
                    for line in lines:
                        if line.startswith(b"data: ") and line[6:].strip() not in (b"", b"[DONE]"):
                            with contextlib.suppress(ValueError):
                                u = _usage_of(json.loads(line[6:])) or u
                    yield chunk
            finally:
                await up.aclose()
                await client_ctx.aclose()
                est = u is None
                uu = u or {"prompt": len(raw) // 4, "completion": seen // 4, "total": (len(raw) + seen) // 4}
                usage.record({**base, "status": 200, **uu, "estimated": est})

        return StreamingResponse(gen(), media_type="text/event-stream", headers=out_headers)

    app = Starlette(routes=[SRoute("/v1/models", models, methods=["GET"]),
                            SRoute("/v1/chat/completions", chat, methods=["POST"])])
    app.state.usage = usage
    return app


# ------------------------------------------------------------------ Panel „KI-Zugänge“ (admin_main.py ruft nur das auf)
class PanelError(ValueError):
    pass


def panel_api(op: str, body: dict | None = None, ref: str | None = None, state_dir: str | None = None) -> dict:
    """overview, create, revoke. Das Token steht nur in der Antwort von create (einmal) bzw. in der Übergabedatei.
    allow_cloud verlangt confirm_cloud: true, revoke verlangt confirm: true."""
    state_dir = state_dir or STATE
    body = body if isinstance(body, dict) else {}
    pv = providers_module()
    if op == "overview":
        return {"clients": public_clients(state_dir), "usage": usage_summary(state_dir),
                "roles": pv.ROLE_LABELS, "port": PORT, "handoff_available": os.path.isdir(HANDOFF_DIR),
                "handoff_dir": HANDOFF_DIR, "single_process": True}
    if op == "create":
        extra = set(body) - {"name", "roles", "allow_cloud", "confirm_cloud", "tokens_day", "requests_day", "handoff"}
        if extra:
            raise PanelError("Unbekannte Felder: " + ", ".join(sorted(map(str, extra)))[:200])
        allow = body.get("allow_cloud", False)
        if type(allow) is not bool or type(body.get("handoff", False)) is not bool:
            raise PanelError("allow_cloud und handoff: true oder false")
        if allow and body.get("confirm_cloud") is not True:
            raise PanelError("Cloud-Ziele für diesen Zugang bitte ausdrücklich bestätigen")
        limits = {}
        for k in ("tokens_day", "requests_day"):
            v = body.get(k, 0)
            if type(v) is not int or not 0 <= v <= 10**10:
                raise PanelError(f"{k}: ganze Zahl ab 0 (0 = ohne Grenze)")
            limits[k] = v
        roles = body.get("roles")
        if not isinstance(roles, list) or not roles or not all(isinstance(r, str) for r in roles):
            raise PanelError("Mindestens eine Rolle wählen")
        name = body.get("name")
        handoff = name if body.get("handoff") else None
        try:
            cid, token = issue_client(state_dir, name, roles, allow_cloud=allow, handoff=handoff, **limits)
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
    raise PanelError("Unbekannte Operation")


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
    i.add_argument("--handoff", action="store_true", help="Token in llmproxy-out/<name>.token ablegen, nicht anzeigen")
    r = sub.add_parser("revoke")
    r.add_argument("id")
    a = ap.parse_args(argv)
    if a.cmd == "issue":
        cid, token = issue_client(STATE, a.name, a.roles.split(","), allow_cloud=a.allow_cloud,
                                  tokens_day=a.tokens_day, requests_day=a.requests_day,
                                  handoff=a.name if a.handoff else None)
        print(f"{cid} {HANDOFF_DIR}/{a.name}.token" if a.handoff else f"{cid} {token}")
        return 0
    if a.cmd == "revoke":
        return 0 if revoke_client(STATE, a.id) else 1
    import uvicorn
    data = os.environ.get("HERMES_HOME", "/opt/data")
    routing = os.environ.get("ADMIN_DATA", STATE.rsplit("/", 1)[0] + "/admin") + "/routing.json"
    cls = HfsResolver if os.environ.get("NUORB_HFS_SOCKET") else Resolver
    res = cls(f"{data}/config.yaml", f"{data}/.env", routing)
    print(f"[nuorb-llmproxy] 127.0.0.1:{a.port}, {len(load_clients(STATE))} Client(s)", flush=True)
    uvicorn.run(make_app(res), host="127.0.0.1", port=a.port, log_level="warning", server_header=False)   # nur Loopback
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
