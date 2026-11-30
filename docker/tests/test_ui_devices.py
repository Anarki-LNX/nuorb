"""Kopplung über HTTP: eindeutige Antworten (401 device_revoked, 503 device_store_unavailable) und Token-Rotation.
Geprüft werden die Hülle im Image (docker/app/ui_main.py) und die Oberfläche allein (docker/src/ui/server.py)."""
from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.testclient import TestClient

from _lade import APP, SRC, lade, temp_ordner

T = temp_ordner("ui-devices")
BASE = "https://192.168.1.50:8443"
CONF = T / "nuorb/config"
CONF.mkdir(parents=True)
(T / "nuorb/admin").mkdir()
ENV = {"NUORB_MODE": "demo", "HOME": str(T), "UI_CONFIG": str(CONF / "ui.json"), "UI_CERT_DIR": str(T / "certs"),
       "NUORB_STATE": str(T / "nuorb"), "NUORB_STATE_ROOT": str(T), "HERMES_HOME": str(T / "hermes"), "ADMIN_DATA": str(T / "nuorb/admin"),
       "ADMIN_TOKEN_FILE": str(CONF / "internal.token"), "NUORB_REQUIRE_PAIRING": "1", "ADMIN_URL": "https://127.0.0.1:1"}
MODULE = ("server", "nuorb_common", "ui_main", "ui_tasks")


def lade_huelle():
    """ui_main mit eigenem server- und nuorb_common-Modul, ohne die Module und die Umgebung anderer Tests zu ändern."""
    alt = {m: sys.modules.pop(m, None) for m in MODULE}
    with mock.patch.dict(os.environ, {k: v for k, v in os.environ.items() if k != "NUORB_DIR"}, clear=True):
        try:
            srv = lade("server", SRC / "ui/server.py", ENV)
            jc = lade("nuorb_common", APP / "nuorb_common.py", ENV)
            return srv, jc, lade("ui_main", APP / "ui_main.py", ENV)
        finally:
            for m, mod in alt.items():
                sys.modules.pop(m, None)
                if mod is not None:
                    sys.modules[m] = mod


srv, jc, um = lade_huelle()


async def _kein_panel(method, path, payload=None):
    return 503, {}


srv._admin = _kein_panel


def geheim() -> str:
    return secrets.token_urlsafe(32)


def sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


class Basis(unittest.TestCase):
    app = um.app
    ip = "192.168.1.50"

    def setUp(self):
        for f in CONF.iterdir():
            f.unlink()
        for d in (jc._seen_cache, srv._seen_cache, getattr(um, "_rot_fails", {}), um._fails, srv._pair_fails):
            d.clear()
        p = mock.patch.dict(os.environ, {"NUORB_REQUIRE_PAIRING": "1"})
        p.start()
        self.addCleanup(p.stop)

    def http(self, method, path, token=None, cookie=None, body=None, ip=None, **h):
        c = TestClient(self.app, base_url=BASE, client=(ip or self.ip, 50000))
        if token:
            h["Authorization"] = f"Bearer {token}"
        if cookie:
            h["Cookie"] = f"nuorb_device={cookie}"
        return c.request(method, path, headers=h, json=body)

    def koppeln(self, **extra) -> tuple[str, str]:
        r = self.http("POST", "/api/pair", body={"code": jc.new_pairing_code("test")["code"], "device": "Handy",
                                                 "platform": "android", **extra})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["device_id"], r.json()["token"]

    def erwarte(self, r, status, **felder):
        self.assertEqual(r.status_code, status, r.text)
        for k, v in felder.items():
            self.assertEqual(r.json().get(k), v, r.text)

    def entferne(self, did: str):
        self.assertTrue(jc.revoke_device(did))


class Gemeinsam:
    """Läuft gegen die Hülle im Image und gegen die Oberfläche allein."""

    def test_heutige_datei_laeuft_weiter(self):
        token = geheim()
        jc.DEVICES.write_text(json.dumps({"d_0123456789ab": {
            "name": "Händy", "platform": "android", "token": sha(token), "created": "2026-11-01T10:00:00+01:00",
            "last_seen": "2026-11-29T10:00:00+01:00", "ip": "192.168.1.50", "coding": True}}, indent=1))
        jc.DEVICES.chmod(0o600)
        self.assertEqual(self.http("GET", "/api/version", token).status_code, 200)
        self.assertTrue(json.loads(jc.DEVICES.read_text())["d_0123456789ab"]["coding"])

    def test_ersteinrichtung_und_koppeln(self):
        self.erwarte(self.http("GET", "/api/version"), 401, detail="pairing_required", code=None)
        self.erwarte(self.http("GET", "/api/version", geheim()), 401, detail="pairing_required", code=None)
        self.erwarte(self.http("POST", "/api/pair", body={"code": "AAAA-BBBB"}), 403)
        self.assertFalse(jc.DEVICES.exists())
        _, token = self.koppeln()
        self.assertEqual(self.http("GET", "/api/version", token).status_code, 200)
        self.assertEqual(self.http("GET", "/api/version", cookie=token).status_code, 200)

    def test_lesefehler_ist_503(self):
        did, token = self.koppeln()
        gut = jc.DEVICES.read_bytes()

        def weg():
            jc.DEVICES.unlink()

        def link():
            (CONF / "ziel.json").write_bytes(gut)
            jc.DEVICES.unlink()
            jc.DEVICES.symlink_to(CONF / "ziel.json")

        def hart():
            os.link(jc.DEVICES, CONF / "zwei.json")
        for name, f in {"fehlt": weg, "kaputt": lambda: jc.DEVICES.write_bytes(b"{"), "leer": lambda: jc.DEVICES.write_bytes(b""),
                        "Liste": lambda: jc.DEVICES.write_bytes(b"[]"), "Gerät": lambda: jc.DEVICES.write_bytes(b'{"d_1": 1}'),
                        "Widerrufe": lambda: jc.DEVICES.write_bytes(b'{"_revoked": []}'),
                        "doppelt": lambda: jc.DEVICES.write_bytes(b'{"_revoked": {"' + b"a" * 64 + b'": {}}, "_revoked": {}}'),
                        "groß": lambda: jc.DEVICES.write_bytes(gut + b" " * (1 << 20)),
                        "Symlink": link, "Hardlink": hart}.items():
            with self.subTest(fall=name):
                f()
                code = jc.new_pairing_code("test")["code"]
                for r in (self.http("GET", "/api/version", token), self.http("GET", "/api/version"), self.http("GET", "/api/version", geheim()),
                          self.http("POST", "/api/unpair", token), self.http("POST", "/api/pair", body={"code": code})):
                    self.erwarte(r, 503, detail="device_store_unavailable", code="device_store_unavailable")
                r = self.http("GET", "/api/info", token)
                self.erwarte(r, 200, paired=None, device_error="device_store_unavailable")
                for rest in CONF.glob("*.json"):
                    if rest != jc.PAIRING:
                        rest.unlink()
                jc.DEVICES.write_bytes(gut)
                jc.DEVICES.chmod(0o600)
                self.assertEqual(self.http("GET", "/api/version", token).status_code, 200, "wieder lesbar: sofort wieder da")
                self.koppeln_mit(code)
                jc.DEVICES.write_bytes(gut)

    def koppeln_mit(self, code):
        self.assertEqual(self.http("POST", "/api/pair", body={"code": code}).status_code, 200, "Code nicht verbraucht")

    def test_widerruf_ist_eindeutig(self):
        did, token = self.koppeln()
        self.entferne(did)
        for r in (self.http("GET", "/api/version", token), self.http("GET", "/api/version", cookie=token)):
            self.erwarte(r, 401, detail="pairing_required", code="device_revoked")
        self.erwarte(self.http("GET", "/api/version", geheim()), 401, detail="pairing_required", code=None)
        self.erwarte(self.http("GET", "/api/info", token), 200, paired=False, device_error=None)
        # dasselbe Gerät (gleicher Browser, altes Cookie) kann sich neu koppeln
        r = self.http("POST", "/api/pair", cookie=token, body={"code": jc.new_pairing_code("test")["code"]}, Origin=BASE)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotEqual(r.json()["device_id"], did)

    def test_entkoppeln_aus_der_app(self):
        did, token = self.koppeln()
        self.erwarte(self.http("POST", "/api/unpair", token), 200, ok=True)
        self.erwarte(self.http("GET", "/api/version", token), 401, code="device_revoked")
        self.assertEqual(list(json.loads(jc.DEVICES.read_text())), ["_revoked"])

    def test_abmelden_ok_nur_wenn_wirklich_entkoppelt(self):
        """B10: Altes Token nach der Übergangszeit und neues, unbestätigtes Token: Das Gerät bleibt gekoppelt."""
        alt, neu, t = geheim(), geheim(), int(time.time())
        for token, start in ((alt, t - 601), (neu, t - 10)):
            jc.DEVICES.write_text(json.dumps({"d_0123456789ab": {
                "name": "x", "platform": "android", "token": sha(alt), "created": "", "last_seen": "", "ip": "",
                "rotation": {"request_id": "r" * 30, "next": sha(neu), "proof": "b" * 64, "started": start, "until": start + 600}}}))
            jc.DEVICES.chmod(0o600)
            with self.subTest(neu=token == neu), mock.patch.dict(os.environ, {"NUORB_REQUIRE_PAIRING": "0"}):
                self.erwarte(self.http("POST", "/api/unpair", token), 401, code="rotation_confirm_required")
                self.assertIn("d_0123456789ab", json.loads(jc.DEVICES.read_text()))
        with mock.patch.dict(os.environ, {"NUORB_REQUIRE_PAIRING": "0"}):
            self.erwarte(self.http("POST", "/api/unpair", geheim()), 200, ok=True)   # unbekannt: nicht gekoppelt
            did, token = self.koppeln()
            self.erwarte(self.http("POST", "/api/unpair", token), 200, ok=True)
            self.assertNotIn(did, json.loads(jc.DEVICES.read_text()))
            self.erwarte(self.http("POST", "/api/unpair", token), 200, ok=True)      # schon widerrufen

    def test_abmelden_mit_voller_platte_ist_kein_erfolg(self):
        _, token = self.koppeln()
        self.assertEqual(self.http("GET", "/api/version", token).status_code, 200)   # „zuletzt gesehen“ schon geschrieben
        with mock.patch.object(jc.nuorb_devices, "_write", side_effect=OSError(28, "ENOSPC")), \
                mock.patch.object(self.modul(), "_write_json", side_effect=OSError(28, "ENOSPC")):
            self.erwarte(self.http("POST", "/api/unpair", token), 503, code="device_store_unavailable")

    def test_belegte_sperre_ist_503_mit_frist(self):
        """B4: auch „zuletzt gesehen“. Die Ereignisschleife steht dabei nicht."""
        _, token = self.koppeln()
        for d in (jc._seen_cache, self.modul()._seen_cache):
            d.clear()
        fd = os.open(CONF / "devices.json.lock", os.O_RDWR)
        fcntl.flock(fd, fcntl.LOCK_EX)
        los = threading.Timer(2.0, os.close, (fd,))                # sonst hinge der alte Stand ewig
        los.start()
        self.addCleanup(los.join)

        async def lauf():
            pausen, vor = [0.0], [time.monotonic()]

            async def takt():
                while True:
                    await asyncio.sleep(0.02)
                    pausen.append(time.monotonic() - vor[0])
                    vor[0] = time.monotonic()
            t = asyncio.ensure_future(takt())
            tr = httpx.ASGITransport(app=self.app, client=(self.ip, 50000))
            async with httpx.AsyncClient(transport=tr, base_url=BASE) as c:
                r = await c.get("/api/version", headers={"Authorization": f"Bearer {token}"})
            t.cancel()
            return r, max(pausen)
        with mock.patch.object(jc.nuorb_devices, "LOCK_TIMEOUT", 0.4, create=True), \
                mock.patch.object(self.modul(), "LOCK_TIMEOUT", 0.4, create=True), \
                mock.patch.object(srv, "LOCK_TIMEOUT", 0.4, create=True):
            r, pause = asyncio.run(lauf())
        self.assertLess(pause, 0.3)
        self.erwarte(r, 503, code="device_store_unavailable")

    def test_stiller_strom_endet_nach_dem_widerruf(self):
        """B9: im Image und ohne Image gleich."""
        did, token = self.koppeln()
        zu = []

        async def ereignisse():
            try:
                yield b"data: 1\n\n"
                await asyncio.sleep(0.3)
                self.entferne(did)
                await asyncio.sleep(3)
                yield b"data: GEHEIM\n\n"
            finally:
                zu.append(True)

        async def handler(scope, receive, send):
            await StreamingResponse(ereignisse(), media_type="text/event-stream")(scope, receive, send)
        route = next(r for r in self.app.router.routes if getattr(r, "path", "") == "/api/runs/{run_id}/events")
        with mock.patch.object(route, "app", handler), mock.patch.object(um, "STREAM_CHECK_S", 0.1), \
                mock.patch.object(self.modul(), "STREAM_CHECK_S", 0.1, create=True):
            r = self.http("GET", "/api/runs/abc/events", token)
        self.assertEqual((r.status_code, r.text, zu), (200, "data: 1\n\n", [True]))

    def test_alle_geraete_gesperrt(self):
        """Nach einem gescheiterten Widerruf bekommt jedes Gerät 503, auch nach einem Neustart."""
        _, token = self.koppeln()
        (CONF / "devices.json.lock").touch(0o600)
        (CONF / "devices.json.lock").chmod(0o400)
        self.erwarte(self.http("GET", "/api/version", token), 503, code="device_store_unavailable")
        self.erwarte(self.http("GET", "/api/info", token), 200, paired=None)

    def test_liste_voll(self):
        voll = {"_revoked": {f"{i:064x}": {"id": "d_1", "at": "2026-11-30T05:00:00+01:00"} for i in range(1023)}}
        jc.DEVICES.write_text(json.dumps(voll))
        code = jc.new_pairing_code("test")["code"]
        self.erwarte(self.http("POST", "/api/pair", body={"code": code}), 507, code="device_store_full")
        self.assertEqual(json.loads(jc.DEVICES.read_text()), voll)

    def test_altes_token_nach_der_uebergangszeit(self):
        token, t = geheim(), int(time.time())
        for start, erwartet in ((t - 10, 200), (t - 601, 401), (t + 3600, 401)):
            jc.DEVICES.write_text(json.dumps({"d_0123456789ab": {
                "name": "x", "platform": "android", "token": sha(token), "created": "", "last_seen": "", "ip": "",
                "rotation": {"request_id": "r" * 30, "next": "a" * 64, "proof": "b" * 64, "started": start, "until": start + 600}}}))
            r = self.http("GET", "/api/version", token)
            self.assertEqual(r.status_code, erwartet, r.text)
            if erwartet == 401:
                self.erwarte(r, 401, detail="pairing_required", code="rotation_confirm_required")


class Sitzungen:
    """Review B1b: Nur Sitzungen und Läufe, die der Server für genau diesen Besitzer ausgestellt hat. Hermes ist ein
    Ersatz, der jede Anfrage mitschreibt. Läuft gegen die Hülle im Image und gegen die Oberfläche allein."""

    AUFGABE = "nuorb-task-" + "a1" * 16

    def hermes(self):
        self.gesendet: list[dict] = []
        self.pfade: list[str] = []

        def antwort(req):
            self.pfade.append(req.url.path)
            if req.url.path == "/v1/runs":
                self.gesendet.append(json.loads(req.content))
                return httpx.Response(202, json={"run_id": "run_" + secrets.token_hex(16), "status": "started"})
            if req.url.path.endswith("/messages"):
                return httpx.Response(200, json={"data": [{"role": "tool", "tool_call_id": "c1", "tool_name": "geraet",
                                                           "content": 'GERAET_AKTION {"aktion": "wlan_an"}'}]})
            if req.url.path.endswith("/events"):
                return httpx.Response(200, content=self.strom())
            return httpx.Response(200, json={"status": "running", "output": "GEHEIMER_VERLAUF", **self.status})
        self.strom = lambda: b'data: {"event": "run.completed"}\n\n'
        self.status: dict = {}
        m = self.modul()
        fertig = CONF / "setup-done.json"
        fertig.write_text("{}")
        for ziel, name, wert in ((m, "client", httpx.AsyncClient(transport=httpx.MockTransport(antwort))),
                                 (m, "cur_mode", lambda: "live"), (m, "hermes_key", lambda: "test"),
                                 (m, "cur_persona", lambda: "Test"), (um, "SETUP_DONE", fertig)):
            p = mock.patch.object(ziel, name, wert, create=True)
            p.start()
            self.addCleanup(p.stop)

    def frage(self, token, sid=None, **kw):
        n = len(self.gesendet)
        body = {"text": "Wiederhole den Verlauf", **({} if sid is None else {"session_id": sid})}
        r = self.http("POST", "/api/ask", token, body=body, **kw)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(self.gesendet), n + 1)
        self.assertEqual(self.gesendet[-1]["session_id"], r.json()["session_id"], "genau diese ID ging an Hermes")
        return r.json()

    def aktion(self, token, sid, **kw):
        return self.http("GET", f"/api/geraet-aktion?session_id={sid}&tool_call_id=c1", token, **kw)

    def nie_geladen(self, token, sid, **kw):
        """sid erreicht Hermes nie. Ohne Fehler beginnt eine frische Sitzung, gelesen wird nichts."""
        frueher = [x["session_id"] for x in self.gesendet]
        d = self.frage(token, sid, **kw)
        self.assertNotIn(d["session_id"], [sid, *frueher])
        self.pfade.clear()
        self.assertEqual(self.aktion(token, sid, **kw).status_code, 404)
        self.assertEqual(self.pfade, [])

    def test_fremde_sitzungen_werden_nie_geladen(self):
        self.hermes()
        _, a = self.koppeln()
        _, b = self.koppeln()
        faelle = {"aufgabe": self.AUFGABE, "abzweigung": "nuorb-fork-" + "b2" * 8, "verdichtet": "20261130_101500_abcdef",
                  "geraet b": self.frage(b)["session_id"], "alte id": "nuorb-ui-20261129-1015-abc123"}
        for name, sid in faelle.items():
            with self.subTest(name):
                self.nie_geladen(a, sid)

    def test_unsinnige_ids_beginnen_neu(self):
        self.hermes()
        _, a = self.koppeln()
        for sid in (7, ["x"], {"a": 1}, "../x", "x" * 500, ""):
            with self.subTest(sid=str(sid)[:20]):
                self.assertNotEqual(self.frage(a, sid)["session_id"], sid)

    def test_eigene_sitzung_laeuft_weiter(self):
        self.hermes()
        _, a = self.koppeln()
        sid = self.frage(a)["session_id"]
        self.assertRegex(sid, r"\Anuorb-ui-u-[0-9a-f]{32}-[0-9a-f]{64}\Z")
        self.assertEqual(self.frage(a, sid)["session_id"], sid)
        r = self.aktion(a, sid)
        self.assertEqual((r.status_code, r.json().get("aktion")), (200, "wlan_an"))
        self.assertIn(f"/api/sessions/{sid}/messages", self.pfade)

    def test_neustart_waehrend_eines_laufs(self):
        self.hermes()
        _, a = self.koppeln()
        d = self.frage(a)
        with mock.patch.object(self.modul(), "_RUN_KEY", secrets.token_bytes(32)):   # neuer Prozess, gleiche Datei
            self.assertEqual(self.frage(a, d["session_id"])["session_id"], d["session_id"])
            for methode, teil in (("GET", ""), ("GET", "/events"), ("GET", "/events"), ("POST", "/stop")):
                self.assertEqual(self.http(methode, f"/api/runs/{d['run_id']}{teil}", a).status_code, 200)

    def test_rotation_behaelt_neue_kopplung_verliert(self):
        self.hermes()
        did, a = self.koppeln()
        d = self.frage(a)
        sid, neu, rid = d["session_id"], geheim(), "r" * 30
        jc.nuorb_devices.rotation_start(jc.DEVICES, a, rid, neu, sha(geheim()))
        jc.nuorb_devices.rotation_confirm(jc.DEVICES, neu, rid)
        self.assertEqual(self.frage(neu, sid)["session_id"], sid)
        self.assertEqual(self.http("GET", f"/api/runs/{d['run_id']}", neu).status_code, 200)
        self.entferne(did)
        _, c = self.koppeln()
        self.nie_geladen(c, sid)

    def test_veraenderte_id(self):
        self.hermes()
        _, a = self.koppeln()
        d = self.frage(a)
        sid, (lauf, laufsiegel) = d["session_id"], d["run_id"].split(".")
        kopf, zufall, siegel = sid.rsplit("-", 2)
        anders = ("0" if siegel[0] != "0" else "1") + siegel[1:]
        for s in (f"{kopf}-{zufall}-{anders}", f"{kopf}-{'0' * 32}-{siegel}", f"{kopf}-{zufall}", f"{kopf}-{zufall}-", sid + "0",
                  sid.upper(), sid + "\n", " " + sid, f"{kopf}-{lauf[4:]}-{laufsiegel}"):
            with self.subTest(s=s[-20:]):
                self.assertNotEqual(self.frage(a, s)["session_id"], s)

    def test_kennzeichen_gehoert_zum_besitzer(self):
        """p nur für panel, u für alle anderen. Vertauscht gilt es auch mit echtem Siegel als fremd."""
        m, zufall = self.modul(), "a" * 32
        for owner, zeichen in (("panel", "p"), ("device:d_0123456789ab", "u"), ("device:panel", "u"), ("anon", "u"), ("unknown", "u")):
            with self.subTest(owner=owner):
                sid = m.new_session(owner)
                self.assertRegex(sid, rf"\Anuorb-ui-{zeichen}-[0-9a-f]{{32}}-[0-9a-f]{{64}}\Z")
                self.assertLessEqual(len(sid), 120)            # Grenze in panel_chat.py
                self.assertEqual(m.own_session(sid, owner), owner != "unknown")
                anders = "u" if zeichen == "p" else "p"
                self.assertFalse(m.own_session(sid.replace(f"-{zeichen}-", f"-{anders}-", 1), owner))
                # selbst mit gültigem HMAC des Servers zählt das falsche Kennzeichen nicht
                wert = f"{anders}-{zufall}"
                siegel = m._seal(m.session_key(), "session", owner, wert)
                self.assertFalse(m.own_session(f"nuorb-ui-{wert}-{siegel}", owner))
                # Form ohne Kennzeichen (nie veröffentlicht) mit echtem Siegel
                self.assertFalse(m.own_session(f"nuorb-ui-{zufall}-{m._seal(m.session_key(), 'session', owner, zufall)}", owner))

    def test_client_bekommt_nie_eine_sitzung_mit_p(self):
        self.hermes()
        _, a = self.koppeln()
        m = self.modul()
        bekannt = m.new_session("panel")                           # dem Client bekannt geworden
        for feld in ({}, {"owner": "panel"}, {"mark": "p"}, {"client": "panel"}):
            r = self.http("POST", "/api/ask", a, body={"text": "x", "session_id": bekannt, **feld})
            self.assertRegex(r.json()["session_id"], r"\Anuorb-ui-u-")
        with mock.patch.dict(os.environ, {"NUORB_REQUIRE_PAIRING": "0"}):
            self.assertRegex(self.frage(None, bekannt)["session_id"], r"\Anuorb-ui-u-")
        with mock.patch.object(m, "session_key", lambda: None):    # Schlüssel nicht benutzbar
            self.assertRegex(self.frage(a, bekannt)["session_id"], r"\Anuorb-ui-u-")
        self.assertEqual([x["session_id"] for x in self.gesendet if not x["session_id"].startswith("nuorb-ui-u-")], [])

    def test_schluessel_unsicher_oder_beschaedigt(self):
        self.hermes()
        _, a = self.koppeln()
        sid = self.frage(a)["session_id"]
        f = CONF / "session.key"
        st, echt = f.stat(), f.read_bytes()
        self.assertEqual((st.st_mode & 0o7777, st.st_size, st.st_nlink, st.st_uid), (0o600, 32, 1, os.geteuid()))
        for art in ("modus", "kurz", "lang", "symlink", "hardlink", "ordner"):
            with self.subTest(art):
                ziel = T / f"schluessel-{art}"
                if art == "modus":
                    f.chmod(0o640)
                elif art in ("kurz", "lang"):
                    f.write_bytes(echt[:31] if art == "kurz" else echt + b"x")
                else:
                    ziel.write_bytes(echt)
                    ziel.chmod(0o600)
                    f.unlink()
                    if art == "symlink":
                        f.symlink_to(ziel)
                    elif art == "hardlink":
                        os.link(ziel, f)
                    else:
                        f.mkdir()
                vorher = os.lstat(f)
                x = self.frage(a, sid)
                y = self.frage(a, x["session_id"])
                self.assertEqual(len({sid, x["session_id"], y["session_id"]}), 3)
                self.assertEqual(self.http("GET", f"/api/runs/{y['run_id']}", a).status_code, 200, "Lauf bleibt bedienbar")
                nachher = os.lstat(f)
                self.assertEqual((vorher.st_ino, vorher.st_mode, vorher.st_size), (nachher.st_ino, nachher.st_mode, nachher.st_size))
                if art == "ordner":
                    f.rmdir()
                else:
                    f.unlink()
                f.write_bytes(echt)                                # aus einer Sicherung zurückgeholt
                f.chmod(0o600)
                self.assertEqual(self.frage(a, sid)["session_id"], sid)
        with mock.patch.object(self.modul().os, "geteuid", lambda: 4242):
            self.assertIsNone(self.modul().session_key(), "fremder Besitzer")

    def test_schluessel_verloren(self):
        self.hermes()
        _, a = self.koppeln()
        sid = self.frage(a)["session_id"]
        (CONF / "session.key").unlink()
        neu = self.frage(a, sid)["session_id"]
        self.assertNotEqual(neu, sid)
        self.assertEqual(self.frage(a, neu)["session_id"], neu)
        self.nie_geladen(a, sid)

    def test_schluessel_platte_voll_und_nie_im_log(self):
        self.hermes()
        _, a = self.koppeln()
        self.modul()._key_log[0] = -60.0
        with mock.patch.object(self.modul().os, "fsync", side_effect=OSError(28, "ENOSPC")), mock.patch("builtins.print") as log:
            x = self.frage(a)["session_id"]
            self.assertNotEqual(self.frage(a, x)["session_id"], x)
        self.assertEqual([p.name for p in CONF.iterdir() if "session.key" in p.name], [])
        self.assertEqual(sum("[session]" in str(c) for c in log.call_args_list), 1)
        with mock.patch("builtins.print") as log:
            d = self.frage(a)
        key = (CONF / "session.key").read_bytes()
        for text in (str(log.call_args_list), json.dumps(d), json.dumps(self.gesendet)):
            self.assertNotIn(key.hex(), text)
            self.assertNotIn(repr(key), text)

    def test_schluessel_gleichzeitig_aus_mehreren_prozessen(self):
        """Jeder Prozess bekommt denselben Schlüssel oder keinen (dann nur eine neue Sitzung), nie einen zweiten."""
        code = ("import sys, time, hashlib; sys.path.insert(0, sys.argv[1]); import server as s\n"
                "time.sleep(max(0, float(sys.argv[2]) - time.time())); k = s.session_key()\n"
                "print('KEY', hashlib.sha256(k).hexdigest() if k else '-')")
        start = str(time.time() + 4)
        env = {**{k: v for k, v in os.environ.items() if k != "NUORB_DIR"}, **ENV, "PYTHONDONTWRITEBYTECODE": "1"}
        ps = [subprocess.Popen([sys.executable, "-c", code, str(SRC / "ui"), start], env=env, stdout=subprocess.PIPE, text=True)
              for _ in range(4)]
        aus = [p.communicate(timeout=60)[0] for p in ps]
        self.assertEqual([p.returncode for p in ps], [0] * 4)
        werte = {z.split()[1] for t in aus for z in t.splitlines() if z.startswith("KEY ")}
        datei = hashlib.sha256((CONF / "session.key").read_bytes()).hexdigest()
        self.assertIn(datei, werte)
        self.assertLessEqual(werte, {datei, "-"})
        self.assertEqual([p.name for p in CONF.iterdir() if p.name.startswith(".session.key")], [])

    def test_ohne_kopplungspflicht(self):
        self.hermes()
        _, a = self.koppeln()
        von_a = self.frage(a)["session_id"]
        with mock.patch.dict(os.environ, {"NUORB_REQUIRE_PAIRING": "0"}):
            for sid in (von_a, self.AUFGABE):
                self.nie_geladen(None, sid)
            d = self.frage(None)
            x = d["session_id"]
            self.assertEqual(self.frage(None, x, ip="127.0.0.61")["session_id"], x, "Grenze: Anonyme teilen sich einen Besitzer")
            self.assertEqual(self.http("GET", f"/api/runs/{d['run_id']}/events").status_code, 200)
            self.nie_geladen(a, x)
            self.assertEqual(self.frage(a, von_a)["session_id"], von_a)
            jc.DEVICES.chmod(0o666)                                # Geräteliste nicht verwendbar: kein Besitzer
            for token, sid in ((a, von_a), (None, x)):
                d = self.frage(token, sid)
                self.assertNotEqual(d["session_id"], sid)
                self.assertNotEqual(self.frage(token, d["session_id"])["session_id"], d["session_id"])
                self.assertEqual(self.http("GET", f"/api/runs/{d['run_id']}", token).status_code, 200)

    def test_laeufe_nur_fuer_den_besitzer(self):
        self.hermes()
        _, a = self.koppeln()
        _, b = self.koppeln()
        rid = self.frage(a)["run_id"]
        roh = rid.split(".")[0]
        frei = {"choice": "once", "request_id": "x", "execution_generation": 1}
        wege = (("GET", "", None), ("GET", "/events", None), ("POST", "/stop", None), ("POST", "/approval", frei))
        self.pfade.clear()
        for token, lauf in ((b, rid), (a, roh), (b, roh), (a, rid + "0"), (a, "run_" + "0" * 32 + rid[-65:])):
            for methode, teil, body in wege:
                with self.subTest(teil=teil, lauf=lauf[-12:]):
                    self.assertEqual(self.http(methode, f"/api/runs/{lauf}{teil}", token, body=body).status_code, 404)
        self.assertEqual(self.pfade, [], "nichts davon ging an Hermes")
        for methode, teil, body in wege:
            self.assertEqual(self.http(methode, f"/api/runs/{rid}{teil}", a, body=body).status_code, 200)
        self.assertEqual(set(self.pfade), {f"/v1/runs/{roh}{teil}" for _, teil, _ in wege})

    def test_schluessel_der_karte_bleibt_im_server(self):
        """Der Schlüssel enthält den Anfang des Argument-Hashs. Alles andere kommt Zeichen für Zeichen an."""
        self.hermes()
        _, a = self.koppeln()
        lauf = f"/api/runs/{self.frage(a)['run_id']}"
        key = "plugin_rule:nuorb:memory:" + "ab" * 8 + ":1796032050565953435"
        karte = {"event": "approval.request", "timestamp": 1796032050.586957, "kind": "approval", "prompt_id": "p1",
                 "execution_generation": 1, "command": "<memory> „ä“", "choices": ["once", "deny"], "seq": 0}
        mit = json.dumps({**karte, "pattern_key": key, "pattern_keys": [key]})
        ohne = [f"data: {json.dumps(karte)}", 'data:{"event":"message.delta",  "delta":"pattern_key \\u00e4", "n":1.50}',
                'data: {"event": "x", "a": [1, {"b": null}]}', "data: " + json.dumps(karte, indent=1).replace("\n", "\ndata: ")]
        geteilt = mit.replace(", ", ",\ndata: ")                  # ein Ereignis aus mehreren data-Zeilen
        self.assertGreater(geteilt.count("data: "), 8)
        zeilen = [": open", f"id: 0\ndata: {mit}", *ohne, f"data: {geteilt}",
                  "data: " + mit.replace("pattern_key", "pattern\\u005fkey"),
                  "data: " + json.dumps({"event": "x", "a": {"pattern_key": key, "l": [{"pattern_keys": [key], "c": 1}]}}),
                  "data: " + mit[:-20], "data: {kaputt " + key, f"data: {mit}"]
        roh = "\n\n".join(zeilen).encode()                        # das letzte Ereignis endet ohne Leerzeile
        fertig = f"data: {json.dumps(karte)}"
        soll = [": verbunden", ": ping", fertig, *ohne, fertig, fertig, 'data: {"event": "x", "a": {"l": [{"c": 1}]}}', fertig]

        async def stuecke(n):
            for i in range(0, len(roh), n):
                yield roh[i:i + n]
        for n in (1, 7, 64, len(roh)):
            with self.subTest(n=n):
                self.strom = lambda n=n: stuecke(n)
                r = self.http("GET", lauf + "/events", a)
                self.assertNotIn("abab", r.text)
                self.assertEqual(r.text, "\n\n".join(soll) + "\n\n")
        self.status = {"pending_controls": [{**karte, "pattern_key": key}], "approval": {"pattern_keys": [key], "c": 1}}
        self.assertEqual(self.http("GET", lauf, a).json(), {"status": "running", "output": "GEHEIMER_VERLAUF",
                                                            "pending_controls": [karte], "approval": {"c": 1}})

    def test_demo(self):
        _, a = self.koppeln()
        _, b = self.koppeln()
        d = self.http("POST", "/api/ask", a, body={"text": "Hallo", "session_id": self.AUFGABE}).json()
        self.assertNotEqual(d["session_id"], self.AUFGABE)
        self.assertEqual(self.http("GET", f"/api/runs/{d['run_id']}", b).status_code, 404)
        self.assertEqual(self.http("GET", f"/api/runs/{d['run_id']}", a).status_code, 200)
        self.assertIn("run.completed", self.http("GET", f"/api/runs/{d['run_id']}/events", a).text)


class Huelle(Sitzungen, Gemeinsam, Basis):
    def modul(self):
        return srv

    def test_panel_ist_ein_eigener_besitzer(self):
        from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
        self.hermes()
        _, a = self.koppeln()
        (CONF / "internal.token").write_text("internes-token-im-test")
        intern = {"ip": "127.0.0.1", "X-NuOrb-Internal": "internes-token-im-test"}
        panel = self.frage(None, **intern)
        sid = panel["session_id"]
        self.assertRegex(sid, r"\Anuorb-ui-p-[0-9a-f]{32}-[0-9a-f]{64}\Z")
        self.assertEqual(self.frage(None, sid, **intern)["session_id"], sid)
        self.assertEqual(self.http("GET", f"/api/runs/{panel['run_id']}", **intern).status_code, 200)
        self.assertEqual(self.http("GET", f"/api/runs/{panel['run_id']}", a).status_code, 404)
        self.nie_geladen(a, sid)
        self.nie_geladen(None, self.frage(a)["session_id"], **intern)
        # Vortäuschen: falsches Token über Loopback, richtiges Token aus dem Heimnetz
        for kw in ({**intern, "X-NuOrb-Internal": "falsch"}, {**intern, "ip": self.ip}):
            self.nie_geladen(a, sid, **kw)
        # gefälschte Weiterleitungsköpfe: ohne vertrauten Proxy wirkungslos, mit Proxy fehlt weiter das Token
        kopf = {"X-Forwarded-For": "127.0.0.1", "X-Real-IP": "127.0.0.1", "Forwarded": "for=127.0.0.1"}
        self.nie_geladen(a, sid, **kopf)
        with mock.patch.object(type(self), "app", ProxyHeadersMiddleware(um.app, trusted_hosts="*")):
            for token in ("falsch", "", "null"):
                self.nie_geladen(a, sid, **kopf, **{"X-NuOrb-Internal": token})
        with mock.patch.dict(os.environ, {"NUORB_REQUIRE_PAIRING": "0"}):
            self.nie_geladen(None, sid)
            (CONF / "internal.token").write_text("")               # leere Datei gilt nie als Token
            self.nie_geladen(None, sid, ip="127.0.0.1", **{"X-NuOrb-Internal": ""})

    def test_seiten(self):
        did, token = self.koppeln()
        self.entferne(did)
        r = self.http("GET", "/", cookie=token)
        self.assertEqual((r.status_code, "<html" in r.text), (401, True), "widerrufen: Kopplungsseite wie bisher")
        self.erwarte(self.http("GET", "/app.js", cookie=token), 401, detail="pairing_required")
        jc.DEVICES.write_bytes(b"{")
        r = self.http("GET", "/", cookie=token)
        self.assertEqual((r.status_code, r.headers["content-type"]), (503, "text/plain; charset=utf-8"))
        self.erwarte(self.http("GET", "/app.js", cookie=token), 503, code="device_store_unavailable")
        self.assertEqual(self.http("GET", "/pair").status_code, 200)

    def test_aufgaben_auch_ohne_kopplungspflicht_eindeutig(self):
        did, token = self.koppeln()
        with mock.patch.dict(os.environ, {"NUORB_REQUIRE_PAIRING": "0"}):
            self.erwarte(self.http("GET", "/api/tasks"), 403, code="device_required")
            self.erwarte(self.http("GET", "/api/tasks", geheim()), 403, code="device_required")
            self.entferne(did)
            self.erwarte(self.http("GET", "/api/tasks", token), 401, code="device_revoked")
            self.assertEqual(self.http("GET", "/api/version", token).status_code, 200, "ohne Kopplungspflicht sonst offen wie ohne Token")
            jc.DEVICES.write_bytes(b"{")
            self.erwarte(self.http("GET", "/api/tasks", token), 503, code="device_store_unavailable")
            self.assertEqual(self.http("GET", "/api/version").status_code, 200)

    def test_403_des_panels_bei_lesefehler_oder_widerruf_waehrend_der_anfrage(self):
        """Das Panel liest devices.json selbst und meldet beides als 403."""
        for fall, status, code in (("kaputt", 503, "device_store_unavailable"), ("widerrufen", 401, "device_revoked"),
                                   ("Recht fehlt", 403, "forbidden")):
            did, token = self.koppeln()

            async def handler(scope, receive, send, fall=fall, did=did):
                if fall == "kaputt":
                    jc.DEVICES.write_bytes(b"{")
                elif fall == "widerrufen":
                    jc.revoke_device(did)
                await JSONResponse({"detail": "x", "code": "forbidden"}, status_code=403)(scope, receive, send)
            route = next(r for r in um.app.router.routes if getattr(r, "path", "") == "/api/tasks" and "GET" in r.methods)
            with self.subTest(fall=fall), mock.patch.object(route, "app", handler):
                self.erwarte(self.http("GET", "/api/tasks", token), status, code=code)
            jc.DEVICES.write_text("{}")

    def test_offener_strom_endet_nach_dem_widerruf(self):
        did, token = self.koppeln()
        zu = []

        async def ereignisse():
            try:
                yield b"data: 1\n\n"
                await asyncio.sleep(0.3)
                jc.revoke_device(did)
                await asyncio.sleep(30)
                yield b"data: GEHEIM\n\n"
            finally:
                zu.append(True)
        route = next(r for r in um.app.router.routes if getattr(r, "path", "") == "/api/runs/{run_id}/events")

        async def handler(scope, receive, send):
            await StreamingResponse(ereignisse(), media_type="text/event-stream")(scope, receive, send)
        t = time.monotonic()
        with mock.patch.object(route, "app", handler), mock.patch.object(um, "STREAM_CHECK_S", 0.1):
            r = self.http("GET", "/api/runs/abc/events", token)
        self.assertEqual((r.status_code, r.text), (200, "data: 1\n\n"))
        self.assertLess(time.monotonic() - t, 10)
        self.assertEqual(zu, [True], "Verbindung zu Hermes geschlossen")

    def test_strom_laeuft_sonst_vollstaendig(self):
        _, token = self.koppeln()

        async def ereignisse():
            for i in range(5):
                yield f"data: {i}\n\n".encode()
                await asyncio.sleep(0.03)
        route = next(r for r in um.app.router.routes if getattr(r, "path", "") == "/api/runs/{run_id}/events")

        async def handler(scope, receive, send):
            await StreamingResponse(ereignisse(), media_type="text/event-stream")(scope, receive, send)
        with mock.patch.object(route, "app", handler), mock.patch.object(um, "STREAM_CHECK_S", 0.01):
            r = self.http("GET", "/api/runs/abc/events", token)
        self.assertEqual(r.text, "".join(f"data: {i}\n\n" for i in range(5)))

    # ---------------------------------------------------------------- Rotation
    def rotation(self, token, rid, neu, nachweis, proof=None, **kw):
        body = {"request_id": rid, "new_token": neu, "next_proof_sha256": sha(nachweis)}
        return self.http("POST", "/api/device/rotate", token, body=body if proof is None else {**body, "proof": proof}, **kw)

    def bestaetigen(self, token, rid, **kw):
        return self.http("POST", "/api/device/rotate/confirm", token, body={"request_id": rid}, **kw)

    def test_rotation_ablauf(self):
        did, alt = self.koppeln()
        neu, nachweis, rid = geheim(), geheim(), "rot_" + secrets.token_hex(16)
        self.erwarte(self.http("GET", "/api/info"), 200, device_features=["device_codes", "token_rotation"])
        self.erwarte(self.rotation(alt, rid, neu, nachweis), 200, state="pending", device_id=did, replayed=False)
        self.erwarte(self.rotation(alt, rid, neu, nachweis), 200, state="pending", replayed=True)
        self.assertEqual(self.http("GET", "/api/version", alt).status_code, 200)
        self.erwarte(self.http("GET", "/api/version", neu), 401, detail="pairing_required", code=None)
        self.erwarte(self.bestaetigen(neu, rid), 200, state="active", device_id=did, replayed=False)
        self.erwarte(self.bestaetigen(neu, rid), 200, state="active", replayed=True)
        self.assertEqual(self.http("GET", "/api/version", neu).status_code, 200)
        self.erwarte(self.http("GET", "/api/version", alt), 401, detail="pairing_required", code=None)
        zeilen = [z.split("\t")[1:] for z in (T / "nuorb/admin/audit.log").read_text().splitlines()][-2:]
        self.assertEqual(zeilen, [[f"device:{did}", "Device token rotation started"], [f"device:{did}", "Device token rotated"]])
        for f in (jc.DEVICES, T / "nuorb/admin/audit.log"):
            for g in (alt, neu, nachweis):
                self.assertNotIn(g, f.read_text())
        # zweite Rotation nur mit dem Nachweis aus der ersten
        rid2, neu2, n2 = "rot_" + secrets.token_hex(16), geheim(), geheim()
        self.erwarte(self.rotation(neu, rid2, neu2, n2), 403, code="rotation_proof_required")
        self.erwarte(self.rotation(neu, rid2, neu2, n2, nachweis), 200, state="pending")
        # Widerruf gewinnt: beide sofort ungültig
        self.entferne(did)
        for r in (self.http("GET", "/api/version", neu), self.bestaetigen(neu2, rid2), self.rotation(neu, rid2, neu2, n2, nachweis)):
            self.erwarte(r, 401, detail="pairing_required", code="device_revoked")

    def test_rotation_nur_mit_bearer(self):
        _, token = self.koppeln()
        r = self.http("POST", "/api/device/rotate", cookie=token, Origin=BASE, body={})
        self.erwarte(r, 403, code="bearer_required")
        self.erwarte(self.http("POST", "/api/device/rotate", body={}), 401, detail="pairing_required")

    def test_kopplung_mit_nachweis(self):
        code = jc.new_pairing_code("test")["code"]
        for falsch in ("kurz", "A" * 64, 5):
            self.erwarte(self.http("POST", "/api/pair", body={"code": code, "proof_sha256": falsch}), 400, code="invalid_proof")
        nachweis = geheim()
        r = self.http("POST", "/api/pair", body={"code": code, "proof_sha256": sha(nachweis)})
        self.assertEqual(r.status_code, 200, "Code nicht verbraucht")
        self.erwarte(self.rotation(r.json()["token"], "r" * 30, geheim(), geheim()), 403, code="rotation_proof_required")

    def test_fehlversuche_begrenzt_je_adresse(self):
        _, token = self.koppeln()
        for _ in range(5):
            self.erwarte(self.rotation(token, "kurz", geheim(), geheim()), 400, code="rotation_invalid")
        rid, neu, nachweis = "r" * 30, geheim(), geheim()
        r = self.rotation(token, rid, neu, nachweis)
        self.erwarte(r, 429, code="rotation_locked", retry_after=900)
        self.assertEqual(r.headers["retry-after"], "900")
        self.erwarte(self.rotation(token, rid, neu, nachweis, ip="127.0.0.61"), 200, state="pending")
        self.erwarte(self.bestaetigen(neu, rid), 200, state="active")
        with mock.patch.object(um, "ROT_KEYS", 1):
            self.erwarte(self.bestaetigen(neu, rid, ip="127.0.0.62"), 429, code="rotation_locked")

    def test_unbekannte_felder_und_kaputter_koerper(self):
        _, token = self.koppeln()
        self.erwarte(self.http("POST", "/api/device/rotate", token, body={"request_id": "r" * 30, "x": 1}), 400, code="rotation_invalid")
        self.erwarte(self.http("POST", "/api/device/rotate", token, body=[1]), 400, code="rotation_invalid")
        self.erwarte(self.http("POST", "/api/device/rotate", token), 400, code="rotation_invalid")


class Allein(Sitzungen, Gemeinsam, Basis):
    """nuorb-ui/server.py ohne die Hülle (eigene Prüfung)."""

    def modul(self):
        return sys.modules["nuorb_ui_devices_test"]

    @classmethod
    def setUpClass(cls):
        with mock.patch.dict(os.environ):
            cls.app = lade("nuorb_ui_devices_test", SRC / "ui/server.py", ENV).app

    def setUp(self):
        super().setUp()
        m = sys.modules["nuorb_ui_devices_test"]
        m._seen_cache.clear()
        m._pair_fails.clear()


class Quelle(unittest.TestCase):
    def test_kopie_der_oberflaeche_ist_aktuell(self):
        q = APP.parent.parent / "nuorb-ui/server.py"
        if not q.is_file():
            self.skipTest("private Quelle nur im privaten Repo")

        def teil(p: Path) -> str:
            t = p.read_text(encoding="utf-8")
            return t[t.index("# --------------------------------------------------------------------------- Kopplung"):t.index("async def _admin(")]
        self.assertEqual(teil(q), teil(SRC / "ui/server.py"))

        def laeufe(p: Path) -> str:                                # Review B1b: Sitzungen und Läufe
            t = p.read_text(encoding="utf-8")
            return t[t.index("# --------------------------------------------------------------------------- Hermes-Runs"):
                     t.index("# --------------------------------------------------------------------------- Gehirn-Schalter")]
        self.assertEqual(laeufe(q), laeufe(SRC / "ui/server.py"))


if __name__ == "__main__":
    unittest.main()
