#!/usr/bin/env python3
"""NuOrb-Server (Docker): Aufgaben-API der Oberfläche und der App, nur Weiterleitung an das Admin-Panel (PK5).

Die Oberfläche arbeitet nie selbst Runs ab und hält keinen Aufgabenspeicher. Jeder Aufruf geht an /internal/tasks des
Panels: Loopback, volles internes Token (ADMIN_TOKEN_FILE aus nuorb-env) und Kopf X-NuOrb-Device mit der ID des
gekoppelten Geräts, das die Anfrage stellt. Ohne gekoppeltes Gerät (auch bei internen Aufrufen des Panels an die
Oberfläche) gibt es nichts. Das Panel prüft das Gerät noch einmal gegen devices.json und hält es als Quelle fest.

  GET  /api/tasks?project=…               Liste
  POST /api/tasks                         anlegen {title, prompt, project?, budget?, idempotency_key?}
  GET  /api/tasks/{id}?limit=…            Details mit Ereignissen
  POST /api/tasks/{id}/cancel|pause|resume|approval
       approval: {decision: once|deny, request_id, execution_generation?, idempotency_key?}
       (ältere Namen choice/key nimmt das Panel weiter an; die Körper gehen unverändert durch)
       steer: {text, idempotency_key?} · answer: {answer, idempotency_key?} · fork: {title, prompt, from_seq?,
       idempotency_key?} · archive/unarchive: {idempotency_key?}
  GET  /api/tasks?archived=0|1|all       Archiv (Standard 0: ausgeblendet)
       answer braucht request_id der gezeigten Rückfrage · continue: {prompt, title?, budget?, acknowledge_unknown?}
  GET  /api/tasks/feed?cursor=&limit=&wait=&titles=   Ereignisstrom (nuorb_task_feed)
  GET  /api/tasks/{id}/report            Abschlussbericht · GET /api/tasks/{id}/preview  Vorschau der offenen Freigabe
  GET  /api/tasks/{id}/sessions          Hermes-Sitzungen der Aufgabe
Quarantäne gibt es hier nicht (nur im Admin-Panel). CSRF für schreibende Aufrufe prüft die Middleware der Oberfläche.
"""
from __future__ import annotations

import inspect
import json
import re
from pathlib import Path
from typing import Any, Callable

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

TASK_ID = re.compile(r"t_[0-9a-f]{16}")
PROJECT_ID = re.compile(r"p_[0-9a-f]{16}")
DEVICE_ID = re.compile(r"d_[0-9a-f]{6,32}")
ACTIONS = ("cancel", "pause", "resume", "approval", "steer", "answer", "fork", "continue", "archive", "unarchive")
MAX_BODY = 64 << 10
# cursor nur grob: einen unpassenden Zeiger beantwortet das Panel mit reset, nicht mit einem Fehler
FEED_PARAMS = {"cursor": re.compile(r"[0-9A-Za-z._-]{1,80}"), "limit": re.compile(r"\d{1,3}"),
               "wait": re.compile(r"\d{1,2}"), "titles": re.compile(r"[01]")}


def check_admin_url(url: str, *, allow_plain: bool = False) -> str:
    """Review P6: Das interne Token geht nur an das Panel im selben Container, also nur an 127.0.0.1 oder ::1 mit Port,
    ohne Pfad, Nutzerteil oder Abfrage. http nur, wenn das Panel selbst ohne TLS läuft (NUORB_TLS=off)."""
    from urllib.parse import urlsplit
    u = urlsplit(str(url).rstrip("/"))
    try:
        port = u.port
    except ValueError:
        port = None
    if u.scheme not in (("https", "http") if allow_plain else ("https",)) or u.hostname not in ("127.0.0.1", "::1") \
            or not port or u.username or u.password or u.path or u.query or u.fragment:
        raise ValueError(f"Admin-Ziel muss {'http(s)' if allow_plain else 'https'}://127.0.0.1:<port> oder [::1] sein")
    return str(url).rstrip("/")


def _first_pem(text: str) -> str:
    m = re.search(r"-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\s]+?-----END CERTIFICATE-----", text)
    if not m:
        raise ValueError("kein Zertifikat in der Datei")
    return m.group(0) + "\n"


def tls_context(mode: str, ca_file: Path | str | None = None, cert_file: Path | str | None = None):
    """TLS zum Panel je nach NUORB_TLS:
      selfsigned: gegen die Heim-CA, Hostname-Prüfung an (das Serverzertifikat enthält 127.0.0.1).
      custom:     das eigene Zertifikat passt nicht auf 127.0.0.1. Statt die Prüfung abzuschalten (bis M20) wird genau
                  das Blatt-Zertifikat des Panels gepinnt (erstes Zertifikat aus NUORB_TLS_CERT als einziger Anker,
                  VERIFY_X509_PARTIAL_CHAIN, ohne Hostname). Ein anderer Dienst auf dem Port (z. B. wenn das Panel
                  gerade nicht läuft) bekommt das Token damit nicht, auch nicht mit einem anderen gültigen Zertifikat.
      off:        das Panel spricht selbst kein TLS (ein Proxy davor macht es). Dann nur http auf Loopback: ohne TLS gibt
                  es nichts zu prüfen, Schutz ist allein, dass das Ziel im Container liegt (Rest-Risiko: ein anderer
                  Prozess im Container auf dem Port, solange das Panel nicht läuft)."""
    import ssl
    if mode == "off":
        return None
    if mode == "custom":
        if cert_file is None:
            raise ValueError("NUORB_TLS=custom ohne Zertifikat")
        ctx = ssl.create_default_context(cadata=_first_pem(Path(cert_file).read_text(encoding="ascii", errors="replace")))
        ctx.check_hostname = False
        ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        ctx.verify_mode = ssl.CERT_REQUIRED
        return ctx
    return ssl.create_default_context(cafile=str(ca_file))


class Forwarder:
    def __init__(self, admin_url: str, token_file: Path | str, *, verify: Any = True,
                 transport: httpx.AsyncBaseTransport | None = None, timeout: float = 30.0,
                 allow_plain: bool = False, disabled: str | None = None):
        # Ziel immer prüfen (auch mit Test-Transport): das Token verlässt nie den Container
        self.admin_url = admin_url.rstrip("/") if disabled else check_admin_url(admin_url, allow_plain=allow_plain)
        self.token_file = Path(token_file)
        self.verify, self.transport, self.timeout, self.disabled = verify, transport, timeout, disabled

    async def call(self, method: str, path: str, device: str, *, params: dict | None = None,
                   body: dict | None = None) -> tuple[int, dict]:
        if self.disabled:
            return 503, {"detail": self.disabled, "code": "forward_not_secure"}
        try:
            token = self.token_file.read_text().strip()
        except OSError:
            return 503, {"detail": "Admin-Schnittstelle noch nicht bereit.", "code": "admin_not_ready"}
        if not token:
            return 503, {"detail": "Admin-Schnittstelle noch nicht bereit.", "code": "admin_not_ready"}
        headers = {"X-NuOrb-Internal": token, "X-NuOrb-Device": device}
        try:
            # trust_env=False: nie über HTTP_PROXY und Verwandte, sonst sähe der Proxy-Server das Token (W4)
            async with httpx.AsyncClient(verify=self.verify, transport=self.transport, trust_env=False,
                                         timeout=httpx.Timeout(self.timeout, connect=3)) as c:
                r = await c.request(method, self.admin_url + path, params=params, json=body, headers=headers)
        except (httpx.HTTPError, OSError) as exc:
            # Keine Verbindung: sicher nichts gesendet, gefahrlos wiederholbar. Danach (Zeitüberschreitung, Abbruch) kann
            # ein schreibender Befehl angekommen sein; Lesen ändert nie etwas.
            if method == "GET" or isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
                return 503, {"detail": f"Admin nicht erreichbar ({exc.__class__.__name__}).", "code": "admin_unreachable"}
            return 504, {"detail": f"Keine Antwort vom Admin, Ausgang unklar ({exc.__class__.__name__}). Nur mit "
                                   "demselben Schlüssel wiederholen.", "code": "admin_outcome_unknown"}
        try:
            data = r.json()
        except ValueError:
            data = {"detail": r.text[:300]}
        return r.status_code, data if isinstance(data, dict) else {"data": data}


def _err(status: int, detail: str, code: str) -> JSONResponse:
    return JSONResponse({"detail": detail, "code": code}, status_code=status)


async def _body(request: Request) -> dict | None:
    raw = await request.body()
    if len(raw) > MAX_BODY:
        return None
    try:
        d = json.loads(raw or b"{}")
    except ValueError:
        return None
    return d if isinstance(d, dict) else None


def routes(fwd: Forwarder, device_of: Callable[[Request], str | None]) -> list[APIRoute]:
    """device_of: Geräte-ID der Anfrage (Bearer oder Cookie) oder None."""

    async def dev(request: Request) -> str | JSONResponse:
        """Geräte-ID oder die fertige Fehlerantwort: 503, wenn die Prüfung selbst scheitert (später erneut versuchen,
        nicht neu koppeln), 403 ohne gekoppeltes Gerät. In beiden Fällen wird das Panel nicht gefragt."""
        try:
            did = device_of(request)
            if inspect.isawaitable(did):   # im Image in einem eigenen Thread mit Frist (Bündel B4)
                did = await did
        except Exception as exc:   # noqa: BLE001
            if type(exc).__name__ == "DeviceError":   # ui.DeviceError: 401 device_revoked …, 503 device_store_unavailable
                return exc.response()                 # type: ignore[attr-defined]
            print(f"[nuorb-ui] Geräteprüfung fehlgeschlagen: {exc.__class__.__name__}", flush=True)
            return _err(503, "Geräteprüfung gerade nicht möglich.", "device_check_failed")
        if isinstance(did, str) and DEVICE_ID.fullmatch(did):
            return did
        return _err(403, "Nur für gekoppelte Geräte.", "device_required")

    async def out(coro) -> JSONResponse:
        code, data = await coro
        return JSONResponse(data, status_code=code, headers={"Cache-Control": "no-store"})

    async def tasks_list(request: Request):
        did = await dev(request)
        if not isinstance(did, str):
            return did
        params = {}
        p = request.query_params.get("project")
        if p:
            if not PROJECT_ID.fullmatch(p):
                return _err(400, "ungültige Projekt-ID", "bad_request")
            params["project"] = p
        a = request.query_params.get("archived")
        if a:
            if a not in ("0", "1", "all"):
                return _err(400, "archived: 0, 1 oder all", "bad_request")
            params["archived"] = a
        return await out(fwd.call("GET", "/internal/tasks", did, params=params))

    async def tasks_feed(request: Request):
        """Ereignisstrom des Geräts. Nur geprüfte Felder gehen weiter; gewartet wird im Panel (höchstens 20 s, kürzer
        als die Frist dieser Weiterleitung) und ohne Thread, die Plätze begrenzt das Panel je Gerät."""
        did = await dev(request)
        if not isinstance(did, str):
            return did
        params = {}
        for name, pattern in FEED_PARAMS.items():
            v = request.query_params.get(name)
            if v:
                if not pattern.fullmatch(v):
                    return _err(400, f"{name} ungültig", "bad_request")
                params[name] = v
        return await out(fwd.call("GET", "/internal/tasks/feed", did, params=params))

    def task_get(part: str):
        """Nur lesende Unterseite einer Aufgabe (part fest vorgegeben, nie aus der Anfrage)."""
        async def get(tid: str, request: Request):
            did = await dev(request)
            if not isinstance(did, str):
                return did
            if not TASK_ID.fullmatch(tid):
                return _err(404, "Aufgabe unbekannt.", "task_not_found")
            return await out(fwd.call("GET", f"/internal/tasks/{tid}/{part}", did))
        return get

    async def projects_list(request: Request):
        """Projekte für die App (nur lesend): nur mit Geräterecht „coding“, sonst leere Liste (entscheidet das Panel)."""
        did = await dev(request)
        if not isinstance(did, str):
            return did
        return await out(fwd.call("GET", "/internal/projects", did))

    async def tasks_create(request: Request):
        did = await dev(request)
        if not isinstance(did, str):
            return did
        body = await _body(request)
        if body is None:
            return _err(400, "Ungültige Anfrage.", "bad_request")
        return await out(fwd.call("POST", "/internal/tasks", did, body=body))

    async def task_detail(tid: str, request: Request):
        did = await dev(request)
        if not isinstance(did, str):
            return did
        if not TASK_ID.fullmatch(tid):
            return _err(404, "Aufgabe unbekannt.", "task_not_found")
        params = {}
        lim = request.query_params.get("limit")
        if lim:
            if not lim.isdigit() or not 1 <= int(lim) <= 2000:
                return _err(400, "limit: 1 bis 2000", "bad_request")
            params["limit"] = lim
        return await out(fwd.call("GET", f"/internal/tasks/{tid}", did, params=params))

    async def task_action(tid: str, action: str, request: Request):
        did = await dev(request)
        if not isinstance(did, str):
            return did
        if not TASK_ID.fullmatch(tid) or action not in ACTIONS:
            return _err(404, "Unbekannt.", "not_found")
        body = await _body(request)
        if body is None:
            return _err(400, "Ungültige Anfrage.", "bad_request")
        return await out(fwd.call("POST", f"/internal/tasks/{tid}/{action}", did, body=body))

    return [
        APIRoute("/api/tasks", tasks_list, methods=["GET"]),
        APIRoute("/api/projects", projects_list, methods=["GET"]),
        APIRoute("/api/tasks", tasks_create, methods=["POST"]),
        APIRoute("/api/tasks/feed", tasks_feed, methods=["GET"]),   # vor {tid}
        APIRoute("/api/tasks/{tid}", task_detail, methods=["GET"]),
        APIRoute("/api/tasks/{tid}/sessions", task_get("sessions"), methods=["GET"]),
        APIRoute("/api/tasks/{tid}/report", task_get("report"), methods=["GET"]),
        APIRoute("/api/tasks/{tid}/preview", task_get("preview"), methods=["GET"]),
        APIRoute("/api/tasks/{tid}/{action}", task_action, methods=["POST"]),
    ]


def install(ui, jc, device_of: Callable[[Request], str | None]) -> list[APIRoute]:
    """Für ui_main.NEW: Ziel nur Loopback (check_admin_url), TLS je NUORB_TLS (tls_context). Passt etwas nicht (falsches
    Ziel, Zertifikat nicht lesbar), antworten die Routen mit 503 statt das Token unsicher zu schicken."""
    mode = jc.tls_mode()
    try:
        verify = tls_context(mode, ca_file=ui.CERT_DIR / "nuorb-ca.crt", cert_file=jc.cert_paths()[0])
        fwd = Forwarder(ui.ADMIN_URL, ui.ADMIN_TOKEN_FILE, verify=verify if verify is not None else False,
                        allow_plain=mode == "off")
        if mode == "off" and not ui.ADMIN_URL.startswith("http://"):
            raise ValueError("NUORB_TLS=off: Admin-Ziel muss http://127.0.0.1:<port> sein")
    except (OSError, ValueError) as exc:
        print(f"[nuorb-ui] Aufgaben-Weiterleitung aus: {exc}", flush=True)
        fwd = Forwarder(ui.ADMIN_URL, ui.ADMIN_TOKEN_FILE, disabled="Weiterleitung zum Panel nicht sicher eingerichtet.")
    return routes(fwd, device_of)
