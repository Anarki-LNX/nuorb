#!/usr/bin/env python3
"""NuOrb-Server (Docker): Start des Admin-Panels (NuOrb-Admin) im Container.

Lädt nuorb-admin/server.py unverändert als Modul und passt es an den Container an:
  * Dienste: s6 statt systemd (Status über s6-svstat, Neustart über s6-svc), Protokolle aus Dateien.
  * Kein Xiaomi-Handy (Seite „Handy“ ausgeblendet, kein SSH).
  * Neu: Ersteinrichtung (LLM wählen, Claude-Schlüssel) und „Gerät koppeln“ (QR-Code, Geräteliste).
Die neuen Seiten sind eigenständige HTML-Dateien unter /static/docker/, ihre API liegt hinter dem Admin-Login.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import datetime as dt
import base64
import io
import json
import os
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import Any

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.routing import APIRoute
from starlette.responses import JSONResponse

sys.path.insert(0, "/opt/nuorb/admin")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import nuorb_common as jc  # noqa: E402
import route_hooks  # noqa: E402
import update_check as uc  # noqa: E402
import server as adm  # noqa: E402  (nuorb-admin/server.py)
import weather_admin  # noqa: E402  (Verwaltungsseite „Wetter“)
import tasks_api  # noqa: E402  (PK5: persistente Aufgaben, Runner und /api/tasks)
import panel_chat  # noqa: E402  (M21: Orb im Panel, feste Weiterleitung an die Oberfläche)

weather_admin.TR, weather_admin.LANG = jc.tr, jc.lang

app = adm.app
# Getrennte Benutzer (v0.7.4): Lesedateien für Hermes in CONF auf 0640 (Gruppe vom setgid-Ordner)
jc.admin_hooks(adm)
# Ab v0.7.8 ohne Fähigkeiten: Dateien von Hermes (config.yaml, .env, Skills, Protokolle, Hermes-CLI) über den
# Hermes-Dateidienst, der als hermes läuft (app/nuorb_hfs.py, s6-Dienst nuorb-hfs). Ohne NUORB_HFS_SOCKET (Tests,
# Start außerhalb des Images) wie bisher direkt.
HFS = None
if jc.env("NUORB_HFS_SOCKET"):
    import nuorb_hfs  # noqa: E402
    HFS = nuorb_hfs.install(adm, jc.env("NUORB_HFS_SOCKET"))
PAGES = jc.APP / "pages"
SVC = {"hermes": None, "stt": "nuorb-stt", "ui": "nuorb-ui", "admin": "nuorb-admin"}
LOGS = jc.J / "logs"

# ------------------------------------------------------------------ Dienste über s6
adm.UNITS.clear()
# Sichtbare Kurznamen (die s6-Dienste heißen intern nuorb-*; die Zuordnung steht in SVC). Anzeigenamen: UNIT_LABELS von nuorb-admin.
adm.UNITS.update({"hermes": "gateway", "stt": "stt", "ui": "ui", "admin": "admin"})


def gateway_slot() -> Path | None:
    """Hermes registriert sein Gateway dynamisch unter /run/hermes-service/<name>."""
    root = Path("/run/hermes-service")
    with_sup = [p for p in sorted(root.glob("*")) if (p / "supervise").exists() and "gateway" in p.name] if root.is_dir() else []
    return with_sup[0] if with_sup else None


def svc_dir(name: str) -> Path | None:
    if name == "hermes":
        return gateway_slot()
    p = Path("/run/service") / str(SVC[name])
    return p if p.exists() else None


async def unit_state(name: str) -> dict:
    out = ""
    if name == "hermes" and HFS:   # Gateway-Dienst gehört hermes: Status über den Hermes-Dateidienst
        try:
            r = await asyncio.to_thread(HFS.call, "gateway", action="status")
        except OSError:
            r = {}
        d, out = r.get("slot"), str(r.get("status") or "")
    else:
        d = svc_dir(name)
    if d and not out:
        p = await asyncio.create_subprocess_exec("s6-svstat", "-o", "up,pid,updownfor,normallyup", str(d),
                                                 stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out = (await p.communicate())[0].decode().strip()
    parts = out.split()
    up = parts[:1] == ["true"]
    since = None
    if len(parts) >= 3 and parts[2].isdigit():
        # ISO-Zeitstempel wie unter systemd; die Seite formatiert ihn je Sprache
        since = (dt.datetime.now().astimezone() - dt.timedelta(seconds=int(parts[2]))).isoformat(timespec="seconds")
    return {"id": name, "unit": adm.UNITS[name], "label": adm.UNIT_LABELS[name],
            "active": "active" if up else ("inactive" if d else "unknown"), "sub": "running" if up else "dead",
            "since": since, "memory": None, "restarts": None}


adm.unit_state = unit_state
adm.CTL_DIR = jc.J / "ctl"  # Verzeichnis existiert -> Admin-Seite bietet Neustarts an


async def restart_gateway() -> tuple[bool, str]:
    """Hermes-Gateway neu starten (liest .env und config.yaml beim Start). Ab v0.7.8 über den Hermes-Dateidienst."""
    if HFS:
        try:
            r = await asyncio.to_thread(HFS.call, "gateway", action="restart")
            return bool(r.get("ok")), str(r.get("output") or "")
        except OSError as exc:
            return False, str(exc.strerror or exc)
    slot = svc_dir("hermes")
    if not slot:
        return False, "gateway not found"
    p = await asyncio.create_subprocess_exec("s6-svc", "-r", str(slot), stderr=asyncio.subprocess.PIPE)
    err = (await p.communicate())[1].decode()[:200]
    return p.returncode == 0, err


async def service_restart(request: Request):
    name = request.path_params["name"]
    if name not in adm.UNITS:
        raise HTTPException(404, jc.tr("Unbekannter Dienst.", "Unknown service."))
    d = svc_dir(name) if not (name == "hermes" and HFS) else "hfs"
    if not d:
        raise HTTPException(503, jc.tr("Dienst nicht gefunden.", "Service not found."))
    adm.audit(adm.who(request), f"Restart requested: {adm.UNITS[name]}")
    if name == "hermes" and HFS:
        ok, err = await restart_gateway()
        res = {"id": "s6", "action": "restart", "unit": adm.UNITS[name], "ok": ok,
               "message": jc.tr("neu gestartet", "restarted") if ok else jc.tr("Neustart fehlgeschlagen", "restart failed") + f" {err}", "time": adm.now_iso()}
        adm.atomic_write(adm.CTL_DIR / "result.json", json.dumps(res), 0o600)
        return {"ok": ok, "result": res}
    if name == "admin":  # sich selbst: Antwort zuerst, dann Neustart
        asyncio.get_running_loop().call_later(0.5, lambda: subprocess.Popen(["s6-svc", "-r", str(d)]))
        return {"ok": True, "self": True}
    p = await asyncio.create_subprocess_exec("s6-svc", "-r", str(d), stderr=asyncio.subprocess.PIPE)
    err = (await p.communicate())[1].decode()[:200]
    ok = p.returncode == 0
    res = {"id": "s6", "action": "restart", "unit": adm.UNITS[name], "ok": ok,
           "message": jc.tr("neu gestartet", "restarted") if ok else jc.tr("Neustart fehlgeschlagen", "restart failed") + f" {err}", "time": adm.now_iso()}
    adm.atomic_write(adm.CTL_DIR / "result.json", json.dumps(res), 0o600)
    return {"ok": ok, "result": res}


# Protokolle: Dateien statt journald
for key, fname, label in (("j-hermes", None, "Service: Hermes gateway"), ("j-stt", "stt", "Service: speech recognition"),
                          ("j-ui", "ui", "Service: UI"), ("j-admin", "admin", "Service: admin")):
    if fname:
        # Spracherkennung schreibt als hermes in dessen Bereich im Zustands-Volume (ab v0.7.8)
        adm.LOG_SOURCES[key] = ("file", (jc.HERMES_AREA / "logs" if fname == "stt" else LOGS) / fname / "current", label)
    else:
        adm.LOG_SOURCES.pop(key, None)

adm.tail = jc.safe_tail   # Protokolle im Bereich von hermes: kein Symlink-Folgen, kein Hängen an FIFOs

# ------------------------------------------------------------------ Aufrufe an die Oberfläche mit internem Token
_orig_probe = adm.probe


def _internal_headers() -> dict:
    try:
        return {"X-NuOrb-Internal": adm.INTERNAL_TOKEN_FILE.read_text().strip()}
    except OSError:
        return {}


async def probe(url: str, timeout: float = 1.5, headers: dict | None = None, verify=True):
    if url.startswith(adm.UI_URL):
        headers = {**(headers or {}), **_internal_headers()}
    if jc.tls_mode() == "custom" and url.startswith(adm.UI_URL):
        verify = False  # eigenes Zertifikat passt nicht auf 127.0.0.1; Aufruf bleibt im Container
    return await _orig_probe(url, timeout, headers, verify)


adm.probe = probe


async def tts_test(request: Request):
    d = await adm.body(request)
    text = str(d.get("text") or ("Guten Tag. Alle Systeme sind bereit." if jc.lang() == "de" else "Hello. All systems are ready."))[:300]
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=20, verify=adm.ui_ssl_ctx() if jc.tls_mode() == "selfsigned" else False) as c:
            r = await c.post(f"{adm.UI_URL}/api/tts", json={"text": text}, headers=_internal_headers())
        if r.status_code >= 400:
            raise HTTPException(502, jc.tr("Sprachausgabe nicht erreichbar.", "Speech output not reachable."))
        return Response(r.content, media_type=r.headers.get("content-type", "audio/wav"))
    except httpx.HTTPError:
        raise HTTPException(502, jc.tr("Sprachausgabe nicht erreichbar.", "Speech output not reachable."))


# ------------------------------------------------------------------ kein Xiaomi-Handy im generischen Image


async def phone_status(cached: bool = False) -> dict:
    return {"reachable": False, "host": "", "configured": False, "status": None, "error": None, "disabled": True}


adm.phone_status = phone_status


# ------------------------------------------------------------------ Smart Home: Skript liegt im Image, nicht unter ~/.hermes
if hasattr(adm, "SH_SCRIPT"):
    adm.SH_SCRIPT = Path("/opt/nuorb/smarthome/smarthome_mcp.py")


# ------------------------------------------------------------------ Einrichtungscode: Hinweis für Docker
_orig_auth_state = adm.auth_state


async def auth_state(request: Request):
    st = _orig_auth_state(request)
    st = dict(await st if asyncio.iscoroutine(st) else st)
    st["setupHint"] = None if adm.auth_configured() else \
        f"docker compose exec nuorb cat {adm.SETUP_FILE}\n# {jc.tr('oder', 'or')}: docker compose logs nuorb | grep -i 'setup code'"
    # Marke/Sprache für Login und Fußzeile (Feld „ui“ von NuOrb-Admin): Sprache nach ADMIN_LANG, Servername nur mit der Marke
    ui = dict(st.get("ui") or {})
    ui.update(brand=ui.get("brand") or jc.brand(), ui_lang=jc.ui_lang_setting(), server=jc.server_label())
    st["ui"] = ui
    st.setdefault("ui_lang", ui["ui_lang"])
    st.setdefault("brand", ui["brand"])
    return st


# ------------------------------------------------------------------ Ersteinrichtung (LLM + Schlüssel)
SETUP_DONE = jc.CONF / "setup-done.json"
OLLAMA_PROVIDER = getattr(adm, "OLLAMA_PROVIDER", "pc-ollama")  # derselbe Eintrag wie „Model & Fallback“ der NuOrb-Verwaltung


def setup_state() -> dict:
    cfg = adm.to_plain(adm.load_config_rt())
    model = cfg.get("model") or {}
    prov = (cfg.get("providers") or {}).get(OLLAMA_PROVIDER) or {}
    return {"done": SETUP_DONE.exists(), "lang": jc.lang(), "ui_lang": jc.ui_lang_setting(), "name": jc.server_name(),
            "ollama_url": (adm.ollama_base(cfg) if hasattr(adm, "ollama_base") else (prov.get("api") or "").removesuffix("/v1"))
            or jc.env("NUORB_INIT_OLLAMA_URL").removesuffix("/v1") or _bundled_ollama(),
            "ollama_model": (model.get("default") if str(model.get("provider", "")).startswith("custom:") else "")
            or jc.env("NUORB_INIT_OLLAMA_MODEL"),
            "anthropic_key": _key_hint(adm.env_value("ANTHROPIC_API_KEY")),
            "brain": adm.brain_state()["mode"], "claude_models": adm.CLAUDE_MODELS,
            "remote_model": adm.brain_state()["remote_model"],
            "voice": jc.voice_name(), "voice_choices": jc.VOICE_CHOICES,
            "voices_installed": sorted(p.stem for p in (jc.MODELS / "voices").glob("*.onnx")),
            "models": models_info(), **assistant_state(),
            # lokales Gehirn: Ollama oder OpenAI-kompatibel (docs/llm-backends.md), Werte von der NuOrb-Verwaltung
            "llm_type": adm.llm_type() if hasattr(adm, "llm_type") else "ollama",
            "llm_server": adm.llm_server(cfg) if hasattr(adm, "llm_server") else "Ollama",
            "llm_api_key_set": bool(adm.llm_key(cfg)) if hasattr(adm, "llm_key") else False}


def _bundled_ollama() -> str:
    """Vorschlag nur, wenn das Compose-Profil „ollama“ wirklich läuft (Dienstname auflösbar)."""
    import socket
    try:
        socket.getaddrinfo("ollama", 11434)
        return "http://ollama:11434"
    except OSError:
        return ""


def models_info() -> dict:
    st = jc.models_status()
    stt_ok = (jc.MODELS / "stt/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8/encoder.int8.onnx").exists()
    return {**st, "stt_ready": stt_ok, "voice_ready": (jc.MODELS / "voices" / f"{jc.voice_name()}.onnx.json").exists()}


async def setup_models(request: Request):
    return models_info()


def about_info() -> dict:
    """Seite „Über“: Version, Spracherkennung und aktive Stimme mit Lizenz und Namensnennung."""
    voice = jc.voice_name()
    voices = [{"id": v, "lang": lg, "active": v == voice, **jc.VOICE_CREDITS.get(v, {"name": label})}
              for lg, opts in jc.VOICE_CHOICES.items() for v, label in opts]
    if voice not in {v["id"] for v in voices}:
        voices.insert(0, {"id": voice, "lang": voice[:2], "active": True, "name": voice, "license": "?"})
    return {"server": jc.server_label(), "brand": jc.brand(), "ui_lang": jc.ui_lang_setting(),
            "stt": {**jc.STT_CREDIT, "ready": models_info().get("stt_ready")},
            "voice": voice, "voices": voices, "weather": weather_admin.credits(),
            "licenses_url": "https://github.com/Anarki-LNX/nuorb/blob/main/THIRD_PARTY_LICENSES.md",
            "licenses_path": "/usr/share/doc/nuorb/"}


async def about_get(request: Request):
    return about_info()


PERSONA_DEFAULTS = None


async def setup_language(request: Request):
    """Sprache und Stimme: ui.json (lang, piper_voice, Persona falls unverändert), Hermes stt/tts; Stimme laden."""
    import personas
    d = await adm.body(request)
    lg = d.get("lang")
    voice = str(d.get("voice") or "")
    if lg not in ("de", "en"):
        raise HTTPException(400, jc.tr("Sprache de oder en.", "Language must be de or en."))
    if not re.fullmatch(r"[a-z]{2}_[A-Z]{2}-[a-z0-9_]+-(x_low|low|medium|high)", voice):
        raise HTTPException(400, jc.tr("Ungültiger Stimmenname (z. B. de_DE-thorsten-medium).", "Invalid voice name (e.g. en_US-joe-medium)."))
    if jc.voice_replacement(voice):
        raise HTTPException(400, jc.tr(f"Die Stimme {voice} ist nicht für kommerzielle Nutzung freigegeben (Lizenz).",
                                       f"The voice {voice} is not licensed for commercial use."))
    ui = adm.read_ui_settings()
    fields = {"lang": lg, "piper_voice": voice}
    if not ui.get("persona") or ui.get("persona") in personas.PERSONA.values():
        fields["persona"] = personas.PERSONA[lg]   # eigene Persona bleibt unangetastet
    adm.write_ui_fields(fields, f"Einrichtung: Sprache {lg}, Stimme {voice}")
    for k, v in (("stt.language", lg), ("stt.openai.language", lg), ("tts.piper.voice", str(jc.MODELS / "voices" / f"{voice}.onnx"))):
        await adm.run_hermes("config", "set", k, v, timeout=60)
    adm.audit(adm.who(request), f"Einrichtung: Sprache {lg}, Stimme {voice}")
    if not (jc.MODELS / "voices" / f"{voice}.onnx.json").exists():
        if HFS:   # Modell-Volume gehört hermes: Download als hermes (ab v0.7.8)
            try:
                await asyncio.to_thread(HFS.call, "fetch_voice", voice=voice)
            except OSError as exc:
                raise HTTPException(503, jc.tr("Stimmen-Download nicht gestartet: ", "Voice download not started: ") + str(exc.strerror or exc))
        else:
            subprocess.Popen(["/opt/nuorb/venv/bin/python", "-I", "/opt/nuorb/app/fetch_models.py", "voice", voice],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return {"ok": True, "downloading": voice}
    return {"ok": True}


async def setup_get(request: Request):
    return setup_state()


async def setup_ollama_probe(request: Request):
    """Verbindungstest wie in der Verwaltung (llm_detect, Vertrag §1.4): Ollama oder OpenAI-kompatibel."""
    d = await adm.body(request)
    typ = d.get("type") if d.get("type") in ("ollama", "openai") else "ollama"
    url, warn = _normalize_llm(str(d.get("url", "")), typ)
    key = str(d.get("api_key") or "").strip() or (adm.llm_key() if hasattr(adm, "llm_key") else "")
    if hasattr(adm, "llm_detect"):
        try:   # prefer_ip: Adresse, unter der der Browser NuOrb aufruft (Fallback, wenn NUORB_HOST_IP fehlt)
            res = await adm.llm_detect(typ, url, key, prefer_ip=request.url.hostname or "")
        except TypeError:   # ältere Verwaltung ohne prefer_ip
            res = await adm.llm_detect(typ, url, key)
        if not res.get("ok"):
            return JSONResponse({"detail": res.get("error") or jc.tr("Server nicht erreichbar", "Server not reachable"),
                                 "firewall": res.get("firewall")}, status_code=502)
        return {"ok": True, "url": res.get("base") or url, "type": typ, "server": res.get("server"), "version": res.get("version"),
                "models": res.get("models") or [], "ctx": res.get("ctx"), "ctx_short": res.get("ctx_short") or [],
                "warn": res.get("warn") or warn}
    try:   # ältere Verwaltung ohne llm_detect: nur Ollama
        async with httpx.AsyncClient(trust_env=False, timeout=5) as c:
            v = (await c.get(f"{url}/api/version")).json()
            tags = (await c.get(f"{url}/api/tags")).json()
    except Exception as exc:
        raise HTTPException(502, jc.tr(f"Ollama unter {url} nicht erreichbar", f"Ollama at {url} not reachable") + f" ({exc.__class__.__name__}).")
    return {"ok": True, "url": url, "type": "ollama", "server": "Ollama", "warn": warn, "version": v.get("version"),
            "models": sorted(m.get("name") for m in tags.get("models", []))}


def _normalize_llm(raw: str, typ: str = "ollama") -> tuple[str, str]:
    """Adresse wie in der Verwaltung prüfen (llm_normalize): ollama mit Port 11434, openai ohne geratenen Port."""
    if hasattr(adm, "llm_normalize"):
        return adm.llm_normalize(raw, typ)
    return _normalize_ollama(raw)


def _normalize_ollama(raw: str) -> tuple[str, str]:
    """Gleiche Prüfung wie die NuOrb-Verwaltung (ollama_normalize): Schema/Port ergänzen, /v1 weg, Warnung bei localhost."""
    if hasattr(adm, "ollama_normalize"):
        return adm.ollama_normalize(raw)
    url = raw.strip().rstrip("/").removesuffix("/v1")
    if not re.fullmatch(r"https?://[A-Za-z0-9.\-\[\]:]{1,200}(:\d{1,5})?", url):
        raise HTTPException(400, jc.tr("Ungültige Adresse (z. B. http://192.0.2.30:11434).", "Invalid address (e.g. http://192.0.2.30:11434)."))
    return url, ""


def _key_hint(v: str) -> str:
    """Gespeicherter Anthropic-Schlüssel für die Anzeige: Anfang und letzte vier Zeichen, nie mehr."""
    v = (v or "").strip()
    if not v:
        return ""
    return f"sk-ant-…{v[-4:]}" if v.startswith("sk-ant-") and len(v) >= 20 else adm.mask(v)


def _env_set(name: str, value: str | None) -> None:
    lines, found = [], False
    for n, _v, raw in adm.read_env():
        if n == name:
            found = True
            if value:
                lines.append(f"{name}={value}")
        else:
            lines.append(raw)
    if not found and value:
        lines.append(f"{name}={value}")
    path = adm.FILES["env"][0]
    adm.backup("env", adm.read_text(path), f"Setup: {name}")
    adm.atomic_write(path, "\n".join(lines) + "\n", 0o600)


async def setup_apply(request: Request):
    """Schreibt LLM-Wahl: Ollama-Provider, Claude-Schlüssel, Gehirn-Modus. Danach Gateway-Neustart."""
    d = await adm.body(request)
    mode = d.get("mode")
    if mode not in ("local", "auto", "remote"):
        raise HTTPException(400, jc.tr("Modus fehlt (local, auto oder remote).", "Mode missing (local, auto or remote)."))
    typ = d.get("llm_type") if d.get("llm_type") in ("ollama", "openai") else "ollama"
    url = _normalize_llm(str(d.get("ollama_url")), typ)[0] if str(d.get("ollama_url") or "").strip() else ""
    model = str(d.get("ollama_model") or "").strip()
    lkey = str(d.get("llm_api_key") or "").strip()
    lkey_clear = bool(d.get("llm_api_key_clear"))
    key = str(d.get("anthropic_key") or "").strip()
    ctx = int(d.get("context") or 65536)
    if mode in ("local", "auto") and not (url and re.fullmatch(r"[A-Za-z0-9._:/\-]{1,120}", model)):
        raise HTTPException(400, jc.tr("Für Lokal/Automatisch braucht es die Adresse des lokalen Servers und ein Modell.",
                                       "Local/automatic needs the address of the local server and a model."))
    if key and not re.fullmatch(r"sk-ant-[A-Za-z0-9_\-]{20,300}", key):
        raise HTTPException(400, jc.tr("Das sieht nicht wie ein Anthropic-Schlüssel aus (sk-ant-…).", "That does not look like an Anthropic key (sk-ant-…)."))
    if not 64000 <= ctx <= 1048576:
        raise HTTPException(400, jc.tr("Hermes braucht mindestens 64k Kontext (64000 bis 1048576).", "Hermes needs at least 64k context (64000 to 1048576)."))
    who = adm.who(request)
    if key:
        _env_set("ANTHROPIC_API_KEY", key)
        adm.audit(who, "Setup: Anthropic key set")
    if mode != "local" and not adm.env_value("ANTHROPIC_API_KEY"):
        raise HTTPException(400, jc.tr("Für Claude fehlt der Anthropic-Schlüssel.", "Claude needs an Anthropic key."))
    path = adm.FILES["config"][0]
    old = adm.read_text(path)
    data = adm.load_config_rt()
    server = "Ollama"
    if url:
        # Schlüssel des lokalen Servers: neu gesetzt, gelöscht oder der gespeicherte bleibt (nie in Logs/Audit)
        cur = adm.to_plain(data)
        key_eff = "" if lkey_clear else (lkey or (adm.llm_key(cur) if hasattr(adm, "llm_key") else ""))
        if typ == "openai" or key_eff:
            det = await adm.llm_detect(typ, url, key_eff) if hasattr(adm, "llm_detect") else {}
            if det.get("ok"):
                server = det.get("server") or server
                if det.get("ctx"):
                    ctx = max(ctx, int(det["ctx"]))
            elif typ == "openai":
                server = "OpenAI-kompatibel"
        prov = (cur.get("providers") or {}).get(OLLAMA_PROVIDER) or {}
        adm.cfg_set(data, f"providers.{OLLAMA_PROVIDER}.api", f"{url}/v1")
        # Anzeigename: erkannter Server; bei Ollama bleibt ein eigener Name stehen (wie in der Verwaltung)
        if typ == "openai" or not prov.get("name"):
            adm.cfg_set(data, f"providers.{OLLAMA_PROVIDER}.name", server)
        adm.cfg_set(data, f"providers.{OLLAMA_PROVIDER}.models", {model: {"context_length": ctx}} if model else {})
        if key_eff:
            adm.cfg_set(data, f"providers.{OLLAMA_PROVIDER}.api_key", key_eff)
        else:
            ((data.get("providers") or {}).get(OLLAMA_PROVIDER) or {}).pop("api_key", None)
        adm.cfg_set(data, "model.provider", f"custom:{OLLAMA_PROVIDER}")
        adm.cfg_set(data, "model.base_url", f"{url}/v1")
        adm.cfg_set(data, "model.default", model)
        adm.cfg_set(data, "model.context_length", ctx)
        if typ == "ollama":
            adm.cfg_set(data, "model.ollama_num_ctx", ctx)
        else:   # bei openai verdeckt ollama_num_ctx sonst ein zu kleines Fenster am Server (Vertrag §1.3)
            (data.get("model") or {}).pop("ollama_num_ctx", None)
        saved = adm.load_brain_saved()
        saved["local"] = {"provider": f"custom:{OLLAMA_PROVIDER}", "base_url": f"{url}/v1", "default": model,
                          "type": typ, "server": server}
        adm.save_brain_saved(saved)
    adm.backup("config", old, "Setup: LLM")
    adm.atomic_write(path, adm.dump_rt(data))
    # Gehirn-Modus mit derselben Logik wie Admin-Seite und Handy-Schalter
    remote = d.get("remote_model") if d.get("remote_model") in adm.CLAUDE_MODELS else None
    ch = adm.build_brain_change(mode, remote, remote)
    adm.atomic_write(path, ch["text"])
    code, out = await adm.run_hermes("config", "check", timeout=90)
    if code != 0:
        with adm.rollback_time():
            adm.atomic_write(path, old)
        raise HTTPException(500, jc.tr("Hermes lehnt die Konfiguration ab, alte Einstellung wiederhergestellt: ", "Hermes rejected the configuration, previous settings restored: ") + out[-400:])
    saved = ch["saved"]
    if url and isinstance(saved.get("local"), dict):
        saved["local"].update(type=typ, server=server)   # Typ gehört NuOrb, nicht Hermes (Vertrag §1.3)
    adm.save_brain_saved(saved)
    adm.write_ui_fields(ch["ui"], "Setup: brain mode")
    adm.audit(who, f"Setup: {ch['desc']}")
    jc._write_json(SETUP_DONE, {"time": adm.now_iso(), "mode": mode})
    await restart_gateway()   # Schlüssel aus .env liest Hermes beim Start
    return {"ok": True, "desc": ch["desc"], "privacy": ch["privacy"]}


# ------------------------------------------------------------------ Gerät koppeln
def public_url(request: Request) -> str:
    """Adresse der Oberfläche, wie Geräte sie erreichen: NUORB_PUBLIC_URL, sonst Host aus dem Browser-Aufruf."""
    pub = jc.env("NUORB_PUBLIC_URL")
    if pub:
        return pub.rstrip("/")
    host = request.headers.get("host", "localhost").rsplit(":", 1)[0] if not request.headers.get("host", "").startswith("[") \
        else request.headers.get("host", "").rsplit("]:", 1)[0] + "]"
    scheme = "http" if jc.tls_mode() == "off" else "https"  # off ohne NUORB_PUBLIC_URL: nur zum lokalen Testen
    return f"{scheme}://{host}:{jc.env('NUORB_UI_PORT_PUBLIC', jc.env('UI_PORT', '8443'))}"


def qr_svg_data(text: str) -> str:
    import segno
    buf = io.BytesIO()
    segno.make(text, error="m").save(buf, kind="svg", scale=6, border=2, dark="#000", light="#fff")
    return "data:image/svg+xml;base64," + base64.b64encode(buf.getvalue()).decode()


def device_store_error(full: bool = False, exc: Exception | None = None) -> JSONResponse:
    """Geräteliste nicht verwendbar (503) bzw. voll (507): nie „keine Geräte“ oder „nicht gefunden“. Bei einer belegten
    Sperre, gesperrten Geräten oder einem gescheiterten Widerruf (B4) sagt der Text, was jetzt gilt."""
    nd = jc.nuorb_devices
    text = None
    if isinstance(exc, nd.RevokeFailed) and not exc.closed:
        text = jc.tr(f"NICHT WIDERRUFEN ({exc.why}): Das Gerät hat vielleicht noch Zugriff, und die Geräte ließen sich nicht "
                     f"sicher sperren. Sofort auf dem Server die Oberfläche stoppen (Containername bei Bedarf anpassen): "
                     f"{nd.STOP_COMMAND} Den Container erst neu starten, wenn der Widerruf gelungen ist.",
                     f"NOT REVOKED ({exc.why}): the device may still have access, and the devices could not be locked "
                     f"safely. Stop the interface on the server immediately (adjust the container name if needed): "
                     f"{nd.STOP_COMMAND} Do not restart the container until the device is revoked.")
    elif isinstance(exc, nd.RevokeFailed):
        text = jc.tr(f"Nicht sicher widerrufen ({exc.why}). Alle Geräte sind deshalb gesperrt, auch nach einem Neustart. "
                     f"Ursache beheben (zum Beispiel volle Platte), danach auf dem Server ausführen (Containername bei Bedarf "
                     f"anpassen): {nd.UNLOCK_COMMAND} Das widerruft alle Geräte, danach neu koppeln.",
                     f"Not safely revoked ({exc.why}). All devices are locked because of this, even after a restart. Fix "
                     f"the cause (for example a full disk), then run on the server (adjust the container name if needed): "
                     f"{nd.UNLOCK_COMMAND} This revokes all devices. Pair them again afterwards.")
    elif isinstance(exc, nd.StoreError) and exc.reason == "locked":
        text = jc.tr(f"Alle Geräte sind gesperrt, weil ein Widerruf gescheitert ist. Ursache beheben, danach auf dem Server "
                     f"ausführen (Containername bei Bedarf anpassen): {nd.UNLOCK_COMMAND} Das widerruft alle Geräte, "
                     f"danach neu koppeln.",
                     f"All devices are locked because revoking a device failed. Fix the cause, then run on the server "
                     f"(adjust the container name if needed): {nd.UNLOCK_COMMAND} This revokes all devices. Pair them "
                     f"again afterwards.")
    elif isinstance(exc, nd.StoreError) and exc.reason == "busy":
        text = jc.tr("Die Geräteliste ist gerade belegt, nichts sicher geändert. Bitte neu laden und den Stand prüfen.",
                     "The device list is busy, nothing was safely changed. Please reload and check.")
    if text:
        return JSONResponse({"detail": text, "code": "device_store_unavailable"}, status_code=503)
    if full:
        return JSONResponse({"detail": jc.tr("Kein Platz für weitere Kopplungen. Alte Widerrufe aufräumen: nuorb_devices.py prune.",
                                             "No room for more pairings. Remove old revocations: nuorb_devices.py prune."),
                             "code": "device_store_full"}, status_code=507)
    return JSONResponse({"detail": jc.tr(
        "Die Geräteliste (config/devices.json) ist nicht lesbar. Es wurde nichts entkoppelt, alle Geräte warten. Bitte aus "
        "einer Sicherung zurückholen und die Geräte prüfen, oder mit nuorb_devices.py reset neu beginnen.",
        "The device list (config/devices.json) cannot be read. Nothing was unpaired, all devices are on hold. Restore it from "
        "a backup and check the devices, or start over with nuorb_devices.py reset."),
        "code": "device_store_unavailable"}, status_code=503)


async def pairing_new(request: Request):
    try:   # sonst gäbe es einen Code, den niemand einlösen kann
        await jc.nuorb_devices.in_thread(jc.nuorb_devices.check_room, jc.DEVICES)
        code = await jc.nuorb_devices.in_thread(jc.new_pairing_code, adm.who(request))
    except jc.nuorb_devices.StoreError as exc:
        return device_store_error(exc=exc)
    except jc.nuorb_devices.StoreFull:
        return device_store_error(full=True)
    url = public_url(request)
    fp = jc.ca_fingerprint()
    q = {"v": "1", "url": url, "code": code["code"], "name": jc.server_name()}
    if fp:
        q["fp"] = fp
    uri = "nuorb://pair?" + urllib.parse.urlencode(q, quote_via=urllib.parse.quote)
    browser = f"{url}/pair?code={code['code']}"
    host = urllib.parse.urlparse(url).hostname or ""
    adm.audit(adm.who(request), "Pairing code created")
    return {**code, "url": url, "fingerprint": fp, "uri": uri, "browser_url": browser,
            "qr": qr_svg_data(uri), "qr_browser": qr_svg_data(browser),
            "host_in_cert": jc.tls_mode() != "selfsigned" or host in jc.cert_names(), "cert_names": jc.cert_names()}


async def pairing_devices(request: Request):
    try:
        devs = await jc.nuorb_devices.in_thread(jc.devices)
    except jc.nuorb_devices.StoreError as exc:
        return device_store_error(exc=exc)
    out = [{"id": k, **{x: v.get(x) for x in ("name", "platform", "created", "last_seen", "ip")},
            **jc.nuorb_devices.rotation_view(v),   # rotated_at, rotation_started: nur Zeiten
            "coding": v.get("coding") is True} for k, v in devs.items()]
    out.sort(key=lambda x: x.get("last_seen") or "", reverse=True)
    return {"devices": out, "pairing_required": jc.pairing_required(), "fingerprint": jc.ca_fingerprint(),
            "tls": jc.tls_mode()}


async def pairing_coding(request: Request):
    """Geräterecht „coding“ an/aus (Freigaben und Projekt-Aufgaben aus der App). Einschalten nur mit confirm: true."""
    d = await adm.body(request)
    did, on = str(d.get("id", "")), d.get("coding")
    if not isinstance(on, bool):
        raise HTTPException(400, jc.tr("coding muss true oder false sein.", "coding must be true or false."))
    if on and d.get("confirm") is not True:
        raise HTTPException(409, jc.tr("Bitte bestätigen (confirm).", "Please confirm (confirm)."))
    try:
        found = await jc.nuorb_devices.in_thread(jc.set_device_coding, did, on)
    except jc.nuorb_devices.StoreError as exc:
        return device_store_error(exc=exc)
    if not found:
        raise HTTPException(404, jc.tr("Gerät nicht gefunden.", "Device not found."))
    adm.audit(adm.who(request), f"Device {did}: coding {'on' if on else 'off'}")
    return {"ok": True, "id": did, "coding": on}


async def pairing_revoke(request: Request):
    d = await adm.body(request)
    did = str(d.get("id", ""))
    try:
        found = await jc.nuorb_devices.revoke_in_thread(jc.revoke_device, did)
    except jc.nuorb_devices.StoreError as exc:
        if isinstance(exc, jc.nuorb_devices.RevokeFailed):
            print(f"[nuorb-admin] {exc}", flush=True)
            with contextlib.suppress(OSError):   # bei voller Platte kann auch das Protokoll scheitern
                adm.audit(adm.who(request), f"Device unpairing FAILED: {did[:40]}, all devices locked: {exc.closed}")
        return device_store_error(exc=exc)
    if not found:
        raise HTTPException(404, jc.tr("Gerät nicht gefunden.", "Device not found."))
    adm.audit(adm.who(request), f"Device unpaired: {did}")
    return {"ok": True}


# ------------------------------------------------------------------ Name des Assistenten, Nutzername, Kennenlernen
NAME_RE = re.compile(r"[\w .'\-]{1,40}")
USER_MEM_PREFIX = ("Name des Nutzers:", "User's name:")


def _remember_user(name: str) -> None:
    path = adm.FILES["user"][0]
    old = adm.read_text(path)
    parts = [x for x in old.split(adm.MEM_SEP) if x.strip() and not x.strip().startswith(USER_MEM_PREFIX)]
    parts.append(f"{USER_MEM_PREFIX[0 if jc.lang() == 'de' else 1]} {name}")
    adm.backup("user", old, "User name remembered")
    adm.atomic_write(path, adm.MEM_SEP.join(p.strip() for p in parts) + "\n")


def assistant_state() -> dict:
    import personas
    return {"assistant_name": jc.assistant_name(), "brand": jc.brand(), "user_name": jc.user_name(),
            "onboarded": jc.onboarded(), "greeting": personas.GREETING[jc.lang()].replace("{brand}", jc.brand())}


def assistant_update(d: dict, who: str) -> dict:
    fields: dict[str, str | bool | None] = {}
    notes: list[str] = []
    for key in ("assistant_name", "user_name"):
        if key in d and d[key] is not None:
            v = re.sub(r"\s+", " ", str(d[key])).strip()
            if v and not NAME_RE.fullmatch(v):
                raise HTTPException(400, jc.tr("Name: 1-40 Zeichen, Buchstaben, Ziffern, Leerzeichen, . ' -", "Name: 1-40 characters, letters, digits, spaces, . ' -"))
            fields[key] = v or None   # leer = zurück auf Standard
            notes.append(f"{key}={v or '(default)'}")
    if "onboarded" in d:
        if not isinstance(d["onboarded"], bool):
            raise HTTPException(400, "onboarded must be true/false.")
        fields["onboarded"] = d["onboarded"]
        notes.append(f"onboarded={d['onboarded']}")
    if not fields:
        raise HTTPException(400, jc.tr("Nichts zu ändern.", "Nothing to change."))
    adm.write_ui_fields(fields, "Name/onboarding")
    if fields.get("user_name"):
        _remember_user(str(fields["user_name"]))
    adm.audit(who, "Assistant: " + ", ".join(notes))
    return {"ok": True, **assistant_state()}


async def internal_assistant(request: Request):
    if request.method == "GET":
        return assistant_state()
    d = await adm.body(request)
    src = re.sub(r"[^a-z0-9\-]", "", str(d.pop("source", "intern")))[:20] or "intern"
    return assistant_update(d, f"internal:{src}")


def memory_notes(limit: int = 4) -> list[str]:
    """Gedächtnis-Notizen für das Widget der Oberfläche (wie nuorb-ui _memory_notes, hier mit den Rechten des Panels)."""
    notes: list[str] = []
    for name in ("MEMORY.md", "USER.md"):
        p = adm.HERMES_HOME / "memories" / name   # ab v0.7.8 über den Hermes-Dateidienst
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for chunk in re.split(r"\n?§\n?|\n{2,}", text):
            s = re.sub(r"\s+", " ", chunk).strip(" -*#")
            if 8 <= len(s):
                notes.append(s[:140])
    return notes[-limit:][::-1]


async def internal_ui_context(request: Request):
    """Was die Oberfläche aus dem Bereich von Hermes braucht (ab v0.7.5 liest sie dort selbst nichts mehr):
    Anbieter des lokalen Gehirns aus config.yaml, ob Smart Home an ist, die nötigen Schlüssel aus .env und die
    Gedächtnis-Notizen. Nur mit dem vollen internen Token (Middleware des Panels: /internal/)."""
    try:
        cfg = await adm.config_plain()
    except Exception:   # Oberfläche behält dann ihren letzten Stand
        raise HTTPException(503, "config.yaml nicht lesbar") from None
    # Ab v0.7.8 nur der Anbieter des lokalen Gehirns (die Oberfläche fragt nur dessen Status ab) und genau seine Schlüssel,
    # nicht alle Anbieter und nicht der Anthropic-Schlüssel.
    want = jc.env("BRAIN_PROVIDER") or OLLAMA_PROVIDER
    provs = {k: v for k, v in (cfg.get("providers") or {}).items() if isinstance(v, dict) and k == want}
    keys = {"API_SERVER_KEY": adm.env_value("API_SERVER_KEY")}
    for p in provs.values():
        ke = p.get("key_env")
        if isinstance(ke, str) and re.fullmatch(r"[A-Z_][A-Z0-9_]{0,63}", ke.strip()):
            keys[ke.strip()] = adm.env_value(ke.strip())
    sh = (cfg.get("mcp_servers") or {}).get("smarthome")
    return {"config": {"providers": provs, "mcp_servers": {"smarthome": {"enabled": isinstance(sh, dict) and sh.get("enabled") is True}}},
            "env": keys, "notes": memory_notes()}


async def api_assistant(request: Request):
    if request.method == "GET":
        return assistant_state()
    return assistant_update(await adm.body(request), adm.who(request))


# ------------------------------------------------------------------ Werkzeuge von Hermes (S5/S6)
# Regeldatei im Datei-Editor (Vorschau, Sicherung, Rückgängig wie alle Änderungen), Entscheidungen bei den Protokollen
adm.FILES["policy"] = (jc.POLICY_RULES, "json")
adm.FILE_LABELS["policy"] = "Werkzeug-Regeln (rules.json)"
adm.LOG_SOURCES["policy"] = ("file", jc.POLICY_LOG, "Werkzeuge: Entscheidungen der Regeln")


def policy_overview(limit: int = 40) -> dict:
    """Wirksame Regeln für die Seite Werkzeuge und die letzten Entscheidungen (neueste zuerst)."""
    sys.path.insert(0, str(jc.APP))
    import nuorb_policy as pol
    rules, problem = pol.load_rules()
    log: list[dict] = []
    try:
        lines = jc.POLICY_LOG.read_text(encoding="utf-8").splitlines()[-limit:]
        for line in reversed(lines):
            try:
                log.append(json.loads(line))
            except ValueError:
                continue
    except OSError:
        pass
    defaults = [{"match": "(tools with an effect)", "level": "confirm_after_outside", "builtin": True},
                {"match": "*", "level": "allow", "builtin": True}]
    try:
        text = jc.POLICY_RULES.read_text(encoding="utf-8")
    except OSError:
        text = json.dumps(jc.POLICY_TEMPLATE, indent=2, ensure_ascii=False) + "\n"
    return {"rules": rules, "defaults": defaults, "problem": problem, "log": log, "text": text}


async def tools_rules(request: Request):
    """Neue rules.json prüfen und als Vorschau anlegen; Übernehmen über /api/change/{id}/apply (Sicherung, Rückgängig)."""
    sys.path.insert(0, str(jc.APP))
    import nuorb_policy as pol
    d = await adm.body(request)
    text = str(d.get("text") or "")
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise HTTPException(400, jc.tr(f"Kein gültiges JSON: {exc}", f"Not valid JSON: {exc}")) from None
    _, errors = pol.parse_rules(raw)
    if errors:
        raise HTTPException(400, "; ".join(errors))
    jc.ensure_policy_rules()
    return adm.make_preview("policy", text if text.endswith("\n") else text + "\n",
                            jc.tr("Werkzeug-Regeln ändern", "Change tool rules"),
                            jc.tr("Gilt ab dem nächsten Werkzeugaufruf, ohne Neustart.", "Applies from the next tool call, no restart."))


def guard_state() -> dict:
    """Guard-Marke von hermes_guard.py (/run/nuorb-guard/blocked): blockiert der Guard das Gateway, und warum.
    Die Datei liegt im Bereich von hermes, ihr Inhalt ist Text von hermes (nur anzeigen, gekürzt)."""
    raw = jc.read_untrusted_file(os.environ.get("NUORB_GUARD_MARK", "/run/nuorb-guard/blocked"), 8192)
    if not raw:
        return {"blocked": False, "reason": ""}
    return {"blocked": True, "reason": raw.decode("utf-8", "replace").strip()[:1000]}


async def tools_api(request: Request):
    """Enger Standard oder erweiterte Werkzeuge. Schreibt platform_toolsets und die Policy-Hooks, startet Hermes neu."""
    st = jc.tools_state()
    if request.method == "GET":
        return {**st, "toolsets": jc.TOOLSETS[st["mode"]], "brand": jc.brand(), "ui_lang": jc.ui_lang_setting(),
                "policy": policy_overview(), "guard": guard_state()}
    d = await adm.body(request)
    if set(d) - {"mode", "notice_seen"} or ("mode" in d and d["mode"] not in jc.TOOLSETS):
        raise HTTPException(400, jc.tr("Erlaubt: mode (narrow oder extended), notice_seen.", "Allowed: mode (narrow or extended), notice_seen."))
    new = {**st, "notice": False if d.get("notice_seen") else st["notice"]}
    restart = False
    if "mode" in d and d["mode"] != st["mode"]:
        new["mode"] = d["mode"]
        data = adm.load_config_rt()
        if jc.apply_tools_policy(data, new["mode"]):
            adm.atomic_write(adm.FILES["config"][0], adm.dump_rt(data))
            restart = True
        jc.allow_policy_hooks(adm.HERMES_HOME, write=adm.atomic_write, mode=new["mode"])   # über nuorb-hfs
        adm.audit(adm.who(request), f"Hermes tools: {st['mode']} -> {new['mode']}")
    jc._write_json(jc.TOOLS_FILE, {**new, "changed": jc.now_iso()})
    reset: dict[str, Any] | None = None
    if "mode" in d and new["mode"] == "narrow" and st["mode"] != "narrow" and HFS:
        # A1: Reste des erweiterten Laufs unter /opt/data in Quarantäne (als hermes über nuorb-hfs), danach beendet der
        # Dienst alle Prozesse von hermes (nohup/setsid-Reste); s6 startet Gateway (mit Guard) und Spracherkennung neu.
        try:
            r = await asyncio.to_thread(HFS.call, "narrow_reset", 60, kill_hermes=True)
            reset = {"notes": r.get("notes") or [], "killed": bool(r.get("kill"))}
            for n in reset["notes"]:
                adm.audit(adm.who(request), f"Narrow tools: {n}")
            restart = restart and not reset["killed"]   # das Gateway startet ohnehin neu
        except OSError as exc:
            reset = {"error": str(exc.strerror or exc)}
            adm.audit(adm.who(request), f"Narrow tools: reset via nuorb-hfs failed ({reset['error']}), "
                                        "restart the container")
    if restart:
        await restart_gateway()
    restarting = bool(reset and reset.get("killed"))   # kill(-1) beendet auch das Hauptprogramm: Containerneustart
    # ehrlich: "restarted" nur, wenn das Gateway wirklich neu gestartet wurde. Beim Containerneustart gilt "restarting";
    # den echten Zustand (läuft das Gateway, oder blockiert der Guard) zeigt das Panel nach der Wiederkehr (guard).
    out = {**new, "toolsets": jc.TOOLSETS[new["mode"]], "restarted": restart and not restarting, "reset": reset,
           "guard": guard_state()}
    if restarting:
        out["restarting"] = True
        out["notice_text"] = jc.tr("NuOrb startet neu, das dauert etwa 30 Sekunden.",
                                   "NuOrb is restarting, this takes about 30 seconds.")
    return out


# ------------------------------------------------------------------ Update-Prüfung (v0.7.3, Logik in update_check.py)
async def update_api(request: Request):
    """GET: Zustand (bei Bedarf Prüfung im Hintergrund). POST {"check": true}: sofort prüfen. POST {"auto": bool}."""
    if request.method == "GET":
        st = uc.state()
        if uc.due():
            asyncio.get_running_loop().create_task(uc.fetch())
        return st
    d = await adm.body(request)
    if set(d) - {"check", "auto", "update"} or ("auto" in d and not isinstance(d["auto"], bool)):
        raise HTTPException(400, jc.tr("Erlaubt: check, auto (true/false), update.", "Allowed: check, auto (true/false), update."))
    if "update" in d:
        try:
            st = uc.request_update(str(d["update"]))
        except PermissionError:
            raise HTTPException(409, jc.tr("Keine Update-Hilfe installiert. Bitte den angezeigten Befehl ausführen.",
                                           "No update helper installed. Please run the command shown.")) from None
        except ValueError:
            raise HTTPException(400, jc.tr("Nur die gefundene neuere Version kann installiert werden.",
                                           "Only the newer version that was found can be installed.")) from None
        except RuntimeError:
            raise HTTPException(429, jc.tr("Ein Update läuft schon oder wurde gerade angefordert (höchstens alle 10 Minuten).",
                                           "An update is running or was just requested (at most every 10 minutes).")) from None
        adm.audit(adm.who(request), f"Update to {d['update']} requested")
        return st
    if "auto" in d:
        uc.set_auto(d["auto"])
        adm.audit(adm.who(request), f"Automatic update check {'on' if d['auto'] else 'off'}")
    if d.get("check"):
        if not uc.enabled():
            raise HTTPException(403, jc.tr("Update-Prüfung ist mit NUORB_UPDATE_CHECK=0 abgeschaltet.",
                                           "The update check is switched off with NUORB_UPDATE_CHECK=0."))
        await uc.fetch()
    return uc.state()


# ------------------------------------------------------------------ Seiten und Zusatz-Skript
# Bis v0.7.4 eigene Seiten, seit v0.7.5 Bereiche im Admin-Panel: alte Adressen (Lesezeichen, Doku) leiten dorthin um.
OLD_PAGES = {"einrichtung.html": "einrichtung", "koppeln.html": "koppeln", "wetter.html": "wetter",
             "werkzeuge.html": "werkzeuge", "ueber.html": "ueber"}
PARTS = set(OLD_PAGES.values()) | {"projekte", "coding", "ki-zugaenge", "orb-panel"}   # Fragmente unter parts/ (PK6: projekte, Coding-Bereich: coding, LLM-Proxy: ki-zugaenge, Orb: orb-panel; ohne alte Einzelseite)


async def docker_page(request: Request):
    name = request.path_params["name"]
    if name in OLD_PAGES:
        return RedirectResponse("/#" + OLD_PAGES[name], status_code=308)
    if not re.fullmatch(r"[a-z\-]+\.(js|css)", name) or not (PAGES / name).is_file():
        raise HTTPException(404)
    return FileResponse(PAGES / name, headers={"Cache-Control": "no-cache"})


async def docker_part(request: Request):
    """Inhalt eines Bereichs (Fragment ohne Kopf), eingesetzt von admin-extra.js. Nur nach Anmeldung."""
    if adm.session_of(request) is None:
        raise HTTPException(401)
    name = request.path_params["name"]
    if name not in PARTS or not (PAGES / "parts" / f"{name}.html").is_file():
        raise HTTPException(404)
    return FileResponse(PAGES / "parts" / f"{name}.html", media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-cache"})


async def index_plus(request: Request):
    html = (adm.STATIC / "index.html").read_text(encoding="utf-8")
    html = html.replace("</body>", '<script src="/static/docker/admin-extra.js"></script>\n</body>', 1)
    return Response(html, media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-cache"})


_ORIG_CHANGE_APPLY = route_hooks.original_endpoint(app, "/api/change/{pid}/apply", "POST")


def _hermes_reader(p: str) -> bytes:
    """Datei für den Freigabe-Hash lesen: unter /opt/data über den Hermes-Dateidienst (das Panel darf dort nicht)."""
    home = str(adm.HERMES_HOME)
    if HFS and (p == home or p.startswith(home.rstrip("/") + "/")):
        import nuorb_hfs  # noqa: PLC0415
        return nuorb_hfs.HPath(p).read_bytes()
    return Path(p).read_bytes()


async def change_apply(pid: str, request: Request):
    """Wie das Original (Vorschau übernehmen). Dazu (A1-Folge): stdio-MCP-Server, die der Admin mit dieser Änderung von
    config.yaml anlegt oder ändert (Seite MCP oder Expertenmodus), kommen in die Freigabeliste für den engen Modus.
    Unverändert übernommene Einträge (die hermes vorher eingetragen haben kann) werden nicht freigegeben."""
    p = adm.PENDING.get(pid)
    neu = {}
    if p and p.get("key") == "config" and isinstance(p.get("new"), str):
        try:
            old_cfg = adm.to_plain(adm.load_yaml(adm.read_text(adm.file_path("config")[0])) or {})
            new_cfg = adm.to_plain(adm.load_yaml(p["new"]) or {})
            neu = jc.changed_stdio_servers(old_cfg, new_cfg)
        except Exception as exc:   # noqa: BLE001 (Freigabe ist Zusatz, die Änderung selbst geht vor)
            print(f"[nuorb-admin] MCP approval not computed: {exc.__class__.__name__}", flush=True)
    res = await _ORIG_CHANGE_APPLY(pid, request)
    if neu:
        try:
            names = await asyncio.to_thread(jc.approve_mcp, neu, _hermes_reader)
            if names:
                adm.audit(adm.who(request), f"MCP servers approved for narrow tools: {', '.join(names)}")
                res = {**res, "mcp_approved": names}
        except OSError as exc:
            adm.audit(adm.who(request), f"MCP approval not written ({exc.__class__.__name__})")
    return res


_ORIG_MCP_GET = route_hooks.original_endpoint(app, "/api/mcp", "GET")


async def mcp_get_plus(request: Request):
    """Liste der MCP-Server mit Freigabe je stdio-Server (mcp-allow.json): im engen Modus läuft nur, was NuOrb gehört
    oder freigegeben ist, alles andere schaltet der Guard beim nächsten Start ab. Nur lesend (jc.mcp_allowed)."""
    res = await _ORIG_MCP_GET()
    try:
        cfg = (await adm.config_plain()).get("mcp_servers") or {}
    except Exception:   # noqa: BLE001 (Anzeige: dann ohne Freigabestatus)
        cfg = {}
    own = jc.nuorb_mcp_specs()
    for it in res.get("items", []):
        e = cfg.get(it["name"])
        if not isinstance(e, dict) or not e.get("command"):
            it["approval"] = None   # url-Server starten lokal nichts
        elif it["name"] in own:
            it["approval"] = "own"
        else:
            it["approval"] = "approved" if jc.mcp_allowed(it["name"], e, check_files=False) else "not_approved"
    res["mode"] = jc.effective_mode()
    return res


# ------------------------------------------------------------------ Projekte (PK6, Coding-Projektverwaltung)
# Nur neue Routen unter /api/projects/*. Anmeldung und CSRF (Kopf X-NuOrb, Origin) prüft die Middleware des Panels wie
# bei allen /api-Routen. Die Logik (Feldprüfung, confirm: true für remove/rebind, zweistufiger Remote-Workspace mit
# confirm_fingerprint) steht in nuorb_projects.api(), hier nur Aufruf, Fehlerabbildung und Audit.
import nuorb_projects  # noqa: E402

PROJECT_OPS = ("rename", "update", "archive", "remove", "rebind")
_projects_reg: nuorb_projects.Registry | None = None


def projects_registry() -> nuorb_projects.Registry:
    global _projects_reg
    if _projects_reg is None:
        _projects_reg = nuorb_projects.Registry(jc.J)
    return _projects_reg


async def _projects_call(request: Request, op: str, ref: str | None = None) -> dict:
    body = await adm.body(request) if request.method == "POST" else {}
    try:
        res = await asyncio.to_thread(nuorb_projects.api, projects_registry(), op, body, ref)
    except nuorb_projects.RegistryError as exc:
        print(f"[nuorb-admin] Projektregister gesperrt: {exc}", flush=True)
        raise HTTPException(409, jc.tr("Projektregister gesperrt (Datei unsicher oder beschädigt, nichts geändert): ",
                                       "Project register locked (file unsafe or damaged, nothing changed): ")
                            + str(exc)[:300]) from None
    except (nuorb_projects.ProjectError, nuorb_projects.UnsafeWorkspace) as exc:
        msg = str(exc) if isinstance(exc, nuorb_projects.ProjectError) else \
            f"{exc.strerror or exc}: {exc.filename or ''}".strip()
        raise HTTPException(400, msg[:300]) from None
    except OSError as exc:
        print(f"[nuorb-admin] Projekte: {op} fehlgeschlagen ({exc.__class__.__name__}: {exc})", flush=True)
        raise HTTPException(500, jc.tr("Projekte: Dateifehler.", "Projects: file error.")) from None
    if op not in ("overview", "get", "remote_preview"):
        what = ref or (body.get("name") if isinstance(body.get("name"), str) else "")
        adm.audit(adm.who(request), f"Project {op}: {str(what)[:80]}")
    return res


async def projects_overview(request: Request):
    return await _projects_call(request, "overview")


async def projects_create(request: Request):
    return await _projects_call(request, "create")


async def projects_remote_preview(request: Request):
    return await _projects_call(request, "remote_preview")


async def projects_remote_add(request: Request):
    return await _projects_call(request, "remote_add")


async def projects_remote_remove(request: Request):
    return await _projects_call(request, "remote_remove", request.path_params["rid"])


async def projects_get(request: Request):
    return await _projects_call(request, "get", request.path_params["pid"])


async def projects_op(request: Request):
    op = request.path_params["op"]
    if op not in PROJECT_OPS:
        raise HTTPException(404)
    return await _projects_call(request, op, request.path_params["pid"])


PROJECT_ROUTES = [   # Reihenfolge: feste Pfade vor {pid}
    APIRoute("/api/projects", projects_overview, methods=["GET"]),
    APIRoute("/api/projects/create", projects_create, methods=["POST"]),
    APIRoute("/api/projects/remotes/preview", projects_remote_preview, methods=["POST"]),
    APIRoute("/api/projects/remotes/add", projects_remote_add, methods=["POST"]),
    APIRoute("/api/projects/remotes/{rid}/remove", projects_remote_remove, methods=["POST"]),
    APIRoute("/api/projects/{pid}", projects_get, methods=["GET"]),
    APIRoute("/api/projects/{pid}/{op}", projects_op, methods=["POST"]),
]


# ------------------------------------------------------------------ Code-Ansicht (M20-03, M20-05, rein lesend)
# /api/code/* nur im Panel, keine Route für Geräte. Regeln und Grenzen stehen in nuorb_code_view.py.
import nuorb_code_view  # noqa: E402

PARTS.add("coding-code")
CODE_ROUTES = nuorb_code_view.routes(
    adm, projects_registry,
    lambda tid, limit: tasks_api.service(adm, project_get=lambda pid: projects_registry().get(pid),
                                         project_list=lambda: projects_registry().list(include_archived=False)
                                         ).detail_raw(tid, limit), jc.tr)   # Original nur hier: je Klick und mit Audit


# ------------------------------------------------------------------ KI-Zugänge (LLM-Proxy, nuorb-llmproxy)
# Nur neue Routen unter /api/llm-clients. Panel und Proxy laufen als nuorb und teilen sich den Zustand
# /opt/nuorb-state/nuorb/llmproxy (clients.json mit Token-Hashes, usage.jsonl, routes.json mit dem Routing je
# Rolle samt Fallback, Preisen und Parallelgrenzen, targets.json mit den bestätigten Zieladressen). Logik in nuorb_llmproxy.panel_api.
import nuorb_llmproxy  # noqa: E402


def _prov_confirmed() -> dict | None:
    """Review 3b X2: Das Panel stuft Ziele mit denselben bestätigten Adressen ein wie der Proxy. Nicht lesbar: None,
    dann gilt jedes Ziel als Cloud."""
    try:
        return nuorb_llmproxy.load_targets(nuorb_llmproxy.STATE)
    except (nuorb_llmproxy.ProxyError, OSError):
        return None


adm.prov_confirmed = _prov_confirmed
_REVOKE_POOL = concurrent.futures.ThreadPoolExecutor(4, "llm-revoke")


async def _llm_clients_call(request: Request, op: str, ref: str | None = None,
                            targets: dict | None = None) -> dict | JSONResponse:
    body = await adm.body(request) if request.method == "POST" else {}
    if op == "target_confirm" and "check" not in body:   # Review 3c Y3: nur bestätigen, was die Seite gezeigt hat
        raise HTTPException(400, jc.tr("Bitte die Seite neu laden und die Zieladresse prüfen.",
                                       "Please reload the page and check the target address."))
    try:
        if op in ("revoke", "gate_open"):      # B3: eigene Threads mit Frist, nie im gemeinsamen Pool hinter anderem warten.
            # Ein angenommener Widerruf läuft auch nach einem Abbruch der Anfrage zu Ende (Review C4), auch wartend.
            res = await jc.nuorb_devices.run_to_completion(
                _REVOKE_POOL, nuorb_llmproxy.panel_api, op, body, ref, None, targets)
        else:
            res = await asyncio.to_thread(nuorb_llmproxy.panel_api, op, body, ref, None, targets)
    except nuorb_llmproxy.Unsafe as exc:       # B3: sagt, was jetzt gilt. Das Protokoll kann bei voller Platte auch scheitern
        print(f"[nuorb-admin] KI-Zugänge: {op} nicht sicher ausgeführt: {exc.en}", flush=True)
        with contextlib.suppress(OSError):
            adm.audit(adm.who(request), f"LLM proxy {op} FAILED" + (f": {ref}" if ref else ""))
        return JSONResponse({"detail": jc.tr(exc.de, exc.en)}, status_code=503)
    except nuorb_llmproxy.NeedsCloud as exc:   # die Seite fragt ausdrücklich nach und sendet dann confirm_cloud: true
        return JSONResponse({"detail": str(exc)[:300], "confirm_cloud": True}, status_code=409)
    except nuorb_llmproxy.NeedsLoosen as exc:  # der Dialog nennt genau diese Lockerungen, erst dann wird gespeichert
        return JSONResponse({"detail": str(exc)[:300], "loosens": exc.loosens}, status_code=409)
    except nuorb_llmproxy.Conflict as exc:     # inzwischen geändert oder gerade gesperrt: nichts geschrieben (Y1)
        raise HTTPException(409, str(exc)[:300]) from None
    except nuorb_llmproxy.PanelError as exc:
        raise HTTPException(400, str(exc)[:300]) from None
    except nuorb_llmproxy.ProxyError as exc:
        print(f"[nuorb-admin] KI-Zugänge: {exc.msg}", flush=True)
        raise HTTPException(409, jc.tr("Zugangsdaten des Proxys gesperrt (Datei unsicher oder beschädigt): ",
                                       "Proxy access data locked (file unsafe or damaged): ") + exc.msg[:200]) from None
    except OSError as exc:
        print(f"[nuorb-admin] KI-Zugänge: {op} fehlgeschlagen ({exc.__class__.__name__}: {exc})", flush=True)
        raise HTTPException(500, jc.tr("KI-Zugänge: Dateifehler.", "AI access: file error.")) from None
    if op == "create":
        adm.audit(adm.who(request), f"LLM client created: {res['id']} ({str(body.get('name'))[:40]}, "
                                    f"cloud={body.get('allow_cloud') is True}, sensitive={body.get('sensitive') is True}, "
                                    f"handoff={bool(res.get('handoff'))})")
    elif op == "revoke":
        adm.audit(adm.who(request), f"LLM client revoked: {ref}")
    elif op == "gate_open":
        adm.audit(adm.who(request), f"LLM proxy sending allowed again, revoked: {', '.join(res['revoked']) or '-'}")
    elif op == "routing_set":
        adm.audit(adm.who(request), f"LLM proxy routing saved: roles={','.join(sorted(res['routes']['roles']))}, "
                                    f"cloud={','.join(res['cloud_roles']) or '-'}, "
                                    f"loosened: {', '.join(res['loosened']) or '-'}")
    elif op == "lock_repair":
        adm.audit(adm.who(request), f"LLM proxy lock file repaired: {res['mode']} -> 0600")
    elif op == "role_flags":
        done = ", ".join(f"{r}.{k}={v}" for r, c in sorted(res["changes"].items()) for k, v in sorted(c.items()))
        adm.audit(adm.who(request), f"LLM proxy roles changed: {done} (loosened: {', '.join(res['loosened']) or '-'})")
    elif op == "target_confirm":
        adm.audit(adm.who(request), f"LLM proxy target confirmed: {res['target']} {res['url']} (cloud={res['cloud']}, "
                                    f"listener uids={res['owner']}, peer uids={res['peer']}, key bound)")
    elif op == "target_remove":
        adm.audit(adm.who(request), f"LLM proxy target confirmation removed: {res['removed']}")
    elif op == "targets_reset":
        adm.audit(adm.who(request), f"LLM proxy target confirmations reset, kept as: {', '.join(res['moved'])}")
    return res


async def llm_clients_get(request: Request):
    return await _llm_clients_call(request, "overview")


async def llm_clients_create(request: Request):
    return await _llm_clients_call(request, "create")


async def llm_clients_revoke(request: Request):
    return await _llm_clients_call(request, "revoke", request.path_params["cid"])


async def llm_routing_get(request: Request):
    return await _llm_clients_call(request, "routing")


async def llm_routing_set(request: Request):
    """Routing je Rolle (M13-01) speichern. Ziele gegen die im Panel eingerichteten Anbieter geprüft; Cloud für
    eine Rolle nur mit confirm_cloud: true. Wirkt sofort (der Proxy liest routes.json bei jeder Anfrage)."""
    tg = await asyncio.to_thread(adm.prov_targets)
    return await _llm_clients_call(request, "routing_set", targets=tg)


async def llm_roles_set(request: Request):
    """Nur die geänderten Schalter je Rolle (Review 3c Y5), siehe nuorb_llmproxy._panel_role_flags."""
    return await _llm_clients_call(request, "role_flags")


async def llm_lock_repair(request: Request):
    """Rechte der Sperrdatei korrigieren (Review 3d Z8), immer an derselben Datei."""
    return await _llm_clients_call(request, "lock_repair")


async def llm_gate_open(request: Request):
    """Alle Zugänge widerrufen und die Sendesperre aufheben (Review B3), nur mit confirm: true."""
    return await _llm_clients_call(request, "gate_open")


async def llm_targets_get(request: Request):
    """Zieladressen des LLM-Proxys (Review W1): eingestellte und bestätigte Adresse je Ziel."""
    tg = await asyncio.to_thread(adm.prov_targets)
    return await _llm_clients_call(request, "targets", targets=tg)


async def llm_targets_set(request: Request):
    """Eine Zieladresse bestätigen: {target, url, confirm: true, confirm_cloud?}. url muss die eingestellte sein."""
    tg = await asyncio.to_thread(adm.prov_targets)
    return await _llm_clients_call(request, "target_confirm", targets=tg)


async def llm_targets_reset(request: Request):
    """Nur bei beschädigter targets.json oder fingerprint.key: beiseitelegen, danach neu bestätigen."""
    return await _llm_clients_call(request, "targets_reset")


async def llm_targets_remove(request: Request):
    return await _llm_clients_call(request, "target_remove", request.path_params["tid"])


# Review 3d Z9: Wege mit Dateizugriff bei Hermes nicht in der Schleife (siehe offload in server.py). Anmeldung,
# Healthcheck und alles, was Rechte entzieht, bleiben draußen.
setup_get, internal_ui_context, mcp_get_plus = map(adm.offload("read"), (setup_get, internal_ui_context, mcp_get_plus))
setup_ollama_probe, llm_routing_set, llm_targets_get, llm_targets_set = map(
    adm.offload("slow"), (setup_ollama_probe, llm_routing_set, llm_targets_get, llm_targets_set))
setup_apply, setup_language, internal_assistant, api_assistant, tools_api, tools_rules, change_apply = map(
    adm.offload("write", timeout=150),
    (setup_apply, setup_language, internal_assistant, api_assistant, tools_api, tools_rules, change_apply))


LLM_CLIENT_ROUTES = [
    APIRoute("/api/llm-clients", llm_clients_get, methods=["GET"]),
    APIRoute("/api/llm-clients/create", llm_clients_create, methods=["POST"]),
    APIRoute("/api/llm-clients/routing", llm_routing_get, methods=["GET"]),
    APIRoute("/api/llm-clients/routing", llm_routing_set, methods=["POST"]),
    APIRoute("/api/llm-clients/lock-repair", llm_lock_repair, methods=["POST"]),
    APIRoute("/api/llm-clients/gate-open", llm_gate_open, methods=["POST"]),
    APIRoute("/api/llm-clients/roles", llm_roles_set, methods=["POST"]),
    APIRoute("/api/llm-clients/targets", llm_targets_get, methods=["GET"]),
    APIRoute("/api/llm-clients/targets", llm_targets_set, methods=["POST"]),
    APIRoute("/api/llm-clients/targets/reset", llm_targets_reset, methods=["POST"]),
    APIRoute("/api/llm-clients/targets/{tid}/remove", llm_targets_remove, methods=["POST"]),
    APIRoute("/api/llm-clients/{cid}/revoke", llm_clients_revoke, methods=["POST"]),
]


NEW = [
    *PROJECT_ROUTES,
    *CODE_ROUTES,
    *LLM_CLIENT_ROUTES,
    APIRoute("/api/mcp", mcp_get_plus, methods=["GET"]),
    APIRoute("/api/change/{pid}/apply", change_apply, methods=["POST"]),
    APIRoute("/api/auth/state", auth_state, methods=["GET"]),
    APIRoute("/api/services/{name}/restart", service_restart, methods=["POST"]),
    APIRoute("/api/tts-test", tts_test, methods=["POST"]),
    APIRoute("/api/setup", setup_get, methods=["GET"]),
    APIRoute("/internal/assistant", internal_assistant, methods=["GET", "POST"]),
    APIRoute("/internal/ui-context", internal_ui_context, methods=["GET"]),
    APIRoute("/api/assistant", api_assistant, methods=["GET", "POST"]),
    APIRoute("/api/setup/ollama", setup_ollama_probe, methods=["POST"]),
    APIRoute("/api/setup/apply", setup_apply, methods=["POST"]),
    APIRoute("/api/setup/language", setup_language, methods=["POST"]),
    APIRoute("/api/setup/models", setup_models, methods=["GET"]),
    APIRoute("/api/about", about_get, methods=["GET"]),
    APIRoute("/api/pairing/new", pairing_new, methods=["POST"]),
    APIRoute("/api/pairing/devices", pairing_devices, methods=["GET"]),
    APIRoute("/api/pairing/revoke", pairing_revoke, methods=["POST"]),
    APIRoute("/api/pairing/coding", pairing_coding, methods=["POST"]),
    *weather_admin.routes(),
    *panel_chat.install(adm, jc),   # M21: /api/orb/*
    *tasks_api.routes(adm, start_runner=__name__ == "__main__", project_get=lambda pid: projects_registry().get(pid),
                      project_list=lambda: projects_registry().list(include_archived=False)),   # PK5: /api/tasks, /internal/tasks
    APIRoute("/api/update", update_api, methods=["GET", "POST"]),
    APIRoute("/api/tools", tools_api, methods=["GET", "POST"]),
    APIRoute("/api/tools/rules", tools_rules, methods=["POST"]),
    APIRoute("/static/docker/parts/{name}.html", docker_part, methods=["GET"]),
    APIRoute("/static/docker/{name}", docker_page, methods=["GET"]),
    APIRoute("/", index_plus, methods=["GET"]),
]
for _r in route_hooks.extend_routes(app, NEW):  # vor die Originale, verdeckte Originale raus
    print(f"[nuorb-admin] Route ersetzt: {_r}", flush=True)


if __name__ == "__main__":
    import uvicorn
    jc.ensure_certs()
    adm.CTL_DIR.mkdir(parents=True, exist_ok=True)
    adm.load_sessions()
    adm.ensure_setup_code()
    if not adm.auth_configured():
        try:
            code = adm.SETUP_FILE.read_text().strip()
            print(f"[nuorb-admin] ===== setup code / Einrichtungscode: {code} =====", flush=True)
        except OSError:
            pass
    adm.ensure_internal_token()
    async def lang_app(scope, receive, send):
        """Sprache der Anfrage (Kopf X-UI-Lang) für jc.tr(); jede Anfrage läuft in eigenem Task."""
        if scope["type"] == "http":
            h = dict(scope.get("headers") or []).get(b"x-ui-lang", b"").decode("latin-1")[:2].lower()
            jc.REQ_LANG.set(h if h in ("de", "en") else None)
        await app(scope, receive, send)

    uvicorn.run(lang_app, host=jc.env("ADMIN_HOST", "0.0.0.0"), port=int(jc.env("ADMIN_PORT", "8444")),
                log_level="warning", server_header=False, **jc.proxy_kwargs(), **jc.ssl_kwargs())
