"""NuOrb-Admin: Modellanbieter und Modellrouting (PK4, Phase 1). Reine Logik ohne Web-Rahmen, von server.py benutzt.

Was hier steht
  * CATALOG: die Cloud-Anbieter, die NuOrb im Panel anbietet, mit der Anbieter-ID von Hermes, Basis-URL, Name der
    Schlüsselvariablen in .env, Prüfmuster für den Schlüssel, Weg zur Modellliste und Zugangsart/Kosten.
      openai      Hermes „openai-api“ (nativ: Hermes nimmt für api.openai.com die Responses API, codex_responses)
      openrouter  Hermes-Plugin „openrouter“ (Modelle mit „:free“ sind kostenlos, soweit OpenRouter sie anbietet)
      deepseek    Hermes „deepseek“
      gemini      Hermes „gemini“ (eigener Client, Google AI Studio)
      mistral     kein eingebauter Hermes-Anbieter: als benannter Eintrag providers.mistral (OpenAI-kompatibel)
      anthropic   wie bisher (ANTHROPIC_API_KEY), hier nur für Modellliste und Routing
  * Eigene OpenAI-kompatible Endpunkte: beliebig viele benannte Einträge providers.<name> (api = http(s)-URL,
    Schlüssel optional in NUORB_EP_<NAME>_API_KEY über key_env). Kein key_cmd, keine Kopfzeilen, kein extra_body:
    die Erlaubnisliste in nuorb_common.CONFIG_ALLOW lässt nur diese Felder zu.
  * Modelllisten: dynamisch über die /models-API des Anbieters, mit Zeitlimit, ohne Weiterleitungen, Cache (10 min).
    Fehler werden ehrlich gemeldet (HTTP-Status, Zeitüberschreitung, kein JSON); der Schlüssel steht nie im Ergebnis.
  * Routing: Datenmodell Aufgabentyp → (Ziel, Modell) und Fallback-Kette. Wirksam in Hermes (Phase 1) nur, was
    Hermes selbst kann: fallback_providers, delegation.provider/model (Subagenten),
    auxiliary.compression.provider/model (Zusammenfassungen). Allgemeine Assistenz bleibt beim Gehirn-Modus
    („Modell & Fallback“). Alle anderen Rollen werden gespeichert und angezeigt (für die Coding-Runtime, PK2/PK3).
    Cloud-Ziele brauchen beim Übernehmen eine ausdrückliche Bestätigung; eine automatische Wahl gibt es nicht.

Keine Zugangsart außer offiziellen API-Schlüsseln (Masterauftrag §14): keine OAuth-Übernahme, keine Cookies.

Restrisiko F4 (bewusst so entschieden): Variablen *_BASE_URL in .env bleiben im engen Modus erlaubt
(nuorb_common.ENV_ALLOW_RE). Wer .env schreiben kann, kann damit einen Anbieter samt Schlüssel umleiten; im engen
Modus schreibt nur das Panel .env, im erweiterten Modus liest die Shell die Schlüssel ohnehin direkt.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import time
import unicodedata
import urllib.parse
from typing import Any

SCHEMA = 1
MODELS_TTL = 600.0
MODELS_TIMEOUT = 8.0
MAX_MODELS = 2000
MAX_ENDPOINTS = 20
MAX_FALLBACK = 5

CATALOG: dict[str, dict] = {
    "openai": {"label": "OpenAI", "hermes": "openai-api", "base_url": "https://api.openai.com/v1",
               "key_env": "OPENAI_API_KEY", "key_re": r"sk-(?!ant-|or-)[A-Za-z0-9_\-]{20,300}", "key_hint": "sk-…",
               "models": "bearer", "access": "API-Schlüssel, Abrechnung nach Verbrauch über platform.openai.com. "
               "Ein ChatGPT-Abo gilt hier nicht.", "native": "Responses API (Hermes: codex_responses)"},
    "openrouter": {"label": "OpenRouter", "hermes": "openrouter", "base_url": "https://openrouter.ai/api/v1",
                   "key_env": "OPENROUTER_API_KEY", "key_re": r"sk-or-[A-Za-z0-9_\-]{20,300}", "key_hint": "sk-or-…",
                   "models": "bearer", "access": "API-Schlüssel, Guthaben bei OpenRouter. Modelle mit „:free“ "
                   "kosten nichts (mit Ratenlimit), soweit OpenRouter sie anbietet.", "native": "Chat Completions"},
    "deepseek": {"label": "DeepSeek", "hermes": "deepseek", "base_url": "https://api.deepseek.com/v1",
                 "key_env": "DEEPSEEK_API_KEY", "key_re": r"sk-(?!ant-|or-)[A-Za-z0-9_\-]{20,300}", "key_hint": "sk-…",
                 "models": "bearer", "access": "API-Schlüssel, Abrechnung nach Verbrauch über platform.deepseek.com.",
                 "native": "Chat Completions"},
    "gemini": {"label": "Google Gemini", "hermes": "gemini",
               "base_url": "https://generativelanguage.googleapis.com/v1beta", "key_env": "GEMINI_API_KEY",
               "key_re": r"AIza[A-Za-z0-9_\-]{30,60}", "key_hint": "AIza…", "models": "gemini",
               "access": "API-Schlüssel aus Google AI Studio. Kostenlose Stufe mit Limits, sonst nach Verbrauch.",
               "native": "Gemini API (eigener Client in Hermes)"},
    "mistral": {"label": "Mistral", "hermes": "custom:mistral", "base_url": "https://api.mistral.ai/v1",
                "key_env": "MISTRAL_API_KEY", "key_re": r"[A-Za-z0-9_\-]{20,300}", "key_hint": "",
                "models": "bearer", "provider_entry": "mistral",
                "access": "API-Schlüssel aus console.mistral.ai, nach Verbrauch.",
                "native": "Chat Completions (OpenAI-kompatibel)"},
    "anthropic": {"label": "Anthropic Claude", "hermes": "anthropic", "base_url": "https://api.anthropic.com/v1",
                  "key_env": "ANTHROPIC_API_KEY", "key_re": r"sk-ant-[A-Za-z0-9_\-]{20,300}", "key_hint": "sk-ant-…",
                  "models": "anthropic", "access": "API-Schlüssel von console.anthropic.com, nach Verbrauch.",
                  "native": "Messages API"},
}
RESERVED = set(CATALOG) | {"local", "custom", "openai-api", "auto"}

ROLES = ("assistant", "coding", "architecture", "security_review", "tests", "docs", "subagents", "summaries",
         "background")
ROLE_LABELS = {"assistant": "Allgemeine Assistenz", "coding": "Coding", "architecture": "Architektur",
               "security_review": "Security Review", "tests": "Testgenerierung", "docs": "Dokumentation",
               "subagents": "Subagenten", "summaries": "Zusammenfassungen", "background": "Hintergrundaufgaben"}
# Was Hermes heute selbst umsetzt (config.yaml); alles andere: nur gespeichert
ROLE_HERMES = {"subagents": ("delegation.provider", "delegation.model"),
               "summaries": ("auxiliary.compression.provider", "auxiliary.compression.model")}
# Hermes-Standard, wenn keine Regel gesetzt ist (H:hermes_cli/config_defaults.py delegation, _aux): erben
ROLE_HERMES_DEFAULT = {"subagents": "", "summaries": "auto"}

_MODEL_RE = re.compile(r"[A-Za-z0-9._:/@+\-]{1,160}")
_EP_RE = re.compile(r"[a-z][a-z0-9\-]{1,30}")
_HOST_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._\-]{0,251}[A-Za-z0-9.])?")

# Review Welle 3 (W1): Einstufung von IP-Adressen mit festen Netzen. ipaddress.is_private und is_global ändern sich
# zwischen Python-Versionen (6to4 galt unter 3.14 als lokal, unter 3.11 nicht). Alles, was hier nicht steht, ist Cloud.
_LOCAL_NETS = tuple(ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "::1/128", "fc00::/7"))
# Nie ein Ziel: unbestimmt, Link-Local (auch Metadaten-Dienste), Multicast, reserviert, Teredo, NAT64 für private
# Netze, veraltete IPv4-kompatible Adressen
_BLOCKED_NETS = tuple(ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "169.254.0.0/16", "224.0.0.0/4", "240.0.0.0/4", "::/96", "fe80::/10", "fec0::/10", "ff00::/8",
    "2001::/32", "64:ff9b:1::/48"))
_MAPPED, _NAT64, _6TO4 = (ipaddress.ip_network(n) for n in ("::ffff:0:0/96", "64:ff9b::/96", "2002::/16"))


class ProviderError(ValueError):
    """Eingabe abgelehnt; Meldung ist für das Panel gedacht (nie mit Schlüssel)."""


# ------------------------------------------------------------------ Prüfungen
def check_url(url) -> str:
    """http(s)-URL ohne Zugangsdaten, ohne Leerzeichen, ohne ${…}-Platzhalter. Endet nicht auf /."""
    if not isinstance(url, str) or not url.strip() or len(url) > 2048:
        raise ProviderError("Adresse fehlt")
    url = url.strip().rstrip("/")
    try:
        u = urllib.parse.urlsplit(url)
        host, port = u.hostname, u.port
    except ValueError:
        raise ProviderError("Adresse ungültig") from None
    if u.scheme not in ("http", "https") or not host or re.search(r"[\s\x00-\x1f\x7f]", url):
        raise ProviderError("Adresse muss mit http:// oder https:// beginnen")
    if u.username or u.password or "${" in url or "$(" in url or "`" in url:
        raise ProviderError("Adresse ohne Zugangsdaten und ohne Platzhalter")
    if u.query or u.fragment:
        raise ProviderError("Adresse ohne ? und #")
    if port == 0 or "%" in host or (":" not in host and not _HOST_RE.fullmatch(host)):   # mit „:“: IPv6 in Klammern
        raise ProviderError("Adresse: Rechnername nur mit Buchstaben, Ziffern, Punkt, - und _ (oder eine IP-Adresse)")
    return url


def ip_kind(ip: str) -> str:
    """local (Loopback oder privates Netz), cloud (öffentlich, auch 100.64/10) oder blocked (nie ein Ziel, auch: keine
    IP-Adresse). IPv4 in IPv6 (mapped, NAT64, 6to4) gilt nie als lokal: Zeigt sie auf ein öffentliches Ziel, ist sie
    Cloud, sonst blocked."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return "blocked"
    if isinstance(a, ipaddress.IPv6Address):
        if a.scope_id:
            return "blocked"
        n = int(a)
        v4 = n & 0xFFFFFFFF if a in _MAPPED or a in _NAT64 else (n >> 80) & 0xFFFFFFFF if a in _6TO4 else None
        if v4 is not None:
            return "cloud" if ip_kind(str(ipaddress.IPv4Address(v4))) == "cloud" else "blocked"
    if any(a in net for net in _LOCAL_NETS):
        return "local"
    return "blocked" if any(a in net for net in _BLOCKED_NETS) else "cloud"


def is_local_url(url: str) -> bool:
    """Loopback, private Netze, .local/.lan/.home/.internal: kein Cloud-Ziel (für Datenschutz-Hinweise). Ohne
    Namensauflösung. Vor dem Senden prüft der LLM-Proxy die aufgelösten Adressen (nuorb_llmproxy.check_ips)."""
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host == "localhost" or host.endswith((".local", ".lan", ".home", ".internal", ".localhost", ".home.arpa"))
    return ip_kind(host) == "local"


def is_cloud_model(name) -> bool:
    """Ollama-Modelle mit Cloud-Kennung (z. B. gpt-oss:120b-cloud, kimi-k2:cloud) rechnen nicht auf dem eigenen
    Rechner: Ollama reicht sie weiter. Sie zählen wie ein Cloud-Ziel, auch wenn das Ziel selbst lokal ist."""
    n = str(name).lower()
    return "-cloud" in n or ":cloud" in n


def rule_cloud(rule: dict, tg: dict) -> bool:
    """Geht eine Regel {target, model} in die Cloud? Ein unbekanntes Ziel zählt als Cloud."""
    return (tg.get(rule["target"]) or {}).get("cloud") is not False or is_cloud_model(rule["model"])


def check_key(provider: str, value) -> str:
    """Schlüssel nach Anbieter prüfen. Gibt den bereinigten Wert zurück, Meldung ohne den Wert."""
    if not isinstance(value, str):
        raise ProviderError("Schlüssel fehlt")
    v = value.strip()
    if not v or "\n" in v or "\r" in v or len(v) > 4096:
        raise ProviderError("Schlüssel fehlt oder ist ungültig")
    if provider in CATALOG:
        if not re.fullmatch(CATALOG[provider]["key_re"], v):
            hint = CATALOG[provider]["key_hint"]
            raise ProviderError(f"Das sieht nicht wie ein Schlüssel von {CATALOG[provider]['label']} aus"
                                + (f" ({hint})" if hint else ""))
    elif not re.fullmatch(r"[\x21-\x7e]{8,4096}", v):
        raise ProviderError("Schlüssel: nur sichtbare Zeichen ohne Leerzeichen")
    return v


def check_model(name) -> str:
    if not isinstance(name, str) or not _MODEL_RE.fullmatch(name.strip()):
        raise ProviderError("Ungültiger Modellname")
    return name.strip()


def check_endpoint_name(name) -> str:
    if not isinstance(name, str) or not _EP_RE.fullmatch(name.strip()) or name.strip() in RESERVED:
        raise ProviderError("Name: Kleinbuchstaben, Ziffern und -, 2 bis 31 Zeichen, nicht wie ein Anbieter")
    return name.strip()


def endpoint_key_env(name: str) -> str:
    """Schlüsselvariable eines eigenen Endpunkts (fest aus dem Namen, passt zu nuorb_common.ENV_ALLOW_RE)."""
    return "NUORB_EP_" + check_endpoint_name(name).upper().replace("-", "_") + "_API_KEY"


def endpoint_entry(name: str, label: str, url: str, with_key: bool) -> dict:
    """providers.<name> für config.yaml. Nur Felder der Erlaubnisliste."""
    lab = " ".join(str(label or name).split())[:60]
    if not lab or re.search(r"[\x00-\x1f\x7f]", lab):
        raise ProviderError("Anzeigename ungültig")
    e = {"name": lab, "api": check_url(url)}
    if with_key:
        e["key_env"] = endpoint_key_env(name)
    return e


# ------------------------------------------------------------------ Ziele (Anbieter + Endpunkte)
def clean_label(value, fallback: str) -> str:
    """Anzeigename aus config.yaml (gehört hermes, Review 3b X4): höchstens 60 Zeichen in einer Zeile, ohne Steuer-,
    Format- und Bidi-Zeichen. Kein Text oder nichts übrig: fallback."""
    if not isinstance(value, str):
        return fallback
    t = "".join(" " if c.isspace() else c for c in value[:1000])
    t = "".join(c for c in t if not unicodedata.category(c).startswith("C"))
    return " ".join(t.split())[:60] or fallback


def _entry_cloud(tid: str, e: dict, confirmed: dict) -> tuple[str, bool]:
    """(Adresse, Cloud?) eines Eintrags aus config.yaml. Fehlende oder unklare Adresse heißt Cloud. Hat der Admin
    genau diese Adresse im LLM-Proxy bestätigt, gilt die dabei geprüfte Einstufung. Nur begrenzte Zeichenketten
    (Review 3b X5: str() auf verschachtelte YAML-Aliase wächst unbegrenzt), sonst fehlt die Adresse."""
    urls = [e[k] for k in ("api", "base_url") if e.get(k)]
    if not all(isinstance(x, str) and len(x) <= 2048 for x in urls):
        return "", True
    url = urls[0] if urls else ""
    c = confirmed.get(tid)
    if c and urls and all(x.strip().rstrip("/") == c["url"] for x in urls):
        return url, c["cloud"] is not False
    return url, not (urls and all(is_local_url(x) for x in urls))


def targets(providers_cfg, local_provider: str, confirmed: dict | None = None, *,
            unsure: bool = False) -> dict[str, dict]:
    """Alle wählbaren Ziele: Katalog, lokales Gehirn, eigene Endpunkte aus config.yaml providers. Auch das lokale
    Gehirn wird nach seiner Adresse eingestuft (Review W1), denn config.yaml gehört hermes. confirmed: bestätigte
    Zieladressen des LLM-Proxys ({id: {url, cloud, …}}). Panel und Proxy übergeben dieselben (Review 3b X2). unsure:
    Sie waren nicht lesbar, dann gilt jedes Ziel als Cloud."""
    out: dict[str, dict] = {}
    confirmed = confirmed or {}
    providers_cfg = providers_cfg if isinstance(providers_cfg, dict) else {}
    for pid, c in CATALOG.items():
        out[pid] = {"id": pid, "label": c["label"], "hermes": c["hermes"], "cloud": True, "kind": "catalog",
                    "url": c["base_url"], "key_env": c["key_env"]}
    e = providers_cfg.get(local_provider)
    url, cloud = _entry_cloud("local", e if isinstance(e, dict) else {}, confirmed)
    out["local"] = {"id": "local", "label": "Lokales Gehirn", "hermes": f"custom:{local_provider}", "cloud": cloud,
                    "kind": "local", "url": url}
    for name, e in providers_cfg.items():
        if name == local_provider or name in RESERVED or not isinstance(e, dict) or not _EP_RE.fullmatch(str(name)):
            continue
        url, cloud = _entry_cloud(f"ep:{name}", e, confirmed)
        out[f"ep:{name}"] = {"id": f"ep:{name}", "label": clean_label(e.get("name"), name), "hermes": f"custom:{name}",
                             "cloud": cloud, "kind": "endpoint", "url": url,
                             # P1: Schlüsselname nur aus dem Eintragsnamen, nie aus dem Eintrag; steht dort ein
                             # anderer (nicht gebundener) Name, gibt es keinen Schlüssel
                             "key_env": endpoint_key_env(name) if e.get("key_env") == endpoint_key_env(name) else None}
    if unsure:
        for t in out.values():
            t["cloud"] = True
    return out


# ------------------------------------------------------------------ Modelllisten
_CACHE: dict[str, tuple[float, dict]] = {}


def _cache_key(target: str, url: str, key: str) -> str:
    return f"{target}|{url}|{hashlib.sha256(key.encode()).hexdigest()[:16] if key else '-'}"


def _clean_error(text: str, key: str) -> str:
    t = re.sub(r"[\x00-\x1f\x7f]", " ", str(text))[:200]
    if key and len(key) >= 6:
        t = t.replace(key, "‹verborgen›")
    return t


def parse_models(kind: str, data) -> list[dict]:
    """Antwort der /models-API in [{id, free?}] umwandeln (unbekannte Form: ProviderError)."""
    out = []
    if kind == "gemini":
        items = data.get("models") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ProviderError("Antwort ohne Modellliste")
        for m in items:
            if not isinstance(m, dict) or not isinstance(m.get("name"), str):
                continue
            if "generateContent" not in (m.get("supportedGenerationMethods") or []):
                continue
            mid = m["name"].removeprefix("models/")
            out.append({"id": mid, "context": m.get("inputTokenLimit") if isinstance(m.get("inputTokenLimit"), int)
                        else None})
    else:
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ProviderError("Antwort ohne Modellliste")
        for m in items:
            if not isinstance(m, dict) or not isinstance(m.get("id"), str):
                continue
            e = {"id": m["id"]}
            ctx = m.get("context_length")
            if isinstance(ctx, int) and not isinstance(ctx, bool):
                e["context"] = ctx
            if m["id"].endswith(":free"):
                e["free"] = True
            out.append(e)
    out = [m for m in out if _MODEL_RE.fullmatch(m["id"])][:MAX_MODELS]
    return sorted(out, key=lambda m: m["id"])


def models_request(target: dict, key: str) -> tuple[str, dict]:
    """(URL, Kopfzeilen) für die Modellliste eines Ziels."""
    tid = target["id"]
    if tid in CATALOG:
        c = CATALOG[tid]
        base, how = c["base_url"], c["models"]
    else:
        base, how = target.get("url") or "", "bearer"
    base = check_url(base)
    headers = {"Accept": "application/json"}
    if how == "gemini":
        return base + "/models?pageSize=1000", ({**headers, "x-goog-api-key": key} if key else headers)
    if how == "anthropic":
        return base + "/models?limit=1000", ({**headers, "x-api-key": key, "anthropic-version": "2023-06-01"}
                                            if key else headers)
    return base + "/models", ({**headers, "Authorization": f"Bearer {key}"} if key else headers)


async def list_models(target: dict, key: str, *, refresh: bool = False, transport=None,
                      timeout: float = MODELS_TIMEOUT, now=time.monotonic) -> dict:
    """Modellliste live abfragen (oder aus dem Cache). Ergebnis {ok, models, error, cached, url}; nie der Schlüssel.
    transport: für Tests (httpx.MockTransport)."""
    import httpx
    tid = target["id"]
    try:
        url, headers = models_request(target, key)
    except ProviderError as exc:
        return {"ok": False, "models": [], "error": str(exc), "cached": False}
    if tid in CATALOG and tid != "openrouter" and not key:   # OpenRouter zeigt seine Liste auch ohne Schlüssel
        return {"ok": False, "models": [], "error": "Kein Schlüssel gesetzt", "cached": False}
    ck = _cache_key(tid, url, key)
    hit = _CACHE.get(ck)
    if hit and not refresh and now() - hit[0] < MODELS_TTL:
        return {**hit[1], "cached": True}
    shown = url.split("?", 1)[0]
    try:
        # W4/X1: nie über einen Proxy oder eine CA aus der Umgebung (HTTP_PROXY, SSL_CERT_FILE), wie im LLM-Proxy. Auch
        # bei festen Anbietern, denn hier geht ihr Schlüssel mit.
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, transport=transport,
                                     trust_env=False) as c:
            r = await c.get(url, headers=headers)
    except httpx.TimeoutException:
        return {"ok": False, "models": [], "error": f"Zeitüberschreitung nach {timeout:g} s ({shown})", "cached": False}
    except httpx.HTTPError as exc:
        return {"ok": False, "models": [], "error": _clean_error(f"nicht erreichbar ({exc.__class__.__name__})", key),
                "cached": False}
    if r.status_code >= 300:
        reason = {401: "Schlüssel abgelehnt", 403: "kein Zugriff", 404: "keine Modellliste unter dieser Adresse",
                  429: "Ratenlimit erreicht"}.get(r.status_code, "Fehler des Anbieters")
        if 300 <= r.status_code < 400:
            reason = "Weiterleitung (nicht gefolgt)"
        return {"ok": False, "models": [], "error": f"HTTP {r.status_code}: {reason}", "cached": False}
    try:
        data = json.loads(r.content[: 8 << 20])
        models = parse_models(CATALOG[tid]["models"] if tid in CATALOG else "bearer", data)
    except (ValueError, ProviderError) as exc:
        return {"ok": False, "models": [], "error": _clean_error(f"Antwort unbrauchbar ({exc})", key), "cached": False}
    res = {"ok": True, "models": models, "error": None, "count": len(models)}
    _CACHE[ck] = (now(), res)
    return {**res, "cached": False}


# ------------------------------------------------------------------ Routing
def empty_routing() -> dict:
    return {"schema": SCHEMA, "roles": {}, "fallback": []}


def _check_rule(r, tg: dict, what: str) -> dict:
    if not isinstance(r, dict) or set(r) - {"target", "model"}:
        raise ProviderError(f"{what}: Ziel und Modell angeben")
    if r.get("target") not in tg:
        raise ProviderError(f"{what}: Ziel unbekannt")
    return {"target": r["target"], "model": check_model(r.get("model"))}


def check_routing(d, tg: dict) -> dict:
    """Routing-Regeln prüfen und normalisieren. tg: targets(…)."""
    if not isinstance(d, dict) or set(d) - {"schema", "roles", "fallback"}:
        raise ProviderError("Routing: Aufbau unbekannt")
    if d.get("schema", SCHEMA) != SCHEMA:
        raise ProviderError("Routing: Schema unbekannt")
    roles = d.get("roles") or {}
    if not isinstance(roles, dict) or set(roles) - set(ROLES):
        raise ProviderError("Routing: unbekannte Rolle")
    out = empty_routing()
    for role in ROLES:
        if roles.get(role):
            out["roles"][role] = _check_rule(roles[role], tg, ROLE_LABELS[role])
    fb = d.get("fallback") or []
    if not isinstance(fb, list) or len(fb) > MAX_FALLBACK:
        raise ProviderError(f"Fallback-Kette: höchstens {MAX_FALLBACK} Einträge")
    out["fallback"] = [_check_rule(r, tg, "Fallback") for r in fb]
    return out


def load_routing(raw: str | None, tg: dict) -> dict:
    """Gespeicherte Regeln; unlesbar oder ungültig: leer (mit Hinweis), nie halb übernommen."""
    if not raw:
        return {**empty_routing(), "problem": None}
    try:
        return {**check_routing(json.loads(raw), tg), "problem": None}
    except (ValueError, ProviderError) as exc:
        return {**empty_routing(), "problem": f"Gespeicherte Routing-Regeln ungültig ({exc}), nicht angewendet"}


def routing_changes(rt: dict, tg: dict) -> tuple[dict, list[str]]:
    """config.yaml-Änderungen für den in Hermes wirksamen Teil, dazu Liste der Cloud-Ziele (für die Bestätigung).
    Rollen, die Hermes nicht kennt, werden nur gespeichert. Der LLM-Proxy nutzt sie aber, darum stehen auch ihre
    Cloud-Ziele in der Liste (Review W3)."""
    ch: dict = {}
    cloud: list[str] = []
    for role, (pp, mp) in ROLE_HERMES.items():
        r = rt["roles"].get(role)
        ch[pp], ch[mp] = (tg[r["target"]]["hermes"], r["model"]) if r else (ROLE_HERMES_DEFAULT[role], "")
    for role, r in rt["roles"].items():
        if rule_cloud(r, tg):
            cloud.append(f"{ROLE_LABELS[role]}: {tg[r['target']]['label']}")
    # Leere Kette: fallback_providers bleibt, wie der Gehirn-Modus ihn setzt (Claude-Ausweich-Block)
    if rt["fallback"]:
        ch["fallback_providers"] = [{"provider": tg[r["target"]]["hermes"], "model": r["model"]}
                                    for r in rt["fallback"]]
    for r in rt["fallback"]:
        if rule_cloud(r, tg):
            cloud.append(f"Fallback: {tg[r['target']]['label']}")
    for r in [*rt["roles"].values(), *rt["fallback"]]:   # Mistral braucht den benannten Eintrag
        entry = CATALOG.get(r["target"], {}).get("provider_entry")
        if entry:
            c = CATALOG[r["target"]]
            ch[f"providers.{entry}"] = {"name": c["label"], "api": c["base_url"], "key_env": c["key_env"]}
    return ch, sorted(set(cloud))


def role_view(rt: dict, tg: dict, cfg: dict) -> list[dict]:
    """Für das Panel: je Rolle Regel, ob Hermes sie umsetzt, und was Hermes heute tatsächlich nutzt."""
    model = _v if isinstance(_v := cfg.get("model"), dict) else {}
    out = []
    for role in ROLES:
        r = rt["roles"].get(role)
        eff = None
        if role == "assistant":
            eff = {"provider": model.get("provider"), "model": model.get("default")}
        elif role in ROLE_HERMES:
            pp, mp = ROLE_HERMES[role]
            cur: Any = cfg   # wird beim Abstieg dict oder None
            for k in pp.split(".")[:-1]:
                cur = cur.get(k) if isinstance(cur, dict) else None
            if isinstance(cur, dict):
                eff = {"provider": cur.get(pp.rsplit(".", 1)[1]) or None, "model": cur.get(mp.rsplit(".", 1)[1]) or None}
        out.append({"role": role, "label": ROLE_LABELS[role], "rule": r,
                    "cloud": bool(r and rule_cloud(r, tg)),
                    "applies": "hermes" if role in ROLE_HERMES else ("brain" if role == "assistant" else "stored"),
                    "effective": eff})
    return out
