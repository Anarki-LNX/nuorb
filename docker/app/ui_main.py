#!/usr/bin/env python3
"""NuOrb-Server (Docker): Start der Web-Oberfläche (NuOrb-Oberfläche) mit Kopplung.

Lädt nuorb-ui/server.py unverändert als Modul und ergänzt nur:
  * Kopplung: GET /api/info, POST /api/pair, POST /api/unpair, Seite /pair, Token-Rotation (POST /api/device/rotate
    und /api/device/rotate/confirm, nur vom Gerät ausgelöst, siehe nuorb_devices.py)
  * Eindeutige Antworten (Feld "code"): 401 device_revoked nur bei einem Widerruf, 503 device_store_unavailable, wenn die
    Geräteliste nicht verwendbar ist. "detail" bleibt bei 401 immer pairing_required (ältere Apps vergleichen das);
  * Pflicht-Token für alle übrigen /api/*-Aufrufe (Bearer-Header oder Cookie nuorb_device);
    Aufrufe aus dem Container selbst (Loopback, z. B. NuOrb-Admin) brauchen keinen.
  * Generisch: keine Haus-/Geräte-Weiche zu Claude, solange die Plugins aus sind (sonst gingen Sätze trotz
    „Lokal“ an die Cloud), Status mit Sprache und Servername.
"""
from __future__ import annotations

import asyncio
import os

# Keine Telemetrie (vor dem ersten Import von onnxruntime über Piper): onnxruntime 1.32 schickt sonst
# Nutzungsdaten an Microsoft. Gilt auch, wenn jemand den Prozess ohne nuorb-env/Image-ENV startet.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

import ipaddress
import re
import sys
import time
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.routing import APIRoute

sys.path.insert(0, "/opt/nuorb/ui")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import nuorb_common as jc  # noqa: E402
import nuorb_devices as nd  # noqa: E402

# Deskriptor des NuOrb-Bereichs (run-Skript, v0.7.5) nicht an Kindprozesse weitergeben
if jc.J.as_posix().startswith("/proc/self/fd/"):
    os.set_inheritable(int(jc.J.name), False)
import route_hooks  # noqa: E402
import server as ui  # noqa: E402  (nuorb-ui/server.py)
import ui_tasks  # noqa: E402  (PK5: /api/tasks nur als Weiterleitung an das Panel)

app = ui.app
COOKIE = "nuorb_device"
# Neue Namen der NuOrb-App ab 1.3.3; die alten bleiben gültig (Play-Version 1.3.2 kennt nur sie)
COOKIES = (COOKIE,)
PAGES = jc.APP / "pages"

# Generisch: Haus-, Geräte- und Cloud-Weiche sind über Feature-Flags der NuOrb-Oberfläche aus (nuorb-env:
# NUORB_FEATURE_ZUHAUSE=0, NUORB_FEATURE_GERAET=0, NUORB_FEATURE_CLOUD_WEICHE=0) – im Modus „Lokal“ geht nichts an Claude.

# Persona als Vorlage: {assistant_name}, {brand}, {user_name}; vor dem Kennenlernen mit Begrüßungsregel
import personas  # noqa: E402

_orig_persona = ui.cur_persona


def _persona() -> str:
    return personas.render(_orig_persona(), jc.lang(), jc.assistant_name(), jc.brand(), jc.user_name(), jc.onboarded())


ui.cur_persona = _persona

if jc.tls_mode() != "selfsigned":
    # Eigenes Zertifikat passt nicht auf 127.0.0.1: interne Aufrufe UI -> Admin im Container ohne CA-Prüfung
    import httpx

    async def _admin_intern(method: str, path: str, payload: dict | None = None):
        try:
            token = ui.ADMIN_TOKEN_FILE.read_text().strip()
        except OSError:
            return 503, {"detail": "Admin-Schnittstelle noch nicht bereit."}
        try:
            # trust_env=False: das interne Token geht nie über einen Proxy-Server aus der Umgebung (Review Welle 3 W4)
            async with httpx.AsyncClient(verify=False, trust_env=False, timeout=httpx.Timeout(60, connect=3)) as c:
                r = await c.request(method, ui.ADMIN_URL + path, json=payload, headers={"X-NuOrb-Internal": token})
            try:
                data = r.json()
            except ValueError:
                data = {"detail": r.text[:300]}
            return r.status_code, data if isinstance(data, dict) else {"data": data}
        except (httpx.HTTPError, OSError) as exc:
            return 503, {"detail": f"Admin nicht erreichbar ({exc.__class__.__name__})."}
    ui._admin = _admin_intern

# ------------------------------------------------------------------ Bereich von Hermes nur über das Admin-Panel
# Ab v0.7.5 liest die Oberfläche config.yaml, .env und das Gedächtnis von Hermes nicht mehr selbst (sie läuft ohne
# Fähigkeiten, und Hermes hält /opt/data auf 0700). Das Panel liefert die nötigen Teile über /internal/ui-context.
# Höchstens alle 5 s abgefragt, vor jeder Anfrage an die Oberfläche. Ist das Panel kurz nicht erreichbar, gilt der letzte Stand.
_ctx: dict = {"t": 0.0, "config": {}, "env": {}, "notes": []}
_ctx_lock = asyncio.Lock()


async def _ctx_refresh(force: bool = False) -> None:
    if not force and time.monotonic() - _ctx["t"] < 5:
        return
    async with _ctx_lock:
        if not force and time.monotonic() - _ctx["t"] < 5:
            return
        code, data = await ui._admin("GET", "/internal/ui-context")
        _ctx["t"] = time.monotonic()
        if code == 200 and isinstance(data.get("config"), dict):
            _ctx.update(config=data["config"], env=data.get("env") or {}, notes=data.get("notes") or [])


@ui.app.middleware("http")
async def _ctx_middleware(request, call_next):
    try:
        await _ctx_refresh()
    except Exception as exc:   # nie eine Anfrage daran scheitern lassen
        print(f"ui-context: {exc.__class__.__name__}", flush=True)
    return await call_next(request)


def _ctx_env(name: str) -> str:
    return os.environ.get(name, "") or str(_ctx["env"].get(name) or "")


ui.hermes_cfg = lambda: _ctx["config"]
ui.hermes_env = _ctx_env
ui.hermes_key = lambda: _ctx_env("API_SERVER_KEY")
ui._memory_notes = lambda limit=4: list(_ctx["notes"])[:limit]

# ------------------------------------------------------------------ Hilfen
_fails: dict[str, list[float]] = {}


def _ip(request: Request) -> str:
    return request.client.host if request.client else "?"


def _limited(ip: str) -> bool:
    now = time.time()
    arr = [t for t in _fails.get(ip, []) if now - t < 900]
    _fails[ip] = arr
    return len(arr) >= 5


def _token(request: Request) -> str:
    h = request.headers.get("authorization", "")
    if h.lower().startswith("bearer "):
        return h[7:].strip()
    return next((request.cookies[c] for c in COOKIES if request.cookies.get(c)), "")


ROTATE, CONFIRM = "/api/device/rotate", "/api/device/rotate/confirm"
_store_log = [0.0]


def _store_error(exc: nd.StoreError) -> Any:
    if time.time() - _store_log[0] > 60:   # höchstens eine Zeile pro Minute
        _store_log[0] = time.time()
        print(f"[pair] {exc}, all devices get 503 (see nuorb_devices.py status)", flush=True)
    return ui.DeviceError("device_store_unavailable")


AUTH_CODES = {"revoked": "device_revoked", "expired": "rotation_confirm_required"}


def _device(request: Request) -> str | None:
    """Geräte-ID der Anfrage oder None (kein oder unbekanntes Token). ui.DeviceError bei einem widerrufenen Token,
    einem alten Token nach Ablauf der Übergangszeit und wenn die Geräteliste nicht verwendbar ist. Ein neues,
    unbestätigtes Token gilt nur zum Bestätigen."""
    try:
        a = jc.device_auth(_token(request), _ip(request))
    except nd.StoreError as exc:
        raise _store_error(exc) from None
    if a.state in AUTH_CODES:
        raise ui.DeviceError(AUTH_CODES[a.state], 401)
    if a.state == "ok" or a.state == "pending" and request.url.path == CONFIRM:
        return a.device
    return None


async def _adevice(request: Request) -> str | None:
    """_device in einem eigenen Thread mit Frist (Bündel B4): Es kann auf die Sperre der Geräteliste warten."""
    return await ui.aside(_device, request)


def _internal(request: Request) -> bool:
    """Server-zu-Server im Container (NuOrb-Admin): nur Loopback UND gemeinsames internes Token.
    Loopback allein reicht nicht – ein Reverse-Proxy auf demselben Host sähe sonst aus wie „intern“."""
    given = request.headers.get("x-nuorb-internal", "")
    if not given or not jc.is_loopback(_ip(request)):
        return False
    try:
        tok = ui.ADMIN_TOKEN_FILE.read_text().strip()
    except OSError:
        return False
    import hmac
    return bool(tok) and hmac.compare_digest(given.strip(), tok)


# NuOrb-Oberfläche prüft die Kopplung inzwischen auch selbst (lan_only -> device_for_request). Interne Aufrufe des Admin-Panels
# (Loopback + internes Token) zählen dort als gekoppelt, sonst sieht die Übersicht die Oberfläche als „aus“.
# Maßgeblich ist nur _device (Bearer und Cookie), nie daneben noch die eigene Prüfung der Oberfläche.
def _device_for_request(request: Request):
    if _internal(request):
        return {"id": "internal", "name": "admin", "platform": "internal"}
    did = _device(request)
    return {"id": did} if did else None


ui.device_for_request = _device_for_request


def _session_owner(request: Request) -> str:
    """Besitzer von Sitzungen und Läufen (Review B1b). „panel“ nur mit dem internen Token über Loopback, also nie für
    ein Gerät. Wer im Panel fragt, prüfen dort zusätzlich die Belege (panel_chat.py)."""
    if _internal(request):
        return "panel"
    try:
        did = _device(request)
    except ui.DeviceError as exc:
        return "anon" if exc.status == 401 else "unknown"
    return f"device:{did}" if did else "anon"


ui.session_owner = _session_owner


def _set_cookie(resp: Response, token: str) -> None:
    for c in COOKIES:
        resp.set_cookie(c, token, max_age=10 * 365 * 86400, httponly=True, secure=True,
                        samesite="strict", path="/")


STORE_TEXT = ("NuOrb cannot read its device list. Nothing was unpaired. Please check the server (config/devices.json).\n"
              "NuOrb kann die Geräteliste nicht lesen. Es wurde nichts entkoppelt. Bitte den Server prüfen "
              "(config/devices.json).\n")
NETS = jc.allowed_nets()
PUBLIC_API = {"/api/info", "/api/pair"}
# Für die Kopplungsseite nötig (ohne Inhalt über den Nutzer)
PUBLIC_PAGES = {"/pair", "/pair.js", "/nuorb-ca.crt", "/tokens.css", "/icon.svg", "/favicon.ico"}


# Nur für gekoppelte Geräte, auch ohne Kopplungspflicht. Schickt ein Client dort ein Token, bekommt er auch dann die
# eindeutige Antwort (sonst nur 403 device_required, siehe ui_tasks.dev).
DEVICE_API = ("/api/tasks", "/api/projects", "/api/device/")
STREAM_CHECK_S = 1.0


async def _still_paired(request: Request) -> bool:
    try:
        return await _adevice(request) is not None
    except ui.DeviceError:
        return False


@app.middleware("http")
async def pairing_guard(request: Request, call_next):
    path = request.url.path
    request.state.device_stream_done = True   # offene Ströme beendet diese Hülle (unten), nicht noch einmal lan_only
    try:
        ip = ipaddress.ip_address(_ip(request).split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        lan = any(ip in n for n in NETS)
    except ValueError:
        lan = False
    if not lan:
        return JSONResponse({"error": "only reachable from the home network/VPN", "detail": "home_network_only"}, status_code=403)
    if _internal(request):
        return await call_next(request)
    device_api = path.startswith(DEVICE_API) and bool(_token(request))
    authed = False
    if jc.pairing_required() or device_api:
        try:
            authed = await _adevice(request) is not None
        except ui.DeviceError as exc:
            # /api/info, /api/pair und die Kopplungsseite bleiben erreichbar (Prüfung des Containers, Anzeige im Browser)
            public = path in PUBLIC_API or path in PUBLIC_PAGES or path.startswith("/fonts/")
            if not public and exc.status == 503 and path in ("/", "/index.html"):
                return Response(STORE_TEXT, status_code=503, media_type="text/plain; charset=utf-8",
                                headers={"Cache-Control": "no-store"})
            if not public and (exc.status == 503 or path.startswith("/api/")):
                return exc.response()
            # widerrufen: Seiten wie bisher (Kopplungsseite bzw. 401 pairing_required), nur /api/* nennt den Grund
    if jc.pairing_required():
        if path.startswith("/api/") and path not in PUBLIC_API and not authed:
            return JSONResponse({"detail": "pairing_required"}, status_code=401)
        if not authed and not path.startswith("/api/") and path not in PUBLIC_PAGES \
                and not path.startswith("/fonts/"):
            # Hauptdokument und alle übrigen Dateien nur gekoppelt; 401 erkennt die App, der Browser sieht die Kopplungsseite
            if path in ("/", "/index.html"):
                return FileResponse(PAGES / "pair.html", status_code=401, headers={"Cache-Control": "no-store"})
            return JSONResponse({"detail": "pairing_required"}, status_code=401)
    resp = await call_next(request)
    if device_api and resp.status_code == 403:
        # ui_tasks.dev und das Panel (tasks_api) melden auch Lesefehler und einen Widerruf während der Anfrage als 403
        try:
            await _adevice(request)
        except ui.DeviceError as exc:
            return exc.response()
    if authed and resp.headers.get("content-type", "").startswith("text/event-stream"):
        resp.body_iterator = ui.device_stream(resp.body_iterator, lambda: _still_paired(request), STREAM_CHECK_S)
    return resp


# ------------------------------------------------------------------ neue Endpunkte (vor dem Static-Mount einhängen)
async def info(request: Request):
    try:
        paired: dict = {"paired": await _adevice(request) is not None}
    except ui.DeviceError as exc:   # unlesbare Liste: null = unbekannt. Die Route bleibt erreichbar (healthcheck)
        paired = {"paired": False} if exc.status == 401 else {"paired": None, "device_error": exc.code}
    return {"product": jc.PRODUCT, "api": jc.API_VERSION, "name": jc.server_name(), "lang": jc.lang(),
            "assistant_name": jc.assistant_name(), "brand": jc.brand(),
            "ui_lang": jc.env("UI_LANG", "auto").lower() or "auto", "pairing_required": jc.pairing_required(), "build": ui.build_id(),
            **paired, "device_features": ["device_codes", "token_rotation"]}


async def pair(request: Request):
    ip = _ip(request)
    if _limited(ip):
        return JSONResponse({"detail": "too_many_attempts"}, status_code=429)
    try:
        body = await request.json()
    except ValueError:
        body = {}
    proof = body.get("proof_sha256") if isinstance(body, dict) else None   # optional: Nachweis für die Rotation
    if proof is not None and (not isinstance(proof, str) or not nd.HEX64.fullmatch(proof)):
        return JSONResponse({"detail": "invalid_proof", "code": "invalid_proof"}, status_code=400)
    try:   # vor dem Einlösen: der Code soll nicht verloren gehen
        await nd.in_thread(nd.check_room, jc.DEVICES)
    except nd.StoreError as exc:
        return _store_error(exc).response()
    except nd.StoreFull:
        return ui.DeviceError("device_store_full", 507).response()
    try:
        ok = isinstance(body, dict) and await nd.in_thread(jc.redeem_pairing_code, str(body.get("code", "")))
    except nd.StoreError as exc:
        return _store_error(exc).response()
    if not ok:
        _fails.setdefault(ip, []).append(time.time())
        print(f"[pair] wrong or expired code from {ip}", flush=True)
        return JSONResponse({"detail": "invalid_or_expired_code"}, status_code=403)
    name = re.sub(r"[\x00-\x1f<>]", "", str(body.get("device") or "Device"))[:60]
    platform = re.sub(r"[^a-z0-9_-]", "", str(body.get("platform") or "web").lower())[:20]
    try:
        did, token = await nd.in_thread(jc.add_device, name, platform, ip, proof)
    except nd.StoreError as exc:
        return _store_error(exc).response()
    except nd.StoreFull:
        return ui.DeviceError("device_store_full", 507).response()
    print(f"[pair] device paired: {did} {name!r} ({platform}) from {ip}", flush=True)
    resp = JSONResponse({"token": token, "device_id": did, "name": jc.server_name(), "api": jc.API_VERSION,
                         "lang": jc.lang()})
    if body.get("cookie") is True:  # Browser-Kopplung über /pair
        _set_cookie(resp, token)
    return resp


async def unpair(request: Request):
    """„ok“ nur, wenn das Gerät danach wirklich nicht mehr gekoppelt ist (Bündel B10): nach dem Widerruf, mit unbekanntem
    oder schon widerrufenem Token. Ein altes Token nach der Übergangszeit und ein neues, unbestätigtes gehören zu einem
    Gerät, das gekoppelt bleibt: 401 rotation_confirm_required."""
    try:
        a = await nd.in_thread(nd.check, jc.DEVICES, _token(request))
        if a.state in ("pending", "expired"):
            return ui.DeviceError("rotation_confirm_required", 401).response()
        if a.state == "ok" and a.device:
            await nd.revoke_in_thread(jc.revoke_device, a.device)
    except nd.StoreError as exc:   # nie „abgemeldet“ melden, wenn das Token noch gelten könnte
        if isinstance(exc, nd.RevokeFailed):
            print(f"[pair] {exc}", flush=True)
        return _store_error(exc).response()
    resp = JSONResponse({"ok": True})
    for c in COOKIES:
        resp.delete_cookie(c, path="/")
    return resp


# Fehlversuche je Schritt, Gerät und Adresse (nur im RAM, Grenze und Zeitraum fest). Alle drei zusammen, damit jemand
# mit einem gestohlenen Token die Rotation des echten Geräts nicht von einer anderen Adresse aus sperren kann und
# abgelehnte Starts nie die Bestätigung sperren.
_rot_fails: dict[tuple, list[float]] = {}
ROT_FAILS, ROT_WINDOW, ROT_KEYS = 5, 900, 1000
AUDIT_LOG = Path(jc.env("ADMIN_DATA", str(jc.J / "admin"))) / "audit.log"   # Protokoll des Panels (gleicher Benutzer)


def _rot_locked(key: tuple, failed: bool = False) -> bool:
    now = time.time()
    for k in [k for k, v in _rot_fails.items() if now - v[-1] >= ROT_WINDOW]:
        del _rot_fails[k]
    arr = [t for t in _rot_fails.get(key, []) if now - t < ROT_WINDOW]
    if not arr and len(_rot_fails) >= ROT_KEYS:
        return True
    if failed:
        _rot_fails[key] = [*arr, now]
    return len(arr) >= ROT_FAILS


def _rotation_audit(did: str, what: str) -> None:
    print(f"[pair] {what}: {did}", flush=True)
    try:
        nd.audit_line(AUDIT_LOG, did, what)
    except OSError as exc:   # die Zeit steht auch in der Geräteliste (rotated.at)
        print(f"[pair] audit.log not written ({exc.__class__.__name__})", flush=True)


async def rotate(request: Request):
    """Start (ROTATE, altes Token) und Bestätigung (CONFIRM, neues Token). Nur mit Bearer, nie mit dem Cookie: Skripte
    einer Seite kommen an das HttpOnly-Cookie nicht heran und können so keine Rotation auslösen."""
    confirm = request.url.path == CONFIRM
    if not request.headers.get("authorization", "").lower().startswith("bearer "):
        return JSONResponse({"detail": "bearer_required", "code": "bearer_required"}, status_code=403)
    token, ip = _token(request), _ip(request)
    key = (confirm, "", ip)
    try:
        did = await _adevice(request)
        key = (confirm, did or "", ip)
        if _rot_locked(key):
            raise nd.RotationError(429, "rotation_locked", retry_after=ROT_WINDOW)
        if did is None:
            raise nd.RotationError(401, "unknown")
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or set(body) - ({"request_id"} if confirm else
                                                      {"request_id", "new_token", "next_proof_sha256", "proof"}):
            raise nd.RotationError(400, "rotation_invalid")
        if confirm:
            out = await nd.in_thread(nd.rotation_confirm, jc.DEVICES, token, body.get("request_id"))
        else:
            out = await nd.in_thread(nd.rotation_start, jc.DEVICES, token, body.get("request_id"), body.get("new_token"),
                                    body.get("next_proof_sha256"), body.get("proof"))
    except nd.StoreError as exc:
        return _store_error(exc).response()
    except ui.DeviceError as exc:
        return exc.response()
    except nd.StoreFull:
        return ui.DeviceError("device_store_full", 507).response()
    except nd.RotationError as exc:
        _rot_locked(key, failed=exc.status in (400, 401, 403, 409))
        if exc.status == 401:
            if exc.code in AUTH_CODES:   # während der Anfrage widerrufen oder abgelaufen
                return ui.DeviceError(AUTH_CODES[exc.code], 401).response()
            return JSONResponse({"detail": "pairing_required"}, status_code=401)
        hdr = {"Retry-After": str(exc.extra["retry_after"])} if "retry_after" in exc.extra else {}
        return JSONResponse({"detail": exc.code, "code": exc.code, **exc.extra}, status_code=exc.status, headers=hdr)
    if not out["replayed"]:
        _rotation_audit(out["device_id"], "Device token rotated" if confirm else "Device token rotation started")
    return JSONResponse(out)


async def pair_page(request: Request):
    return FileResponse(PAGES / "pair.html", headers={"Cache-Control": "no-store"})


async def pair_asset(request: Request):
    return FileResponse(PAGES / "pair.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})


_orig_status = route_hooks.original_endpoint(app, "/api/status")


# Gehirn-Prüfung (Ollama oder OpenAI-kompatibel) macht die NuOrb-Oberfläche selbst aus config.yaml (brain_probe).


async def status_plus(request: Request):
    data = dict(await _orig_status())
    data.setdefault("lang", jc.lang())
    data.update(assistant_name=jc.assistant_name(), user_name=jc.user_name() or None, onboarded=jc.onboarded(),
                greeting=personas.GREETING[jc.lang()].replace("{brand}", jc.brand()))
    data.setdefault("server_name", jc.server_name())
    return data


_orig_index = route_hooks.original_endpoint(app, "/")


async def index_plus(request: Request):
    resp = await _orig_index()
    html = resp.body.decode("utf-8")
    if jc.lang() == "en":
        html = html.replace('<html lang="de"', '<html lang="en"', 1)
    return Response(html, media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-cache, no-store"})


SETUP_DONE = jc.CONF / "setup-done.json"
WAKE_DIR = jc.J / "wakeword"
# Dateinamen wie in der NuOrb-App (WakeModelle.kt), die App prüft sie per SHA-256
WAKE_FILES = {"frei_melspectrogram.tflite", "frei_embedding_model.tflite", "hey_nuorb_de.tflite", "hey_nuorb_en.tflite"}
NO_BRAIN = {"de": "{brand} hat noch kein Gehirn. Bitte im Admin-Panel unter „Einrichtung“ Ollama oder einen Claude-Schlüssel eintragen.",
            "en": "{brand} has no brain yet. Please set up Ollama or a Claude key under “Setup” in the admin panel."}


async def wakeword(request: Request):
    """openWakeWord-Dateien für die App, nur wenn der Betreiber sie unter /opt/nuorb-state/nuorb/wakeword/ abgelegt hat (bis v0.7.7 /opt/data/nuorb/wakeword/, wird übernommen)."""
    name = request.path_params["name"]
    p = WAKE_DIR / name
    if name not in WAKE_FILES or not p.is_file():
        return JSONResponse({"detail": "not_found"}, status_code=404)
    return FileResponse(p, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})


_orig_ask = route_hooks.original_endpoint(app, "/api/ask", "POST")


async def ask_guard(request: Request):
    if not SETUP_DONE.exists() and ui.cur_mode() == "live":
        return JSONResponse({"detail": NO_BRAIN[jc.lang()].replace("{brand}", jc.brand()), "code": "no_brain"}, status_code=503)
    return await _orig_ask(request)


async def assistant(request: Request):
    """Name/Kennenlernen für Oberfläche und App. Schreiben läuft über das Admin-Panel (Sicherung, Audit)."""
    if request.method == "GET":
        return {"assistant_name": jc.assistant_name(), "brand": jc.brand(), "user_name": jc.user_name() or None,
                "onboarded": jc.onboarded(), "greeting": personas.GREETING[jc.lang()].replace("{brand}", jc.brand())}
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or set(body) - {"assistant_name", "user_name", "onboarded"}:
        return JSONResponse({"detail": "Erlaubt: assistant_name, user_name, onboarded"}, status_code=400)
    code, data = await ui._admin("POST", "/internal/assistant", {**body, "source": "ui"})
    ui._status_cache["t"] = 0
    return JSONResponse(data, status_code=code)


async def ca_alias(request: Request):
    """/nuorb-ca.crt: Heim-CA für die NuOrb-App und Browser (nur mit eigenem Zertifikat, NUORB_TLS=selfsigned)."""
    p = jc.CERTS / "nuorb-ca.crt"
    if jc.tls_mode() != "selfsigned" or not p.is_file():
        raise HTTPException(404)
    return FileResponse(p, media_type="application/x-x509-ca-cert", filename="nuorb-ca.crt")


NEW = [
    APIRoute("/nuorb-ca.crt", ca_alias, methods=["GET"]),
    APIRoute("/api/assistant", assistant, methods=["GET", "POST"]),
    APIRoute("/api/ask", ask_guard, methods=["POST"]),
    APIRoute("/api/wakeword/{name}", wakeword, methods=["GET"]),
    *ui_tasks.install(ui, jc, _adevice),   # PK5: Aufgaben über /internal/tasks des Panels, Gerät aus Bearer/Cookie
    APIRoute("/api/info", info, methods=["GET"]),
    APIRoute("/api/pair", pair, methods=["POST"]),
    APIRoute("/api/unpair", unpair, methods=["POST"]),
    APIRoute(ROTATE, rotate, methods=["POST"]),
    APIRoute(CONFIRM, rotate, methods=["POST"]),
    APIRoute("/api/status", status_plus, methods=["GET"]),
    APIRoute("/pair", pair_page, methods=["GET"]),
    APIRoute("/pair.js", pair_asset, methods=["GET"]),
    APIRoute("/", index_plus, methods=["GET"]),
]
for _r in route_hooks.extend_routes(app, NEW):  # vor die Originale und den Static-Mount, verdeckte Originale raus
    print(f"[nuorb-ui] Route ersetzt: {_r}", flush=True)


def mdns_start() -> None:
    """mDNS-Ankündigung _nuorb._tcp (nur sinnvoll mit network_mode: host; im Bridge-Netz kommt Multicast nicht ins LAN)."""
    if jc.env("NUORB_MDNS", "0") != "1":
        return
    try:
        import socket
        from zeroconf import ServiceInfo, Zeroconf
        port = int(jc.env("NUORB_UI_PORT_PUBLIC", jc.env("UI_PORT", "8443")))
        name = jc.server_name()
        zc = Zeroconf()
        props = {"v": "1", "api": str(jc.API_VERSION), "name": name, "fp": jc.ca_fingerprint()}
        for typ in ("_nuorb._tcp",):
            info = ServiceInfo(f"{typ}.local.", f"{name}.{typ}.local.", port=port, properties=props,
                               server=f"{socket.gethostname()}.local.")
            zc.register_service(info, allow_name_change=True)
            print(f"[mdns] {typ} announced: {name} port {port}", flush=True)
    except Exception as exc:
        print(f"[mdns] announcement failed: {exc}", flush=True)


if __name__ == "__main__":
    import uvicorn
    jc.ensure_certs()
    mdns_start()
    uvicorn.run(app, host=jc.env("UI_HOST", "0.0.0.0"), port=int(jc.env("UI_PORT", "8443")), log_level="info",
                server_header=False, **jc.proxy_kwargs(), **jc.ssl_kwargs())
