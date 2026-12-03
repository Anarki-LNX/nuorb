"""Orb im Admin-Panel (M21): Weiterleitung panel_chat.py an die Oberfläche.

Echtes Panel (admin/server.py mit seiner Middleware), dahinter eine Ersatz-Oberfläche auf 127.0.0.1. Kein Netz nach
außen, keine Anmeldung an einem laufenden System: die Admin-Sitzung legt der Test direkt im geladenen Modul an."""
from __future__ import annotations

import ast
import asyncio
import contextlib
import hashlib
import http.client
import http.server
import json
import os
import shutil
import ssl
import struct
import subprocess
import sys
import threading
import time
import types
import unittest
from unittest import mock

import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient

from _lade import APP, SRC, lade, temp_ordner

T = temp_ordner("panel-chat")
sys.path.insert(0, str(APP))
import route_hooks  # noqa: E402

PROXY_VARS = ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY")
pc = lade("panel_chat_test", APP / "panel_chat.py", {})
adm = lade("nuorb_admin_orb_test", SRC / "admin/server.py", {
    "NUORB_HOME": str(T), "ADMIN_DATA": str(T / "data"), "HERMES_HOME": str(T / "hermes"),
    "HERMES_BIN": str(T / "fehlt/hermes"), "NUORB_UI_SETTINGS": str(T / "ui.json"), "ADMIN_CTL_DIR": str(T / "ctl"),
    "ADMIN_CERTS": str(T / "certs"), "NUORB_UI_STATIC": str(T / "static"),
})
TOKEN = "ab12" * 16
(T / "internal.token").write_text(TOKEN + "\n")
(T / "data").mkdir(exist_ok=True)
MODE = {"tls": "off"}
jc = types.SimpleNamespace(tls_mode=lambda: MODE["tls"], cert_paths=lambda: (T / "eigen.crt", T / "eigen.key"),
                           tr=lambda de, en: de)
route_hooks.extend_routes(adm.app, pc.install(adm, jc))
BASE = "https://192.168.1.50:8444"
RUN, SID = "run_abc.1", "nuorb-ui-20261130-0800-abcdef"
STROM = ("GET", f"/api/runs/{RUN}/events")

ROUTEN = {("GET", "/api/orb/status"), ("GET", "/api/orb/cards"), ("POST", "/api/orb/ask"), ("POST", "/api/orb/tts"),
          ("POST", "/api/orb/stt"), ("GET", "/api/orb/runs/{rid}"), ("GET", "/api/orb/runs/{rid}/events"),
          ("POST", "/api/orb/runs/{rid}/stop"), ("POST", "/api/orb/runs/{rid}/approval")}


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):   # abgebrochene Verbindungen und Zertifikate sind hier erwartet
        pass


class Oberflaeche:
    """Ersatz-Oberfläche. antworten: (Methode, Pfad) -> (Status, Content-Type, Bytes) oder Funktion(handler)."""

    def __init__(self):
        self.seen: list[dict] = []
        self.antworten: dict = {}
        self.weg = threading.Event()   # Strom vom Panel geschlossen
        aussen = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                aussen.seen.append({"m": self.command, "p": self.path, "b": body,
                                    "h": {k.lower(): v for k, v in self.headers.items()}})
                a = aussen.antworten.get((self.command, self.path), (404, "application/json", b'{"detail":"?"}'))
                with contextlib.suppress(OSError):
                    if callable(a):
                        a(self)
                        return
                    self.send_response(a[0])
                    self.send_header("Content-Type", a[1])
                    self.send_header("Set-Cookie", "nuorb_device=fremd")
                    self.send_header("X-Echo", self.headers.get("X-NuOrb-Internal") or "")
                    self.send_header("Content-Length", str(len(a[2])))
                    self.end_headers()
                    self.wfile.write(a[2])
            do_POST = do_GET

            def log_message(self, *a):
                pass

        self.srv = Server(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def json(self, m, p, d, status=200):
        self.antworten[(m, p)] = (status, "application/json", json.dumps(d).encode())

    def strom(self, *zeilen: bytes, offen: bool = False):
        """Ereignisstrom. offen=True hält ihn offen und setzt weg, sobald das Panel die Verbindung schließt."""
        def a(h):
            h.send_response(200)
            h.send_header("Content-Type", "text/event-stream; charset=utf-8")
            h.end_headers()
            for z in zeilen:
                h.wfile.write(z)
            h.wfile.flush()
            if offen:
                h.connection.settimeout(20)
                try:
                    zu = h.connection.recv(1) == b""
                except TimeoutError:
                    zu = False
                except OSError:
                    zu = True
                if zu:
                    self.weg.set()
        self.antworten[STROM] = a

    def zu(self):
        self.srv.shutdown()
        self.srv.server_close()


def ereignis(name: str, **f) -> bytes:
    return b"data: " + json.dumps({"event": name, **f}).encode() + b"\n\n"


def daten(text: str) -> list[dict]:
    return [json.loads(z[5:]) for z in text.splitlines() if z.startswith("data:")]


def app_mit(routes) -> FastAPI:
    app = FastAPI()
    app.router.routes.extend(routes)
    return app


@contextlib.contextmanager
def uvicorn_server(app, lifespan="off"):
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error", ws="none", lifespan=lifespan))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    try:
        for _ in range(200):
            if srv.started:
                break
            time.sleep(0.05)
        yield srv.servers[0].sockets[0].getsockname()[1]
    finally:
        srv.should_exit, srv.force_exit = True, lifespan == "off"   # offene Ströme nicht abwarten
        th.join(10)


class Basis(unittest.TestCase):
    def setUp(self):
        self.o = self.oberflaeche()
        self.addCleanup(setattr, adm, "UI_URL", adm.UI_URL)
        adm.UI_URL = self.o.url
        self.addCleanup(MODE.__setitem__, "tls", "off")
        MODE["tls"] = "off"
        self.cookie = adm.new_session("172.16.0.60")
        self.c = self.client(self.cookie)
        self.o.json("POST", "/api/ask", {"run_id": RUN, "session_id": SID, "status": "started", "route": "standard"})

    def oberflaeche(self) -> Oberflaeche:
        o = Oberflaeche()
        self.addCleanup(o.zu)
        return o

    def client(self, cookie: str | None, **h) -> TestClient:
        c = TestClient(adm.app, base_url=BASE, client=("172.16.0.60", 50000))
        c.headers.update({"X-NuOrb": "1", "Origin": BASE, **h})
        if cookie:
            c.cookies.set("nuorb_sess", cookie)
        return c

    def start(self) -> dict:
        r = self.c.post("/api/orb/ask", json={"text": "Hallo"})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def enterAudio(self, sekunden: float = 1.0):
        """Dekodieren ersetzen (eigene Tests in der Klasse Sprache): sekunden Stille als PCM."""
        async def dec(self_, blob, kind):
            return b"\0\0" * int(pc.RATE * sekunden)
        p = mock.patch.object(pc.Bridge, "decode", dec)
        p.start()
        self.addCleanup(p.stop)

    def alle(self, c: TestClient):
        for m, p in sorted(ROUTEN):
            p = p.replace("{rid}", RUN)
            yield f"{m} {p}", c.request(m, p, headers={"X-NuOrb-Ticket": "0" * 64}, **({"json": {}} if m == "POST" else {}))


class Zugang(Basis):
    def test_feste_routenliste(self):
        self.assertEqual({(m, r.path) for r in pc.install(adm, jc) for m in r.methods}, ROUTEN)
        self.assertEqual({r.path for r in adm.app.router.routes if getattr(r, "path", "").startswith("/api/orb")},
                         {p for _, p in ROUTEN})

    def test_ohne_anmeldung_nichts(self):
        for cookie in (None, "falsch"):
            for was, r in self.alle(self.client(cookie)):
                self.assertEqual(r.status_code, 401, was)
        self.assertEqual(self.o.seen, [])

    def test_modul_prueft_die_anmeldung_auch_selbst(self):
        for was, r in self.alle(TestClient(app_mit(pc.install(adm, jc)), base_url=BASE)):   # ohne Middleware des Panels
            self.assertEqual(r.status_code, 401, was)
        self.assertEqual(self.o.seen, [])

    def test_geraetetoken_und_internes_token_oeffnen_nichts(self):
        c = self.client(None, **{"Authorization": "Bearer geraet", "X-NuOrb-Internal": TOKEN, "X-NuOrb-Device": "d_0123456789ab"})
        c.cookies.set("nuorb_device", "geraet")
        for was, r in self.alle(c):
            self.assertEqual(r.status_code, 401, was)
        self.assertEqual(self.o.seen, [])

    def test_csrf(self):
        for h in ({"X-NuOrb": "0"}, {"Origin": "https://boese.example"}, {"Origin": "https://192.168.1.50:8443"},
                  {"Origin": "null"}):
            for was, r in self.alle(self.client(self.cookie, **h)):
                if was.startswith("POST"):
                    self.assertEqual(r.status_code, 403, f"{h} {was}")
        self.assertEqual([s for s in self.o.seen if s["m"] == "POST"], [])

    def test_schutzkoepfe_des_panels_unveraendert(self):
        self.o.json("GET", "/api/status", {})
        h = self.c.get("/api/orb/status").headers
        self.assertIn("connect-src 'self';", h["content-security-policy"])
        self.assertIn("frame-ancestors 'none'", h["content-security-policy"])
        self.assertEqual(h["x-frame-options"], "DENY")
        self.assertEqual(h["permissions-policy"], "microphone=(self), camera=(), geolocation=()")
        self.assertNotIn("access-control-allow-origin", h)

    def test_freie_pfade_und_fremde_kennungen(self):
        ticket = self.start()["ticket"]
        self.o.seen.clear()
        for p in ("brain", "pair", "..%2fstatus", "runs/a/b/stop", f"runs/{RUN}/clarify", "internal/devices", "setting"):
            for m in ("GET", "POST"):
                r = self.c.request(m, "/api/orb/" + p, **({"json": {}} if m == "POST" else {}))
                self.assertIn(r.status_code, (400, 404, 405, 409), f"{m} {p}")
        for rid in ("..", ".", "%2e%2e", "a%2f..%2fstatus", "a%3Fx=1", "a%0d%0aX:1", "x" * 129, "%C3%A4"):
            r = self.c.post(f"/api/orb/runs/{rid}/stop", json={"ticket": ticket})
            self.assertIn(r.status_code, (400, 404, 405, 409), rid)
        self.assertEqual(self.o.seen, [])


class Weiterleitung(Basis):
    def test_nur_eigene_kopfzeilen_und_felder(self):
        c = self.client(self.cookie, **{
            "Authorization": "Bearer geraet", "X-NuOrb-Device": "d_0123456789ab", "X-Forwarded-For": "192.0.2.8",
            "X-NuOrb-Internal": "falsch", "X-Fremd": "1", "Accept-Encoding": "gzip", "X-UI-Lang": "en"})
        c.cookies.set("nuorb_device", "geraet")
        self.assertEqual(c.post("/api/orb/ask?client=android", json={"text": " Hallo "}).status_code, 200)
        s = self.o.seen[0]
        self.assertEqual((s["m"], s["p"]), ("POST", "/api/ask"))
        self.assertEqual(set(s["h"]), {"host", "accept", "accept-encoding", "connection", "user-agent", "content-type",
                                       "content-length", "x-nuorb-internal"})
        self.assertEqual((s["h"]["x-nuorb-internal"], s["h"]["accept-encoding"]), (TOKEN, "identity"))
        self.assertNotIn(self.cookie, str(s))
        self.assertEqual(json.loads(s["b"]), {"text": "Hallo", "device": "", "wake_available": False, "no_haiku": True})

    def test_unbekannte_felder_werden_abgelehnt(self):
        faelle: list = [{"text": "x", "instructions": "y"}, {"text": "x", "client": "android"}, {"text": 5}, {"text": " "}, {},
                        [], "x", {"text": "x", "session_id": "../x", "session_ticket": "0" * 64}, {"text": "x", "session_id": 5}]
        for d in faelle:
            self.assertEqual(self.c.post("/api/orb/ask", json=d).status_code, 400, d)
        self.assertEqual(self.c.post("/api/orb/ask", content=b"[" * 20000).status_code, 400)
        self.assertEqual(self.o.seen, [])

    def test_antworten_nur_mit_bekannten_feldern(self):
        geheim = {"token": TOKEN, "env": {"API_SERVER_KEY": "k"}, "detail": TOKEN, "x": 1}
        self.o.json("GET", "/api/status", {**geheim, "brain_ok": True, "brain_model": {"a": 1}, "mode": "live", "stt": True,
                                               "brain_mode": TOKEN})
        self.o.json("GET", "/api/widgets", {**geheim, "jobs": [{"name": f"Müll {TOKEN}", "next": None, "prompt": "x"}, 5],
                                            "notes": ["Notiz", {"a": 1}]})
        self.o.json("GET", f"/api/runs/{RUN}", {**geheim, "status": "completed", "output": f"Fertig {TOKEN}",
                                                "pending_controls": [1]})
        self.o.json("POST", f"/api/runs/{RUN}/stop", {**geheim, "status": 202})
        self.o.json("POST", "/api/stt", {**geheim, "text": "Licht an", "ms": 5})
        self.enterAudio()
        t = self.start()
        self.assertEqual(set(t), {"run_id", "ticket", "session_id", "session_ticket"})
        antworten = [
            (self.c.get("/api/orb/status"), {"brain_ok": True, "brain_mode": "***", "brain_effective": None, "brain_model": None,
                                             "hermes": None, "stt": True, "tts": None, "mode": "live"}),
            (self.c.get("/api/orb/cards"), {"jobs": [{"name": "Müll ***", "next": "", "schedule": ""}], "notes": ["Notiz"]}),
            (self.c.get(f"/api/orb/runs/{RUN}", headers={"X-NuOrb-Ticket": t["ticket"]}),
             {"status": "completed", "output": "Fertig ***"}),
            (self.c.post(f"/api/orb/runs/{RUN}/stop", json={"ticket": t["ticket"]}), {"ok": True, "gone": False}),
            (self.c.post("/api/orb/stt", content=b"x" * 900, headers={"Content-Type": "audio/webm;codecs=opus"}),
             {"text": "Licht an"}),
        ]
        for r, soll in antworten:
            self.assertEqual(r.json(), soll)
            self.assertNotIn(TOKEN, r.text + str(r.headers) + json.dumps(t))
            self.assertNotIn("set-cookie", r.headers)
            self.assertNotIn("x-echo", r.headers)
            self.assertEqual(r.headers["cache-control"], "no-store")

    def test_fehler_der_oberflaeche(self):
        faelle: list = [(503, {"detail": f"Kein Gehirn {TOKEN}", "code": "no_brain"}, 503, "no_brain"),
                        (401, {"detail": "pairing_required"}, 502, "ui_error"),   # nie als „Admin abgemeldet“
                        (403, {"detail": "x", "code": TOKEN}, 502, "ui_error"),
                        (500, {"detail": "x" * 900, "code": ["no_brain"]}, 502, "ui_error"), (429, [], 429, "ui_error")]
        for status, d, soll, code in faelle:
            self.o.json("POST", "/api/ask", d, status)
            r = self.c.post("/api/orb/ask", json={"text": "x"})
            self.assertEqual((r.status_code, r.json()["code"]), (soll, code))
            self.assertLessEqual(len(r.json()["detail"]), 300)
            self.assertNotIn(TOKEN, r.text)
        self.o.antworten[("POST", "/api/ask")] = (200, "text/html", b"<html>")
        self.assertEqual(self.c.post("/api/orb/ask", json={"text": "x"}).status_code, 502)
        self.o.json("POST", "/api/ask", {"run_id": "../x", "session_id": SID})
        self.assertEqual(self.c.post("/api/orb/ask", json={"text": "x"}).status_code, 502)

    def test_weder_umgebungsproxy_noch_weiterleitung(self):
        self.enterAudio()
        ziel, proxy = self.oberflaeche(), self.oberflaeche()

        def um(h):
            h.send_response(307)
            h.send_header("Location", ziel.url + "/x")
            h.send_header("Content-Length", "0")
            h.end_headers()
        with mock.patch.dict(os.environ, dict.fromkeys(PROXY_VARS, proxy.url) | {"no_proxy": "", "NO_PROXY": ""}):
            t = self.start()                               # kommt trotz Proxy direkt an
            for m, p in (("GET", "/api/status"), ("GET", "/api/widgets"), ("POST", "/api/ask"), ("POST", "/api/tts"),
                         ("POST", "/api/stt"), ("GET", f"/api/runs/{RUN}"), ("POST", f"/api/runs/{RUN}/stop"), STROM):
                self.o.antworten[(m, p)] = um
            h = {"X-NuOrb-Ticket": t["ticket"]}
            for r in (self.c.get("/api/orb/status"), self.c.get("/api/orb/cards"), self.c.post("/api/orb/ask", json={"text": "x"}),
                      self.c.post("/api/orb/tts", json={"text": "x"}), self.c.get(f"/api/orb/runs/{RUN}", headers=h),
                      self.c.post("/api/orb/stt", content=b"x" * 900, headers={"Content-Type": "audio/ogg"}),
                      self.c.post(f"/api/orb/runs/{RUN}/stop", json={"ticket": t["ticket"]})):
                self.assertEqual(r.status_code, 502, r.request.url)
            self.assertEqual(daten(self.c.get(f"/api/orb/runs/{RUN}/events", headers=h).text),
                             [{"event": "panel.closed", "code": "ui_error"}])
        self.assertEqual((ziel.seen, proxy.seen), ([], []))
        self.assertEqual([s["h"].get("x-nuorb-internal") for s in self.o.seen], [TOKEN] * 9)

    def test_ziel_nur_im_container_und_nur_sicher(self):
        port = self.o.url.rsplit(":", 1)[1]
        for url in (f"http://192.168.1.50:{port}", f"http://127.0.0.1.boese.example:{port}", f"http://localhost:{port}",
                    "http://127.0.0.1", f"http://a@127.0.0.1:{port}", self.o.url + "/x", f"https://127.0.0.1:{port}"):
            adm.UI_URL = url
            r = self.c.get("/api/orb/status")
            self.assertEqual((r.status_code, r.json()["code"]), (503, "not_secure"), url)
        for mode in ("selfsigned", "custom"):
            MODE["tls"] = mode
            for url in (self.o.url, self.o.url.replace("http:", "https:")):   # nie http mit TLS, nie ohne Zertifikatsprüfung
                adm.UI_URL = url
                self.assertEqual(self.c.get("/api/orb/status").json()["code"], "not_secure", f"{mode} {url}")
        self.assertEqual(self.o.seen, [])

    def test_fehlendes_internes_token(self):
        leer = T / "leer.token"
        for inhalt in (None, "", "\n"):
            leer.unlink(missing_ok=True)
            if inhalt is not None:
                leer.write_text(inhalt)
            with mock.patch.object(adm, "INTERNAL_TOKEN_FILE", leer):
                r = self.c.get("/api/orb/status")
                self.assertEqual((r.status_code, r.json()["code"]), (503, "not_ready"))
                r = self.c.post(f"/api/orb/runs/{RUN}/stop", json={"ticket": "0" * 64})
                self.assertEqual(r.status_code, 503)
        self.assertEqual(self.o.seen, [])

    def test_tls_prueft_das_zertifikat(self):
        if not shutil.which("openssl"):
            self.skipTest("openssl fehlt")
        for n in ("eigen", "fremd"):
            subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
                            "-keyout", str(T / f"{n}.key"), "-out", str(T / f"{n}.crt"), "-days", "2",
                            "-subj", f"/CN={n}", "-addext", "subjectAltName=IP:127.0.0.1"], check=True, capture_output=True)
            self.addCleanup((T / f"{n}.crt").unlink)
        (T / "certs").mkdir(exist_ok=True)
        shutil.copy(T / "eigen.crt", T / "certs/nuorb-ca.crt")
        self.addCleanup((T / "certs/nuorb-ca.crt").unlink)
        for cert, soll in (("eigen", 200), ("fremd", 503)):
            o = self.oberflaeche()
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(T / f"{cert}.crt", T / f"{cert}.key")
            o.srv.socket = ctx.wrap_socket(o.srv.socket, server_side=True, do_handshake_on_connect=False)
            o.json("GET", "/api/status", {"stt": True})
            adm.UI_URL = o.url.replace("http:", "https:")
            for mode in ("selfsigned", "custom"):
                MODE["tls"] = mode
                self.assertEqual(self.c.get("/api/orb/status").status_code, soll, f"{cert} {mode}")
            self.assertEqual(len(o.seen), 2 if soll == 200 else 0)


class Belege(Basis):
    def test_lauf_nur_fuer_die_eigene_anmeldung(self):
        t = self.start()
        fremd = self.client(adm.new_session("172.16.0.61"))
        self.o.seen.clear()
        for c, ticket in ((fremd, t["ticket"]), (self.c, t["session_ticket"]), (self.c, "0" * 64), (self.c, "")):
            for pfad in ("", "/events"):
                r = c.get(f"/api/orb/runs/{RUN}{pfad}", headers={"X-NuOrb-Ticket": ticket})
                self.assertEqual((r.status_code, r.json()["code"]), (409, "not_yours"))
            for pfad in ("stop", "approval"):
                self.assertEqual(c.post(f"/api/orb/runs/{RUN}/{pfad}", json={"ticket": ticket}).status_code, 409)
        # derselbe Beleg für einen anderen Lauf (zum Beispiel einen Lauf der Aufgabenverwaltung)
        self.assertEqual(self.c.post("/api/orb/runs/run_task/stop", json={"ticket": t["ticket"]}).status_code, 409)
        falsch: list = [None, 5, [], {}, "ä" * 64]
        for wert in falsch:
            self.assertEqual(self.c.post(f"/api/orb/runs/{RUN}/stop", json={"ticket": wert}).status_code, 409)
        self.assertEqual(self.o.seen, [])

    def test_gespraech_fortsetzen_nur_mit_beleg(self):
        t = self.start()
        self.o.seen.clear()
        ok = {"text": "weiter", "session_id": SID, "session_ticket": t["session_ticket"]}
        self.assertEqual(self.c.post("/api/orb/ask", json=ok).status_code, 200)
        self.assertEqual(json.loads(self.o.seen[0]["b"])["session_id"], SID)
        self.o.seen.clear()
        for d in ({**ok, "session_id": "task-fremd"}, {**ok, "session_ticket": t["ticket"]}, {"text": "x", "session_id": SID}):
            self.assertEqual(self.c.post("/api/orb/ask", json=d).status_code, 409)
        self.assertEqual(self.client(adm.new_session("172.16.0.61")).post("/api/orb/ask", json=ok).status_code, 409)
        self.assertEqual(self.o.seen, [])

    def test_stopp_auch_nach_neustart_des_panels(self):
        self.o.json("POST", f"/api/runs/{RUN}/stop", {"status": 200})
        t = self.start()
        c = TestClient(app_mit(pc.install(adm, jc)), base_url=BASE)   # frischer Zustand, gleiche Sitzung, gleiches Token
        c.cookies.set("nuorb_sess", self.cookie)
        self.assertEqual(c.post(f"/api/orb/runs/{RUN}/stop", json={"ticket": t["ticket"]}).json(), {"ok": True, "gone": False})

    def test_stopp_meldet_ehrlich(self):
        t = self.start()
        faelle: list = [(200, True, False), (202, True, False), (404, False, True), (409, False, True), (403, False, False),
                        (None, False, False), ("200", False, False), (True, False, False)]
        for status, ok, gone in faelle:
            self.o.json("POST", f"/api/runs/{RUN}/stop", {"status": status})
            r = self.c.post(f"/api/orb/runs/{RUN}/stop", json={"ticket": t["ticket"]})
            self.assertEqual(r.json(), {"ok": ok, "gone": gone}, status)

    def karte(self, t, **ev) -> dict:
        self.o.strom(ereignis("approval.request", **ev), ereignis("run.cancelled"))
        return daten(self.c.get(f"/api/orb/runs/{RUN}/events", headers={"X-NuOrb-Ticket": t["ticket"]}).text)[0]

    def test_freigabe_nur_fuer_das_gezeigte_ereignis(self):
        t = self.start()
        ev = self.karte(t, request_id="req-1", execution_generation=3, command="rm -rf x" * 500, description="lang",
                        args={"a": [1, {"b": "c"}]}, panel={"ticket": "gefälscht"}, pattern_key="plugin_rule:nuorb:t:-:1",
                        pattern_keys=["plugin_rule:nuorb:t:-:1"])
        self.assertEqual(set(ev), {"event", "request_id", "execution_generation", "command", "description", "args", "panel"},
                         "alles außer dem Schlüssel der Karte")
        self.assertEqual((ev["command"], ev["args"]), ("rm -rf x" * 500, {"a": [1, {"b": "c"}]}))   # volle Anzeige
        self.assertEqual((ev["panel"]["request_id"], ev["panel"]["execution_generation"]), ("req-1", 3))
        ok = {"ticket": t["ticket"], "choice": "once", "request_id": "req-1", "execution_generation": 3,
              "approval_ticket": ev["panel"]["ticket"]}
        pfad = f"/api/orb/runs/{RUN}/approval"
        self.o.seen.clear()
        konflikt: list = [{"request_id": "req-2"}, {"execution_generation": 4}, {"execution_generation": None},
                          {"execution_generation": "3"}, {"approval_ticket": t["ticket"]}, {"approval_ticket": None},
                          {"ticket": ev["panel"]["ticket"]}]
        for d in konflikt:
            self.assertEqual(self.c.post(pfad, json={**ok, **d}).status_code, 409, d)
        ungueltig: list = [{"choice": "always"}, {"choice": "session"}, {"choice": None}, {"choice": ["once"]},
                           {"request_id": ""}, {"request_id": None}, {"execution_generation": True},
                           {"execution_generation": 3.0}, {"all": True}]
        for d in ungueltig:
            self.assertEqual(self.c.post(pfad, json={**ok, **d}).status_code, 400, d)
        self.assertEqual(self.client(adm.new_session("172.16.0.61")).post(pfad, json=ok).status_code, 409)
        self.assertEqual(self.o.seen, [])
        self.o.json("POST", f"/api/runs/{RUN}/approval", {"resolved": 1, "x": TOKEN})
        self.assertEqual(self.c.post(pfad, json=ok).json(), {"ok": True, "choice": "once"})
        self.assertEqual(json.loads(self.o.seen[0]["b"]), {"choice": "once", "request_id": "req-1", "execution_generation": 3})
        self.assertIn(f"Orb panel: approval once sent for run {RUN}", (T / "data/audit.log").read_text(encoding="utf-8"))
        self.o.json("POST", f"/api/runs/{RUN}/approval", {"error": {"message": "schon beantwortet"}}, 409)
        r = self.c.post(pfad, json=ok)
        self.assertEqual((r.status_code, r.json()["detail"]), (409, "schon beantwortet"))

    def test_freigabe_ohne_eindeutige_kennung_bekommt_keinen_beleg(self):
        t = self.start()
        faelle: list = [{}, {"request_id": 5}, {"request_id": ""}, {"request_id": "x" * 257},
                        {"request_id": "r", "execution_generation": True}, {"request_id": "r", "execution_generation": [1]},
                        {"request_id": "r", "execution_generation": "x" * 65}]
        for ev in faelle:
            self.assertIsNone(self.karte(t, command="ls", panel={"ticket": "x"}, **ev)["panel"], ev)
        k = self.karte(t, prompt_id="p1", command=f"echo {TOKEN}")
        self.assertEqual((k["panel"]["request_id"], k["command"]), ("p1", "echo ***"))

    def test_zu_lange_freigabe_ist_nicht_freigebbar(self):
        t = self.start()
        with mock.patch.object(pc, "MAX_LINE", 2000):
            self.assertEqual(self.karte(t, request_id="r", command="x" * 3000), {"event": "panel.closed", "code": "too_large"})


class Grenzen(Basis):
    def test_groesse_der_anfragen(self):
        self.assertEqual(self.c.post("/api/orb/ask", json={"text": "x" * (pc.MAX_TEXT + 1)}).status_code, 413)
        self.assertEqual(self.c.post("/api/orb/tts", json={"text": "x" * (pc.MAX_SPEAK + 1)}).status_code, 413)
        self.assertEqual(self.c.post("/api/orb/ask", content=b" " * (pc.MAX_JSON + 1)).status_code, 413)
        stuecke = [b" " * 1024] * (pc.MAX_JSON // 1024 + 2)       # ohne Content-Length
        self.assertEqual(self.c.post("/api/orb/ask", content=iter(stuecke)).status_code, 413)
        with mock.patch.object(pc, "MAX_AUDIO_IN", 1000):
            for inhalt in (b"x" * 1001, iter([b"x" * 600, b"x" * 600])):
                r = self.c.post("/api/orb/stt", content=inhalt, headers={"Content-Type": "audio/webm"})
                self.assertEqual(r.status_code, 413)
        for kind in ("multipart/form-data; boundary=x", "text/plain", "audio/wav", ""):
            self.assertEqual(self.c.post("/api/orb/stt", content=b"x", headers={"Content-Type": kind}).status_code, 415)
        self.assertEqual(self.o.seen, [])

    def test_abbruch_beim_hochladen_ist_kein_serverfehler(self):
        with uvicorn_server(adm.app) as port, self.assertNoLogs("uvicorn.error", "ERROR"):
            for _ in range(3):
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                c.putrequest("POST", "/api/orb/stt")
                for k, v in (("Cookie", f"nuorb_sess={self.cookie}"), ("X-NuOrb", "1"), ("Content-Type", "audio/webm"),
                             ("Content-Length", "100000")):
                    c.putheader(k, v)
                c.endheaders(b"x" * 1000)
                time.sleep(0.2)
                c.close()
            time.sleep(0.5)
        self.assertEqual(self.o.seen, [])

    def test_sprache(self):
        self.o.json("POST", "/api/stt", {"text": "Hallo"})
        self.enterAudio()
        r = self.c.post("/api/orb/stt", content=b"x" * 900, headers={"Content-Type": "audio/mp4"})
        self.assertEqual(r.json(), {"text": "Hallo"})
        self.assertIn("multipart/form-data", self.o.seen[-1]["h"]["content-type"])
        self.assertIn(b'name="audio"; filename="aufnahme.wav"', self.o.seen[-1]["b"])
        self.assertIn(b"Content-Type: audio/wav", self.o.seen[-1]["b"])
        self.o.antworten[("POST", "/api/tts")] = (200, "audio/wav", b"RIFF")
        r = self.c.post("/api/orb/tts", json={"text": "Hallo"})
        self.assertEqual((r.content, r.headers["content-type"]), (b"RIFF", "audio/wav"))
        self.assertEqual(self.c.post("/api/orb/tts", json={"text": "x", "voice": "y"}).status_code, 400)
        self.o.antworten[("POST", "/api/tts")] = (200, "text/html", b"<script>")
        self.assertEqual(self.c.post("/api/orb/tts", json={"text": "Hallo"}).status_code, 502)

    def test_groesse_und_gesamtzeit_der_antworten(self):
        self.o.antworten[("POST", "/api/tts")] = (200, "audio/wav", b"x" * 101)
        with mock.patch.object(pc, "MAX_AUDIO_OUT", 100):
            r = self.c.post("/api/orb/tts", json={"text": "x"})
        self.assertEqual((r.status_code, r.json()["code"]), (502, "too_large"))

        def tropfen(h):          # jedes Stück kommt rechtzeitig, zusammen dauert es zu lange: die Gesamtzeit zählt
            h.send_response(200)
            h.end_headers()
            for _ in range(60):
                h.wfile.write(b" ")
                time.sleep(0.1)
        self.o.antworten[("GET", "/api/status")] = tropfen
        br = pc.Bridge(lambda: self.o.url, lambda: T / "internal.token", plain=lambda: True, verify=lambda: False)
        t0 = time.monotonic()
        with self.assertRaises(pc.BridgeError) as cm:
            asyncio.run(br.json("GET", "/api/status", total=0.5))
        self.assertEqual((cm.exception.status, cm.exception.code), (504, "timeout"))
        self.assertLess(time.monotonic() - t0, 4)

    def test_unklarer_start_wird_gesagt_und_nicht_wiederholt(self):
        rufe = []

        async def spaet(self_, *a, **k):
            rufe.append(a)
            raise pc.BridgeError(504, "timeout", "x")
        with mock.patch.object(pc.Bridge, "json", spaet):
            r = self.c.post("/api/orb/ask", json={"text": "x"})
        self.assertEqual((r.status_code, r.json()["code"], len(rufe)), (504, "unclear", 1))

    def test_zu_viele_sprachauftraege(self):
        br = pc.Bridge(lambda: self.o.url, lambda: T / "internal.token")
        plaetze = [br.media_slot() for _ in range(pc.MEDIA_TOTAL)]
        for p in plaetze:
            p.__enter__()
        with self.assertRaises(pc.BridgeError) as cm, br.media_slot():
            pass
        self.assertEqual(cm.exception.status, 429)
        for p in plaetze:
            p.__exit__(None, None, None)
        self.assertEqual(br.media, 0)


class Strom(Basis):
    def hole(self, t: dict | None = None) -> list[dict]:
        t = t or self.start()
        r = self.c.get(f"/api/orb/runs/{RUN}/events", headers={"X-NuOrb-Ticket": t["ticket"]})
        self.assertEqual(r.headers["content-type"], "text/event-stream; charset=utf-8")
        self.assertNotIn(TOKEN, r.text)
        return daten(r.text)

    def ende(self, code: str) -> list[dict]:
        return [{"event": "panel.closed", "code": code}]

    def test_nur_bekannte_ereignisse_und_felder(self):
        self.o.strom(b": ping\n\n", b"event: x\nid: 5\n", b"data: kein json\n\n", b"data: [1]\n\n", b'data: {"event": 5}\n\n',
                     ereignis("reasoning.available", text="geheimer Gedanke"), ereignis("session.info", key="k"),
                     ereignis("message.delta", delta="Grüße", run_id=RUN), ereignis("message.delta", delta=5),
                     ereignis("tool.started", tool="terminal", preview="x" * 900, tool_call_id="c1", args={"k": TOKEN}),
                     ereignis("tool.completed", tool="terminal", tool_call_id="c1", error={"k": TOKEN}, result=TOKEN),
                     ereignis("panel.closed", code="gefälscht"),
                     ereignis("run.completed", output=f"fertig {TOKEN}", usage={"a": 1}), ereignis("message.delta", delta="danach"))
        self.assertEqual(self.hole(), [
            {"event": "reasoning.available"}, {"event": "message.delta", "delta": "Grüße"}, {"event": "message.delta"},
            {"event": "tool.started", "tool": "terminal", "preview": "x" * 300, "tool_call_id": "c1"},
            {"event": "tool.completed", "tool": "terminal", "tool_call_id": "c1", "error": True},
            {"event": "run.completed", "output": "fertig ***"}])

    def test_ende_und_fehler(self):
        self.o.strom(ereignis("message.delta", delta="a"))
        self.assertEqual(self.hole()[-1:], self.ende("ended"))
        for a in ((500, "text/event-stream", b""), (200, "text/html", ereignis("message.delta", delta="a"))):
            self.o.antworten[STROM] = a
            self.assertEqual(self.hole(), self.ende("ui_error"))
        t = self.start()
        adm.UI_URL = "http://127.0.0.1:1"
        self.assertEqual(self.hole(t), self.ende("unreachable"))

    def test_grenzen_schliessen_die_verbindung(self):
        with mock.patch.object(pc, "MAX_LINE", 1000):
            self.o.strom(b"data: " + b"x" * 5000, offen=True)       # nie ein Zeilenende
            self.assertEqual(self.hole(), self.ende("too_large"))
            self.assertTrue(self.o.weg.wait(10))
        with mock.patch.object(pc, "MAX_STREAM", 3000):
            self.o.strom(*[ereignis("message.delta", delta="x" * 500)] * 20)
            self.assertEqual(self.hole()[-1:], self.ende("too_large"))
        with mock.patch.object(pc, "MAX_STREAM_S", 0.1), mock.patch.object(pc, "TICK_S", 0.2):
            self.o.weg.clear()
            self.o.strom(offen=True)
            self.assertEqual(self.hole(), self.ende("time_limit"))
            self.assertTrue(self.o.weg.wait(10))

    def test_abmelden_beendet_den_strom_und_der_strom_verlaengert_nichts(self):
        t = self.start()
        self.o.strom(offen=True)
        key = hashlib.sha256(self.cookie.encode()).hexdigest()
        with mock.patch.object(pc, "TICK_S", 0.1), mock.patch.object(adm, "session_of", wraps=adm.session_of) as so:
            threading.Timer(0.8, adm.SESSIONS.pop, (key,)).start()
            self.assertEqual(self.hole(t), self.ende("logged_out"))
            self.assertEqual(so.call_count, 2)                      # Middleware und Route, danach nie wieder
            self.assertTrue(self.o.weg.wait(10))

    def oeffnen(self, port: int, ticket: str):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request("GET", f"/api/orb/runs/{RUN}/events", headers={"Cookie": f"nuorb_sess={self.cookie}", "X-NuOrb-Ticket": ticket})
        r = c.getresponse()

        def zu() -> None:
            r.close()
            c.close()
        return r, zu

    def test_abbruch_des_browsers_schliesst_die_verbindung_zur_oberflaeche(self):
        """Echter Server. Beide Fälle: der Strom wartet gerade, und der Strom sendet gerade (voller Puffer)."""
        ticket = self.start()["ticket"]

        def flut(h):
            h.send_response(200)
            h.send_header("Content-Type", "text/event-stream")
            h.end_headers()
            try:
                while True:
                    h.wfile.write(ereignis("message.delta", delta="x" * 50000))
            except OSError:
                self.o.weg.set()
        with uvicorn_server(adm.app) as port, mock.patch.object(pc, "MAX_STREAM", 1 << 40):
            for fall in range(6):
                self.o.weg.clear()
                self.o.strom(ereignis("message.delta", delta="a"), offen=True)
                if fall % 2:
                    self.o.antworten[STROM] = flut
                r, zu = self.oeffnen(port, ticket)
                self.assertEqual(r.status, 200, f"Fall {fall}: Platz nicht frei")
                gelesen = b""
                while b"message.delta" not in gelesen:       # erst dann besteht die Verbindung zur Oberfläche sicher
                    gelesen += r.read(10)
                zu()
                self.assertTrue(self.o.weg.wait(10), f"Fall {fall}: Verbindung blieb offen")
                time.sleep(0.2)

    def test_hoechstens_zwei_stroeme_je_anmeldung(self):
        ticket = self.start()["ticket"]
        self.o.strom(offen=True)
        with uvicorn_server(adm.app) as port:
            offen = [self.oeffnen(port, ticket) for _ in range(pc.STREAMS_PER_SESSION)]
            for r, _ in offen:
                self.assertEqual(r.status, 200)
                r.read(5)
            r, zu = self.oeffnen(port, ticket)
            self.assertEqual(r.status, 429)
            zu()
            for _, zu in offen:
                zu()
            status = 0
            for _ in range(100):                                    # nach dem Schließen ist der Platz wieder frei
                r, zu = self.oeffnen(port, ticket)
                status = r.status
                zu()
                if status == 200:
                    break
                time.sleep(0.05)
            self.assertEqual(status, 200)


class MitEchterOberflaeche(unittest.TestCase):
    """Echte Oberfläche samt ui_main.py (Kopplungspflicht, internes Token) im Demo-Modus, also ohne Modell und Hermes."""

    @classmethod
    def setUpClass(cls):
        conf = T / "ui-conf"
        conf.mkdir()
        (conf / "ui.json").write_text('{"mode": "demo"}')
        env = {"UI_CONFIG": str(conf / "ui.json"), "NUORB_MODE": "demo", "ADMIN_TOKEN_FILE": str(T / "internal.token"),
               "UI_CERT_DIR": str(T / "certs"), "ADMIN_URL": "http://127.0.0.1:1", "HERMES_URL": "http://127.0.0.1:1",
               "STT_URL": "http://127.0.0.1:1/v1/audio/transcriptions", "BRAIN_URL": "http://127.0.0.1:1",
               "HERMES_HOME": str(T / "hermes"), "NUORB_REQUIRE_PAIRING": "1", "NUORB_TLS": "off"}
        alt = {k: os.environ.get(k) for k in (*env, "NUORB_STATE_ROOT")}
        # Eigene Fassung der geteilten Module: sie lesen ihre Pfade beim Import, andere Tests behalten ihre
        geteilt = {n: sys.modules.pop(n, None) for n in ("server", "nuorb_common", "personas", "demo_runs", "voice_files")}
        try:
            cls.ui = lade("server", SRC / "ui/server.py", env)          # ui_main macht "import server as ui"
            cls.um = lade("nuorb_ui_main_orb", APP / "ui_main.py", env)
        finally:
            for n, mod in geteilt.items():
                sys.modules.pop(n, None)
                if mod is not None:
                    sys.modules[n] = mod
            for k, v in alt.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_gespraech_freigabe_und_stopp(self):
        self.addCleanup(setattr, adm, "UI_URL", adm.UI_URL)
        c = TestClient(adm.app, base_url=BASE, client=("172.16.0.60", 50000))
        c.headers.update({"X-NuOrb": "1", "Origin": BASE})
        c.cookies.set("nuorb_sess", adm.new_session("172.16.0.60"))
        with mock.patch.object(self.um.jc, "pairing_required", lambda: True), \
                mock.patch.object(self.ui, "feature", lambda name: False), \
                mock.patch.object(self.ui, "cur_mode", lambda: "demo"), uvicorn_server(self.ui.app, "on") as port:
            # ohne Token bleibt die Oberfläche zu, die Admin-Sitzung gilt dort nicht
            direkt = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            direkt.request("GET", "/api/status", headers={"Cookie": f"nuorb_sess={c.cookies['nuorb_sess']}"})
            r = direkt.getresponse()
            self.assertEqual((r.status, b"pairing_required" in r.read()), (401, True))
            direkt.close()
            adm.UI_URL = f"http://127.0.0.1:{port}"
            st = c.get("/api/orb/status")
            self.assertEqual((st.status_code, st.json()["mode"]), (200, "demo"), st.text)
            self.assertEqual(c.get("/api/orb/cards").json(), {"jobs": [], "notes": []})

            def lauf(text, **mehr):
                r = c.post("/api/orb/ask", json={"text": text, **mehr})
                self.assertEqual(r.status_code, 200, r.text)
                return r.json()

            def ereignisse(t):
                r = c.get(f"/api/orb/runs/{t['run_id']}/events", headers={"X-NuOrb-Ticket": t["ticket"]})
                return daten(r.text)
            t = lauf("Wie spät ist es?")
            ev = ereignisse(t)
            self.assertEqual(ev[-1]["event"], "run.completed")
            self.assertIn("Uhr", ev[-1]["output"])
            self.assertEqual(c.get(f"/api/orb/runs/{t['run_id']}", headers={"X-NuOrb-Ticket": t["ticket"]}).json()["output"],
                             ev[-1]["output"])
            t2 = lauf("Wer bist du?", session_id=t["session_id"], session_ticket=t["session_ticket"])
            self.assertEqual(t2["session_id"], t["session_id"])

            # Freigabekarte: der echte Server hält an, bis genau diese Karte beantwortet ist
            t = lauf("Lösche den alten Ordner")
            with uvicorn_server(adm.app) as panel:
                conn = http.client.HTTPConnection("127.0.0.1", panel, timeout=20)
                conn.request("GET", f"/api/orb/runs/{t['run_id']}/events",
                             headers={"Cookie": f"nuorb_sess={c.cookies['nuorb_sess']}", "X-NuOrb-Ticket": t["ticket"]})
                r = conn.getresponse()
                alle = []
                while not alle or alle[-1]["event"] != "run.completed":
                    zeile = r.readline().decode()
                    self.assertTrue(zeile, f"Strom zu früh zu Ende: {alle}")
                    if not zeile.startswith("data:"):
                        continue
                    alle.append(json.loads(zeile[5:]))
                    if alle[-1]["event"] == "approval.request":
                        k = alle[-1]
                        body = {"ticket": t["ticket"], "choice": "once", "request_id": k["panel"]["request_id"],
                                "execution_generation": k["panel"]["execution_generation"], "approval_ticket": k["panel"]["ticket"]}
                        a = c.post(f"/api/orb/runs/{t['run_id']}/approval", json=body)
                        self.assertEqual((a.status_code, a.json()), (200, {"ok": True, "choice": "once"}))
                conn.close()
            self.assertEqual([e["event"] for e in alle].count("approval.request"), 1)
            self.assertIn("approval.responded", [e["event"] for e in alle])

            t = lauf("Lösche noch etwas")
            s = c.post(f"/api/orb/runs/{t['run_id']}/stop", json={"ticket": t["ticket"]})
            self.assertEqual(s.json(), {"ok": True, "gone": False})
            self.assertEqual(ereignisse(t)[-1]["event"], "run.cancelled")


class Einbau(unittest.TestCase):
    def test_httpx_nur_mit_festen_einstellungen(self):
        src = (APP / "panel_chat.py").read_text(encoding="utf-8")
        rufe = [n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Call) and ast.unparse(n.func).startswith("httpx.")]
        clients = [n for n in rufe if ast.unparse(n.func) in ("httpx.AsyncClient", "httpx.Client")]
        self.assertEqual({ast.unparse(n.func) for n in rufe}, {"httpx.AsyncClient", "httpx.Timeout"})
        self.assertEqual(len(clients), 1)
        kw = {k.arg: getattr(k.value, "value", None) for k in clients[0].keywords}
        self.assertEqual((kw["trust_env"], kw["follow_redirects"]), (False, False))
        for verboten in ("request.query_params", "verify=False", "set_cookie", "request.url"):
            self.assertNotIn(verboten, src)

    def test_im_panel_eingehaengt(self):
        t = (APP / "admin_main.py").read_text(encoding="utf-8")
        self.assertIn("*panel_chat.install(adm, jc)", t)
        self.assertRegex(t, r'PARTS = .*"orb-panel"')


if __name__ == "__main__":
    unittest.main()


# ------------------------------------------------------------------ Sprache (Auftrag 010)
FFMPEG = shutil.which("ffmpeg")
AUDIO = T / "audio"


def aufnahme(name: str, *args: str, sekunden: float = 1.5) -> bytes:
    """Echte Aufnahme mit ffmpeg: Sinuston (Sprache gibt es im Test nicht), Format wie im Browser."""
    AUDIO.mkdir(exist_ok=True)
    ziel = AUDIO / name
    if not ziel.exists():
        subprocess.run([str(FFMPEG), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        f"sine=frequency=440:sample_rate=48000:duration={sekunden}", *args, str(ziel)], check=True, timeout=60)
    return ziel.read_bytes()


class SprachGrenzen(unittest.TestCase):
    """Ohne ffmpeg: Zuordnung je Anmeldung, Rate, fehlender Decoder, Quelltext."""

    def br(self):
        return pc.Bridge(lambda: "http://127.0.0.1:1", lambda: T / "internal.token", plain=lambda: True)

    def test_eine_erkennung_je_anmeldung_und_rate(self):
        br, uhr = self.br(), [100.0]
        with br.stt_slot("a", lambda: uhr[0]):
            with self.assertRaises(pc.BridgeError) as cm, br.stt_slot("a", lambda: uhr[0]):
                pass
            self.assertEqual((cm.exception.status, cm.exception.code), (429, "busy"))
            with br.stt_slot("b", lambda: uhr[0]):     # andere Anmeldung: eigene Grenze
                pass
        self.assertEqual(br.hearing, set())
        for _ in range(pc.STT_PER_MIN - 1):
            with br.stt_slot("a", lambda: uhr[0]):
                pass
        with self.assertRaises(pc.BridgeError), br.stt_slot("a", lambda: uhr[0]):
            pass
        uhr[0] += 61                                    # eine Minute später wieder frei
        with br.stt_slot("a", lambda: uhr[0]):
            pass
        self.assertEqual(set(br.heard), {"a"})          # alte Einträge anderer Anmeldungen sind weg
        with self.assertRaises(RuntimeError), br.stt_slot("c", lambda: uhr[0]):
            raise RuntimeError                         # auch ein Fehler gibt den Platz frei
        self.assertEqual(br.hearing, set())

    def test_kennung_der_datei_passt_zum_format(self):
        br = self.br()
        for kind, blob in (("audio/webm", b"OggS" + b"\0" * 40), ("audio/ogg", b"\x1aE\xdf\xa3" + b"\0" * 40),
                           ("audio/mp4", b"RIFF" + b"\0" * 40), ("audio/webm", b"\x1aE\xdf"), ("audio/ogg", b"")):
            with self.assertRaises(pc.BridgeError) as cm:
                asyncio.run(br.decode(blob, kind))
            self.assertEqual((cm.exception.status, cm.exception.code), (400, "bad_audio"), kind)

    def test_ohne_ffmpeg_ehrlicher_fehler(self):
        with mock.patch.object(pc.shutil, "which", return_value=None), self.assertRaises(pc.BridgeError) as cm:
            asyncio.run(self.br().decode(b"OggS" + b"\0" * 40, "audio/ogg"))
        self.assertEqual((cm.exception.status, cm.exception.code), (503, "no_decoder"))

    def test_quelltext(self):
        code = (APP / "panel_chat.py").read_text(encoding="utf-8")
        dec = code[code.index("    async def decode("):code.index("    @staticmethod\n    def wav(")]
        for teil in ('"-protocol_whitelist", "pipe"', '"-f", demux', '"-i", "pipe:0"', '"-map", "0:a:0"', "start_new_session=True",
                     "stderr=asyncio.subprocess.DEVNULL", "proc.kill()"):
            self.assertIn(teil, dec)
        self.assertNotIn("shell=True", code)
        for teil in ("tempfile", "write_bytes", "open(", "print(f\"{text", "audit(request, f\"Orb panel: speech"):
            self.assertNotIn(teil, code)               # Aufnahmen und erkannter Text werden nirgends abgelegt
        stt = code[code.index("    async def stt("):code.index("    return [")]
        self.assertLess(stt.index("br.stt_slot(owner)"), stt.index("await read(request, MAX_AUDIO_IN)"))
        self.assertLess(stt.index("await br.decode("), stt.index('br.json("POST", "/api/stt"'))


@unittest.skipUnless(FFMPEG, "ffmpeg nicht installiert: echte Aufnahmen nur mit ffmpeg")
class Sprache(Basis):
    """Echte Aufnahmen in den Formaten des Browsers, echtes ffmpeg, Ersatz nur für die Oberfläche (Spracherkennung)."""

    def stt(self, blob: bytes, kind: str, c: TestClient | None = None):
        return (c or self.c).post("/api/orb/stt", content=blob, headers={"Content-Type": kind})

    def test_formate_des_browsers(self):
        self.o.json("POST", "/api/stt", {"text": "Hallo NuOrb"})
        for name, kind, args in (("a.webm", "audio/webm;codecs=opus", ("-c:a", "libopus", "-b:a", "32k")),
                                 ("a.ogg", "audio/ogg", ("-c:a", "libopus", "-b:a", "32k")),
                                 ("a.m4a", "audio/mp4", ("-c:a", "aac", "-b:a", "64k"))):
            self.o.seen.clear()
            r = self.stt(aufnahme(name, *args), kind)
            self.assertEqual((r.status_code, r.json()), (200, {"text": "Hallo NuOrb"}), name)
            body = self.o.seen[-1]["b"]
            self.assertIn(b'filename="aufnahme.wav"', body)
            wav = body[body.index(b"RIFF"):]
            self.assertEqual(wav[8:16], b"WAVEfmt ")
            rate, = struct.unpack("<I", wav[24:28])
            laenge, = struct.unpack("<I", wav[40:44])
            self.assertEqual(rate, 16000)
            self.assertAlmostEqual(laenge / 32000, 1.5, delta=0.1, msg=name)
            self.assertNotIn(aufnahme(name, *args)[:64], body)   # die Aufnahme selbst geht nicht weiter

    def test_manipulierte_und_zu_lange_aufnahmen(self):
        self.o.json("POST", "/api/stt", {"text": "nie"})
        echt = aufnahme("b.webm", "-c:a", "libopus")
        faelle = [
            (echt, "audio/ogg", 400),                                  # Format falsch angegeben
            (echt[:4] + os.urandom(3000), "audio/webm", 400),          # richtige Kennung, sonst Müll
            (echt[:60], "audio/webm", 400),                            # abgeschnitten
            (aufnahme("v.webm", "-f", "lavfi", "-i", "testsrc=size=64x64:rate=5:duration=1.5", "-map", "1:v", "-c:v", "libvpx",
                      sekunden=1.5), "audio/webm", 400),               # nur Bild, kein Ton
            (aufnahme("lang.ogg", "-c:a", "libopus", "-b:a", "6k", sekunden=40), "audio/ogg", 413),
        ]
        for blob, kind, status in faelle:
            r = self.stt(blob, kind)
            self.assertEqual(r.status_code, status, (kind, len(blob), r.text))
            self.assertIn(r.json()["code"], ("bad_audio", "too_long"))
            self.assertNotIn("ffmpeg", r.text)
        self.assertEqual([x for x in self.o.seen if x["p"] == "/api/stt"], [])

    def test_sehr_kurz_ist_keine_sprache(self):
        r = self.stt(aufnahme("kurz.ogg", "-c:a", "libopus", sekunden=0.1), "audio/ogg")
        self.assertEqual((r.status_code, r.json()), (200, {"text": ""}))
        self.assertEqual(self.o.seen, [])

    def test_anmeldung_csrf_und_fremde_sitzung(self):
        self.o.json("POST", "/api/stt", {"text": "x"})
        blob = aufnahme("c.webm", "-c:a", "libopus")
        for c, status in ((self.client(None), 401), (self.client("falsch"), 401), (self.client(self.cookie, **{"X-NuOrb": "0"}), 403),
                          (self.client(self.cookie, Origin="https://boese.example"), 403)):
            self.assertEqual(self.stt(blob, "audio/webm", c).status_code, status)
        self.assertEqual(self.o.seen, [])
        abgemeldet = adm.new_session("172.16.0.60")
        adm.SESSIONS.pop(hashlib.sha256(abgemeldet.encode()).hexdigest(), None)
        self.assertEqual(self.stt(blob, "audio/webm", self.client(abgemeldet)).status_code, 401)
        self.assertEqual(self.stt(blob, "audio/webm").status_code, 200)

    def test_parallel_nur_eine_je_anmeldung(self):
        langsam = threading.Event()

        def a(h):                  # den Körper hat die Ersatz-Oberfläche schon gelesen
            langsam.wait(10)
            h.send_response(200)
            h.send_header("Content-Type", "application/json")
            h.end_headers()
            h.wfile.write(b'{"text": "eins"}')
        self.o.antworten[("POST", "/api/stt")] = a
        blob = aufnahme("d.webm", "-c:a", "libopus")
        with uvicorn_server(adm.app) as port:
            def post():
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
                c.request("POST", "/api/orb/stt", blob, {"Cookie": f"nuorb_sess={self.cookie}", "X-NuOrb": "1",
                                                         "Content-Type": "audio/webm"})
                r = c.getresponse()
                return r.status, r.read()
            erg: list = []
            t = threading.Thread(target=lambda: erg.append(post()))
            t.start()
            for _ in range(100):
                if any(x["p"] == "/api/stt" for x in self.o.seen):
                    break
                time.sleep(0.05)
            zweite = post()
            langsam.set()
            t.join(20)
        self.assertEqual((zweite[0], json.loads(zweite[1])["code"]), (429, "busy"))
        self.assertEqual(erg[0], (200, b'{"text":"eins"}'))
