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
  GET  /api/tasks/{id}/sessions          Hermes-Sitzungen der Aufgabe
Quarantäne gibt es hier nicht (nur im Admin-Panel). CSRF für schreibende Aufrufe prüft die Middleware der Oberfläche.
"""
from __future__ import annotations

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
ACTIONS = ("cancel", "pause", "resume", "approval", "steer", "answer", "fork", "archive", "unarchive")
MAX_BODY = 64 << 10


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
            return 503, {"detail": f"Admin nicht erreichbar ({exc.__class__.__name__}).", "code": "admin_unreachable"}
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

    def dev(request: Request) -> str | None:
        try:
            did = device_of(request)
        except Exception:
            return None
        return did if isinstance(did, str) and DEVICE_ID.fullmatch(did) else None

    async def out(coro) -> JSONResponse:
        code, data = await coro
        return JSONResponse(data, status_code=code, headers={"Cache-Control": "no-store"})

    async def tasks_list(request: Request):
        did = dev(request)
        if not did:
            return _err(403, "Nur für gekoppelte Geräte.", "device_required")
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

    async def task_sessions(tid: str, request: Request):
        did = dev(request)
        if not did:
            return _err(403, "Nur für gekoppelte Geräte.", "device_required")
        if not TASK_ID.fullmatch(tid):
            return _err(404, "Aufgabe unbekannt.", "task_not_found")
        return await out(fwd.call("GET", f"/internal/tasks/{tid}/sessions", did))

    async def projects_list(request: Request):
        """Projekte für die App (nur lesend): nur mit Geräterecht „coding“, sonst leere Liste (entscheidet das Panel)."""
        did = dev(request)
        if not did:
            return _err(403, "Nur für gekoppelte Geräte.", "device_required")
        return await out(fwd.call("GET", "/internal/projects", did))

    async def tasks_create(request: Request):
        did = dev(request)
        if not did:
            return _err(403, "Nur für gekoppelte Geräte.", "device_required")
        body = await _body(request)
        if body is None:
            return _err(400, "Ungültige Anfrage.", "bad_request")
        return await out(fwd.call("POST", "/internal/tasks", did, body=body))

    async def task_detail(tid: str, request: Request):
        did = dev(request)
        if not did:
            return _err(403, "Nur für gekoppelte Geräte.", "device_required")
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
        did = dev(request)
        if not did:
            return _err(403, "Nur für gekoppelte Geräte.", "device_required")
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
        APIRoute("/api/tasks/{tid}", task_detail, methods=["GET"]),
        APIRoute("/api/tasks/{tid}/sessions", task_sessions, methods=["GET"]),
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
